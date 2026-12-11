"""Controlled commercial archive release. Run via deploy_commercial_release.py over SSH."""
from __future__ import annotations
import base64,hashlib,io,json,os,pwd,re,shlex,shutil,sqlite3,subprocess,sys,time,urllib.request,zipfile
from datetime import datetime,timezone
from pathlib import Path
BASE=Path("/opt/crm-connector")
DATA=Path("/var/lib/crm-connector")
ENV=Path("/etc/crm-connector/crm-connector.env")
UNITS=["crm-connector.service","archive-vision.service","archive-photo-vision.service"]
TAG_PATTERN=re.compile(r"^commercial-[0-9]{8}T[0-9]{6}Z-[a-f0-9]{10}$")
REPORT={}
def emit(event,**values):
 print(json.dumps({"event":event,**values},ensure_ascii=False,default=str),flush=True)
def require(ok,key):
 if not ok:raise RuntimeError("CHECK:"+key)
def proc(argv,timeout=90,**kwargs):
 return subprocess.run(argv,capture_output=True,text=True,timeout=timeout,**kwargs)
def system(*args,timeout=90):
 p=proc(["systemctl",*args],timeout=timeout)
 require(p.returncode==0,"systemctl_"+args[0]);return p.stdout.strip()
def state_path(tag):
 require(bool(TAG_PATTERN.fullmatch(tag)),"valid_release_tag")
 return Path("/var/backups/crm-connector")/tag/"state.json"
def read_state(tag):
 return json.loads(state_path(tag).read_text())
def save_state(state):
 p=state_path(state["tag"]);p.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
 os.chmod(p.parent,0o700)
 tmp=p.with_suffix(".tmp");tmp.write_text(json.dumps(state,indent=2,default=str));os.chmod(tmp,0o600);tmp.replace(p)
def read_env(path):
 result={}
 if not Path(path).exists():return result
 for line in Path(path).read_text().splitlines():
  line=line.strip()
  if not line or line.startswith("#") or "=" not in line:continue
  key,value=line.split("=",1)
  parts=shlex.split(value,comments=False)
  result[key]=" ".join(parts)
 return result
def child_env():
 env=os.environ.copy()
 env.update(read_env(ENV));env.update(read_env("/etc/crm-connector/archive-vision.env"))
 env.update(VISION_PROVIDER="moma",PYTHONDONTWRITEBYTECODE="1",PYTHONUNBUFFERED="1")
 return env
def ubuntu():
 user=pwd.getpwnam("ubuntu");os.setgroups([]);os.setgid(user.pw_gid);os.setuid(user.pw_uid)
def chown_tree(path):
 user=pwd.getpwnam("ubuntu")
 for root,dirs,files in os.walk(path):
  os.chown(root,user.pw_uid,user.pw_gid)
  for name in files:os.chown(Path(root)/name,user.pw_uid,user.pw_gid)
def hash_file(path):
 p=Path(path);return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None
def db_info(path,check=False):
 require(Path(path).exists(),"database_exists_"+Path(path).name)
 c=sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=60)
 result={"bytes":Path(path).stat().st_size}
 tables={r[0] for r in c.execute("select name from sqlite_master where type='table'")}
 if "listing_current" in tables:
  result["total"]=c.execute("select count(*) from listing_current").fetchone()[0]
  result["active"]=c.execute("select count(*) from listing_current where is_active=1").fetchone()[0]
  result["complete"]=c.execute("select count(*) from listing_current where detail_status='complete'").fetchone()[0]
 if check:
  result["quick_check"]=c.execute("pragma quick_check").fetchone()[0];require(result["quick_check"]=="ok","sqlite_quick_check")
 c.close();return result
def backup_db(source,dest):
 dest=Path(dest);require(not dest.exists(),"backup_destination_new")
 s=sqlite3.connect(Path(source).resolve().as_uri()+"?mode=ro",uri=True,timeout=60)
 d=sqlite3.connect(dest,timeout=60);s.backup(d,pages=4096,sleep=.02);d.close();s.close();os.chmod(dest,0o600)
def smoke(state,mode):
 release=Path(state["release"]);seed=Path(state["seed"])
 data=seed if mode=="stage" else DATA
 vision=seed/"archive_vision.sqlite3" if mode=="stage" else DATA/"archive_vision.sqlite3"
 env=child_env();env["PYTHONPATH"]=str(release)
 p=proc(["/opt/crm-connector/venv/bin/python",str(release/"deployment/commercial_release_smoke.py"),
  "--mode",mode,"--data-dir",str(data),"--vision-db",str(vision)],
  timeout=900,cwd=release,env=env,preexec_fn=ubuntu)
 private=state_path(state["tag"]).parent
 (private/(mode+"-stderr.log")).write_text(p.stderr);os.chmod(private/(mode+"-stderr.log"),0o600)
 try:report=json.loads(p.stdout.strip().splitlines()[-1])
 except (ValueError,IndexError):report={"result":"failed","reason":"no_json_smoke_report","child_exit":p.returncode}
 state[mode+"_smoke"]=report;save_state(state);emit(mode+"_smoke",report=report)
 require(p.returncode==0 and report.get("result")=="passed",mode+"_real_smoke")
 return report
def stage(tag,payload,sha):
 require(os.geteuid()==0,"root_required")
 release=BASE/"releases"/tag;seed=BASE/"staging"/tag
 require(not release.exists() and not seed.exists(),"fresh_release")
 body=base64.b64decode(payload);require(hashlib.sha256(body).hexdigest()==sha,"source_checksum")
 release.mkdir(parents=True,mode=0o755);seed.mkdir(parents=True,mode=0o700)
 with zipfile.ZipFile(io.BytesIO(body)) as z:
  require(all(not Path(n).is_absolute() and ".." not in Path(n).parts for n in z.namelist()),"safe_zip_paths");z.extractall(release)
 require((release/"app/main.py").exists(),"release_factory")
 for path in release.rglob("*.py"):compile(path.read_text(encoding="utf-8"),str(path),"exec")
 chown_tree(release);chown_tree(seed)
 providers=[]
 for unit in UNITS[1:]:
  pid=system("show",unit,"-p","MainPID","--value")
  d=dict(v.split("=",1) for v in Path("/proc/"+pid+"/environ").read_bytes().decode().split("\0") if "=" in v)
  providers.append(d.get("VISION_PROVIDER"))
 require(providers==["moma","moma"],"preserve_existing_provider_moma")
 state={"tag":tag,"release":str(release),"seed":str(seed),"source_sha256":sha,
  "stage":"prepared","created_utc":datetime.now(timezone.utc).isoformat(),
  "env_sha_before":hash_file(ENV),"original_current":str((BASE/"current").resolve()),
  "original_current_is_symlink":(BASE/"current").is_symlink(),
  "original_vision":str((BASE/"vision-current").resolve()),
  "active_before":{u:system("is-active",u) for u in UNITS}}
 save_state(state);emit("prepared",release=str(release),provider="moma",free_gib=round(shutil.disk_usage(DATA).free/2**30,2))
 smoke(state,"stage")
 state["stage"]="tested";save_state(state)
 emit("stage_passed",tag=tag,release=str(release))
 return state
def patch_env(updates):
 text=ENV.read_text();lines=text.splitlines();remaining=dict(updates);out=[]
 for line in lines:
  key=line.split("=",1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else ""
  if key in updates:
   if key in remaining:out.append(key+"="+remaining.pop(key))
  else:out.append(line)
 out+=[""]+[k+"="+v for k,v in remaining.items()]
 tmp=ENV.with_name(ENV.name+".commercial-tmp");tmp.write_text("\n".join(out)+"\n")
 st=ENV.stat();os.chmod(tmp,st.st_mode&0o777);os.chown(tmp,st.st_uid,st.st_gid);tmp.replace(ENV)
def replace_link(path,target):
 path=Path(path);tmp=path.with_name(path.name+".commercial-new")
 require(not tmp.exists() and not tmp.is_symlink(),"link_temp_absent")
 tmp.symlink_to(target);tmp.replace(path)
def api_json(route):
 with urllib.request.urlopen("http://127.0.0.1:8020"+route,timeout=40) as r:return json.load(r)
def health(state):
 report={"services":{},"archives":{},"code_targets":{}}
 for unit in UNITS:
  props=dict(l.split("=",1) for l in system("show",unit,"-p","ActiveState,SubState,MainPID,NRestarts,WorkingDirectory").splitlines() if "=" in l)
  require(props["ActiveState"]=="active" and props["SubState"]=="running","running_"+unit)
  require(system("is-enabled",unit)=="enabled","enabled_"+unit)
  report["services"][unit]=props
 for name in ("current","vision-current"):
  target=str((BASE/name).resolve());require(target==state["release"],"same_code_"+name);report["code_targets"][name]=target
 spec=api_json("/openapi.json");routes=spec.get("paths",{})
 for kind in ("rental","sale","commercial_rental","commercial_sale"):
  d=api_json("/api/v1/archive/"+kind+"/status")
  report["archives"][kind]={k:d.get(k) for k in ("enabled","running","within_window","listing_total","listing_complete","last_error","window_start","window_end")}
  require(d.get("enabled") and d.get("running"),"enabled_runner_"+kind)
  if kind.startswith("commercial_"):
   require("/api/v1/archive/"+kind+"/listings" in routes,"openapi_"+kind)
   listings=api_json("/api/v1/archive/"+kind+"/listings")
   dashboard=api_json("/api/v1/archive/"+kind+"/dashboard")
   require(isinstance(listings,dict) and isinstance(dashboard,dict),"http_commercial_"+kind)
  else:require(d.get("listing_total",0)>=state["baseline"][kind]["total"],"ordinary_data_preserved_"+kind)
 for unit in UNITS[1:]:
  pid=report["services"][unit]["MainPID"]
  args=Path("/proc/"+pid+"/cmdline").read_bytes().decode().split("\0")
  require(all(a in args for a in ("--rental-db","--sale-db","--commercial-rental-db","--commercial-sale-db")),"four_sources_"+unit)
  require(str(DATA/"commercial_rental_archive.sqlite3") in args and str(DATA/"commercial_sale_archive.sqlite3") in args,"correct_paths_"+unit)
  report["services"][unit]["source_count"]=4
 c=sqlite3.connect((DATA/"archive_vision.sqlite3").resolve().as_uri()+"?mode=ro",uri=True,timeout=60)
 report["commercial_vision"]={}
 for table in ("listing_vision","listing_photo_vision"):
  rows=c.execute("select biz,count(*) from "+table+" where biz in ('commercial_rental','commercial_sale') group by biz").fetchall()
  report["commercial_vision"][table]=dict(rows)
  require(all(dict(rows).get(b,0)>0 for b in ("commercial_rental","commercial_sale")),"production_vision_"+table)
 c.close()
 report["free_gib"]=round(shutil.disk_usage(DATA).free/2**30,2);require(report["free_gib"]>2,"free_space_after_release")
 return report
def rollback(state):
 emit("rollback_started",tag=state["tag"])
 for unit in UNITS:proc(["systemctl","stop",unit],timeout=100)
 current=BASE/"current";original=Path(state.get("moved_current",state["original_current"]))
 if current.is_symlink():current.unlink()
 if state["original_current_is_symlink"]:current.symlink_to(state["original_current"])
 elif original.exists() and original!=current:original.rename(current)
 if (BASE/"vision-current").is_symlink():replace_link(BASE/"vision-current",state["original_vision"])
 root=state_path(state["tag"]).parent
 if (root/"crm-connector.env").exists():shutil.copy2(root/"crm-connector.env",ENV)
 for unit,info in state.get("dropins",{}).items():
  path=Path(info["path"])
  if info["existed"]:shutil.copy2(root/(unit+".dropin"),path)
  elif path.exists():path.unlink()
 system("daemon-reload")
 for unit,active in state["active_before"].items():
  if active=="active":system("start",unit)
 state["stage"]="rolled_back";save_state(state);emit("rollback_completed",tag=state["tag"])
def deploy(tag):
 state=read_state(tag);require(state["stage"]=="tested","tested_release_required")
 require(hash_file(ENV)==state["env_sha_before"],"env_not_changed_since_stage")
 require(str((BASE/"current").resolve())==state["original_current"],"current_not_changed_since_stage")
 root=state_path(tag).parent
 paths=[DATA/(n+"_archive.sqlite3") for n in ("rental","sale")]+[DATA/"archive_vision.sqlite3"]
 require(shutil.disk_usage(DATA).free>sum(p.stat().st_size for p in paths)+3*2**30,"backup_headroom")
 require(all(not (DATA/("commercial_"+t+"_archive.sqlite3")).exists() for t in ("rental","sale")),"new_commercial_databases_only")
 state["baseline"]={t:db_info(DATA/(t+"_archive.sqlite3")) for t in ("rental","sale")}
 shutil.copy2(ENV,root/"crm-connector.env");os.chmod(root/"crm-connector.env",0o600)
 for unit in UNITS:
  unitfile=Path("/etc/systemd/system")/unit
  if unitfile.exists():shutil.copy2(unitfile,root/unit)
 state["dropins"]={}
 for unit in UNITS[1:]:
  path=Path("/etc/systemd/system")/(unit+".d")/"70-commercial-archive.conf"
  state["dropins"][unit]={"path":str(path),"existed":path.exists()}
  if path.exists():shutil.copy2(path,root/(unit+".dropin"))
 state["stage"]="backing_up";save_state(state)
 for path in paths:
  emit("backup_started",database=path.name)
  backup_db(path,root/path.name)
  info=db_info(root/path.name,check=True);emit("backup_finished",database=path.name,metadata=info)
 state["stage"]="backed_up";save_state(state)
 emit("cutover_started",tag=tag)
 try:
  for unit in UNITS:system("stop",unit,timeout=100)
  for unit in UNITS:require(proc(["systemctl","is-active",unit]).stdout.strip()=="inactive","stopped_"+unit)
  for trade in ("rental","sale"):
   target=DATA/("commercial_"+trade+"_archive.sqlite3")
   backup_db(Path(state["seed"])/target.name,target);u=pwd.getpwnam("ubuntu");os.chown(target,u.pw_uid,u.pw_gid)
  updates={"CC_ARCHIVE_VISION_DB_PATH":str(DATA/"archive_vision.sqlite3")}
  env=read_env(ENV)
  for trade in ("RENTAL","SALE"):
   prefix="CC_COMMERCIAL_"+trade+"_ARCHIVE_"
   updates.update({prefix+"ENABLED":"1",prefix+"DB_PATH":str(DATA/("commercial_"+trade.lower()+"_archive.sqlite3")),
    prefix+"WINDOW_START":env.get("CC_"+trade+"_ARCHIVE_WINDOW_START","09:00"),
    prefix+"WINDOW_END":env.get("CC_"+trade+"_ARCHIVE_WINDOW_END","21:00"),
    prefix+"DETAIL_DELAY_MIN_SECONDS":"4",prefix+"DETAIL_DELAY_MAX_SECONDS":"4"})
  patch_env(updates)
  if not (BASE/"current").is_symlink():
   previous=BASE/"rollback"/tag/"current-original";previous.parent.mkdir(parents=True,mode=0o755)
   (BASE/"current").rename(previous);state["moved_current"]=str(previous);save_state(state)
  replace_link(BASE/"current",state["release"]);replace_link(BASE/"vision-current",state["release"])
  for unit,info in state["dropins"].items():
   text=(Path("/etc/systemd/system")/unit).read_text()
   starts=[l.split("=",1)[1] for l in text.splitlines() if l.startswith("ExecStart=")]
   require(len(starts)==1,"one_worker_execstart")
   command=starts[0]
   require("--commercial-rental-db" not in command,"worker_not_preconfigured")
   command+=" --commercial-rental-db "+str(DATA/"commercial_rental_archive.sqlite3")+" --commercial-sale-db "+str(DATA/"commercial_sale_archive.sqlite3")
   path=Path(info["path"]);path.parent.mkdir(parents=True,exist_ok=True)
   path.write_text("[Service]\nExecStart=\nExecStart="+command+"\n")
  system("daemon-reload");system("start",UNITS[0])
  ready=False
  for _ in range(30):
   try:api_json("/openapi.json");ready=True;break
   except Exception:time.sleep(1)
  require(ready,"http_started")
  smoke(state,"models")
  for unit in UNITS[1:]:system("start",unit)
  first=health(state);emit("health_initial",report=first)
  time.sleep(20)
  final=health(state);state["health"]=final;state["stage"]="deployed";state["deployed_utc"]=datetime.now(timezone.utc).isoformat();save_state(state)
  emit("deployed",tag=tag,release=state["release"],backup=str(root),report=final)
  return state
 except Exception:
  rollback(state);raise
def main(action,tag,payload=None,sha=None):
 try:
  if action=="stage":stage(tag,payload,sha)
  elif action=="deploy":deploy(tag)
  elif action=="status":
   state=read_state(tag);emit("status",stage=state["stage"],report=health(state) if state["stage"]=="deployed" else state.get("stage_smoke",{}))
  elif action=="rollback":rollback(read_state(tag))
  else:require(False,"valid_action")
 except Exception as exc:
  report={"error_type":type(exc).__name__}
  if isinstance(exc,RuntimeError) and str(exc).startswith("CHECK:"):report["failed_check"]=str(exc)[6:]
  emit("failed",**report);raise SystemExit(1)

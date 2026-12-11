"""Atomic runtime-fix release; does not change work windows or credential configuration."""
from __future__ import annotations
import base64,hashlib,io,json,os,pwd,re,shutil,sqlite3,subprocess,time,urllib.request,zipfile
from datetime import datetime,timezone
from pathlib import Path
BASE=Path("/opt/crm-connector")
DATA=Path("/var/lib/crm-connector")
UNITS=["crm-connector.service","archive-vision.service","archive-photo-vision.service"]
def emit(event,**kw):print(json.dumps({"event":event,**kw},default=str),flush=True)
def need(ok,key):
 if not ok:raise RuntimeError("CHECK:"+key)
def command(argv,timeout=100):
 p=subprocess.run(argv,capture_output=True,text=True,timeout=timeout)
 need(p.returncode==0,"command_"+argv[0]+"_"+argv[1]);return p.stdout.strip()
def root_for(tag):
 need(re.fullmatch(r"commercial-live-\d{8}T\d{6}Z-[a-f0-9]{10}",tag),"valid_tag")
 return Path("/var/backups/crm-connector")/tag
def save(s):
 p=root_for(s["tag"]);p.mkdir(parents=True,exist_ok=True,mode=0o700);os.chmod(p,0o700)
 f=p/"state.tmp";f.write_text(json.dumps(s,indent=2));os.chmod(f,0o600);f.replace(p/"state.json")
def load(tag):return json.loads((root_for(tag)/"state.json").read_text())
def info(path):
 c=sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=10)
 r=dict(zip(["total","active","complete"],c.execute("select count(*),sum(is_active=1),sum(detail_status='complete') from listing_current").fetchone()))
 c.close();return r
def backup(src,dst):
 need(not dst.exists(),"fresh_backup")
 a=sqlite3.connect(src.resolve().as_uri()+"?mode=ro",uri=True,timeout=15);b=sqlite3.connect(dst)
 a.backup(b,pages=4096,sleep=.01);need(b.execute("pragma quick_check").fetchone()[0]=="ok","backup_check");a.close();b.close();os.chmod(dst,0o600)
def link(path,target):
 p=BASE/path;t=BASE/(path+".runtime-new")
 need(not t.exists() and not t.is_symlink(),"fresh_link")
 t.symlink_to(target);t.replace(p)
def prepare(tag,payload,sha):
 need(os.geteuid()==0,"root")
 release=BASE/"releases"/tag;need(not release.exists(),"fresh_release")
 body=base64.b64decode(payload);need(hashlib.sha256(body).hexdigest()==sha,"checksum")
 release.mkdir(parents=True,mode=0o755)
 with zipfile.ZipFile(io.BytesIO(body)) as z:
  need(all(not Path(n).is_absolute() and ".." not in Path(n).parts for n in z.namelist()),"safe_paths");z.extractall(release)
 for p in release.rglob("*.py"):compile(p.read_text(encoding="utf-8"),str(p),"exec")
 u=pwd.getpwnam("ubuntu")
 for d,dirs,files in os.walk(release):
  os.chown(d,u.pw_uid,u.pw_gid)
  for f in files:os.chown(Path(d)/f,u.pw_uid,u.pw_gid)
 old={n:str((BASE/n).resolve()) for n in ["current","vision-current"]}
 need(all((BASE/n).is_symlink() for n in old),"existing_release_links")
 s={"tag":tag,"release":str(release),"source_sha256":sha,"previous":old,"stage":"prepared","created_utc":datetime.now(timezone.utc).isoformat()}
 save(s);emit("prepared",**{k:s[k] for k in ["tag","release","stage"]})
def api(route):
 with urllib.request.urlopen("http://127.0.0.1:8020"+route,timeout=25) as p:return json.load(p)
def health(s):
 r={"services":{},"archives":{}}
 for unit in UNITS:
  x=dict(l.split("=",1) for l in command(["systemctl","show",unit,"-p","MainPID,ActiveState,SubState,NRestarts"]).splitlines() if "=" in l)
  need(x["ActiveState"]=="active" and x["SubState"]=="running","running_"+unit)
  cwd=str(Path("/proc/"+x["MainPID"]+"/cwd").resolve());need(cwd==s["release"],"same_code_"+unit)
  x["actual_cwd"]=cwd
  if "vision" in unit:
   args=Path("/proc/"+x["MainPID"]+"/cmdline").read_bytes().decode().split("\0")
   x["source_count"]=sum(a in args for a in ["--rental-db","--sale-db","--commercial-rental-db","--commercial-sale-db"])
   need(x["source_count"]==4,"four_sources")
  r["services"][unit]=x
 for name in ["rental","sale","commercial_rental","commercial_sale"]:
  d=api("/api/v1/archive/"+name+"/status")
  r["archives"][name]={k:d.get(k) for k in ["enabled","running","within_window","listing_total","listing_complete","listing_failed","property_type_counts"]}
  need(d.get("enabled") and d.get("running") and d.get("within_window"),"in_window_"+name)
  need(d["listing_total"]>=s["before"][name]["total"],"source_data_preserved_"+name)
 t=time.monotonic();v=api("/api/v1/archive/vision/status")
 r["vision_status"]={"http_seconds":round(time.monotonic()-t,3),"available":v.get("available"),
                    "worker_state":v.get("worker_state"),"photo_worker_state":v.get("photo_vision",{}).get("worker_state"),
                    "businesses":{b:{k:d.get(k) for k in ["source_active","stored_listing_results","photo_results_count"]} for b,d in v.get("businesses",{}).items()}}
 need(v.get("available") and len(v.get("businesses",{}))==4,"vision_dashboard")
 r["free_gib"]=round(shutil.disk_usage(DATA).free/2**30,2);need(r["free_gib"]>2,"free_space");return r
def rollback(s):
 for unit in UNITS:command(["systemctl","stop",unit])
 for name,target in s["previous"].items():link(name,target)
 root=root_for(s["tag"])
 for trade in ["rental","sale"]:
  src=root/("commercial_"+trade+"_archive.sqlite3")
  if not src.exists():continue
  c=sqlite3.connect(DATA/src.name);c.execute("attach database ? as previous",(str(src),))
  c.execute("delete from district_cursor")
  c.execute("insert into district_cursor select * from previous.district_cursor")
  c.execute("update district_cursor set run_id=NULL,unit_resumed=1")
  c.execute("update crawl_runs set status='ABORTED',coverage_status='partial',abort_reason='runtime_code_rollback' where status='RUNNING'")
  c.commit();c.close()
 for unit in UNITS:command(["systemctl","start",unit])
 s["stage"]="rolled_back";save(s);emit("rolled_back",tag=s["tag"])
def deploy(tag):
 s=load(tag);need(s["stage"]=="prepared","prepared")
 need(all(str((BASE/n).resolve())==p for n,p in s["previous"].items()),"unchanged_code")
 s["before"]={n:info(DATA/(n+"_archive.sqlite3")) for n in ["rental","sale","commercial_rental","commercial_sale"]}
 files=[DATA/(n+"_archive.sqlite3") for n in ["commercial_rental","commercial_sale"]]+[DATA/"archive_vision.sqlite3"]
 need(shutil.disk_usage(DATA).free>sum(p.stat().st_size for p in files)+2*2**30,"backup_headroom")
 root=root_for(tag)
 for n in ["/etc/crm-connector/crm-connector.env","/etc/crm-connector/archive-vision.env"]:
  p=Path(n);shutil.copy2(p,root/p.name);os.chmod(root/p.name,0o600)
 s["stage"]="cutover";save(s);emit("stopping",tag=tag)
 try:
  for unit in UNITS:command(["systemctl","stop",unit])
  for p in files:
   backup(p,root/p.name);emit("backup_ok",database=p.name)
  # Additive indexes only; previous code can continue using these after rollback.
  c=sqlite3.connect(DATA/"archive_vision.sqlite3",timeout=20)
  c.execute("create index if not exists idx_observation_url_status on image_observation(image_url,status)")
  c.execute("create index if not exists idx_image_link_biz_url on image_link(biz,image_url)")
  c.commit();c.close()
  for name in ["rental","sale","commercial_rental","commercial_sale"]:
   c=sqlite3.connect(DATA/(name+"_archive.sqlite3"),timeout=20)
   c.execute("create index if not exists idx_listing_current_detail_delta on listing_current(detail_captured_at,listing_id)")
   c.commit();c.close()
  u=pwd.getpwnam("ubuntu")
  for name in ["rental_archive.sqlite3","sale_archive.sqlite3","commercial_rental_archive.sqlite3","commercial_sale_archive.sqlite3","archive_vision.sqlite3"]:
   for suffix in ["","-wal","-shm"]:
    p=DATA/(name+suffix)
    if p.exists():os.chown(p,u.pw_uid,u.pw_gid);os.chmod(p,0o600)
  for name in s["previous"]:link(name,s["release"])
  for unit in UNITS:command(["systemctl","start",unit])
  ready=False
  for _ in range(30):
   try:api("/openapi.json");ready=True;break
   except Exception:time.sleep(1)
  need(ready,"http_ready")
  result=health(s);s["stage"]="deployed";s["deployed_utc"]=datetime.now(timezone.utc).isoformat();s["health"]=result;save(s)
  emit("deployed",tag=tag,report=result)
 except Exception:
  rollback(s);raise
def main(action,tag,payload=None,sha=None):
 try:
  if action=="prepare":prepare(tag,payload,sha)
  elif action=="deploy":deploy(tag)
  elif action=="status":
   s=load(tag);emit("status",stage=s["stage"],report=health(s))
  elif action=="rollback":rollback(load(tag))
 except Exception as e:
  emit("failed",error_type=type(e).__name__,failed_check=str(e)[6:] if isinstance(e,RuntimeError) and str(e).startswith("CHECK:") else None)
  raise SystemExit(1)

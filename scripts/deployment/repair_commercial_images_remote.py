"""Server-only maintenance driver: always restore the two model services after bounded repair."""
from pathlib import Path
import json,os,pwd,shlex,signal,subprocess,time
UNITS=["archive-vision.service","archive-photo-vision.service"]
ROOT=Path(__file__).resolve().parent
def main():
 result={"result":"failed"};active=[]
 try:
  current=Path("/opt/crm-connector/current").resolve()
  if "def _download_content_as_jpeg" not in (current/"app/application/archive_vision.py").read_text():raise RuntimeError("CODE_NOT_DEPLOYED")
  env=os.environ.copy()
  for name in ["/etc/crm-connector/crm-connector.env","/etc/crm-connector/archive-vision.env"]:
   for line in Path(name).read_text().splitlines():
    if line.strip() and not line.lstrip().startswith("#") and "=" in line:
     k,v=line.split("=",1);env[k.strip()]=" ".join(shlex.split(v))
  pid=subprocess.check_output(["systemctl","show",UNITS[0],"-p","MainPID","--value"],text=True).strip()
  process_env=dict(x.split("=",1) for x in Path("/proc/"+pid+"/environ").read_text().split("\0") if "=" in x)
  env["VISION_PROVIDER"]=process_env.get("VISION_PROVIDER","moma");env["PYTHONPATH"]=str(current)
  for unit in UNITS:
   if subprocess.run(["systemctl","is-active","--quiet",unit]).returncode!=0:raise RuntimeError("SERVICE_NOT_ACTIVE")
   active.append(unit)
  for unit in UNITS:subprocess.run(["systemctl","stop",unit],check=True,timeout=90)
  u=pwd.getpwnam("ubuntu")
  # Root contains private backups; pass source via stdin, keeping credentials only in the child environment.
  source=(ROOT/"repair_images.py").read_text()
  def ubuntu():
   os.setgroups([]);os.setgid(u.pw_gid);os.setuid(u.pw_uid)
  p=subprocess.run(["/opt/crm-connector/venv/bin/python","-","--vision-db","/var/lib/crm-connector/archive_vision.sqlite3"],
      input=source,cwd=current,env=env,preexec_fn=ubuntu,capture_output=True,text=True,timeout=480)
  try:result=json.loads(p.stdout.strip().splitlines()[-1])
  except Exception:result={"result":"failed","error_type":"NO_JSON_REPORT","child_exit":p.returncode}
 except Exception as e:result={"result":"failed","error_type":type(e).__name__}
 finally:
  states={}
  for unit in active:
   try:
    subprocess.run(["systemctl","start",unit],check=True,timeout=90)
    states[unit]=subprocess.check_output(["systemctl","is-active",unit],text=True).strip()
   except Exception:states[unit]="start_failed"
  result["restored_services"]=states
  if len(states)!=2 or any(x!="active" for x in states.values()):result["result"]="failed"
  tmp=ROOT/"image-repair-report.tmp";tmp.write_text(json.dumps(result,ensure_ascii=False,indent=2));os.chmod(tmp,0o600);tmp.replace(ROOT/"image-repair-report.json")
 return 0 if result.get("result")=="passed" else 1
def stop(signum,frame):raise RuntimeError("MAINTENANCE_STOP")
signal.signal(signal.SIGTERM,stop)
if __name__=="__main__":raise SystemExit(main())

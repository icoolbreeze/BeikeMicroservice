"""Independent read-only check of the deployed service processes and journal."""
from __future__ import annotations
import json,subprocess
from pathlib import Path
REMOTE = r'''
import json,sqlite3,subprocess,urllib.request
from datetime import datetime,timezone
from pathlib import Path
tag=TAG
state_path=Path("/var/backups/crm-connector")/tag/"state.json"
state=json.loads(state_path.read_text())
report={"tag":tag,"stage":state["stage"],"services":{},"checks":{}}
def check(key,ok):report["checks"][key]=bool(ok)
check("deployed_state",state["stage"]=="deployed")
for unit in ["crm-connector.service","archive-vision.service","archive-photo-vision.service"]:
 p=subprocess.run(["systemctl","show",unit,"-p","MainPID,ActiveState,SubState,NRestarts"],capture_output=True,text=True)
 props=dict(l.split("=",1) for l in p.stdout.splitlines() if "=" in l)
 pid=props.get("MainPID","0")
 cwd=str(Path("/proc/"+pid+"/cwd").resolve())
 props["actual_cwd"]=cwd
 check(unit+"_running",props.get("ActiveState")=="active" and props.get("SubState")=="running")
 check(unit+"_actual_code",cwd==state["release"])
 if "vision" in unit:
  env=dict(v.split("=",1) for v in Path("/proc/"+pid+"/environ").read_bytes().decode().split("\0") if "=" in v)
  props["provider"]=env.get("VISION_PROVIDER")
  check(unit+"_preserved_moma",props["provider"]=="moma")
  args=Path("/proc/"+pid+"/cmdline").read_bytes().decode().split("\0")
  props["archive_source_count"]=sum(flag in args for flag in ["--rental-db","--sale-db","--commercial-rental-db","--commercial-sale-db"])
  check(unit+"_four_sources",props["archive_source_count"]==4)
 report["services"][unit]=props
since=datetime.fromisoformat(state["created_utc"]).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
journal=subprocess.run(["journalctl","-u","crm-connector.service","-u","archive-vision.service","-u","archive-photo-vision.service",
 "--since",since,"--no-pager","-o","json"],capture_output=True,text=True,timeout=30)
entries=[]
for line in journal.stdout.splitlines():
 try:entries.append(json.loads(line))
 except ValueError:pass
patterns=["Traceback (most recent call last)","ModuleNotFoundError","ImportError","PermissionError","no such table",
 "database is locked","database disk image is malformed","No space left on device"]
errors=sum(int(e.get("PRIORITY","6"))<=3 for e in entries)
failure_matches=sum(any(p in str(e.get("MESSAGE","")) for p in patterns) for e in entries)
report["journal"]={"read_exit":journal.returncode,"entries":len(entries),"error_entries":errors,"startup_failure_matches":failure_matches}
check("journal_read",journal.returncode==0);check("no_service_errors",errors==0 and failure_matches==0)
db=Path("/var/lib/crm-connector/archive_vision.sqlite3")
conn=sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True,timeout=30)
report["commercial_model_observations"]={}
for obs,links in [("image_observation","image_link"),("photo_observation","photo_link")]:
 rows=conn.execute("select l.biz,o.model_id,o.status,count(*) from "+links+" l join "+obs+" o on o.image_url=l.image_url where l.biz in ('commercial_rental','commercial_sale') group by l.biz,o.model_id,o.status").fetchall()
 report["commercial_model_observations"][obs]=[{"business":r[0],"model":r[1],"status":r[2],"count":r[3]} for r in rows]
 check(obs+"_commercial_both",all(any(r[0]==b for r in rows) for b in ["commercial_rental","commercial_sale"]))
conn.close()
with urllib.request.urlopen("http://127.0.0.1:8020/api/v1/archive/vision/status",timeout=40) as response:check("vision_status_http",response.status==200)
with urllib.request.urlopen("http://127.0.0.1:8020/api/v1/connection/status",timeout=40) as response:
 session=json.load(response)
report["connection_state"]=session.get("state")
check("crm_session_ready",session.get("state") in ("ready","expiring"))
report["result"]="passed" if all(report["checks"].values()) else "failed"
print(json.dumps(report,ensure_ascii=False))
'''
def main():
 repo=Path(__file__).resolve().parents[1]
 tag=json.loads((repo/"run/commercial-release/latest.json").read_text())["tag"]
 script=REMOTE.replace("tag=TAG","tag="+repr(tag))
 p=subprocess.run(["ssh","-o","BatchMode=yes","-o","ConnectTimeout=10","beike-server","sudo","-n","python3","-"],
  input=script,capture_output=True,text=True,encoding="utf-8",errors="replace",timeout=120)
 try:result=json.loads(p.stdout)
 except ValueError:result={"result":"failed","error":"no_json_report","ssh_exit":p.returncode}
 (repo/"docs/commercial-archive-production-check-2026-12-01.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
 print(json.dumps(result,ensure_ascii=False,indent=2));return 0 if result["result"]=="passed" else 1
if __name__=="__main__":raise SystemExit(main())

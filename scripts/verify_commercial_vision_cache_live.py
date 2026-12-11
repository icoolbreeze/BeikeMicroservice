"""Read-only verification of live vision snapshots during ongoing WAL commits."""
from __future__ import annotations
import json,subprocess
from pathlib import Path
REMOTE = r'''
import concurrent.futures,json,time,urllib.request
from pathlib import Path
url="http://127.0.0.1:8020/api/v1/archive/vision/status"
def fetch():
 started=time.monotonic()
 with urllib.request.urlopen(url,timeout=30) as response:d=json.load(response);status=response.status
 return {"http":status,"seconds":round(time.monotonic()-started,4),
 "computed_at":d.get("computed_at"),"stale":d.get("stale"),"refreshing":d.get("refreshing"),
 "refresh_state":d.get("refresh_state"),"snapshot_age_seconds":d.get("snapshot_age_seconds"),
 "heartbeat_age_seconds":d.get("heartbeat_age_seconds"),"worker_state":d.get("worker_state"),
 "heartbeat_updated_at":(d.get("heartbeat") or {}).get("updated_at"),"business_count":len(d.get("businesses",{}))}
def sig():
 p=Path("/var/lib/crm-connector/archive_vision.sqlite3-wal")
 return (p.stat().st_mtime_ns,p.stat().st_size) if p.exists() else None
initial=fetch();warm=initial
for _ in range(45):
 if not warm["stale"] and not warm["refreshing"]:break
 time.sleep(1);warm=fetch()
assert not warm["stale"] and not warm["refreshing"], "INITIAL_REFRESH_NOT_SETTLED"
before=sig()
time.sleep(16)
stale=fetch()
with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:burst=list(pool.map(lambda _:fetch(),range(6)))
refreshed=None
for _ in range(45):
 row=fetch()
 if row["computed_at"]!=stale["computed_at"]:
  refreshed=row;break
 time.sleep(1)
report={"initial":initial,"warm":warm,"expired":stale,"burst":burst,"refreshed":refreshed,
 "wal_changed":before!=sig()}
report["checks"]={"warm_fast":warm["http"]==200 and warm["seconds"]<1,
 "expired_fast":stale["http"]==200 and stale["seconds"]<1,
 "expired_snapshot_marked":stale["stale"] is True and stale["refreshing"] is True and stale["computed_at"]==warm["computed_at"],
 "burst_fast":all(r["http"]==200 and r["seconds"]<2 and r["business_count"]==4 for r in burst),
 "refresh_visible":refreshed is not None,"live_wal_changed":report["wal_changed"],
 "live_heartbeat":warm["heartbeat_age_seconds"] is not None and warm["heartbeat_age_seconds"]<90}
report["result"]="passed" if all(report["checks"].values()) else "failed"
print(json.dumps(report))
'''
def main():
 repo=Path(__file__).resolve().parents[1]
 p=subprocess.run(["ssh","-o","BatchMode=yes","-o","ConnectTimeout=10","beike-server","sudo","-n","python3","-"],input=REMOTE,capture_output=True,text=True,encoding="utf-8",timeout=150)
 try:d=json.loads(p.stdout)
 except ValueError:d={"result":"failed","ssh_exit":p.returncode}
 (repo/"docs/commercial-vision-cache-live-2026-12-02.json").write_text(json.dumps(d,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
 print(json.dumps(d,ensure_ascii=False));return 0 if d.get("result")=="passed" else 1
if __name__=="__main__":raise SystemExit(main())

"""Read-only production progress evidence for a deployed commercial runtime release."""
from __future__ import annotations
import argparse,json,subprocess
from datetime import datetime,timezone
from pathlib import Path
REMOTE = r'''
import datetime,json,sqlite3,subprocess,time,urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo
tag=TAG
s=json.loads((Path("/var/backups/crm-connector")/tag/"state.json").read_text())
since=s.get("deployed_utc",s["created_utc"])
r={"tag":tag,"since_utc":since,"time_utc":datetime.datetime.now(datetime.timezone.utc).isoformat(),
   "time_shanghai":datetime.datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),"sources":{},"vision":{},"services":{}}
for biz in ["rental","sale","commercial_rental","commercial_sale"]:
 c=sqlite3.connect("file:/var/lib/crm-connector/"+biz+"_archive.sqlite3?mode=ro",uri=True,timeout=15);c.row_factory=sqlite3.Row
 total=c.execute("select count(*),sum(detail_status='complete'),sum(is_active=0) from listing_current").fetchone()
 d=dict(zip(["total","complete","inactive"],total))
 d["today_counters"]=[dict(x) for x in c.execute("select * from daily_counters order by local_date desc limit 1")]
 d["recent_calls"]=[dict(x) for x in c.execute("select kind,status,count(*) count,max(requested_at) latest from crawl_log where requested_at>=? group by kind,status",(since,))]
 if biz.startswith("commercial"):
  d["property_types"]={x[0]:x[1] for x in c.execute("select property_type,count(*) from listing_current group by property_type")}
  d["runs_since_fix"]=[dict(x) for x in c.execute("select status,coverage_status,abort_reason,count(*) count,max(pages_done) max_pages,max(items_seen) max_items from crawl_runs where started_at>=? group by status,coverage_status,abort_reason",(since,))]
  d["cursor"]=[dict(x) for x in c.execute("select property_type,price_band,area_band,page,consecutive_errors,paused_until,updated_at from district_cursor")]
 r["sources"][biz]=d;c.close()
c=sqlite3.connect("file:/var/lib/crm-connector/archive_vision.sqlite3?mode=ro",uri=True,timeout=15);c.row_factory=sqlite3.Row
for table in ["listing_vision","listing_photo_vision"]:
 r["vision"][table]=[dict(x) for x in c.execute("select biz,count(*) total,max(labeled_at) latest,sum(labeled_at>=?) updated_since_fix from "+table+" group by biz",(since,))]
# labeled_at belongs to the image observation. Cached/no-image rollups can keep an old/NULL label time.
baseline=sqlite3.connect((Path("/var/backups/crm-connector")/tag/"archive_vision.sqlite3").resolve().as_uri()+"?mode=ro",uri=True)
r["vision_progress"]={}
for table in ["listing_vision","listing_photo_vision"]:
 old=dict(baseline.execute("select biz,count(*) from "+table+" where biz in ('commercial_rental','commercial_sale') group by biz"))
 r["vision_progress"][table]={x["biz"]:{"before_total":old.get(x["biz"],0),"added_since_cutover":x["total"]-old.get(x["biz"],0),"fresh_image_label_summaries":x["updated_since_fix"]} for x in r["vision"][table] if x["biz"] in ("commercial_rental","commercial_sale")}
baseline.close()
for table,links in [("image_observation","image_link"),("photo_observation","photo_link")]:
 rows=c.execute("select l.biz,o.status,o.model_id,count(distinct o.image_url) count,max(o.labeled_at) latest from "+table+" o join "+links+" l on l.image_url=o.image_url where l.biz in ('commercial_rental','commercial_sale') and o.labeled_at>=? group by l.biz,o.status,o.model_id",(since,))
 r["vision"][table]=[dict(x) for x in rows]
c.close()
for unit in ["crm-connector.service","archive-vision.service","archive-photo-vision.service"]:
 props=dict(l.split("=",1) for l in subprocess.check_output(["systemctl","show",unit,"-p","MainPID,ActiveState,SubState,NRestarts"],text=True).splitlines() if "=" in l)
 props["same_release"]=str(Path("/proc/"+props["MainPID"]+"/cwd").resolve())==s["release"]
 p=subprocess.run(["journalctl","-u",unit,"--since",datetime.datetime.fromisoformat(since).strftime("%Y-%m-%d %H:%M:%S UTC"),"--no-pager","-o","json"],capture_output=True,text=True,timeout=30)
 entries=[]
 for line in p.stdout.splitlines():
  try:entries.append(json.loads(line))
  except:pass
 props["journal_errors"]=sum(int(e.get("PRIORITY","6"))<=3 or "Traceback (most recent call last)" in str(e.get("MESSAGE","")) for e in entries)
 r["services"][unit]=props
r["vision_http"]=[]
for _ in range(2):
 t=time.monotonic()
 try:
  with urllib.request.urlopen("http://127.0.0.1:8020/api/v1/archive/vision/status",timeout=25) as response:
   d=json.load(response);r["vision_http"].append({"http":response.status,"seconds":round(time.monotonic()-t,3),
       "businesses":{b:{k:x.get(k) for k in ["stored_listing_results","source_without_summary","photo_results_count"]} for b,x in d.get("businesses",{}).items()}})
 except Exception as e:r["vision_http"].append({"error_type":type(e).__name__,"seconds":round(time.monotonic()-t,3)})
r["checks"]={}
r["checks"]["three_services_healthy"]=all(x.get("ActiveState")=="active" and x["same_release"] and x["journal_errors"]==0 for x in r["services"].values())
r["checks"]["four_sources_make_requests"]=all(any(row["status"]=="ok" and row["count"]>0 for row in x["recent_calls"]) for x in r["sources"].values())
r["checks"]["commercial_no_failed_details"]=all(not any(row["status"]=="error" for row in x["recent_calls"]) for b,x in r["sources"].items() if b.startswith("commercial"))
for table in ["listing_vision","listing_photo_vision"]:
 r["checks"][table+"_commercial_fresh"]=all(any(x["biz"]==b and (x["updated_since_fix"]>0 or r["vision_progress"][table][b]["added_since_cutover"]>0) for x in r["vision"][table]) for b in ["commercial_rental","commercial_sale"])
r["checks"]["vision_http_responsive"]=all(x.get("http")==200 and x["seconds"]<10 for x in r["vision_http"])
r["result"]="passed" if all(r["checks"].values()) else "pending_or_failed"
print(json.dumps(r,ensure_ascii=False))
'''
def main():
 p=argparse.ArgumentParser();p.add_argument("--label",default="final");p.add_argument("--report-date",default=datetime.now(timezone.utc).date().isoformat());args=p.parse_args()
 repo=Path(__file__).resolve().parents[1];tag=json.loads((repo/"run/commercial-release/runtime-latest.json").read_text())["tag"]
 remote=REMOTE.replace("tag=TAG","tag="+repr(tag))
 p=subprocess.run(["ssh","-o","BatchMode=yes","beike-server","sudo","-n","python3","-"],input=remote,capture_output=True,text=True,encoding="utf-8",timeout=180)
 try:d=json.loads(p.stdout)
 except ValueError:d={"result":"failed","ssh_exit":p.returncode}
 (repo/("docs/commercial-runtime-progress-"+args.label+"-"+args.report_date+".json")).write_text(json.dumps(d,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
 print(json.dumps(d,ensure_ascii=False));return 0 if d.get("result")=="passed" else 1
if __name__=="__main__":raise SystemExit(main())

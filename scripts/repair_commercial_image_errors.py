"""Bounded repair of commercial download/temporary model failures through production processors."""
from __future__ import annotations
import argparse,json,logging,sqlite3,time
from pathlib import Path

def run(vision_db,max_targets):
 logging.disable(logging.CRITICAL)
 from app.application import archive_vision as floor,archive_photo_vision as photo
 from app.infrastructure.archive_vision_store import ArchiveVisionStore
 from app.infrastructure.settings import load_settings
 cfg=load_settings()
 paths={"commercial_rental":cfg.commercial_rental_archive_db_path,"commercial_sale":cfg.commercial_sale_archive_db_path}
 locks=[floor.ArchiveVisionLock(Path(str(vision_db)+suffix)) for suffix in [".lock",".photo.lock"]]
 got=[]
 try:
  for lock in locks:
   if not lock.acquire():raise RuntimeError("VISION_WORKER_STILL_RUNNING")
   got.append(lock)
  store=ArchiveVisionStore(str(vision_db))
  class RetryStore:
   def __getattr__(self,n):return getattr(store,n)
   def get_observation(self,url,**kwargs):
    obs=store.get_observation(url,**kwargs)
    return None if obs and obs.get("status")=="error" and obs.get("error") in {"download_not_jpeg","model_call_failed"} else obs
   def get_photo_observation(self,url,**kwargs):
    obs=store.get_photo_observation(url,**kwargs)
    return None if obs and obs.get("status")=="error" and obs.get("error") in {"download_not_jpeg","model_call_failed"} else obs
  proxy=RetryStore();report={"channels":{}}
  def floor_model(blob):return floor.default_call_model(blob,min_request_interval=3.5)
  def photo_model(blob,room):return photo.default_call_photo_model(blob,room_hint=room,min_request_interval=3.5)
  for channel,obs,links in [("floor","image_observation","image_link"),("photo","photo_observation","photo_link")]:
   c=sqlite3.connect(vision_db);c.row_factory=sqlite3.Row
   urls=[x[0] for x in c.execute("select distinct o.image_url from "+obs+" o join "+links+" l on l.image_url=o.image_url where l.biz in ('commercial_rental','commercial_sale') and o.status='error' and o.error in ('download_not_jpeg','model_call_failed') limit ?",(max_targets,))]
   counters={"selected":len(urls),"recovered":0,"failed":0,"summaries_republished":0,"remaining_errors":{}}
   for url in urls:
    rows=c.execute("select * from "+links+" where image_url=? and biz in ('commercial_rental','commercial_sale')",(url,)).fetchall()
    if not rows:continue
    row=rows[0]
    if channel=="floor":
     metrics=floor._new_metrics()
     ref=floor.ImageRef(row["biz"],row["listing_id"],row["source"],url)
     floor._process_image(proxy,ref,metrics,floor.default_download_image,floor_model)
     after=store.get_observation(url)
    else:
     metrics=photo._new_photo_metrics()
     ref=photo.PhotoRef(row["biz"],row["listing_id"],row["room_name"],row["source"],url)
     photo._process_photo(proxy,ref,metrics,floor.default_download_image,photo_model)
     after=store.get_photo_observation(url)
    counters["recovered" if after and after.get("status") in ("ok","miss") else "failed"]+=1
    for link in rows:
     current=floor._source_rows(paths[link["biz"]],listing_id=link["listing_id"])
     if not current or not current[0]["is_active"]:continue
     payload=floor._payload(current[0])
     if channel=="floor":floor._publish_listing(store,link["biz"],link["listing_id"],payload)
     else:photo._publish_listing_photos(store,link["biz"],link["listing_id"],payload,max_photos=5)
     counters["summaries_republished"]+=1
    time.sleep(.5)
   counters["remaining_errors"]={str(x[0]):x[1] for x in c.execute("select o.error,count(distinct o.image_url) from "+obs+" o join "+links+" l on l.image_url=o.image_url where l.biz in ('commercial_rental','commercial_sale') and o.status='error' group by o.error")}
   c.close();report["channels"][channel]=counters
  report["result"]="passed" if all(x["failed"]==0 for x in report["channels"].values()) else "partial"
  return report
 finally:
  for lock in reversed(got):lock.release()

def main():
 p=argparse.ArgumentParser();p.add_argument("--vision-db",required=True);p.add_argument("--max-targets",type=int,default=100);args=p.parse_args()
 try:d=run(args.vision_db,min(max(args.max_targets,1),100))
 except Exception as e:d={"result":"failed","error_type":type(e).__name__}
 print(json.dumps(d,ensure_ascii=False));return 0 if d.get("result")=="passed" else 1
if __name__=="__main__":raise SystemExit(main())

"""Verify previously rejected live PNG inputs using the production download/model functions."""
from __future__ import annotations
import io,json,logging,sqlite3,time
from pathlib import Path
from PIL import Image

def main():
 logging.disable(logging.CRITICAL)
 from app.application.archive_vision import default_download_image,default_call_model
 from app.application.archive_photo_vision import default_call_photo_model
 from app.application.archive_vision_backend import clear_last_response_model,consume_last_response_model,resolve_vision_provider
 c=sqlite3.connect("file:/var/lib/crm-connector/archive_vision.sqlite3?mode=ro",uri=True,timeout=15)
 report={"provider":resolve_vision_provider(),"channels":{}}
 for channel,obs,links in [("floor","image_observation","image_link"),("photo","photo_observation","photo_link")]:
  rows=c.execute("select distinct o.image_url from "+obs+" o join "+links+" l on l.image_url=o.image_url where l.biz in ('commercial_rental','commercial_sale') and o.status='error' and o.error='download_not_jpeg' order by o.labeled_at desc limit 5").fetchall()
  checks=[];sample=None
  for row in rows:
   blob=default_download_image(row[0])
   assert blob and blob.startswith(b"\xff\xd8")
   with Image.open(io.BytesIO(blob)) as im:
    assert im.format=="JPEG" and max(im.size)<=2048
    checks.append({"format":im.format,"width":im.width,"height":im.height,"bytes":len(blob)})
   if sample is None:sample=blob
   time.sleep(.4)
  assert sample is not None
  clear_last_response_model()
  if channel=="floor":result=default_call_model(sample,min_request_interval=3.5)
  else:result=default_call_photo_model(sample,room_hint="商办实拍",min_request_interval=3.5)
  model=consume_last_response_model()
  assert result is not None
  report["channels"][channel]={"images":checks,"real_model_result_valid":True,"recorded_model":model}
  time.sleep(3.5)
 c.close();report["result"]="passed";print(json.dumps(report,ensure_ascii=False))
if __name__=="__main__":
 try:main()
 except Exception as e:
  print(json.dumps({"result":"failed","error_type":type(e).__name__}));raise SystemExit(1)

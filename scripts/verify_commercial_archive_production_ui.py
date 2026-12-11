"""Read-only browser verification of the deployed archive over a transient SSH tunnel."""
from __future__ import annotations
import json,socket,subprocess,time,urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright
def main():
 root=Path(__file__).resolve().parents[1]
 sock=socket.socket();sock.bind(("127.0.0.1",0));port=sock.getsockname()[1];sock.close()
 tunnel=subprocess.Popen(["ssh","-N","-o","BatchMode=yes","-o","ConnectTimeout=10","-o","ExitOnForwardFailure=yes",
  "-L","127.0.0.1:"+str(port)+":127.0.0.1:8020","beike-server"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
 report={"result":"failed","tabs":[],"javascript_error_count":0,"http_error_count":0}
 try:
  base="http://127.0.0.1:"+str(port)
  ready=False
  for _ in range(50):
   if tunnel.poll() is not None:raise RuntimeError("SSH_TUNNEL_EXITED")
   try:
    with urllib.request.urlopen(base+"/openapi.json",timeout=2) as response:
     ready=response.status==200
    if ready:break
   except Exception:time.sleep(.2)
  assert ready,"SSH_TUNNEL_NOT_READY"
  with sync_playwright() as pw:
   browser=pw.chromium.launch(channel="msedge",headless=True,args=["--no-proxy-server"])
   page=browser.new_page()
   errors=[];bad=[];api={}
   page.on("pageerror",lambda _:errors.append(True))
   def response_received(response):
    if response.status>=400:bad.append(response.status)
    for biz in ("rental","sale","commercial_rental","commercial_sale"):
     if "/api/v1/archive/"+biz+"/dashboard" in response.url:api[biz]=response.status
   page.on("response",response_received)
   page.goto(base+"/archive",wait_until="networkidle",timeout=60000)
   for biz in ("rental","sale","commercial_rental","commercial_sale"):
    loc=page.locator("#tab-"+biz);loc.click();page.wait_for_timeout(700)
    selected=loc.get_attribute("aria-selected")=="true"
    report["tabs"].append({"business":biz,"selected":selected})
    assert selected,"TAB_SELECTION_FAILED"
   report.update(javascript_error_count=len(errors),http_error_count=len(bad),dashboard_statuses=api)
   assert not errors and not bad,"BROWSER_ERRORS"
   assert len(api)==4 and all(v==200 for v in api.values()),"DASHBOARDS_NOT_READY"
   browser.close()
  report["result"]="passed"
 except Exception as exc:report["error_type"]=type(exc).__name__
 finally:
  tunnel.terminate()
  try:tunnel.wait(timeout=10)
  except subprocess.TimeoutExpired:tunnel.kill();tunnel.wait()
 (root/"docs/commercial-archive-production-ui-2026-12-01.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
 print(json.dumps(report,ensure_ascii=False));return 0 if report["result"]=="passed" else 1
if __name__=="__main__":raise SystemExit(main())

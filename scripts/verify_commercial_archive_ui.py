"""Headless Edge smoke check for commercial archive tabs; run from the repository root.
Uses disabled, unconfigured providers and temporary databases on a random loopback port.
"""
import sys,json,tempfile,threading,time,socket,os
from pathlib import Path
sys.path.insert(0,str(Path('services/crm_connector').resolve()))
import uvicorn
from app.main import create_app
from app.infrastructure.settings import Settings
from playwright.sync_api import sync_playwright
errors=[];bad=[];tabs=[]
with tempfile.TemporaryDirectory(prefix='commercial-ui-check-') as td:
 root=Path(td)
 os.environ['CC_ARCHIVE_VISION_DB_PATH']=str(root/'vision.sqlite3')
 cfg=Settings(upstream_profile='unconfigured',qr_login_auto_start=False,session_watchdog_enabled=False,
  rental_archive_enabled=False,sale_archive_enabled=False,commercial_rental_archive_enabled=False,commercial_sale_archive_enabled=False,
  rental_archive_db_path=str(root/'rental.sqlite3'),sale_archive_db_path=str(root/'sale.sqlite3'),
  commercial_rental_archive_db_path=str(root/'commercial_rental.sqlite3'),commercial_sale_archive_db_path=str(root/'commercial_sale.sqlite3'),
  featured_push_enabled=False)
 web=create_app(cfg);sock=socket.socket();sock.bind(('127.0.0.1',0));port=sock.getsockname()[1];sock.close()
 server=uvicorn.Server(uvicorn.Config(web,host='127.0.0.1',port=port,log_level='critical',access_log=False,lifespan='off'))
 t=threading.Thread(target=server.run,daemon=True);t.start()
 for _ in range(100):
  if server.started:break
  time.sleep(.05)
 assert server.started, 'LOCAL_UI_SERVER_DID_NOT_START'
 import urllib.request
 assert urllib.request.urlopen('http://127.0.0.1:'+str(port)+'/archive').status == 200
 try:
  with sync_playwright() as pw:
   browser=pw.chromium.launch(channel='msedge',headless=True,args=['--no-proxy-server'])
   page=browser.new_page()
   page.on('pageerror',lambda e:errors.append(type(e).__name__+': '+str(e)[:160]))
   page.on('response',lambda r:bad.append({'path':r.url.split(str(port))[-1],'status':r.status}) if r.status>=400 else None)
   page.goto('http://127.0.0.1:'+str(port)+'/archive',wait_until='networkidle',timeout=20000)
   for biz in ['commercial_rental','commercial_sale']:
    loc=page.locator('#tab-'+biz);before=loc.get_attribute('class');loc.click();page.wait_for_timeout(1000)
    after=loc.get_attribute('class');aria=loc.get_attribute('aria-selected')
    assert aria=='true' or before!=after, 'TAB_DID_NOT_ACTIVATE'
    tabs.append({'business':biz,'text':loc.inner_text(),'selected':aria,'class':after})
   browser.close()
 finally:
  server.should_exit=True;t.join(timeout=5);sock.close()
result={'result':'passed' if not errors and not bad else 'failed','tabs':tabs,'javascript_errors':errors,'http_errors':bad}
Path('docs/commercial-archive-ui-smoke-2026-11-30.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps(result,ensure_ascii=False))

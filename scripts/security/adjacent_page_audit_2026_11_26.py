
import json,base64,pathlib,urllib.request,urllib.parse,http.cookiejar,http.cookies,re,concurrent.futures,time,datetime
ASSETS=json.loads("[{\"name\":\"客服中心／业绩争议\",\"host\":\"helper.ke.com\",\"url\":\"https://helper.ke.com/\"},{\"name\":\"商铺写字楼（新版房源列表）\",\"host\":\"listing-de.ke.com\",\"url\":\"https://listing-de.ke.com/pc/de/list\"},{\"name\":\"AI门户\",\"host\":\"letsai.ke.com\",\"url\":\"https://letsai.ke.com/\"},{\"name\":\"二手自然商机展位\",\"host\":\"naturaloppty.ke.com\",\"url\":\"https://naturaloppty.ke.com/\"},{\"name\":\"工作台首页\",\"host\":\"shouye.link.lianjia.com\",\"url\":\"http://shouye.link.lianjia.com/shou/index\"},{\"name\":\"共享池（旧客源入口）\",\"host\":\"ke.link.lianjia.com\",\"url\":\"https://ke.link.lianjia.com/customer/sharePool/page/list\"},{\"name\":\"管理驾驶舱\",\"host\":\"odin.ke.com\",\"url\":\"https://odin.ke.com/portal/1809\"},{\"name\":\"积分提佣\",\"host\":\"8.lianjia.com\",\"url\":\"http://8.lianjia.com/\"},{\"name\":\"金贝展位推广平台\",\"host\":\"brand.ke.com\",\"url\":\"https://brand.ke.com/\"},{\"name\":\"考勤\",\"host\":\"kaoqin.hr.ke.com\",\"url\":\"http://kaoqin.hr.ke.com/\"},{\"name\":\"客户端通知中心／IM\",\"host\":\"kemcc.ke.com\",\"url\":\"https://kemcc.ke.com/noticeCenter\"},{\"name\":\"客源\",\"host\":\"ke.deyoulife.com\",\"url\":\"https://ke.deyoulife.com/customer-infrastructure/customer/page/allCustomer\"},{\"name\":\"培训\",\"host\":\"study.ke.com\",\"url\":\"https://study.ke.com/\"},{\"name\":\"签约\",\"host\":\"hetong.link.lianjia.com\",\"url\":\"https://hetong.link.lianjia.com//index\"},{\"name\":\"商圈房源聚焦\",\"host\":\"newhouse-cps.ke.com\",\"url\":\"https://newhouse-cps.ke.com/grid/focus/admineActivity\"},{\"name\":\"我的潜在客户 / 客户公海\",\"host\":\"clue.a.ke.com\",\"url\":\"https://clue.a.ke.com/page/potential/customer/list\"},{\"name\":\"消息\",\"host\":\"xiaoxi.link.lianjia.com\",\"url\":\"https://xiaoxi.link.lianjia.com//trend/index\"},{\"name\":\"新房\",\"host\":\"link.fang.lianjia.com\",\"url\":\"https://link.fang.lianjia.com/map\"},{\"name\":\"薪酬\",\"host\":\"xinchou.ke.com\",\"url\":\"https://xinchou.ke.com/\"},{\"name\":\"员工门户／个人档案\",\"host\":\"family.ke.com\",\"url\":\"https://family.ke.com/myInfo/profile\"},{\"name\":\"展位管理后台\",\"host\":\"liulian.ke.com\",\"url\":\"http://liulian.ke.com/static/buy/commentExpo\"},{\"name\":\"A+客户端认证服务\",\"host\":\"saas.a.ke.com\",\"url\":\"http://saas.a.ke.com/\"},{\"name\":\"HR门户\",\"host\":\"hr.ke.com\",\"url\":\"http://hr.ke.com/\"}]")
s=json.loads(pathlib.Path('/var/lib/crm-connector/credential_store.bin').read_text());business=json.loads(base64.b64decode(s['credential_material_b64']));refresh=json.loads(base64.b64decode(s['refresh_material_b64']))
IDENTITIES={str(v) for v in [s.get('employee_principal'),business.get('UCID'),business.get('Lianjia_BUcid')] if v and len(str(v))>5}
UA='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36'
def safe(u):
 a=urllib.parse.urlsplit(u);return urllib.parse.urlunsplit((a.scheme,a.netloc,a.path,'',''))
def scrub(x):
 if isinstance(x,str):
  x=re.sub(r'([?&](?:ticket|token|credential|access_token|refresh_token|code)=)[^&\s"<>]+',r'\1[REDACTED]',x,flags=re.I)
  return re.sub(r'\b(?:TGT|ST)-[A-Za-z0-9_-]+','[REDACTED_TICKET]',x)
 if isinstance(x,list):return [scrub(v) for v in x]
 if isinstance(x,dict):return {k:scrub(v) for k,v in x.items()}
 return x
def auth_name(n):
 return bool(re.search(r'token|session|jsession|phpsessid|security_ticket',n,re.I)) and not bool(re.search(r'csrf|xsrf|lianjia_ssid|lianjia_uuid',n,re.I))
def headers_meta(h):
 csp=h.get('Content-Security-Policy','')
 return {'hsts':h.get('Strict-Transport-Security','')[:200],'csp_present':bool(csp),'frame_ancestors':bool(re.search(r'frame-ancestors',csp,re.I)),'x_frame_options':h.get('X-Frame-Options','')[:100],'nosniff':h.get('X-Content-Type-Options','')[:80],'referrer_policy':h.get('Referrer-Policy','')[:160],'cache_control':h.get('Cache-Control','')[:200],'acao':h.get('Access-Control-Allow-Origin','')[:200],'acac':h.get('Access-Control-Allow-Credentials','')[:30]}
class Capture(urllib.request.BaseHandler):
 def __init__(self,events):self.events=events
 def http_response(self,req,r):
  u=urllib.parse.urlsplit(req.full_url);query=urllib.parse.parse_qs(u.query)
  cookies=[]
  for line in r.headers.get_all('Set-Cookie',[]):
   try:
    c=http.cookies.SimpleCookie();c.load(line)
    for n,m in c.items():
     cookies.append({'name':n,'nonempty':bool(m.value),'auth_candidate':auth_name(n),'secure':bool(m['secure']),'httponly':bool(m['httponly']),'samesite':m['samesite'] or 'unspecified','domain':m['domain'] or '(host-only)','path':m['path'] or '/','max_age':m['max-age'] or None})
   except:pass
  sent=[p.split('=',1)[0].strip() for p in (req.get_header('Cookie') or '').split(';') if '=' in p]
  self.events.append({'url':safe(req.full_url),'scheme':u.scheme,'status':r.status,'auth_query_keys':[k for k in query if re.search(r'ticket|token|credential|signature',k,re.I)],'sent_auth_cookie_names':[n for n in sent if auth_name(n)],'set_cookies':cookies,'headers':headers_meta(r.headers)})
  return r
 https_response=http_response
class SafeRedirect(urllib.request.HTTPRedirectHandler):
 max_repeats=2;max_redirections=8
 def redirect_request(self,req,fp,code,msg,h,new):
  u=urllib.parse.urlsplit(new);host=u.hostname or ''
  if re.search(r'(^|/)logout(/|$)',u.path,re.I):raise RuntimeError('logout_blocked')
  if not host.endswith(('.ke.com','.lianjia.com','.deyoulife.com','.homelink.com.cn')):raise RuntimeError('external_redirect:'+host)
  return super().redirect_request(req,fp,code,msg,h,new)
def make_opener(auth,events):
 jar=http.cookiejar.CookieJar()
 if auth:
  def seed(n,v,d):jar.set_cookie(http.cookiejar.Cookie(0,n,v,None,False,d,True,True,'/',True,True,None,True,None,None,{},False))
  for n,v in business.items():
   if isinstance(v,str):
    for dom in ['.link.lianjia.com','.ke.com','.lianjia.com']:seed(n,v,dom)
  for n in ['TGC','TGC_Secure']:
   if refresh.get(n):seed(n,refresh[n],'login.ke.com')
 return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar),SafeRedirect(),Capture(events))
def read(op,url):
 try:
  r=op.open(urllib.request.Request(url,headers={'User-Agent':UA,'Accept-Language':'zh-CN,zh;q=0.9'}),timeout=9);b=r.read(700000).decode('utf8','replace')
  title=re.findall(r'<title[^>]*>(.*?)</title>',b,re.I|re.S);title=re.sub(r'\s+',' ',title[0]).strip()[:150] if title else ''
  p=urllib.parse.urlsplit(r.url);login=(p.hostname in ['login.ke.com','login.lianjia.com'] or bool(re.search(r'登录|登陆|sign.?in|log.?in',title,re.I)) or bool(re.search(r'/(login|signin)(/|$)',p.path,re.I)))
  return {'status':r.status,'final':safe(r.url),'title':title,'bytes':len(b),'login_page':login,'identity_match':any(x in b for x in IDENTITIES),'headers':headers_meta(r.headers)}
 except urllib.error.HTTPError as e:
  return {'status':e.code,'final':safe(e.url),'headers':headers_meta(e.headers)}
 except Exception as e:return {'error':type(e).__name__+':'+str(e).split('?')[0][:130]}
def probe(a):
 anon_events=[];auth_events=[];anon=read(make_opener(False,anon_events),a['url']);op=make_opener(True,auth_events);auth=read(op,a['url']);post=None
 if auth.get('status')==200 and not auth.get('login_page') and hosteq(auth.get('final'),a['url']):
  post=read(op,auth['final'])
 return {'asset':a,'anonymous':anon,'authenticated':auth,'post_login_read':post,'anonymous_events':anon_events,'authenticated_events':auth_events,'checked_at_utc':datetime.datetime.now(datetime.timezone.utc).isoformat()}
def hosteq(a,b):return urllib.parse.urlsplit(a).hostname==urllib.parse.urlsplit(b).hostname
with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
 futures=[pool.submit(probe,a) for a in ASSETS]
 for f in concurrent.futures.as_completed(futures):
  try:print(json.dumps(scrub(f.result()),ensure_ascii=False),flush=True)
  except Exception as e:print(json.dumps({'error':type(e).__name__}),flush=True)

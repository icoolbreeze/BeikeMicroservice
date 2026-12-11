import argparse,base64,json,ssl,urllib.request
from http.cookiejar import Cookie,CookieJar
from pathlib import Path
import bypass_http_lib as h
ap=argparse.ArgumentParser();ap.add_argument("--out",required=True);args=ap.parse_args()
raw=json.loads(Path("/var/lib/crm-connector/credential_store.bin").read_text())
material=json.loads(base64.b64decode(raw["credential_material_b64"]))
refresh=json.loads(base64.b64decode(raw["refresh_material_b64"]))
principal=str(raw.get("employee_principal",""))
jar=CookieJar()
for name in ("TGC","TGC_Secure","security_ticket","login_ucid","lianjia_ssid","lianjia_uuid"):
    if isinstance(refresh.get(name),str):
        jar.set_cookie(Cookie(0,name,refresh[name],None,False,".ke.com",True,True,"/",True,True,None,True,None,None,{}))
run=h.new_run_id();records=[];pending_locations=[]
def execute(tag,url,headers=None,data=None,use_jar=False):
    observed=[]
    class WrappedResponse:
        def __init__(self,r):self.r=r;self.status=r.status;self.headers=r.headers
        def read(self,n):
            body=self.r.read(n)
            try:
                value=json.loads(body)
                data_obj=value.get("data") if isinstance(value,dict) else None
                seen=isinstance(data_obj,dict) and "ucid" in data_obj
                observed.append({"ucid_reference_observed":seen,
                                 "ucid_reference_match":str(data_obj["ucid"])==principal if seen else None})
            except Exception:pass
            return body
    class Opener:
        def __init__(self,verify):
            self.inner=urllib.request.build_opener(urllib.request.HTTPSHandler(context=ssl.create_default_context()),
                  h._NoRedirectHandler(),urllib.request.HTTPCookieProcessor(jar if use_jar else CookieJar()))
        def open(self,req,timeout=None):
            if urllib.parse.urlsplit(req.full_url).hostname not in ("wandou.ke.com","xiaobei.ke.com","login.ke.com","login.lianjia.com"):
                raise urllib.error.URLError("unapproved probe host")
            try:r=self.inner.open(req,timeout=timeout)
            except urllib.error.HTTPError as e:r=e
            if r.status in (301,302,303,307,308) and r.headers.get("Location"):
                pending_locations.append(urllib.parse.urljoin(req.full_url,r.headers["Location"]))
            return WrappedResponse(r)
    result=h.safe_request(url,run_id=run,attempt_id=tag,method="POST" if data is not None else "GET",
             headers=headers,data=data,timeout=8,opener_factory=Opener,allow_tls_diagnostic=False)
    records.append({"case":tag,"result":result.to_dict(),"identity_observations":observed})
execute("wandou-owned-identity","https://wandou.ke.com/api/v1/users/me",
        {"Authorization":"Bearer "+material["puzu_lease_token"],"X-Wandou-Client-Id":"wandou-pc"})
headers={"Content-Type":"application/json","Origin":"https://xiaobei.ke.com","Referer":"https://xiaobei.ke.com/"}
execute("xiaobei-post-anonymous","https://xiaobei.ke.com/web/loginUser/info",headers,b"{}")
execute("xiaobei-post-existing-refresh","https://xiaobei.ke.com/web/loginUser/info",headers,b"{}",True)
if records[-1]["result"]["blocked_reason"]=="cross_origin_body" and pending_locations:
    login_url=pending_locations[-1]
    if not h.LOGOUT_RE.search(urllib.parse.urlsplit(login_url).path):
        execute("xiaobei-normal-cas",login_url,use_jar=True)
        execute("xiaobei-post-after-cas","https://xiaobei.ke.com/web/loginUser/info",headers,b"{}",True)
payload={"probe":"owned-identity-and-readonly-post","run_id":run,"generated_at_utc":h.utc_now_iso(),
         "scope":"one own-profile GET and two known readonly self-information POST; no logout or business writes",
         "records":records,"logical_cases":len(records),
         "request_attempts":sum(r["result"]["urlopen_calls"] for r in records)}
h.write_evidence(Path(args.out),payload)
print(json.dumps({"run_id":run,"rows":[{"case":r["case"],"status":r["result"]["final_status"],
      "codes":r["result"]["classification"].get("business_codes"),"blocked":r["result"]["blocked_reason"],
      "class":r["result"]["classification"].get("classification"),"identity":r["identity_observations"]} for r in records]}))

#!/usr/bin/env python3
"""Bounded acceptance probes; evidence never contains credential values."""
import argparse,base64,json,re,time
from pathlib import Path
import bypass_http_lib as h
HISTORICAL=("aplus-im.ke.com","databoard.lianjia.com","hestia.lianjia.com",
"i.nts.jiaoyi.ke.com","jiayou.lianjia.com","lj.lianjia.com","mail.homelink.com.cn",
"reds.lianjia.com","rfq.ke.com","sm.lianjia.com","te.lianjia.com","xss.lianjia.com")
def main():
    ap=argparse.ArgumentParser();ap.add_argument("--mode",choices=["workstation","server"],required=True)
    ap.add_argument("--out",required=True);args=ap.parse_args()
    run=h.new_run_id();rows=[];credential_state={"accessed":False}
    def take(tag,url,headers=None,diagnostic=False):
        r=h.safe_request(url,run_id=run,attempt_id=tag,headers=headers,timeout=8,
                         allow_tls_diagnostic=diagnostic)
        rows.append({"case":tag,"result":r.to_dict()})
        time.sleep(0.25)
    if args.mode=="workstation":
        take("public-moma-anonymous","https://prd-assistant-backend.ke.com/api/user/info")
        take("public-smartmo-anonymous","https://smart-mo-api.ke.com/api/auth/me")
    else:
        for host in HISTORICAL:take("historical-"+host,"https://"+host+"/")
        for host,path in [("chat-excel.ke.com","/"),("speechhub.ke.com","/playground")]:
            take("none-server-"+host,"https://"+host+path)
        take("test-domain-diagnostic","https://rule-chat.ttb.test.ke.com/api/chat/fixed_script",
             diagnostic=True)
        try:
            raw=json.loads(Path("/var/lib/crm-connector/credential_store.bin").read_text())
            material=json.loads(base64.b64decode(raw["credential_material_b64"]))
            principal=str(raw.get("employee_principal",""))
            credential_state={"accessed":True,"principal_reference_present":bool(principal)}
            puzu=material.get("puzu_lease_token")
            take("wandou-anonymous","https://wandou.ke.com/api/v1/users/me",
                 {"X-Wandou-Client-Id":"wandou-pc","Origin":"https://wandou.ke.com"})
            if puzu:
                take("wandou-employee","https://wandou.ke.com/api/v1/users/me",
                     {"X-Wandou-Client-Id":"wandou-pc","Origin":"https://wandou.ke.com",
                      "Authorization":"Bearer "+puzu})
            parts=[name+"="+material[name] for name in
                   ("lianjia_trusteeship_token","saas_token","puzu_lease_token")
                   if isinstance(material.get(name),str) and
                   not re.search(r"[\r\n;]",material[name])]
            take("trusteeship-anonymous","https://trusteeship.link.lianjia.com/api/home/getStatisticsData")
            if parts:
                take("trusteeship-employee","https://trusteeship.link.lianjia.com/api/home/getStatisticsData",
                     {"Cookie":"; ".join(parts)})
            material.clear();raw.clear();parts.clear();puzu=None
        except Exception as exc:
            credential_state={"accessed":False,"error_class":type(exc).__name__}
    payload={"probe":"bounded-correction-acceptance","run_id":run,"generated_at_utc":h.utc_now_iso(),
             "vantage":args.mode,"credential_state":credential_state,
             "scope":"known read-only GET only; no logout, messages, uploads or business writes",
             "logical_cases":len(rows),"request_attempts":sum(r["result"]["urlopen_calls"] for r in rows),
             "records":rows}
    h.write_evidence(Path(args.out),payload)
    print(json.dumps({"run_id":run,"cases":len(rows),"credential_state":credential_state,
                      "results":[{"case":r["case"],"status":r["result"]["final_status"],
                                  "class":r["result"]["classification"].get("classification"),
                                  "codes":r["result"]["classification"].get("business_codes"),
                                  "error":r["result"]["error_class"],
                                  "blocked":r["result"]["blocked_reason"]} for r in rows]},
                     ensure_ascii=True))
if __name__=="__main__":main()

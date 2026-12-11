"""Prepare/deploy the commercial live-window fix over the configured SSH host."""
from __future__ import annotations
import argparse,base64,hashlib,io,json,subprocess,zipfile
from datetime import datetime,timezone
from pathlib import Path

def main():
 p=argparse.ArgumentParser();p.add_argument("action",choices=["prepare","deploy","status","rollback"]);p.add_argument("--tag");p.add_argument("--report-date",default=datetime.now(timezone.utc).date().isoformat());args=p.parse_args()
 repo=Path(__file__).resolve().parents[2];meta=repo/"run/commercial-release/runtime-latest.json"
 payload=None;sha=None
 if args.action=="prepare":
  buf=io.BytesIO()
  with zipfile.ZipFile(buf,"w",zipfile.ZIP_DEFLATED) as z:
   root=repo/"services/crm_connector"
   for f in sorted((root/"app").rglob("*")):
    if f.is_file() and "__pycache__" not in f.parts and f.suffix in [".py",".html",".js",".css",".svg",".png",".ico",".json"]:z.write(f,f.relative_to(root).as_posix())
  sha=hashlib.sha256(buf.getvalue()).hexdigest();payload=base64.b64encode(buf.getvalue()).decode()
  tag="commercial-live-"+datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")+"-"+sha[:10]
  meta.parent.mkdir(parents=True,exist_ok=True);meta.write_text(json.dumps({"tag":tag,"source_sha256":sha}))
 else:tag=args.tag or json.loads(meta.read_text())["tag"]
 code=(repo/"scripts/deployment/commercial_runtime_fix_remote.py").read_text(encoding="utf-8")
 code+="\nmain("+repr(args.action)+","+repr(tag)+","+repr(payload)+","+repr(sha)+")\n"
 r=subprocess.run(["ssh","-o","BatchMode=yes","-o","ConnectTimeout=10","beike-server","sudo","-n","python3","-"],input=code,capture_output=True,text=True,encoding="utf-8",errors="replace",timeout=600)
 events=[]
 for line in r.stdout.splitlines():
  try:events.append(json.loads(line))
  except ValueError:pass
 result={"action":args.action,"tag":tag,"exit_code":r.returncode,"events":events}
 (repo/("docs/commercial-runtime-fix-"+args.action+"-"+args.report_date+".json")).write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
 print(json.dumps(result,ensure_ascii=False));return r.returncode
if __name__=="__main__":raise SystemExit(main())

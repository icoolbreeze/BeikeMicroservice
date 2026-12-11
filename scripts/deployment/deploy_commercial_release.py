"""Package the complete app (including new modules) and release over existing SSH."""
from __future__ import annotations
import argparse,base64,hashlib,io,json,subprocess,sys,zipfile
from datetime import datetime,timezone
from pathlib import Path
def main():
 parser=argparse.ArgumentParser()
 parser.add_argument("action",choices=["stage","deploy","status","rollback"])
 parser.add_argument("--tag")
 args=parser.parse_args()
 repo=Path(__file__).resolve().parents[2]
 metadata=repo/"run/commercial-release/latest.json";metadata.parent.mkdir(parents=True,exist_ok=True)
 payload=None;sha=None
 if args.action=="stage":
  buf=io.BytesIO()
  with zipfile.ZipFile(buf,"w",zipfile.ZIP_DEFLATED) as z:
   app=repo/"services/crm_connector/app"
   for p in sorted(app.rglob("*")):
    if p.is_file() and "__pycache__" not in p.parts and p.suffix in (".py",".html",".css",".js",".svg",".png",".ico",".json"):
     z.write(p,p.relative_to(app.parent).as_posix())
   z.write(repo/"scripts/deployment/commercial_release_smoke.py","deployment/commercial_release_smoke.py")
  sha=hashlib.sha256(buf.getvalue()).hexdigest();payload=base64.b64encode(buf.getvalue()).decode()
  tag="commercial-"+datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")+"-"+sha[:10]
  metadata.write_text(json.dumps({"tag":tag,"source_sha256":sha}))
 else:
  tag=args.tag or json.loads(metadata.read_text())["tag"]
 script=(repo/"scripts/deployment/commercial_release_remote.py").read_text(encoding="utf-8")
 remote=script+"\nmain("+repr(args.action)+","+repr(tag)+","+repr(payload)+","+repr(sha)+")\n"
 result=subprocess.run(["ssh","-o","BatchMode=yes","-o","ConnectTimeout=10","beike-server","sudo","-n","python3","-"],
  input=remote,capture_output=True,text=True,encoding="utf-8",errors="replace",timeout=1800)
 events=[]
 for line in result.stdout.splitlines():
  try:events.append(json.loads(line))
  except ValueError:continue
 report={"tag":tag,"action":args.action,"exit_code":result.returncode,"events":events}
 if result.returncode and not events:report["launcher_error"]="no_remote_report"
 dest=repo/("docs/commercial-archive-"+args.action+"-2026-12-01.json")
 dest.write_text(json.dumps(report,ensure_ascii=False,indent=2,default=str)+"\n",encoding="utf-8")
 print(json.dumps(report,ensure_ascii=False,indent=2,default=str))
 return result.returncode
if __name__=="__main__":raise SystemExit(main())

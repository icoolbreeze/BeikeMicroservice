"""Start/query a detached, bounded image repair using the latest runtime release tag."""
from __future__ import annotations
import argparse,json,subprocess
from pathlib import Path
def main():
 p=argparse.ArgumentParser();p.add_argument("action",choices=["start","status"]);args=p.parse_args()
 repo=Path(__file__).resolve().parents[2];tag=json.loads((repo/"run/commercial-release/runtime-latest.json").read_text())["tag"]
 remote=r"""from pathlib import Path
import json,os,re,subprocess
tag=TAG
if not re.fullmatch(r"commercial-live-\d{8}T\d{6}Z-[a-f0-9]{10}",tag):raise ValueError("TAG")
root=Path("/var/backups/crm-connector")/tag
if not (root/"state.json").exists():raise ValueError("MISSING_RELEASE")
unit="crm-commercial-images-"+tag.removeprefix("commercial-live-")
report=root/"image-repair-report.json"
if report.exists():print(report.read_text())
elif ACTION=="start":
 if subprocess.run(["systemctl","is-active",unit],capture_output=True,text=True).stdout.strip() in ("active","activating"):print(json.dumps({"result":"running","unit":unit}))
 else:
  for name,content in FILES.items():
   path=root/name;path.write_text(content);os.chmod(path,0o600)
  q=subprocess.run(["systemd-run","--unit="+unit,"--collect","--no-block","--property=Type=oneshot","--property=TimeoutStartSec=600","--property=TimeoutStopSec=90","/usr/bin/python3",str(root/"repair_driver.py")],capture_output=True,text=True)
  print(json.dumps({"result":"started" if q.returncode==0 else "failed","unit":unit,"launch_exit":q.returncode}))
else:
 state=subprocess.run(["systemctl","is-active",unit],capture_output=True,text=True).stdout.strip()
 print(json.dumps({"result":"running" if state in ("active","activating") else "pending_or_failed","unit":unit,"unit_state":state}))
"""
 files={"repair_driver.py":(repo/"scripts/deployment/repair_commercial_images_remote.py").read_text(encoding="utf-8"),
        "repair_images.py":(repo/"scripts/repair_commercial_image_errors.py").read_text(encoding="utf-8")}
 remote=remote.replace("tag=TAG","tag="+repr(tag)).replace("ACTION",repr(args.action)).replace("FILES",repr(files))
 p=subprocess.run(["ssh","-o","BatchMode=yes","-o","ConnectTimeout=10","beike-server","sudo","-n","python3","-"],input=remote,capture_output=True,text=True,encoding="utf-8",timeout=45)
 try:r=json.loads(p.stdout)
 except ValueError:r={"result":"failed","ssh_exit":p.returncode}
 r["tag"]=tag
 (repo/("docs/commercial-image-repair-"+args.action+"-2026-12-02.json")).write_text(json.dumps(r,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
 print(json.dumps(r,ensure_ascii=False));return 0 if r.get("result") in ("started","running","passed") else 1
if __name__=="__main__":raise SystemExit(main())

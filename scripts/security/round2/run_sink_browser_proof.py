"""用本机 Chrome（CDP over websockets）验证无消毒 innerHTML 水槽的真实 DOM 执行语义。

只打开本地 file:// fixture，无网络访问；证据仅含布尔标记。
"""
from __future__ import annotations

import json
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

import websockets.sync.client as ws_client

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "scripts" / "security" / "round2" / "sink_fixture.html"
OUT = ROOT / "docs" / "kecom-security-audit-2026-11-20" / "evidence" / "round2" / "round2-dom-sink-proof-2026-11-23.json"
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
PORT = 9223


def main() -> int:
    profile = Path(tempfile.mkdtemp(prefix="r2-chrome-"))
    proc = subprocess.Popen([
        CHROME, "--headless=new", f"--remote-debugging-port={PORT}",
        f"--user-data-dir={profile}", "--disable-gpu", "--no-first-run",
        "--no-default-browser-check", "--disable-extensions",
        "--disable-web-security",  # file:// 下 iframe srcdoc 行为一致性
        FIXTURE.as_uri(),
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        targets = None
        for _ in range(40):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/list", timeout=2) as r:
                    targets = json.loads(r.read())
                if targets:
                    break
            except Exception:  # noqa: BLE001
                time.sleep(0.25)
        page = next(t for t in targets if t.get("type") == "page")
        with ws_client.connect(page["webSocketDebuggerUrl"], max_size=4_000_000) as ws:
            ws.send(json.dumps({"id": 1, "method": "Runtime.enable"}))
            ws.recv()
            ws.send(json.dumps({"id": 2, "method": "Runtime.evaluate",
                                "params": {"expression": "window.__r2done.then(JSON.stringify)",
                                           "awaitPromise": True, "returnByValue": True}}))
            for _ in range(20):
                msg = json.loads(ws.recv())
                if msg.get("id") == 2:
                    value = msg["result"]["result"]["value"]
                    break
            else:
                raise RuntimeError("CDP evaluate timeout")
        results = json.loads(value)
        evidence = {
            "meta": {
                "date": "2026-11-23", "mode": "local-headless-chrome-cdp",
                "network_access": "none (file:// fixture only)",
                "chrome": "Chrome headless=new, CDP",
                "sinks_under_test": [
                    "moma-main MessageCard innerHTML:S(content.replace newline-br)",
                    "moma-main MessageCenterDrawer innerHTML:et(content.replace newline-br)",
                ],
            },
            "results": results,
            "verdict": {
                "unsanitized_html_execution": any(
                    results["payloads"].get(k) for k in
                    ("img_onerror", "svg_onload", "iframe_srcdoc",
                     "body_onerror_attr", "drawer_img_onerror")),
                "inline_script_via_innerhtml_blocked_natively": not results["payloads"].get("script_tag", False),
                "javascript_href_clickable": bool(results["payloads"].get("javascript_href")),
                "newline_br_baseline": bool(results.get("newline_preserved_as_br")),
                "dompurify_in_app_bundle": False,
            },
        }
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"output": str(OUT), "verdict": evidence["verdict"]}, ensure_ascii=False))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

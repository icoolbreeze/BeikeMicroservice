# -*- coding: utf-8 -*-
"""抓取 moma.ke.com 当前发布版全部 JS chunk（仅公开 CDN 静态资源）。

从 /nchat HTML 的入口 script 出发，按 Vite chunk 文件名递归发现同目录依赖。
输出到 outputs/moma-api-mining-2026-12-10/live-assets/，并写 manifest。
"""
from __future__ import annotations

import json
import re
import sys
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "outputs/moma-api-mining-2026-12-10/live-assets"
OUT.mkdir(parents=True, exist_ok=True)

PAGE = "https://moma.ke.com/nchat"
ASSET_BASE = "https://s1.ljcdn.com/moma/assets/"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")
MAX_FILES = 600
MAX_BYTES = 200 * 1024 * 1024
FILENAME_RE = re.compile(r"([A-Za-z0-9_.-]+\.js)")
SRC_RE = re.compile(r'(?:src|href)="([^"]+\.js[^"]*)"')

_lock = threading.Lock()
_total_bytes = 0


def fetch(url: str, timeout: int = 30) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(20 * 1024 * 1024)


def safe_name(name: str) -> str:
    name = name.rsplit("/", 1)[-1].split("?", 1)[0]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+\.js", name):
        raise ValueError(name)
    return name


def main() -> None:
    html = fetch(PAGE).decode("utf-8", "replace")
    (OUT.parent / "current-nchat.html").write_text(html, encoding="utf-8")
    seeds = set()
    for m in SRC_RE.finditer(html):
        u = m.group(1)
        if "/moma/assets/" in u:
            seeds.add(safe_name(u))
    print(f"entry seeds: {len(seeds)}")

    pending = list(seeds)
    seen: set[str] = set()
    manifest: dict[str, dict] = {}
    global _total_bytes

    def work(name: str) -> tuple[str, bytes, set[str]]:
        url = ASSET_BASE + name
        data = fetch(url)
        text = data.decode("utf-8", "replace")
        deps = set()
        for m in FILENAME_RE.finditer(text):
            dep = m.group(1)
            if dep != name and not dep.startswith("http"):
                deps.add(dep)
        return name, data, deps

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {}
        while pending and len(seen) < MAX_FILES:
            batch = []
            while pending and len(batch) < 12 and len(seen) + len(batch) < MAX_FILES:
                n = pending.pop()
                if n in seen:
                    continue
                seen.add(n)
                batch.append(n)
            for n in batch:
                futures[pool.submit(work, n)] = n
            for fut in as_completed(list(futures)):
                n = futures.pop(fut)
                try:
                    name, data, deps = fut.result()
                except Exception as exc:  # noqa: BLE001
                    manifest[n] = {"error": type(exc).__name__}
                    print(f"[fail] {n}: {type(exc).__name__}")
                    continue
                with _lock:
                    if _total_bytes + len(data) > MAX_BYTES:
                        print("[stop] byte budget")
                        continue
                    _total_bytes += len(data)
                (OUT / name).write_bytes(data)
                manifest[name] = {"bytes": len(data), "deps": len(deps)}
                for d in deps:
                    if d not in seen:
                        pending.append(d)
                if len(manifest) % 20 == 0:
                    print(f"  downloaded={len(manifest)} pending={len(pending)} bytes={_total_bytes/1e6:.1f}MB")

    (OUT / "manifest.json").write_text(
        json.dumps({"page": PAGE, "asset_base": ASSET_BASE,
                    "file_count": len(manifest), "bytes": _total_bytes,
                    "files": manifest}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    print(f"done files={len(manifest)} bytes={_total_bytes} dir={OUT}")


if __name__ == "__main__":
    main()

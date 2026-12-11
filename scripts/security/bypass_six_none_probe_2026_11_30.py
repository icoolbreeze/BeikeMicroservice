#!/usr/bin/env python3
"""SEC-06/07/40: six sso_type=none hosts — trusteeship three-state read-only probe.

Hard budget: at most 12 logical cases / 24 actual HTTP attempts (redirects and
retries included). The guard aborts before any call that would exceed it.
Only no-parameter, confirmed read-only GETs already observed in employee
browser captures are used; no ID guessing, no task-starting endpoint, no POST.
Credentials are read in memory from the local store and never printed or
written. The invalid-credential state uses a fixed harmless synthetic value
that belongs to no real person. Strict TLS only; no untrusted-TLS retry.
"""
import argparse
import base64
import json
import re
import sys
import time
from pathlib import Path

import bypass_http_lib as h

MAX_LOGICAL_CASES = 12
MAX_HTTP_ATTEMPTS = 24
TARGET_HOST = "trusteeship.link.lianjia.com"
# Browser-captured employee GETs (online-coverage 2026-11-29) that still lack a
# direct HTTP employee positive control; no query parameters, read-only semantics.
ENDPOINTS = (
    "/api/header/getWorkstationMenu",
    "/api/home/getNoticeConfig",
)
SYNTHETIC_COOKIE = "lianjia_trusteeship_token=zcode-synthetic-invalid-20261130-0001"


class BudgetExceeded(RuntimeError):
    pass


class Budget:
    def __init__(self, max_cases, max_attempts):
        self.max_cases = max_cases
        self.max_attempts = max_attempts
        self.cases = 0
        self.attempts = 0

    def reserve_case(self):
        if self.cases + 1 > self.max_cases:
            raise BudgetExceeded("logical case budget exhausted")
        self.cases += 1

    def reserve_attempt(self):
        # Reserve immediately before transport.open, including failed attempts.
        if self.attempts + 1 > self.max_attempts:
            raise BudgetExceeded("http attempt budget exhausted")
        self.attempts += 1

    def opener_factory(self, verify_tls):
        if not verify_tls:
            raise ValueError("this probe requires strict TLS")
        transport = h.build_opener(True)
        budget = self

        class GuardedOpener:
            def open(self, request, timeout):
                budget.reserve_attempt()
                return transport.open(request, timeout=timeout)

        return GuardedOpener()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    run = h.new_run_id()
    budget = Budget(MAX_LOGICAL_CASES, MAX_HTTP_ATTEMPTS)
    rows = []
    credential_state = {"accessed": False}
    abort = None
    current_case = None

    def take(tag, path, headers=None):
        nonlocal current_case
        current_case = tag
        budget.reserve_case()
        r = h.safe_request(
            "https://" + TARGET_HOST + path,
            run_id=run, attempt_id=tag, headers=headers, timeout=8,
            allow_tls_diagnostic=False,
            opener_factory=budget.opener_factory,
        )
        rows.append({"case": tag, "result": r.to_dict()})
        current_case = None
        time.sleep(0.25)

    try:
        for path in ENDPOINTS:
            stem = path.strip("/").replace("/", "_")
            take(stem + "-anonymous", path)
            take(stem + "-synthetic-invalid", path, {"Cookie": SYNTHETIC_COOKIE})
        try:
            raw = json.loads(
                Path("/var/lib/crm-connector/credential_store.bin").read_text())
            material = json.loads(base64.b64decode(raw["credential_material_b64"]))
            principal = str(raw.get("employee_principal", ""))
            credential_state = {
                "accessed": True,
                "principal_reference_present": bool(principal),
            }
            parts = [
                name + "=" + material[name]
                for name in ("lianjia_trusteeship_token", "saas_token",
                             "puzu_lease_token")
                if isinstance(material.get(name), str)
                and not re.search(r"[\r\n;]", material[name])
            ]
            if parts:
                cookie = "; ".join(parts)
                for path in ENDPOINTS:
                    stem = path.strip("/").replace("/", "_")
                    take(stem + "-employee", path, {"Cookie": cookie})
            material.clear()
            raw.clear()
            parts.clear()
        except BudgetExceeded:
            raise
        except Exception as exc:  # credential availability is a recorded condition
            credential_state = {"accessed": False,
                                "error_class": type(exc).__name__}

    except BudgetExceeded as exc:
        abort = {"reason": str(exc), "case": current_case}

    payload = {
        "probe": "six-none-trusteeship-three-state-2026-11-30",
        "run_id": run,
        "generated_at_utc": h.utc_now_iso(),
        "vantage": "server",
        "credential_state": credential_state,
        "aborted": abort,
        "budget": {
            "max_logical_cases": MAX_LOGICAL_CASES,
            "max_http_attempts": MAX_HTTP_ATTEMPTS,
            "logical_cases_used": budget.cases,
            "http_attempts_used": budget.attempts,
        },
        "synthetic_credential": {
            "fixed_marker": "zcode-synthetic-invalid-20261130-0001",
            "represents_real_person": False,
        },
        "scope": ("two no-param read-only GETs; anonymous / synthetic invalid "
                  "/ current employee states; no logout, messages, uploads, "
                  "writes, bulk RPC or ID enumeration; strict TLS"),
        "logical_cases": len(rows),
        "logical_cases_started": budget.cases,
        "logical_cases_completed": len(rows),
        "request_attempts": budget.attempts,
        "completed_case_request_attempts": sum(r["result"]["urlopen_calls"] for r in rows),
        "incomplete_case_http_attempts": budget.attempts - sum(
            r["result"]["urlopen_calls"] for r in rows),
        "records": rows,
    }
    h.write_evidence(Path(args.out), payload)
    print(json.dumps({
        "run_id": run,
        "cases": len(rows),
        "attempts": payload["request_attempts"],
        "budget": payload["budget"],
        "aborted": abort,
        "credential_state": credential_state,
        "results": [{
            "case": r["case"],
            "status": r["result"]["final_status"],
            "ctype": r["result"]["headers"].get("content_type"),
            "class": r["result"]["classification"].get("classification"),
            "codes": r["result"]["classification"].get("business_codes"),
            "error": r["result"]["error_class"],
            "blocked": r["result"]["blocked_reason"],
        } for r in rows],
    }, ensure_ascii=True))
    return 2 if abort else 0


if __name__ == "__main__":
    sys.exit(main())

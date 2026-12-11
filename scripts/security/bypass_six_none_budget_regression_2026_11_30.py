#!/usr/bin/env python3
"""Offline acceptance of transport limits and abort evidence; no real network."""
import argparse
import base64
import contextlib
import io
import json
import tempfile
from email.message import Message
from pathlib import Path
from unittest.mock import patch

import bypass_six_none_probe_2026_11_30 as probe


class Response:
    def __init__(self, status, body=b"", location=None):
        self.status = status
        self.headers = Message()
        self.headers["Content-Type"] = "application/json"
        if location:
            self.headers["Location"] = location
        self.body = body

    def read(self, limit):
        return self.body[:limit]


def redirect_budget_stops_before_transport():
    calls = []

    class Redirecting:
        def open(self, request, timeout):
            calls.append(request.full_url)
            return Response(302, location=(
                "https://trusteeship.link.lianjia.com/budget/" + str(len(calls))))

    budget = probe.Budget(12, 2)
    with patch.object(probe.h, "build_opener", return_value=Redirecting()):
        try:
            probe.h.safe_request(
                "https://trusteeship.link.lianjia.com/budget/start",
                run_id="offline-budget", attempt_id="redirect-budget",
                opener_factory=budget.opener_factory,
            )
        except probe.BudgetExceeded:
            pass
        else:
            raise AssertionError("redirect budget did not stop transport")
    assert len(calls) == budget.attempts == 2
    assert len(calls) <= budget.max_attempts


def employee_budget_abort_keeps_evidence():
    calls = []

    class Successful:
        def open(self, request, timeout):
            calls.append(request.full_url)
            return Response(200, b'{"code":100000,"data":{"name":"fixture"}}')

    marker = "fixture-cookie"
    material = {"lianjia_trusteeship_token": marker}
    store = json.dumps({
        "credential_material_b64": base64.b64encode(
            json.dumps(material).encode()).decode(),
        "employee_principal": "",
    })
    original_read = Path.read_text

    def read(path, *args, **kwargs):
        if str(path).replace("\\", "/") == "/var/lib/crm-connector/credential_store.bin":
            return store
        return original_read(path, *args, **kwargs)

    with tempfile.TemporaryDirectory() as directory:
        out = Path(directory) / "partial.json"
        with patch.object(probe, "MAX_HTTP_ATTEMPTS", 4), \
                patch.object(probe.h, "build_opener", return_value=Successful()), \
                patch.object(probe.time, "sleep", return_value=None), \
                patch.object(Path, "read_text", read), \
                patch.object(probe.sys, "argv", ["probe", "--out", str(out)]), \
                contextlib.redirect_stdout(io.StringIO()) as stdout:
            result = probe.main()
        text = original_read(out, encoding="utf-8")
        data = json.loads(text)
        assert result == 2
        assert data["aborted"]["reason"] == "http attempt budget exhausted"
        assert data["aborted"]["case"].endswith("-employee")
        assert data["credential_state"]["accessed"] is True
        assert data["logical_cases"] == len(data["records"]) == 4
        assert data["request_attempts"] == data["budget"]["http_attempts_used"] == len(calls) == 4
        assert data["incomplete_case_http_attempts"] == 0
        assert marker not in text + stdout.getvalue()


def redirect_abort_preserves_partial_attempt_count():
    calls = []

    class Redirecting:
        def open(self, request, timeout):
            calls.append(request.full_url)
            return Response(302, location=(
                "https://trusteeship.link.lianjia.com/partial/" + str(len(calls))))

    with tempfile.TemporaryDirectory() as directory:
        out = Path(directory) / "redirect-partial.json"
        with patch.object(probe, "MAX_HTTP_ATTEMPTS", 2), \
                patch.object(probe.h, "build_opener", return_value=Redirecting()), \
                patch.object(probe.time, "sleep", return_value=None), \
                patch.object(probe.sys, "argv", ["probe", "--out", str(out)]), \
                contextlib.redirect_stdout(io.StringIO()):
            result = probe.main()
        data = json.loads(out.read_text(encoding="utf-8"))
        assert result == 2
        assert data["aborted"]["case"].endswith("-anonymous")
        assert data["logical_cases_started"] == 1
        assert data["logical_cases_completed"] == len(data["records"]) == 0
        assert data["request_attempts"] == data["incomplete_case_http_attempts"] == len(calls) == 2
        assert data["credential_state"]["accessed"] is False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out")
    args = parser.parse_args()
    tests = [redirect_budget_stops_before_transport,
             employee_budget_abort_keeps_evidence,
             redirect_abort_preserves_partial_attempt_count]
    results = []
    for test in tests:
        try:
            test()
            results.append({"case": test.__name__, "passed": True})
        except Exception as exc:
            results.append({"case": test.__name__, "passed": False,
                            "error_class": type(exc).__name__})
    payload = {"probe": "six-none-budget-offline-regression", "total": len(results),
               "passed": sum(r["passed"] for r in results),
               "failed": sum(not r["passed"] for r in results),
               "real_network_requests": 0, "records": results}
    if args.out:
        probe.h.write_evidence(Path(args.out), payload)
    print(json.dumps(payload, ensure_ascii=True))
    return 1 if payload["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())

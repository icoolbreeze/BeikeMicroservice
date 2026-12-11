from unittest.mock import patch

from fastapi.testclient import TestClient

from app.infrastructure.settings import Settings
from app.main import create_app


def test_archive_status_timeout_is_504(tmp_path) -> None:
    app = create_app(Settings(storage_dir=tmp_path, crm_connector_base_url="http://127.0.0.1:1"))
    with patch("app.main.urlopen", side_effect=TimeoutError("timed out")):
        with TestClient(app) as client:
            response = client.get("/api/v1/archive/rental/status")
    assert response.status_code == 504
    assert response.text == "crm connector timeout"

def test_new_dashboard_proxy_routes_and_query_whitelist(tmp_path) -> None:
    import io
    import json
    calls = []
    class Reply(io.BytesIO):
        status = 200
        headers = {"Content-Type": "application/json"}
    def upstream(req, timeout):
        calls.append((req.full_url, timeout))
        return Reply(json.dumps({"available": True}).encode())
    app = create_app(Settings(storage_dir=tmp_path, crm_connector_base_url="http://127.0.0.1:8020"))
    with patch("app.main.urlopen", side_effect=upstream), TestClient(app) as client:
        for path in ("/api/v1/archive/rental/dashboard", "/api/v1/archive/sale/dashboard",
                     "/api/v1/archive/vision/status"):
            response = client.get(path)
            assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        response = client.get("/api/v1/archive/rental/issues?status=failed&page=2&page_size=20&secret=discard")
        assert response.status_code == 200
        assert "page=2" in calls[-1][0] and "secret" not in calls[-1][0]
        assert all(timeout == 10 for _, timeout in calls)
        assert client.get("/api/v1/archive/unknown/dashboard").status_code == 404


def test_new_dashboard_timeout_is_504(tmp_path) -> None:
    app = create_app(Settings(storage_dir=tmp_path, crm_connector_base_url="http://127.0.0.1:8020"))
    with patch("app.main.urlopen", side_effect=TimeoutError("timed out")), TestClient(app) as client:
        response = client.get("/api/v1/archive/vision/status")
    assert response.status_code == 504


def test_8080_never_proxies_client_map_admin_routes(tmp_path) -> None:
    app = create_app(Settings(storage_dir=tmp_path, crm_connector_base_url="http://127.0.0.1:8020"))
    with patch("app.main.urlopen") as mock_urlopen, TestClient(app) as client:
        endpoints = (
            ("GET", "/api/v1/archive/client-map/status"),
            ("POST", "/api/v1/archive/client-map/rebuild-index"),
            ("GET", "/api/v1/archive/client-map/collections"),
            ("GET", "/api/v1/archive/client-map/collections/TEST1234/qr"),
            ("POST", "/api/v1/archive/client-map/collections"),
            ("PATCH", "/api/v1/archive/client-map/collections/ABCD2345"),
            ("POST", "/api/v1/archive/client-map/resolve-codes"),
        )
        for method, path in endpoints:
            resp = client.request(method, path)
            assert resp.status_code in (404, 405), f"{method} {path} unexpectedly returned {resp.status_code}"
        mock_urlopen.assert_not_called()



def test_8080_never_proxies_live_map_routes(tmp_path) -> None:
    app = create_app(Settings(storage_dir=tmp_path, crm_connector_base_url="http://127.0.0.1:8020"))
    with patch("app.main.urlopen") as mock_urlopen, TestClient(app) as client:
        routes = (
            ("GET", "/api/v1/internal/live-map/health", None),
            ("POST", "/api/v1/internal/live-map/bubbles", {"biz_type": "rental"}),
            ("POST", "/api/v1/internal/live-map/listings", {"biz_type": "rental"}),
            ("POST", "/api/v1/internal/live-map/detail", {"public_code": "CD-R-TEST1234"}),
            ("POST", "/api/v1/internal/live-map/listings-by-codes", {"public_codes": ["CD-R-TEST1234"]}),
            ("GET", "/api/v1/internal/live-map/suggest?q=test", None),
        )
        for method, path, payload in routes:
            resp = (
                client.request(method, path, json=payload)
                if payload is not None
                else client.request(method, path)
            )
            assert resp.status_code in (404, 405), (
                f"Expected 404/405 for {method} {path}, got {resp.status_code}"
            )
        mock_urlopen.assert_not_called()

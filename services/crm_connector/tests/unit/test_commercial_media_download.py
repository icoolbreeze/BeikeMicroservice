from __future__ import annotations
from io import BytesIO
import pytest
from app.application import archive_vision as av

class Reply(BytesIO):
    def __enter__(self):
        return self
    def __exit__(self, *args):
        self.close()

@pytest.mark.parametrize("source,expected", [
    ("https://p.ke.com/ke/sample/floor-plan.jpg", "https://p.ke.com/ke/sample/floor-plan.jpg"),
    ("https://p.ke.com/ke/sample/photo.jpg?version=1", "https://p.ke.com/ke/sample/photo.jpg?version=1"),
    ("https://img.ljcdn.com/sample-house", "https://img.ljcdn.com/sample-house.800x.jpg"),
])
def test_commercial_exact_media_and_existing_thumbnail_download(monkeypatch, source, expected):
    calls = []
    content = b"\xff\xd8jpeg-fixture"
    def open_url(request, timeout):
        calls.append(request.full_url)
        return Reply(content)
    monkeypatch.setattr(av.urllib.request, "urlopen", open_url)
    assert av.default_download_image(source) == content
    assert calls == [expected]


def test_commercial_login_html_is_not_an_image(monkeypatch):
    monkeypatch.setattr(av.urllib.request, "urlopen", lambda request, timeout: Reply(b"<html>login</html>"))
    assert av.default_download_image("https://p.ke.com/ke/sample/floor-plan.jpg") is None

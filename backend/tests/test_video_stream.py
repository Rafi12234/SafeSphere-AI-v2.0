"""No real CDN requests: test ticket boundaries and byte-range streaming."""
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from fastapi import FastAPI

from app.comments import attachment_for_view, _video_source
from app.video_stream import make_ticket, read_ticket, stream_video

SETTINGS = SimpleNamespace(jwt_secret="test-secret-only-for-video-tickets-123")
SOURCE = "https://scontent.example.fbcdn.net/video.mp4?oh=signed&oe=123"


def test_ticket_scope_and_validation():
    ticket = make_ticket(SETTINGS, "w", "c", "p", SOURCE)
    assert read_ticket(SETTINGS, ticket, "w", "c", "p") == SOURCE
    for args in [("other", "c", "p"), ("w", "other", "p"), ("w", "c", "other")]:
        with pytest.raises(HTTPException) as e:
            read_ticket(SETTINGS, ticket, *args)
        assert e.value.status_code == 403
    with pytest.raises(HTTPException):
        read_ticket(SETTINGS, "invalid", "w", "c", "p")
    assert _video_source("https://fbcdn.net.evil.example/x.mp4") is None
    assert _video_source("https://scontent.fbcdn.net/x.jpg") is None
    assert _video_source(SOURCE) == SOURCE
    attachment = {"media_type": "video", "source_url": SOURCE}
    result = attachment_for_view(attachment, SETTINGS, "w", "c", "p")
    assert result["playback_url"].startswith("/api/posts/p/video-stream?ticket=")
    assert "playback_url" not in attachment


class RawStream(httpx.SyncByteStream):
    def __iter__(self):
        yield b"0123"


def test_range_stream():
    def upstream(request):
        assert request.headers["range"] == "bytes=0-3"
        assert "cookie" not in request.headers
        assert "referer" not in request.headers
        assert request.url == httpx.URL(SOURCE)
        return httpx.Response(206, headers={"Content-Type": "video/mp4",
            "Content-Length": "4", "Content-Range": "bytes 0-3/10"}, stream=RawStream())
    app = FastAPI()
    @app.get("/")
    def endpoint():
        return stream_video(SOURCE, "bytes=0-3", transport=httpx.MockTransport(upstream))
    with TestClient(app) as client:
        response = client.get("/")
    assert response.status_code == 206
    assert response.content == b"0123"
    assert response.headers["content-range"] == "bytes 0-3/10"
    assert response.headers["cache-control"] == "private, no-store"


@pytest.mark.parametrize("status,headers", [
    (302, {"location": "http://127.0.0.1/"}),
    (403, {}),
    (200, {"content-type": "text/html", "content-length": "4"}),
    (200, {"content-type": "video/mp4", "content-length": "999999999"}),
    (206, {"content-type": "video/mp4", "content-length": "4", "content-range": "bytes 0-3/999999999"}),
])
def test_rejects_bad_upstream(status, headers):
    with pytest.raises(HTTPException):
        stream_video(SOURCE, None, transport=httpx.MockTransport(
            lambda request: httpx.Response(status, headers=headers, stream=RawStream())))


def test_rejects_multiple_ranges():
    with pytest.raises(HTTPException) as e:
        stream_video(SOURCE, "bytes=0-1,3-4")
    assert e.value.status_code == 416

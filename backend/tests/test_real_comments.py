"""Unit tests for live Page comment retrieval; all Meta calls are mocked."""
import pytest

from app import comments
from app.facebook_service import MetaAPIError


def test_comment_page_uses_stream_filter_and_only_server_token(monkeypatch):
    sent = []

    def fake_get(client, settings, path, token, *, params, page_id=None):
        sent.append((path, token, params.copy()))
        if "after" not in params:
            return {
                "data": [
                    {"id": "111", "message": "প্রথম মন্তব্য", "created_time": "2026-11-20T12:00:00+0000",
                     "from": {"name": "Example User"}},
                    {"id": "112", "message": "A reply with no author info"},
                ],
                "paging": {"next": "https://graph.facebook.com/next?access_token=HIDDEN",
                           "cursors": {"after": "cursor-2"}},
            }
        return {"data": [{"id": "113", "message": "Third comment"}], "paging": {}}

    monkeypatch.setattr(comments, "graph_get", fake_get)
    first = comments.fetch_comment_batch(None, None, "123456_789123", "server-page-token")
    assert len(first["comments"]) == 2
    assert first["comments"][0]["message"] == "প্রথম মন্তব্য"
    assert first["comments"][1]["author_name"] is None
    assert first["next_cursor"] == "cursor-2"
    assert sent[0][0] == "123456_789123/comments"
    assert sent[0][1] == "server-page-token"
    assert sent[0][2]["filter"] == "stream"
    assert sent[0][2]["limit"] == 100
    assert "attachment" in sent[0][2]["fields"].split(",")
    assert "permalink_url" in sent[0][2]["fields"].split(",")
    second = comments.fetch_comment_batch(None, None, "123456_789123", "server-page-token", "cursor-2")
    assert second["next_cursor"] is None
    assert second["comments"][0]["id"] == "113"
    assert sent[1][2]["after"] == "cursor-2"
    assert all("access_token" not in comment for comment in first["comments"])


@pytest.mark.parametrize("bad_id", ["../../me", "123/comments", "some-username", "", "demo:post"])
def test_rejects_untrusted_graph_paths(bad_id):
    with pytest.raises(MetaAPIError):
        comments.fetch_comment_batch(None, None, bad_id, "token")


def test_ignores_unusable_comment_records(monkeypatch):
    monkeypatch.setattr(
        comments, "graph_get",
        lambda *args, **kwargs: {
            "data": [{"message": "no id"}, {"id": "11", "message": "Good"}],
            "paging": {"next": "https://graph.facebook.com/next", "cursors": {"after": "token"}},
        },
    )
    result = comments.fetch_comment_batch(None, None, "123456", "token")
    assert [item["id"] for item in result["comments"]] == ["11"]
    assert result["next_cursor"] == "token"


def test_cursor_must_change(monkeypatch):
    monkeypatch.setattr(
        comments, "graph_get",
        lambda *args, **kwargs: {
            "data": [], "paging": {
                "next": "https://graph.facebook.com/next",
                "cursors": {"after": "same"},
            },
        },
    )
    assert comments.fetch_comment_batch(None, None, "123456", "token", "same")["next_cursor"] is None


def test_meta_permission_error_is_propagated_safely(monkeypatch):
    def denied(*args, **kwargs):
        raise MetaAPIError("Your Facebook account lacks the required Page permissions.", 403)
    monkeypatch.setattr(comments, "graph_get", denied)
    with pytest.raises(MetaAPIError) as exc:
        comments.fetch_comment_batch(None, None, "123456", "token")
    assert exc.value.status == 403


def test_photo_and_gif_attachment_normalization():
    photo = comments._comment_record({
        "id": "101", "message": "",
        "attachment": {"type": "photo", "media": {"image": {
            "src": "https://scontent.example.fbcdn.net/photo.jpg", "width": 960, "height": 720}},
            "target": {"id": "99", "url": "https://www.facebook.com/photo.php?fbid=99"}},
        "permalink_url": "https://www.facebook.com/posts/9?comment_id=101",
    })
    assert photo["content_type"] == "image"
    assert photo["attachment"]["width"] == 960
    assert photo["attachment"]["source_url"].endswith("photo.jpg")
    assert photo["permalink"].endswith("101")
    gif = comments._comment_record({
        "id": "102", "message": "caption",
        "attachment": {"type": "animated_image_share", "media": {"image": {
            "src": "https://external.example.fbcdn.net/preview.jpg"}},
            "target": {"url": "https://l.facebook.com/l.php?u=https%3A%2F%2Fmedia1.giphy.com%2Fmedia%2Fexample%2Fgiphy.gif"}},
    })
    assert gif["content_type"] == "mixed"
    assert gif["attachment"]["media_type"] == "gif"
    assert gif["attachment"]["source_url"] == "https://media1.giphy.com/media/example/giphy.gif"


def test_video_preview_does_not_become_playable_source():
    row = comments._comment_record({"id": "103", "attachment": {
        "type": "video", "media": {"image": {"src": "https://scontent.fbcdn.net/thumb.jpg"}},
        "url": "https://www.facebook.com/watch/?v=103"}})
    assert row["content_type"] == "video"
    assert row["attachment"]["source_url"] is None
    assert row["attachment"]["preview_url"].endswith("thumb.jpg")


@pytest.mark.parametrize("url", [
    "javascript:alert(1)", "https://fbcdn.net.evil.example/image.jpg",
    "https://user:password@fbcdn.net/image.jpg",
    "https://fbcdn.net/image.jpg?access_token=secret",
    "http://fbcdn.net/image.jpg",
])
def test_untrusted_attachment_urls_are_not_exposed(url):
    row = comments._comment_record({"id": "104", "attachment": {
        "type": "photo", "media": {"image": {"src": url}}}, "permalink_url": url})
    assert row["attachment"]["preview_url"] is None
    assert row["attachment"]["source_url"] is None
    assert row["permalink"] is None


def test_inline_video_preserves_signed_cdn_source():
    # Synthetic URL matching the observed provider response shape, not a real token.
    source = (
        "https://scontent.example.fbcdn.net/o1/v/t2/f2/m366/example.mp4"
        "?efg=YWJj%3D&vs=abc&oh=example&oe=123&bitrate=957711&tag=dash_h264-basic-gen2_720p"
    )
    row = comments._comment_record({
        "id": "105", "message": "",
        "attachment": {
            "type": "video_inline",
            "media": {"image": {"src": "https://scontent.example.fbcdn.net/thumb.jpg",
                                "width": 720, "height": 405}, "source": source},
            "target": {"id": "123", "url": "https://www.facebook.com/videos/123"},
        },
    })
    assert row["content_type"] == "video"
    assert row["attachment"]["source_url"] == source
    assert row["attachment"]["target_id"] == "123"
    assert row["attachment"]["width"] == 720

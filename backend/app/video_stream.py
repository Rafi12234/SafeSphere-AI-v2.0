"""Short-lived, workspace-bound video tickets and bounded CDN streaming.

The browser never chooses an upstream URL. Only a server-issued encrypted
ticket for an already retrieved, authorized Meta attachment can be used.
"""
import base64
import hashlib
import hmac
import json
import re

import httpx
from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from starlette.background import BackgroundTask
from starlette.responses import Response, StreamingResponse

TICKET_TTL = 1800
MAX_VIDEO_BYTES = 100 * 1024 * 1024
RANGE_RE = re.compile(r"bytes=(?:[0-9]{1,12}-[0-9]{0,12}|-[0-9]{1,12})")
CONTENT_RANGE_RE = re.compile(r"bytes ([0-9]+)-([0-9]+)/([0-9]+)")
PRIVATE_HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}


def _cipher(settings):
    key = hmac.new(settings.jwt_secret.encode(), b"safesphere-video-stream-v1", hashlib.sha256).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def make_ticket(settings, workspace_id, connection_id, post_id, source: str) -> str:
    payload = json.dumps({"w": str(workspace_id), "c": str(connection_id),
                          "p": str(post_id), "u": source}, separators=(",", ":"))
    return _cipher(settings).encrypt(payload.encode()).decode("ascii")


def read_ticket(settings, ticket: str, workspace_id, connection_id, post_id) -> str:
    try:
        data = json.loads(_cipher(settings).decrypt(ticket.encode("ascii"), ttl=TICKET_TTL))
        if (data["w"], data["c"], data["p"]) != tuple(map(str, (workspace_id, connection_id, post_id))):
            raise ValueError("scope mismatch")
        if not isinstance(data["u"], str):
            raise ValueError("invalid source")
        return data["u"]
    except (InvalidToken, ValueError, KeyError, TypeError, UnicodeError):
        raise HTTPException(403, "Invalid or expired video access. Refresh comments.") from None


def stream_video(source: str, range_header: str | None, *, transport=None):
    """Forward only one validated byte range; never follow upstream redirects.

    Caller must validate the CDN URL and authorize the workspace before calling.
    No Meta tokens, cookies, referrer or other incoming headers go upstream.
    """
    if range_header and not RANGE_RE.fullmatch(range_header):
        raise HTTPException(416, "Unsupported video byte range")
    headers = {"Accept": "video/mp4, video/*;q=0.9, application/octet-stream;q=0.5",
               "Accept-Encoding": "identity"}
    if range_header:
        headers["Range"] = range_header
    client = httpx.Client(timeout=httpx.Timeout(20.0, connect=10.0), follow_redirects=False,
                          trust_env=False, transport=transport)
    upstream = None

    def close():
        try:
            if upstream is not None:
                upstream.close()
        finally:
            client.close()

    try:
        upstream = client.send(client.build_request("GET", source, headers=headers), stream=True)
        if upstream.status_code == 416:
            total = upstream.headers.get("content-range", "")
            close()
            response_headers = dict(PRIVATE_HEADERS)
            if re.fullmatch(r"bytes \*/[0-9]+", total):
                response_headers["Content-Range"] = total
            return Response(status_code=416, headers=response_headers)
        if upstream.status_code not in (200, 206):
            raise HTTPException(502, "Video provider rejected the stream. Refresh comments or open the original.")
        content_type = upstream.headers.get("content-type", "").split(";")[0].strip().lower()
        if content_type not in ("video/mp4", "video/quicktime", "video/webm", "application/octet-stream"):
            raise HTTPException(502, "Video provider did not return supported media.")
        if upstream.headers.get("content-encoding", "identity").lower() != "identity":
            raise HTTPException(502, "Unexpected video encoding.")
        raw_length = upstream.headers.get("content-length", "")
        if not raw_length.isascii() or not raw_length.isdecimal() or len(raw_length) > 12:
            raise HTTPException(502, "Video provider did not report a valid size.")
        length = int(raw_length)
        if not 0 < length <= MAX_VIDEO_BYTES:
            raise HTTPException(413, "Video exceeds the playback size limit.")
        response_headers = {**PRIVATE_HEADERS, "Content-Length": str(length)}
        if upstream.status_code == 206:
            match = CONTENT_RANGE_RE.fullmatch(upstream.headers.get("content-range", ""))
            if not match:
                raise HTTPException(502, "Invalid video range response.")
            start, end, total = map(int, match.groups())
            if not (0 <= start <= end < total <= MAX_VIDEO_BYTES and end - start + 1 == length):
                raise HTTPException(502, "Invalid or oversized video range.")
            response_headers["Content-Range"] = f"bytes {start}-{end}/{total}"
            response_headers["Accept-Ranges"] = "bytes"
        elif upstream.headers.get("accept-ranges", "").lower() == "bytes":
            response_headers["Accept-Ranges"] = "bytes"

        def chunks():
            remaining = length
            try:
                for chunk in upstream.iter_raw(chunk_size=64 * 1024):
                    if len(chunk) > remaining:
                        raise RuntimeError("Video stream exceeded declared size")
                    remaining -= len(chunk)
                    yield chunk
                if remaining:
                    raise RuntimeError("Video stream ended early")
            except httpx.HTTPError:
                raise RuntimeError("Video stream interrupted") from None
            finally:
                close()

        # Some CDN MP4s use octet-stream; the server-authorized URL must be
        # an MP4 path (checked by caller) before using this fallback MIME.
        return StreamingResponse(chunks(), status_code=upstream.status_code,
                                 media_type="video/mp4" if content_type == "application/octet-stream" else content_type,
                                 headers=response_headers, background=BackgroundTask(close))
    except httpx.HTTPError:
        close()
        raise HTTPException(502, "Could not retrieve the video from Meta.") from None
    except BaseException:
        close()
        raise

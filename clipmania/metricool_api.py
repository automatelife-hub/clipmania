"""Minimal client for Metricool's REST API (https://app.metricool.com/api).

Standard library only, built like `buffer_api`. The API token is sent in the `X-Mc-Auth`
header and is never put in an exception message, a repr or a log line. Network access goes
through a transport callable, so tests run with a fake one.

Metricool gives API access on its Advanced and Custom plans. Its errors here are `BufferError`s
(`MetricoolRefusal` is a `BufferRefusal`), so the daily run handles both schedulers the same way.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path

from clipmania.buffer_api import BufferError, BufferRefusal, _retry_after, first_line

ENDPOINT = "https://app.metricool.com/api"
TOKEN_ENV = "METRICOOL_API_TOKEN"
TOKEN_FILE = Path.home() / ".clipmania" / "metricool_api_token.txt"

HTTP_TIMEOUT_S = 300            # Metricool copies the video while it answers a post
REFUSAL_STATUSES = (400, 422)   # Metricool's answer to a post it will not take
MESSAGE_KEYS = ("detail", "message", "error", "title")  # where an error body may carry its text
MESSAGE_LIMIT = 300
# Added to an error that leaves open whether Metricool took the post.
POST_MAY_EXIST = " The post may exist all the same: look at Metricool's planner before running again."

# (method, URL, body or None, headers) -> (status, headers, payload)
Transport = Callable[[str, str, "bytes | None", dict[str, str]], tuple[int, Mapping[str, str], bytes]]


class MetricoolError(BufferError):
    """A failure talking to Metricool. `code` names it; `retry_after` is set on rate limits."""


class MetricoolRefusal(MetricoolError, BufferRefusal):
    """Metricool refused this one post (HTTP 400 or 422). Every other MetricoolError is about
    Metricool, the token or the connection as a whole."""


def load_api_token(path: Path | None = None, env: Mapping[str, str] | None = None) -> str:
    """The Metricool API token: the environment variable first, then the token file."""
    env = os.environ if env is None else env
    path = TOKEN_FILE if path is None else Path(path)
    token = first_line(path, env.get(TOKEN_ENV))
    if token:
        return token
    raise MetricoolError(
        f"No Metricool API token. Save the token in {path} or set {TOKEN_ENV}.", code="NO_KEY")


def _urllib_transport(method: str, url: str, body: bytes | None,
                      headers: dict[str, str]) -> tuple[int, Mapping[str, str], bytes]:
    request = urllib.request.Request(
        url, data=body, method=method, headers={"User-Agent": "clipmania", **headers})
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_S) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as err:
        # 400, 401, 429 and the like carry a body worth reading: return them like a 200.
        with err:
            return err.code, err.headers, err.read()


class MetricoolClient:
    def __init__(self, token: str, *, transport: Transport | None = None,
                 sleep: Callable[[float], None] = time.sleep, max_wait_s: float = 900):
        if not token or not all(0x21 <= ord(c) <= 0x7E for c in token):
            # Never echo the token, not even a part of it.
            raise MetricoolError(
                "The Metricool API token is empty or has a character that cannot be part of a token "
                f"(only printable ASCII without spaces is allowed). Save a clean token in {TOKEN_FILE} "
                f"or set {TOKEN_ENV}.", code="NO_KEY")
        self._token = token
        self._transport = transport or _urllib_transport
        self._sleep = sleep
        self._max_wait_s = max_wait_s

    def __repr__(self) -> str:
        return "MetricoolClient()"

    def _detail(self, parsed: object, raw: bytes) -> str:
        """Metricool's own words from an error body, without the token, cut to MESSAGE_LIMIT.

        The body's message field when it has one; else the body as it came, since its shape is
        not documented and those words are what a person needs to fix the request.
        """
        text = ""
        if isinstance(parsed, dict):
            text = next((value for key in MESSAGE_KEYS
                         if isinstance(value := parsed.get(key), str) and value.strip()), "")
        if not text:
            text = " ".join(bytes(raw or b"").decode("utf-8", "replace").split())
        return text.strip().replace(self._token, "***")[:MESSAGE_LIMIT]

    def _request(self, method: str, path: str, params: dict[str, str], payload: dict | None = None,
                 refusals: tuple[int, ...] = (), unclear: str = "") -> dict:
        """Send one request and return the JSON object of the answer.

        A status in `refusals` raises MetricoolRefusal; every other failure a plain MetricoolError.
        `unclear` is added to the errors that leave open whether Metricool did what was asked: no
        answer at all, and an answer that says success but cannot be read.
        """
        url = f"{ENDPOINT}{path}?{urllib.parse.urlencode(params)}"
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        headers = {"X-Mc-Auth": self._token, "Content-Type": "application/json"}
        for attempt in (0, 1):
            try:
                status, reply_headers, raw = self._transport(method, url, body, headers)
            except Exception as err:
                # Some of these carry the header values in their text, so only the type name is kept.
                raise MetricoolError(f"Could not reach Metricool ({type(err).__name__}).{unclear}",
                                     code="NETWORK") from None
            try:
                parsed = json.loads(raw)
            except (ValueError, TypeError):
                parsed = None
            detail = self._detail(parsed, raw) if status >= 400 else ""

            if status == 429:
                wait = _retry_after(reply_headers)
                if attempt == 0 and wait <= self._max_wait_s:
                    self._sleep(wait)
                    continue
                raise MetricoolError(
                    f"Metricool rate limit: {detail or 'too many requests'} (retry after {wait:g} s).",
                    code="RATE_LIMIT_EXCEEDED", retry_after=wait)
            if status == 401:
                raise MetricoolError("Metricool rejected the API token (HTTP 401).", code="UNAUTHORIZED")
            if status == 403:
                raise MetricoolError(
                    "Metricool refused access (HTTP 403): the token has no access to this brand, or "
                    "the plan has no API access.", code="FORBIDDEN")
            if status in refusals:
                raise MetricoolRefusal(
                    f"Metricool did not take the post (HTTP {status}): {detail or 'no message'}",
                    code=f"HTTP_{status}")
            if status >= 400:
                raise MetricoolError(f"Metricool answered HTTP {status}" + (f": {detail}" if detail else "."),
                                     code=f"HTTP_{status}")
            if not isinstance(parsed, dict):
                raise MetricoolError(
                    f"Metricool answered HTTP {status} with a body that is not a JSON object.{unclear}",
                    code=f"HTTP_{status}")
            return parsed
        raise AssertionError("unreachable")  # pragma: no cover

    def brands(self, user_id: str, blog_id: str | None = None) -> list[dict]:
        """The account's Metricool brands. Each row has `id` (the blog ID) and `networksData`,
        whose `<network>Data` values name the connected accounts."""
        params = {"userId": user_id}
        if blog_id:
            params["blogId"] = blog_id
        data = self._request("GET", "/v2/settings/brands", params).get("data")
        if not isinstance(data, list):
            raise MetricoolError("Metricool's brand list could not be read (the answer has no `data` list).",
                                 code="BAD_ANSWER")
        return [row for row in data if isinstance(row, dict)]

    def create_video_post(self, user_id: str, blog_id: str, network: str, text: str, video_url: str,
                          due: datetime, network_data: dict | None = None) -> str:
        """Schedule one video post on one network for `due` (must carry a time zone). Returns the post ID.

        Metricool copies the video from `video_url` during the request, so the URL must be public.
        """
        if due.tzinfo is None or due.utcoffset() is None:
            raise ValueError("due must be a timezone-aware datetime")
        payload = {
            "publicationDate": {"dateTime": due.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),
                                "timezone": "UTC"},
            "text": text,
            "providers": [{"network": network}],
            "media": [video_url],
            "saveExternalMediaFiles": True,
            "autoPublish": True,
            "draft": False,
            f"{network}Data": dict(network_data or {}),
        }
        answer = self._request("POST", "/v2/scheduler/posts", {"blogId": blog_id, "userId": user_id},
                               payload, REFUSAL_STATUSES, unclear=POST_MAY_EXIST)
        post = answer["data"] if isinstance(answer.get("data"), dict) else answer
        post_id = post.get("id")
        if post_id is None or post_id == "":
            raise MetricoolError(f"Metricool answered without a post ID.{POST_MAY_EXIST}", code="NO_POST_ID")
        if "media" in post and not post["media"]:
            # Metricool skips a video it cannot fetch and schedules the post anyway.
            raise MetricoolError(
                f"Metricool scheduled post {post_id} without its video: it could not fetch the video "
                "URL. Delete that post in Metricool.", code="NO_MEDIA")
        return str(post_id)

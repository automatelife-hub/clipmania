"""Minimal client for the Buffer GraphQL API (https://api.buffer.com).

Standard library only. The API key is sent as a bearer token and is never put in an
exception message, a repr or a log line. Network access goes through a transport
callable, so tests run with a fake one.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path

ENDPOINT = "https://api.buffer.com"
KEY_ENV = "BUFFER_API_KEY"
KEY_FILE = Path.home() / ".clipmania" / "buffer_api_key.txt"

DEFAULT_RETRY_AFTER_S = 60.0
HTTP_TIMEOUT_S = 60

Transport = Callable[[bytes, dict[str, str]], tuple[int, Mapping[str, str], bytes]]

ORGANIZATIONS_QUERY = "query { account { organizations { id name } } }"
CHANNELS_QUERY = (
    "query Channels($input: ChannelsInput!) "
    "{ channels(input: $input) { id name service isLocked isDisconnected } }"
)
CREATE_POST_MUTATION = (
    "mutation CreatePost($input: CreatePostInput!) "
    "{ createPost(input: $input) { __typename ... on PostActionSuccess { post { id } } "
    "... on MutationError { message } } }"
)


class BufferError(RuntimeError):
    """A failure talking to Buffer. `code` names it; `retry_after` is set on rate limits."""

    def __init__(self, message: str, code: str = "", retry_after: float | None = None):
        super().__init__(message)
        self.code = code
        self.retry_after = retry_after


class BufferRefusal(BufferError):
    """Buffer answered `createPost` with an error type instead of a post: a refusal of this one
    post on this one channel. Every other BufferError is about Buffer or the connection as a whole."""


def first_line(path: Path, env_value: str | None) -> str:
    """The first non-blank line of `env_value`, else of the file at `path`, else an empty string.

    This is how a key or token is read: the environment variable's value first, then the file.
    """
    for line in (env_value or "").splitlines():
        if line.strip():
            return line.strip()
    try:
        raw = Path(path).read_bytes()
    except OSError:
        raw = b""
    # PowerShell's `>` writes UTF-16 with a BOM; Notepad writes UTF-8 with a BOM.
    text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8-sig", "replace")
    for line in text.splitlines():
        if line.strip():
            return line.strip()
    return ""


def load_api_key(path: Path | None = None, env: Mapping[str, str] | None = None) -> str:
    """The Buffer API key: the environment variable first, then the key file."""
    env = os.environ if env is None else env
    path = KEY_FILE if path is None else Path(path)
    key = first_line(path, env.get(KEY_ENV))
    if key:
        return key
    raise BufferError(
        f"No Buffer API key. Save the key in {path} or set {KEY_ENV}.", code="NO_KEY")


def _urllib_transport(body: bytes, headers: dict[str, str]) -> tuple[int, Mapping[str, str], bytes]:
    request = urllib.request.Request(
        ENDPOINT, data=body, method="POST", headers={"User-Agent": "clipmania", **headers})
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_S) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as err:
        # 401, 429 and the like carry a JSON body worth reading: return them like a 200.
        with err:
            return err.code, err.headers, err.read()


def _header(headers: Mapping[str, str], name: str) -> str | None:
    """Case-insensitive header lookup that works for a dict and for urllib's Message."""
    wanted = name.lower()
    for key in headers.keys():
        if str(key).lower() == wanted:
            return headers[key]
    return None


def _retry_after(headers: Mapping[str, str]) -> float:
    try:
        return float(_header(headers, "Retry-After"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return DEFAULT_RETRY_AFTER_S


class BufferClient:
    def __init__(self, api_key: str, *, transport: Transport | None = None,
                 sleep: Callable[[float], None] = time.sleep, max_wait_s: float = 900):
        if not api_key or not all(0x21 <= ord(c) <= 0x7E for c in api_key):
            # Never echo the key, not even a part of it.
            raise BufferError(
                "The Buffer API key is empty or has a character that cannot be part of a key "
                f"(only printable ASCII without spaces is allowed). Save a clean key in {KEY_FILE} "
                f"or set {KEY_ENV}.", code="NO_KEY")
        self._api_key = api_key
        self._transport = transport or _urllib_transport
        self._sleep = sleep
        self._max_wait_s = max_wait_s

    def __repr__(self) -> str:
        return "BufferClient()"

    def _send(self, query: str, variables: dict) -> tuple[int, Mapping[str, str], dict | None]:
        body = json.dumps({"query": query, "variables": variables}).encode("utf-8")
        headers = {"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"}
        try:
            status, reply_headers, payload = self._transport(body, headers)
        except Exception as err:
            # OSError (URLError, timeouts), http.client errors, ValueError on a bad header... Some of
            # these carry the Authorization value in their text, so only the type name is kept.
            raise BufferError(f"Could not reach Buffer ({type(err).__name__}).", code="NETWORK") from None
        try:
            parsed = json.loads(payload)
        except (ValueError, TypeError):
            parsed = None
        return status, reply_headers, parsed if isinstance(parsed, dict) else None

    def execute(self, query: str, variables: dict | None = None) -> dict:
        """Run one GraphQL operation and return its `data` object."""
        variables = variables or {}
        for attempt in (0, 1):
            status, headers, parsed = self._send(query, variables)
            errors = (parsed or {}).get("errors") or []
            first = errors[0] if errors and isinstance(errors[0], dict) else {}
            code = (first.get("extensions") or {}).get("code") or ("GRAPHQL" if errors else "")
            message = first.get("message") or ""

            if status == 429 or code == "RATE_LIMIT_EXCEEDED":
                wait = _retry_after(headers)
                if attempt == 0 and wait <= self._max_wait_s:
                    self._sleep(wait)
                    continue
                raise BufferError(
                    f"Buffer rate limit: {message or 'too many requests'} (retry after {wait:g} s).",
                    code="RATE_LIMIT_EXCEEDED", retry_after=wait)
            if parsed is None:
                raise BufferError(f"Buffer answered HTTP {status} with a body that is not JSON.",
                                  code=f"HTTP_{status}")
            if errors:
                raise BufferError(f"Buffer error: {message or 'unknown error'}", code=code)
            if status >= 400:
                raise BufferError(f"Buffer answered HTTP {status}.", code=f"HTTP_{status}")
            data = parsed.get("data")
            return data if isinstance(data, dict) else {}
        raise AssertionError("unreachable")  # pragma: no cover

    def channels(self) -> dict[str, dict]:
        """Every channel of every organization of the account, by channel ID."""
        found: dict[str, dict] = {}
        organizations = self.execute(ORGANIZATIONS_QUERY).get("account", {}).get("organizations", [])
        for org in organizations:
            data = self.execute(CHANNELS_QUERY, {"input": {"organizationId": org["id"]}})
            for ch in data.get("channels", []):
                found[ch["id"]] = {k: ch.get(k) for k in ("id", "name", "service", "isLocked", "isDisconnected")}
        return found

    def create_video_post(self, channel_id: str, text: str, video_url: str, due: datetime,
                          metadata: dict | None = None) -> str:
        """Schedule one video post for `due` (must carry a time zone). Returns the post ID."""
        if due.tzinfo is None or due.utcoffset() is None:
            raise ValueError("due must be a timezone-aware datetime")
        post_input: dict = {
            "channelId": channel_id,
            "text": text,
            "schedulingType": "automatic",
            "mode": "customScheduled",
            "dueAt": due.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "assets": [{"video": {"url": video_url}}],
        }
        if metadata:
            post_input["metadata"] = metadata
        result = self.execute(CREATE_POST_MUTATION, {"input": post_input}).get("createPost") or {}
        post = result.get("post")
        if isinstance(post, dict) and post.get("id"):
            return post["id"]
        kind = result.get("__typename") or "UnknownError"
        raise BufferRefusal(f"Buffer did not create the post ({kind}): {result.get('message') or 'no message'}",
                            code=kind)

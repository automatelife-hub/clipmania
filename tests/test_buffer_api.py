"""Tests for clipmania.buffer_api. No test here touches the network."""

import http.client
import json
import traceback
from pathlib import Path
from datetime import datetime, timedelta, timezone

import pytest

from clipmania.buffer_api import BufferClient, BufferError, BufferRefusal, load_api_key


class FakeTransport:
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def __call__(self, body, headers):
        self.calls.append((json.loads(body), headers))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        status, reply_headers, payload = reply
        return status, reply_headers, payload if isinstance(payload, bytes) else json.dumps(payload).encode()


SECRET = "k3y-" + "secret"  # built in two parts so that no traceback source line spells it


def ok(data):
    return (200, {}, {"data": data})


RATE = (429, {"Retry-After": "7"},
        {"errors": [{"message": "Too many requests", "extensions": {"code": "RATE_LIMIT_EXCEEDED"}}]})


class TestApiKey:
    def test_environment_wins_over_the_file(self, tmp_path):
        f = tmp_path / "key.txt"
        f.write_text("from-file", encoding="utf-8")
        assert load_api_key(f, env={"BUFFER_API_KEY": " from-env "}) == "from-env"

    def test_notepad_bom_and_newline_are_stripped(self, tmp_path):
        f = tmp_path / "key.txt"
        f.write_bytes(b"\xef\xbb\xbfabc123\r\n")
        assert load_api_key(f, env={}) == "abc123"

    def test_powershell_utf16_file_is_read(self, tmp_path):
        f = tmp_path / "key.txt"
        f.write_bytes("abc123\r\n".encode("utf-16"))
        assert load_api_key(f, env={}) == "abc123"

    @pytest.mark.parametrize("content", [None, b"", b"  \r\n"])
    def test_missing_or_empty_key_names_the_file(self, tmp_path, content):
        f = tmp_path / "buffer_api_key.txt"
        if content is not None:
            f.write_bytes(content)
        with pytest.raises(BufferError) as err:
            load_api_key(f, env={})
        assert err.value.code == "NO_KEY" and "buffer_api_key.txt" in str(err.value)


class TestExecute:
    def test_sends_the_key_as_a_bearer_token_and_returns_data(self):
        t = FakeTransport(ok({"x": 1}))
        assert BufferClient("k3y", transport=t).execute("query { x }") == {"x": 1}
        body, headers = t.calls[0]
        assert headers["Authorization"] == "Bearer k3y" and headers["Content-Type"] == "application/json"
        assert body == {"query": "query { x }", "variables": {}}

    def test_rate_limit_waits_once_then_retries(self):
        t, slept = FakeTransport(RATE, ok({"x": 1})), []
        assert BufferClient("k3y", transport=t, sleep=slept.append).execute("q") == {"x": 1}
        assert slept == [7.0]

    def test_second_rate_limit_is_an_error(self):
        t, slept = FakeTransport(RATE, RATE), []
        with pytest.raises(BufferError) as err:
            BufferClient("k3y", transport=t, sleep=slept.append).execute("q")
        assert err.value.code == "RATE_LIMIT_EXCEEDED" and err.value.retry_after == 7.0 and len(t.calls) == 2

    def test_long_wait_is_not_slept(self):
        t, slept = FakeTransport((429, {"Retry-After": "5000"}, RATE[2])), []
        with pytest.raises(BufferError) as err:
            BufferClient("k3y", transport=t, sleep=slept.append).execute("q")
        assert slept == [] and err.value.retry_after == 5000.0

    def test_retry_after_header_is_found_whatever_its_letter_case(self):
        reply = (429, {"retry-after": "3"}, RATE[2])
        t, slept = FakeTransport(reply, ok({"x": 1})), []
        BufferClient("k3y", transport=t, sleep=slept.append).execute("q")
        assert slept == [3.0]

    @pytest.mark.parametrize("reply,code", [
        ((401, {}, {"errors": [{"message": "Not authorized", "extensions": {"code": "UNAUTHORIZED"}}]}), "UNAUTHORIZED"),
        ((200, {}, {"data": None, "errors": [{"message": "No access", "extensions": {"code": "FORBIDDEN"}}]}), "FORBIDDEN"),
        ((200, {}, {"data": None, "errors": [{"message": "Query exceeds maximum allowed complexity."}]}), "GRAPHQL"),
        ((502, {}, b"<html>bad gateway</html>"), "HTTP_502"),
        (OSError("connection reset"), "NETWORK"),
    ])
    def test_failures_become_buffer_errors_without_the_key(self, reply, code):
        with pytest.raises(BufferError) as err:
            BufferClient("k3y-secret", transport=FakeTransport(reply)).execute("q")
        assert err.value.code == code and "k3y-secret" not in str(err.value)

    def test_the_key_is_not_in_repr_or_in_a_network_error_cause(self):
        client = BufferClient("k3y-secret", transport=FakeTransport(OSError("k3y-secret refused")))
        assert "k3y-secret" not in repr(client)
        with pytest.raises(BufferError) as err:
            client.execute("q")
        assert "k3y-secret" not in repr(err.value) and "k3y-secret" not in str(err.value)
        assert err.value.__suppress_context__ is True
        assert "k3y-secret" not in "".join(traceback.format_exception(err.value))

    @pytest.mark.parametrize("raised", [
        ValueError("Invalid header value b'Bearer " + SECRET + "'"),
        UnicodeEncodeError("ascii", SECRET, 0, 1, "ordinal not in range"),
        http.client.IncompleteRead(SECRET.encode()),
    ])
    def test_any_transport_exception_becomes_a_network_error(self, raised):
        with pytest.raises(BufferError) as err:
            BufferClient(SECRET, transport=FakeTransport(raised)).execute("q")
        assert err.value.code == "NETWORK" and type(raised).__name__ in str(err.value)
        assert SECRET not in "".join(traceback.format_exception(err.value))


class TestKeyValidation:
    @pytest.mark.parametrize("key", ["abc\nSECRET", "abc\rdef", "ab cd", "ab​cd", "“abc”", ""])
    def test_key_with_a_character_outside_printable_ascii_is_refused(self, key):
        with pytest.raises(BufferError) as err:
            BufferClient(key, transport=FakeTransport())
        assert err.value.code == "NO_KEY"
        assert "SECRET" not in str(err.value) and "abc" not in str(err.value)

    def test_environment_value_takes_its_first_non_blank_line_only(self):
        assert load_api_key(Path("missing.txt"), env={"BUFFER_API_KEY": "abc\nSECRET"}) == "abc"


class TestChannels:
    def test_channels_of_every_organization(self):
        row = {"name": "A", "service": "youtube", "isLocked": False, "isDisconnected": False}
        t = FakeTransport(ok({"account": {"organizations": [{"id": "o1", "name": "One"}, {"id": "o2", "name": "Two"}]}}),
                          ok({"channels": [{"id": "c1", **row}]}),
                          ok({"channels": [{"id": "c2", **row, "service": "tiktok", "isLocked": True}]}))
        got = BufferClient("k3y", transport=t).channels()
        assert set(got) == {"c1", "c2"} and got["c2"]["isLocked"] is True and got["c1"]["service"] == "youtube"
        assert t.calls[1][0]["variables"] == {"input": {"organizationId": "o1"}}


class TestCreateVideoPost:
    DUE = datetime(2026, 12, 2, 9, 30, tzinfo=timezone(timedelta(hours=-5)))
    META = {"youtube": {"type": "short", "title": "T", "categoryId": "20"}}

    def test_input_of_a_scheduled_video_post(self):
        t = FakeTransport(ok({"createPost": {"__typename": "PostActionSuccess", "post": {"id": "p1"}}}))
        client = BufferClient("k3y", transport=t)
        assert client.create_video_post("c1", "hello", "https://example.test/a.mp4", self.DUE, self.META) == "p1"
        body = t.calls[0][0]
        assert "createPost(input: $input)" in body["query"] and "MutationError" in body["query"]
        assert body["variables"]["input"] == {
            "channelId": "c1", "text": "hello", "schedulingType": "automatic", "mode": "customScheduled",
            "dueAt": "2026-12-02T14:30:00.000Z",
            "assets": [{"video": {"url": "https://example.test/a.mp4"}}],
            "metadata": self.META,
        }

    def test_no_metadata_key_without_metadata(self):
        t = FakeTransport(ok({"createPost": {"__typename": "PostActionSuccess", "post": {"id": "p2"}}}))
        BufferClient("k3y", transport=t).create_video_post("c1", "hi", "https://example.test/a.mp4", self.DUE)
        assert "metadata" not in t.calls[0][0]["variables"]["input"]

    def test_refusal_carries_buffers_type_and_message(self):
        t = FakeTransport(ok({"createPost": {"__typename": "LimitReachedError", "message": "Queue limit reached"}}))
        with pytest.raises(BufferError) as err:
            BufferClient("k3y", transport=t).create_video_post("c1", "hi", "https://example.test/a.mp4", self.DUE)
        assert err.value.code == "LimitReachedError" and "Queue limit reached" in str(err.value)
        assert isinstance(err.value, BufferRefusal)

    def test_transport_level_failures_are_not_refusals(self):
        t = FakeTransport((502, {}, b"<html>bad gateway</html>"))
        with pytest.raises(BufferError) as err:
            BufferClient("k3y", transport=t).create_video_post("c1", "hi", "https://example.test/a.mp4", self.DUE)
        assert err.value.code == "HTTP_502" and not isinstance(err.value, BufferRefusal)

    def test_due_time_without_a_zone_is_refused(self):
        with pytest.raises(ValueError):
            BufferClient("k3y", transport=FakeTransport()).create_video_post(
                "c1", "hi", "https://example.test/a.mp4", datetime(2026, 12, 2, 9, 30))

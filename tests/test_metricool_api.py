"""Tests for clipmania.metricool_api. No test here touches the network."""

import http.client
import json
import traceback
from datetime import datetime, timedelta, timezone

import pytest

from clipmania import metricool_api
from clipmania.buffer_api import BufferError, BufferRefusal, first_line
from clipmania.metricool_api import (
    ENDPOINT, MetricoolClient, MetricoolError, MetricoolRefusal, load_api_token)


class FakeTransport:
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def __call__(self, method, url, body, headers):
        self.calls.append((method, url, None if body is None else json.loads(body), headers))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        status, reply_headers, payload = reply
        return status, reply_headers, payload if isinstance(payload, bytes) else json.dumps(payload).encode()


SECRET = "t0k-" + "secret"  # built in two parts so that no traceback source line spells it
URL = "https://example.test/c.mp4"
DUE = datetime(2026, 12, 2, 9, 30, tzinfo=timezone(timedelta(hours=-5)))
RATE = (429, {"Retry-After": "7"}, {"detail": "Too many requests"})


def created(**fields):
    """Metricool's answer to a post it scheduled."""
    return (200, {}, {"data": {"id": 9001, "media": [URL], **fields}})


def _post(client, network="youtube", data=None):
    return client.create_video_post("77", "501", network, "hello", URL, DUE, data)


class TestDefaultTransport:
    def test_waits_five_minutes_because_metricool_copies_the_video_while_it_answers(self, monkeypatch):
        seen = {}

        class Reply:
            status, headers = 200, {}

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return b"{}"

        def urlopen(request, timeout):
            seen.update(timeout=timeout, method=request.get_method(), url=request.full_url, body=request.data)
            return Reply()

        monkeypatch.setattr(metricool_api.urllib.request, "urlopen", urlopen)
        status, _headers, payload = metricool_api._urllib_transport(
            "POST", "https://example.test/x", b"{}", {"X-Mc-Auth": "tok"})
        assert (status, payload) == (200, b"{}")
        assert seen == {"timeout": 300, "method": "POST", "url": "https://example.test/x", "body": b"{}"}


class TestFirstLine:
    def test_environment_value_wins_and_gives_its_first_non_blank_line(self, tmp_path):
        f = tmp_path / "t.txt"
        f.write_text("from-file", encoding="utf-8")
        assert first_line(f, "\n  from-env \nsecond") == "from-env"

    def test_file_is_read_when_the_environment_has_nothing(self, tmp_path):
        f = tmp_path / "t.txt"
        f.write_bytes(b"\xef\xbb\xbfabc123\r\n")
        assert first_line(f, None) == "abc123" and first_line(f, "  ") == "abc123"

    def test_nothing_anywhere_is_an_empty_string(self, tmp_path):
        assert first_line(tmp_path / "missing.txt", None) == ""


class TestApiToken:
    def test_environment_wins_over_the_file(self, tmp_path):
        f = tmp_path / "token.txt"
        f.write_text("from-file", encoding="utf-8")
        assert load_api_token(f, env={"METRICOOL_API_TOKEN": " from-env "}) == "from-env"

    def test_notepad_bom_and_newline_are_stripped(self, tmp_path):
        f = tmp_path / "token.txt"
        f.write_bytes(b"\xef\xbb\xbfabc123\r\n")
        assert load_api_token(f, env={}) == "abc123"

    def test_powershell_utf16_file_is_read(self, tmp_path):
        f = tmp_path / "token.txt"
        f.write_bytes("abc123\r\n".encode("utf-16"))
        assert load_api_token(f, env={}) == "abc123"

    @pytest.mark.parametrize("content", [None, b"", b"  \r\n"])
    def test_missing_or_empty_token_names_the_file_and_the_variable(self, tmp_path, content):
        f = tmp_path / "metricool_api_token.txt"
        if content is not None:
            f.write_bytes(content)
        with pytest.raises(MetricoolError) as err:
            load_api_token(f, env={})
        assert err.value.code == "NO_KEY"
        assert "metricool_api_token.txt" in str(err.value) and "METRICOOL_API_TOKEN" in str(err.value)

    def test_errors_are_buffer_errors_so_the_daily_run_handles_both_schedulers_alike(self):
        assert issubclass(MetricoolError, BufferError) and not issubclass(MetricoolError, BufferRefusal)
        assert issubclass(MetricoolRefusal, MetricoolError) and issubclass(MetricoolRefusal, BufferRefusal)


class TestTokenValidation:
    @pytest.mark.parametrize("token", ["abc\nSECRET", "abc\rdef", "ab cd", "ab​cd", "“abc”", ""])
    def test_token_with_a_character_outside_printable_ascii_is_refused(self, token):
        with pytest.raises(MetricoolError) as err:
            MetricoolClient(token, transport=FakeTransport())
        assert err.value.code == "NO_KEY"
        assert "SECRET" not in str(err.value) and "abc" not in str(err.value)

    def test_the_token_is_not_in_repr(self):
        assert SECRET not in repr(MetricoolClient(SECRET, transport=FakeTransport()))


class TestBrands:
    def test_asks_for_the_brand_list_with_the_token_in_the_header(self):
        t = FakeTransport((200, {}, {"data": [{"id": 501, "networksData": {"tiktokData": "chatclipjump"}}]}))
        rows = MetricoolClient("tok", transport=t).brands("77", "501")
        assert rows == [{"id": 501, "networksData": {"tiktokData": "chatclipjump"}}]
        method, url, body, headers = t.calls[0]
        assert method == "GET" and url == f"{ENDPOINT}/v2/settings/brands?userId=77&blogId=501" and body is None
        assert headers["X-Mc-Auth"] == "tok"

    def test_blog_id_is_left_out_when_not_given(self):
        t = FakeTransport((200, {}, {"data": []}))
        assert MetricoolClient("tok", transport=t).brands("77") == []
        assert t.calls[0][1] == f"{ENDPOINT}/v2/settings/brands?userId=77"

    @pytest.mark.parametrize("answer", [{}, {"data": None}, {"data": {"id": 501}}])
    def test_answer_without_a_list_of_brands_is_an_error(self, answer):
        with pytest.raises(MetricoolError) as err:
            MetricoolClient("tok", transport=FakeTransport((200, {}, answer))).brands("77")
        assert err.value.code == "BAD_ANSWER"

    def test_rejected_token_is_unauthorized(self):
        t = FakeTransport((401, {}, {"detail": "User not authenticated"}))
        with pytest.raises(MetricoolError) as err:
            MetricoolClient(SECRET, transport=t).brands("77")
        assert err.value.code == "UNAUTHORIZED" and SECRET not in str(err.value)


class TestCreateVideoPost:
    def test_body_of_a_scheduled_video_post(self):
        t = FakeTransport(created())
        client = MetricoolClient("tok", transport=t)
        assert _post(client, "youtube", {"title": "T", "type": "short"}) == "9001"
        method, url, body, headers = t.calls[0]
        assert method == "POST" and url == f"{ENDPOINT}/v2/scheduler/posts?blogId=501&userId=77"
        assert headers["X-Mc-Auth"] == "tok" and headers["Content-Type"] == "application/json"
        assert body == {
            "publicationDate": {"dateTime": "2026-12-02T14:30:00", "timezone": "UTC"},
            "text": "hello",
            "providers": [{"network": "youtube"}],
            "media": [URL],
            "saveExternalMediaFiles": True,
            "autoPublish": True,
            "draft": False,
            "youtubeData": {"title": "T", "type": "short"},
        }

    def test_network_data_is_sent_empty_when_there_is_none(self):
        t = FakeTransport(created())
        _post(MetricoolClient("tok", transport=t), "tiktok")
        body = t.calls[0][2]
        assert body["tiktokData"] == {} and body["providers"] == [{"network": "tiktok"}]
        assert "youtubeData" not in body

    @pytest.mark.parametrize("answer,post_id", [
        ({"id": "abc", "media": [URL]}, "abc"),   # the post itself, without a `data` wrapper
        ({"data": {"id": 5}}, "5"),               # an answer that does not echo the media
    ])
    def test_post_id_is_found_in_either_answer_shape(self, answer, post_id):
        assert _post(MetricoolClient("tok", transport=FakeTransport((200, {}, answer)))) == post_id

    @pytest.mark.parametrize("status", [400, 422])
    @pytest.mark.parametrize("body", [{"detail": "Text is required"}, {"message": "Text is required"},
                                      {"error": "Text is required"}, {"title": "Text is required"}])
    def test_post_metricool_will_not_take_is_a_refusal_with_its_message(self, status, body):
        with pytest.raises(MetricoolError) as err:
            _post(MetricoolClient("tok", transport=FakeTransport((status, {}, body))))
        assert isinstance(err.value, MetricoolRefusal) and isinstance(err.value, BufferRefusal)
        assert err.value.code == f"HTTP_{status}" and "Text is required" in str(err.value)

    def test_refusal_without_a_readable_message_still_names_the_status(self):
        with pytest.raises(MetricoolRefusal) as err:
            _post(MetricoolClient("tok", transport=FakeTransport((400, {}, b"<html>bad</html>"))))
        assert err.value.code == "HTTP_400" and "400" in str(err.value)

    @pytest.mark.parametrize("reply,code", [
        ((401, {}, {"detail": "User not authenticated"}), "UNAUTHORIZED"),
        ((403, {}, {"status": "FORBIDDEN", "code": "403", "title": "Forbidden", "detail": "no"}), "FORBIDDEN"),
        ((404, {}, {"detail": "Not found"}), "HTTP_404"),
        ((502, {}, b"<html>bad gateway</html>"), "HTTP_502"),
        ((200, {}, b"<html>ok?</html>"), "HTTP_200"),
        ((200, {}, [1, 2]), "HTTP_200"),
        (OSError("connection reset"), "NETWORK"),
    ])
    def test_everything_else_is_an_error_about_metricool_as_a_whole(self, reply, code):
        with pytest.raises(MetricoolError) as err:
            _post(MetricoolClient(SECRET, transport=FakeTransport(reply)))
        assert err.value.code == code and not isinstance(err.value, BufferRefusal)
        assert SECRET not in str(err.value)

    def test_forbidden_says_what_to_check(self):
        with pytest.raises(MetricoolError) as err:
            _post(MetricoolClient("tok", transport=FakeTransport((403, {}, {"detail": "Forbidden"}))))
        assert "plan" in str(err.value) and "brand" in str(err.value)

    @pytest.mark.parametrize("answer", [{"data": {"media": [URL]}}, {"data": {"id": None}}, {"data": {"id": ""}}, {}])
    def test_answer_without_a_post_id_stops_the_run(self, answer):
        with pytest.raises(MetricoolError) as err:
            _post(MetricoolClient("tok", transport=FakeTransport((200, {}, answer))))
        assert err.value.code == "NO_POST_ID" and not isinstance(err.value, BufferRefusal)

    def test_post_scheduled_without_its_video_stops_the_run_and_names_the_post(self):
        with pytest.raises(MetricoolError) as err:
            _post(MetricoolClient("tok", transport=FakeTransport(created(media=[]))))
        assert err.value.code == "NO_MEDIA" and "9001" in str(err.value)
        assert not isinstance(err.value, BufferRefusal)

    def test_rate_limit_waits_once_then_retries(self):
        t, slept = FakeTransport(RATE, created()), []
        assert _post(MetricoolClient("tok", transport=t, sleep=slept.append)) == "9001"
        assert slept == [7.0] and len(t.calls) == 2

    def test_second_rate_limit_is_an_error(self):
        t, slept = FakeTransport(RATE, RATE), []
        with pytest.raises(MetricoolError) as err:
            _post(MetricoolClient("tok", transport=t, sleep=slept.append))
        assert err.value.code == "RATE_LIMIT_EXCEEDED" and err.value.retry_after == 7.0 and len(t.calls) == 2
        assert not isinstance(err.value, BufferRefusal)

    def test_long_wait_is_not_slept(self):
        t, slept = FakeTransport((429, {"retry-after": "5000"}, {})), []
        with pytest.raises(MetricoolError) as err:
            _post(MetricoolClient("tok", transport=t, sleep=slept.append))
        assert slept == [] and err.value.retry_after == 5000.0

    def test_due_time_without_a_zone_is_refused(self):
        client = MetricoolClient("tok", transport=FakeTransport())
        with pytest.raises(ValueError):
            client.create_video_post("77", "501", "youtube", "hi", URL, datetime(2026, 12, 2, 9, 30))

    @pytest.mark.parametrize("raised", [
        ValueError("Invalid header value b'" + SECRET + "'"),
        UnicodeEncodeError("ascii", SECRET, 0, 1, "ordinal not in range"),
        http.client.IncompleteRead(SECRET.encode()),
    ])
    def test_any_transport_exception_becomes_a_network_error_without_the_token(self, raised):
        with pytest.raises(MetricoolError) as err:
            _post(MetricoolClient(SECRET, transport=FakeTransport(raised)))
        assert err.value.code == "NETWORK" and type(raised).__name__ in str(err.value)
        assert err.value.__suppress_context__ is True
        assert SECRET not in "".join(traceback.format_exception(err.value))

    @pytest.mark.parametrize("reply", [OSError("timed out"), (201, {}, b""), (204, {}, b""),
                                       (200, {}, b"<html>ok</html>")])
    def test_post_whose_outcome_is_unclear_says_it_may_exist(self, reply):
        with pytest.raises(MetricoolError) as err:
            _post(MetricoolClient("tok", transport=FakeTransport(reply)))
        assert "may exist" in str(err.value) and "planner" in str(err.value)
        assert not isinstance(err.value, BufferRefusal)

    def test_brand_list_that_cannot_be_fetched_does_not_talk_about_a_post(self):
        with pytest.raises(MetricoolError) as err:
            MetricoolClient("tok", transport=FakeTransport(OSError("timed out"))).brands("77")
        assert err.value.code == "NETWORK" and "may exist" not in str(err.value)

    @pytest.mark.parametrize("body,needle", [
        ({"detail": [{"msg": "text too long"}]}, "text too long"),
        ({"errors": {"text": "is required"}}, "is required"),
        ({"error": {"message": "bad provider"}}, "bad provider"),
        (b"Unprocessable: no media", "Unprocessable: no media"),
    ])
    def test_error_body_in_an_unknown_shape_is_shown_as_it_came(self, body, needle):
        with pytest.raises(MetricoolRefusal) as err:
            _post(MetricoolClient("tok", transport=FakeTransport((422, {}, body))))
        assert needle in str(err.value) and "no message" not in str(err.value)

    def test_raw_error_body_is_scrubbed_and_cut(self):
        body = (f"token {SECRET} refused " + "x" * 600).encode()
        with pytest.raises(MetricoolRefusal) as err:
            _post(MetricoolClient(SECRET, transport=FakeTransport((400, {}, body))))
        assert SECRET not in str(err.value) and "refused" in str(err.value)
        assert len(str(err.value)) < 400

    def test_a_message_from_metricool_that_repeats_the_token_is_scrubbed(self):
        t = FakeTransport((400, {}, {"detail": f"token {SECRET} may not post"}))
        with pytest.raises(MetricoolRefusal) as err:
            _post(MetricoolClient(SECRET, transport=t))
        assert SECRET not in str(err.value) and "may not post" in str(err.value)

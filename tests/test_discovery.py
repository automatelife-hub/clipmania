"""Tests for clipmania.discovery. No test here touches the network or the real key file."""

import json
import traceback
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import pytest

from clipmania import discovery
from clipmania.discovery import DiscoveryError, LiveStream, SearchConfig

# Built in two parts so that no traceback source line spells a secret.
SECRET_VALUE = "s3c-" + "value"
TOKEN_VALUE = "t0k-" + "value"


def fake_transport(answers):
    """A transport that records each call and pops the next (status, json-able or bytes) answer."""
    answers = list(answers)
    calls = []

    def transport(method, url, headers, body):
        calls.append((method, url, headers, body))
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        status, payload = answer
        return status, payload if isinstance(payload, bytes) else json.dumps(payload).encode()

    transport.calls = calls
    return transport


def query(url):
    return parse_qs(urlsplit(url).query)


def twitch_row(login="jynxzi", **over):
    row = {"user_login": login, "user_name": login.capitalize(), "viewer_count": 81234, "language": "en",
           "game_name": "Rainbow Six Siege", "title": "ranked", "type": "live"}
    row.update(over)
    return row


def kick_row(slug="xqc", **over):
    row = {"slug": slug, "viewer_count": 5000, "language": "en", "category": {"name": "Just Chatting"},
           "stream_title": "hello"}
    row.update(over)
    return row


def stream(login, viewers, *, platform="twitch", language="en", category="Just Chatting", name=None):
    return LiveStream(platform, login, name or login, viewers, language, category, "t")


# ---------------------------------------------------------------- config

def test_load_config_defaults_when_file_is_missing(tmp_path):
    cfg = discovery.load_config(tmp_path / "none.toml")
    assert (cfg.max_streams, cfg.round_hours, cfg.languages, cfg.min_free_gb) == (4, 4.0, ("en",), 50.0)
    assert "riotgames" in cfg.blocked and "Music" in cfg.skip_categories


def test_load_config_reads_min_free_gb(tmp_path):
    f = tmp_path / "discovery.toml"
    f.write_text("min_free_gb = 120\n", encoding="utf-8")
    assert discovery.load_config(f).min_free_gb == 120.0
    f.write_text("min_free_gb = 0\n", encoding="utf-8")
    assert discovery.load_config(f).min_free_gb == 0.0


def test_load_config_refuses_a_file_it_cannot_read(tmp_path, monkeypatch):
    f = tmp_path / "discovery.toml"
    f.write_text('blocked = ["someone"]\n', encoding="utf-8")
    real = discovery.Path.read_bytes

    def refuse(self):
        if self == f:
            raise PermissionError(13, "Access is denied")
        return real(self)

    monkeypatch.setattr(discovery.Path, "read_bytes", refuse)
    with pytest.raises(DiscoveryError) as err:
        discovery.load_config(f)
    assert err.value.code == "BAD_CONFIG"
    assert str(f) in str(err.value)


def test_load_config_reads_values_and_normalises_blocked(tmp_path):
    f = tmp_path / "discovery.toml"
    f.write_text('max_streams = 3\nblocked = ["ESL_CS", "Some Guy"]\nlanguages = ["EN", "Pt"]\n', encoding="utf-8")
    cfg = discovery.load_config(f)
    assert cfg.max_streams == 3 and cfg.blocked == ("eslcs", "someguy") and cfg.round_hours == 4.0
    assert cfg.languages == ("en", "pt")


@pytest.mark.parametrize("text, names", [("max_streams = 0", "max_streams"), ('round_hours = "x"', "round_hours"),
                                         ("languages = []", "languages"), ("blocked = [1]", "blocked"),
                                         ("max_streams = ", "discovery"),
                                         ("round_hours = inf", "round_hours"), ("round_hours = nan", "round_hours"),
                                         ("min_free_gb = -1", "min_free_gb"), ("min_free_gb = inf", "min_free_gb"),
                                         ("min_free_gb = nan", "min_free_gb"), ('min_free_gb = "50"', "min_free_gb"),
                                         ("min_free_gb = true", "min_free_gb"),
                                         ('languages = ["en", ""]', "languages"),
                                         ('skip_category_words = ["slots", "  "]', "skip_category_words"),
                                         ('skip_categories = [""]', "skip_categories"),
                                         ('blocked = ["riotgames", " "]', "blocked")])
def test_load_config_rejects_bad_values(tmp_path, text, names):
    f = tmp_path / "discovery.toml"
    f.write_text(text + "\n", encoding="utf-8")
    with pytest.raises(DiscoveryError) as err:
        discovery.load_config(f)
    assert err.value.code == "BAD_CONFIG"
    assert names in str(err.value)


def test_the_shipped_discovery_toml_equals_the_defaults():
    assert discovery.load_config(discovery.CONFIG_FILE) == discovery.SearchConfig()


# ---------------------------------------------------------------- keys

def write_keys(path, text, encoding="utf-8"):
    path.write_text(text, encoding=encoding)
    return path


KEYS_TEXT = ('[twitch]\nclient_id = "id1"\nclient_secret = "sec1"\n'
             '[kick]\nclient_id = "id2"\nclient_secret = "sec2"\n')


def test_load_keys_reads_both_services_from_the_file(tmp_path):
    f = write_keys(tmp_path / "keys.toml", KEYS_TEXT)
    assert discovery.load_keys(f, env={}) == {"twitch": ("id1", "sec1"), "kick": ("id2", "sec2")}


def test_load_keys_environment_wins_per_service(tmp_path):
    f = write_keys(tmp_path / "keys.toml", KEYS_TEXT)
    env = {"TWITCH_CLIENT_ID": "envid", "TWITCH_CLIENT_SECRET": "envsec"}
    assert discovery.load_keys(f, env=env) == {"twitch": ("envid", "envsec"), "kick": ("id2", "sec2")}


def test_load_keys_missing_file_and_missing_service(tmp_path):
    assert discovery.load_keys(tmp_path / "none.toml", env={}) == {}
    f = write_keys(tmp_path / "keys.toml", '[twitch]\nclient_id = "a"\nclient_secret = "b"\n')
    assert discovery.load_keys(f, env={}) == {"twitch": ("a", "b")}


def test_load_keys_reads_a_utf16_file(tmp_path):
    f = write_keys(tmp_path / "keys.toml", KEYS_TEXT, encoding="utf-16")
    assert discovery.load_keys(f, env={})["kick"] == ("id2", "sec2")


def test_load_keys_reads_a_utf8_bom_file(tmp_path):
    f = write_keys(tmp_path / "keys.toml", KEYS_TEXT, encoding="utf-8-sig")
    assert discovery.load_keys(f, env={})["twitch"] == ("id1", "sec1")


def test_load_keys_rejects_a_bad_value_without_echoing_it(tmp_path):
    f = write_keys(tmp_path / "keys.toml", '[kick]\nclient_id = "ok"\nclient_secret = "abc def ' + SECRET_VALUE + '"\n')
    with pytest.raises(DiscoveryError) as err:
        discovery.load_keys(f, env={})
    assert err.value.code == "BAD_KEYS"
    assert "kick" in str(err.value) and "client_secret" in str(err.value)
    assert SECRET_VALUE not in str(err.value)


def test_load_keys_rejects_an_empty_value(tmp_path):
    f = write_keys(tmp_path / "keys.toml", '[twitch]\nclient_id = ""\nclient_secret = "x"\n')
    with pytest.raises(DiscoveryError) as err:
        discovery.load_keys(f, env={})
    assert err.value.code == "BAD_KEYS" and "client_id" in str(err.value)


def test_load_keys_skips_a_service_left_blank(tmp_path):
    # The template file has empty quotes for both services; one left blank means "not set up".
    f = write_keys(tmp_path / "keys.toml", '[twitch]\nclient_id = "a"\nclient_secret = "b"\n'
                                          '[kick]\nclient_id = ""\nclient_secret = " "\n')
    assert discovery.load_keys(f, env={}) == {"twitch": ("a", "b")}
    f = write_keys(tmp_path / "keys.toml", '[twitch]\nclient_id = ""\nclient_secret = ""\n')
    assert discovery.load_keys(f, env={}) == {}


def test_load_keys_rejects_half_a_pair(tmp_path):
    f = write_keys(tmp_path / "keys.toml", '[twitch]\nclient_id = "only"\n')
    with pytest.raises(DiscoveryError) as err:
        discovery.load_keys(f, env={})
    assert err.value.code == "BAD_KEYS" and "client_secret" in str(err.value)


def test_load_keys_broken_toml_names_only_the_file(tmp_path):
    f = write_keys(tmp_path / "keys.toml", '[twitch]\nclient_id = "' + SECRET_VALUE)
    with pytest.raises(DiscoveryError) as err:
        discovery.load_keys(f, env={})
    assert err.value.code == "BAD_KEYS"
    assert SECRET_VALUE not in str(err.value)
    assert "keys.toml" in str(err.value)
    assert SECRET_VALUE not in "".join(traceback.format_exception(err.value))


# ---------------------------------------------------------------- twitch

def test_twitch_streams_asks_the_official_endpoints():
    transport = fake_transport([(200, {"access_token": "TOK"}), (200, {"data": [twitch_row()]})])
    result = discovery.twitch_streams("ID", "SEC", ["en", "pt", "es"], transport=transport)

    method, url, headers, body = transport.calls[0]
    assert (method, url) == ("POST", discovery.TWITCH_TOKEN_URL)
    assert headers["Content-Type"] == "application/x-www-form-urlencoded"
    form = parse_qs(body.decode())
    assert form == {"client_id": ["ID"], "client_secret": ["SEC"], "grant_type": ["client_credentials"]}

    method, url, headers, body = transport.calls[1]
    assert method == "GET" and url.startswith(discovery.TWITCH_STREAMS_URL + "?") and body is None
    q = query(url)
    assert q["first"] == ["100"] and q["type"] == ["live"] and q["language"] == ["en", "pt", "es"]
    assert headers["Authorization"] == "Bearer TOK" and headers["Client-Id"] == "ID"

    assert result == [LiveStream("twitch", "jynxzi", "Jynxzi", 81234, "en", "Rainbow Six Siege", "ranked")]
    assert result[0].url == "https://www.twitch.tv/jynxzi"
    assert result[0].key == "jynxzi"


def test_twitch_skips_malformed_rows():
    rows = [twitch_row(user_login=""), {"user_name": "x", "viewer_count": 5, "type": "live"},
            twitch_row("manyviewers", viewer_count="many"), twitch_row("a b/c"),
            twitch_row("reruns", type="rerun"), "not a dict", twitch_row("goodone", language="pt-BR")]
    transport = fake_transport([(200, {"access_token": "TOK"}), (200, {"data": rows})])
    result = discovery.twitch_streams("ID", "SEC", ["en"], transport=transport)
    assert [s.login for s in result] == ["goodone"]
    assert result[0].language == "pt"


def test_twitch_refused_keys_raise_without_the_body():
    transport = fake_transport([(401, {"message": "invalid client secret " + SECRET_VALUE})])
    with pytest.raises(DiscoveryError) as err:
        discovery.twitch_streams("ID", "SEC", ["en"], transport=transport)
    assert err.value.code == "HTTP_401"
    assert str(err.value) == "Twitch answered HTTP 401."
    assert SECRET_VALUE not in str(err.value)


def test_twitch_answer_that_is_not_json_raises_bad_answer():
    transport = fake_transport([(200, b"<html>")])
    with pytest.raises(DiscoveryError) as err:
        discovery.twitch_streams("ID", "SEC", ["en"], transport=transport)
    assert err.value.code == "BAD_ANSWER"


def test_twitch_token_answer_without_a_token_raises_bad_answer():
    transport = fake_transport([(200, {"nothing": 1})])
    with pytest.raises(DiscoveryError) as err:
        discovery.twitch_streams("ID", "SEC", ["en"], transport=transport)
    assert err.value.code == "BAD_ANSWER"


def test_twitch_listing_without_a_data_list_raises_bad_answer():
    transport = fake_transport([(200, {"access_token": "TOK"}), (200, {"data": "oops"})])
    with pytest.raises(DiscoveryError) as err:
        discovery.twitch_streams("ID", "SEC", ["en"], transport=transport)
    assert err.value.code == "BAD_ANSWER"


def test_transport_error_never_leaks_a_secret():
    def transport(method, url, headers, body):
        raise ValueError("bad header: Bearer " + TOKEN_VALUE + " client_secret=" + SECRET_VALUE)

    with pytest.raises(DiscoveryError) as caught:
        discovery.twitch_streams("ID", SECRET_VALUE, ["en"], transport=transport)
    err = caught.value
    assert err.code == "NETWORK"
    assert str(err) == "Could not reach Twitch (ValueError)."
    assert SECRET_VALUE not in str(err) and TOKEN_VALUE not in str(err)
    assert err.__suppress_context__ is True
    text = "".join(traceback.format_exception(err))
    assert SECRET_VALUE not in text and TOKEN_VALUE not in text


def game_row(game_id="1234", name="Grand Theft Auto VI"):
    return {"id": game_id, "name": name, "box_art_url": "x", "igdb_id": "9"}


def test_twitch_streams_asks_for_the_games_by_name_then_their_streams():
    gta = twitch_row("cohh", game_name="Grand Theft Auto VI")
    transport = fake_transport([(200, {"access_token": "TOK"}), (200, {"data": [game_row()]}),
                                (200, {"data": [gta]})])
    result = discovery.twitch_streams("ID", "SEC", ["en"], games=("Grand Theft Auto VI", "GTA 6"),
                                      transport=transport)

    method, url, headers, body = transport.calls[1]
    assert method == "GET" and url.startswith(discovery.TWITCH_GAMES_URL + "?") and body is None
    assert query(url) == {"name": ["Grand Theft Auto VI", "GTA 6"]}
    assert headers["Authorization"] == "Bearer TOK" and headers["Client-Id"] == "ID"

    method, url, headers, body = transport.calls[2]
    assert method == "GET" and url.startswith(discovery.TWITCH_STREAMS_URL + "?")
    q = query(url)
    assert q["game_id"] == ["1234"] and q["first"] == ["100"] and q["type"] == ["live"] and q["language"] == ["en"]
    assert headers["Authorization"] == "Bearer TOK" and headers["Client-Id"] == "ID"
    assert [(s.login, s.category) for s in result] == [("cohh", "Grand Theft Auto VI")]


def test_twitch_streams_finds_nothing_when_twitch_knows_none_of_the_games():
    transport = fake_transport([(200, {"access_token": "TOK"}), (200, {"data": []})])
    assert discovery.twitch_streams("ID", "SEC", ["en"], games=("GTA 6",), transport=transport) == []
    assert len(transport.calls) == 2


def test_twitch_streams_skips_game_rows_without_a_usable_id():
    rows = [{"name": "no id"}, {"id": 77, "name": "number id"}, "not a dict", {"id": "", "name": "empty"},
            game_row("1234"), game_row("1234"), game_row("5678", "Grand Theft Auto V")]
    transport = fake_transport([(200, {"access_token": "TOK"}), (200, {"data": rows}), (200, {"data": []})])
    discovery.twitch_streams("ID", "SEC", ["en"], games=("x",), transport=transport)
    assert query(transport.calls[2][1])["game_id"] == ["1234", "5678"]


def test_twitch_streams_with_only_blank_game_names_asks_for_the_top_streams():
    transport = fake_transport([(200, {"access_token": "TOK"}), (200, {"data": [twitch_row()]})])
    result = discovery.twitch_streams("ID", "SEC", ["en"], games=("  ", ""), transport=transport)
    assert len(transport.calls) == 2 and "game_id" not in query(transport.calls[1][1])
    assert [s.login for s in result] == ["jynxzi"]


def test_twitch_game_lookup_refused_raises():
    transport = fake_transport([(200, {"access_token": "TOK"}), (400, {"message": "bad"})])
    with pytest.raises(DiscoveryError) as err:
        discovery.twitch_streams("ID", "SEC", ["en"], games=("Grand Theft Auto VI",), transport=transport)
    assert str(err.value) == "Twitch answered HTTP 400."


# ---------------------------------------------------------------- kick

def test_kick_v1_asks_once_per_language():
    transport = fake_transport([(200, {"access_token": "TOK"}),
                                (200, {"data": [kick_row("xqc")]}), (200, {"data": []}), (200, {"data": []})])
    result = discovery.kick_streams("ID", "SEC", ["en", "pt", "es"], transport=transport)

    method, url, headers, body = transport.calls[0]
    assert (method, url) == ("POST", discovery.KICK_TOKEN_URL)
    assert parse_qs(body.decode())["grant_type"] == ["client_credentials"]

    assert len(transport.calls) == 4
    languages = []
    for method, url, headers, body in transport.calls[1:]:
        assert method == "GET" and url.startswith(discovery.KICK_V1_URL + "?")
        q = query(url)
        assert q["sort"] == ["viewer_count"] and q["limit"] == ["100"] and len(q["language"]) == 1
        assert headers["Authorization"] == "Bearer TOK"
        languages.extend(q["language"])
    assert languages == ["en", "pt", "es"]
    assert result == [LiveStream("kick", "xqc", "xqc", 5000, "en", "Just Chatting", "hello")]
    assert result[0].url == "https://kick.com/xqc"


def v2_row():
    return {"channel": {"slug": "casimito"}, "viewer_count": 9000, "language_code": "pt-BR",
            "category": {"name": "Just Chatting"}, "title": "live", "broadcaster_user": {"username": "Casimito"}}


def test_kick_falls_back_to_v2_when_v1_is_gone():
    transport = fake_transport([(200, {"access_token": "TOK"}), (404, {"message": "gone"}),
                                (200, {"data": [v2_row()], "pagination": {"next_cursor": "c2"}}),
                                (200, {"data": [], "pagination": {"next_cursor": ""}})])
    result = discovery.kick_streams("ID", "SEC", ["en", "pt", "es"], transport=transport)

    v2_calls = [c for c in transport.calls if c[1].startswith(discovery.KICK_V2_URL + "?")]
    assert len(v2_calls) == 2
    first, second = query(v2_calls[0][1]), query(v2_calls[1][1])
    assert "cursor" not in first and second["cursor"] == ["c2"]
    for q in (first, second):
        assert q["limit"] == ["1000"] and q["language_code"] == ["en", "pt", "es"]
    assert v2_calls[0][2]["Authorization"] == "Bearer TOK"
    assert result == [LiveStream("kick", "casimito", "Casimito", 9000, "pt", "Just Chatting", "live")]


def test_kick_v2_stops_after_max_pages():
    pages = [(200, {"data": [], "pagination": {"next_cursor": "more"}})] * (discovery.KICK_V2_MAX_PAGES + 5)
    transport = fake_transport([(200, {"access_token": "TOK"}), (410, {})] + pages)
    discovery.kick_streams("ID", "SEC", ["en"], transport=transport)
    v2_calls = [c for c in transport.calls if c[1].startswith(discovery.KICK_V2_URL + "?")]
    assert len(v2_calls) == discovery.KICK_V2_MAX_PAGES


def test_kick_v1_error_other_than_gone_raises():
    transport = fake_transport([(200, {"access_token": "TOK"}), (403, {"message": "no"})])
    with pytest.raises(DiscoveryError) as err:
        discovery.kick_streams("ID", "SEC", ["en"], transport=transport)
    assert err.value.code == "HTTP_403" and str(err.value) == "Kick answered HTTP 403."


# ---------------------------------------------------------------- search

KEYS = {"twitch": ("tid", "tsec"), "kick": ("kid", "ksec")}


def test_search_notes_a_failed_service_and_keeps_the_other():
    transport = fake_transport([(500, {}), (200, {"access_token": "TOK"}),
                                (200, {"data": [kick_row("xqc")]}), (200, {"data": []}), (200, {"data": []})])
    streams, notes = discovery.search(SearchConfig(), KEYS, transport=transport)
    assert [s.login for s in streams] == ["xqc"]
    assert notes == ["Twitch: Twitch answered HTTP 500."]


def test_search_notes_a_service_without_keys():
    transport = fake_transport([(200, {"access_token": "TOK"}), (200, {"data": [twitch_row()]})])
    streams, notes = discovery.search(SearchConfig(), {"twitch": ("tid", "tsec")}, transport=transport)
    assert [s.login for s in streams] == ["jynxzi"]
    assert notes == ["Kick: no keys saved, left out"]
    assert len(transport.calls) == 2


def test_search_returns_twitch_then_kick():
    transport = fake_transport([(200, {"access_token": "TOK"}), (200, {"data": [twitch_row()]}),
                                (200, {"access_token": "TOK2"}),
                                (200, {"data": [kick_row("xqc")]}), (200, {"data": []}), (200, {"data": []})])
    streams, notes = discovery.search(SearchConfig(), KEYS, transport=transport)
    assert [(s.platform, s.login) for s in streams] == [("twitch", "jynxzi"), ("kick", "xqc")]
    assert notes == []


def test_search_asks_twitch_only_for_the_games_when_set():
    transport = fake_transport([(200, {"access_token": "TOK"}), (200, {"data": [game_row()]}),
                                (200, {"data": [twitch_row("cohh", game_name="Grand Theft Auto VI")]})])
    config = SearchConfig(games=("Grand Theft Auto VI",))
    streams, notes = discovery.search(config, {"twitch": ("tid", "tsec")}, transport=transport)
    assert transport.calls[1][1].startswith(discovery.TWITCH_GAMES_URL + "?")
    assert query(transport.calls[2][1])["game_id"] == ["1234"]
    assert [s.login for s in streams] == ["cohh"]


# ---------------------------------------------------------------- choose

def test_choose_orders_by_viewers_and_caps():
    cfg = SearchConfig(max_streams=2)
    picked, skipped = discovery.choose([stream("b", 200), stream("a", 100), stream("c", 300)], cfg)
    assert [s.login for s in picked] == ["c", "b"]
    assert [(s.login, why) for s, why in skipped] == [("a", "below the top 2")]


def test_choose_breaks_ties_by_platform_then_login():
    streams = [stream("zed", 10, platform="kick"), stream("bob", 10), stream("amy", 10)]
    picked, _ = discovery.choose(streams, SearchConfig())
    assert [(s.platform, s.login) for s in picked] == [("twitch", "amy"), ("twitch", "bob"), ("kick", "zed")]


def test_choose_skips_language_blocked_and_category():
    streams = [stream("a", 900, category="Slots & Casino"), stream("b", 800, category="Virtual Casino"),
               stream("c", 700, category="music"), stream("d", 600, category="EA Sports FC 25"),
               stream("e", 500, language="fr"), stream("f", 400, language=""),
               stream("RiotGames", 300), stream("g", 200)]
    picked, skipped = discovery.choose(streams, SearchConfig())
    assert [s.login for s in picked] == ["d", "g"]
    reasons = {s.login: why for s, why in skipped}
    assert reasons == {"a": "category Slots & Casino", "b": "category Virtual Casino", "c": "category music",
                       "e": "language fr", "f": "language unknown", "RiotGames": "blocked"}


def test_choose_keeps_only_the_games_when_set():
    streams = [stream("kai", 900, category="Movie Night"), stream("cohh", 800, category="Grand Theft Auto VI"),
               stream("jl", 700, category="Grand Theft Auto V"), stream("ice", 600, platform="kick",
               category="grand theft auto vi")]
    picked, skipped = discovery.choose(streams, SearchConfig(games=("Grand Theft Auto VI", "GTA 6")))
    assert [s.login for s in picked] == ["cohh", "ice"]
    assert {s.login: why for s, why in skipped} == {"kai": "not one of the games (Movie Night)",
                                                    "jl": "not one of the games (Grand Theft Auto V)"}


def test_choose_leaves_out_what_is_already_watched():
    picked, skipped = discovery.choose([stream("xQc", 100), stream("other", 50)], SearchConfig(), exclude={"xqc"})
    assert [s.login for s in picked] == ["other"]
    assert [(s.login, why) for s, why in skipped] == [("xQc", "already watched")]


def test_choose_keeps_one_stream_per_streamer():
    streams = [stream("xQc", 50000), stream("xqc", 70000, platform="kick")]
    picked, skipped = discovery.choose(streams, SearchConfig())
    assert [(s.platform, s.login) for s in picked] == [("kick", "xqc")]
    assert [(s.platform, why) for s, why in skipped] == [("twitch", "same streamer already picked")]


def test_choose_skips_a_name_without_letters_or_digits():
    streams = [stream("___", 900), stream("-", 800), stream("jynxzi", 100)]
    picked, skipped = discovery.choose(streams, SearchConfig())
    assert [s.login for s in picked] == ["jynxzi"]
    assert [(s.login, why) for s, why in skipped] == [("___", "name has no letters or digits"),
                                                      ("-", "name has no letters or digits")]


# ---------------------------------------------------------------- redirects

def test_the_default_transport_refuses_redirects():
    handler = discovery._NoRedirect()
    request = discovery.urllib.request.Request("https://api.twitch.tv/helix/streams",
                                               headers={"Authorization": "Bearer x"})
    result = handler.redirect_request(request, None, 302, "Found", {}, "https://example.invalid/")
    assert result is None
    assert any(isinstance(h, discovery._NoRedirect) for h in discovery._OPENER.handlers)


def test_a_redirect_answer_raises_an_http_error():
    transport = fake_transport([(200, {"access_token": "TOK"}), (302, b"")])
    with pytest.raises(DiscoveryError) as err:
        discovery.twitch_streams("ID", "SEC", ["en"], transport=transport)
    assert err.value.code == "HTTP_302"


# ---------------------------------------------------------------- the record

T1 = datetime(2026, 12, 2, 15, 2, 11, tzinfo=timezone(timedelta(hours=-5)))
T2 = datetime(2026, 12, 2, 19, 2, 40, tzinfo=timezone(timedelta(hours=-5)))


def test_record_search_writes_streamers_and_last_search(tmp_path):
    path = tmp_path / "logs" / "found.json"
    picked = [stream("Jynxzi", 81234, category="Rainbow Six Siege", name="Jynxzi"),
              stream("casimito", 5000, platform="kick", language="pt")]
    discovery.record_search(picked, ["Kick: no keys saved, left out"], T2, path)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["streamers"]["jynxzi"] == {
        "name": "Jynxzi", "platform": "twitch", "url": "https://www.twitch.tv/Jynxzi", "language": "en",
        "category": "Rainbow Six Siege", "peak_viewers": 81234,
        "first_seen": "2026-12-02T19:02:40-05:00", "last_seen": "2026-12-02T19:02:40-05:00"}
    assert data["streamers"]["casimito"]["url"] == "https://kick.com/casimito"
    assert data["last_search"] == {"at": "2026-12-02T19:02:40-05:00", "picked": 2,
                                   "notes": ["Kick: no keys saved, left out"]}
    assert [p.name for p in path.parent.iterdir()] == ["found.json"]


def test_record_search_keeps_first_seen_and_the_peak(tmp_path):
    path = tmp_path / "found.json"
    discovery.record_search([stream("jynxzi", 81234, category="Rainbow Six Siege")], [], T1, path)
    discovery.record_search([stream("jynxzi", 60000, category="Just Chatting")], [], T2, path)
    entry = discovery.load_found(path)["streamers"]["jynxzi"]
    assert entry["first_seen"] == "2026-12-02T15:02:11-05:00"
    assert entry["last_seen"] == "2026-12-02T19:02:40-05:00"
    assert entry["peak_viewers"] == 81234
    assert entry["category"] == "Just Chatting"


def test_record_search_with_nothing_picked_still_records_the_search(tmp_path):
    path = tmp_path / "found.json"
    discovery.record_search([], ["Twitch: down"], T1, path)
    assert discovery.load_found(path) == {
        "streamers": {}, "last_search": {"at": "2026-12-02T15:02:11-05:00", "picked": 0, "notes": ["Twitch: down"]}}


@pytest.mark.parametrize("text", [None, "", "{", "[]", '{"streamers": []}', '{"streamers": {"a": 5, "b": {"language": 7}}}'])
def test_load_found_survives_missing_and_broken_files(tmp_path, text):
    path = tmp_path / "found.json"
    if text is not None:
        path.write_text(text, encoding="utf-8")
    assert discovery.load_found(path) == {"streamers": {}, "last_search": None}


def test_load_found_keeps_good_entries_and_drops_a_bad_last_search(tmp_path):
    path = tmp_path / "found.json"
    path.write_text(json.dumps({"streamers": {"a": {"language": "en"}, "b": 1}, "last_search": 5}), encoding="utf-8")
    assert discovery.load_found(path) == {"streamers": {"a": {"language": "en"}}, "last_search": None}


def test_found_languages_leaves_out_blocked(tmp_path):
    path = tmp_path / "found.json"
    discovery.record_search([stream("jynxzi", 100), stream("casimito", 90, language="pt"), stream("eslcs", 80)],
                            [], T1, path)
    cfg = SearchConfig(blocked=("eslcs",))
    assert discovery.found_languages(path, cfg) == {"jynxzi": "en", "casimito": "pt"}


def test_found_languages_leaves_out_an_empty_key(tmp_path):
    path = tmp_path / "found.json"
    path.write_text(json.dumps({"streamers": {"": {"language": "en"}, "jynxzi": {"language": "en"}},
                                "last_search": None}), encoding="utf-8")
    assert discovery.found_languages(path, SearchConfig()) == {"jynxzi": "en"}

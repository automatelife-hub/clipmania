"""Tests for the "only these games" rule shared by the watchers and the search."""

from clipmania.games import plays_game

GTA = ("Grand Theft Auto VI", "GTA 6", "GTA VI", "GTA6")


def test_no_games_set_means_everything_is_clipped():
    assert plays_game((), "https://www.twitch.tv/kaicenat", "Movie Night", "movies")
    assert plays_game(("  ",), "https://www.twitch.tv/kaicenat", "Movie Night", "movies")


def test_twitch_and_kick_go_by_the_category():
    assert plays_game(GTA, "https://www.twitch.tv/cohhcarnage", "Grand Theft Auto VI", "day 20")
    assert plays_game(GTA, "https://kick.com/iceposeidon", "grand theft auto vi", None)
    assert not plays_game(GTA, "https://www.twitch.tv/kaicenat", "Movie Night", "watching movies")


def test_twitch_title_alone_does_not_count():
    # Just Chatting about GTA 6 is not GTA 6 gameplay.
    assert not plays_game(GTA, "https://www.twitch.tv/xqc", "Just Chatting", "GTA 6 news and react")


def test_gta_v_is_not_gta_vi():
    assert not plays_game(GTA, "https://www.twitch.tv/jltomy", "Grand Theft Auto V", "RP")


def test_missing_category_is_not_clipped_on_twitch():
    assert not plays_game(GTA, "https://www.twitch.tv/someone", None, "GTA 6")


def test_youtube_goes_by_the_title():
    # YouTube's category is a generic one such as "Gaming", so the title decides.
    assert plays_game(GTA, "https://www.youtube.com/@IShowSpeed/live", "Gaming", "GTA 6 DAY 3 !!!")
    assert plays_game(GTA, "https://youtu.be/abc", None, "Playing gta vi with chat")
    assert not plays_game(GTA, "https://www.youtube.com/@IShowSpeed/live", "Gaming", "IRL in Tokyo")
    assert not plays_game(GTA, "https://www.youtube.com/@TypicalGamer/live", "Gaming", None)

"""Tests for clipmania.brands."""

from pathlib import Path

import pytest

from clipmania.brands import Brand, clip_identity, creator_key, default_brand, load_brands, route

REPO_BRANDS = Path(__file__).resolve().parent.parent / "brands.toml"


def _brand(key, creators=(), **kwargs):
    return Brand(key=key, name=key.title(), creators=tuple(creators), **kwargs)


class TestKeys:
    def test_creator_key_ignores_case_and_punctuation(self):
        assert creator_key("LOUD Coringa") == "loudcoringa"
        assert creator_key("IShowSpeed") == "ishowspeed"
        assert creator_key("Rivers_gg") == "riversgg"

    def test_clip_identity_is_shared_by_a_clip_and_its_recut(self):
        clip = "tiktok_xqc_20261127_101010_000001_aaaaaa.mp4"
        assert clip_identity(clip) == clip_identity("tiktok_xqc_20261127_101010_000001_aaaaaa_hook.mp4")
        assert clip_identity(clip) != clip_identity("tiktok_xqc_20261127_101010_000001_bbbbbb.mp4")


class TestRoute:
    def test_single_claimant_gets_the_clip(self):
        brasil, flagship = _brand("brasil", ["alanzoka"]), _brand("flagship", ["xqc"])
        assert route("alanzoka", "tiktok_alanzoka_20261127_1_1_a.mp4", [flagship, brasil]) is brasil

    def test_unclaimed_streamer_is_not_routed(self):
        assert route("WindahBasudara", "clip.mp4", [_brand("flagship", ["xqc"])]) is None

    def test_catch_all_takes_unclaimed_streamers(self):
        flagship = _brand("flagship", ["xqc"], catch_all=True)
        assert route("WindahBasudara", "clip.mp4", [flagship, _brand("brasil", ["alanzoka"])]) is flagship

    def test_catch_all_does_not_take_claimed_streamers(self):
        flagship, brasil = _brand("flagship", ["xqc"], catch_all=True), _brand("brasil", ["alanzoka"])
        assert route("alanzoka", "clip.mp4", [flagship, brasil]) is brasil

    def test_shared_streamer_is_split_by_weight(self):
        flagship = _brand("flagship", ["ishowspeed"], weight=1)
        speed = _brand("speed", ["ishowspeed"], weight=2)
        names = [f"tiktok_IShowSpeed_20261127_{i:06d}_000000_{i:06x}.mp4" for i in range(600)]

        picks = [route("IShowSpeed", n, [flagship, speed]).key for n in names]

        share = picks.count("speed") / len(picks)
        assert 0.58 < share < 0.75
        assert picks == [route("IShowSpeed", n, [flagship, speed]).key for n in names]

    def test_recut_follows_its_original(self):
        flagship = _brand("flagship", ["ishowspeed"], weight=1)
        speed = _brand("speed", ["ishowspeed"], weight=1)
        for i in range(50):
            base = f"tiktok_IShowSpeed_20261127_{i:06d}_000000_{i:06x}"
            assert (route("IShowSpeed", base + ".mp4", [flagship, speed])
                    is route("IShowSpeed", base + "_hook.mp4", [flagship, speed]))


class TestLoadBrands:
    def _write(self, tmp_path, text):
        path = tmp_path / "brands.toml"
        path.write_text(text, encoding="utf-8")
        return path

    def test_parses_brands_and_channels(self, tmp_path):
        path = self._write(tmp_path, '''
[brands.flagship]
name = "ChatClipJump"
handle = "@chatclipjump"
default = true
creators = ["xQc", "Kai Cenat"]
affiliate_url = "https://example.test/gta"
disclosure = "#ad test"

[brands.flagship.channels]
tiktok = "aaa"
youtube = "bbb"

[brands.brasil]
name = "ClipJump Brasil"
language = "pt"
creators = ["alanzoka"]
weight = 3
''')
        flagship, brasil = load_brands(path)

        assert flagship.key == "flagship" and flagship.default
        assert flagship.creators == ("xqc", "kaicenat")
        assert flagship.channels == {"tiktok": "aaa", "youtube": "bbb"}
        assert flagship.affiliate_url == "https://example.test/gta"
        assert brasil.language == "pt" and brasil.weight == 3 and brasil.channels == {}
        assert brasil.tag == "#ClipJumpBrasil"
        assert default_brand([flagship, brasil]) is flagship

    def test_first_brand_is_default_when_none_is_marked(self, tmp_path):
        path = self._write(tmp_path, '[brands.a]\nname = "A"\n[brands.b]\nname = "B"\n')
        brands = load_brands(path)
        assert default_brand(brands).key == "a"

    def test_platform_can_list_several_accounts(self, tmp_path):
        path = self._write(tmp_path, '[brands.a]\nname = "A"\n[brands.a.channels]\n'
                                     'youtube = ["yt1", "", "yt2"]\ntiktok = "tt1"\ninstagram = []\n')
        (a,) = load_brands(path)
        assert a.accounts == {"youtube": ("yt1", "yt2"), "tiktok": ("tt1",)}
        assert a.channels == {"youtube": "yt1", "tiktok": "tt1"}

    def test_accent_is_read_and_upper_cased(self, tmp_path):
        path = self._write(tmp_path, '[brands.a]\nname = "A"\naccent = " #ffd23f "\n[brands.b]\nname = "B"\n')
        a, b = load_brands(path)
        assert a.accent == "#FFD23F"
        assert b.accent == ""

    def test_metricool_table_selects_the_scheduler(self, tmp_path):
        path = self._write(tmp_path, '[brands.a]\nname = "A"\n[brands.a.channels]\nyoutube = "yt1"\n'
                                     '[brands.a.metricool]\nuser_id = "77"\nblog_id = "501"\n'
                                     '[brands.b]\nname = "B"\n[brands.b.channels]\nyoutube = "yt2"\n')
        a, b = load_brands(path)
        assert (a.metricool_user_id, a.metricool_blog_id, a.scheduler) == ("77", "501", "metricool")
        assert (b.metricool_user_id, b.metricool_blog_id, b.scheduler) == ("", "", "buffer")
        assert a.channels == {"youtube": "yt1"}, "the channel IDs still name the brand's accounts"

    def test_metricool_ids_may_be_numbers(self, tmp_path):
        path = self._write(tmp_path, '[brands.a]\nname = "A"\n[brands.a.metricool]\nuser_id = 77\nblog_id = 501\n')
        (a,) = load_brands(path)
        assert (a.metricool_user_id, a.metricool_blog_id) == ("77", "501")

    def test_brand_built_from_channels_gets_accounts(self):
        assert _brand("a", channels={"tiktok": "tt1"}).accounts == {"tiktok": ("tt1",)}
        assert _brand("a", accounts={"tiktok": ("tt1", "tt2")}).channels == {"tiktok": "tt1"}

    @pytest.mark.parametrize("text,match", [
        ('[brands.a]\nname = "A"\n[brands.a.channels]\nyoutube = ["x", "x"]\n', "twice"),
        ('[brands.a]\nname = "A"\n[brands.a.channels]\nyoutube = ["x"]\n'
         '[brands.b]\nname = "B"\n[brands.b.channels]\nyoutube = ["y", "x"]\n', "same"),
        ('[brands.a]\nname = "A"\ndefault = true\n[brands.b]\nname = "B"\ndefault = true\n', "default"),
        ('[brands.a]\nname = "A"\nlanguage = "xx"\n', "language"),
        ('[brands.a]\nname = "A"\nweight = 0\n', "weight"),
        ('[brands.a]\nname = "A"\n[brands.a.channels]\ntiktok = "same"\n'
         '[brands.b]\nname = "B"\n[brands.b.channels]\ntiktok = "same"\n', "same"),
        ('title = "nothing here"\n', "no brands"),
        ('[brands.a]\nname = "A"\naffiliate_url = "https://example.test/x"\n', "disclosure"),
        ('[brands.a]\nname = "A"\naccent = "yellow"\n', "accent"),
        ('[brands.a]\nname = "A"\naccent = "#FFF"\n', "accent"),
        ('[brands.a]\nname = "A"\naccent = "FFD23F"\n', "accent"),
        ('[brands.a]\nname = "A"\naccent = "#FFD23G"\n', "accent"),
        ('[brands.a]\nname = "A"\naccent = 16765503\n', "accent"),
        ('[brands.a]\nname = "A"\n[brands.a.metricool]\nuser_id = "77"\n', "metricool"),
        ('[brands.a]\nname = "A"\n[brands.a.metricool]\nuser_id = "77"\nblog_id = "abc"\n', "metricool"),
        ('[brands.a]\nname = "A"\n[brands.a.metricool]\nuser_id = true\nblog_id = "501"\n', "metricool"),
        ('[brands.a]\nname = "A"\nmetricool = "yes"\n', "metricool"),
        ('[brands.a]\nname = "A"\n[brands.a.metricool]\nuser_id = "77"\nblog_id = "501"\n'
         '[brands.b]\nname = "B"\n[brands.b.metricool]\nuser_id = "77"\nblog_id = "501"\n', "metricool blog 501"),
        ('[brands.a]\nname = "A"\n[brands.a.channels]\nyoutube = ["a", "b"]\n'
         '[brands.a.metricool]\nuser_id = "77"\nblog_id = "501"\n', "metricool posts to one youtube account"),
    ])
    def test_bad_config_is_rejected(self, tmp_path, text, match):
        with pytest.raises(ValueError, match=match):
            load_brands(self._write(tmp_path, text))


class TestRepoConfig:
    def test_six_brands_with_one_default(self):
        brands = load_brands(REPO_BRANDS)
        assert [b.key for b in brands] == ["chatclipjump", "speed", "kai", "xqc", "brasil", "espanol"]
        assert default_brand(brands).key == "chatclipjump"
        assert {b.language for b in brands} == {"en", "pt", "es"}

    def test_every_xqc_clip_goes_to_the_xqc_brand(self):
        brands = load_brands(REPO_BRANDS)
        flagship = default_brand(brands)
        assert not flagship.claims("xQc")
        for i in range(50):
            clip = f"tiktok_xqc_20261129_{i:06d}_000000_{i:06x}.mp4"
            assert route("xqc", clip, brands).key == "xqc", clip
            assert route("xQc", clip.replace(".mp4", "_hook.mp4"), brands).key == "xqc", clip

    def test_streamers_on_the_main_brands_route_somewhere(self):
        brands = load_brands(REPO_BRANDS)
        for streamer in ("IShowSpeed", "kaicenat", "xqc", "alanzoka", "LOUDCoringa", "illojuan", "auronplay", "RDjavi"):
            assert route(streamer, f"tiktok_{streamer}_20261127_1_1_a.mp4", brands) is not None, streamer

    def test_every_brand_has_its_kit_accent(self):
        accents = {b.key: b.accent for b in load_brands(REPO_BRANDS)}
        assert accents == {"chatclipjump": "#FFD23F", "speed": "#FF6B1A", "kai": "#FF3D8B",
                           "xqc": "#1FD1E6", "brasil": "#2BD47D", "espanol": "#A86BFF"}

    def test_chatclipjump_posts_through_metricool(self):
        brands = {b.key: b for b in load_brands(REPO_BRANDS)}
        flagship = brands.pop("chatclipjump")
        assert flagship.scheduler == "metricool"
        assert (flagship.metricool_user_id, flagship.metricool_blog_id) == ("4742430", "6148138")
        assert all(b.scheduler == "buffer" for b in brands.values())

    def test_single_language_per_streamer(self):
        brands = load_brands(REPO_BRANDS)
        seen: dict[str, str] = {}
        for brand in brands:
            for creator in brand.creators:
                assert seen.setdefault(creator, brand.language) == brand.language, creator

FOUND_TOML = '''
[brands.main]
name = "Main"
language = "en"
found = true
creators = ["kaicenat"]

[brands.br]
name = "Br"
language = "pt"
found = true

[brands.solo]
name = "Solo"
language = "en"
'''


class TestFoundStreamers:
    def _write(self, tmp_path, text):
        path = tmp_path / "brands.toml"
        path.write_text(text, encoding="utf-8")
        return path

    def test_found_streamer_goes_to_the_brand_of_its_language(self, tmp_path):
        found = {"jynxzi": "en", "casimito": "pt", "kaicenat": "en", "someone": "fr"}
        brands = load_brands(self._write(tmp_path, FOUND_TOML), found=found)
        by_key = {b.key: b for b in brands}

        assert by_key["main"].found_creators == ("jynxzi",)
        assert by_key["br"].found_creators == ("casimito",)
        assert by_key["solo"].found_creators == ()
        assert route("Jynxzi", "tiktok_jynxzi_x.mp4", brands).key == "main"
        assert route("casimito", "c.mp4", brands).key == "br"
        assert route("someone", "c.mp4", brands) is None

    def test_a_listed_streamer_ignores_the_search(self, tmp_path):
        text = FOUND_TOML.replace('creators = ["kaicenat"]\n', "").replace(
            'name = "Solo"\nlanguage = "en"\n', 'name = "Solo"\nlanguage = "en"\ncreators = ["kaicenat"]\n')
        brands = load_brands(self._write(tmp_path, text), found={"kaicenat": "en"})

        assert all(b.found_creators == () for b in brands)
        assert route("KaiCenat", "c.mp4", brands).key == "solo"

    def test_found_brands_of_one_language_share_by_weight(self, tmp_path):
        text = ('[brands.a]\nname = "A"\nfound = true\nweight = 2\n'
                '[brands.b]\nname = "B"\nfound = true\nweight = 1\n')
        brands = load_brands(self._write(tmp_path, text), found={"newone": "en"})
        picks = [route("newone", f"tiktok_newone_20261127_{i:06d}_000000_{i:06x}.mp4", brands).key
                 for i in range(300)]

        assert picks.count("a") > 0 and picks.count("b") > 0
        assert picks.count("a") > picks.count("b")

    def test_load_brands_without_a_found_map_is_unchanged(self, tmp_path):
        brands = load_brands(self._write(tmp_path, FOUND_TOML))

        assert all(b.found_creators == () for b in brands)
        assert [b.found for b in brands] == [True, True, False]
        assert route("jynxzi", "c.mp4", brands) is None

    def test_an_empty_found_key_is_ignored(self, tmp_path):
        brands = load_brands(self._write(tmp_path, FOUND_TOML), found={"": "en", "jynxzi": "en"})
        by_key = {b.key: b for b in brands}

        assert by_key["main"].found_creators == ("jynxzi",)
        assert route("___", "c.mp4", brands) is None

    def test_found_must_be_true_or_false(self, tmp_path):
        with pytest.raises(ValueError, match="brand a.*found"):
            load_brands(self._write(tmp_path, '[brands.a]\nname = "A"\nfound = "yes"\n'))

    def test_the_real_brands_file_marks_three_brands_found(self):
        brands = load_brands(REPO_BRANDS)
        assert sorted(b.key for b in brands if b.found) == ["brasil", "chatclipjump", "espanol"]

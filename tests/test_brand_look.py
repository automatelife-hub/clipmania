"""Tests for clipmania.processing.brand_look."""

from pathlib import Path
from unittest.mock import patch

import pytest

from clipmania.brands import load_brands
from clipmania.processing.brand_look import (
    ASSETS, FONT_FILE, BrandLook, ffmpeg_color, find_brand_look, mark_place,
)

REPO_BRANDS = Path(__file__).resolve().parent.parent / "brands.toml"


TTF_SIGNATURE = b"\x00\x01\x00\x00"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _assets(tmp_path, *names):
    """Placeholder look files that start with the right signature (fonts end in .ttf)."""
    for name in names:
        (tmp_path / name).write_bytes(TTF_SIGNATURE if name.endswith(".ttf") else PNG_SIGNATURE)
    return tmp_path


class TestFindBrandLook:
    def test_no_accent_means_plain_look_and_no_note(self, tmp_path):
        assert find_brand_look("kai", "", _assets(tmp_path, FONT_FILE, "mark_kai.png")) == (None, None)

    def test_look_is_found_when_both_files_exist(self, tmp_path):
        assets = _assets(tmp_path, FONT_FILE, "mark_kai.png")
        look, note = find_brand_look("kai", "#FF3D8B", assets)
        assert look == BrandLook(accent="#FF3D8B", font=assets / FONT_FILE, mark=assets / "mark_kai.png")
        assert note is None

    def test_missing_font_gives_a_reason(self, tmp_path):
        look, note = find_brand_look("kai", "#FF3D8B", _assets(tmp_path, "mark_kai.png"))
        assert look is None
        assert FONT_FILE in note and str(tmp_path) in note

    def test_missing_mark_gives_a_reason(self, tmp_path):
        look, note = find_brand_look("kai", "#FF3D8B", _assets(tmp_path, FONT_FILE, "mark_speed.png"))
        assert look is None
        assert "mark_kai.png" in note and str(tmp_path) in note

    def test_a_folder_named_like_the_mark_is_not_a_mark(self, tmp_path):
        assets = _assets(tmp_path, FONT_FILE)
        (assets / "mark_kai.png").mkdir()
        assert find_brand_look("kai", "#FF3D8B", assets)[0] is None


class TestLookFileContents:
    def _check(self, tmp_path, font=TTF_SIGNATURE, mark=PNG_SIGNATURE):
        (tmp_path / FONT_FILE).write_bytes(font)
        (tmp_path / "mark_kai.png").write_bytes(mark)
        return find_brand_look("kai", "#FF3D8B", tmp_path)

    def test_empty_font_is_not_a_font(self, tmp_path):
        assert self._check(tmp_path, font=b"") == (None, f"{FONT_FILE} in {tmp_path} is not a font file")

    def test_text_file_named_as_the_font_is_not_a_font(self, tmp_path):
        assert self._check(tmp_path, font=b"hello, I am a font") == (
            None, f"{FONT_FILE} in {tmp_path} is not a font file")

    def test_empty_mark_is_not_a_png(self, tmp_path):
        assert self._check(tmp_path, mark=b"") == (None, f"mark_kai.png in {tmp_path} is not a PNG image")

    def test_mark_with_other_bytes_is_not_a_png(self, tmp_path):
        assert self._check(tmp_path, mark=b"GIF89a\x00\x00\x00") == (
            None, f"mark_kai.png in {tmp_path} is not a PNG image")

    @pytest.mark.parametrize("signature", [b"\x00\x01\x00\x00", b"OTTO", b"true", b"ttcf"])
    def test_every_font_signature_is_accepted(self, tmp_path, signature):
        look, note = self._check(tmp_path, font=signature + b"rest")
        assert note is None
        assert look == BrandLook(accent="#FF3D8B", font=tmp_path / FONT_FILE, mark=tmp_path / "mark_kai.png")

    def test_a_file_that_cannot_be_read_gives_a_reason(self, tmp_path):
        self._check(tmp_path)
        real_open = Path.open

        def refuse(self, *args, **kwargs):
            if self.name == "mark_kai.png":
                raise PermissionError("locked")
            return real_open(self, *args, **kwargs)

        with patch.object(Path, "open", refuse):
            look, note = find_brand_look("kai", "#FF3D8B", tmp_path)
        assert (look, note) == (None, f"mark_kai.png in {tmp_path} could not be read")


class TestMarkPlace:
    def test_full_hd_vertical_frame(self):
        assert mark_place(1080, 1920) == (340, 48, 1400)

    def test_mark_place_scales_with_the_frame(self):
        assert mark_place(720, 1280) == (227, 32, 933)
        assert mark_place(540, 960) == (170, 24, 700)


def test_ffmpeg_color():
    assert ffmpeg_color("#FFD23F") == "0xFFD23F"


class TestRepoLook:
    @pytest.mark.parametrize("key", ["chatclipjump", "speed", "kai", "xqc", "brasil", "espanol"])
    def test_real_look_files_pass_the_content_check(self, key):
        look, note = find_brand_look(key, "#FF3D8B")
        assert note is None and look == BrandLook("#FF3D8B", ASSETS / FONT_FILE, ASSETS / f"mark_{key}.png")

    def test_all_six_brands_have_their_look_files(self):
        for brand in load_brands(REPO_BRANDS):
            look, note = find_brand_look(brand.key, brand.accent)
            assert note is None and look is not None, brand.key
            assert look.font == ASSETS / FONT_FILE
            assert look.font.read_bytes()[:4] == b"\x00\x01\x00\x00", "not a TrueType font"
            assert look.mark.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n", brand.key

from __future__ import annotations

import pytest

from krok_helper.video_download.format_parser import FormatParser
from krok_helper.video_download.video_logic import find_matching_format, select_default_format


def test_select_default_picks_recommended(make_format_option) -> None:
    regular = make_format_option("regular")
    recommended = make_format_option("recommended", is_recommended=True)

    assert select_default_format([regular, recommended]) is recommended


def test_select_default_falls_back_to_first(make_format_option) -> None:
    first = make_format_option("first")
    second = make_format_option("second")

    assert select_default_format([first, second]) is first


def test_select_default_empty_returns_none() -> None:
    assert select_default_format([]) is None


def test_find_matching_returns_option_when_id_present(make_format_option) -> None:
    option = make_format_option("fmt-1")

    assert find_matching_format([option], "fmt-1") is option


def test_find_matching_returns_none_when_id_missing(make_format_option) -> None:
    option = make_format_option("fmt-1")

    assert find_matching_format([option], "missing") is None


@pytest.mark.parametrize("height", [360, 480, 720, 1080, 2160])
def test_progressive_format_without_codec_metadata_is_selectable(height: int) -> None:
    formats = FormatParser().parse_formats([{
        "format_id": "16",
        "ext": "mp4",
        "height": height,
        "resolution": f"{height}p",
        "filesize": 18_660_770,
    }])

    assert len(formats) == 1
    assert formats[0].download_format == "16"
    assert formats[0].resolution == f"{height}p"
    assert formats[0].filesize == 18_660_770
    assert formats[0].requires_merge is False


@pytest.mark.parametrize("resolution, expected_height", [("720p", 720), ("1920x1080", 1080)])
def test_format_with_only_resolution_label_is_selectable(resolution: str, expected_height: int) -> None:
    formats = FormatParser().parse_formats([{"format_id": "video", "ext": "mp4", "resolution": resolution}])

    assert formats[0].download_format == "video"
    assert formats[0].height == expected_height


def test_explicit_audio_only_format_is_excluded_even_with_a_resolution() -> None:
    formats = FormatParser().parse_formats([
        {"format_id": "audio", "vcodec": "none", "acodec": "mp4a", "resolution": "720p"},
    ])

    assert formats == []


def test_missing_audio_codec_does_not_invent_a_merge() -> None:
    formats = FormatParser().parse_formats([
        {"format_id": "16", "ext": "mp4", "height": 360},
        {"format_id": "30280", "ext": "m4a", "vcodec": "none", "acodec": "mp4a"},
    ])

    assert formats[0].download_format == "16"
    assert formats[0].requires_merge is False

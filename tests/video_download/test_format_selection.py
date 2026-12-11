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


def _youtube_dub_formats() -> list[dict]:
    """Trimmed from a real YouTube video with auto-dubbed audio tracks (2026-12)."""

    def audio(format_id, ext, language, preference, abr, note, quality=3.0):
        return {
            "format_id": format_id, "ext": ext, "vcodec": "none",
            "acodec": "mp4a.40.2" if ext == "m4a" else "opus",
            "language": language, "language_preference": preference, "abr": abr, "tbr": abr,
            "quality": quality, "format_note": note, "filesize": int(abr * 1000),
        }

    return [
        audio("140-drc", "m4a", "en-US", 10, 129.475, "English (US) original (default), medium, DRC", 2.5),
        audio("140-8", "m4a", "mr", -1, 129.478, "Marathi, medium"),
        audio("140-13", "m4a", "ja", -1, 129.478, "Japanese, medium"),
        audio("139-11", "m4a", "ja", -1, 48.788, "Japanese, low"),
        audio("251-5", "webm", "ja", -1, 127.691, "Japanese, medium"),
        audio("140-23", "m4a", "en-US", 10, 129.475, "English (US) original (default), medium"),
        {"format_id": "137", "ext": "mp4", "vcodec": "avc1.640028", "acodec": "none",
         "height": 1080, "width": 1920, "tbr": 2000, "filesize": 5_000_000},
        {"format_id": "18", "ext": "mp4", "vcodec": "avc1.42001E", "acodec": "mp4a.40.2",
         "height": 360, "width": 640, "tbr": 500, "language": "en", "filesize": 1_000_000},
    ]


def test_dubbed_video_merges_original_audio_not_highest_bitrate_dub() -> None:
    # A Marathi dub reports a fractionally higher abr; picking by bitrate alone
    # silently downloaded the dub instead of the original soundtrack.
    formats = FormatParser().parse_formats(_youtube_dub_formats(), preferred_audio_ext="m4a")

    assert formats[0].download_format == "137+140-23"
    assert formats[0].video_format_id == "137"
    assert formats[0].video_filesize == 5_000_000
    assert formats[0].audio_track_id == "en-US|English (US) original (default)"


def test_audio_tracks_group_by_language_with_original_first() -> None:
    tracks = FormatParser().parse_audio_tracks(_youtube_dub_formats(), preferred_audio_ext="m4a")

    assert [(t.language, t.name, t.format_id) for t in tracks] == [
        ("en-US", "English (US)", "140-23"),  # non-DRC preferred over same-bitrate DRC
        ("ja", "Japanese", "140-13"),
        ("mr", "Marathi", "140-8"),
    ]
    assert tracks[0].is_default and tracks[0].is_original
    assert not any(t.is_default or t.is_original for t in tracks[1:])


def test_single_track_audio_without_language_stays_one_track() -> None:
    raw = [
        {"format_id": "30280", "ext": "m4a", "vcodec": "none", "acodec": "mp4a", "abr": 192},
        {"format_id": "30216", "ext": "m4a", "vcodec": "none", "acodec": "mp4a", "abr": 64},
        {"format_id": "30080", "ext": "mp4", "vcodec": "avc1", "acodec": "none", "height": 1080, "width": 1920},
    ]
    parser = FormatParser()

    assert len(parser.parse_audio_tracks(raw)) == 1
    assert parser.parse_formats(raw)[0].download_format == "30080+30280"


def test_apply_audio_track_swaps_only_merged_formats() -> None:
    from krok_helper.video_download.format_parser import apply_audio_track

    parser = FormatParser()
    raw = _youtube_dub_formats()
    formats = parser.parse_formats(raw, preferred_audio_ext="m4a")
    japanese = next(t for t in parser.parse_audio_tracks(raw, preferred_audio_ext="m4a") if t.language == "ja")

    merged = apply_audio_track(formats[0], japanese)
    assert merged.download_format == "137+140-13"
    assert merged.filesize == 5_000_000 + 129_478
    assert merged.audio_track_id == japanese.track_id
    assert merged.option_id == formats[0].option_id

    progressive = next(option for option in formats if not option.requires_merge)
    assert apply_audio_track(progressive, japanese) is progressive

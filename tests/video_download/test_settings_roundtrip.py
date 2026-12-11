from __future__ import annotations

import json

import pytest

from krok_helper.settings import AppSettings, load_app_settings, save_app_settings


def test_save_and_load_yields_equal_settings(tmp_path, monkeypatch) -> None:
    settings_path = tmp_path / "settings.json"
    monkeypatch.setattr("krok_helper.settings.get_settings_path", lambda: settings_path)
    settings = AppSettings(
        video_download_save_dir="D:/Downloads",
        video_download_custom_template="{title} - {author}",
        video_download_download_thumbnail=True,
        video_download_concurrent_count=4,
        video_download_timeout=10,
        video_download_retry_count=5,
        video_download_main_splitter_sizes=[288, 1096],
        video_download_content_splitter_sizes=[176, 352, 310],
    )

    save_app_settings(settings)

    assert load_app_settings() == settings


def test_save_includes_video_download_fields(tmp_path, monkeypatch) -> None:
    settings_path = tmp_path / "settings.json"
    monkeypatch.setattr("krok_helper.settings.get_settings_path", lambda: settings_path)

    save_app_settings(AppSettings())

    payload = json.loads(settings_path.read_text(encoding="utf-8"))
    expected_keys = {
        "video_download_save_dir",
        "video_download_naming_rule",
        "video_download_custom_template",
        "video_download_concurrent_count",
        "video_download_timeout",
        "video_download_retry_count",
        "video_download_merge_video_audio",
        "video_download_download_thumbnail",
        "video_download_main_splitter_sizes",
        "video_download_content_splitter_sizes",
    }
    assert expected_keys <= payload.keys()


def test_save_includes_waveform_alignment_choice_fields(tmp_path, monkeypatch) -> None:
    settings_path = tmp_path / "settings.json"
    monkeypatch.setattr("krok_helper.settings.get_settings_path", lambda: settings_path)

    save_app_settings(
        AppSettings(
            align_target="audio",
            align_encode_mode="hardware",
            align_output_resolution="2160p",
            align_output_frame_rate="120",
            align_video_format="hevc",
            align_video_quality=22,
            align_pad_color="white",
            align_output_dir_mode="custom",
            align_output_custom_dir="D:/Aligned",
        )
    )

    payload = json.loads(settings_path.read_text(encoding="utf-8"))
    assert payload["align_target"] == "audio"
    assert payload["align_encode_mode"] == "hardware"
    assert payload["align_output_resolution"] == "2160p"
    assert payload["align_output_frame_rate"] == "120"
    assert payload["align_video_format"] == "hevc"
    assert payload["align_video_quality"] == 22
    assert payload["align_pad_color"] == "white"
    assert "align_force_1080p60" not in payload
    assert payload["align_output_dir_mode"] == "custom"
    assert payload["align_output_custom_dir"] == "D:/Aligned"


def test_load_with_unknown_keys_doesnt_crash(tmp_path, monkeypatch) -> None:
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"unknown": "ignored", "video_download_save_dir": "D:/Downloads"}),
        encoding="utf-8",
    )
    monkeypatch.setattr("krok_helper.settings.get_settings_path", lambda: settings_path)

    assert load_app_settings().video_download_save_dir == "D:/Downloads"


def test_invalid_video_download_splitter_sizes_fall_back_to_new_defaults(
    tmp_path, monkeypatch
) -> None:
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps(
            {
                "video_download_main_splitter_sizes": [320],
                "video_download_content_splitter_sizes": [176, -1, 300],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("krok_helper.settings.get_settings_path", lambda: settings_path)

    settings = load_app_settings()

    assert settings.video_download_main_splitter_sizes == []
    assert settings.video_download_content_splitter_sizes == []


def test_load_falls_back_to_legacy_karaoke_helper_settings(tmp_path, monkeypatch) -> None:
    settings_path = tmp_path / "Karaoke Studio" / "settings.json"
    legacy_path = tmp_path / "Karaoke Helper" / "settings.json"
    legacy_path.parent.mkdir(parents=True)
    legacy_path.write_text(json.dumps({"video_download_save_dir": "D:/LegacyDownloads"}), encoding="utf-8")
    monkeypatch.setattr("krok_helper.settings.get_settings_path", lambda: settings_path)
    monkeypatch.setattr("krok_helper.settings.get_legacy_settings_paths", lambda: [legacy_path])

    assert load_app_settings().video_download_save_dir == "D:/LegacyDownloads"


def test_load_invalid_waveform_alignment_choices_falls_back(tmp_path, monkeypatch) -> None:
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps(
            {
                "align_target": "bad",
                "align_encode_mode": "bad",
                "align_output_resolution": "999p",
                "align_output_frame_rate": "75",
                "align_video_format": "av1",
                "align_video_quality": 99,
                "align_pad_color": "pink",
                "align_output_dir_mode": "bad",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("krok_helper.settings.get_settings_path", lambda: settings_path)

    settings = load_app_settings()

    assert settings.align_target == "video"
    assert settings.align_encode_mode == "software"
    assert settings.align_output_resolution == "source"
    assert settings.align_output_frame_rate == "source"
    assert settings.align_video_format == "source"
    assert settings.align_video_quality == -1
    assert settings.align_pad_color == "black"
    assert settings.align_output_dir_mode == "source_video"


@pytest.mark.parametrize(
    ("legacy", "expected"),
    [(True, ("1080p", "60")), (False, ("source", "source"))],
)
def test_legacy_1080p60_switch_migrates_to_output_spec(tmp_path, monkeypatch, legacy, expected) -> None:
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(json.dumps({"align_force_1080p60": legacy}), encoding="utf-8")
    monkeypatch.setattr("krok_helper.settings.get_settings_path", lambda: settings_path)

    settings = load_app_settings()

    assert (settings.align_output_resolution, settings.align_output_frame_rate) == expected


def test_explicit_output_spec_wins_over_the_legacy_switch(tmp_path, monkeypatch) -> None:
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"align_force_1080p60": True, "align_output_resolution": "source", "align_output_frame_rate": "30"}),
        encoding="utf-8",
    )
    monkeypatch.setattr("krok_helper.settings.get_settings_path", lambda: settings_path)

    settings = load_app_settings()

    assert (settings.align_output_resolution, settings.align_output_frame_rate) == ("source", "30")

from __future__ import annotations

from krok_helper.video_download.ytdlp_service import YtDlpService


def normalize(message: str) -> str:
    return YtDlpService()._normalize_error_message(RuntimeError(message))


def test_ffmpeg_not_found_maps_to_friendly() -> None:
    assert "未找到 ffmpeg" in normalize("ffmpeg not found")


def test_ffmpeg_not_installed_maps_to_friendly() -> None:
    result = normalize("ffmpeg is not installed")

    assert result != "ffmpeg is not installed"
    assert "ffmpeg" in result


def test_requested_format_not_available_maps_to_friendly() -> None:
    assert "当前清晰度不可用" in normalize("requested format is not available")


def test_downloaded_file_empty_maps_to_youtube_hint() -> None:
    result = normalize("downloaded file is empty")

    assert "YouTube" in result
    assert "空文件" in result


def test_not_a_bot_maps_to_youtube_hint() -> None:
    result = normalize("Sign in to confirm you are not a bot")
    assert "机器人校验" in result
    assert "登录 YouTube" in result
    assert "Cookie 文件" in result
    assert "重新解析下载" in result


def test_login_required_maps_to_bilibili_hint() -> None:
    assert "Bilibili 登录状态" in normalize("login required")


def test_http_403_maps_to_friendly() -> None:
    assert "访问被拒绝" in normalize("HTTP Error 403: Forbidden")


def test_timed_out_maps_to_friendly() -> None:
    assert "网络超时" in normalize("The read operation timed out")


def test_unknown_error_returned_verbatim() -> None:
    assert normalize("some unknown failure") == "some unknown failure"


def test_missing_tool_error_preserves_data_for_display(monkeypatch):
    from PyQt6.QtCore import QTranslator
    from krok_helper import localization
    from krok_helper.messages import exception_message
    from krok_helper.video_download.video_download_page import _download_message
    from krok_helper.video_download.ytdlp_service import VideoDownloadError

    failure = VideoDownloadError(normalize("ffmpeg not found"))
    for code, expected in (("en_US", "ffmpeg was not found."), ("ja_JP", "ffmpeg が見つかりません。")):
        catalog = QTranslator()
        assert catalog.load(str(localization._CATALOG_DIR / f"workbench.{code}.qm"))
        monkeypatch.setattr(localization, "_catalog", catalog)
        assert _download_message(exception_message(failure)).startswith(expected)
        assert _download_message("外部工具 {detail}") == "外部工具 {detail}"

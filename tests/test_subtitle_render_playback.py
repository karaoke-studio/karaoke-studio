"""PlaybackController（单播放器统一 步骤2）单元测试。

真实音视频解码在 CI 不稳定，这里聚焦无需真实播放即可验证的契约：
flag 解析、媒体文件有效性判定、source 切换 / has_media、音量钳制、
播放状态三态→布尔映射、seek/position 不崩。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QUrl  # noqa: E402
from PyQt6.QtMultimedia import QMediaPlayer  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from krok_helper.subtitle_render.frontend.preview.playback import (  # noqa: E402
    PlaybackController,
    _is_real_media_file,
    unified_player_enabled,
)
from krok_helper.subtitle_render.frontend.preview import playback  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _new_controller(controllers: list[PlaybackController]) -> PlaybackController:
    ctrl = PlaybackController()
    controllers.append(ctrl)
    return ctrl


@pytest.fixture
def make_controller(qapp):  # noqa: ARG001
    """创建 controller 并在测试后确定性释放底层媒体对象（避免 3.14 退出期段错误）。"""
    controllers: list[PlaybackController] = []
    yield lambda: _new_controller(controllers)
    for ctrl in controllers:
        ctrl.shutdown()
        player = ctrl.media_player
        player.stop()
        player.setSource(QUrl())
        player.setAudioOutput(None)  # type: ignore[arg-type]
        player.deleteLater()
    qapp.processEvents()


def test_unified_player_flag(monkeypatch):
    monkeypatch.delenv("KROK_SUBTITLE_UNIFIED_PLAYER", raising=False)
    assert unified_player_enabled() is True  # 默认开
    for v in ("1", "true", "on", "YES"):
        monkeypatch.setenv("KROK_SUBTITLE_UNIFIED_PLAYER", v)
        assert unified_player_enabled() is True
    for v in ("0", "false", "off"):
        monkeypatch.setenv("KROK_SUBTITLE_UNIFIED_PLAYER", v)
        assert unified_player_enabled() is False


def test_is_real_media_file(tmp_path):
    assert _is_real_media_file(None) is False
    assert _is_real_media_file(tmp_path / "nope.mp4") is False
    empty = tmp_path / "empty.mp4"
    empty.write_bytes(b"")
    assert _is_real_media_file(empty) is False
    real = tmp_path / "x.wav"
    real.write_bytes(b"placeholder")
    assert _is_real_media_file(real) is True


def test_set_media_toggles_has_media(make_controller, tmp_path):
    ctrl = make_controller()
    assert ctrl.has_media() is False
    real = tmp_path / "song.wav"
    real.write_bytes(b"placeholder")
    ctrl.set_media(real)
    assert ctrl.has_media() is True
    ctrl.set_media(None)
    assert ctrl.has_media() is False
    # 非法路径也清空
    ctrl.set_media(tmp_path / "missing.mp4")
    assert ctrl.has_media() is False


def test_set_volume_clamps(make_controller):
    ctrl = make_controller()
    ctrl.set_volume(2.0)
    assert ctrl._audio_out.volume() == pytest.approx(1.0)  # noqa: SLF001
    ctrl.set_volume(-1.0)
    assert ctrl._audio_out.volume() == pytest.approx(0.0)  # noqa: SLF001
    ctrl.set_volume(0.5)
    assert ctrl._audio_out.volume() == pytest.approx(0.5)  # noqa: SLF001


def test_shutdown_clears_decoder_source(make_controller, tmp_path):
    ctrl = make_controller()
    media = tmp_path / "preview.wav"
    media.write_bytes(b"placeholder")
    ctrl.set_media(media)
    assert not ctrl.media_player.source().isEmpty()
    ctrl.shutdown()
    ctrl.shutdown()
    assert ctrl.media_player.source().isEmpty()
    assert ctrl.media_player.audioOutput() is None
    assert not ctrl.has_media()


def test_playback_state_maps_to_bool(make_controller):
    ctrl = make_controller()
    seen: list[bool] = []
    ctrl.playbackStateChanged.connect(seen.append)
    ctrl._on_state_changed(QMediaPlayer.PlaybackState.PlayingState)  # noqa: SLF001
    ctrl._on_state_changed(QMediaPlayer.PlaybackState.PausedState)  # noqa: SLF001
    ctrl._on_state_changed(QMediaPlayer.PlaybackState.StoppedState)  # noqa: SLF001
    assert seen == [True, False, False]


def test_play_noop_without_media(make_controller):
    ctrl = make_controller()
    # 无媒体时 play 不应进入播放态（避免空 source 的后端噪声）
    ctrl.play()
    assert ctrl.is_playing() is False


def test_seek_and_position_do_not_crash(make_controller):
    ctrl = make_controller()
    ctrl.seek(5_000)
    assert isinstance(ctrl.position(), int)
    assert isinstance(ctrl.duration(), int)


def test_preview_quality_switches_shared_player_to_cached_proxy(
    make_controller, monkeypatch, tmp_path
):
    ctrl = make_controller()
    source = tmp_path / "source.mp4"
    proxy = tmp_path / "source-540p.mp4"
    source.write_bytes(b"source")
    proxy.write_bytes(b"proxy")

    def prepared(path, quality="high"):
        return proxy if quality == "low" else Path(path)

    selected: list[Path] = []
    monkeypatch.setattr(
        playback.preview_media,
        "prepared_qt_playback_source",
        prepared,
    )
    monkeypatch.setattr(
        ctrl,
        "_set_player_source",
        lambda path, **_kwargs: selected.append(Path(path)),
    )

    ctrl.set_media(source)
    ctrl.set_preview_quality("low")

    assert selected == [source, proxy]


def test_preview_quality_cache_miss_keeps_current_source_while_preparing(
    make_controller, monkeypatch, tmp_path
):
    ctrl = make_controller()
    source = tmp_path / "source.mp4"
    source.write_bytes(b"source")
    requested: list[tuple[Path, str]] = []
    selected: list[Path] = []
    monkeypatch.setattr(
        playback.preview_media,
        "prepared_qt_playback_source",
        lambda path, quality="high": Path(path) if quality == "high" else None,
    )
    monkeypatch.setattr(
        ctrl,
        "_start_proxy_preparation",
        lambda path, quality: requested.append((Path(path), quality)),
    )
    monkeypatch.setattr(
        ctrl,
        "_set_player_source",
        lambda path, **_kwargs: selected.append(Path(path)),
    )

    ctrl.set_media(source)
    ctrl.set_preview_quality("medium")

    assert selected == [source]
    assert requested == [(source, "medium")]


class _RecordingPlayer:
    """PlaybackController 各 handler 用到的 QMediaPlayer 最小面。

    直接替换 controller._player 驱动 handler 级单测（构造时连接的信号落在
    真播放器上，测试里手工调用 handler 即可）。teardown 用的收尾方法委托给
    被替换下来的真播放器，保住 make_controller 的确定性释放契约。
    """

    def __init__(self, real_player):
        self._real = real_player
        self._position = 0
        self._state = QMediaPlayer.PlaybackState.StoppedState
        self.seeks: list[int] = []
        self.plays = 0

    def position(self) -> int:
        return self._position

    def playbackState(self):
        return self._state

    def setPosition(self, ms: int) -> None:
        self.seeks.append(int(ms))
        self._position = int(ms)

    def play(self) -> None:
        self.plays += 1

    # teardown 兜底：委托真播放器
    def stop(self) -> None:
        self._real.stop()

    def setSource(self, url) -> None:
        self._real.setSource(url)

    def setAudioOutput(self, output) -> None:
        self._real.setAudioOutput(output)

    def deleteLater(self) -> None:
        self._real.deleteLater()


def _armed_controller(make_controller, *, target_ms: int, resume: bool):
    ctrl = make_controller()
    player = _RecordingPlayer(ctrl._player)  # noqa: SLF001
    ctrl._player = player  # noqa: SLF001
    ctrl._source_restore = (target_ms, resume)  # noqa: SLF001
    return ctrl, player


def test_resume_restore_survives_backend_reload(make_controller):
    """播放中换源：后端二次重载把 position 冲回 0 时，恢复要能补回来。

    2026-11 真机首撞：代理转码完成后播放中换源，首次 LoadedMedia 就销毁
    恢复 + Buffering 中再 seek 触发 FFmpeg 后端二次重载（第二次 LoadingMedia
    落回 pos=0），播放直接从头重播。
    """
    ctrl, player = _armed_controller(make_controller, target_ms=68150, resume=True)
    emitted: list[int] = []
    ctrl.positionChanged.connect(emitted.append)

    # 首次 LoadedMedia：位置已在目标点（setSource 后的 setPosition 生效过）
    # → 不再回 seek（避免主动触发重载），只补播放。
    player._position = 68150  # noqa: SLF001
    ctrl._on_media_status_changed(QMediaPlayer.MediaStatus.LoadedMedia)  # noqa: SLF001
    assert player.seeks == []
    assert player.plays == 1
    assert ctrl._source_restore == (68150, True)  # noqa: SLF001 — 恢复保持武装

    # 后端内部重载：position 冲回 0、再次到 LoadedMedia → 幂等补位 + 续播。
    player._position = 0  # noqa: SLF001
    ctrl._on_media_status_changed(QMediaPlayer.MediaStatus.LoadedMedia)  # noqa: SLF001
    assert player.seeks == [68150]
    assert player.plays == 2

    # 播放确认回到目标点：恢复完成，位置事件恢复上抛。
    player._state = QMediaPlayer.PlaybackState.PlayingState  # noqa: SLF001
    player._position = 68200  # noqa: SLF001
    ctrl._on_position_changed(68200)  # noqa: SLF001
    assert ctrl._source_restore is None  # noqa: SLF001
    assert emitted == [68200]
    # 确认后的正常位置事件不再受恢复闸门影响。
    ctrl._on_position_changed(68700)  # noqa: SLF001
    assert emitted == [68200, 68700]


def test_resume_restore_gates_backward_positions_until_confirmed(make_controller):
    """恢复武装期间，重载回 0 的迟到位置不能上抛（UI 时钟不能被拽回起点）。

    前进到目标点前方的位置（播放中）必须上抛并确认完成——旧实现的对称
    闸门（|ms-目标|>80 全吞）会把这个确认事件也吞掉，恢复永远无法完成。
    """
    ctrl, player = _armed_controller(make_controller, target_ms=68150, resume=True)
    emitted: list[int] = []
    ctrl.positionChanged.connect(emitted.append)

    ctrl._on_position_changed(0)  # noqa: SLF001 — 重载落回 0
    ctrl._on_position_changed(500)  # noqa: SLF001
    assert emitted == []
    assert ctrl._source_restore == (68150, True)  # noqa: SLF001

    # 播放中前进到目标点前方（确认步）：上抛 + 恢复完成（旧代码在此仍吞）。
    player._state = QMediaPlayer.PlaybackState.PlayingState  # noqa: SLF001
    ctrl._on_position_changed(70000)  # noqa: SLF001
    assert emitted == [70000]
    assert ctrl._source_restore is None  # noqa: SLF001


def test_resume_restore_survives_transient_error_while_playing(make_controller):
    """播放仍在继续的瞬时错误：恢复保持武装，不能被良性信号丢弃。"""
    ctrl, player = _armed_controller(make_controller, target_ms=68150, resume=True)
    player._state = QMediaPlayer.PlaybackState.PlayingState  # noqa: SLF001
    ctrl._on_player_error(QMediaPlayer.Error.FormatError)  # noqa: SLF001
    assert ctrl._source_restore == (68150, True)  # noqa: SLF001


def test_resume_restore_dropped_on_stop(make_controller):
    """换源恢复进行中用户停止：恢复必须丢弃，且不得被后续 LoadedMedia 拉起。"""
    ctrl, player = _armed_controller(make_controller, target_ms=68150, resume=True)
    ctrl._has_media = True  # noqa: SLF001 — stop() 语义与媒体无关，但保持真实态
    ctrl.stop()
    assert ctrl._source_restore is None  # noqa: SLF001
    plays_before = player.plays
    # 迟到的 LoadedMedia 不得把刚停下的播放重新拉起，也不得再回 seek。
    player._position = 0  # noqa: SLF001
    ctrl._on_media_status_changed(QMediaPlayer.MediaStatus.LoadedMedia)  # noqa: SLF001
    assert player.plays == plays_before
    assert ctrl._source_restore is None  # noqa: SLF001


def test_resume_restore_dropped_at_end_of_media(make_controller):
    """恢复目标落在片尾附近、播放到 EndOfMedia：恢复必须丢弃，不得冻结。"""
    ctrl, player = _armed_controller(make_controller, target_ms=68150, resume=True)
    ctrl._on_media_status_changed(QMediaPlayer.MediaStatus.EndOfMedia)  # noqa: SLF001
    assert ctrl._source_restore is None  # noqa: SLF001
    assert ctrl.is_playing() is False


def test_same_path_source_resets_stale_restore(make_controller):
    """同路径重设源：旧恢复必须按新目标重写，不能把时间轴钉死在旧目标。

    场景：换源恢复还挂着（目标 90s）时重选同一背景视频，set_media 走
    同路径早退分支 seek 回 0——旧恢复若不清，position() 冻结在 90s 且
    低于 90s 的位置事件全被吞。
    """
    ctrl, player = _armed_controller(make_controller, target_ms=90000, resume=True)
    ctrl._active_playback_path = Path("C:/preview.mp4")  # noqa: SLF001
    ctrl._set_player_source(Path("C:/preview.mp4"), position_ms=0, resume=False)  # noqa: SLF001
    assert ctrl._source_restore == (0, False)  # noqa: SLF001 — 按新目标重写
    assert ctrl.position() == 0
    # 低位位置事件不被旧目标闸门吞掉。
    emitted: list[int] = []
    ctrl.positionChanged.connect(emitted.append)
    ctrl._on_position_changed(1200)  # noqa: SLF001
    assert emitted == [1200]


def test_resume_restore_drops_on_player_error(make_controller):
    """换源后加载失败：恢复必须丢弃，position()/is_playing() 不能冻结。"""
    ctrl, player = _armed_controller(make_controller, target_ms=68150, resume=True)
    ctrl._on_player_error(QMediaPlayer.Error.ResourceError)  # noqa: SLF001
    assert ctrl._source_restore is None  # noqa: SLF001
    assert ctrl.position() == player.position()
    assert ctrl.is_playing() is False


def test_silent_restore_completes_at_load(make_controller):
    """静默换源 / 首次加载：LoadedMedia 即完成（旧语义），不等待播放确认。

    若 resume=False 也保持武装，positionChanged 的首个事件（往往已越过
    80ms 确认窗）会被永久吞掉。
    """
    ctrl, player = _armed_controller(make_controller, target_ms=0, resume=False)
    emitted: list[int] = []
    ctrl.positionChanged.connect(emitted.append)

    player._position = 0  # noqa: SLF001
    ctrl._on_media_status_changed(QMediaPlayer.MediaStatus.LoadedMedia)  # noqa: SLF001
    assert player.seeks == []
    assert ctrl._source_restore is None  # noqa: SLF001
    # 恢复完成后，位置事件（包括距离旧目标很远的）正常上抛。
    ctrl._on_position_changed(25123)  # noqa: SLF001
    assert emitted == [25123]


def test_silent_restore_seeks_when_load_lands_before_target(make_controller):
    ctrl, player = _armed_controller(make_controller, target_ms=5000, resume=False)
    player._position = 0  # noqa: SLF001
    ctrl._on_media_status_changed(QMediaPlayer.MediaStatus.LoadedMedia)  # noqa: SLF001
    assert player.seeks == [5000]
    assert ctrl._source_restore is None  # noqa: SLF001


@pytest.mark.parametrize("codec_name", ["VP9", "H264"])
def test_vp9_decoder_workaround_reopens_once_and_preserves_transport(codec_name):
    from types import SimpleNamespace
    from PyQt6.QtMultimedia import QMediaFormat, QMediaMetaData, QPlaybackOptions

    class Player:
        def __init__(self):
            self.options = QPlaybackOptions()
            self.url = QUrl.fromLocalFile("C:/preview.mp4")
            self.sources = []
        def metaData(self):
            metadata = QMediaMetaData()
            metadata.insert(QMediaMetaData.Key.VideoCodec,
                            getattr(QMediaFormat.VideoCodec, codec_name))
            return metadata
        def playbackOptions(self):
            return QPlaybackOptions(self.options)
        def setPlaybackOptions(self, options):
            self.options = QPlaybackOptions(options)
        def source(self):
            return self.url
        def setSource(self, source):
            self.sources.append(source)
            self.url = source

    player = Player()
    ctrl = SimpleNamespace(_player=player, _active_playback_path=Path("C:/preview.mp4"),
                           _source_restore=None, position=lambda: 4321,
                           is_playing=lambda: True)
    changed = PlaybackController._apply_vp9_decoder_workaround(ctrl)
    expected = os.name == "nt" and codec_name == "VP9"
    assert changed is expected
    if expected:
        assert player.sources == [QUrl(), QUrl.fromLocalFile("C:/preview.mp4")]
        assert ctrl._source_restore == (4321, True)
        assert player.options.playbackIntent() == QPlaybackOptions.PlaybackIntent.LowLatencyStreaming
        assert not PlaybackController._apply_vp9_decoder_workaround(ctrl)
        assert len(player.sources) == 2
    else:
        assert not player.sources


def test_interlaced_media_forwards_flag_to_preview_proxy_preparation(
    make_controller, monkeypatch, tmp_path
):
    from krok_helper.subtitle_render.frontend.preview import preview_media

    ctrl = make_controller()
    media = tmp_path / "stage_1080i.mp4"
    media.write_bytes(b"fake-video")
    prepared_calls: list[tuple[Path, object, bool]] = []
    prep_calls: list[tuple[Path, object, bool]] = []

    def fake_prepared(path, quality="high", *, interlaced=False):
        prepared_calls.append((Path(path), quality, bool(interlaced)))
        return None

    def fake_preparation(path, quality="high", *, interlaced=False):
        prep_calls.append((Path(path), quality, bool(interlaced)))
        return None

    monkeypatch.setattr(preview_media, "prepared_qt_playback_source", fake_prepared)
    monkeypatch.setattr(preview_media, "qt_playback_preparation", fake_preparation)

    ctrl.set_media(media, interlaced=True)
    ctrl.set_preview_quality("low")

    assert prepared_calls == [(media, "high", True), (media, "low", True)]
    assert prep_calls == [(media, "high", True), (media, "low", True)]


def test_set_sources_mutes_video_and_plays_independent_audio(
    make_controller, monkeypatch, tmp_path
):
    ctrl = make_controller()
    video = tmp_path / "background.mp4"
    video.write_bytes(b"video")
    audio = tmp_path / "song.wav"
    audio.write_bytes(b"audio")
    monkeypatch.setattr(
        playback.preview_media,
        "prepared_qt_playback_source",
        lambda path, quality="high", **_kwargs: Path(path),
    )
    monkeypatch.setattr(
        playback.preview_media,
        "qt_playback_preparation",
        lambda *_args, **_kwargs: None,
    )

    ctrl.set_sources(video_path=video, audio_path=audio)

    assert Path(ctrl.media_player.source().toLocalFile()) == video
    assert ctrl._audio_out.isMuted() is True  # noqa: SLF001
    assert ctrl._dual_audio_player is not None  # noqa: SLF001
    assert Path(ctrl._dual_audio_player.source().toLocalFile()) == audio  # noqa: SLF001
    ctrl.set_volume(0.35)
    assert ctrl._dual_audio_out.volume() == pytest.approx(0.35)  # noqa: SLF001
    assert ctrl._audio_out.isMuted() is True  # noqa: SLF001

    ctrl.set_sources(video_path=video, audio_path=video)

    assert ctrl._dual_audio_player is None  # noqa: SLF001
    assert ctrl._audio_out.isMuted() is False  # noqa: SLF001
    assert Path(ctrl.media_player.source().toLocalFile()) == video


class _DualFakePlayer:
    """Lightweight media player used to check the two-source clock contract."""

    def __init__(
        self,
        *,
        real=None,
        duration: int = 0,
        position: int = 0,
        state=QMediaPlayer.PlaybackState.StoppedState,
        status=QMediaPlayer.MediaStatus.LoadedMedia,
    ) -> None:
        self._real = real
        self._duration = duration
        self._position = position
        self._state = state
        self._status = status
        self.seeks: list[int] = []
        self.plays = 0
        self.pauses = 0

    def duration(self) -> int:
        return self._duration

    def position(self) -> int:
        return self._position

    def playbackState(self):
        return self._state

    def mediaStatus(self):
        return self._status

    def play(self) -> None:
        self.plays += 1
        self._state = QMediaPlayer.PlaybackState.PlayingState

    def pause(self) -> None:
        self.pauses += 1
        self._state = QMediaPlayer.PlaybackState.PausedState

    def stop(self) -> None:
        self._state = QMediaPlayer.PlaybackState.StoppedState
        self._position = 0
        if self._real is not None:
            self._real.stop()

    def setPosition(self, ms: int) -> None:
        self.seeks.append(int(ms))
        self._position = int(ms)

    def setSource(self, url) -> None:
        if self._real is not None:
            self._real.setSource(url)

    def setAudioOutput(self, output) -> None:
        if self._real is not None:
            self._real.setAudioOutput(output)

    def deleteLater(self) -> None:
        if self._real is not None:
            self._real.deleteLater()


def test_dual_audio_clock_continues_video_after_audio_ends(make_controller):
    ctrl = make_controller()
    video = _DualFakePlayer(
        real=ctrl._player, duration=8_000, position=5_100,  # noqa: SLF001
        state=QMediaPlayer.PlaybackState.PlayingState,
    )
    audio = _DualFakePlayer(
        duration=5_000, position=5_000,
        status=QMediaPlayer.MediaStatus.EndOfMedia,
    )
    ctrl._player = video  # noqa: SLF001
    ctrl._dual_audio_player = audio  # noqa: SLF001
    ctrl._has_media = True  # noqa: SLF001

    assert ctrl.duration() == 8_000
    assert ctrl.position() == 5_100
    assert ctrl.is_playing() is True


def test_dual_audio_drives_video_and_pauses_video_at_its_end(make_controller):
    ctrl = make_controller()
    video = _DualFakePlayer(
        real=ctrl._player, duration=5_000, position=1_000,  # noqa: SLF001
        state=QMediaPlayer.PlaybackState.PlayingState,
    )
    audio = _DualFakePlayer(
        duration=8_000, position=1_000,
        state=QMediaPlayer.PlaybackState.PlayingState,
    )
    ctrl._player = video  # noqa: SLF001
    ctrl._dual_audio_player = audio  # noqa: SLF001
    ctrl._has_media = True  # noqa: SLF001
    emitted: list[int] = []
    ctrl.positionChanged.connect(emitted.append)

    audio._position = 1_500  # noqa: SLF001
    ctrl._on_dual_audio_position_changed(1_500)  # noqa: SLF001
    assert video.seeks[-1] == 1_500 and video.position() == 1_500
    assert emitted == [1_500]

    audio._position = 6_000  # noqa: SLF001
    ctrl._on_dual_audio_position_changed(6_000)  # noqa: SLF001
    assert video.playbackState() == QMediaPlayer.PlaybackState.PausedState
    assert ctrl.position() == 6_000
    assert ctrl.duration() == 8_000
    assert ctrl.is_playing() is True


def test_dual_audio_transport_controls_both_players(make_controller):
    ctrl = make_controller()
    video = _DualFakePlayer(real=ctrl._player, duration=8_000, position=1_000)  # noqa: SLF001
    audio = _DualFakePlayer(duration=8_000, position=1_000)
    ctrl._player = video  # noqa: SLF001
    ctrl._dual_audio_player = audio  # noqa: SLF001
    ctrl._has_media = True  # noqa: SLF001

    ctrl.play()
    assert video.plays == 1 and audio.plays == 1
    assert ctrl.is_playing() is True

    ctrl.pause()
    assert video.playbackState() == QMediaPlayer.PlaybackState.PausedState
    assert audio.playbackState() == QMediaPlayer.PlaybackState.PausedState

    ctrl.seek(2_345)
    assert video.position() == audio.position() == 2_345

    ctrl.stop()
    assert video.position() == audio.position() == 0

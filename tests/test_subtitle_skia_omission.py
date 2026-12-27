"""Leaving out what Skia cannot draw instead of rejecting the scene (retirement decision #2)."""
from dataclasses import replace

import numpy as np
import pytest

from test_subtitle_skia_protocol import application, binary, collect, selection, solid_title  # noqa: F401
from test_subtitle_skia_resolved import project  # noqa: F401
from krok_helper.subtitle_render.domain.models import Style
from krok_helper.subtitle_render.domain.timing import LineAnimationOverride, TimingChar, TimingLine, TimingTrack
from krok_helper.subtitle_render.engine.render import skia_omission
from krok_helper.subtitle_render.engine.render.skia_omission import (
    MAX_EXTRA_TRACKS, OmissionState, SceneInputs, omission_summary, run_with_omission,
)
from krok_helper.subtitle_render.native.sidecar import NativeRendererError, NativeRendererExitError
from krok_helper.subtitle_render.native.skia_backend import SkiaRendererProcess, is_scene_rejection


def _track(**line_fields):
    return TimingTrack(lines=[TimingLine(chars=[TimingChar('a', 0), TimingChar('b', 300)], end_ms=600, **line_fields)])


def test_product_omits_unsupported_elements_by_default():
    assert skia_omission.OMIT_UNSUPPORTED_BY_DEFAULT is True


def test_rejection_names_the_element_to_leave_out():
    track = _track(animation_override=LineAnimationOverride(sing_fx='petal'))
    state = OmissionState.start(SceneInputs(track, Style(sing_fx='petal', vertical=True)))
    assert state.advance('Skia 字幕粒子未支持此布局或方向')
    assert state.applied == ['particles']
    assert state.inputs.style.sing_fx == 'none' and state.inputs.style.vertical
    assert state.inputs.track.lines[0].animation_override.sing_fx == 'none'
    assert [str(notice) for notice in state.notices] == ['Skia 暂不支持，已省略：唱字粒子与扫字线粒子']


def test_vertical_reading_rejection_keeps_the_vertical_layout():
    state = OmissionState.start(SceneInputs(_track(), Style(vertical=True, lower_ruby_enabled=True)))
    assert state.advance('Skia 竖排注音包含未验证的读音字符')
    assert state.applied == ['ruby'] and state.inputs.style.vertical
    assert not state.inputs.style.lower_ruby_enabled


def test_unnamed_rejection_takes_the_least_visible_loss_that_changes_anything():
    state = OmissionState.start(SceneInputs(_track(), Style(sing_fx='none', title_overlays=[], entry_anim='fade')))
    assert state.advance('unexpected')
    # Nothing earlier on the ladder is in use; entry animations are.
    assert state.applied[-1] == 'animations' and state.inputs.style.entry_anim == 'none'
    assert state.advance('unexpected') is False


def test_text_rejections_fail_without_walking_the_ladder():
    state = OmissionState.start(SceneInputs(_track(), Style(sing_fx='heart', entry_anim='fade')))
    assert state.advance('Skia 当前绘制仅支持有矢量轮廓的字体单元') is False
    assert state.advance('Skia P04: outline unavailable (bitmap/color glyph not supported)') is False
    assert state.applied == [] and state.inputs.style.sing_fx == 'heart'
    # A text rejection that names an element still leaves that element out.
    named = OmissionState.start(SceneInputs(_track(), Style(lower_ruby_enabled=True)))
    assert named.advance('Skia 注音字形缺少矢量轮廓')
    assert named.applied == ['ruby']


def test_extra_tracks_beyond_the_limit_are_left_out_up_front():
    extras = tuple(_track() for _ in range(MAX_EXTRA_TRACKS + 2))
    state = OmissionState.start(SceneInputs(_track(), Style(), extras))
    assert len(state.inputs.extras) == MAX_EXTRA_TRACKS
    assert str(state.notices[0]) == 'Skia 最多绘制 15 条附加轨道，已省略其余 2 条'


def _lit_notices(tmp_path, **fields):
    style = Style(lit_enabled=True, lit_style='image', **fields)
    return [str(notice) for notice in OmissionState.start(SceneInputs(_track(), style)).notices]


def test_unreadable_signal_image_is_reported_up_front(tmp_path, monkeypatch):
    from PyQt6.QtGui import QImage, QImageReader

    assert _lit_notices(tmp_path) == ['指示灯形状为图片，但没有选择图片，已画成圆形']
    missing = tmp_path / 'gone.png'
    assert _lit_notices(tmp_path, lit_image_path=str(missing)) == [f'指示灯图片不存在，已画成圆形：{missing}']
    broken = tmp_path / 'logo.tif'
    broken.write_bytes(b'not an image')
    assert _lit_notices(tmp_path, lit_image_path=str(broken)) == [
        f'指示灯图片无法读取（格式不受支持或文件已损坏），已画成圆形：{broken}']
    good = tmp_path / 'logo.png'
    image = QImage(4, 4, QImage.Format.Format_ARGB32)
    image.fill(0xFFFF0000)
    assert image.save(str(good))
    assert _lit_notices(tmp_path, lit_image_path=str(good)) == []
    # Vertical layouts and non-image shapes never draw the image, so say nothing.
    assert _lit_notices(tmp_path, lit_image_path=str(missing), vertical=True) == []
    assert OmissionState.start(SceneInputs(_track(), Style(lit_enabled=True, lit_style='circle'))).notices == []
    from PyQt6.QtCore import QSize
    monkeypatch.setattr(QImageReader, 'size', lambda self: QSize(9000, 10))
    assert _lit_notices(tmp_path, lit_image_path=str(good)) == [
        f'指示灯图片超过 8192 像素，已画成圆形：{good}']


def test_decoration_preflight_omits_only_unreadable_active_images(tmp_path):
    """缺图不占位、不带回继承图，不影响同一行的其他角色或原工程。"""
    from PyQt6.QtGui import QImage
    from krok_helper.subtitle_render.domain.models import SubtitleStyleScheme
    from krok_helper.subtitle_render.domain.role_effects import RoleEffects

    good = tmp_path / 'good.png'
    image = QImage(12, 8, QImage.Format.Format_ARGB32)
    image.fill(0xFFFF0000)
    assert image.save(str(good))
    bad = tmp_path / 'truncated.png'
    bad.write_bytes(good.read_bytes()[:36])
    absent = str(tmp_path / 'missing.png')
    role = RoleEffects(image_path=str(bad), sing='lift')
    style = Style(image_path=str(good), custom_style_schemes={
        'lead': SubtitleStyleScheme(role_effects=role),
        'unused': SubtitleStyleScheme(role_effects=RoleEffects(image_path='unused.png')),
    })
    track = _track()
    track.lines[0].chars[0] = replace(track.lines[0].chars[0], role_label='lead')
    extra = _track(animation_override=LineAnimationOverride(image_path=absent))
    source = SceneInputs(track, style, (extra, extra))
    state = OmissionState.start(source)
    assert len(state.notices) == 2
    assert state.inputs.style.image_path == str(good)
    assert state.inputs.style.custom_style_schemes['lead'].role_effects == replace(role, image_path='')
    assert all(t.lines[0].animation_override.image_path == '' for t in state.inputs.extras)
    assert source.style.custom_style_schemes['lead'].role_effects == role
    assert source.extras[0].lines[0].animation_override.image_path == absent

    # Relinking the same path refreshes the file identity before the next preview.
    assert image.save(str(bad))
    assert image.save(absent)
    restored = OmissionState.start(source)
    assert not restored.notices and restored.inputs == source


def test_run_with_omission_retries_only_scene_rejections():
    calls = []

    def attempt(inputs):
        calls.append(inputs.style.sing_fx)
        if inputs.style.sing_fx != 'none':
            raise ValueError('Skia 暂不支持此粒子类型、配色或扫字线组合')
        return 'built'

    result, notices = run_with_omission(SceneInputs(_track(), Style(sing_fx='heart')), attempt, is_scene_rejection)
    assert result == 'built' and calls == ['heart', 'none']
    assert str(omission_summary(notices)) == 'Skia 暂不支持，已省略：唱字粒子与扫字线粒子'

    def crash(inputs):
        raise NativeRendererExitError('sidecar exited')

    with pytest.raises(NativeRendererExitError):
        run_with_omission(SceneInputs(_track(), Style(sing_fx='heart')), crash, is_scene_rejection)


def test_title_with_too_many_rows_is_left_out_and_the_lyrics_still_draw(binary, project):  # noqa: F811
    track, style = project
    title = replace(solid_title(style), text_template='\n'.join(['T'] * 33))
    style = replace(style, title_overlays=[title])
    times = [400, 900, 1500]
    with SkiaRendererProcess(binary, selection=selection('raster'), omit_unsupported=False) as process:
        with pytest.raises(NativeRendererError):
            process.configure(track, style, width=640, height=360, fps=60)
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        process.configure(track, style, width=640, height=360, fps=60)
        frames, _ = collect(process, times)
        assert [str(notice) for notice in process.omitted] == ['Skia 暂不支持，已省略：标题']
    with SkiaRendererProcess(binary, selection=selection('raster')) as process:
        process.configure(track, replace(style, title_overlays=[]), width=640, height=360, fps=60)
        plain, _ = collect(process, times)
    assert all(frame[..., 3].any() for frame in frames)
    assert all(np.array_equal(a, b) for a, b in zip(frames, plain, strict=True))

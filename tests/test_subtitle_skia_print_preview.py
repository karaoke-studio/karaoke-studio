"""The print filters use the same pixels in Quick preview and transparent export."""
import pytest

import test_subtitle_skia_preview as preview
from test_subtitle_skia_preview import qml_dir


@pytest.mark.parametrize('kind', ['ink_bleed', 'risograph', 'pixel_dither'])
def test_print_filter_quick_preview_matches_offscreen_and_export(qml_dir, tmp_path, monkeypatch, kind):
    anchor = 'panel.set_style(style)\npanel.set_track(track)'
    assert preview.FLOATING_WINDOW.count(anchor) == 1
    setup = (f"style = replace(style, post_filter_enabled=True, post_filter_kind={kind!r}, "
             "post_filter_strength_pct=85, post_filter_param_pct=65)\n")
    script = preview.FLOATING_WINDOW.replace(anchor, setup + anchor)
    # Compare paper dots and pixel silhouettes at the Quick surface's actual DPR,
    # while the separate export comparison remains byte-exact at export resolution.
    script = script.replace('if vertical_effect or effect in {',
                            "if style.post_filter_kind in {'ink_bleed', 'risograph', 'pixel_dither'} or vertical_effect or effect in {")
    monkeypatch.setattr(preview, 'FLOATING_WINDOW', script)
    result = preview.run_floating_preview(qml_dir, compare_path=tmp_path)
    assert 'Quick, offscreen GPU and export pipe compared' in result

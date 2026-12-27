"""字体解析正确性：能力层逐 face 轴检测、实例决策、缺字回退与 IR 下发契约。

本文件是「解析正确 → CPU/GPU 一致 → 尽量保持 v4.2.x 放大表现」这条优先级
的可复现基线：

* 能力层：逐 face 判可变（静态/可变同名共存不再互相误伤）、斜体 face 清单。
* 决策层：weight+italic 联合匹配、合成加粗/倾斜标注、精确性/回退原因。
* 覆盖层：按文本簇判覆盖（组合符/变体选择符/控制符不误判），缺字时以
  Qt(CPU) 实测选字作为回退族名。
* 契约：IR 里 ``*_font_resolved`` 与 ``fallback_family`` 的出现条件。

环境相关断言一律先探测字体是否安装（不同机器字体集不同）。
"""

from __future__ import annotations

from PyQt6.QtGui import QFontDatabase, QFontInfo

from krok_helper.subtitle_render.engine.text.font_capabilities import (
    FontCapabilities,
    FontFace,
    clear_capabilities_cache,
    get_capabilities,
)
from krok_helper.subtitle_render.engine.text.weight_resolver import (
    FontRequest,
    resolve_instance,
)


def _require_family(family: str) -> None:
    """跳过条件：字体未安装 **或** 当前 Qt 平台没有字体库。

    offscreen 平台（本仓库 conftest 默认）枚举不到任何字体族——face 级
    断言在那种会话里只能跳过；真实平台（windows）下的端到端校验见
    ``tests/test_subtitle_render_font_resolution_windows.py``（子进程）。
    """
    import pytest

    if family in QFontDatabase.families():
        return
    if not QFontDatabase.families():
        pytest.skip("font database unavailable on this Qt platform (offscreen?)")
    pytest.skip(f"font family not installed: {family}")


def test_ir_font_slots_preserve_independent_card_families(monkeypatch):
    from krok_helper.subtitle_render.engine.text import font_weight
    from krok_helper.subtitle_render.engine.text.weight_resolver import ResolvedFontInstance
    from krok_helper.subtitle_render.native.protocol import apply_resolved_font_faces

    def resolve(family, weight, italic=False):
        return ResolvedFontInstance(
            requested=FontRequest(family, weight, italic), family=family,
            face_weight=weight, resource_path=f"{family}.otf",
        )

    monkeypatch.setattr(font_weight, "resolve_font_instance", resolve)
    payload = {
        "font_family": "Main", "font_weight": 400,
        "font_family_latin": "Latin", "latin_font_weight": 500,
        "ruby_font_family": "Ruby", "ruby_font_weight": 600,
        "ruby_font_family_latin": "RubyLatin", "ruby_latin_font_weight": 700,
    }
    apply_resolved_font_faces(payload)
    for slot, family, weight in (
        ("font", "Main", 400), ("latin_font", "Latin", 500),
        ("ruby_font", "Ruby", 600), ("ruby_latin_font", "RubyLatin", 700),
    ):
        assert payload[f"{slot}_resolved"]["resource_path"] == f"{family}.otf"
        assert payload[f"{slot}_resolved"]["weight"] == weight


def test_ruby_latin_resource_hint_uses_the_projected_family_inheritance(monkeypatch):
    from krok_helper.subtitle_render.engine.text import font_weight
    from krok_helper.subtitle_render.engine.text.weight_resolver import ResolvedFontInstance
    from krok_helper.subtitle_render.native.protocol import apply_resolved_font_faces

    def resolve(family, weight, italic=False):
        return ResolvedFontInstance(requested=FontRequest(family, weight, italic), family=family,
                                    face_weight=weight, resource_path=f"{family}.otf")

    monkeypatch.setattr(font_weight, "resolve_font_instance", resolve)
    for explicit, main_latin, ruby, expected in (
        ("RubyLatin", "MainLatin", "Ruby", "RubyLatin"),
        (None, "MainLatin", "Ruby", "MainLatin"),
        (None, None, "Ruby", "Ruby"),
        (None, None, None, "Main"),
    ):
        payload = {"font_family": "Main", "font_family_latin": main_latin,
                   "font_weight": 400, "latin_font_weight": 900,
                   "ruby_font_family": ruby, "ruby_font_family_latin": explicit,
                   "ruby_font_weight": 600}
        apply_resolved_font_faces(payload)
        assert payload["ruby_latin_font_resolved"]["resource_path"] == f"{expected}.otf"
        assert payload["ruby_latin_font_resolved"]["weight"] == 600


def test_partial_ruby_role_keeps_untouched_main_font_hints_inherited(monkeypatch):
    from krok_helper.subtitle_render.engine.text import font_weight
    from krok_helper.subtitle_render.engine.text.weight_resolver import ResolvedFontInstance
    from krok_helper.subtitle_render.native.protocol import apply_resolved_font_faces

    monkeypatch.setattr(font_weight, "resolve_font_instance", lambda family, weight, italic=False:
        ResolvedFontInstance(requested=FontRequest(family, weight, italic), family=family,
                             face_weight=weight, resource_path=f"{family}.otf"))
    role = {"font_family": None, "font_weight": None, "italic": None,
            "ruby_font_family": "Ruby", "ruby_font_family_latin": "RubyLatin"}
    apply_resolved_font_faces(role)
    assert "font_axis" not in role and "latin_font_axis" not in role
    assert role["ruby_font_resolved"]["resource_path"] == "Ruby.otf"
    assert role["ruby_latin_font_resolved"]["resource_path"] == "RubyLatin.otf"
    # This remains true when the same override is serialized again.
    apply_resolved_font_faces(role)
    assert "font_axis" not in role and "latin_font_axis" not in role
    color_only = {"font_family": None, "font_weight": None, "base_color": "#FFFFFF"}
    apply_resolved_font_faces(color_only)
    assert not any(k.endswith(("_axis", "_resolved")) for k in color_only)
    n3_reset = {"font_family": None, "font_weight": None, "n3_font_inheritance": True}
    apply_resolved_font_faces(n3_reset)
    assert all(n3_reset[prefix + "_axis"] is False
               for prefix in ("font", "latin_font", "ruby_font", "ruby_latin_font"))


def _cap(family: str, weights, italic_weights=(), **kwargs) -> FontCapabilities:
    faces = tuple(
        FontFace(w, f"w{w}", False) for w in sorted(weights)
    ) + tuple(FontFace(w, f"w{w} Italic", True) for w in sorted(italic_weights))
    return FontCapabilities(family=family, faces=faces, **kwargs)


# =========================================================================
# 能力层：逐 face 判可变 / 斜体清单
# =========================================================================


def test_named_instance_variable_family_marks_faces_variable():
    """Noto Sans SC 这类「一个 VF 文件注册多个命名实例」的族：逐 face 标可变。"""
    family = "Noto Sans SC"
    _require_family(family)
    clear_capabilities_cache()
    cap = get_capabilities(family)
    assert cap is not None
    assert cap.axis_present is True
    assert cap.axis_effective is True
    assert cap.variable_style is not None
    variable_face = cap.variable_face
    assert variable_face is not None
    assert variable_face.has_weight_axis
    assert (cap.axis_min, cap.axis_max) == (100.0, 900.0)
    # 族内不应存在「静态却带轴」的 face 判定
    assert all(face.is_variable for face in cap.faces)


def test_static_family_has_no_axis_present():
    """MS Gothic 单 face 静态族：axis_present False、无斜体 face。"""
    family = "MS Gothic"
    _require_family(family)
    clear_capabilities_cache()
    cap = get_capabilities(family)
    assert cap is not None
    assert cap.axis_present is False
    assert cap.axis_effective is False
    assert cap.variable_style is None
    assert cap.has_italic_face is False
    assert all(not face.is_variable for face in cap.faces)


def test_italic_family_reports_italic_faces():
    family = "Segoe UI"
    _require_family(family)
    clear_capabilities_cache()
    cap = get_capabilities(family)
    assert cap is not None
    assert cap.has_italic_face is True
    assert any(face.is_italic for face in cap.faces)


def test_capabilities_cache_invalidates_on_generation_bump():
    family = "MS Gothic"
    _require_family(family)
    first = get_capabilities(family)
    assert get_capabilities(family) is first
    clear_capabilities_cache()
    second = get_capabilities(family)
    assert second is not None
    assert second == first


def test_font_library_change_invalidates_fallback_and_coverage_caches(monkeypatch):
    from types import SimpleNamespace

    from krok_helper.subtitle_render.engine.text import font_fallback as fallback
    from krok_helper.subtitle_render.engine.text import font_weight
    from krok_helper.subtitle_render.engine.text.font_weight import clear_font_weight_cache

    # This test exercises cache generations, not Qt shaping. Mock the face
    # capture too: offscreen's box font can report isValid() yet crash inside
    # QRawFont.familyName() when no fonts are available.
    current = {"family": "First", "instance": object()}
    raw = SimpleNamespace(familyName=lambda: current["family"],
                          glyphIndexesForString=lambda text: [1] * len(text))
    line = SimpleNamespace(
        setLineWidth=lambda width: None,
        glyphRuns=lambda: [SimpleNamespace(rawFont=lambda: raw)],
    )
    monkeypatch.setattr(fallback, "slot_font", lambda *args: None)
    monkeypatch.setattr(fallback, "QTextLayout", lambda *args: SimpleNamespace(
        beginLayout=lambda: None, createLine=lambda: line, endLayout=lambda: None,
    ))
    monkeypatch.setattr(
        font_weight, "remember_fallback_face", lambda *args: current["instance"]
    )
    monkeypatch.setattr(fallback, "canonical_family", lambda family: family)
    monkeypatch.setattr(fallback, "missing_clusters", lambda *args: ("漢",))
    monkeypatch.setattr(
        fallback, "resolve_fallback_families", lambda *args: {"漢": "First"}
    )
    fallback.clear_font_fallback_cache()
    try:
        fallback.prewarm_fallback("Test", 400, False, ["漢"])
        assert fallback.lookup_fallback("Test", 400, False, "漢") == "First"
        assert fallback.lookup_fallback_instance("Test", 400, False, "漢") is current["instance"]
        assert fallback.missing_clusters_lookup("Test", 400, False, "漢") == ("漢",)

        clear_font_weight_cache()
        assert fallback.lookup_fallback("Test", 400, False, "漢") is None
        assert fallback.lookup_fallback_instance("Test", 400, False, "漢") is None
        assert fallback.missing_clusters_lookup("Test", 400, False, "漢") is None

        monkeypatch.setattr(
            fallback, "resolve_fallback_families", lambda *args: {"漢": "Second"}
        )
        current.update(family="Second", instance=object())
        fallback.prewarm_fallback("Test", 400, False, ["漢"])
        assert fallback.lookup_fallback("Test", 400, False, "漢") == "Second"
        assert fallback.lookup_fallback_instance("Test", 400, False, "漢") is current["instance"]
    finally:
        fallback.clear_font_fallback_cache()


# =========================================================================
# 决策层：weight + italic 联合匹配
# =========================================================================


def test_static_single_face_bold_italic_requests_both_simulations():
    """单 face 族（MS Gothic {400}）：700+斜体 = 合成加粗 + 合成倾斜。"""
    family = "MS Gothic"
    _require_family(family)
    clear_capabilities_cache()
    cap = get_capabilities(family)
    instance = resolve_instance(
        cap, FontRequest(family=family, weight=700, italic=True)
    )
    assert instance.face_weight == 400
    assert instance.synthetic_bold is True
    assert instance.synthetic_italic is True
    assert instance.exact is False
    assert instance.reason == "synthetic_bold"
    assert instance.axis_value is None


def test_static_real_italic_face_is_not_synthetic():
    """有真实斜体 face 的族：斜体请求命中该 face，不标合成倾斜。"""
    family = "Segoe UI"
    _require_family(family)
    clear_capabilities_cache()
    cap = get_capabilities(family)
    instance = resolve_instance(
        cap, FontRequest(family=family, weight=400, italic=True)
    )
    assert instance.synthetic_italic is False
    assert instance.exact is True
    assert instance.reason is None
    assert instance.face_style is not None


def test_variable_family_italic_request_keeps_axis_instance():
    """真可变族 + 斜体：走轴实例（族内无斜体 face ⇒ 合成倾斜）。"""
    family = "Noto Sans SC"
    _require_family(family)
    clear_capabilities_cache()
    cap = get_capabilities(family)
    instance = resolve_instance(
        cap, FontRequest(family=family, weight=700, italic=True)
    )
    assert instance.is_variable is True
    assert instance.axis_value == 700.0
    assert instance.face_weight == 700
    assert instance.synthetic_italic is True
    assert instance.synthetic_bold is False
    assert instance.exact is True


def test_variable_axis_clamped_marks_out_of_range():
    family = "Noto Sans SC"
    _require_family(family)
    clear_capabilities_cache()
    cap = get_capabilities(family)
    instance = resolve_instance(cap, FontRequest(family=family, weight=1000))
    assert instance.axis_value == 900.0
    assert instance.exact is False
    assert instance.reason == "axis_clamped"
    assert instance.mark == "越界"


def test_missing_family_decision_is_explicit():
    clear_capabilities_cache()
    instance = resolve_instance(None, FontRequest(family="__none__", weight=700))
    assert instance.reason == "missing_family"
    assert instance.axis_value is None
    assert instance.face_style is None
    assert instance.exact is False


def test_axis_declared_but_ineffective_reports_flag_not_axis():
    """表里有 wght 轴但渲染无差异（伪可变）：按静态解析并如实标注。"""
    cap = _cap(
        "PseudoVF",
        weights=(400,),
        axis_min=100.0,
        axis_max=900.0,
        axis_present=True,
        axis_effective=False,
    )
    instance = resolve_instance(cap, FontRequest(family="PseudoVF", weight=700))
    assert instance.axis_value is None
    assert instance.axis_ineffective is True
    assert instance.synthetic_bold is True


def test_identity_is_path_free_and_descriptive():
    cap = _cap("Segoe UI", weights=(400, 700))
    instance = resolve_instance(cap, FontRequest(family="Segoe UI", weight=700))
    identity = instance.identity
    assert "Segoe UI" in identity
    assert "\\" not in identity and ":" not in identity
    assert "w=700" in identity


# =========================================================================
# 决策 ↔ 引擎实测交叉验证
# =========================================================================


def test_italic_synthesis_prediction_matches_engine_styles():
    """斜体合成标注 ↔ Qt 实际命中 face 交叉验证。

    QFontInfo.styleName() 报出的 style 不在族内真实 face 清单 ⇒ Qt 走了
    合成倾斜。实测（2026-10-11）：MS Gothic/Yu Gothic/Microsoft YaHei/
    Noto Sans SC 无斜体 face ⇒ 返回 'Oblique' 系合成名；Segoe UI/Meiryo
    有真实斜体 face ⇒ 返回清单内名字。
    """
    import pytest
    from PyQt6.QtGui import QGuiApplication

    from krok_helper.subtitle_render.engine.text.font_weight import (
        build_weight_font,
    )

    if QGuiApplication.platformName() != "windows":
        pytest.skip("只有 Windows 字体引擎会报出合成斜体的 style 名")
    checks = (
        ("MS Gothic", 400),
        ("Yu Gothic", 400),
        ("Microsoft YaHei", 400),
        ("Noto Sans SC", 400),
        ("Segoe UI", 400),
        ("Meiryo", 400),
    )
    seen = 0
    for family, weight in checks:
        if family not in QFontDatabase.families():
            continue
        clear_capabilities_cache()
        cap = get_capabilities(family)
        instance = resolve_instance(
            cap, FontRequest(family=family, weight=weight, italic=True)
        )
        font = build_weight_font(family, 64, weight, italic=True)
        info = QFontInfo(font)
        real_styles = list(QFontDatabase.styles(family))
        engine_synth_italic = info.styleName() not in real_styles
        assert instance.synthetic_italic == engine_synth_italic, (
            f"{family}: predicted synthetic_italic="
            f"{instance.synthetic_italic} but engine reported "
            f"{info.styleName()!r} (faces={real_styles})"
        )
        seen += 1
    if seen == 0:
        pytest.skip("no probe fonts installed")


def test_static_snap_rule_matches_engine_pick():
    """静态就近匹配（平局取更接近 Normal(400) 的 face）↔ QFontInfo 实测一致。"""
    from krok_helper.subtitle_render.engine.text.font_weight import (
        build_weight_font,
    )

    family = "Segoe UI"
    _require_family(family)
    clear_capabilities_cache()
    cap = get_capabilities(family)
    for weight in (350, 500, 650, 800):
        instance = resolve_instance(cap, FontRequest(family=family, weight=weight))
        info = QFontInfo(build_weight_font(family, 48, weight))
        real = {
            style: int(QFontDatabase.weight(family, style))
            for style in QFontDatabase.styles(family)
            if not QFontDatabase.italic(family, style)
        }
        engine_style = info.styleName()
        # 合成加粗时 Qt 报「合成的 Bold」名（不在真实清单里）——只校验非合成档。
        if engine_style in real:
            assert real[engine_style] == instance.face_weight, (
                f"{family}@{weight}: predicted face {instance.face_weight} "
                f"but engine picked {engine_style}({real[engine_style]})"
            )

# =========================================================================
# 多轴：ital / slnt 轴表达斜体（而不是合成倾斜）+ 全轴最终值表
# =========================================================================


def _face_with_axes(style: str, weight: int, axes) -> FontFace:
    weight_axis = None
    for tag, _mn, default, _mx in axes:
        if tag == "wght":
            weight_axis = (min(a[1] for a in axes if a[0] == "wght"),
                           default,
                           max(a[3] for a in axes if a[0] == "wght"))
    return FontFace(
        weight,
        style,
        False,
        is_variable=weight_axis is not None,
        axis_min=weight_axis[0] if weight_axis else None,
        axis_max=weight_axis[2] if weight_axis else None,
        axis_default=weight_axis[1] if weight_axis else None,
        axes=tuple(axes),
    )


def test_italic_uses_ital_axis_instead_of_synthesis():
    """族内无斜体 face 但带 ital 轴：走轴（ital=1），不合成倾斜。"""
    face = _face_with_axes("t", 400, (("ital", 0.0, 0.0, 1.0),))
    cap = FontCapabilities(family="t", faces=(face,))
    instance = resolve_instance(cap, FontRequest(family="t", weight=400, italic=True))
    assert instance.italic_axis_tag == "ital"
    assert instance.italic_axis_value == 1.0
    assert instance.synthetic_italic is False
    assert instance.axis_values == (("ital", 1.0),)


def test_italic_uses_slnt_axis_with_css_oblique_angle():
    """slnt 轴：取 CSS `oblique 14deg` 的 -14°，越界按轴范围钳制。"""
    face = _face_with_axes("t", 400, (("slnt", -15.0, 0.0, 0.0),))
    cap = FontCapabilities(family="t", faces=(face,))
    instance = resolve_instance(cap, FontRequest(family="t", weight=400, italic=True))
    assert (instance.italic_axis_tag, instance.italic_axis_value) == ("slnt", -14.0)
    assert instance.synthetic_italic is False

    narrow = _face_with_axes("t", 400, (("slnt", -8.0, 0.0, 0.0),))
    clamped = resolve_instance(
        FontCapabilities(family="t", faces=(narrow,)),
        FontRequest(family="t", weight=400, italic=True),
    )
    assert clamped.italic_axis_value == -8.0  # 轴范围只有 -8，钳到端点


def test_italic_axis_prefers_ital_over_slnt():
    face = _face_with_axes("t", 400, (("ital", 0.0, 0.0, 1.0), ("slnt", -15.0, 0.0, 0.0)))
    cap = FontCapabilities(family="t", faces=(face,))
    instance = resolve_instance(cap, FontRequest(family="t", weight=400, italic=True))
    assert instance.italic_axis_tag == "ital"


def test_axis_table_pins_defaults_and_overrides():
    """全轴最终值表：默认打底，wght 与斜体轴按请求覆盖。"""
    face = _face_with_axes(
        "t", 400, (("wght", 300.0, 400.0, 900.0), ("opsz", 5.0, 10.5, 36.0))
    )
    cap = FontCapabilities(
        family="t", faces=(face,), axis_min=300.0, axis_max=900.0,
        axis_default=400.0, axis_effective=True, axis_present=True,
        variable_style="t",
    )
    instance = resolve_instance(cap, FontRequest(family="t", weight=650))
    assert dict(instance.axis_values) == {"wght": 650.0, "opsz": 10.5}

    with_italic = resolve_instance(
        FontCapabilities(
            family="u",
            faces=(_face_with_axes("u", 400, (("ital", 0.0, 0.0, 1.0), ("opsz", 5.0, 10.5, 36.0))),),
        ),
        FontRequest(family="u", weight=400, italic=True),
    )
    assert dict(with_italic.axis_values) == {"ital": 1.0, "opsz": 10.5}


def test_axis_italic_keeps_exactness_and_mark_clean():
    face = _face_with_axes("t", 400, (("slnt", -15.0, 0.0, 0.0),))
    instance = resolve_instance(
        FontCapabilities(family="t", faces=(face,)),
        FontRequest(family="t", weight=400, italic=True),
    )
    assert instance.exact is True
    assert instance.mark is None
    assert "slnt" in instance.identity

# =========================================================================
# 回归：[P1] 非 BMP 字素簇切分、同族直立/斜体双 VF 的轴选择
# =========================================================================


def test_grapheme_clusters_handle_non_bmp_characters():
    """QTextBoundaryFinder 给的是 UTF-16 位置，切 Python 串前必须换算成码点下标。

    回归：``'😀AB'`` 曾切成 ``('😀A','B','')``、``'𠮷野家'`` 曾切成 ``('𠮷野','家','')``
    —— 缺字检测与回退缓存会拿错文本（生僻汉字/emoji 尤其明显）。
    """
    from krok_helper.subtitle_render.engine.text.font_fallback import grapheme_clusters

    assert grapheme_clusters("😀AB") == ("😀", "A", "B")
    assert grapheme_clusters("𠮷野家") == ("𠮷", "野", "家")
    assert grapheme_clusters("あがA") == ("あ", "が", "A")
    assert grapheme_clusters("éx") == ("é", "x")
    assert grapheme_clusters("") == ()
    # 簇拼接必须还原原串（任何位置都不应有丢字/并字）
    for text in ("😀AB", "𠮷野家", "あがA", "a𠮷😀b"):
        assert "".join(grapheme_clusters(text)) == text


def test_italic_uses_variable_face_from_request_pool():
    """同族直立/斜体各一份可变字体：斜体请求必须用**斜体那份**的 wght 轴。

    回归：族级 variable_style 通常指向 Regular，按族级单值判断会让斜体池里
    没有它而退回静态分支——轴值固定成字体默认实例（实测 Italic 550 →
    Italic 400），插值失效。
    """
    upright = _face_with_axes("Regular", 400, (("wght", 100.0, 400.0, 900.0),))
    italic = _face_with_axes("Italic", 400, (("wght", 100.0, 400.0, 900.0),))
    italic = FontFace(
        italic.weight, "Italic", True,
        is_variable=True, axis_min=100.0, axis_max=900.0, axis_default=400.0,
        axes=(("wght", 100.0, 400.0, 900.0),),
    )
    cap = FontCapabilities(
        family="Dual", faces=(upright, italic),
        axis_min=100.0, axis_max=900.0, axis_default=400.0,
        axis_effective=True, axis_present=True, variable_style="Regular",
    )
    instance = resolve_instance(cap, FontRequest(family="Dual", weight=550, italic=True))
    assert instance.is_variable is True
    assert instance.face_style == "Italic"
    assert instance.axis_value == 550.0
    assert dict(instance.axis_values) == {"wght": 550.0}

    clamped = resolve_instance(cap, FontRequest(family="Dual", weight=950, italic=True))
    assert clamped.face_style == "Italic"
    assert clamped.axis_value == 900.0  # 用斜体那份的轴范围钳制

    # 直立请求仍走直立那份
    upright_request = resolve_instance(cap, FontRequest(family="Dual", weight=550))
    assert upright_request.face_style == "Regular"
    assert upright_request.axis_value == 550.0


def test_font_fallback_clusters_preserve_ipa_ties_and_unicode17_boundaries():
    from krok_helper.subtitle_render.engine.text.font_fallback import grapheme_clusters
    assert grapheme_clusters("t̃͡ʃɛ̃") == ("t̃͡ʃ", "ɛ̃")
    assert grapheme_clusters("t͡,a") == ("t͡", ",", "a")
    assert grapheme_clusters("a\u1acfa\u1ade") == ("a\u1acf", "a", "\u1ade")
    assert grapheme_clusters("a\U00016d63\U00016d67") == ("a", "\U00016d63\U00016d67")

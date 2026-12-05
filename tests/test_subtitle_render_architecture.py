"""Dependency guardrails for the subtitle-render package."""

from __future__ import annotations

import ast
from collections import defaultdict
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys


ROOT = Path("krok_helper/subtitle_render")
PACKAGE = "krok_helper.subtitle_render"


def _module_name(path: Path) -> str:
    relative = path.relative_to(ROOT).with_suffix("")
    parts = [PACKAGE, *relative.parts]
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _module_files() -> dict[str, Path]:
    return {_module_name(path): path for path in ROOT.rglob("*.py")}


def _import_targets(module: str, path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    package = module if path.name == "__init__.py" else module.rpartition(".")[0]
    targets: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            targets.update(alias.name for alias in node.names)
            continue
        if not isinstance(node, ast.ImportFrom):
            continue
        if node.level:
            package_parts = package.split(".")
            keep = len(package_parts) - (node.level - 1)
            base = ".".join(package_parts[:keep])
            target = base + (f".{node.module}" if node.module else "")
        else:
            target = node.module or ""
        targets.add(target)
        targets.update(
            f"{target}.{alias.name}" for alias in node.names if alias.name != "*"
        )
    return targets


def _internal_dependencies() -> dict[str, set[str]]:
    files = _module_files()
    dependencies: dict[str, set[str]] = {module: set() for module in files}
    for module, path in files.items():
        for target in _import_targets(module, path):
            candidate = target
            while candidate.startswith(PACKAGE):
                if candidate in files:
                    if candidate != module:
                        dependencies[module].add(candidate)
                    break
                candidate, separator, _ = candidate.rpartition(".")
                if not separator:
                    break
    return dependencies


def _dependency_cycles(graph: dict[str, set[str]]) -> list[tuple[str, ...]]:
    index = 0
    stack: list[str] = []
    on_stack: set[str] = set()
    indices: dict[str, int] = {}
    lowlinks: dict[str, int] = {}
    components: list[tuple[str, ...]] = []

    def visit(module: str) -> None:
        nonlocal index
        indices[module] = index
        lowlinks[module] = index
        index += 1
        stack.append(module)
        on_stack.add(module)

        for dependency in graph[module]:
            if dependency not in indices:
                visit(dependency)
                lowlinks[module] = min(lowlinks[module], lowlinks[dependency])
            elif dependency in on_stack:
                lowlinks[module] = min(lowlinks[module], indices[dependency])

        if lowlinks[module] != indices[module]:
            return
        component: list[str] = []
        while True:
            dependency = stack.pop()
            on_stack.remove(dependency)
            component.append(dependency)
            if dependency == module:
                break
        if len(component) > 1:
            components.append(tuple(sorted(component)))

    for module in graph:
        if module not in indices:
            visit(module)
    return sorted(components)


def test_subtitle_render_engine_does_not_depend_on_frontend() -> None:
    forbidden = f"{PACKAGE}.frontend"
    violations: dict[str, list[str]] = defaultdict(list)
    for path in (ROOT / "engine").rglob("*.py"):
        module = _module_name(path)
        for target in _import_targets(module, path):
            if target == forbidden or target.startswith(f"{forbidden}."):
                violations[module].append(target)

    assert not violations


def test_subtitle_render_non_ui_state_does_not_depend_on_frontend() -> None:
    forbidden = f"{PACKAGE}.frontend"
    paths = (
        ROOT / "domain" / "background.py",
        ROOT / "contracts.py",
        ROOT / "engine" / "export" / "export_command.py",
        ROOT / "engine" / "export" / "render_job.py",
        ROOT / "engine" / "export" / "render_job_policy.py",
        ROOT / "engine" / "ruby" / "timing.py",
        ROOT / "domain" / "paint.py",
        ROOT / "serialization" / "paint.py",
        ROOT / "project" / "controller.py",
        ROOT / "project" / "load.py",
        ROOT / "project" / "recovery.py",
        ROOT / "project" / "resources.py",
        ROOT / "project" / "recent.py",
        ROOT / "settings" / "screen.py",
        ROOT / "settings" / "preferences.py",
        ROOT / "settings" / "property_controllers.py",
        ROOT / "project" / "session.py",
        ROOT / "settings" / "store.py",
        ROOT / "sources" / "loader.py",
        ROOT / "sources" / "reload.py",
        ROOT / "engine" / "timing" / "timecode.py",
        ROOT / "domain" / "timing.py",
        ROOT / "serialization" / "timing.py",
    )
    violations: dict[str, list[str]] = defaultdict(list)
    for path in paths:
        module = _module_name(path)
        for target in _import_targets(module, path):
            if target == forbidden or target.startswith(f"{forbidden}."):
                violations[module].append(target)

    assert not violations


def test_domain_value_modules_are_grouped_in_one_package() -> None:
    domain_root = ROOT / "domain"
    module_names = {"background.py", "models.py", "paint.py", "timing.py"}

    assert {"__init__.py", *module_names} <= {
        path.name for path in domain_root.glob("*.py")
    }
    assert not any((ROOT / name).exists() for name in module_names)


def test_moved_domain_modules_keep_their_public_import_paths() -> None:
    for module_name in ("background", "models", "paint", "timing"):
        compatibility_module = importlib.import_module(f"{PACKAGE}.{module_name}")
        domain_module = importlib.import_module(f"{PACKAGE}.domain.{module_name}")

        assert compatibility_module is domain_module


def test_background_consumers_use_the_focused_domain_contract() -> None:
    legacy_names = {
        "Background",
        "BackgroundSource",
        "background_sequence_frame_path",
        "infer_image_sequence_pattern",
    }
    violations: dict[str, list[str]] = defaultdict(list)
    for path in ROOT.rglob("*.py"):
        if path.name in {"background.py", "models.py"}:
            continue
        module = _module_name(path)
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        for node in ast.walk(tree):
            if (
                not isinstance(node, ast.ImportFrom)
                or node.module != f"{PACKAGE}.domain.models"
            ):
                continue
            imported = {alias.name for alias in node.names} & legacy_names
            if imported:
                violations[module].extend(sorted(imported))

    assert not violations


def test_paint_consumers_use_the_focused_domain_contract() -> None:
    legacy_names = {
        "ColorFillMode",
        "ColorLayerKey",
        "ColorStateKey",
        "KaraokeColors",
        "KaraokeColorState",
        "PaintFill",
        "_paint_fill",
    }
    violations: dict[str, list[str]] = defaultdict(list)
    for path in ROOT.rglob("*.py"):
        if path.name in {"models.py", "paint.py"}:
            continue
        module = _module_name(path)
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        for node in ast.walk(tree):
            if (
                not isinstance(node, ast.ImportFrom)
                or node.module != f"{PACKAGE}.domain.models"
            ):
                continue
            imported = {alias.name for alias in node.names} & legacy_names
            if imported:
                violations[module].extend(sorted(imported))

    assert not violations


def test_timing_consumers_use_the_focused_domain_contract() -> None:
    legacy_names = {
        "EntryAnimation",
        "ExitAnimation",
        "GuideSymbol",
        "KaraokeAnimation",
        "LineAnimationOverride",
        "LineBreakKind",
        "RubyAnnotation",
        "SubtitleLoadingSettings",
        "SubtitleSource",
        "TimingChar",
        "TimingLine",
        "TimingTrack",
        "TimingTrackMeta",
        "TrackPage",
        "TrackPagePlan",
        "TrackSection",
        "guide_symbol_has_visual",
        "guide_symbol_replacement_count",
        "guide_symbol_replaces_prefix",
        "guide_symbol_role_labels",
        "guide_symbol_with_role_labels",
        "line_visible_chars",
        "timing_line_start_ms",
    }
    violations: dict[str, list[str]] = defaultdict(list)
    for path in ROOT.rglob("*.py"):
        if path.name in {"models.py", "timing.py"}:
            continue
        module = _module_name(path)
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        for node in ast.walk(tree):
            if (
                not isinstance(node, ast.ImportFrom)
                or node.module != f"{PACKAGE}.domain.models"
            ):
                continue
            imported = {alias.name for alias in node.names} & legacy_names
            if imported:
                violations[module].extend(sorted(imported))

    assert not violations


def test_timing_codec_consumers_use_the_focused_persistence_contract() -> None:
    legacy_names = {
        "guide_symbol_from_dict",
        "guide_symbol_to_dict",
        "line_animation_override_from_dict",
        "line_animation_override_to_dict",
        "subtitle_loading_settings_from_dict",
        "subtitle_loading_settings_to_dict",
        "track_page_plan_from_dict",
        "track_page_plan_to_dict",
    }
    violations: dict[str, list[str]] = defaultdict(list)
    for path in ROOT.rglob("*.py"):
        if (
            path == ROOT / "domain" / "models.py"
            or path == ROOT / "serialization" / "timing.py"
        ):
            continue
        module = _module_name(path)
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        for node in ast.walk(tree):
            if (
                not isinstance(node, ast.ImportFrom)
                or node.module != f"{PACKAGE}.domain.models"
            ):
                continue
            imported = {alias.name for alias in node.names} & legacy_names
            if imported:
                violations[module].extend(sorted(imported))

    assert not violations


def test_render_job_consumers_use_the_export_contract() -> None:
    violations: dict[str, list[str]] = defaultdict(list)
    for path in ROOT.rglob("*.py"):
        if path.name == "renderer.py":
            continue
        module = _module_name(path)
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            if node.module != f"{PACKAGE}.engine.renderer":
                continue
            if any(alias.name == "RenderJob" for alias in node.names):
                violations[module].append("RenderJob")

    assert not violations


def test_subtitle_render_host_contract_has_no_implementation_dependencies() -> None:
    path = ROOT / "contracts.py"
    targets = _import_targets(f"{PACKAGE}.contracts", path)
    forbidden_roots = (
        "PyQt6",
        "krok_helper.subtitle_render.engine",
        "krok_helper.subtitle_render.frontend",
        "krok_helper.subtitle_render.domain.models",
        "krok_helper.subtitle_render.native.backend",
    )

    assert not {
        target
        for target in targets
        if any(target == root or target.startswith(f"{root}.") for root in forbidden_roots)
    }


def test_subtitle_render_internal_import_graph_is_acyclic() -> None:
    assert _dependency_cycles(_internal_dependencies()) == []


def test_native_modules_are_grouped_behind_one_package_boundary() -> None:
    native_root = ROOT / "native"
    assert {"__init__.py", "protocol.py", "sidecar.py", "skia_backend.py"} <= {
        path.name for path in native_root.glob("*.py")
    }
    assert not (ROOT / "native_backend.py").exists()
    assert not (ROOT / "native_protocol.py").exists()


def test_n3_compatibility_modules_are_grouped_behind_one_package_boundary() -> None:
    module_names = {
        "font_catalog.py",
        "font_fallback.py",
        "font_scheme.py",
        "project_import.py",
        "template_import.py",
    }
    n3_root = ROOT / "n3"
    assert {"__init__.py", *module_names} <= {
        path.name for path in n3_root.glob("*.py")
    }
    assert not any(
        (ROOT / name).exists()
        for name in {
            "n3_font_catalog.py",
            "n3_font_fallback.py",
            "n3_font_scheme.py",
            "n3_template_import.py",
            "n3proj_import.py",
        }
    )


def test_project_modules_are_grouped_behind_one_package_boundary() -> None:
    module_names = {
        "controller.py",
        "load.py",
        "recent.py",
        "recovery.py",
        "resources.py",
        "session.py",
        "store.py",
    }
    project_root = ROOT / "project"
    assert {"__init__.py", *module_names} <= {
        path.name for path in project_root.glob("*.py")
    }
    assert not any(
        (ROOT / name).exists()
        for name in {
            "project_controller.py",
            "project_load.py",
            "project_recovery.py",
            "project_resources.py",
            "project_store.py",
            "recent_projects.py",
            "session.py",
        }
    )


def test_settings_modules_are_grouped_behind_one_package_boundary() -> None:
    module_names = {
        "bridge.py",
        "preferences.py",
        "property_controllers.py",
        "screen.py",
        "store.py",
    }
    settings_root = ROOT / "settings"
    assert {"__init__.py", *module_names} <= {
        path.name for path in settings_root.glob("*.py")
    }
    assert not any(
        (ROOT / name).exists()
        for name in {
            "preferences.py",
            "property_controllers.py",
            "screen_settings.py",
            "settings_bridge.py",
            "settings_store.py",
        }
    )


def test_property_panel_delegates_normalized_style_updates() -> None:
    controller_path = ROOT / "settings" / "property_controllers.py"
    panel_path = ROOT / "frontend" / "properties" / "property_panel.py"
    controller_tree = ast.parse(controller_path.read_text(encoding="utf-8-sig"))
    panel_tree = ast.parse(panel_path.read_text(encoding="utf-8-sig"))
    controller_members = {
        node.name
        for node in controller_tree.body
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert {
        "PropertyStyleController",
        "StyleUpdateResult",
        "normalize_style_changes",
        "scheme_has_legacy_color_values",
    } <= controller_members

    panel_class = next(
        node
        for node in panel_tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PropertyPanel"
    )
    update_method = next(
        node
        for node in panel_class.body
        if isinstance(node, ast.FunctionDef) and node.name == "_update_style"
    )
    delegated_calls = {
        node.func.attr
        for node in ast.walk(update_method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_style_controller"
    }
    assert delegated_calls == {"update"}

    value_delegates = {
        method_name: {
            node.func.attr
            for node in ast.walk(
                next(
                    node
                    for node in panel_class.body
                    if isinstance(node, ast.FunctionDef)
                    and node.name == method_name
                )
            )
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Attribute)
            and node.func.value.attr == "_style_controller"
        }
        for method_name in {"_scheme_own_value", "_scheme_value"}
    }
    assert value_delegates == {
        "_scheme_own_value": {"own_value"},
        "_scheme_value": {"value"},
    }
    snapshot_delegates = {
        method_name: {
            node.func.attr
            for node in ast.walk(
                next(
                    node
                    for node in panel_class.body
                    if isinstance(node, ast.FunctionDef)
                    and node.name == method_name
                )
            )
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Attribute)
            and node.func.value.attr == "_style_controller"
        }
        for method_name in {"_current_karaoke_colors", "_current_scheme_snapshot"}
    }
    assert snapshot_delegates == {
        "_current_karaoke_colors": {"current_karaoke_colors"},
        "_current_scheme_snapshot": {"snapshot"},
    }

    panel_functions = {
        node.name
        for node in panel_tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert {
        "_normalize_decoration_kind",
        "_normalize_entry_animation",
        "_normalize_exit_animation",
        "_normalize_horizontal_align",
        "_normalize_horizontal_layout",
        "_normalize_karaoke_animation",
        "_normalize_line_position",
        "_normalize_lit_style",
        "_normalize_lit_transition_mode",
        "_normalize_viewport_align",
        "_legacy_after_text_fill",
        "_legacy_colors_from_panel",
        "_scheme_has_legacy_color_values",
        "_scheme_from_current",
        "_style_scheme_changes",
    }.isdisjoint(panel_functions)

    targets = _import_targets(
        f"{PACKAGE}.settings.property_controllers",
        controller_path,
    )
    assert f"{PACKAGE}.frontend" not in targets
    assert not any(target.startswith(f"{PACKAGE}.frontend.") for target in targets)


def test_property_panel_delegates_role_scheme_lifecycle() -> None:
    controller_path = ROOT / "settings" / "property_controllers.py"
    panel_path = ROOT / "frontend" / "properties" / "property_panel.py"
    controller_tree = ast.parse(controller_path.read_text(encoding="utf-8-sig"))
    panel_tree = ast.parse(panel_path.read_text(encoding="utf-8-sig"))
    role_controller = next(
        node
        for node in controller_tree.body
        if isinstance(node, ast.ClassDef) and node.name == "RoleSchemeController"
    )
    methods = {
        node.name
        for node in role_controller.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert {
        "add_scheme_changes",
        "apply_scheme_changes",
        "delete_changes",
        "import_preset_changes",
        "rename_changes",
    } <= methods

    panel_class = next(
        node
        for node in panel_tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PropertyPanel"
    )
    expected = {
        "_add_custom_scheme": {"add_scheme_changes"},
        "_apply_preset_to_current_target": {"apply_scheme_changes"},
        "_delete_current_role": {"delete_changes"},
        "_import_preset_schemes": {"import_preset_changes"},
        "_rename_current_role": {"rename_changes"},
    }
    actual = {}
    for method_name in expected:
        method = next(
            node
            for node in panel_class.body
            if isinstance(node, ast.FunctionDef) and node.name == method_name
        )
        actual[method_name] = {
            node.func.attr
            for node in ast.walk(method)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Attribute)
            and node.func.value.attr == "_role_controller"
            and node.func.attr
            in {
                "add_scheme_changes",
                "apply_scheme_changes",
                "delete_changes",
                "import_preset_changes",
                "rename_changes",
            }
        }
    assert actual == expected


def test_serialization_modules_are_grouped_behind_one_package_boundary() -> None:
    serialization_root = ROOT / "serialization"
    assert {"__init__.py", "compat.py", "paint.py", "timing.py"} <= {
        path.name for path in serialization_root.glob("*.py")
    }
    assert not (ROOT / "forward_compat.py").exists()
    assert not (ROOT / "paint_codec.py").exists()
    assert not (ROOT / "timing_codec.py").exists()


def test_source_modules_are_grouped_behind_one_package_boundary() -> None:
    module_names = {
        "guide_symbols.py",
        "loader.py",
        "reload.py",
        "subtitles.py",
        "sug.py",
    }
    sources_root = ROOT / "sources"
    assert {"__init__.py", *module_names} <= {
        path.name for path in sources_root.glob("*.py")
    }
    assert not any(
        (ROOT / name).exists()
        for name in {
            "guide_symbols.py",
            "source_loader.py",
            "source_reload.py",
            "subtitle_sources.py",
            "sug_project.py",
        }
    )


def test_layout_plan_builder_has_no_painter_dependency() -> None:
    module = f"{PACKAGE}.engine.layout.plan.builder"
    targets = _import_targets(
        module,
        ROOT / "engine/layout/plan/builder.py",
    )

    assert f"{PACKAGE}.engine.painter" not in targets


def test_display_schedule_projection_has_no_painter_dependency() -> None:
    owner = f"{PACKAGE}.engine.layout.display.schedule"
    schedule_path = ROOT / "engine/layout/display/schedule.py"
    targets = _import_targets(owner, schedule_path)

    assert f"{PACKAGE}.engine.painter" not in targets

    tree = ast.parse(schedule_path.read_text(encoding="utf-8-sig"))
    resolver_fields = {
        node.target.id
        for class_node in tree.body
        if isinstance(class_node, ast.ClassDef)
        and class_node.name == "DisplayScheduleResolvers"
        for node in class_node.body
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
    }
    assert resolver_fields == {"display_lines"}


def test_display_resolver_has_no_painter_dependency() -> None:
    owner = f"{PACKAGE}.engine.layout.display.resolver"
    path = ROOT / "engine/layout/display/resolver.py"
    targets = _import_targets(owner, path)

    assert f"{PACKAGE}.engine.painter" not in targets


def test_layout_plan_orchestrator_has_explicit_painter_free_resolvers() -> None:
    owner = f"{PACKAGE}.engine.layout.plan.orchestrator"
    targets = _import_targets(
        owner,
        ROOT / "engine/layout/plan/orchestrator.py",
    )

    assert f"{PACKAGE}.engine.painter" not in targets

    source = (ROOT / "engine/layout/plan/orchestrator.py").read_text(
        encoding="utf-8-sig"
    )
    tree = ast.parse(source)
    resolver_fields = {
        node.target.id
        for class_node in tree.body
        if isinstance(class_node, ast.ClassDef)
        and class_node.name == "LayoutPlanResolvers"
        for node in class_node.body
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
    }
    assert resolver_fields == {
        "display_lines",
        "page_offset_windows",
        "char_intervals",
        "metrics_identity",
        "respect_page_plan",
        "retain_plan",
    }
    assert f"{PACKAGE}.engine.layout.line.qt_geometry" not in targets
    assert any(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
               and isinstance(node.func.value, ast.Name) and node.func.value.id == "resolvers"
               and node.func.attr == "char_intervals" for node in ast.walk(tree))


def test_page_offset_plan_has_no_painter_dependency() -> None:
    owner = f"{PACKAGE}.engine.layout.plan.page_offsets"
    plan_path = ROOT / "engine/layout/plan/page_offsets.py"
    targets = _import_targets(owner, plan_path)

    assert f"{PACKAGE}.engine.painter" not in targets

    tree = ast.parse(plan_path.read_text(encoding="utf-8-sig"))
    resolver_fields = {
        node.target.id
        for class_node in tree.body
        if isinstance(class_node, ast.ClassDef)
        and class_node.name == "PageOffsetResolvers"
        for node in class_node.body
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
    }
    assert resolver_fields == {"display_lines", "measure_lines"}
    method = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "resolve_page_offset_windows"
    )
    calls = {
        node.func.id
        for node in ast.walk(method)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert {
        "build_page_offset_windows",
        "cached_page_offset_windows",
        "store_page_offset_windows",
    } <= calls

    selector = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "page_offsets_at_time"
    )
    assert any(
        isinstance(node, ast.Compare)
        for node in ast.walk(selector)
    )


def test_guide_metrics_and_image_resources_have_no_painter_dependency() -> None:
    modules = (
        (f"{PACKAGE}.engine.guide.metrics", ROOT / "engine/guide/metrics.py"),
        (
            f"{PACKAGE}.engine.render.image_resource",
            ROOT / "engine/render/image_resource.py",
        ),
    )
    for owner, path in modules:
        targets = _import_targets(owner, path)

        assert f"{PACKAGE}.engine.painter" not in targets


def test_guide_engine_modules_are_grouped_in_one_domain_package() -> None:
    guide_root = ROOT / "engine" / "guide"
    assert {"__init__.py", "metrics.py", "semantics.py"} <= {
        path.name for path in guide_root.glob("*.py")
    }
    assert not any(
        (ROOT / "engine" / name).exists()
        for name in ("guide_metrics.py", "guide_semantics.py")
    )


def test_text_engine_modules_are_grouped_in_one_domain_package() -> None:
    text_root = ROOT / "engine" / "text"
    assert {"__init__.py", "layout.py", "metrics.py"} <= {
        path.name for path in text_root.glob("*.py")
    }
    assert not any(
        (ROOT / "engine" / name).exists()
        for name in ("text_layout.py", "text_metrics.py")
    )


def test_layout_engine_modules_are_grouped_in_one_domain_package() -> None:
    module_names = {
        "layout_context.py",
    }
    layout_root = ROOT / "engine" / "layout"
    assert {"__init__.py", *module_names} <= {
        path.name for path in layout_root.glob("*.py")
    }
    assert not any((ROOT / "engine" / name).exists() for name in module_names)
    line_root = layout_root / "line"
    assert {"__init__.py", "geometry.py", "style.py"} <= {
        path.name for path in line_root.glob("*.py")
    }
    assert not any(
        (layout_root / name).exists()
        for name in {"line_geometry.py", "line_style.py", "qt_line_geometry.py"}
    )
    plan_root = layout_root / "plan"
    assert {
        "__init__.py",
        "builder.py",
        "cache.py",
        "model.py",
        "orchestrator.py",
        "page_offsets.py",
        "semantic.py",
    } <= {path.name for path in plan_root.glob("*.py")}
    assert not any(
        (layout_root / name).exists()
        for name in {
            "layout_plan.py",
            "layout_plan_builder.py",
            "layout_plan_cache.py",
            "layout_plan_orchestrator.py",
            "layout_plan_projection.py",
            "page_offset_plan.py",
            "semantic_plan.py",
        }
    )
    display_root = layout_root / "display"
    assert {
        "__init__.py",
        "diagnostics.py",
        "resolver.py",
        "schedule.py",
        "signal.py",
    } <= {path.name for path in display_root.glob("*.py")}
    assert not any(
        (layout_root / name).exists()
        for name in {
            "display_resolver.py",
            "display_schedule.py",
            "layout_diagnostics.py",
            "signal_semantics.py",
        }
    )
    page_root = layout_root / "page"
    assert {
        "__init__.py",
        "assignment.py",
        "pagination.py",
        "placement.py",
        "plan.py",
    } <= {path.name for path in page_root.glob("*.py")}
    assert not any(
        (layout_root / name).exists()
        for name in {
            "layout_assignment.py",
            "line_pagination.py",
            "page_placement.py",
            "page_plan.py",
        }
    )


def test_layout_package_has_no_painter_dependency() -> None:
    painter_module = f"{PACKAGE}.engine.painter"
    layout_root = ROOT / "engine" / "layout"

    offenders = set()
    for path in layout_root.rglob("*.py"):
        relative_module = path.relative_to(ROOT).with_suffix("")
        module = f"{PACKAGE}." + ".".join(relative_module.parts)
        if painter_module in _import_targets(module, path):
            offenders.add(path.relative_to(layout_root).as_posix())

    assert offenders == set()


def test_export_engine_modules_are_grouped_in_one_domain_package() -> None:
    module_names = {
        "encoder_select.py",
        "export_command.py",
        "native_export.py",
        "render_job.py",
        "render_job_policy.py",
    }
    export_root = ROOT / "engine" / "export"
    assert {"__init__.py", *module_names} <= {
        path.name for path in export_root.glob("*.py")
    }
    assert not any((ROOT / "engine" / name).exists() for name in module_names)


def test_render_engine_modules_are_grouped_in_one_domain_package() -> None:
    module_names = {
        "image_resource.py",
        "render_ir.py",
    }
    render_root = ROOT / "engine" / "render"
    assert {"__init__.py", *module_names} <= {
        path.name for path in render_root.glob("*.py")
    }
    assert not any((ROOT / "engine" / name).exists() for name in module_names)
    # Stage 4 of the legacy renderer retirement removed the Painter/D2D packages.
    for legacy in ("core", "elements", "adapters", "effects"):
        assert not (render_root / legacy).exists()
    assert not (ROOT / "engine" / "painter.py").exists()


def test_timing_engine_modules_are_grouped_in_one_domain_package() -> None:
    module_names = {"auto_chorus.py", "show_time.py", "timecode.py", "timeline.py"}
    timing_root = ROOT / "engine" / "timing"
    assert {"__init__.py", *module_names} <= {
        path.name for path in timing_root.glob("*.py")
    }
    assert not any((ROOT / "engine" / name).exists() for name in module_names)
    assert not (ROOT / "auto_chorus.py").exists()
    assert not (ROOT / "timecode.py").exists()


def test_style_engine_modules_are_grouped_in_one_domain_package() -> None:
    module_names = {
        "style_semantics.py",
        "title_semantics.py",
    }
    style_root = ROOT / "engine" / "style"
    assert {"__init__.py", *module_names} <= {
        path.name for path in style_root.glob("*.py")
    }
    assert not any((ROOT / "engine" / name).exists() for name in module_names)


def test_ruby_engine_modules_are_grouped_in_one_domain_package() -> None:
    ruby_root = ROOT / "engine" / "ruby"
    assert {
        "__init__.py",
        "layout.py",
        "selection.py",
        "style.py",
        "timing.py",
    } <= {path.name for path in ruby_root.glob("*.py")}
    assert not any(
        (ROOT / "engine" / name).exists()
        for name in (
            "ruby_layout.py",
            "ruby_selection.py",
            "ruby_style.py",
            "ruby_timing.py",
        )
    )


def test_workflow_frontend_modules_are_grouped_in_one_domain_package() -> None:
    module_names = {
        "background_tasks.py",
        "export_controller.py",
        "export_runtime.py",
        "export_view.py",
        "import_controller.py",
    }
    workflow_root = ROOT / "frontend" / "workflow"
    assert {"__init__.py", *module_names} <= {
        path.name for path in workflow_root.glob("*.py")
    }
    assert not any((ROOT / "frontend" / name).exists() for name in module_names)


def test_export_view_has_one_frontend_owner() -> None:
    owner = f"{PACKAGE}.frontend.workflow.export_view"
    export_view_path = ROOT / "frontend/workflow/export_view.py"
    window_path = ROOT / "frontend/main_window.py"
    export_view_tree = ast.parse(export_view_path.read_text(encoding="utf-8-sig"))
    window_tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    aliases = {
        "EXPORT_DIR_CUSTOM": None,
        "EXPORT_DIR_SOURCE_VIDEO": None,
        "EXPORT_PREVIEW_DEFAULT_WIDTH": "_EXPORT_PREVIEW_DEFAULT_WIDTH",
        "EXPORT_PREVIEW_MIN_WIDTH": "_EXPORT_PREVIEW_MIN_WIDTH",
        "ExportLocationDialog": "_ExportLocationDialog",
        "ExportMonitorView": "_ExportMonitorView",
        "ExportWorkspaceView": None,
        "export_preview_width": "_export_preview_width",
        "format_elapsed_seconds": "_format_elapsed_seconds",
        "format_eta_seconds": "_format_eta_seconds",
        "format_warning_lines": "_format_warning_lines",
        "physical_preview_size": "_physical_preview_size",
        "scaled_preview_pixmap": "_scaled_preview_pixmap",
    }
    coordinator_helpers = {
        "sync_export_preset_enabled",
        # 主窗口调用同步函数，控件更新实现仍由 export_view 持有。
        "sync_export_quality_controls",
    }
    owned_members = {
        "ExportWorkspaceControls",
        "make_card_icon_badge",
        "make_export_card",
        "make_export_spin",
        "make_labeled_export_control",
    }
    imported = {
        alias.name: alias.asname
        for node in window_tree.body
        if isinstance(node, ast.ImportFrom) and node.module == owner
        for alias in node.names
        if alias.name in aliases
    }
    imported_helpers = {
        alias.name
        for node in window_tree.body
        if isinstance(node, ast.ImportFrom) and node.module == owner
        for alias in node.names
        if alias.name in coordinator_helpers and alias.asname is None
    }
    window_imports_from_owner = {
        alias.name
        for node in window_tree.body
        if isinstance(node, ast.ImportFrom) and node.module == owner
        for alias in node.names
    }
    export_members = {
        node.name
        for node in export_view_tree.body
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
    }
    export_members.update(
        target.id
        for node in export_view_tree.body
        if isinstance(node, (ast.Assign, ast.AnnAssign))
        for target in (
            node.targets if isinstance(node, ast.Assign) else [node.target]
        )
        if isinstance(target, ast.Name)
    )
    window_members = {
        node.name
        for node in window_tree.body
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
    }
    window_members.update(
        target.id
        for node in window_tree.body
        if isinstance(node, (ast.Assign, ast.AnnAssign))
        for target in (
            node.targets if isinstance(node, ast.Assign) else [node.target]
        )
        if isinstance(target, ast.Name)
    )
    compatibility_names = {alias or name for name, alias in aliases.items()}

    assert imported == aliases
    assert imported_helpers == coordinator_helpers
    assert owned_members.isdisjoint(window_imports_from_owner)
    assert set(aliases) | coordinator_helpers | owned_members <= export_members
    assert compatibility_names.isdisjoint(window_members)
    assert {
        "_export_spin",
        "_labeled_export_control",
        "_make_card_icon_badge",
        "_make_export_card",
    }.isdisjoint(window_members)
    targets = _import_targets(owner, export_view_path)
    assert f"{PACKAGE}.frontend.main_window" not in targets


def test_dialog_frontend_modules_are_grouped_in_one_domain_package() -> None:
    module_names = {
        "auto_chorus_dialog.py",
        "fluent_dialogs.py",
        "guide_replacement.py",
        "workspace_dialogs.py",
    }
    dialogs_root = ROOT / "frontend" / "dialogs"
    assert {"__init__.py", *module_names} <= {
        path.name for path in dialogs_root.glob("*.py")
    }
    assert not any((ROOT / "frontend" / name).exists() for name in module_names)


def test_workspace_dialogs_have_one_frontend_owner() -> None:
    owner = f"{PACKAGE}.frontend.dialogs.workspace_dialogs"
    dialog_path = ROOT / "frontend/dialogs/workspace_dialogs.py"
    window_path = ROOT / "frontend/main_window.py"
    dialog_tree = ast.parse(dialog_path.read_text(encoding="utf-8-sig"))
    window_tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    aliases = {
        "GuideSymbolSettingsDialog": "_GuideSymbolSettingsDialog",
        "LayoutIssue": "_LayoutIssue",
        "LayoutIssuesDialog": "_LayoutIssuesDialog",
        "SubtitleLoadingSettingsDialog": "_SubtitleLoadingSettingsDialog",
        "TimingIssue": "_TimingIssue",
        "layout_issue_icon": "_layout_issue_icon",
    }
    imported = {
        alias.name: alias.asname
        for node in window_tree.body
        if isinstance(node, ast.ImportFrom) and node.module == owner
        for alias in node.names
        if alias.name in aliases
    }
    dialog_members = {
        node.name
        for node in dialog_tree.body
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
    }
    window_members = {
        node.name
        for node in window_tree.body
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
    }

    assert imported == aliases
    assert set(aliases) <= dialog_members
    assert set(aliases.values()).isdisjoint(window_members)
    targets = _import_targets(owner, dialog_path)
    assert f"{PACKAGE}.frontend.main_window" not in targets


def test_editor_frontend_modules_are_grouped_in_one_domain_package() -> None:
    module_names = {"edit_history.py", "lyrics_list.py", "timeline_view.py"}
    editor_root = ROOT / "frontend" / "editor"
    assert {"__init__.py", *module_names} <= {
        path.name for path in editor_root.glob("*.py")
    }
    assert not any((ROOT / "frontend" / name).exists() for name in module_names)


def test_subtitle_render_window_delegates_edit_history_dispatch() -> None:
    window_path = ROOT / "frontend" / "main_window.py"
    window_module = f"{PACKAGE}.frontend.main_window"
    targets = _import_targets(window_module, window_path)
    assert f"{PACKAGE}.frontend.editor.edit_history" in targets

    tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    window_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "SubtitleRenderWindow"
    )
    expected_calls = {"_undo_edit": "undo_edit", "_redo_edit": "redo_edit"}
    for method_name, expected_call in expected_calls.items():
        method = next(
            node
            for node in window_class.body
            if isinstance(node, ast.FunctionDef) and node.name == method_name
        )
        calls = {
            node.func.id
            for node in ast.walk(method)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        }
        assert calls == {expected_call}

    history_path = ROOT / "frontend" / "editor" / "edit_history.py"
    assert f"{PACKAGE}.frontend.main_window" not in _import_targets(
        f"{PACKAGE}.frontend.editor.edit_history",
        history_path,
    )


def test_subtitle_render_window_delegates_role_assignments() -> None:
    window_path = ROOT / "frontend" / "main_window.py"
    tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    window_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "SubtitleRenderWindow"
    )
    method = next(
        node
        for node in window_class.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_on_lyrics_roles_changed"
    )
    calls = {
        node.func.id
        for node in ast.walk(method)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }

    assert {"assign_role_to_title_rows", "assign_role_to_track_rows"} <= calls
    assert "guide_symbol_with_role_labels" not in calls
    assert "normalize_title_char_role_labels" not in calls


def test_widget_frontend_modules_are_grouped_in_one_domain_package() -> None:
    module_names = {
        "drop_panel.py",
        "font_loading.py",
        "theme.py",
        "workspace_switcher.py",
    }
    widgets_root = ROOT / "frontend" / "widgets"
    assert {"__init__.py", *module_names} <= {
        path.name for path in widgets_root.glob("*.py")
    }
    assert not any((ROOT / "frontend" / name).exists() for name in module_names)


def test_subtitle_render_window_delegates_background_tasks() -> None:
    window_path = ROOT / "frontend" / "main_window.py"
    worker_path = ROOT / "frontend" / "workflow" / "background_tasks.py"
    worker_names = {"_RecoverySaveWorker", "_MediaProbeWorker", "_RenderWorker"}

    window_tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    worker_tree = ast.parse(worker_path.read_text(encoding="utf-8-sig"))
    inline_workers = {
        node.name for node in window_tree.body if isinstance(node, ast.ClassDef)
    } & worker_names
    extracted_workers = {
        node.name for node in worker_tree.body if isinstance(node, ast.ClassDef)
    } & worker_names

    assert inline_workers == set()
    assert extracted_workers == worker_names
    assert (
        f"{PACKAGE}.frontend.workflow.background_tasks"
        in _import_targets(f"{PACKAGE}.frontend.main_window", window_path)
    )


def test_subtitle_render_window_delegates_export_thread_wiring() -> None:
    window_path = ROOT / "frontend" / "main_window.py"
    window_module = f"{PACKAGE}.frontend.main_window"
    targets = _import_targets(window_module, window_path)

    assert f"{PACKAGE}.frontend.workflow.export_runtime" in targets
    tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    direct_worker_imports = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and node.module == f"{PACKAGE}.frontend.workflow.background_tasks"
        for alias in node.names
    }
    assert "_RenderWorker" not in direct_worker_imports
    window_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "SubtitleRenderWindow"
    )
    expected_calls = {
        "_start_render_export": {"is_active", "prepare", "start"},
        "_stop_render_export": {"cancel", "is_active"},
    }

    for method_name, expected in expected_calls.items():
        method = next(
            node
            for node in window_class.body
            if isinstance(node, ast.FunctionDef) and node.name == method_name
        )
        controller_calls = {
            node.func.attr
            for node in ast.walk(method)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Attribute)
            and node.func.value.attr == "_export_runtime_controller"
        }
        assert controller_calls == expected


def test_project_frontend_modules_are_grouped_in_one_domain_package() -> None:
    module_names = {
        "project_autosave.py",
        "project_commands.py",
        "project_recovery.py",
        "project_settings.py",
        "recent_projects.py",
        "source_watch.py",
    }
    project_root = ROOT / "frontend" / "project"
    assert {"__init__.py", *module_names} <= {
        path.name for path in project_root.glob("*.py")
    }
    assert not any((ROOT / "frontend" / name).exists() for name in module_names)


def test_subtitle_source_watch_runtime_has_one_frontend_owner() -> None:
    owner = f"{PACKAGE}.frontend.project.source_watch"
    runtime_path = ROOT / "frontend/project/source_watch.py"
    window_path = ROOT / "frontend/main_window.py"
    runtime_tree = ast.parse(runtime_path.read_text(encoding="utf-8-sig"))
    window_tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    aliases = {
        "SourceReloadDisposition": None,
        "SubtitleSourceWatchRuntime": None,
        "WatchedSubtitleState": "_WatchedSubtitleState",
        "subtitle_source_digest": None,
        "subtitle_source_key": None,
    }
    imported = {
        alias.name: alias.asname
        for node in window_tree.body
        if isinstance(node, ast.ImportFrom) and node.module == owner
        for alias in node.names
        if alias.name in aliases
    }
    runtime_members = {
        node.name
        for node in runtime_tree.body
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
    }
    window_classes = {
        node.name for node in window_tree.body if isinstance(node, ast.ClassDef)
    }

    assert imported == aliases
    assert set(aliases) | {"SourceReloadPreparation"} <= runtime_members
    assert "_WatchedSubtitleState" not in window_classes
    targets = _import_targets(owner, runtime_path)
    assert f"{PACKAGE}.frontend.main_window" not in targets

    window_class = next(
        node
        for node in window_tree.body
        if isinstance(node, ast.ClassDef) and node.name == "SubtitleRenderWindow"
    )
    delegated_methods = {
        "_set_subtitle_source_baseline": {"register_baseline"},
        "_sync_subtitle_source_watcher": {
            "apply_watch_sync",
            "register_baseline",
            "retain_states",
            "state",
            "watch_entries",
        },
        "_queue_subtitle_source_reload": {"queue"},
        "_process_subtitle_source_changes": set(),
        "_consume_subtitle_source_changes": {"take_pending"},
        "_reload_external_subtitle_source": set(),
        "_reload_external_subtitle_source_blocking": set(),
        "_start_external_source_reload": {"accept_readout", "retry", "state"},
        "_apply_external_track_reload": {"accept_prepared", "ignore_prepared"},
        "_start_sug_source_reload": {"accept_readout", "retry"},
    }
    for method_name, expected_calls in delegated_methods.items():
        method = next(
            node
            for node in window_class.body
            if isinstance(node, ast.FunctionDef) and node.name == method_name
        )
        runtime_calls = {
            node.func.attr
            for node in ast.walk(method)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Attribute)
            and node.func.value.attr == "_source_watch_runtime"
        }
        assert runtime_calls == expected_calls


def test_subtitle_render_window_delegates_auto_save_thread_lifecycle() -> None:
    window_path = ROOT / "frontend" / "main_window.py"
    window_module = f"{PACKAGE}.frontend.main_window"
    targets = _import_targets(window_module, window_path)

    assert f"{PACKAGE}.frontend.project.project_autosave" in targets
    tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    recovery_worker_imports = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and node.module == f"{PACKAGE}.frontend.workflow.background_tasks"
        for alias in node.names
    }
    assert "_RecoverySaveWorker" not in recovery_worker_imports
    inline_timer_assignments = {
        target.attr
        for node in ast.walk(tree)
        if isinstance(node, (ast.Assign, ast.AnnAssign))
        for target in (
            node.targets if isinstance(node, ast.Assign) else [node.target]
        )
        if isinstance(target, ast.Attribute)
        and target.attr in {"_auto_save_timer", "_periodic_auto_save_timer"}
    }
    assert inline_timer_assignments == set()


def test_subtitle_render_window_delegates_project_recovery_policy() -> None:
    window_path = ROOT / "frontend" / "main_window.py"
    window_module = f"{PACKAGE}.frontend.main_window"
    targets = _import_targets(window_module, window_path)

    assert f"{PACKAGE}.project.recovery" in targets
    tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    forbidden = {"invalidate_recovery_project", "scan_recovery_projects"}
    direct_policy_imports = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and node.module == f"{PACKAGE}.project.store"
        for alias in node.names
    } & forbidden
    assert direct_policy_imports == set()


def test_subtitle_render_window_delegates_recovery_prompt_flow() -> None:
    window_path = ROOT / "frontend" / "main_window.py"
    window_module = f"{PACKAGE}.frontend.main_window"
    targets = _import_targets(window_module, window_path)

    assert f"{PACKAGE}.frontend.project.project_recovery" in targets
    tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    window_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "SubtitleRenderWindow"
    )
    method = next(
        node
        for node in window_class.body
        if isinstance(node, ast.FunctionDef) and node.name == "check_crash_recovery"
    )
    prompt_literals = {
        node.value
        for node in ast.walk(method)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }
    assert "字幕项目恢复文件损坏" not in prompt_literals
    assert "发现字幕项目恢复数据" not in prompt_literals


def test_subtitle_render_window_delegates_native_project_commands() -> None:
    window_path = ROOT / "frontend" / "main_window.py"
    window_module = f"{PACKAGE}.frontend.main_window"
    targets = _import_targets(window_module, window_path)

    assert f"{PACKAGE}.frontend.project.project_commands" in targets
    tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    window_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "SubtitleRenderWindow"
    )
    methods = {
        node.name: node
        for node in window_class.body
        if isinstance(node, ast.FunctionDef)
        and node.name in {
            "_confirm_discard_changes",
            "_open_project",
            "_save_project_as",
        }
    }
    controller_calls = {
        node.func.attr
        for method in methods.values()
        for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_project_command_controller"
    }
    assert controller_calls == {
        "choose_open_path",
        "choose_save_path",
        "confirm_discard",
    }


def test_subtitle_render_window_delegates_recent_projects() -> None:
    window_path = ROOT / "frontend" / "main_window.py"
    window_module = f"{PACKAGE}.frontend.main_window"
    targets = _import_targets(window_module, window_path)

    assert f"{PACKAGE}.frontend.project.recent_projects" in targets
    tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    window_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "SubtitleRenderWindow"
    )
    method_names = {
        "_load_recent_projects",
        "_persist_recent_projects",
        "_rebuild_recent_projects_menu",
        "_set_recent_projects",
        "_record_recent_project",
        "_clear_recent_projects",
        "_open_recent_project",
    }
    controller_calls = {
        node.func.attr
        for method in window_class.body
        if isinstance(method, ast.FunctionDef) and method.name in method_names
        for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_recent_projects_controller"
    }
    assert controller_calls == {
        "clear",
        "load",
        "open",
        "persist",
        "rebuild_menu",
        "record",
        "set_paths",
    }


def test_subtitle_render_window_imports_project_settings_dialog() -> None:
    window_path = ROOT / "frontend" / "main_window.py"
    window_module = f"{PACKAGE}.frontend.main_window"

    assert (
        f"{PACKAGE}.frontend.project.project_settings"
        in _import_targets(window_module, window_path)
    )
    tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    inline_dialogs = {
        node.name
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "_AutoSaveSettingsDialog"
    }
    assert inline_dialogs == set()


def test_subtitle_render_window_delegates_project_resource_policy() -> None:
    window_path = ROOT / "frontend" / "main_window.py"
    window_module = f"{PACKAGE}.frontend.main_window"
    targets = _import_targets(window_module, window_path)

    assert f"{PACKAGE}.project.resources" in targets
    tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    window_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "SubtitleRenderWindow"
    )
    method = next(
        node
        for node in window_class.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_missing_project_resources"
    )
    calls = {
        node.func.id
        for node in ast.walk(method)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert calls == {"find_missing_project_resources"}


def test_subtitle_render_window_delegates_project_file_transactions() -> None:
    window_path = ROOT / "frontend" / "main_window.py"
    window_module = f"{PACKAGE}.frontend.main_window"
    targets = _import_targets(window_module, window_path)

    assert f"{PACKAGE}.project.controller" in targets
    tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    forbidden = {
        "backup_project_file",
        "inspect_project_file",
        "save_render_project",
    }
    direct_transaction_imports = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and node.module == f"{PACKAGE}.project.store"
        for alias in node.names
    } & forbidden
    assert direct_transaction_imports == set()


def test_subtitle_render_window_consumes_typed_project_load_plan() -> None:
    window_path = ROOT / "frontend" / "main_window.py"
    window_module = f"{PACKAGE}.frontend.main_window"
    targets = _import_targets(window_module, window_path)

    assert f"{PACKAGE}.project.load" in targets
    tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    window_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "SubtitleRenderWindow"
    )
    method = next(
        node
        for node in window_class.body
        if isinstance(node, ast.FunctionDef) and node.name == "_project_data_steps"
    )
    direct_calls = {
        node.func.id
        for node in ast.walk(method)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert "split_project_paths" not in direct_calls
    assert "apply_track_project_data" in direct_calls
    assert not any(
        isinstance(node, ast.FunctionDef)
        and node.name
        in {
            "_apply_line_layout_indices",
            "_apply_line_breaks_before",
            "_restore_track_page_state",
            "_apply_char_role_labels",
            "_apply_guide_symbol_rows",
            "_apply_inline_guide_symbol_rows",
            "_apply_display_override_rows",
            "_apply_animation_override_rows",
        }
        for node in window_class.body
    )


def test_subtitle_render_window_delegates_subtitle_source_loading() -> None:
    window_path = ROOT / "frontend" / "main_window.py"
    window_module = f"{PACKAGE}.frontend.main_window"
    targets = _import_targets(window_module, window_path)

    assert f"{PACKAGE}.sources.loader" in targets
    assert f"{PACKAGE}.sources.subtitles" not in targets
    assert f"{PACKAGE}.sources.sug" not in targets
    tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    window_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "SubtitleRenderWindow"
    )
    method_names = {
        "load_from_lrc",
        "_load_single_track_source",
        "load_from_sug",
        "load_from_sug_project",
        "_load_timing_track_file",
    }
    loader_calls = {
        node.func.attr
        for method in window_class.body
        if isinstance(method, ast.FunctionDef) and method.name in method_names
        for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_subtitle_source_loader"
    }
    assert loader_calls == {
        "load_file",
        "load_sug",
        "load_sug_axes",
        "load_sug_project",
    }


def test_subtitle_render_window_delegates_source_reload_preparation() -> None:
    window_path = ROOT / "frontend" / "main_window.py"
    tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    window_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "SubtitleRenderWindow"
    )
    # 读取（digest/解析）在 worker 线程完成，合并计划与安装仍在 GUI 线程：
    # 安装入口是 _apply_external_track_reload，读取入口是
    # _start_external_source_reload，两者都不允许自己实现合并算法。
    methods = {
        method.name: method
        for method in window_class.body
        if isinstance(method, ast.FunctionDef)
        and method.name
        in {
            "_apply_external_track_reload",
            "_start_external_source_reload",
        }
    }
    direct_apply_calls = {
        node.func.id
        for node in ast.walk(methods["_apply_external_track_reload"])
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert "apply_reloaded_tracks" in direct_apply_calls
    for method in methods.values():
        direct_merge_calls = {
            node.func.id
            for node in ast.walk(method)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        }
        assert "prepare_reloaded_tracks" not in direct_merge_calls
        assert "plan_reloaded_tracks" not in direct_merge_calls
        assert "merge_reloaded_track" not in direct_merge_calls
    read_calls = {
        node.func.id
        for node in ast.walk(methods["_start_external_source_reload"])
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert "read_track_source" in read_calls


def test_subtitle_render_window_delegates_runtime_preference_loading() -> None:
    window_path = ROOT / "frontend" / "main_window.py"
    preferences_owner = f"{PACKAGE}.settings.preferences"
    tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    window_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "SubtitleRenderWindow"
    )
    method = next(
        node
        for node in window_class.body
        if isinstance(node, ast.FunctionDef) and node.name == "_load_persisted_state"
    )
    calls = {
        node.func.id
        for node in ast.walk(method)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }

    assert "load_app_preferences" in calls
    assert "load_app_runtime_preferences" not in calls
    imported = {
        alias.name: alias.asname
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.module == preferences_owner
        for alias in node.names
        if alias.name in {"style_presets_from_dict", "style_presets_to_dict"}
    }
    assert imported == {
        "style_presets_from_dict": "_style_presets_from_dict",
        "style_presets_to_dict": "_style_presets_to_dict",
    }
    assert {
        "_style_presets_from_dict",
        "_style_presets_to_dict",
    }.isdisjoint(
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    )


def test_subtitle_render_window_delegates_runtime_preference_saving() -> None:
    window_path = ROOT / "frontend" / "main_window.py"
    tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    window_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "SubtitleRenderWindow"
    )
    method = next(
        node
        for node in window_class.body
        if isinstance(node, ast.FunctionDef) and node.name == "_save_persisted_state"
    )
    calls = {
        node.func.id
        for node in ast.walk(method)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }

    submits = [
        node for node in ast.walk(method)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and node.func.attr == "submit"
    ]
    assert len(submits) == 1
    assert any(
        keyword.arg == "prepare" and isinstance(keyword.value, ast.Name)
        and keyword.value.id == "prepare_app_preferences"
        for keyword in submits[0].keywords
    )
    assert "update_app_runtime_preferences" not in calls


def test_subtitle_render_window_delegates_n3_import_commands() -> None:
    window_path = ROOT / "frontend" / "main_window.py"
    window_module = f"{PACKAGE}.frontend.main_window"
    targets = _import_targets(window_module, window_path)

    assert f"{PACKAGE}.frontend.workflow.import_controller" in targets
    tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    direct_n3_imports = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and node.module == f"{PACKAGE}.n3proj_import"
        for alias in node.names
    }
    assert "load_n3proj" not in direct_n3_imports
    assert "N3_PROJECT_FILTER" not in direct_n3_imports
    window_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "SubtitleRenderWindow"
    )
    method_names = {"_import_n3_project", "_import_n3_project_path"}
    controller_calls = {
        node.func.attr
        for method in window_class.body
        if isinstance(method, ast.FunctionDef) and method.name in method_names
        for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_n3_import_controller"
    }
    assert controller_calls == {"choose_path"}
    load_worker = next(node for method in window_class.body
                       if isinstance(method, ast.FunctionDef) and method.name == "_import_n3_project_path"
                       for node in ast.walk(method) if isinstance(node, ast.Call)
                       and isinstance(node.func, ast.Name) and node.func.id == "_N3ImportWorker")
    assert ast.unparse(load_worker.args[1]) == "self._n3_import_controller.load"

def test_subtitle_render_window_delegates_preview_window_state() -> None:
    window_path = ROOT / "frontend" / "main_window.py"
    window_module = f"{PACKAGE}.frontend.main_window"
    targets = _import_targets(window_module, window_path)

    assert f"{PACKAGE}.frontend.preview.preview_controller" in targets
    tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    window_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "SubtitleRenderWindow"
    )
    method_names = {
        "_preview_window_context_allowed",
        "_hide_preview_window_for_context",
        "_sync_preview_window_visibility",
        "_request_preview_window",
        "_on_preview_window_user_closed",
        "_show_preview_window",
    }
    controller_calls = {
        node.func.attr
        for method in window_class.body
        if isinstance(method, ast.FunctionDef) and method.name in method_names
        for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_preview_window_controller"
    }
    assert controller_calls == {
        "activate_visible",
        "context_allowed",
        "hide",
        "remember_position",
        "request",
        "sync",
        "user_closed",
    }


def test_preview_frontend_modules_are_grouped_in_one_domain_package() -> None:
    module_names = {
        "playback.py",
        "player_window.py",
        "preview_controller.py",
        "preview_graphics.py",
        "preview_media.py",
        "preview_options.py",
        "preview_panel.py",
        "preview_progress.py",
        "workspace.py",
    }
    preview_root = ROOT / "frontend" / "preview"
    assert {"__init__.py", *module_names} <= {
        path.name for path in preview_root.glob("*.py")
    }
    assert not any((ROOT / "frontend" / name).exists() for name in module_names)


def test_preview_player_window_has_one_frontend_owner() -> None:
    owner = f"{PACKAGE}.frontend.preview.player_window"
    player_path = ROOT / "frontend/preview/player_window.py"
    window_path = ROOT / "frontend/main_window.py"
    player_tree = ast.parse(player_path.read_text(encoding="utf-8-sig"))
    window_tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    aliases = {
        "AspectRatioBox": "_AspectRatioBox",
        "PreviewPlayerWindow": None,
        "WindowEdgeGrip": "_WindowEdgeGrip",
        "fit_size_to_aspect": None,
    }
    imported = {
        alias.name: alias.asname
        for node in window_tree.body
        if isinstance(node, ast.ImportFrom) and node.module == owner
        for alias in node.names
        if alias.name in aliases
    }
    player_members = {
        node.name
        for node in player_tree.body
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
    }
    window_members = {
        node.name
        for node in window_tree.body
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
    }

    assert imported == aliases
    assert set(aliases) <= player_members
    assert {
        "_AspectRatioBox",
        "_WindowEdgeGrip",
        "PreviewPlayerWindow",
        "fit_size_to_aspect",
    }.isdisjoint(window_members)
    window_class = next(
        node
        for node in window_tree.body
        if isinstance(node, ast.ClassDef) and node.name == "SubtitleRenderWindow"
    )
    assert {
        "_add_background_empty_actions",
        "_make_layout_issues_button",
        "_make_preview_window_button",
    }.isdisjoint(
        node.name for node in window_class.body if isinstance(node, ast.FunctionDef)
    )
    targets = _import_targets(owner, player_path)
    assert f"{PACKAGE}.frontend.main_window" not in targets


def test_preview_workspace_has_one_frontend_owner() -> None:
    owner = f"{PACKAGE}.frontend.preview.workspace"
    workspace_path = ROOT / "frontend/preview/workspace.py"
    window_path = ROOT / "frontend/main_window.py"
    workspace_tree = ast.parse(workspace_path.read_text(encoding="utf-8-sig"))
    window_tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    imported = {
        alias.name: alias.asname
        for node in window_tree.body
        if isinstance(node, ast.ImportFrom) and node.module == owner
        for alias in node.names
    }
    workspace_members = {
        node.name
        for node in workspace_tree.body
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
    }
    window_members = {
        node.name
        for node in window_tree.body
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
    }

    assert imported == {"PreviewWorkspaceView": None}
    assert {"PreviewWorkspaceControls", "PreviewWorkspaceView"} <= workspace_members
    assert "PreviewWorkspaceView" not in window_members
    targets = _import_targets(owner, workspace_path)
    assert f"{PACKAGE}.frontend.main_window" not in targets


def test_subtitle_render_window_delegates_preview_preferences() -> None:
    window_path = ROOT / "frontend" / "main_window.py"
    tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    window_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "SubtitleRenderWindow"
    )
    delegated_methods = {
        "_on_gpu_preview_changed": "apply_gpu_enabled",
        "_on_preview_quality_changed": "apply_quality",
        "_on_gpu_preview_fallback": "report_gpu_fallback",
    }

    for method_name, controller_method in delegated_methods.items():
        method = next(
            node
            for node in window_class.body
            if isinstance(node, ast.FunctionDef) and node.name == method_name
        )
        calls = {
            node.func.attr
            for node in ast.walk(method)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Attribute)
            and node.func.value.attr == "_preview_preference_controller"
        }
        assert calls == {controller_method}


def test_subtitle_render_window_delegates_preview_duration() -> None:
    window_path = ROOT / "frontend" / "main_window.py"
    tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    window_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "SubtitleRenderWindow"
    )
    method = next(
        node
        for node in window_class.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_refresh_transport_duration"
    )
    controller_calls = {
        node.func.attr
        for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_preview_duration_controller"
    }

    assert controller_calls == {"refresh"}


def test_subtitle_render_window_delegates_export_job_assembly() -> None:
    window_path = ROOT / "frontend" / "main_window.py"
    window_module = f"{PACKAGE}.frontend.main_window"
    targets = _import_targets(window_module, window_path)

    assert f"{PACKAGE}.frontend.workflow.export_controller" in targets
    tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    window_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "SubtitleRenderWindow"
    )
    delegated_methods = {
        "_build_render_job": "build",
        "_current_export_duration_ms": "resolve_duration_ms",
    }

    for method_name, controller_method in delegated_methods.items():
        method = next(
            node
            for node in window_class.body
            if isinstance(node, ast.FunctionDef) and node.name == method_name
        )
        calls = {
            node.func.attr
            for node in ast.walk(method)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Attribute)
            and node.func.value.attr == "_export_job_controller"
        }
        assert calls == {controller_method}


def test_property_frontend_modules_are_grouped_in_one_domain_package() -> None:
    module_names = {
        "property_panel.py",
    }
    properties_root = ROOT / "frontend" / "properties"
    assert {"__init__.py", *module_names} <= {
        path.name for path in properties_root.glob("*.py")
    }
    assert not any((ROOT / "frontend" / name).exists() for name in module_names)
    controls_root = properties_root / "controls"
    assert {"__init__.py", "inputs.py", "layout.py", "widgets.py"} <= {
        path.name for path in controls_root.glob("*.py")
    }
    assert not any(
        (properties_root / name).exists()
        for name in {"property_inputs.py", "property_layout.py", "property_widgets.py"}
    )
    roles_root = properties_root / "roles"
    assert {"__init__.py", "color.py", "fills.py", "font.py", "page.py"} <= {
        path.name for path in roles_root.glob("*.py")
    }
    assert not any(
        (properties_root / name).exists()
        for name in {
            "property_role_color_page.py",
            "property_role_fill_pages.py",
            "property_role_font_page.py",
            "property_role_page.py",
        }
    )
    pages_root = properties_root / "pages"
    assert {
        "__init__.py",
        "background.py",
        "effects.py",
        "layout.py",
        "registry.py",
        "timing.py",
        "title.py",
    } <= {path.name for path in pages_root.glob("*.py")}
    assert not any(
        (properties_root / name).exists()
        for name in {
            "property_background_page.py",
            "property_effects_page.py",
            "property_layout_page.py",
            "property_pages.py",
            "property_timing_page.py",
            "property_title_page.py",
        }
    )


def test_subtitle_property_panel_delegates_page_registry_and_routing() -> None:
    panel_path = ROOT / "frontend" / "properties" / "property_panel.py"
    panel_module = f"{PACKAGE}.frontend.properties.property_panel"
    targets = _import_targets(panel_module, panel_path)

    assert f"{PACKAGE}.frontend.properties.pages.registry" in targets
    tree = ast.parse(panel_path.read_text(encoding="utf-8-sig"))
    panel_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PropertyPanel"
    )
    init_method = next(
        node
        for node in panel_class.body
        if isinstance(node, ast.FunctionDef) and node.name == "__init__"
    )
    route_method = next(
        node
        for node in panel_class.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_on_navigation_changed"
    )

    assert any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "build_property_pages"
        for node in ast.walk(init_method)
    )
    assert any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "property_page_index"
        for node in ast.walk(route_method)
    )


def test_subtitle_property_panel_delegates_shared_widget_primitives() -> None:
    panel_path = ROOT / "frontend" / "properties" / "property_panel.py"
    panel_module = f"{PACKAGE}.frontend.properties.property_panel"
    targets = _import_targets(panel_module, panel_path)

    assert f"{PACKAGE}.frontend.properties.controls.widgets" in targets


def test_subtitle_property_panel_delegates_color_controls() -> None:
    panel_path = ROOT / "frontend" / "properties" / "property_panel.py"
    panel_module = f"{PACKAGE}.frontend.properties.property_panel"
    targets = _import_targets(panel_module, panel_path)

    assert f"{PACKAGE}.frontend.properties.color_controls" in targets
    tree = ast.parse(panel_path.read_text(encoding="utf-8-sig"))
    class_names = {
        node.name for node in tree.body if isinstance(node, ast.ClassDef)
    }
    assert class_names.isdisjoint(
        {"ColorButton", "ScreenColorPicker", "_ColorDialog"}
    )
    tree = ast.parse(panel_path.read_text(encoding="utf-8-sig"))
    inline_names = {
        node.name
        for node in tree.body
        if isinstance(node, ast.ClassDef)
    }
    assert "ToggleSwitch" not in inline_names
    assert "CollapsibleSection" not in inline_names
    assert "_PillSelector" not in inline_names
    assert "_FolderTabPanel" not in inline_names
    assert "_ClickableRow" not in inline_names
    assert "_SubGroup" not in inline_names


def test_subtitle_frontend_color_pickers_share_the_custom_dialog() -> None:
    """所有取色都走 color_controls._select_color。

    静态 QColorDialog.getColor() 没有 alpha 滑条，也绕过了进程内「最近颜色」
    槽位的回填，前黑/后黑与纯色背景曾因此与属性面板的调色板不一致。
    """
    offenders = sorted(
        str(path.relative_to(ROOT))
        for path in (ROOT / "frontend").rglob("*.py")
        if "QColorDialog.getColor(" in path.read_text(encoding="utf-8-sig")
    )
    assert offenders == []


def test_subtitle_property_panel_delegates_responsive_layout_primitives() -> None:
    panel_path = ROOT / "frontend" / "properties" / "property_panel.py"
    panel_module = f"{PACKAGE}.frontend.properties.property_panel"
    targets = _import_targets(panel_module, panel_path)

    assert f"{PACKAGE}.frontend.properties.controls.layout" in targets
    tree = ast.parse(panel_path.read_text(encoding="utf-8-sig"))
    inline_names = {
        node.name
        for node in tree.body
        if isinstance(node, ast.ClassDef)
    }
    assert "_ResponsiveRoleHeader" not in inline_names
    assert "_ResponsiveFieldGrid" not in inline_names
    assert "_ResponsivePropertyPair" not in inline_names
    assert "_GlyphSegment" not in inline_names
    assert "_LayoutSchematic" not in inline_names
    assert "_SchematicBoard" not in inline_names
    inline_functions = {
        node.name
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
    }
    assert "_field" not in inline_functions
    assert "_section_pair" not in inline_functions
    assert "_compact_control" not in inline_functions
    assert "_section" not in inline_functions
    assert "_plain_card" not in inline_functions
    assert "_inline_section" not in inline_functions


def test_subtitle_property_panel_delegates_font_preview_controls() -> None:
    panel_path = ROOT / "frontend" / "properties" / "property_panel.py"
    panel_module = f"{PACKAGE}.frontend.properties.property_panel"
    targets = _import_targets(panel_module, panel_path)

    assert f"{PACKAGE}.frontend.properties.controls.font_preview" in targets
    tree = ast.parse(panel_path.read_text(encoding="utf-8-sig"))
    class_names = {
        node.name for node in tree.body if isinstance(node, ast.ClassDef)
    }
    assert class_names.isdisjoint(
        {"_FontSampleCanvas", "_FontSampleRenderTask", "_FontPreviewWidget"}
    )


def test_subtitle_property_panel_delegates_preset_library_dialogs() -> None:
    panel_path = ROOT / "frontend" / "properties" / "property_panel.py"
    panel_module = f"{PACKAGE}.frontend.properties.property_panel"
    targets = _import_targets(panel_module, panel_path)

    preset_module = f"{PACKAGE}.frontend.properties.preset_manager"
    assert preset_module in targets
    tree = ast.parse(panel_path.read_text(encoding="utf-8-sig"))
    class_names = {
        node.name for node in tree.body if isinstance(node, ast.ClassDef)
    }
    assert class_names.isdisjoint(
        {
            "_StylePresetDetailsDialog",
            "_RolePresetGroupDialog",
            "StylePresetManagerDialog",
        }
    )
    preset_path = ROOT / "frontend" / "properties" / "preset_manager.py"
    assert panel_module not in _import_targets(preset_module, preset_path)


def test_subtitle_property_panel_delegates_shared_input_primitives() -> None:
    panel_path = ROOT / "frontend" / "properties" / "property_panel.py"
    panel_module = f"{PACKAGE}.frontend.properties.property_panel"
    targets = _import_targets(panel_module, panel_path)

    assert f"{PACKAGE}.frontend.properties.controls.inputs" in targets
    tree = ast.parse(panel_path.read_text(encoding="utf-8-sig"))
    inline_names = {
        node.name
        for node in tree.body
        if isinstance(node, ast.ClassDef)
    }
    assert "_GrowingPlainTextEdit" not in inline_names
    assert "_DynamicStackedWidget" not in inline_names
    assert "_WheelFocusedComboBox" not in inline_names
    assert "_NoWheelSpinBox" not in inline_names
    font_adapter = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef)
        and node.name == "_WheelFocusedFontComboBox"
    )
    assert [base.id for base in font_adapter.bases if isinstance(base, ast.Name)] == [
        "WheelFocusedFontComboBox"
    ]
    timecode_adapter = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "_TimecodeEdit"
    )
    assert [
        base.id for base in timecode_adapter.bases if isinstance(base, ast.Name)
    ] == ["TimecodeEdit"]
    spin_adapters = {
        node.name: [
            base.id for base in node.bases if isinstance(base, ast.Name)
        ]
        for node in tree.body
        if isinstance(node, ast.ClassDef)
        and node.name in {"_WheelFocusedSpinBox", "_WheelFocusedDoubleSpinBox"}
    }
    assert spin_adapters == {
        "_WheelFocusedSpinBox": ["WheelFocusedSpinBox"],
        "_WheelFocusedDoubleSpinBox": ["WheelFocusedDoubleSpinBox"],
    }
    assert "_UnitProtectedSpinBoxMixin" not in inline_names


def test_subtitle_property_panel_delegates_title_page_construction() -> None:
    panel_path = ROOT / "frontend" / "properties" / "property_panel.py"
    panel_module = f"{PACKAGE}.frontend.properties.property_panel"
    targets = _import_targets(panel_module, panel_path)

    assert f"{PACKAGE}.frontend.properties.pages.title" in targets
    tree = ast.parse(panel_path.read_text(encoding="utf-8-sig"))
    panel_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PropertyPanel"
    )
    delegated = {
        "_make_title_page": "make_page",
    }
    for method_name, builder_method in delegated.items():
        method = next(
            node
            for node in panel_class.body
            if isinstance(node, ast.FunctionDef) and node.name == method_name
        )
        calls = {
            node.func.attr
            for node in ast.walk(method)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Attribute)
            and node.func.value.attr == "_title_page_builder"
        }
        assert calls == {builder_method}


def test_subtitle_property_panel_delegates_timing_page_construction() -> None:
    panel_path = ROOT / "frontend" / "properties" / "property_panel.py"
    panel_module = f"{PACKAGE}.frontend.properties.property_panel"
    targets = _import_targets(panel_module, panel_path)

    assert f"{PACKAGE}.frontend.properties.pages.timing" in targets
    tree = ast.parse(panel_path.read_text(encoding="utf-8-sig"))
    panel_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PropertyPanel"
    )
    method = next(
        node
        for node in panel_class.body
        if isinstance(node, ast.FunctionDef) and node.name == "_make_timing_section"
    )
    calls = {
        node.func.attr
        for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_timing_page_builder"
    }
    assert calls == {"make_section"}


def test_subtitle_property_panel_delegates_background_screen_construction() -> None:
    panel_path = ROOT / "frontend" / "properties" / "property_panel.py"
    panel_module = f"{PACKAGE}.frontend.properties.property_panel"
    targets = _import_targets(panel_module, panel_path)

    assert f"{PACKAGE}.frontend.properties.pages.background" in targets
    tree = ast.parse(panel_path.read_text(encoding="utf-8-sig"))
    panel_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PropertyPanel"
    )
    method = next(
        node
        for node in panel_class.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_make_screen_size_section"
    )
    calls = {
        node.func.attr
        for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_background_page_builder"
    }
    assert calls == {"make_screen_size_section"}


def test_subtitle_property_panel_delegates_background_source_construction() -> None:
    panel_path = ROOT / "frontend" / "properties" / "property_panel.py"
    tree = ast.parse(panel_path.read_text(encoding="utf-8-sig"))
    panel_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PropertyPanel"
    )
    delegated = {
        "_make_background_source_section": "make_source_section",
        "_make_background_detail_page": "make_detail_page",
    }
    for method_name, builder_method in delegated.items():
        method = next(
            node
            for node in panel_class.body
            if isinstance(node, ast.FunctionDef) and node.name == method_name
        )
        calls = {
            node.func.attr
            for node in ast.walk(method)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Attribute)
            and node.func.value.attr == "_background_page_builder"
        }
        assert calls == {builder_method}


def test_subtitle_property_panel_delegates_animation_construction() -> None:
    panel_path = ROOT / "frontend" / "properties" / "property_panel.py"
    panel_module = f"{PACKAGE}.frontend.properties.property_panel"
    targets = _import_targets(panel_module, panel_path)

    assert f"{PACKAGE}.frontend.properties.pages.effects" in targets
    tree = ast.parse(panel_path.read_text(encoding="utf-8-sig"))
    panel_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PropertyPanel"
    )
    method = next(
        node
        for node in panel_class.body
        if isinstance(node, ast.FunctionDef) and node.name == "_make_animation_section"
    )
    calls = {
        node.func.attr
        for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_effects_page_builder"
    }
    assert calls == {"make_animation_section"}


def test_subtitle_property_panel_delegates_indicator_construction() -> None:
    panel_path = ROOT / "frontend" / "properties" / "property_panel.py"
    tree = ast.parse(panel_path.read_text(encoding="utf-8-sig"))
    panel_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PropertyPanel"
    )
    method = next(
        node
        for node in panel_class.body
        if isinstance(node, ast.FunctionDef) and node.name == "_make_lit_section"
    )
    calls = {
        node.func.attr
        for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_effects_page_builder"
    }
    assert calls == {"make_lit_section"}

    volume_method = next(
        node
        for node in panel_class.body
        if isinstance(node, ast.FunctionDef) and node.name == "_make_volume_section"
    )
    volume_calls = {
        node.func.attr
        for node in ast.walk(volume_method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_effects_page_builder"
    }
    assert volume_calls == {"make_volume_section"}


def test_subtitle_property_panel_delegates_viewport_construction() -> None:
    panel_path = ROOT / "frontend" / "properties" / "property_panel.py"
    panel_module = f"{PACKAGE}.frontend.properties.property_panel"
    targets = _import_targets(panel_module, panel_path)

    assert f"{PACKAGE}.frontend.properties.pages.layout" in targets
    tree = ast.parse(panel_path.read_text(encoding="utf-8-sig"))
    panel_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PropertyPanel"
    )
    method = next(
        node
        for node in panel_class.body
        if isinstance(node, ast.FunctionDef) and node.name == "_make_viewport_section"
    )
    calls = {
        node.func.attr
        for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_layout_page_builder"
    }
    assert calls == {"make_viewport_section"}


def test_subtitle_property_panel_delegates_vertical_layout_construction() -> None:
    panel_path = ROOT / "frontend" / "properties" / "property_panel.py"
    tree = ast.parse(panel_path.read_text(encoding="utf-8-sig"))
    panel_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PropertyPanel"
    )
    method = next(
        node
        for node in panel_class.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_make_vertical_layout_section"
    )
    calls = {
        node.func.attr
        for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_layout_page_builder"
    }
    assert calls == {"make_vertical_section"}


def test_subtitle_property_panel_delegates_ruby_layout_construction() -> None:
    panel_path = ROOT / "frontend" / "properties" / "property_panel.py"
    tree = ast.parse(panel_path.read_text(encoding="utf-8-sig"))
    panel_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PropertyPanel"
    )
    method = next(
        node
        for node in panel_class.body
        if isinstance(node, ast.FunctionDef) and node.name == "_make_ruby_section"
    )
    calls = {
        node.func.attr
        for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_layout_page_builder"
    }
    assert calls == {"make_ruby_section"}


def test_subtitle_property_panel_delegates_row_structure_construction() -> None:
    panel_path = ROOT / "frontend" / "properties" / "property_panel.py"
    tree = ast.parse(panel_path.read_text(encoding="utf-8-sig"))
    panel_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PropertyPanel"
    )
    method = next(
        node
        for node in panel_class.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_make_row_structure_section"
    )
    calls = {
        node.func.attr
        for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_layout_page_builder"
    }
    assert calls == {"make_row_structure_section"}


def test_subtitle_property_panel_delegates_role_page_composition() -> None:
    panel_path = ROOT / "frontend" / "properties" / "property_panel.py"
    panel_module = f"{PACKAGE}.frontend.properties.property_panel"
    targets = _import_targets(panel_module, panel_path)

    assert f"{PACKAGE}.frontend.properties.roles.page" in targets
    tree = ast.parse(panel_path.read_text(encoding="utf-8-sig"))
    panel_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PropertyPanel"
    )
    method = next(
        node
        for node in panel_class.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_make_font_color_section"
    )
    calls = {
        node.func.attr
        for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_role_page_builder"
    }
    assert calls == {"make_font_color_section"}


def test_subtitle_property_panel_delegates_role_font_construction() -> None:
    panel_path = ROOT / "frontend" / "properties" / "property_panel.py"
    tree = ast.parse(panel_path.read_text(encoding="utf-8-sig"))
    panel_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PropertyPanel"
    )
    method = next(
        node
        for node in panel_class.body
        if isinstance(node, ast.FunctionDef) and node.name == "_make_font_section"
    )
    calls = {
        node.func.attr
        for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_role_page_builder"
    }
    assert calls == {"make_font_section"}


def test_subtitle_property_panel_delegates_role_font_settings_page() -> None:
    panel_path = ROOT / "frontend" / "properties" / "property_panel.py"
    panel_module = f"{PACKAGE}.frontend.properties.property_panel"
    targets = _import_targets(panel_module, panel_path)

    assert f"{PACKAGE}.frontend.properties.roles.font" in targets
    tree = ast.parse(panel_path.read_text(encoding="utf-8-sig"))
    panel_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PropertyPanel"
    )
    method = next(
        node
        for node in panel_class.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_make_font_settings_page"
    )
    calls = {
        node.func.attr
        for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_role_font_page_builder"
    }
    assert calls == {"make_page"}


def test_subtitle_property_panel_delegates_role_color_construction() -> None:
    panel_path = ROOT / "frontend" / "properties" / "property_panel.py"
    panel_module = f"{PACKAGE}.frontend.properties.property_panel"
    targets = _import_targets(panel_module, panel_path)

    assert f"{PACKAGE}.frontend.properties.roles.color" in targets
    tree = ast.parse(panel_path.read_text(encoding="utf-8-sig"))
    panel_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PropertyPanel"
    )
    method = next(
        node
        for node in panel_class.body
        if isinstance(node, ast.FunctionDef) and node.name == "_make_color_section"
    )
    calls = {
        node.func.attr
        for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_role_color_page_builder"
    }
    assert calls == {"make_section"}


def test_subtitle_property_panel_delegates_solid_fill_editor() -> None:
    panel_path = ROOT / "frontend" / "properties" / "property_panel.py"
    panel_module = f"{PACKAGE}.frontend.properties.property_panel"
    targets = _import_targets(panel_module, panel_path)

    assert f"{PACKAGE}.frontend.properties.roles.fills" in targets
    tree = ast.parse(panel_path.read_text(encoding="utf-8-sig"))
    panel_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PropertyPanel"
    )
    method = next(
        node
        for node in panel_class.body
        if isinstance(node, ast.FunctionDef) and node.name == "_make_solid_fill_page"
    )
    calls = {
        node.func.attr
        for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_role_fill_pages_builder"
    }
    assert calls == {"make_solid_page"}


def test_subtitle_property_panel_delegates_gradient_fill_editor() -> None:
    panel_path = ROOT / "frontend" / "properties" / "property_panel.py"
    tree = ast.parse(panel_path.read_text(encoding="utf-8-sig"))
    panel_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PropertyPanel"
    )
    method = next(
        node
        for node in panel_class.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_make_gradient_fill_page"
    )
    calls = {
        node.func.attr
        for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_role_fill_pages_builder"
    }
    assert calls == {"make_gradient_page"}
    top_level_classes = {
        node.name for node in tree.body if isinstance(node, ast.ClassDef)
    }
    assert top_level_classes.isdisjoint(
        {"GradientStopsEditor", "_GradientStopsPasteDialog"}
    )
    top_level_functions = {
        node.name for node in tree.body if isinstance(node, ast.FunctionDef)
    }
    assert top_level_functions.isdisjoint(
        {
            "_gradient_stops_to_json",
            "_gradient_stops_from_json",
            "_normalize_gradient_stops",
            "_gradient_stops",
            "_split_stops",
        }
    )


def test_subtitle_property_panel_delegates_split_fill_editor() -> None:
    panel_path = ROOT / "frontend" / "properties" / "property_panel.py"
    tree = ast.parse(panel_path.read_text(encoding="utf-8-sig"))
    panel_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PropertyPanel"
    )
    method = next(
        node
        for node in panel_class.body
        if isinstance(node, ast.FunctionDef) and node.name == "_make_split_fill_page"
    )
    calls = {
        node.func.attr
        for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_role_fill_pages_builder"
    }
    assert calls == {"make_split_page"}


def test_subtitle_property_panel_delegates_image_fill_editor() -> None:
    panel_path = ROOT / "frontend" / "properties" / "property_panel.py"
    tree = ast.parse(panel_path.read_text(encoding="utf-8-sig"))
    panel_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PropertyPanel"
    )
    method = next(
        node
        for node in panel_class.body
        if isinstance(node, ast.FunctionDef) and node.name == "_make_image_fill_page"
    )
    calls = {
        node.func.attr
        for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_role_fill_pages_builder"
    }
    assert calls == {"make_image_page"}


def test_subtitle_render_window_delegates_missing_resource_state() -> None:
    window_path = ROOT / "frontend" / "main_window.py"
    tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    window_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "SubtitleRenderWindow"
    )
    delegated_methods = {
        "_merge_unresolved_resource_references": (
            "merge_unresolved_resource_references"
        ),
        "_resolve_unresolved_resource_labels": "resolve_missing_resource_labels",
    }
    for method_name, expected_call in delegated_methods.items():
        method = next(
            node
            for node in window_class.body
            if isinstance(node, ast.FunctionDef) and node.name == method_name
        )
        calls = {
            node.func.attr
            for node in ast.walk(method)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Attribute)
            and node.func.value.attr == "_project_session"
        }
        assert expected_call in calls


def test_subtitle_render_window_delegates_project_save_state() -> None:
    window_path = ROOT / "frontend" / "main_window.py"
    tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    window_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "SubtitleRenderWindow"
    )
    method = next(
        node
        for node in window_class.body
        if isinstance(node, ast.FunctionDef) and node.name == "_write_project"
    )
    session_calls = {
        node.func.attr
        for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_project_session"
    }
    assert {
        "begin_save",
        "complete_save",
        "fail_save",
        "record_save_inspection_failure",
    } <= session_calls
    command_calls = {
        node.func.attr
        for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_project_command_controller"
    }
    assert "preflight_save" in command_calls
    prompt_literals = {
        node.value
        for node in ast.walk(method)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }
    assert "项目文件已被外部修改" not in prompt_literals
    direct_state_assignments = {
        target.attr
        for node in ast.walk(method)
        if isinstance(node, (ast.Assign, ast.AnnAssign))
        for target in (
            node.targets if isinstance(node, ast.Assign) else [node.target]
        )
        if isinstance(target, ast.Attribute)
        and target.attr in {
            "_project_disk_revision",
            "_project_path",
            "_project_save_error",
            "_project_saving",
            "_saved_revision",
        }
    }
    assert direct_state_assignments == set()


def test_subtitle_render_window_delegates_project_identity_adoption() -> None:
    window_path = ROOT / "frontend" / "main_window.py"
    tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    window_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "SubtitleRenderWindow"
    )
    # 装配入口拆成「作用域包装 + 具体装配」两层（取消作用域/进度提示在包装层，
    # 身份采纳在装配层）；两层都不允许直接写身份字段。
    owner_methods = {
        "_new_project",
        "_open_project_path_scoped",
        "_finish_n3_import_scoped",
        "_schedule_recovery_assembly",
    }
    wrapper_methods = {
        "_open_project_path",
        "_finish_n3_import",
        "_restore_recovery_candidate",
    }
    seen: set[str] = set()
    for method in window_class.body:
        if not isinstance(method, ast.FunctionDef):
            continue
        if method.name not in owner_methods | wrapper_methods:
            continue
        seen.add(method.name)
        session_calls = {
            node.func.attr
            for node in ast.walk(method)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Attribute)
            and node.func.value.attr == "_project_session"
        }
        if method.name in owner_methods:
            assert "adopt_project_identity" in session_calls
        else:
            assert "adopt_project_identity" not in session_calls
        direct_identity_assignments = {
            target.attr
            for node in ast.walk(method)
            if isinstance(node, (ast.Assign, ast.AnnAssign))
            for target in (
                node.targets if isinstance(node, ast.Assign) else [node.target]
            )
            if isinstance(target, ast.Attribute)
            and target.attr in {"_project_disk_revision", "_project_path"}
        }
        assert direct_identity_assignments == set()
    assert seen == owner_methods | wrapper_methods


def test_subtitle_render_window_delegates_recovery_snapshot_loading() -> None:
    window_path = ROOT / "frontend" / "main_window.py"
    tree = ast.parse(window_path.read_text(encoding="utf-8-sig"))
    window_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "SubtitleRenderWindow"
    )
    method = next(
        node
        for node in window_class.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_restore_recovery_candidate"
    )
    controller_calls = {
        node.func.attr
        for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "_project_controller"
    }

    assert controller_calls == {"open_recovery"}


# Modules that only serve the legacy D2D / QPainter renderers. Skia must stay
# loadable without them so they can be retired as a block.
_LEGACY_RENDERER_MODULES = (
    f"{PACKAGE}.engine.painter",
    f"{PACKAGE}.engine.render.adapters",
    f"{PACKAGE}.engine.render.core",
    f"{PACKAGE}.engine.render.effects",
    f"{PACKAGE}.engine.render.elements",
    f"{PACKAGE}.native.backend",
    f"{PACKAGE}.frontend.preview.preview_async",
    f"{PACKAGE}.frontend.preview.preview_view",
    f"{PACKAGE}.engine.style.style_preview",
    f"{PACKAGE}.engine.render.render_bands",
    f"{PACKAGE}.engine.render.frame_analysis",
    f"{PACKAGE}.engine.export.parallel_schedule",
    f"{PACKAGE}.engine.layout.line.qt_geometry",
    f"{PACKAGE}.engine.layout.plan.projection",
)


def _is_legacy_renderer_module(name: str) -> bool:
    return any(
        name == legacy or name.startswith(f"{legacy}.")
        for legacy in _LEGACY_RENDERER_MODULES
    )


def _skia_path_modules() -> list[str]:
    modules = sorted(
        module
        for module, path in _module_files().items()
        if path.name.startswith("skia_") or path.parent == ROOT / "engine" / "fx"
    )
    return [
        *modules,
        f"{PACKAGE}.engine.layout.display.diagnostic_pipeline",
        f"{PACKAGE}.native.sidecar",
        f"{PACKAGE}.frontend.preview.preview_options",
        f"{PACKAGE}.frontend.preview.preview_progress",
        f"{PACKAGE}.frontend.preview.preview_quality",
        f"{PACKAGE}.frontend.preview.transport_bar",
    ]


def test_skia_modules_load_without_legacy_renderer_modules() -> None:
    script = (
        "import importlib, json, sys\n"
        "for name in json.loads(sys.argv[1]):\n"
        "    importlib.import_module(name)\n"
        "print(json.dumps(sorted(sys.modules)))\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script, json.dumps(_skia_path_modules())],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        timeout=300,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr[-4000:]
    loaded = json.loads(completed.stdout.strip().splitlines()[-1])

    assert [name for name in loaded if _is_legacy_renderer_module(name)] == []


def test_painter_and_direct2d_python_paths_stay_removed() -> None:
    """退役阶段 4（2026-12-05）：Skia 是唯一字幕渲染器，Painter/D2D 的 Python 路径已删除。

    任何模块（含脚本）都不得 import 这些模块，模块文件本身也不得重新出现。
    """
    repo = ROOT.parents[1]
    for legacy in _LEGACY_RENDERER_MODULES:
        relative = legacy.removeprefix(f"{PACKAGE}.").replace(".", "/")
        assert not (ROOT / f"{relative}.py").exists(), legacy
        assert not (ROOT / relative).is_dir(), legacy

    offenders: dict[str, list[str]] = {}
    sources = [*(repo / "krok_helper").rglob("*.py"), *(repo / "scripts").rglob("*.py")]
    for path in sources:
        if "lyrics_timing" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        targets = []
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                targets.append(node.module)
                targets.extend(f"{node.module}.{alias.name}" for alias in node.names)
            elif isinstance(node, ast.Import):
                targets.extend(alias.name for alias in node.names)
        legacy = sorted({target for target in targets if _is_legacy_renderer_module(target)})
        if legacy:
            offenders[path.relative_to(repo).as_posix()] = legacy

    assert offenders == {}


def test_fx_semantics_never_import_legacy_renderer_modules() -> None:
    offenders: dict[str, list[str]] = {}
    for path in (ROOT / "engine" / "fx").rglob("*.py"):
        module = _module_name(path)
        legacy = sorted(
            target
            for target in _import_targets(module, path)
            if _is_legacy_renderer_module(target)
        )
        if legacy:
            offenders[module] = legacy

    assert offenders == {}

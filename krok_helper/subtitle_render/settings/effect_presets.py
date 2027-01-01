"""Effect preset library: block ownership, capture/apply and settings rows.

角色特效预设只更新已保存的分块，其他特效沿用目标角色的设置。
全局特效预设应用时只覆盖勾选块拥有的字段，每个字段恰好属于一个块
（架构测试守护），块之外的字段（时间页的入退场保护时长等）不进预设。

全局预设值直接存 :func:`style_to_dict` 的序列化结果：应用时叠加到当前工程
的序列化样式上再整体 :func:`style_from_dict`，旧值随样式读取迁移一起
兼容。像素字段不做高度换算——扫字线宽度与信号偏移本来就以 1080 为
基准存储，其余特效像素字段工程内也不随输出高度缩放，原样复用。
"""

from __future__ import annotations

import shutil
from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Callable, Iterable, Mapping, Optional
from uuid import uuid4

from krok_helper.subtitle_render.domain.band_presets import PRESET_SCHEME
from krok_helper.subtitle_render.domain.role_effects import (
    MOTION_FIELDS, ROLE_GROUP_FIELDS, WIPE_FIELDS, RoleEffects, role_effects_from_dict,
)
from krok_helper.subtitle_render.domain.timing import (
    ENTRY_PARTICLE_ANIMS,
    EXIT_PARTICLE_ANIMS,
)
from krok_helper.subtitle_render.domain.models import (
    SCANLINE_GLOBAL_ROLE_KEY,
    SCANLINE_SHAPE_FIELDS,
    SCANLINE_SHAPE_ROLES,
    Style,
    legacy_post_filter_payload,
    style_from_dict,
    style_to_dict,
)

EFFECT_PRESETS_SETTINGS_KEY = "effect_presets"
"""字幕渲染设置命名空间里保存特效预设库的键（多实例共享，偏好重置保留）。"""

ROLE_EFFECT_PRESETS_SETTINGS_KEY = "role_effect_presets"
ROLE_EFFECT_PRESET_ASSET_DIRNAME = "role_effect_preset_assets"

EFFECT_PRESET_ASSET_DIRNAME = "effect_preset_assets"
"""特效预设引用的图片复制到设置目录下的这个子目录，按预设 id 分文件夹。"""

EFFECT_PRESET_BLOCKS: tuple[str, ...] = (
    "animation",
    "scanline",
    "particles",
    "post_filter",
    "line_band",
    "volume",
    "lit",
)
"""块的稳定键，顺序与特效页一致（行背景带在页面末尾，但预设里排在信号前）。"""

EFFECT_BLOCK_FIELDS: dict[str, tuple[str, ...]] = {
    "animation": (
        "entry_anim",
        "entry_lead_ms",
        "exit_anim",
        "exit_fade_ms",
        "wind_entry_direction",
        "wind_exit_direction",
        "burn_entry_direction",
        "burn_exit_direction",
        "entry_fx",
        "exit_fx",
        "karaoke_anim",
        "reverse_karaoke_anim",
        "zoom_pulse_curve_level",
        "zoom_pulse_peak_pct",
        "pudding_strength_pct",
        "pudding_speed_pct",
        *MOTION_FIELDS["entry"],
        *MOTION_FIELDS["sing"],
        *MOTION_FIELDS["exit"],
        *WIPE_FIELDS,
        "wipe_feather_px",
        "karaoke_stroke_flash",
        "stroke_flash_strength_pct",
        "stroke_flash_color",
        "sing_fx",
        "sing_fx_extra",
        "fx_apply_to_entry_exit",
        "section_edge_anim_enabled",
        "section_edge_both_animations",
        "section_head_anim",
        "section_head_duration_ms",
        "section_tail_anim",
        "section_tail_duration_ms",
    ),
    "scanline": (
        "scanline_enabled",
        "scanline_forward_enabled",
        "scanline_reverse_enabled",
        "scanline_mode",
        "scanline_color",
        "scanline_role_name",
        "scanline_width_px",
        "scanline_brightness_pct",
        "scanline_glow_px",
        "scanline_blend_mode",
        "scanline_shape",
        *SCANLINE_SHAPE_FIELDS,
        "scanline_effect",
        "scanline_image_path",
        "scanline_image_band_enabled",
        "scanline_image_offset_x_px",
        "scanline_image_offset_y_px",
        "scanline_image_scale_pct",
        "scanline_image_tint_strength_pct",
        "scanline_image_color_layers",
    ),
    "particles": (
        "fx_particle_size_em",
        "fx_particle_count",
        "fx_particle_speed_pct",
        "fx_particle_above_text",
        "fx_particle_life_mode",
        "fx_particle_life_min_ms",
        "fx_particle_life_max_ms",
        "fx_particle_color_mode",
        "fx_particle_color",
        "fx_particle_color2",
        "fx_particle_role_name",
        "fx_particle_color_layers",
        "anim_fx_size_em",
        "anim_fx_speed_pct",
        "anim_fx_color_mode",
        "anim_fx_color",
        "anim_fx_color2",
        "anim_fx_role_name",
        "anim_fx_color_layers",
        "scanline_effect_size_pct",
        "scanline_effect_count",
        "scanline_effect_speed_pct",
        "scanline_effect_life_mode",
        "scanline_effect_life_min_ms",
        "scanline_effect_life_max_ms",
        "scanline_effect_color_mode",
        "scanline_effect_color",
        "scanline_effect_color2",
        "scanline_effect_role_name",
        "scanline_effect_color_layers",
    ),
    "post_filter": (
        "post_filter_enabled",
        "post_filters",
    ),
    "line_band": (
        "line_band_enabled",
        "line_band_image",
        "line_band_dynamic_notes_enabled",
        "line_band_static_notes_enabled",
        "line_band_fill_mode",
        "line_band_cap_left_px",
        "line_band_cap_right_px",
        "line_band_mid_mode",
        "line_band_pad_top_px",
        "line_band_pad_bottom_px",
        "line_band_pad_left_px",
        "line_band_pad_right_px",
        "line_band_include_ruby",
        "line_band_offset_y_px",
        "line_band_scale_pct",
        "line_band_opacity_pct",
        "line_band_tint",
        "line_band_tint_strength_pct",
        "line_band_line_color",
        "line_band_clef_color",
        "line_band_shadow_enabled",
        "line_band_shadow_color",
        "line_band_shadow_size_px",
        "line_band_shadow_spread_pct",
        "line_band_shadow_distance_px",
        "line_band_shadow_angle_deg",
        "line_band_stroke_enabled",
        "line_band_stroke_color",
        "line_band_stroke_size_px",
        "line_band_stroke_position",
        "line_band_glow_enabled",
        "line_band_glow_color",
        "line_band_glow_size_px",
        "line_band_glow_spread_pct",
        "line_band_glow_range_pct",
        "line_band_edge_kind",
        "line_band_edge_color",
        "line_band_edge_size_px",
        "line_band_edge_offset_x_px",
        "line_band_edge_offset_y_px",
        "line_band_edge_opacity_pct",
    ),
    "volume": (
        "volume_enabled",
        "volume_appearance_mode",
        "volume_role_name",
        "volume_auto_size_ratio_pct",
        "volume_auto_column_ratio_pct",
        "volume_duration_ms",
        "volume_waiting_time_ms",
        "volume_time_offset_ms",
        "volume_stroke_width",
        "volume_opacity_pct",
        "volume_size",
        "volume_offset_x",
        "volume_offset_y",
        "volume_column_width",
        "volume_column_count",
        "volume_column_spacing",
        "volume_align",
        "volume_ratio",
        "volume_fill_color",
        "volume_stroke_color",
        "volume_overlay_fill_color",
        "volume_overlay_stroke_color",
        "volume_flash_times",
        "volume_flash_duration_ratio",
        "volume_transition_ratio_pct",
    ),
    "lit": (
        "lit_enabled",
        "lit_appearance_mode",
        "lit_role_name",
        "lit_auto_size_ratio_pct",
        "lit_style",
        "lit_image_path",
        "lit_number",
        "lit_size",
        "lit_offset_x",
        "lit_offset_y",
        "lit_tracking",
        "lit_fill_color",
        "lit_stroke_color",
        "lit_stroke_width",
        "lit_stroke_soften",
        "lit_opacity_pct",
        "lit_edge_brightness_pct",
        "lit_shadow",
        "lit_time_offset_ms",
        "lit_waiting_time_ms",
        "lit_transition_mode",
        "lit_transition_ratio_pct",
        "lit_transition_angle_deg",
        "lit_transition_distance",
        "signals_duration_ms",
        "lit_bpm_enabled",
        "lit_bpm",
    ),
}

EFFECT_BLOCK_SWITCH: dict[str, Optional[str]] = {
    "animation": None,
    "scanline": "scanline_enabled",
    "particles": None,
    "post_filter": "post_filter_enabled",
    "line_band": "line_band_enabled",
    "volume": "volume_enabled",
    "lit": "lit_enabled",
}
"""块的总开关字段；``None`` 的块没有开关（动画、粒子参数始终参与渲染）。"""

EFFECT_ROLE_FIELDS: dict[str, tuple[str, str]] = {
    "scanline_role_name": ("scanline_mode", "role"),
    **{name: (mode, "role") for name, mode in SCANLINE_SHAPE_ROLES.items()},
    "fx_particle_role_name": ("fx_particle_color_mode", "role"),
    "anim_fx_role_name": ("anim_fx_color_mode", "role"),
    "scanline_effect_role_name": ("scanline_effect_color_mode", "role"),
    "volume_role_name": ("volume_appearance_mode", "role"),
    "lit_role_name": ("lit_appearance_mode", "role"),
}
"""引用配色来源名的字段 → (模式字段, 生效取值)。"""

EFFECT_IMAGE_FIELDS: tuple[str, ...] = (
    "scanline_image_path",
    "line_band_image",
    "lit_image_path",
)
"""引用外部图片文件的字段；保存预设时复制进预设素材目录。"""

_MOVED_BLOCK_FIELDS: dict[str, tuple[str, ...]] = {"scanline": ("wipe_feather_px",)}
"""改过归属的字段：旧预设仍存在原来的块里，应用那个块时照常带上。"""


def effect_block_of(field_name: str) -> Optional[str]:
    for block, names in EFFECT_BLOCK_FIELDS.items():
        if field_name in names:
            return block
    return None


@dataclass
class EffectPreset:
    """One saved combination of effect blocks."""

    name: str
    group: str = ""
    blocks: dict[str, dict] = field(default_factory=dict)
    """块键 → 该块字段的序列化取值；未知块/字段原样保留，应用时跳过。"""
    preset_id: str = ""
    extra: dict = field(default_factory=dict)
    """磁盘行上本版本不认识的键，写回时原样带上（新版本字段不被旧版本抹掉）。"""

    def known_blocks(self) -> list[str]:
        return [block for block in EFFECT_PRESET_BLOCKS if block in self.blocks]


def new_effect_preset_id() -> str:
    return uuid4().hex


# ---------------------------------------------------------------------------
# rows <-> presets


_ROW_KEYS = {"id", "name", "group", "blocks"}


def _upgrade_block(block: str, values: dict) -> dict:
    """单滤镜时代保存的画面后期块换成一组滤镜，套用时不会被当前工程的列表盖掉。"""
    if block != "post_filter" or "post_filters" in values:
        return values
    upgraded = legacy_post_filter_payload(values)
    if upgraded is None:
        return values
    kept = {key: value for key, value in values.items() if not key.startswith("post_filter_")}
    kept["post_filter_enabled"] = values.get("post_filter_enabled", False)
    kept.update(upgraded)
    return kept


def effect_presets_from_rows(payload: object) -> list[EffectPreset]:
    """Load presets from settings rows; malformed rows are dropped."""
    if not isinstance(payload, list):
        return []
    presets: list[EffectPreset] = []
    seen: set[str] = set()
    for row in payload:
        if not isinstance(row, dict):
            continue
        preset_id = row.get("id")
        name = row.get("name")
        blocks = row.get("blocks")
        if not isinstance(preset_id, str) or not preset_id or preset_id in seen:
            continue
        if not isinstance(name, str) or not name.strip() or not isinstance(blocks, dict):
            continue
        clean_blocks = {
            str(key): _upgrade_block(str(key), deepcopy(values))
            for key, values in blocks.items()
            if isinstance(values, dict)
        }
        if not clean_blocks:
            continue
        group = row.get("group")
        seen.add(preset_id)
        presets.append(
            EffectPreset(
                name=name.strip(),
                group=group.strip() if isinstance(group, str) else "",
                blocks=clean_blocks,
                preset_id=preset_id,
                extra={key: deepcopy(value) for key, value in row.items() if key not in _ROW_KEYS},
            )
        )
    return presets


def effect_preset_to_row(preset: EffectPreset) -> dict:
    row = deepcopy(preset.extra)
    row.update(
        {
            "id": preset.preset_id,
            "name": preset.name,
            "group": preset.group,
            "blocks": deepcopy(preset.blocks),
        }
    )
    return row


def effect_presets_to_rows(presets: Iterable[EffectPreset]) -> list[dict]:
    return [effect_preset_to_row(preset) for preset in presets]


# ---------------------------------------------------------------------------
# library operations (applied to the latest disk rows inside one transaction)


def _valid_rows(rows: object) -> list[dict]:
    return effect_presets_to_rows(effect_presets_from_rows(rows))


def upsert_effect_preset_rows(rows: object, preset: EffectPreset) -> list[dict]:
    """Insert or replace one preset by id; a new id is appended."""
    result = _valid_rows(rows)
    row = effect_preset_to_row(preset)
    for index, existing in enumerate(result):
        if existing["id"] == preset.preset_id:
            result[index] = row
            return result
    result.append(row)
    return result


def delete_effect_preset_rows(rows: object, preset_ids: Iterable[str]) -> list[dict]:
    removed = set(preset_ids)
    return [row for row in _valid_rows(rows) if row["id"] not in removed]


def reorder_effect_preset_rows(rows: object, order: Iterable[str]) -> list[dict]:
    """Move known ids into ``order``; ids added elsewhere keep their tail order."""
    result = _valid_rows(rows)
    by_id = {row["id"]: row for row in result}
    ordered = [by_id.pop(preset_id) for preset_id in order if preset_id in by_id]
    return ordered + [row for row in result if row["id"] in by_id]


def find_effect_preset(
    presets: Iterable[EffectPreset], name: str, group: str
) -> Optional[EffectPreset]:
    name, group = name.strip(), group.strip()
    return next(
        (preset for preset in presets if preset.name == name and preset.group == group),
        None,
    )


# ---------------------------------------------------------------------------
# capture / apply


def block_enabled(block: str, values: Mapping[str, object]) -> bool:
    switch = EFFECT_BLOCK_SWITCH.get(block)
    return True if switch is None else bool(values.get(switch))


def style_block_enabled(style: Style, block: str) -> bool:
    """Whether ``block`` is in use in the project (default check state on save)."""
    switch = EFFECT_BLOCK_SWITCH.get(block)
    if switch is not None:
        return bool(getattr(style, switch, False))
    if block == "particles":
        return (
            getattr(style, "sing_fx", "none") not in {"", "none"}
            or (
                bool(getattr(style, "scanline_enabled", False))
                and getattr(style, "scanline_effect", "none") not in {"", "none"}
            )
            or getattr(style, "entry_anim", "") in ENTRY_PARTICLE_ANIMS
            or getattr(style, "exit_anim", "") in EXIT_PARTICLE_ANIMS
        )
    return True


def capture_effect_blocks(style: Style, blocks: Iterable[str]) -> dict[str, dict]:
    """Serialized values of the given blocks, in :data:`EFFECT_PRESET_BLOCKS` order."""
    wanted = set(blocks)
    data = style_to_dict(style)
    return {
        block: {name: deepcopy(data[name]) for name in EFFECT_BLOCK_FIELDS[block] if name in data}
        for block in EFFECT_PRESET_BLOCKS
        if block in wanted
    }


def preset_role_names(preset: EffectPreset, blocks: Iterable[str]) -> dict[str, str]:
    """Role references that are in effect for the given blocks (field → name)."""
    wanted = set(blocks)
    merged: dict[str, object] = {}
    for block in wanted:
        merged.update(preset.blocks.get(block, {}))
    refs: dict[str, str] = {}
    for name_field, (mode_field, mode_value) in EFFECT_ROLE_FIELDS.items():
        block = effect_block_of(name_field)
        if block not in wanted:
            continue
        name = merged.get(name_field)
        if merged.get(mode_field, None) != mode_value:
            # 模式字段可能在另一个块（粒子颜色模式与名字同块，这里只是防御）。
            continue
        if isinstance(name, str) and name and name != SCANLINE_GLOBAL_ROLE_KEY:
            refs[name_field] = name
    return refs


def missing_preset_roles(
    preset: EffectPreset, blocks: Iterable[str], role_names: Iterable[str]
) -> list[str]:
    """Referenced role names that the project does not have (sorted, unique)."""
    available = set(role_names)
    return sorted(
        {name for name in preset_role_names(preset, blocks).values() if name not in available}
    )


def preset_image_paths(preset: EffectPreset, blocks: Iterable[str]) -> dict[str, str]:
    """External image files referenced by the given blocks (field → path)."""
    wanted = set(blocks)
    paths: dict[str, str] = {}
    for name in EFFECT_IMAGE_FIELDS:
        block = effect_block_of(name)
        if block not in wanted:
            continue
        value = preset.blocks.get(block, {}).get(name)
        if isinstance(value, str) and value.strip() and not value.startswith(PRESET_SCHEME):
            paths[name] = value
    return paths


def missing_preset_images(
    preset: EffectPreset,
    blocks: Iterable[str],
    exists: Callable[[str], bool] = lambda path: Path(path).is_file(),
) -> list[str]:
    return sorted({path for path in preset_image_paths(preset, blocks).values() if not exists(path)})


def apply_effect_blocks(
    style: Style,
    preset: EffectPreset,
    blocks: Iterable[str],
    role_names: Iterable[str],
) -> dict[str, object]:
    """Field changes that make ``style`` use the preset's values for ``blocks``.

    项目里没有的配色来源名改指「全局默认」：保留复用配色的模式，又不会
    留下悬空引用。只返回与当前值不同的字段，便于作为一次撤销步提交。
    """
    wanted = [block for block in EFFECT_PRESET_BLOCKS if block in set(blocks) and block in preset.blocks]
    if not wanted:
        return {}
    available = set(role_names)
    data = style_to_dict(style)
    owned: list[str] = []
    for block in wanted:
        values = preset.blocks[block]
        if "sing_fx" in values and "sing_fx_extra" not in values:
            data["sing_fx_extra"] = ()
        # 旧预设只保存段首尾动画，套用时按原语义跟随全局时长。
        for side in ("section_head", "section_tail"):
            if f"{side}_anim" in values and f"{side}_duration_ms" not in values:
                data[f"{side}_duration_ms"] = None
        moved = [name for name in _MOVED_BLOCK_FIELDS.get(block, ()) if name in values]
        names = (*EFFECT_BLOCK_FIELDS[block], *moved)
        owned.extend(names)
        for name, value in values.items():
            if name in names:
                data[name] = deepcopy(value)
    for name_field in preset_role_names(preset, wanted):
        if data.get(name_field) not in available:
            data[name_field] = SCANLINE_GLOBAL_ROLE_KEY
    rebuilt = style_from_dict(data)
    changes: dict[str, object] = {}
    for name in owned:
        value = getattr(rebuilt, name)
        if value != getattr(style, name):
            changes[name] = value
    return changes


# ---------------------------------------------------------------------------
# Role presets store only overrides. An explicit off value is different from inheritance.

def role_effect_blocks(fx: RoleEffects | None) -> dict[str, tuple[str, ...]]:
    """只列出角色独立设置的块，包括明确关闭的项。走字的三个参数各自跟随全局。"""
    if fx is None:
        return {}
    groups = {
        block: names for block, names in ROLE_GROUP_FIELDS.items()
        if getattr(fx, names[0]) not in (None, "inherit")
    }
    wipe = tuple(key for key in (*WIPE_FIELDS, "wipe_feather_px") if getattr(fx, key) is not None)
    if wipe:
        groups["wipe"] = wipe
    return groups

def role_block_off(fx: RoleEffects, block: str) -> bool:
    """动作、闪光、粒子和图片可以整项关闭。走字单独保留每个参数的零值。"""
    fields = ROLE_GROUP_FIELDS.get(block)
    return fields is not None and getattr(fx, fields[0]) in ("none", "", False)

def capture_role_effects(fx: RoleEffects, role_name: str, blocks: Iterable[str]) -> dict:
    """只保存勾选的项。关闭时不保存暂存参数，自引用配色在套用时指向目标角色。"""
    fields = role_effect_blocks(fx)
    data = asdict(fx)
    saved = {}
    for block in blocks:
        names = fields[block]
        if role_block_off(fx, block):
            names = names[:1]
        saved.update((key, data[key]) for key in names if data[key] is not None)
    particles = saved.get("particle_settings")
    if (particles and particles["fx_particle_color_mode"] == "role"
            and particles["fx_particle_role_name"] == role_name):
        particles.pop("fx_particle_role_name")
        particles["use_target_role"] = True
    return saved


def preset_role_effects(
    preset: EffectPreset, role_name: str, available: Iterable[str], current: RoleEffects | None,
) -> tuple[RoleEffects | None, str | None]:
    """按块替换目标角色的设置，返回无法沿用的粒子配色来源名。"""
    data = preset.blocks.get("role", {})
    fx = role_effects_from_dict(data)
    groups = role_effect_blocks(fx)
    if fx is None or not groups:
        return None, None
    missing = None
    particle = fx.particle_settings
    if "particle" in groups and particle and particle.fx_particle_color_mode == "role":
        name = particle.fx_particle_role_name
        if data["particle_settings"].get("use_target_role") is True:
            name = role_name
        elif name != SCANLINE_GLOBAL_ROLE_KEY and name not in available:
            missing, name = name, SCANLINE_GLOBAL_ROLE_KEY
        fx = replace(fx, particle_settings=replace(particle, fx_particle_role_name=name))
    # 同一块内连同参数一起替换，避免沿用目标角色上一个动作的强度、时长或颜色。
    changes = {key: getattr(fx, key) for names in groups.values() for key in names}
    return replace(current or RoleEffects(), **changes), missing

# ---------------------------------------------------------------------------
# image assets


def _copy_preset_image(source: Path, directory: Path) -> Path:
    """已套用的工程直接引用这份图片。重存时保留原文件，换图时另存。"""
    with source.open("rb") as reader:
        if source.resolve().parent == directory.resolve():
            return source
        directory.mkdir(parents=True, exist_ok=True)
        destination = directory / source.name
        try:
            output = destination.open("xb")
        except FileExistsError:
            destination = directory / f"{uuid4().hex}{source.suffix}"
            output = destination.open("xb")
        try:
            with output:
                shutil.copyfileobj(reader, output)
        except OSError:
            destination.unlink(missing_ok=True)
            raise
    return destination

def localize_effect_images(
    blocks: dict[str, dict],
    asset_root: Path,
    preset_id: str,
) -> dict[str, dict]:
    """Copy referenced image files into ``asset_root/preset_id``.

    预设更新或删除后，工程仍会引用原图，因此只添加文件。
    角色装饰图复制失败时放弃保存。全局预设缺图时保留原路径，应用时再提示。
    """
    result = deepcopy(blocks)
    target = Path(asset_root) / preset_id
    if "role" in result:
        role = result["role"]
        if path := role.get("image_path"):
            role["image_path"] = str(_copy_preset_image(Path(path), target))
        return result
    for name in EFFECT_IMAGE_FIELDS:
        block = effect_block_of(name)
        values = result.get(block or "")
        if values is None:
            continue
        value = values.get(name)
        if not isinstance(value, str) or not value.strip() or value.startswith(PRESET_SCHEME):
            continue
        source = Path(value)
        if source.is_file():
            values[name] = str(_copy_preset_image(source, target))
    return result

# ---------------------------------------------------------------------------
# library ports


class InMemoryEffectPresetLibrary:
    """Library port without persistence (standalone panel and tests)."""

    def __init__(self, rows: object = None, asset_root: Optional[Path] = None) -> None:
        self._rows = _valid_rows(rows)
        self.asset_root = asset_root

    def load(self) -> list[EffectPreset]:
        return effect_presets_from_rows(self._rows)

    def update(self, op: Callable[[object], list[dict]]) -> list[EffectPreset]:
        self._rows = _valid_rows(op(deepcopy(self._rows)))
        return self.load()


class SettingsEffectPresetLibrary:
    """Library port over the subtitle-render settings namespace.

    每次改动都通过 ``update_field`` 在设置事务里读取最新磁盘行再执行操作，
    多个实例同时打开预设库时只提交各自的那一步，不会整库互相覆盖。
    """

    def __init__(
        self, settings_store, asset_root: Optional[Path], *, key: str = EFFECT_PRESETS_SETTINGS_KEY,
    ) -> None:
        self._settings = settings_store
        self._key = key
        self.asset_root = asset_root

    def load(self) -> list[EffectPreset]:
        try:
            data = self._settings.load()
        except Exception:
            return []
        return effect_presets_from_rows(data.get(self._key))

    def update(self, op: Callable[[object], list[dict]]) -> list[EffectPreset]:
        rows = self._settings.update_field(
            self._key, lambda current: _valid_rows(op(current))
        )
        return effect_presets_from_rows(rows)

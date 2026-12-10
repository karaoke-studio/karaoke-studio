"""作品文件夹：一首歌从下载到投稿共用的一个普通目录。

作品文件夹只是解析目录时多出来的一层，不替换、不改写各步原有的目录设置：

* **起始目录**（打开 / 保存对话框）：``dialog_start_dir`` 的优先级是
  ① 该字段已有的文件 → ② 作品文件夹 → ③ 页面原有逻辑给出的目录。
* **输出目录**：``output_dir`` 的优先级是
  ① 本作品里手动选过的目录 → ② 作品文件夹（受「统一输出」开关控制）
  → ③ 页面原有逻辑（固定目录 / 跟随源文件 / 上次记忆）。

没有作品文件夹时两者都直接退回 ③，行为与引入本模块之前完全一致。手动选择只
记在内存里，切换或关闭作品文件夹时清空，不写回任何全局设置。

持久化在 settings.json 的 ``project_folder`` 命名空间：``root``（新建位置）、
``recent``（最近使用）与 ``unify_output``。当前作品文件夹只在本次运行内有效，
每次启动都从没有作品文件夹开始；旧版本存下的 ``active`` 在读取时丢弃。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from pathlib import Path

from PyQt6.QtCore import QObject, QStandardPaths, pyqtSignal as Signal


log = logging.getLogger(__name__)

FOLDER_NAMESPACE = "project_folder"
ROOT_KEY = "root"
#: 旧版本把当前作品文件夹存在这个键里；现在只在读取时清掉它。
LEGACY_ACTIVE_KEY = "active"
RECENT_KEY = "recent"
UNIFY_OUTPUT_KEY = "unify_output"
MAX_RECENT = 10
MAX_FOLDER_NAME_LENGTH = 80
DEFAULT_ROOT_FOLDER_NAME = "Lin-K Lyrics"

_CONTROL_CHARS = re.compile(r"[\x00-\x1f]")
# 视频标题里常见的 Windows 非法字符换成形近的全角字符，保持可读（「A/B」→「A／B」）。
_FULLWIDTH = str.maketrans({
    "<": "＜", ">": "＞", ":": "：", '"': "＂", "/": "／",
    "\\": "＼", "|": "｜", "?": "？", "*": "＊",
})
_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}


def sanitize_folder_name(name: str) -> str:
    """把视频标题等任意文本变成可用的文件夹名；清理后为空时返回 ``""``。"""
    cleaned = _CONTROL_CHARS.sub(" ", str(name or "")).translate(_FULLWIDTH)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = cleaned[:MAX_FOLDER_NAME_LENGTH].strip().rstrip(". ").strip()
    if cleaned.upper() in _RESERVED_NAMES:
        cleaned = f"{cleaned}_"
    return cleaned


def default_project_folder_root() -> Path:
    documents = QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.DocumentsLocation
    )
    base = Path(documents) if documents else Path.home()
    return base / DEFAULT_ROOT_FOLDER_NAME


def _existing_dir(raw: object) -> Path | None:
    text = str(raw or "").strip()
    if not text:
        return None
    path = Path(text).expanduser()
    return path if path.is_dir() else None


def _same_path(left: Path, right: Path) -> bool:
    try:
        return left.resolve() == right.resolve()
    except OSError:
        return str(left).casefold() == str(right).casefold()


class ProjectFolderState(QObject):
    """当前作品文件夹的唯一来源；``changed`` 在作品文件夹或其设置变化时发出。"""

    changed = Signal()
    #: 只在作品文件夹本身或「统一输出」开关变化时发出（手动输出选择不触发）。
    folder_switched = Signal()

    def __init__(
        self,
        settings: object | None = None,
        save: Callable[[], None] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._settings = settings
        self._save = save
        self._data: dict = {}
        self._active: Path | None = None
        self._manual_outputs: dict[str, Path] = {}
        self._load()

    # ------------------------------------------------------------------ storage

    def _load(self) -> None:
        raw = getattr(self._settings, FOLDER_NAMESPACE, None) if self._settings is not None else None
        self._data = dict(raw) if isinstance(raw, dict) else {}
        # 每次启动都从没有作品文件夹开始；下次落盘时旧键随之消失。
        self._data.pop(LEGACY_ACTIVE_KEY, None)

    def _persist(self) -> None:
        if self._settings is not None:
            try:
                setattr(self._settings, FOLDER_NAMESPACE, dict(self._data))
            except Exception:  # noqa: BLE001 - 测试替身可能是只读对象
                log.debug("写入作品文件夹设置失败", exc_info=True)
        if self._save is not None:
            try:
                self._save()
            except Exception:  # noqa: BLE001 - 落盘失败不能挡住界面操作
                log.warning("保存作品文件夹设置失败", exc_info=True)

    # ------------------------------------------------------------------ state

    def active_dir(self) -> Path | None:
        """当前作品文件夹（只在本次运行内有效）；未设置或已被删除时返回 ``None``。"""
        return _existing_dir(self._active)

    def root_dir(self) -> Path:
        """新建作品文件夹的位置（可能尚不存在，新建时再创建）。"""
        text = str(self._data.get(ROOT_KEY, "") or "").strip()
        return Path(text).expanduser() if text else default_project_folder_root()

    def unify_output(self) -> bool:
        return bool(self._data.get(UNIFY_OUTPUT_KEY, True))

    def recent_dirs(self) -> list[Path]:
        recent = self._data.get(RECENT_KEY)
        if not isinstance(recent, list):
            return []
        result: list[Path] = []
        for item in recent:
            path = _existing_dir(item)
            if path is not None and not any(_same_path(path, seen) for seen in result):
                result.append(path)
        return result

    # ------------------------------------------------------------------ mutation

    def set_active(self, path: Path | str | None) -> None:
        target = _existing_dir(path) if path else None
        current = self.active_dir()
        if target is None and current is None and self._active is None:
            return
        if target is not None and current is not None and _same_path(target, current):
            return
        self._manual_outputs.clear()
        self._active = target
        if target is not None:
            others = [str(item) for item in self.recent_dirs() if not _same_path(item, target)]
            self._data[RECENT_KEY] = [str(target), *others][:MAX_RECENT]
        self._persist()
        self.changed.emit()
        self.folder_switched.emit()

    def clear(self) -> None:
        self.set_active(None)

    def set_root_dir(self, path: Path | str | None) -> None:
        text = str(path or "").strip()
        if text == str(self._data.get(ROOT_KEY, "") or "").strip():
            return
        if text:
            self._data[ROOT_KEY] = text
        else:
            self._data.pop(ROOT_KEY, None)
        self._persist()
        self.changed.emit()

    def set_unify_output(self, enabled: bool) -> None:
        if bool(enabled) == self.unify_output():
            return
        self._data[UNIFY_OUTPUT_KEY] = bool(enabled)
        self._persist()
        self.changed.emit()
        self.folder_switched.emit()

    def forget_recent(self, path: Path | str) -> None:
        target = Path(str(path))
        recent = [str(item) for item in self.recent_dirs() if not _same_path(item, target)]
        self._data[RECENT_KEY] = recent
        self._persist()
        self.changed.emit()

    def create(self, name: str, root: Path | str | None = None) -> Path:
        """在 ``root``（默认为新建位置）下建文件夹并设为当前作品文件夹。

        重名时追加 `` (2)``、`` (3)``……而不是复用已有文件夹，免得两首歌混在一起。
        ``root`` 与已保存的新建位置不同时，会记作新的新建位置。
        """
        folder_name = sanitize_folder_name(name)
        if not folder_name:
            raise ValueError("empty project folder name")
        base = Path(str(root)).expanduser() if root else self.root_dir()
        base.mkdir(parents=True, exist_ok=True)
        target = base / folder_name
        index = 2
        while target.exists():
            target = base / f"{folder_name} ({index})"
            index += 1
        target.mkdir()
        if root:
            self._data[ROOT_KEY] = str(base)
        self.set_active(target)
        return target

    # ------------------------------------------------------------------ resolution

    def dialog_start_dir(self, current: Path | str | None = None, fallback: Path | str | None = "") -> str:
        """打开 / 保存对话框的起始目录。

        ``current`` 是该字段已有的文件或目录（存在时取它所在目录）；
        ``fallback`` 是页面原有逻辑算出的目录，没有作品文件夹时原样使用。
        """
        if current:
            path = Path(str(current)).expanduser()
            if path.is_dir():
                return str(path)
            if path.parent.is_dir() and str(path.parent) not in {"", "."}:
                return str(path.parent)
        active = self.active_dir()
        if active is not None:
            return str(active)
        return str(fallback or "")

    def dialog_start_path(self, suggested_name: str, current: Path | str | None = None, fallback: Path | str | None = "") -> str:
        """保存对话框的预填路径：起始目录 + 建议文件名。"""
        directory = self.dialog_start_dir(current, fallback)
        if not suggested_name:
            return directory
        return str(Path(directory) / suggested_name) if directory else suggested_name

    def output_dir(self, key: str, fallback: Path | str | None = None) -> Path | None:
        """某一步的输出目录：本作品手动选择 > 作品文件夹（统一输出开启时）> ``fallback``。"""
        manual = self._manual_outputs.get(key)
        if manual is not None:
            return manual
        active = self.active_dir()
        if active is not None and self.unify_output():
            return active
        if fallback is None or str(fallback).strip() == "":
            return None
        return Path(str(fallback))

    def controls_output(self, key: str) -> bool:
        """这一步的输出目录当前由作品文件夹决定（统一输出或本作品手动选择）。

        为真时，页面上的「浏览」只记作本作品的手动选择，不改写全局设置。
        """
        return self.active_dir() is not None and (key in self._manual_outputs or self.unify_output())

    def overrides_output(self, key: str) -> bool:
        """作品文件夹当前是否接管了这一步的输出目录。"""
        return key not in self._manual_outputs and self.active_dir() is not None and self.unify_output()

    def remember_manual_output(self, key: str, path: Path | str) -> None:
        """记下用户在本作品里为某一步手动选的输出目录（只在内存里）。"""
        if self.active_dir() is None:
            return
        target = Path(str(path))
        if self._manual_outputs.get(key) == target:
            return
        self._manual_outputs[key] = target
        self.changed.emit()

    def manual_output(self, key: str) -> Path | None:
        return self._manual_outputs.get(key)


#: 第 4 步（嵌入的 SUG）导出时作品文件夹用的输出键。
LYRICS_TIMING_OUTPUT_KEY = "lyrics_timing"


def lyrics_timing_dir_provider(purpose: str) -> str | None:
    """交给嵌入的 SUG 的宿主目录（见 SUG docs/EMBEDDING.md §4.1）。

    打开、保存对话框从作品文件夹开始；导出预填路径与其他步骤的输出一样
    受「统一输出」开关控制。没有作品文件夹时返回 ``None``，SUG 按原逻辑走。
    """
    folder = current_project_folder()
    if purpose == "export":
        path = folder.output_dir(LYRICS_TIMING_OUTPUT_KEY)
    else:
        path = folder.active_dir()
    return str(path) if path is not None else None


_project_folder: ProjectFolderState | None = None


def install_project_folder(settings: object, save: Callable[[], None] | None) -> ProjectFolderState:
    """主窗口启动时、构造各页之前绑定设置；之后各页通过 :func:`current_project_folder` 取同一个实例。

    不挂 Qt 父对象：它活得比任何窗口都长，各页可以放心连接 ``changed``。
    """
    global _project_folder
    _project_folder = ProjectFolderState(settings, save)
    return _project_folder


def current_project_folder() -> ProjectFolderState:
    """全局作品文件夹状态；尚未安装时返回只在内存里的空状态（测试与独立运行）。"""
    global _project_folder
    if _project_folder is None:
        _project_folder = ProjectFolderState()
    return _project_folder


def reset_project_folder_for_tests() -> None:
    global _project_folder
    _project_folder = None

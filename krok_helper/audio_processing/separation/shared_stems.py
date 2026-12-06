"""一批分离任务内共享同一次推理的输出轨。

MSST / PyMSS 的一次推理本来就同时算出模型的全部输出轨（例如 ``inst_v1e`` 的
``vocals`` 与 ``other``），只是桥接每次只保存被请求的那一条。用户同时勾选「人声」
与「伴奏」时，两个任务用的是同一个模型、同一份输入，旧流程会把整首歌完整推理两遍；
CPU 推理（AMD/Intel 核显用户都走这条路）下这意味着多等一倍，第二遍进度还会从 0
重新开始，看上去像「分离到一半突然归零」。

这里在批次内记住顺带保存的输出轨：推理一次，把同批后续任务要的轨一起落盘，
后续任务直接复用。缓存随批次结束释放，键里带输入文件的大小与修改时间，
素材被替换时不会误用旧结果。
"""

from __future__ import annotations

import tempfile
import threading
from pathlib import Path


def input_identity(path: str | Path) -> tuple[str, int, int]:
    """输入文件的身份：路径 + 大小 + 修改时间。读不到时退化为只有路径。"""
    source = Path(path)
    try:
        stat = source.stat()
    except OSError:
        return (str(source), -1, -1)
    return (str(source), int(stat.st_size), int(stat.st_mtime_ns))


class BatchStemStore:
    """批次内的输出轨缓存。线程安全；``release`` 后可再次使用。"""

    def __init__(self, prefix: str = "krok-shared-stems-") -> None:
        self._prefix = prefix
        self._lock = threading.Lock()
        self._holder: tempfile.TemporaryDirectory | None = None
        self._entries: dict[tuple, Path] = {}

    def get(self, key: tuple) -> Path | None:
        with self._lock:
            path = self._entries.get(key)
            if path is None:
                return None
            if not path.is_file():
                self._entries.pop(key, None)
                return None
            return path

    def take(self, key: tuple) -> Path | None:
        """取出并移出缓存：调用方会把文件挪走时使用。"""
        with self._lock:
            path = self._entries.pop(key, None)
        if path is None or not path.is_file():
            return None
        return path

    def put(self, key: tuple, path: str | Path) -> None:
        with self._lock:
            self._entries[key] = Path(path)

    def has(self, key: tuple) -> bool:
        return self.get(key) is not None

    def directory_for(self, stem: str) -> Path:
        """给一条顺带保存的输出轨分配目录（每次调用都是新目录，互不覆盖）。"""
        with self._lock:
            if self._holder is None:
                self._holder = tempfile.TemporaryDirectory(prefix=self._prefix)
            root = Path(self._holder.name)
            index = len(self._entries)
            while True:
                candidate = root / f"{index:03d}-{_safe_name(stem)}"
                if not candidate.exists():
                    break
                index += 1
            candidate.mkdir(parents=True)
            return candidate

    def release(self) -> None:
        with self._lock:
            holder, self._holder = self._holder, None
            self._entries.clear()
        if holder is not None:
            try:
                holder.cleanup()
            except OSError:
                # 清不掉只是留下一份临时文件，不该把结束流程带崩。
                pass


def _safe_name(stem: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in str(stem))
    return cleaned or "stem"


def log_tail(path: str | Path | None, max_lines: int = 12) -> str:
    """读日志文件末尾几行，用于在报错里直接给出子进程退出前的输出。"""
    if not path:
        return ""
    try:
        with open(path, "rb") as handle:
            handle.seek(0, 2)
            size = handle.tell()
            handle.seek(max(0, size - 16 * 1024))
            data = handle.read()
    except OSError:
        return ""
    text = data.decode("utf-8", errors="replace")
    lines = [line.rstrip() for line in text.replace("\r", "\n").split("\n")]
    # tqdm 进度条用 \r 反复重画，会把真正的报错挤出末尾，这里滤掉。
    lines = [line for line in lines if line.strip() and "%|" not in line]
    return "\n".join(lines[-max_lines:])


__all__ = ["BatchStemStore", "input_identity", "log_tail"]

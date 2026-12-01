"""工作台宿主和独立更新器共用的增量分包下载流程。"""

from __future__ import annotations

import hashlib
import logging
import lzma
import tempfile
import zipfile
import zlib
from collections.abc import Callable, Iterable
from pathlib import Path

from krok_helper.messages import SourceMessage


def content_hash_of_zip(path: Path) -> str:
    """按打包端的顺序组合文件路径及内容摘要，忽略 ZIP 压缩元数据。"""
    entries = []
    with zipfile.ZipFile(path) as archive:
        for item in archive.infolist():
            if not item.is_dir():
                with archive.open(item.filename) as stream:
                    digest = hashlib.sha256()
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(chunk)
                entries.append((item.filename, digest.hexdigest()))
    combined = "\n".join(f"{name}:{digest}" for name, digest in sorted(entries))
    return hashlib.sha256(combined.encode("ascii")).hexdigest()


def _matches(path: Path, expected: str, log: logging.Logger) -> bool:
    """HTTP 成功仍可能收到错误页、截断 ZIP 或另一版本的有效分包。"""
    try:
        if content_hash_of_zip(path) == expected:
            return True
        log.warning("分包 %s 的内容 SHA-256 与清单不符", path.name)
    except OSError as exc:
        # bz2 解压损坏数据会抛无 errno 的 OSError；文件系统错误交还调用方处理。
        if exc.errno is not None or isinstance(exc, (PermissionError, FileNotFoundError)):
            raise
        log.warning("分包 %s 的压缩数据损坏：%s", path.name, exc)
    except (zipfile.BadZipFile, EOFError, RuntimeError, ValueError, zlib.error, lzma.LZMAError) as exc:
        log.warning("无法校验分包 %s：%s", path.name, exc)
    return False


def download_verified_part(
    dest: Path,
    expected: str,
    sources: Iterable[tuple[str, str]],
    download: Callable[[str, Path], tuple[bool, str]],
    log: logging.Logger,
    before_verify: Callable[[], None] | None = None,
) -> bool:
    """先复用已校验缓存，再按顺序尝试同一个分包；全部候选均失败时返回 False。"""
    if dest.is_file():
        if _matches(dest, expected, log):
            log.info("复用已校验分包 %s", dest.name)
            return True
        dest.unlink()

    dest.parent.mkdir(parents=True, exist_ok=True)
    seen = set()
    for source_id, base_url in sources:
        url = f"{base_url.rsplit('/', 1)[0]}/{dest.name}"
        if url in seen:
            continue
        seen.add(url)
        # 单源内部可续传；各源使用独立临时目录，取消或失败均不会留下可复用的错误缓存。
        with tempfile.TemporaryDirectory(dir=dest.parent) as folder:
            candidate = Path(folder) / dest.name
            ok, error = download(url, candidate)
            if ok:
                if before_verify is not None:
                    before_verify()
                if _matches(candidate, expected, log):
                    candidate.replace(dest)
                    log.info("[%s] 分包 %s 已通过内容校验", source_id, dest.name)
                    return True
                error = SourceMessage("内容校验失败")
            log.warning("[%s] 分包 %s 获取失败：%s", source_id, dest.name, error)
    return False

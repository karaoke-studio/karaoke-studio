"""Download using the existing proxy/source settings, then serve a fixed cache."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import logging
import os
import plistlib
import subprocess
import secrets
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Callable, Iterator

import requests

from krok_helper.network import requests_session_for_proxy
from krok_helper.updater import http_client
from krok_helper.updater.progress_text import UpdateStatus, error_detail
from krok_helper.updater.macos_feed import (
    ASSET_NAME, DELTA_ASSET_NAME, FEED_NAME, MAX_FEED_SIZE, MacDelta, MacFeed, macos_versions, parse_feed, render_feed,
)
from krok_helper.updater.macos_network import open_network_monitor
from krok_helper.updater.macos_chain import Hop, reconstruct, verified_chain
from krok_helper.updater.sources import build_release_urls

if TYPE_CHECKING:
    from krok_helper.updater.settings import UpdaterSettings
    from krok_helper.updater.worker import CheckResult


# One Wi-Fi switch is announced several times within about three seconds, and proxy
# or DNS changes are announced the same way. Only a download that stalls reconnects.
NETWORK_POLL_SECONDS = 0.25
NETWORK_STALL_SECONDS = 3.0


@contextmanager
def _watch_network(response: requests.Response, *, progress: Callable[[str], None]) -> Iterator[None]:
    """Interrupt this body read when a network change has left it without data."""
    raw = response.raw
    # Older urllib3 versions cannot interrupt a read.
    network = open_network_monitor() if callable(getattr(raw, "shutdown", None)) else None
    if network is None:  # The read timeout still recovers the download.
        yield
        return

    stop = threading.Event()
    interrupted = False

    def monitor() -> None:
        nonlocal interrupted
        changed_at = None
        received, received_at = raw.tell(), time.monotonic()
        while not stop.wait(NETWORK_POLL_SECONDS):
            now = time.monotonic()
            if raw.tell() != received:
                received, received_at = raw.tell(), now
            if network.changed():
                changed_at = now
            if changed_at is None:
                continue
            if received_at - changed_at > NETWORK_STALL_SECONDS:
                changed_at = None  # The connection survived the change.
            elif now - received_at >= NETWORK_STALL_SECONDS and network.online():
                try:
                    raw.shutdown()
                except (OSError, RuntimeError, ValueError):
                    # The response may already have released its socket.
                    return
                interrupted = True
                return

    thread = threading.Thread(target=monitor, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()
        network.close()
        if interrupted:
            # Only the download thread writes to the progress pipe.
            progress(UpdateStatus("网络已切换，正在重新连接…"))
    if interrupted:
        # Without Content-Length a shutdown can look like a successful EOF.
        raise requests.ConnectionError(UpdateStatus("下载期间网络已切换"))


class UpdateCancelled(Exception):
    pass


@dataclass
class PreparedMacUpdate:
    temporary: tempfile.TemporaryDirectory | None
    archive: Path
    feed: MacFeed
    delta: MacDelta | None = None
    delta_archive: Path | None = None
    # Preserve the original enclosure for one full retry after native rejection.
    rebuilt: MacFeed | None = None

    def close(self) -> None:
        if self.temporary is not None:
            self.temporary.cleanup()


def _download_patch(hop: Hop, path: Path, candidates, session, proxies, cancelled, progress, advance) -> bool:
    delta = hop.delta
    for source, url in candidates:
        if cancelled():
            raise UpdateCancelled()
        progress(UpdateStatus("正在连接增量更新源（{source}）…", source=source))
        result = http_client.download_range(
            url, str(path), offset=delta.offset, length=delta.length,
            resource_size=hop.container_length, session=session, proxies=proxies,
            progress_cb=advance, cancel_check=cancelled, on_response=partial(_watch_network, progress=progress),
        )
        if cancelled():
            raise UpdateCancelled()
        if result.ok and path.stat().st_size == delta.length:
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() == delta.sha256:
                    return True
    path.unlink(missing_ok=True)
    return False


def _download_chain(steps: tuple[Hop, ...], directory: Path, settings: UpdaterSettings,
                    cancelled, progress) -> list[Path]:
    # Each request owns its session. Serialize progress writes to the Qt pipe.
    lock = threading.Lock()
    stop = threading.Event()
    received = [0] * len(steps)
    total = sum(step.delta.length for step in steps)

    def report(message):
        with lock:
            progress(message)

    def fetch(index):
        if stop.is_set() or cancelled():
            raise UpdateCancelled()
        step = steps[index]
        path = directory / f"{index}.delta"
        urls = build_release_urls(settings.source_order, "v" + step.version, DELTA_ASSET_NAME)

        def advance(done, _size):
            with lock:
                received[index] = max(done, received[index])
                progress(UpdateStatus("正在下载增量包：{percent}%", percent=sum(received) * 100 // total))

        session, proxies = requests_session_for_proxy(settings.proxy_mode, settings.proxy_manual_url)
        try:
            if not _download_patch(step, path, urls, session, proxies,
                                   lambda: stop.is_set() or cancelled(), report, advance):
                stop.set()
                raise ValueError("Delta download failed")
            return path
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=4) as pool:
        try:
            return list(pool.map(fetch, range(len(steps))))
        except UpdateCancelled:
            if cancelled():
                raise
            raise ValueError("Delta download failed") from None


def _prepare_delta(prepared: PreparedMacUpdate, current_build: str, bundle: Path | None,
                   settings: UpdaterSettings, session, proxies, candidates, cancelled,
                   progress) -> PreparedMacUpdate | None:
    feed, archive = prepared.feed, prepared.archive
    if feed.chain:
        if bundle is None:
            raise ValueError("Missing application bundle")
        info = plistlib.loads((bundle / "Contents/Info.plist").read_bytes())
        chain = verified_chain(feed, info["SUPublicEDKey"])
        steps = chain.plan(current_build, feed.length)
        if not steps:
            return None
        if len(steps) > 1:
            def applying(index, count):
                if cancelled():
                    raise UpdateCancelled()
                progress(UpdateStatus("正在应用增量更新：{percent}%", percent=index * 100 // count))

            with tempfile.TemporaryDirectory(dir=archive.parent) as directory:
                work = Path(directory)
                paths = _download_chain(steps, work, settings, cancelled, progress)
                staged = work / ASSET_NAME
                reconstruct(bundle, steps, paths, staged, applying)
                if staged.stat().st_size != chain.archive_length:
                    raise ValueError("Unexpected reconstructed archive length")
                staged.replace(archive)
            native = replace(feed, length=chain.archive_length, signature=chain.archive_signature,
                             deltas=(), delta_container_length=0, chain="", chain_signature="")
            return replace(prepared, rebuilt=native)
        step = steps[0]
    else:
        # TODO: Remove the fallback for direct-only feeds.
        # Legacy feeds can still offer an independently signed direct patch.
        delta = next((d for d in feed.deltas if macos_versions(d.from_version)[1] == current_build), None)
        if delta is None:
            return None
        step = Hop(feed.version, feed.delta_container_length, delta)

    # Sparkle can apply a single hop without unpacking and repacking locally.
    patch = archive.with_name("update.delta")
    if candidates is None:
        candidates = build_release_urls(settings.source_order, "v" + feed.version, DELTA_ASSET_NAME)

    def advance(done, size):
        progress(UpdateStatus("正在下载增量包：{percent}%", percent=min(100, done * 100 // size)))

    if _download_patch(step, patch, candidates, session, proxies, cancelled, progress, advance):
        return replace(prepared, delta=step.delta, delta_archive=patch)
    progress(UpdateStatus("增量包下载不可用，正在改用完整包…"))
    return None


def prepare_update(
    result: CheckResult,
    settings: UpdaterSettings,
    *,
    cancelled: Callable[[], bool],
    progress: Callable[[str], None],
    cache_dir: Path | None = None,
    feed_candidates: list[tuple[str, str]] | None = None,
    feed: MacFeed | None = None,
    current_build: str = "",
    bundle: Path | None = None,
    delta_candidates: list[tuple[str, str]] | None = None,
) -> PreparedMacUpdate:
    release = result.release
    if release is None or result.primary_asset_name != ASSET_NAME:
        raise ValueError(UpdateStatus("本次发布没有可用于 macOS 自动更新的完整包。"))
    # A supervised download process writes into a directory owned by its host.
    temporary = tempfile.TemporaryDirectory(prefix="Lin-K-macos-update-") if cache_dir is None else None
    archive = (Path(temporary.name) if temporary else cache_dir) / ASSET_NAME
    session, proxies = requests_session_for_proxy(settings.proxy_mode, settings.proxy_manual_url)

    def check_cancel():
        if cancelled():
            raise UpdateCancelled()

    watch_response = partial(_watch_network, progress=progress)
    errors = []
    try:
        feeds = feed_candidates if feed_candidates is not None else build_release_urls(settings.source_order, release.tag, FEED_NAME)
        for source, url in ([] if feed is not None else feeds):
            check_cancel()
            progress(UpdateStatus("正在获取 macOS 更新签名（{source}）…", source=source))
            try:
                with session.get(url, proxies=proxies, stream=True, timeout=http_client.DEFAULT_TIMEOUT) as response:
                    response.raise_for_status()
                    data = bytearray()
                    for chunk in response.iter_content(16384):
                        check_cancel()
                        data.extend(chunk)
                        if len(data) > MAX_FEED_SIZE:
                            raise ValueError(UpdateStatus("更新清单过大。"))
                feed = parse_feed(bytes(data), tag=release.tag, version=release.version)
                break
            except UpdateCancelled:
                raise
            except Exception as exc:
                errors.append(UpdateStatus("{source}: {error}", source=source, error=error_detail(exc)))
        if feed is None:
            raise ValueError(UpdateStatus("无法获取 macOS 更新签名，请稍后重试。\n{details}", details=UpdateStatus.join_parts("{left}\n{right}", errors)))

        if current_build:
            try:
                delta = _prepare_delta(
                    PreparedMacUpdate(temporary, archive, feed), current_build, bundle, settings,
                    session, proxies, delta_candidates, cancelled, progress,
                )
                check_cancel()
                if delta is not None:
                    return delta
            except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
                check_cancel()
                logging.getLogger(__name__).warning("macOS delta failed: %s", type(exc).__name__)
                progress(UpdateStatus("增量更新不可用，正在下载完整包…"))

        def download_progress(done, total):
            progress(UpdateStatus("正在下载更新包：{percent}%", percent=min(100, done * 100 // feed.length)))

        errors.clear()
        for source, url in result.download_candidates:
            check_cancel()
            # Resume within the same source. A different mirror starts a new file
            # so bytes from two different archives can never be spliced together.
            archive.unlink(missing_ok=True)
            progress(UpdateStatus("正在连接更新源（{source}）…", source=source))
            downloaded = http_client.download(
                url, str(archive), session=session, proxies=proxies,
                progress_cb=download_progress, cancel_check=cancelled,
                expected_size=feed.length, on_response=watch_response,
            )
            check_cancel()
            if not downloaded.ok:
                errors.append(UpdateStatus("{source}: {error}", source=source, error=downloaded.error))
                continue
            if archive.stat().st_size != feed.length:
                errors.append(UpdateStatus("{source}: 更新包大小与签名清单不一致", source=source))
                continue
            if result.primary_sha256:
                progress(UpdateStatus("正在校验更新包…"))
                with archive.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                check_cancel()
                if digest != result.primary_sha256:
                    errors.append(UpdateStatus("{source}: 更新包 SHA256 不匹配", source=source))
                    continue
            return PreparedMacUpdate(temporary, archive, feed)
        raise ValueError(UpdateStatus("所有更新源均下载失败。\n{details}", details=UpdateStatus.join_parts("{left}\n{right}", errors)))
    except BaseException:
        if temporary is not None:
            temporary.cleanup()
        raise
    finally:
        session.close()


def prepare_in_process(spec: dict, cache_dir: str, channel) -> None:
    """Spawn entry point: plain data only, no Qt objects or native updater state.

    The parent owns the directory and may terminate this process to interrupt
    DNS, response headers, body reads, hashing or retry sleep immediately.
    """
    result = SimpleNamespace(
        release=SimpleNamespace(tag=spec["tag"], version=spec["version"]),
        primary_asset_name=spec["asset"], primary_sha256=spec["sha256"],
        download_candidates=spec["candidates"],
    )
    settings = SimpleNamespace(
        source_order=spec["sources"], proxy_mode=spec["proxy_mode"],
        proxy_manual_url=spec["proxy_url"],
    )
    try:
        if hasattr(os, "setsid"):
            # Cancellation must stop BinaryDelta before deleting its scratch directory.
            os.setsid()
        prepared = prepare_update(
            result, settings, cancelled=lambda: False,
            progress=lambda status: channel.send(("progress", status)),
            cache_dir=Path(cache_dir),
            feed_candidates=spec["feeds"],
            feed=MacFeed.from_dict(spec["feed"]) if spec.get("feed") else None,
            current_build=spec.get("current_build", ""),
            bundle=Path(spec["bundle"]) if spec.get("bundle") else None,
            delta_candidates=spec.get("delta_candidates"),
        )
        channel.send(("prepared", {
            "feed": asdict(prepared.feed),
            "rebuilt": asdict(prepared.rebuilt) if prepared.rebuilt else None,
            "delta": asdict(prepared.delta) if prepared.delta else None,
            "delta_archive": prepared.delta_archive.name if prepared.delta_archive else None,
        }))
    except Exception as exc:
        try:
            channel.send(("error", error_detail(exc)))
        except (BrokenPipeError, EOFError, OSError):
            pass
    finally:
        channel.close()


class LocalUpdateServer:
    """Serve only prepared resources; an unavailable full archive ends the delta cycle."""

    def __init__(self, prepared: PreparedMacUpdate):
        token = secrets.token_urlsafe(32)
        self.feed_path = f"/{token}/{FEED_NAME}"
        self.archive_path = f"/{token}/{ASSET_NAME}"
        self.delta_path = f"/{token}/update.delta"
        feed_path, archive_path = self.feed_path, self.archive_path
        delta_path = self.delta_path
        # Bind before rendering: native Sparkle must see the .delta extension.
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        origin = f"http://127.0.0.1:{self.server.server_port}"
        self.feed_url = origin + feed_path
        self.archive_url = origin + archive_path
        self.delta_url = origin + delta_path if prepared.delta is not None else None
        native_feed = prepared.rebuilt or prepared.feed
        feed_data = render_feed(native_feed, delta=prepared.delta, delta_url=self.delta_url or "", include_index=False)

        class Handler(BaseHTTPRequestHandler):
            def do_HEAD(self):
                self.serve(False)

            def do_GET(self):
                self.serve(True)

            def serve(self, body):
                if self.path not in (feed_path, archive_path, delta_path):
                    self.send_error(404)
                    return
                is_feed = self.path == feed_path
                is_delta = self.path == delta_path
                if is_delta and (prepared.delta is None or prepared.delta_archive is None):
                    self.send_error(404)
                    return
                if self.path == archive_path and prepared.delta is not None:
                    # End Sparkle's automatic fallback promptly. The host
                    # prepares the full archive before starting a new cycle.
                    self.send_error(503)
                    return
                archive = prepared.delta_archive if is_delta else prepared.archive
                length = len(feed_data) if is_feed else (prepared.delta.length if is_delta else native_feed.length)
                self.send_response(200)
                self.send_header("Content-Type", "application/rss+xml" if is_feed else "application/octet-stream")
                self.send_header("Content-Length", str(length))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                if body:
                    try:
                        if is_feed:
                            self.wfile.write(feed_data)
                        else:
                            with archive.open("rb") as stream:
                                while chunk := stream.read(256 * 1024):
                                    self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError):
                        pass

            def log_message(self, *args):
                pass

        self.server.RequestHandlerClass = Handler
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

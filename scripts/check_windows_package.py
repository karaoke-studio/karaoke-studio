"""Use a finished Windows package the way a user does and fail when anything breaks.

    python scripts/check_windows_package.py dist/windows-arm64/KaraokeStudio-windows-arm64.zip --work build/check

1. Every audio format the timing editor accepts is loaded and played on BASS's silent device,
   and two short videos go through the product export (``--package-media-smoke``).
2. The packaged ``Updater.exe`` updates the package to a slightly changed next version, once
   from a delta and once from the full package, and every installed file is compared.
3. The updated program starts, shows its main window and closes again.

The update is signed with a key generated for this run, so no release secret is involved.
Needs ffmpeg/ffprobe on PATH and the ``hdiffpatch`` and ``pillow`` packages.  It opens windows.
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import functools
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT)]
import build_delta  # noqa: E402
from build_parts import APP_DIR_NAME, sha256_of_file  # noqa: E402
from krok_helper.updater_v2 import ed25519  # noqa: E402

APP_EXE = "Lin-K Lyrics.exe"
SAMPLE_SECONDS = 3
SAMPLES = {
    "wav.wav": [], "mp3.mp3": [], "flac.flac": [], "aac.m4a": ["-c:a", "aac"], "alac.m4a": ["-c:a", "alac"],
    "wma.wma": ["-c:a", "wmav2"], "ac3.ac3": ["-c:a", "ac3"], "vorbis.ogg": ["-c:a", "libvorbis"],
    "opus.opus": ["-c:a", "libopus"], "webm.webm": ["-c:a", "libopus"], "wavpack.wv": ["-c:a", "wavpack"],
}


def step(title: str) -> None:
    print(f"\n== {title}", flush=True)


# --------------------------------------------------------------------------- audio and export


def check_media(app: Path, results: Path) -> list[str]:
    step("音频格式与视频导出")
    media = results / "media"
    (media / "audio").mkdir(parents=True)

    def encode(item) -> None:
        name, options = item
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
             f"sine=frequency=440:duration={SAMPLE_SECONDS}:sample_rate=44100", "-ac", "2", "-af", "volume=4",
             *options, str(media / "audio" / name)], check=True)

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(encode, SAMPLES.items()))
    try:
        process = subprocess.run([str(app / APP_EXE), "--package-media-smoke", str(media)], timeout=300)
    except subprocess.TimeoutExpired:
        return ["自检五分钟内没有结束"]
    report_path = media / "result.json"
    if not report_path.is_file():
        return [f"自检没有写出结果，退出码 {process.returncode}"]
    report = json.loads(report_path.read_text(encoding="utf-8"))
    problems = [report["error"]] if "error" in report else []
    if process.returncode:
        problems.append(f"自检退出码 {process.returncode}")
    for name in SAMPLES:
        entry = report["audio"].get(name, {"error": "没有结果"})
        print(f"  {name:12} {entry if 'error' not in entry else '失败'}")
        if "error" in entry:
            problems.append(f"{name}：{entry['error']}")
        elif abs(entry["duration_ms"] - SAMPLE_SECONDS * 1000) > 150 or entry["peak"] < 0.2:
            problems.append(f"{name}：解码结果不对 {entry}")
        elif not 100 <= entry["position_ms_after_half_a_second"] <= 450:
            problems.append(f"{name}：半速播放半秒后停在 {entry['position_ms_after_half_a_second']} 毫秒")
    print(f"  pedalboard 变速：{report.get('stretch')}")
    for name in ("gpu", "cpu"):
        video = media / f"{name}.mp4"
        if name not in report["export"] or not video.is_file():
            problems.append(f"{name}.mp4 没有导出")
            continue
        for line in report["export"][name]["log"]:
            if line.startswith(("输出参数", "Skia 字幕后端")) or "编码" in line or "回退" in line:
                print(f"  [{name}] {line[:300]}")
        problems += check_video(video)
    return problems


def check_video(video: Path) -> list[str]:
    probe = json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-count_frames", "-show_streams", "-of", "json", str(video)],
        check=True, capture_output=True, text=True).stdout)
    streams = {stream["codec_type"]: stream for stream in probe["streams"]}
    picture = streams.get("video", {})
    facts = {key: picture.get(key) for key in ("codec_name", "width", "height", "r_frame_rate", "nb_read_frames")}
    print(f"  {video.name}: {facts}，音轨 {streams.get('audio', {}).get('codec_name')}")
    problems = []
    if facts != {"codec_name": "h264", "width": 1280, "height": 720, "r_frame_rate": "60/1", "nb_read_frames": "90"}:
        problems.append(f"{video.name} 参数不对：{facts}")
    if "audio" not in streams:
        problems.append(f"{video.name} 没有音轨")
    from PIL import Image

    still = video.with_suffix(".png")
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", "0.7", "-i", str(video),
                    "-frames:v", "1", str(still)], check=True)
    with Image.open(still) as image:
        darkest, brightest = image.convert("L").getextrema()
    # The background is a flat dark blue; the lyrics and the tunnel are much brighter.
    if brightest - darkest < 120:
        problems.append(f"{video.name} 的画面里没有字幕或音浪（亮度 {darkest}–{brightest}）")
    return problems


# --------------------------------------------------------------------------- update


def next_version(version: str) -> str:
    head, _, last = version.rpartition(".")
    return f"{head}.{int(last) + 1}"


def change_tree(tree: Path) -> None:
    """Turn a copy of the package into the next version: changed, removed and new files."""
    qt = max(tree.rglob("Qt6*.dll"), key=lambda path: path.stat().st_size)
    for path in (tree / APP_EXE, tree / "Updater.exe", qt):
        with path.open("ab") as stream:
            stream.write(bytes(64))
    removed = next(path for path in sorted((tree / "_internal").rglob("*"))
                   if path.is_file() and path.name.upper().startswith("LICENSE"))
    removed.unlink()
    added = tree / "_internal" / "update_check" / "added.txt"
    added.parent.mkdir()
    added.write_text("new in this version", encoding="utf-8")
    print(f"  改动 {APP_EXE}、Updater.exe、{qt.name}；删除 {removed.relative_to(tree)}；新增 {added.name}")


def build_update(package: Path, current: Path, work: Path, platform: str) -> tuple[Path, Path, str, str]:
    """Create the signed files of the next release; returns (feed, tree, old version, new version)."""
    step("造一个下一版本")
    seed = os.urandom(32)
    os.environ["KROK_SPARKLE_PRIVATE_ED_KEY"] = base64.b64encode(seed).decode()
    os.environ["KROK_SPARKLE_PUBLIC_ED_KEY"] = base64.b64encode(ed25519.public_key_from_seed(seed)).decode()
    os.environ["KROK_UPDATE_PUBLIC_KEY"] = os.environ["KROK_SPARKLE_PUBLIC_ED_KEY"]
    old_version = build_delta.read_app_version()
    new_version = next_version(old_version)
    previous, feed, tree = work / "previous", work / "feed", work / "next" / APP_DIR_NAME
    previous.mkdir()
    feed.mkdir()
    shutil.copy2(package, previous / package.name)
    shutil.copytree(current, tree)
    change_tree(tree)
    with zipfile.ZipFile(feed / package.name, "w", zipfile.ZIP_STORED) as archive:
        for path in sorted(tree.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(tree.parent).as_posix())
    for version, root, folder in ((old_version, current, previous), (new_version, tree, feed)):
        build_delta.read_app_version = lambda version=version: version
        code = build_delta.main(["--platform", platform, "--dist-root", str(folder), "--prev-dir", str(previous),
                                 "--tree-dir", str(root), "--require-signature"]
                                + (["--prev-tag", f"v{old_version}"] if root is tree else []))
        if code:
            raise RuntimeError(f"build_delta failed for {version}")
    if not list(feed.glob("*-delta-*.zip")):
        raise RuntimeError("build_delta produced no delta")
    return feed, tree, old_version, new_version


def run_updater(install: Path, feed: Path, package: str, versions: tuple[str, str], temp: Path, *,
                launch: bool) -> str:
    """Run the installed Updater against a local server and return its log."""
    handler = functools.partial(SimpleHTTPRequestHandler, directory=str(feed))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    finished = subprocess.Popen(["cmd", "/c", "exit"])
    finished.wait()
    temp.mkdir()
    environment = os.environ | {"TEMP": str(temp), "TMP": str(temp), "KROK_UPDATE_SOURCE_VERSION": versions[0]}
    environment.pop("KROK_SPARKLE_PRIVATE_ED_KEY")
    try:
        subprocess.Popen(
            [str(install / "Updater.exe"), "--app-dir", str(install), "--app-exe", APP_EXE,
             "--target-version", versions[1], "--target-tag", f"v{versions[1]}", "--asset-name", package,
             "--internal-name", "_internal", "--pid", str(finished.pid), "--locale", "zh_CN",
             "--sha256", sha256_of_file(feed / package), *([] if launch else ["--no-launch"]),
             "--url", f"github|http://127.0.0.1:{server.server_port}/{package}"], env=environment)
        deadline = time.monotonic() + 300
        log = ""
        while time.monotonic() < deadline and "更新完成 ✓（" not in log:
            time.sleep(1)
            log = "".join(path.read_text(encoding="utf-8", errors="replace")
                          for path in temp.rglob("updater.log"))
        return log
    finally:
        server.shutdown()


def compare_trees(installed: Path, expected: Path, *, extras_allowed: bool) -> list[str]:
    def hashes(root: Path) -> dict[str, str]:
        files = [path for path in root.rglob("*") if path.is_file()]
        names = [path.relative_to(root).as_posix() for path in files]
        with ThreadPoolExecutor(4) as pool:
            return {name: digest for name, digest in zip(names, pool.map(sha256_of_file, files))
                    if name not in build_delta.LOCAL_MANIFEST_NAMES and not name.endswith((".old", ".bak"))}

    have, want = hashes(installed), hashes(expected)
    problems = [f"更新后缺少 {name}" for name in sorted(want.keys() - have.keys())]
    problems += [f"更新后内容不对 {name}" for name in sorted(want.keys() & have.keys()) if want[name] != have[name]]
    if not extras_allowed:
        problems += [f"更新后多出 {name}" for name in sorted(have.keys() - want.keys())]
    print(f"  核对 {len(want)} 个文件，{len(problems)} 处不一致")
    return problems[:20]


def stop_programs(folder: Path) -> None:
    """End what this check started: only programs that live inside its own folder."""
    # The first statement avoids a 23 s module scan on the ARM64 runner (PS_INIT in build_windows.bat).
    subprocess.run(["powershell", "-NoProfile", "-Command",
                    "$env:PSModulePath = $PSHOME + '\\Modules'; "
                    "Get-Process | Where-Object { $_.Path -and $_.Path.StartsWith($env:CHECK_ROOT) } | "
                    "Stop-Process -Force -ErrorAction SilentlyContinue"], env=os.environ | {"CHECK_ROOT": str(folder)})
    time.sleep(2)


# --------------------------------------------------------------------------- main window


def windows_of(folder: Path) -> list[tuple[int, str]]:
    """Visible titled windows of programs inside ``folder``."""
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    kernel32.OpenProcess.restype = wintypes.HANDLE
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(window, _):
        title = ctypes.create_unicode_buffer(256)
        if user32.IsWindowVisible(window) and user32.GetWindowTextW(window, title, 256):
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(window, ctypes.byref(pid))
            process = kernel32.OpenProcess(0x1000, False, pid)
            if process:
                path, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
                known = kernel32.QueryFullProcessImageNameW(wintypes.HANDLE(process), 0, path, ctypes.byref(size))
                kernel32.CloseHandle(wintypes.HANDLE(process))
                if known and Path(path.value).is_relative_to(folder):
                    found.append((window, title.value))
        return True

    user32.EnumWindows(visit, 0)
    return found


def capture_window(window: int):
    """Picture of one window, even while Windows' own setup screen covers it."""
    from PIL import Image

    user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
    for function in (user32.GetWindowDC, gdi32.CreateCompatibleDC, gdi32.CreateCompatibleBitmap, gdi32.SelectObject):
        function.restype = ctypes.c_void_p
    bounds = wintypes.RECT()
    user32.GetWindowRect(wintypes.HWND(window), ctypes.byref(bounds))
    width, height = bounds.right - bounds.left, bounds.bottom - bounds.top
    screen = ctypes.c_void_p(user32.GetWindowDC(wintypes.HWND(window)))
    memory = ctypes.c_void_p(gdi32.CreateCompatibleDC(screen))
    bitmap = ctypes.c_void_p(gdi32.CreateCompatibleBitmap(screen, width, height))
    previous = ctypes.c_void_p(gdi32.SelectObject(memory, bitmap))
    user32.PrintWindow(wintypes.HWND(window), memory, 2)  # PW_RENDERFULLCONTENT
    gdi32.SelectObject(memory, previous)
    header = (ctypes.c_uint32 * 10)(40, width, 2**32 - height, 1 | 32 << 16)  # BITMAPINFOHEADER, top-down BGRX
    pixels = ctypes.create_string_buffer(width * height * 4)
    gdi32.GetDIBits(memory, bitmap, 0, height, pixels, header, 0)
    gdi32.DeleteObject(bitmap)
    gdi32.DeleteDC(memory)
    user32.ReleaseDC(wintypes.HWND(window), screen)
    return Image.frombuffer("RGB", (width, height), pixels.raw, "raw", "BGRX", 0, 1)


def check_main_window(install: Path, results: Path) -> list[str]:
    step("更新后启动主程序")
    deadline = time.monotonic() + 120
    while not (windows := windows_of(install)):
        if time.monotonic() > deadline:
            return ["更新后两分钟内没有出现主窗口"]
        time.sleep(1)
    print(f"  窗口：{[title for _, title in windows]}")
    time.sleep(25)
    windows = windows_of(install)
    if not windows:
        return ["主窗口出现后又消失了"]
    picture = capture_window(windows[0][0])
    picture.save(results / "main-window.png")
    print(f"  主窗口 {picture.width}×{picture.height}，{len(picture.getcolors(1 << 24))} 种颜色")
    if len(picture.getcolors(1 << 24)) < 50:
        return ["主窗口是空白的"]
    for window, _ in windows:
        ctypes.windll.user32.PostMessageW(wintypes.HWND(window), 0x0010, 0, 0)  # WM_CLOSE
    deadline = time.monotonic() + 40
    while windows_of(install) and time.monotonic() < deadline:
        time.sleep(1)
    print(f"  关闭后剩余窗口：{[title for _, title in windows_of(install)]}")
    return []


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("package", type=Path)
    parser.add_argument("--platform", choices=("windows-x64", "windows-arm64"), required=True)
    parser.add_argument("--work", type=Path, required=True, help="empty or missing folder for temporary files")
    parser.add_argument("--results", type=Path, required=True, help="empty or missing folder for reports and pictures")
    options = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    package, work, results = options.package.resolve(), options.work.resolve(), options.results.resolve()
    for folder in (work, results):
        folder.mkdir(parents=True, exist_ok=True)
        if any(folder.iterdir()):
            parser.error(f"{folder} is not empty")
    # The updated program keeps its settings here instead of the user's profile.
    for name in ("SETTINGS", "LOG", "TEMP"):
        os.environ[f"KARAOKE_STUDIO_{name}_DIR"] = str(work / f"profile-{name.lower()}")
    for name in ("CONFIG", "CACHE", "BACKUP", "LOGS"):
        os.environ[f"SUG_{name}_DIR"] = str(work / f"profile-sug-{name.lower()}")

    step("解压")
    with zipfile.ZipFile(package) as archive:
        archive.extractall(work / "full")
    app = work / "full" / APP_DIR_NAME
    problems = check_media(app, results)
    try:
        feed, tree, *versions = build_update(package, app, work, options.platform)
        delta_install = work / "delta" / APP_DIR_NAME
        shutil.copytree(app, delta_install)
        for kind, install, launch, expected in (("差分", delta_install, False, "增量路径"),
                                                ("完整包", app, True, "全量路径")):
            step(f"用{kind}更新 {versions[0]} → {versions[1]}")
            if launch:
                next(feed.glob("*-v2.json")).unlink()
            log = run_updater(install, feed, package.name, tuple(versions), work / f"temp-{expected}", launch=launch)
            (results / f"updater-{expected}.log").write_text(log, encoding="utf-8")
            if f"更新完成 ✓（{expected}）" not in log:
                problems.append(f"{kind}更新没有按预期完成，日志末尾：\n{log[-3000:]}")
            else:
                problems += compare_trees(install, tree, extras_allowed=launch)
        problems += check_main_window(app, results)
    finally:
        stop_programs(work)
    step("结果")
    print("\n".join(f"  ✗ {problem}" for problem in problems) or "  全部通过")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())

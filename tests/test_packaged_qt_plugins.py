"""打包时精简 Qt 插件的边界。

``build_windows.bat`` 会删掉一批用不到的 Qt 插件来压体积。删过头是有代价的，而且
代价只在打包后的真机上才看得见（源码运行时 Qt 是完整的，本地怎么点都正常）。
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts" / "build_windows.bat"


def _removed_plugins() -> set[str]:
    text = SCRIPT.read_text(encoding="utf-8")
    match = re.search(r"\$removeFiles\s*=\s*@\((?P<items>[^)]*)\)", text)
    assert match, "build_windows.bat 里找不到 $removeFiles 列表"
    return {item.strip().strip("'").replace("\\", "/") for item in match.group("items").split(",")}


def test_webp_image_plugin_stays_in_the_package() -> None:
    """YouTube 2026-08 起把封面给成 ``vi_webp/*.webp``。

    删掉这个插件后 ``QPixmap`` 只能拿到空图，视频下载页的封面直接消失，日志里
    只有一句 ``QPixmap::scaled: Pixmap is a null pixmap``——极难往打包脚本上想。
    解析侧已经优先挑 jpg 了，这个插件是第二道保险（别的站点给 webp 也不怕）。
    """

    assert "imageformats/qwebp.dll" not in _removed_plugins()


@pytest.mark.parametrize(
    "plugin",
    [
        "platforms/qwindows.dll",  # 没有它整个程序起不来
        "imageformats/qjpeg.dll",  # 封面、缩略图
        "imageformats/qico.dll",  # 窗口与任务栏图标
        "imageformats/qsvg.dll",  # 导唱符等矢量素材
        "imageformats/qgif.dll",  # 用户上传的行背景动图
        "imageformats/qtiff.dll",  # 字幕页选图对话框都列出 *.tif；Skia sidecar 靠它读 TIFF 素材
    ],
)
def test_essential_plugins_are_never_trimmed(plugin: str) -> None:
    assert plugin not in _removed_plugins()


def test_macos_package_keeps_the_tiff_plugin() -> None:
    text = (SCRIPT.parent / "build_macos.command").read_text(encoding="utf-8")
    removed = text.split("REMOVE_PLUGIN_FILES=(", 1)[1].split(")", 1)[0]
    assert "libqtiff" not in removed


def test_macos_package_keeps_sug_sources_out_of_frameworks() -> None:
    """codesign rejects plain files under Contents/Frameworks (v5.0.6 release failure)."""
    text = (SCRIPT.parent / "build_macos.command").read_text(encoding="utf-8")
    assert 'SUG_DST="$APP_DIST/Contents/Resources/strange_uta_game"' in text
    assert 'ln -s "../../Resources/strange_uta_game/$name" "$SUG_LINKS/$name"' in text
    assert '"strange_uta_game/bass/macos/libbass.dylib"' in text


def test_linux_package_uses_host_alsa_and_patches_qt_va_symbol() -> None:
    linux_script = (SCRIPT.parent / "build_linux.sh").read_text(encoding="utf-8")
    shim = (SCRIPT.parent / "linux_va_compat.c").read_text(encoding="utf-8")
    assert 'rm -f "$APP_INTERNAL/libasound.so.2"' in linux_script
    assert "patchelf --add-needed libkrok-va-compat.so" in linux_script
    assert 'install -m 0755 "$VA_COMPAT_LIB" "$APP_INTERNAL/libkrok-va-compat.so"' in linux_script
    assert 'patchelf --set-rpath \'$ORIGIN:$ORIGIN/../../..\'' in linux_script
    assert "--package-multimedia-smoke" in linux_script
    assert "VAStatus vaMapBuffer2" in shim
    assert "return vaMapBuffer(display, buffer, data);" in shim


@pytest.mark.parametrize("script", ["build_windows.bat", "build_macos.command"])
def test_webengine_runtime_is_bundled_without_trimming_dependencies(script):
    text = (SCRIPT.parent / script).read_text(encoding="utf-8")
    # Packaging dependencies come from the shared lock, not from the scripts.
    assert "scripts/build_env.py" in text.replace("\\", "/")
    requirements = (SCRIPT.parent / "build-requirements.in").read_text(encoding="utf-8")
    lock = (SCRIPT.parent / "build-requirements.lock").read_text(encoding="utf-8")
    for pin in ("PyQt6-WebEngine==6.11.0", "PyQt6-WebEngine-Qt6==6.11.0"):
        assert pin in requirements
        assert f"{pin.lower()} \\" in lock
    for module in ("QtWebEngineCore", "QtWebEngineWidgets"):
        assert f"--hidden-import PyQt6.{module}" in text
        assert f"--exclude-module PyQt6.{module} " not in text
    if script.endswith(".command"):
        excluded = text.split("EXCLUDED_MODULES=(", 1)[1].split(")", 1)[0]
        for module in ("QtWebEngineCore", "QtWebEngineWidgets", "QtQuick", "QtQuickWidgets", "QtQml", "QtWebChannel"):
            assert f"PyQt6.{module}\n" not in excluded
        removed = text.split("REMOVE_QT_LIBS=(", 1)[1].split(")", 1)[0]
        assert "QtQuick.framework" not in removed
        assert "QtQml.framework" not in removed
        assert "*/qtwebengine_locales/*.pak) continue" in text
    else:
        removed = re.search(r"\$dlls = @\(([^)]*)\)", text).group(1)
        assert "Qt6Quick.dll" not in removed
        assert "Qt6Qml.dll" not in removed


@pytest.mark.parametrize('script', ['build_windows.bat', 'build_macos.command', 'build_linux.sh'])
def test_desktop_package_verifies_workbench_and_sug_translations(script):
    text = (SCRIPT.parent / script).read_text(encoding="utf-8").replace("\\", "/")
    checks = text.split(" package contents...", 1)[1].split("Validating packaged", 1)[0]
    for code in ("en_US", "ja_JP"):
        for suffix in ("qm", "ts"):
            assert f"strange_uta_game/frontend/localization/translations/app.{code}.{suffix}" in checks
    assert "krok_helper/assets/i18n/embedded_sug.en_US.qm" in checks
    # The JSON catalogs are read at run time; packages take the whole assets folder.
    assert "krok_helper/assets/i18n/workbench.json" in checks
    assert re.search(r'--add-data "[^"]*/krok_helper/assets[:;]krok_helper/assets"', text)


@pytest.mark.parametrize('script', ['build_windows.bat', 'build_macos.command', 'build_linux.sh'])
def test_native_preview_qml_is_included_in_all_desktop_packages(script):
    text = (SCRIPT.parent / script).read_text(encoding='utf8').replace('\\', '/')
    assert 'subtitle_render/frontend/preview/*.qml' in text
    directory = SCRIPT.parents[1] / 'krok_helper/subtitle_render/frontend/preview'
    assert {'skia_threaded_player.qml', 'skia_quick_canvas.qml'} <= {path.name for path in directory.glob('*.qml')}
    assert '-m scripts.skia_build.deployment' in text


@pytest.mark.parametrize('platform,library', [
    ('win32', 'subtitle_skia_preview.dll'), ('darwin', 'libsubtitle_skia_preview.dylib'),
    ('linux', 'libsubtitle_skia_preview.so'),
])
def test_native_preview_deployment_copies_runtime_files_only(tmp_path, platform, library):
    from scripts.skia_build.deployment import deploy_preview_module

    native = tmp_path / 'build'
    source = native / 'qml/Krok/SubtitleSkia'
    source.mkdir(parents=True)
    expected = {'qmldir', 'subtitle_skia_preview.qmltypes', library}
    if platform == 'win32':
        expected.add('icudtl.dat')
    for name in expected | {'subtitle_skia_preview.lib', 'module_map.qrc'}:
        (source / name).write_bytes(name.encode())
    destination = tmp_path / 'app'
    deploy_preview_module(native, destination, platform)
    target = destination / 'qml/Krok/SubtitleSkia'
    assert {path.name for path in target.iterdir()} == expected
    assert all((target / name).read_bytes() == (source / name).read_bytes() for name in expected)


def test_native_preview_deployment_fails_before_copying_an_incomplete_module(tmp_path):
    from scripts.skia_build.deployment import deploy_preview_module

    source = tmp_path / 'native/qml/Krok/SubtitleSkia'
    source.mkdir(parents=True)
    (source / 'qmldir').write_text('module Krok.SubtitleSkia')
    with pytest.raises(FileNotFoundError, match='subtitle_skia_preview.dll'):
        deploy_preview_module(tmp_path / 'native', tmp_path / 'app', 'win32')
    assert not (tmp_path / 'app').exists()


def test_macos_bundle_deployment_keeps_data_out_of_code_directories(tmp_path):
    from scripts.skia_build.deployment import deploy_macos_bundle_module

    source = tmp_path / 'native/qml/Krok/SubtitleSkia'
    source.mkdir(parents=True)
    for name in ('qmldir', 'subtitle_skia_preview.qmltypes', 'libsubtitle_skia_preview.dylib'):
        (source / name).write_bytes(name.encode())
    app = tmp_path / 'Lin-K Lyrics.app'
    try:
        deploy_macos_bundle_module(tmp_path / 'native', app, bind_qt=False)
    except OSError as error:  # Windows without symlink privilege
        pytest.skip(f'symlinks unavailable: {error}')
    code = app / 'Contents/Frameworks/qml/Krok/SubtitleSkia'
    data = app / 'Contents/Resources/qml/Krok/SubtitleSkia'
    assert not (app / 'Contents/MacOS').exists()
    library = code / 'libsubtitle_skia_preview.dylib'
    assert library.is_file() and not library.is_symlink()
    assert {path.name for path in data.iterdir()} == {'qmldir', 'subtitle_skia_preview.qmltypes'}
    for name in ('qmldir', 'subtitle_skia_preview.qmltypes'):
        link = code / name
        assert link.is_symlink() and not Path(os.readlink(link)).is_absolute()
        assert link.read_bytes() == name.encode()


def test_qml_import_dir_prefers_signed_bundle_layout(tmp_path):
    from krok_helper.subtitle_render.native.skia_process import skia_qml_import_dir

    contents = tmp_path / 'Lin-K Lyrics.app/Contents'
    binary = contents / 'MacOS/krok_skia_subtitle_renderer'
    assert skia_qml_import_dir(binary) == contents / 'MacOS/qml'
    (contents / 'Frameworks/qml').mkdir(parents=True)
    assert skia_qml_import_dir(binary) == contents / 'Frameworks/qml'
    plain = tmp_path / 'dist/krok_skia_subtitle_renderer'
    assert skia_qml_import_dir(plain) == tmp_path / 'dist/qml'


def test_macos_plugin_rebinds_rpath_to_bundled_qt(tmp_path, monkeypatch):
    import subprocess
    from types import SimpleNamespace
    from scripts.skia_build import deployment

    app = tmp_path / 'Lin-K Lyrics.app'
    qt_lib = app / deployment.BUNDLED_QT_LIB
    (qt_lib / 'QtCore.framework').mkdir(parents=True)
    sdk = tmp_path / 'sdk'
    (sdk / 'lib/QtConcurrent.framework/Versions/A').mkdir(parents=True)
    (sdk / 'lib/QtConcurrent.framework/Versions/A/QtConcurrent').write_bytes(b'lib')
    (sdk / 'lib/QtConcurrent.framework/Headers').mkdir()
    plugin = app / 'Contents/Frameworks' / deployment.MODULE / 'libsubtitle_skia_preview.dylib'
    plugin.parent.mkdir(parents=True)
    rpaths = ['/Users/runner/qt-krok/6.11.0/macos/lib']
    calls = []

    def fake_run(command, **_kwargs):
        calls.append(command)
        if command[:2] == ['otool', '-l']:
            out = ''.join(f'Load command\n          cmd LC_RPATH\n      cmdsize 48\n         path {p} (offset 12)\n'
                          for p in rpaths)
        elif command[:2] == ['otool', '-L']:
            out = (f'{plugin}:\n\t@rpath/QtCore.framework/Versions/A/QtCore (compatibility version 6.0.0)\n'
                   '\t@rpath/QtConcurrent.framework/Versions/A/QtConcurrent (compatibility version 6.0.0)\n'
                   '\t/usr/lib/libc++.1.dylib (compatibility version 1.0.0)\n')
        else:
            if command[1] == '-delete_rpath':
                rpaths.remove(command[2])
            elif command[1] == '-add_rpath':
                rpaths.append(command[2])
            out = ''
        return SimpleNamespace(stdout=out)

    monkeypatch.setattr(subprocess, 'run', fake_run)
    deployment._bind_macos_plugin_to_bundled_qt(plugin, app, sdk)
    assert rpaths == ['@loader_path/../../../PyQt6/Qt6/lib']
    assert (qt_lib / 'QtConcurrent.framework/Versions/A/QtConcurrent').read_bytes() == b'lib'
    assert not (qt_lib / 'QtConcurrent.framework/Headers').exists()

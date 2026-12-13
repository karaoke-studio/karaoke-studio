import copy
import json
from types import SimpleNamespace

import pytest

from krok_helper.settings import (
    AppSettings as HostSettings,
    import_legacy_sug_settings,
    load_app_settings,
    migrate_strange_uta_game_settings,
    save_app_settings,
)


def test_load_app_settings_preserves_lyrics_timing_list_namespaces(monkeypatch, tmp_path):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    settings = HostSettings(
        lyrics_timing_dictionary=[{"word": "猫", "reading": "ねこ"}],
        lyrics_timing_singers=[{"id": "s1", "name": "Vocal"}],
        lyrics_timing_network_dictionary={"custom": {"entries": [{"word": "青"}]}},
    )

    save_app_settings(settings)
    loaded = load_app_settings()

    assert loaded.lyrics_timing_dictionary == [{"word": "猫", "reading": "ねこ"}]
    assert loaded.lyrics_timing_singers == [{"id": "s1", "name": "Vocal"}]
    assert loaded.lyrics_timing_network_dictionary == {"custom": {"entries": [{"word": "青"}]}}


def test_migrate_strange_uta_game_settings_imports_list_namespaces(tmp_path):
    legacy_dir = tmp_path / "legacy"
    legacy_dir.mkdir()
    (legacy_dir / "config.json").write_text(
        json.dumps({"audio": {"default_volume": 66}}, ensure_ascii=False),
        encoding="utf-8",
    )
    (legacy_dir / "dictionary.json").write_text(
        json.dumps([{"word": "猫", "reading": "ねこ"}], ensure_ascii=False),
        encoding="utf-8",
    )
    (legacy_dir / "singers.json").write_text(
        json.dumps([{"id": "s1", "name": "Vocal"}], ensure_ascii=False),
        encoding="utf-8",
    )
    (legacy_dir / "network_dictionary.json").write_text(
        json.dumps({"custom": {"entries": [{"word": "青"}]}}, ensure_ascii=False),
        encoding="utf-8",
    )

    settings = HostSettings()
    assert migrate_strange_uta_game_settings(settings, legacy_dir=legacy_dir) is True

    assert settings.lyrics_timing_dictionary == [{"word": "猫", "reading": "ねこ"}]
    assert settings.lyrics_timing_singers == [{"id": "s1", "name": "Vocal"}]
    assert settings.lyrics_timing_network_dictionary == {"custom": {"entries": [{"word": "青"}]}}


def test_strange_uta_game_provider_extra_namespaces_round_trip():
    import krok_helper  # noqa: F401 - installs bundled src path
    from strange_uta_game.frontend.settings.app_settings import AppSettings

    class Provider:
        def __init__(self):
            self.config = {}
            self.extras = {"dictionary": [], "singers": [], "network": {}}

        def load(self):
            return dict(self.config)

        def save(self, data):
            self.config = dict(data)

        def load_extra(self, key, default):
            return self.extras.get(key, default)

        def save_extra(self, key, data):
            self.extras[key] = data

    provider = Provider()
    AppSettings.set_default_provider(provider)
    try:
        settings = AppSettings()
        settings.register_dictionary_word("猫", "ねこ")
        assert AppSettings().load_dictionary()[0]["reading"] == "ねこ"
        assert provider.extras["dictionary"][0]["word"] == "猫"

        singers = [{"id": "s1", "name": "Vocal", "color": "#ff5a6f"}]
        settings.save_singer_presets(singers)
        assert AppSettings().load_singer_presets() == singers
        assert provider.extras["singers"] == singers

        network_doc = {
            "enabled": True,
            "sources": [
                {
                    "id": "custom",
                    "name": "Custom",
                    "url": "https://example.invalid/dict.json",
                    "enabled": True,
                    "entries": [{"word": "青", "reading": "あお"}],
                    "last_fetched": "2026-06-04T00:00:00",
                }
            ],
            "source_order": ["custom"],
        }
        pytest.importorskip("numpy")
        settings.save_network_dictionary(network_doc)
        assert provider.extras["network"]["custom"]["entries"][0]["word"] == "青"
        assert any(source.get("id") == "custom" for source in AppSettings().load_network_dictionary()["sources"])
    finally:
        AppSettings.set_default_provider(None)


def test_strange_uta_game_provider_partial_save_preserves_newer_shortcuts():
    import krok_helper  # noqa: F401 - installs bundled src path
    from strange_uta_game.frontend.settings.app_settings import AppSettings

    class Provider:
        def __init__(self):
            self.config = {}

        def load(self):
            return json.loads(json.dumps(self.config))

        def save(self, data):
            self.config = json.loads(json.dumps(data))

        def save_partial(self, changes):
            for path, value in changes.items():
                self._set_nested(path, value)

        def _set_nested(self, path, value):
            cursor = self.config
            keys = path.split(".")
            for key in keys[:-1]:
                child = cursor.get(key)
                if not isinstance(child, dict):
                    child = {}
                    cursor[key] = child
                cursor = child
            cursor[keys[-1]] = value

        def load_extra(self, key, default):
            return default

        def save_extra(self, key, data):
            _ = key, data

    provider = Provider()
    AppSettings.set_default_provider(provider)
    try:
        stale_settings = AppSettings()

        fresh_settings = AppSettings()
        fresh_settings.set("shortcuts.timing_mode.tag_now", "SPACE:short")
        fresh_settings.save()

        stale_settings.set("export.last_export_dir", "D:/lyrics")
        stale_settings.save()

        reloaded = AppSettings()
        assert reloaded.get("shortcuts.timing_mode.tag_now") == "SPACE:short"
        assert reloaded.get("export.last_export_dir") == "D:/lyrics"
    finally:
        AppSettings.set_default_provider(None)


def test_krok_helper_settings_bridge_fills_missing_edit_delete_binding(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    from krok_helper.gui_qt import KrokHelperSettingsBridge

    host = HostSettings(
        lyrics_timing={
            "shortcuts": {
                "timing_mode": {"delete_timestamp": "Backspace:short"},
                "edit_mode": {"remove_checkpoint": "BACKSPACE:short"},
            }
        }
    )
    save_app_settings(host)

    loaded = KrokHelperSettingsBridge(host, lambda: None).load()

    assert loaded["shortcuts"]["edit_mode"]["delete_timestamp"] == ""


def test_krok_helper_settings_bridge_preserves_custom_edit_delete_binding(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    from krok_helper.gui_qt import KrokHelperSettingsBridge

    host = HostSettings(
        lyrics_timing={
            "shortcuts": {
                "edit_mode": {"delete_timestamp": "R:short"},
            }
        }
    )
    save_app_settings(host)

    loaded = KrokHelperSettingsBridge(host, lambda: None).load()

    assert loaded["shortcuts"]["edit_mode"]["delete_timestamp"] == "R:short"


def test_import_legacy_sug_settings_filters_unknown_keys_and_merges_lists(tmp_path):
    legacy_dir = tmp_path / "sug"
    legacy_dir.mkdir()
    (legacy_dir / "config.json").write_text(
        json.dumps(
            {
                # ``current_line_font_size`` 等是 SUG 实际使用、但未在 DEFAULT_SETTINGS 中
                # 声明的运行时 key——必须透传，否则用户从老版导入的 UI 字号/间距全失效。
                "ui": {
                    "current_line_font_size": 24,
                    "ruby_size": 11,
                    "line_height_factor": 0.9,
                },
                "audio": {"default_volume": 55},
                "ai_timing": {"skip_separation": True},
                "auto_chorus": {"begin_chars": "[", "end_chars": "]", "target_name": "Chorus"},
                "import": {"singer_preset_replace_placeholder": False},
                "shortcut_defaults_rev": 1,
                "shortcuts": {
                    "timing_mode": {
                        "analyze_rubies_selected": "CTRL+A:short",
                        "analyze_rubies_by_line": "",
                    },
                },
                "an_unknown_top_level_namespace": {"x": 1},
                "export": {"default_format": "Nicokara (带注音)"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (legacy_dir / "dictionary.json").write_text(
        json.dumps(
            [
                {"enabled": True, "word": "猫", "reading": "ねこ-legacy"},
                {"enabled": True, "word": "犬", "reading": "いぬ"},
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (legacy_dir / "singers.json").write_text(
        json.dumps(
            [
                {"name": "Vocal A", "color": "#111"},
                {"name": "Vocal B", "color": "#222"},
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (legacy_dir / "network_dictionary.json").write_text(
        json.dumps({"src1": {"entries": [{"word": "青"}]}}, ensure_ascii=False),
        encoding="utf-8",
    )

    settings = HostSettings(
        lyrics_timing_dictionary=[{"enabled": True, "word": "猫", "reading": "ネコ-host"}],
        lyrics_timing_singers=[{"name": "Vocal A", "color": "#999"}],
    )
    report = import_legacy_sug_settings(legacy_dir, settings)

    # 主 config：已知顶层 namespace 整 subtree 透传（含未在 DEFAULT_SETTINGS 声明的子键），
    # 未知顶层 namespace 被过滤
    assert settings.lyrics_timing["audio"]["default_volume"] == 55
    assert settings.lyrics_timing["ai_timing"] == {"skip_separation": True}
    assert settings.lyrics_timing["auto_chorus"] == {
        "begin_chars": "[", "end_chars": "]", "target_name": "Chorus",
    }
    assert settings.lyrics_timing["import"]["singer_preset_replace_placeholder"] is False
    assert settings.lyrics_timing["shortcut_defaults_rev"] == 1
    assert settings.lyrics_timing["shortcuts"]["timing_mode"] == {
        "analyze_rubies_selected": "CTRL+A:short",
        "analyze_rubies_by_line": "",
    }
    assert settings.lyrics_timing["ui"]["current_line_font_size"] == 24
    assert settings.lyrics_timing["ui"]["ruby_size"] == 11
    assert settings.lyrics_timing["ui"]["line_height_factor"] == 0.9
    assert "an_unknown_top_level_namespace" not in settings.lyrics_timing
    assert settings.lyrics_timing["export"]["default_format"] == "Nicokara (带注音)"
    assert "an_unknown_top_level_namespace" in report["skipped_unknown_keys"]

    # 列表合并：host 已有 word="猫" 不被旧版覆盖，犬 是新增
    readings = {item["word"]: item["reading"] for item in settings.lyrics_timing_dictionary}
    assert readings["猫"] == "ネコ-host"
    assert readings["犬"] == "いぬ"
    assert report["added_dict_entries"] == 1

    # 演唱者合并：Vocal A 保留 host 的 color，Vocal B 新增
    singers = {item["name"]: item["color"] for item in settings.lyrics_timing_singers}
    assert singers["Vocal A"] == "#999"
    assert singers["Vocal B"] == "#222"
    assert report["added_singers"] == 1

    # 网络词典整体覆盖
    assert settings.lyrics_timing_network_dictionary == {"src1": {"entries": [{"word": "青"}]}}

    assert sorted(report["imported"]) == [
        "config.json",
        "dictionary.json",
        "network_dictionary.json",
        "singers.json",
    ]
    assert report["missing"] == []
    assert report["errors"] == []


def test_import_legacy_sug_settings_handles_missing_and_corrupt_files(tmp_path):
    legacy_dir = tmp_path / "sug"
    legacy_dir.mkdir()
    # dictionary.json 内容是非法 JSON
    (legacy_dir / "dictionary.json").write_text("{not valid json", encoding="utf-8")
    # 其它三个文件不存在

    settings = HostSettings()
    report = import_legacy_sug_settings(legacy_dir, settings)

    assert report["imported"] == []
    assert "dictionary.json" not in report["missing"]
    assert set(report["missing"]) == {"config.json", "singers.json", "network_dictionary.json"}
    assert any(name == "dictionary.json" for name, _ in report["errors"])
    # settings 维持初始默认值
    assert settings.lyrics_timing == {}
    assert settings.lyrics_timing_dictionary == []


def test_krok_helper_settings_bridge_partial_save_merges_lyrics_timing(monkeypatch, tmp_path):
    from krok_helper.gui_qt import KrokHelperSettingsBridge

    monkeypatch.setenv("APPDATA", str(tmp_path))
    saved = HostSettings(
        lyrics_timing={
            "shortcuts": {"timing_mode": {"tag_now": "SPACE:short"}},
        }
    )
    save_app_settings(saved)

    in_memory = HostSettings(lyrics_timing={})
    bridge = KrokHelperSettingsBridge(in_memory, lambda: save_app_settings(in_memory))

    bridge.save_partial({"export.last_export_dir": "D:/lyrics"})

    loaded = load_app_settings()
    assert loaded.lyrics_timing["shortcuts"]["timing_mode"]["tag_now"] == "SPACE:short"
    assert loaded.lyrics_timing["export"]["last_export_dir"] == "D:/lyrics"
    assert in_memory.lyrics_timing == loaded.lyrics_timing


def test_krok_helper_settings_bridge_injects_current_host_ffmpeg_and_proxy(monkeypatch):
    from krok_helper import gui_qt
    from krok_helper.gui_qt import KrokHelperSettingsBridge

    host = HostSettings(
        ffmpeg_dir="D:/tools/ffmpeg/bin",
        updater={
            "proxy": {
                "mode": "manual",
                "manual_url": "http://127.0.0.1:7890",
            }
        },
        lyrics_timing={
            "tools": {"ffmpeg_path": "stale-ffmpeg"},
            "updater": {"proxy": {"mode": "off", "manual_url": "stale-proxy"}},
        },
    )
    disk = HostSettings(lyrics_timing=host.lyrics_timing)
    monkeypatch.setattr(
        gui_qt,
        "read_app_settings_namespace",
        lambda namespace: copy.deepcopy(getattr(disk, namespace)),
    )
    monkeypatch.setattr(
        gui_qt,
        "find_tool",
        lambda _name, _directory: "D:/tools/ffmpeg/bin/ffmpeg.exe",
    )

    loaded = KrokHelperSettingsBridge(host, lambda: None).load()

    assert loaded["tools"]["ffmpeg_path"] == "D:/tools/ffmpeg/bin/ffmpeg.exe"
    assert loaded["updater"]["proxy"] == {
        "mode": "manual",
        "manual_url": "http://127.0.0.1:7890",
    }


def test_krok_helper_settings_bridge_protects_host_values_when_sug_saves(monkeypatch, tmp_path):
    from krok_helper import gui_qt
    from krok_helper.gui_qt import KrokHelperSettingsBridge

    host = HostSettings(
        ffmpeg_dir="D:/new/ffmpeg",
        updater={"proxy": {"mode": "off", "manual_url": ""}},
    )
    latest = HostSettings(lyrics_timing={"audio": {"default_volume": 80}})
    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path))
    latest.subtitle_render = {"presets": ["untouched"]}
    save_app_settings(latest)
    monkeypatch.setattr(gui_qt, "find_tool", lambda _name, _directory: "D:/new/ffmpeg/ffmpeg.exe")

    KrokHelperSettingsBridge(host, lambda: None).save(
        {
            "audio": {"default_volume": 66},
            "tools": {"ffmpeg_path": "D:/old/ffmpeg.exe"},
            "updater": {
                "proxy": {
                    "mode": "manual",
                    "manual_url": "http://127.0.0.1:7890",
                }
            },
        }
    )

    saved = load_app_settings()
    assert saved.subtitle_render == latest.subtitle_render
    config = saved.lyrics_timing
    assert host.lyrics_timing == config
    assert config["audio"]["default_volume"] == 66
    assert config["tools"]["ffmpeg_path"] == "D:/new/ffmpeg/ffmpeg.exe"
    assert config["updater"]["proxy"] == {"mode": "off", "manual_url": ""}


def test_sync_lyrics_timing_host_settings_reloads_embedded_settings(monkeypatch, tmp_path):
    from krok_helper import gui_qt

    injected = []
    reloaded = []
    host = SimpleNamespace(
        settings=HostSettings(lyrics_timing={}),
        lyrics_timing_settings_bridge=SimpleNamespace(
            inject_host_managed_settings=lambda config: injected.append(config)
        ),
        lyrics_timing_page=SimpleNamespace(
            settingInterface=SimpleNamespace(
                get_settings=lambda: SimpleNamespace(reload=lambda: reloaded.append(True))
            )
        ),
    )
    monkeypatch.setattr(gui_qt, "get_settings_path", lambda: tmp_path / "settings.json")

    gui_qt.KrokHelperQtApp._sync_lyrics_timing_host_paths(host)

    assert injected == [host.settings.lyrics_timing]
    assert reloaded == [True]


def test_reload_lyrics_timing_settings_refreshes_ui_and_runtime():
    from krok_helper import gui_qt

    events = []
    host = SimpleNamespace(
        lyrics_timing_page=SimpleNamespace(
            settingInterface=SimpleNamespace(
                reload_from_disk=lambda: events.append("reload"),
                settings_changed=SimpleNamespace(emit=lambda: events.append("signal")),
            ),
            _store=SimpleNamespace(notify=lambda kind: events.append(kind)),
        )
    )

    assert gui_qt.KrokHelperQtApp._reload_lyrics_timing_settings(host) is True
    assert events == ["reload", "signal", "settings"]


def test_reload_lyrics_timing_settings_falls_back_when_page_is_unavailable():
    from krok_helper import gui_qt

    host = SimpleNamespace(lyrics_timing_page=None)

    assert gui_qt.KrokHelperQtApp._reload_lyrics_timing_settings(host) is False


def test_timing_namespaces_are_isolated_and_follow_external_replacement(monkeypatch, tmp_path):
    from krok_helper.gui_qt import KrokHelperSettingsBridge
    from krok_helper import settings

    monkeypatch.setenv("KARAOKE_STUDIO_SETTINGS_DIR", str(tmp_path))
    host = HostSettings()
    bridge = KrokHelperSettingsBridge(host, lambda: None)
    path = save_app_settings(host)
    original = json.loads(path.read_text(encoding="utf8"))
    # Noncanonical external JSON can even have a nested name at column 3.
    raw = '{"other": {\n  "lyrics_timing": {"wrong": true}}, "lyrics_timing":{"real":1}}'
    path.write_text(raw, encoding="utf8")
    assert load_app_settings().lyrics_timing == {"real": 1}
    config = settings.read_app_settings_namespace("lyrics_timing")
    config.clear()
    assert settings.read_app_settings_namespace("lyrics_timing") == {"real": 1}
    bridge.save_extra("singers", [{"name": "A"}])
    assert json.loads(path.read_text(encoding="utf8"))["other"] == {"lyrics_timing": {"wrong": True}}
    save_app_settings(host)
    before = json.loads(path.read_text(encoding="utf8"))
    with monkeypatch.context() as patch:
        patch.setattr(settings, "_read_raw_settings", lambda: pytest.fail("unrelated JSON parsed"))
        for name, value in (
            ("dictionary", [{"word": "猫", "reading": "ねこ"}]),
            ("singers", [{"name": 'A\n  "lyrics_timing": {"not": "a key"}'}]),
            ("network", {"a": ["b"]}),
        ):
            bridge.save_extra(name, value)
            restored = bridge.load_extra(name, None)
            assert restored == value
            restored.clear()
            assert bridge.load_extra(name, None) == value
            before[bridge._EXTRA_FIELDS[name]] = value
        bridge.save_partial({"audio.volume": 25})
    actual = json.loads(path.read_text(encoding="utf8"))
    assert actual.pop("lyrics_timing")["audio"]["volume"] == 25
    before.pop("lyrics_timing")
    assert actual == before
    original["lyrics_timing"] = {"external": True}
    path.write_text(json.dumps(original), encoding="utf8")
    assert settings.read_app_settings_namespace("lyrics_timing") == {"external": True}

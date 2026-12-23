"""CNB 版本发现索引与幂等补传回归用例。"""

import hashlib
import io
import json
import re
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts import sync_cnb_draft as sync


def source_release(tag="v4.5.2.2", day="03"):
    """模拟 GitHub 的正式版记录，仅使用测试用中文日志。"""
    return {
        "tag_name": tag, "name": tag, "body": "修复显示异常",
        "html_url": f"https://github.com/example/repo/releases/tag/{tag}",
        "published_at": f"2026-11-{day}T12:30:00Z", "draft": False, "prerelease": False,
    }


class TestCNBIndex(TestCase):
    def test_index_pins_release_urls_and_excludes_newer_notes(self):
        """按旧标签补索引时，历史中只能收录截至该版本的日志。"""
        target = source_release()
        latest = source_release("v4.5.3", "04")
        old = source_release("v4.5.2.1", "02")
        target["assets"] = [{"name": "KaraokeStudio-windows.zip", "size": 16, "digest": "sha256:" + "1" * 64}]
        with TemporaryDirectory() as tmp, patch.object(sync.subprocess, "check_output",
                return_value=b"\n".join(json.dumps(r).encode() for r in (latest, old))):
            size, digest = sync.write_update_index("example/repo", "team/dist", target, Path(tmp))
            raw = (Path(tmp) / sync.INDEX_NAME).read_bytes()
        self.assertEqual((len(raw), hashlib.sha256(raw).hexdigest()), (size, digest))
        index = json.loads(raw)
        self.assertEqual(index["assets"][0]["browser_download_url"],
                         "https://cnb.cool/team/dist/-/releases/download/v4.5.2.2/KaraokeStudio-windows.zip")
        self.assertEqual([r["tag_name"] for r in index["recent_releases"]], ["v4.5.2.2", "v4.5.2.1"])
        self.assertEqual(index["body"], "修复显示异常")
        self.assertEqual(index["assets"][0]["digest"], target["assets"][0]["digest"])

    def test_published_release_backfill_only_adds_missing_index(self):
        """给历史正式版补索引、重复执行和拒绝异常附件均不改变发布状态。"""
        source = source_release()
        package = "KaraokeStudio-windows.zip"
        expected = {package: (4, "1" * 64)}
        index_digest = (14, "2" * 64)
        release = dict(source, id="1", assets=[])
        calls = []

        def asset(name, value):
            return {"name": name, "size": value[0], "hash_value": value[1], "hash_algo": "sha256"}

        def upload(by_id, token, path):
            calls.append(path.name)
            release["assets"].append(asset(path.name, index_digest))

        def mirror():
            sync.mirror_release("base", "token", source, expected, Path("."), index_digest)

        with patch.object(sync, "api", side_effect=lambda method, *a: release if method == "GET" else self.fail(method)), \
                patch.object(sync, "upload", side_effect=upload):
            with self.assertRaisesRegex(ValueError, "缺少原始附件"):
                mirror()
            release["assets"] = [asset(package, (4, "0" * 64))]
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                mirror()
            self.assertEqual(calls, [])
            release["assets"] = [asset(package, expected[package])]
            mirror()
            mirror()
            self.assertEqual(calls, [sync.INDEX_NAME])
            release["assets"][-1]["hash_value"] = "0" * 64
            with patch.object(sync, "download_asset", return_value=io.BytesIO(b"x" * index_digest[0])), \
                    self.assertRaisesRegex(ValueError, "登记的摘要"):
                mirror()
            self.assertEqual(calls, [sync.INDEX_NAME])

    def test_read_only_stops_all_writes_before_opening_connection(self):
        """只读回归验证走生产 API 入口，连申请上传地址的请求也不能发出。"""
        with patch.dict(sync.os.environ, {"CNB_VERIFY_ONLY": "true"}), patch.object(sync.DIRECT, "open") as open_:
            for method in ("POST", "PATCH", "PUT", "DELETE"):
                with self.subTest(method=method), self.assertRaisesRegex(ValueError, "只读"):
                    sync.api(method, "https://api.cnb.cool/team/dist/-/releases", "test")
            open_.assert_not_called()

    def test_old_first_release_stays_published_without_latest(self):
        """CNB 还没有 Latest 时补旧版，校验发布状态和空指针均正确。"""
        draft = dict(source_release("v1.0"), id="42", draft=True, is_latest=False)
        public = dict(draft, draft=False)
        not_found = sync.HTTPError("latest", 404, "Not Found", {}, None)
        with patch.object(sync, "github_latest_tag", return_value="v2.0"), \
                patch.object(sync, "api", side_effect=[not_found, None, public, not_found]) as api:
            sync.publish_verified_release("base", "token", "owner/repo", draft)
        self.assertEqual([call.args[0] for call in api.call_args_list], ["GET", "PATCH", "GET", "GET"])
        api.assert_any_call("PATCH", "base/42", "token", {"draft": False, "make_latest": "false"}, expect_json=False)

    def test_detects_server_selecting_historical_tag_or_moving_latest(self):
        """即使 PATCH 返回成功，也必须确认 CNB 仍指向原版本。"""
        draft = dict(source_release("v1.0"), id="42", draft=True, is_latest=False)
        for marked_latest, resulting_pointer in ((True, "v1.0"), (False, "v3.0")):
            with self.subTest(resulting_pointer=resulting_pointer), \
                    patch.object(sync, "github_latest_tag", return_value="v2.0"), \
                    patch.object(sync, "cnb_latest_tag", side_effect=["v2.0", resulting_pointer]), \
                    patch.object(sync, "api", side_effect=[None, dict(draft, draft=False, is_latest=marked_latest)]):
                with self.assertRaisesRegex(ValueError, "Latest"):
                    sync.publish_verified_release("base", "token", "owner/repo", draft)

    def test_historical_rerun_preserves_currently_served_cnb_latest(self):
        """GitHub 发布了新版而 CNB 仍供应旧版时，重跑旧版应保留可用入口。"""
        release = dict(source_release("v1.0"), id="42", is_latest=True)
        with patch.object(sync, "github_latest_tag", return_value="v2.0"), \
                patch.object(sync, "api", return_value=release) as api:
            sync.publish_verified_release("base", "token", "owner/repo", release)
        self.assertTrue(all(call.args[0] == "GET" for call in api.call_args_list))

    def test_detects_external_github_latest_change_during_promotion(self):
        """仓库外部的人工切换可能与 CNB 操作交错，作业应报告新的同步目标。"""
        release = dict(source_release("v2.0"), id="42", is_latest=False)
        with patch.object(sync, "github_latest_tag", side_effect=["v2.0", "v3.0"]), \
                patch.object(sync, "cnb_latest_tag", side_effect=["v1.0", "v2.0"]), \
                patch.object(sync, "api", side_effect=[None, dict(release, is_latest=True)]) as api:
            with self.assertRaisesRegex(ValueError, "v3.0"):
                sync.publish_verified_release("base", "token", "owner/repo", release)
        api.assert_any_call("PATCH", "base/42", "token", {"make_latest": "true"}, expect_json=False)


class TestCNBV2Assets(TestCase):
    def test_optional_v2_manifest_and_delta_must_match_assets(self):
        tag = "v4.5.5"
        base = "KaraokeStudio-windows"
        full_name = f"{base}.zip"
        delta_name = f"{base}-delta-v4.5.4-to-v4.5.5.zip"
        manifest_name = f"{base}-v2.json"
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / full_name).write_bytes(b"full")
            (root / delta_name).write_bytes(b"delta")
            manifest = {
                "schema": 2, "platform": "windows-x64", "version": "4.5.5", "tag": tag,
                "files": {"Lin-K Lyrics.exe": {"sha256": "1" * 64, "size": 1}},
                "full": {"asset": full_name, "sha256": hashlib.sha256(b"full").hexdigest(),
                         "size": 4},
                "chain": [
                    {"version": "4.5.4", "tag": "v4.5.4", "delta": None},
                    {"version": "4.5.5", "tag": tag, "delta": {
                        "asset": delta_name, "sha256": hashlib.sha256(b"delta").hexdigest(),
                        "size": 5, "from_version": "4.5.4"}},
                ],
                "delta": {"asset": delta_name, "sha256": hashlib.sha256(b"delta").hexdigest(),
                          "size": 5, "from_version": "4.5.4"},
            }
            (root / manifest_name).write_text(json.dumps(manifest), encoding="utf-8")
            (root / (manifest_name + ".sig")).write_text("sig", encoding="ascii")
            expected = {
                full_name: (4, hashlib.sha256(b"full").hexdigest()),
                delta_name: (5, hashlib.sha256(b"delta").hexdigest()),
                manifest_name: ((root / manifest_name).stat().st_size,
                                hashlib.sha256((root / manifest_name).read_bytes()).hexdigest()),
                manifest_name + ".sig": (3, hashlib.sha256(b"sig").hexdigest()),
            }
            sync.verify_v2_assets(root, tag, expected)
            manifest["delta"]["size"] = 6
            (root / manifest_name).write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "差分包"):
                sync.verify_v2_assets(root, tag, expected)

    def test_earlier_chain_deltas_live_in_their_own_releases(self):
        """v4.5.6.1 的链带着 4.5.5→4.5.6 那一跳，它的差分包只在 v4.5.6 的附件里。"""
        tag = "v4.5.6.1"
        base = "KaraokeStudio-windows"
        full_name = f"{base}.zip"
        old_delta = f"{base}-delta-v4.5.5-to-v4.5.6.zip"
        new_delta = f"{base}-delta-v4.5.6-to-v4.5.6.1.zip"
        manifest_name = f"{base}-v2.json"

        def ref(name, data, from_version):
            return {"asset": name, "sha256": hashlib.sha256(data).hexdigest(),
                    "size": len(data), "from_version": from_version}

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / full_name).write_bytes(b"full")
            (root / new_delta).write_bytes(b"delta")
            manifest = {
                "schema": 2, "platform": "windows-x64", "version": "4.5.6.1", "tag": tag,
                "files": {"Lin-K Lyrics.exe": {"sha256": "1" * 64, "size": 1}},
                "full": {"asset": full_name, "sha256": hashlib.sha256(b"full").hexdigest(),
                         "size": 4},
                "chain": [
                    {"version": "4.5.5", "tag": "v4.5.5", "delta": None},
                    {"version": "4.5.6", "tag": "v4.5.6",
                     "delta": ref(old_delta, b"older delta", "4.5.5")},
                    {"version": "4.5.6.1", "tag": tag, "delta": ref(new_delta, b"delta", "4.5.6")},
                ],
                "delta": ref(new_delta, b"delta", "4.5.6"),
            }
            (root / manifest_name).write_text(json.dumps(manifest), encoding="utf-8")
            (root / (manifest_name + ".sig")).write_text("sig", encoding="ascii")
            expected = {
                full_name: (4, hashlib.sha256(b"full").hexdigest()),
                new_delta: (5, hashlib.sha256(b"delta").hexdigest()),
                manifest_name: (0, ""),
                manifest_name + ".sig": (3, hashlib.sha256(b"sig").hexdigest()),
            }
            sync.verify_v2_assets(root, tag, expected)

            manifest["chain"][1]["delta"]["sha256"] = "not-a-digest"
            (root / manifest_name).write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "v4.5.6"):
                sync.verify_v2_assets(root, tag, expected)

            manifest["chain"][1]["delta"] = ref(old_delta, b"older delta", "4.5.5")
            manifest["chain"][2]["delta"]["size"] = 6
            (root / manifest_name).write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "差分包"):
                sync.verify_v2_assets(root, tag, expected)

    def test_chain_limit_matches_the_client_manifest(self):
        # CNB 作业只有标准库、不检出子模块，导入 krok_helper 会失败：读源码里的常量。
        source = (Path(__file__).resolve().parents[1] / "krok_helper" / "updater_v2"
                  / "manifest.py").read_text(encoding="utf-8")
        match = re.search(r"(?m)^MAX_CHAIN_VERSIONS = (\d+)$", source)
        self.assertIsNotNone(match)
        self.assertEqual(sync.MAX_CHAIN_VERSIONS, int(match.group(1)))

    def test_old_release_without_v2_assets_is_skipped(self):
        with TemporaryDirectory() as tmp:
            sync.verify_v2_assets(Path(tmp), "v4.4.0", {"KaraokeStudio-windows.zip": (1, "0" * 64)})


class TestCNBRequiredAssets(TestCase):
    def test_updater_bootstrap_is_required_after_4_5_6(self):
        """引导资产从 4.5.6 之后成为必需，历史 tag 不受影响。"""
        assert sync.BOOTSTRAP_MANIFEST_NAME not in sync.required_assets("v4.5.6")
        assert sync.UPDATER_PART_ASSET not in sync.required_assets("v4.5.6")
        for tag in ("v4.5.6.1", "v4.5.7", "v4.6.0"):
            required = sync.required_assets(tag)
            assert sync.BOOTSTRAP_MANIFEST_NAME in required
            assert sync.UPDATER_PART_ASSET in required
        # 既有门槛不受影响：Linux zip 的旁车仍按原规则要求。
        assert "KaraokeStudio-linux.zip.sha256" in sync.required_assets("v4.5.1")


    def test_linux_arm64_assets_are_required_from_4_6_0(self):
        before = sync.required_assets("v4.5.7")
        current = sync.required_assets("v4.6.0")
        for name in (
            "KaraokeStudio-linux-arm64.zip",
            "KaraokeStudio-linux-arm64.zip.sha256",
            "KaraokeStudio-linux-arm64.tar.xz",
            "KaraokeStudio-linux-arm64.tar.xz.sha256",
        ):
            assert name not in before
            assert name in current

class TestCNBUpdaterBootstrap(TestCase):
    def _assets(self, root: Path, entries: dict[str, bytes] | None = None) -> tuple[Path, dict]:
        part = root / sync.UPDATER_PART_ASSET
        with zipfile.ZipFile(part, "w") as archive:
            for name, data in (entries or {"Updater.exe": b"new-updater"}).items():
                archive.writestr(name, data)
        manifest = {
            "schema": sync.BOOTSTRAP_MANIFEST_SCHEMA,
            "version": "4.5.7",
            "parts": {"app": {
                "asset": sync.UPDATER_PART_ASSET,
                "sha256": sync.content_hash_of_zip(part),
                "size": part.stat().st_size,
                "targets": ["Updater.exe"],
            }},
        }
        path = root / sync.BOOTSTRAP_MANIFEST_NAME
        path.write_text(json.dumps(manifest), encoding="utf-8")
        expected = {
            sync.UPDATER_PART_ASSET: (part.stat().st_size, "0" * 64),
            sync.BOOTSTRAP_MANIFEST_NAME: (path.stat().st_size, "0" * 64),
        }
        return path, expected

    def test_updater_bootstrap_manifest_is_validated_as_updater_only(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path, expected = self._assets(root)
            sync.verify_update_files(root, "v4.5.7", expected)

            manifest = json.loads(path.read_text(encoding="utf-8"))
            manifest["parts"]["app"]["targets"] = ["Updater.exe", "icudtl.dat"]
            path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "targets"):
                sync.verify_update_files(root, "v4.5.7", expected)

    def test_updater_bootstrap_rejects_extra_zip_payload(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path, expected = self._assets(root, {"Updater.exe": b"new-updater", "extra.dll": b"nope"})
            manifest = json.loads(path.read_text(encoding="utf-8"))
            manifest["parts"]["app"]["size"] = (root / sync.UPDATER_PART_ASSET).stat().st_size
            path.write_text(json.dumps(manifest), encoding="utf-8")
            expected[sync.UPDATER_PART_ASSET] = ((root / sync.UPDATER_PART_ASSET).stat().st_size, "0" * 64)
            with self.assertRaisesRegex(ValueError, "只含"):
                sync.verify_update_files(root, "v4.5.7", expected)

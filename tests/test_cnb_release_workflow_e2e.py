"""离线贯通 GitHub 附件下载、CNB 上传确认、摘要校验、发布及重跑。"""

import hashlib
import io
import json
import os
import zipfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlsplit

from scripts import sync_cnb_draft as sync


TAG = "v4.5.2.2"
OTHER = "v4.6.0"
PACKAGE = "KaraokeStudio-windows.zip"
MANIFEST = "KaraokeStudio-windows.json"
BASE = "/team/dist/-/releases"
PUBLIC_TAG = f"https://cnb.cool{BASE}/download/{TAG}/{sync.INDEX_NAME}"
PUBLIC_LATEST = f"https://cnb.cool{BASE}/latest/download/{sync.INDEX_NAME}"


def github_files():
    """构造可由生产代码解压核验的完整三端附件，刻意省略可选的 Sparkle 附件。"""
    files = {"KaraokeStudio-macos.zip": b"macOS", "KaraokeStudio-linux.zip": b"Linux ZIP",
             "KaraokeStudio-linux.tar.xz": b"Linux tar.xz"}
    manifest = {"version": TAG[1:], "schema": 1, "parts": {}}
    for part, entry in (("app", "Lin-K Lyrics.exe"), ("runtime", "_internal/runtime.dll"),
                        ("full", "Lin-K Lyrics/Lin-K Lyrics.exe")):
        package = PACKAGE if part == "full" else f"KaraokeStudio-windows-{part}.zip"
        content = part.encode()
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(entry, content)
        files[package] = buffer.getvalue()
        line = f"{entry}:{hashlib.sha256(content).hexdigest()}"
        payload = {"asset": package, "size": len(files[package]),
                   "sha256": hashlib.sha256(line.encode()).hexdigest()}
        if part == "full":
            manifest[part] = payload
        else:
            manifest["parts"][part] = dict(payload, targets=[entry.split("/")[0]])
    for name, data in list(files.items()):
        if name != "KaraokeStudio-macos.zip":
            files[name + ".sha256"] = f"{hashlib.sha256(data).hexdigest()}  {name}\n".encode()
    files[MANIFEST] = json.dumps(manifest).encode()
    return files


class TestReleaseWorkflow(TestCase):
    def setUp(self):
        """只替换外部命令及 HTTP 传输，实际执行入口、校验和发布分支。"""
        self.github_latest = TAG
        self.github_flags = {}
        self.github_history = []
        self.source_files = github_files()
        self.download_bytes = None
        self.cnb_latest = OTHER
        self.release = None
        self.files = {}
        self.published = []
        self.corrupt = None
        self.corrupt_public_url = None
        self.interrupt_index_upload = False
        self.latest_after_upload = None
        env = {"RELEASE_TAG": TAG, "GITHUB_REPOSITORY": "test/source",
               "CNB_RELEASE_REPO": "team/dist", "CNB_RELEASE_TOKEN": "test-token"}
        for boundary in (
            patch.dict(os.environ, env, clear=True),
            patch.object(sync.subprocess, "check_output", side_effect=self.github_api),
            patch.object(sync.subprocess, "run", side_effect=self.github_download),
            patch.object(sync.DIRECT, "open", side_effect=self.cnb_request),
            patch.object(sync, "urlopen", side_effect=self.public_download),
            patch.object(sync.time, "sleep"),
        ):
            boundary.start()
            self.addCleanup(boundary.stop)

    def github_api(self, args):
        """模拟 gh api 的版本记录、分页历史和实时 Latest 查询。"""
        self.assertEqual(args[:2], ["gh", "api"])
        if "repos/test/source/releases/latest" in args:
            return json.dumps({"tag_name": self.github_latest, "draft": False, "prerelease": False}).encode()
        if "--paginate" in args:
            return b"\n".join(json.dumps(entry).encode() for entry in self.github_history)
        self.assertIn(f"repos/test/source/releases/tags/{TAG}", args)
        assets = [{"name": name, "size": len(data), "digest": "sha256:" + hashlib.sha256(data).hexdigest()}
                  for name, data in self.source_files.items()]
        return json.dumps({"tag_name": TAG, "name": TAG, "body": "测试发布", "html_url": "https://example.test",
                           "published_at": "2026-01-01T00:00:00Z", "draft": False,
                           "prerelease": False, "assets": assets, **self.github_flags}).encode()

    def github_download(self, args, check):
        """按实际 CLI 传入的目录写入可校验的二进制内容。"""
        self.assertTrue(check)
        self.assertEqual(args[:4], ["gh", "release", "download", TAG])
        for name, data in self.source_files.items():
            if name == PACKAGE and self.download_bytes is not None:
                data = self.download_bytes
            (Path(args[args.index("--dir") + 1]) / name).write_bytes(data)

    def cnb_request(self, req, **kwargs):
        """模拟 CNB API 与签名上传地址，依据实际请求数据生成附件摘要。"""
        url = urlsplit(req.full_url)
        method = req.get_method()
        if url.netloc == "storage.example.test":
            self.assertEqual(method, "PUT")
            self.assertIsNone(req.get_header("Authorization"))
            self.files[url.path.lstrip("/")] = req.data.read()
            return io.BytesIO()
        self.assertEqual(url.netloc, "api.cnb.cool")
        self.assertEqual(req.get_header("Authorization"), "Bearer test-token")
        path = url.path.removeprefix(BASE)
        body = json.loads(req.data) if req.data else {}
        if method == "GET" and path == "/latest":
            result = {"id": "42" if self.cnb_latest == TAG else "17", "draft": False,
                      "prerelease": False, "tag_name": self.cnb_latest, "is_latest": True}
        elif method == "GET" and path == f"/download/{TAG}/{sync.INDEX_NAME}":
            return io.BytesIO(self.files[sync.INDEX_NAME])
        elif method == "GET" and path in ("/42", f"/tags/{TAG}"):
            if self.release is None:
                raise HTTPError(req.full_url, 404, "Not Found", {}, None)
            result = dict(self.release, is_latest=self.cnb_latest == TAG)
        elif method == "POST" and not path:
            self.assertTrue(body["draft"])
            self.assertEqual(body["make_latest"], "false")
            self.release = dict(body, id="42", prerelease=False, assets=[])
            result = self.release
        elif method == "POST" and path == "/42/asset-upload-url":
            name = body["asset_name"]
            if name == sync.INDEX_NAME and self.interrupt_index_upload:
                raise HTTPError(req.full_url, 503, "Temporary failure", {}, None)
            self.assertNotIn(name, self.files, "重跑不应覆盖既有附件")
            self.assertFalse(body["overwrite"])
            result = {"upload_url": f"https://storage.example.test/{name}",
                      "verify_url": f"{BASE}/42/verify/{name}"}
        elif method == "POST" and path.startswith("/42/verify/"):
            name = path.rsplit("/", 1)[1]
            data = self.files[name]
            digest = "0" * 64 if name == self.corrupt else hashlib.sha256(data).hexdigest()
            self.release["assets"].append({"name": name, "size": len(data), "hash_algo": "sha256",
                                           "hash_value": digest})
            if name == sync.INDEX_NAME and self.latest_after_upload:
                self.github_latest = self.latest_after_upload
            return io.BytesIO()
        elif method == "PATCH" and path == "/42":
            self.published.append(body)
            self.release.update(body)
            if body["make_latest"] == "true":
                self.cnb_latest = TAG
            return io.BytesIO()
        else:
            self.fail(f"意外的 CNB 请求 {method} {path}")
        return io.BytesIO(json.dumps(result).encode())

    def public_download(self, url, **kwargs):
        """仅接收无凭据的公开 URL，并返回模拟对象存储中实际上传的索引字节。"""
        self.assertIn(url, (PUBLIC_TAG, PUBLIC_LATEST))
        self.assertFalse(self.release["draft"])
        data = self.files[sync.INDEX_NAME]
        if url == self.corrupt_public_url:
            data = b"X" + data[1:]
        return io.BytesIO(data)

    def test_verified_release_becomes_latest_and_retries_reuse_files(self):
        """从零建草稿、存入真实索引；重复运行沿用附件与已发布状态。"""
        sync.main()
        self.assertFalse(self.release["draft"])
        self.assertEqual(self.cnb_latest, TAG)
        self.assertEqual(self.files[PACKAGE], self.source_files[PACKAGE])
        self.assertEqual([call.args[0] for call in sync.urlopen.call_args_list], [PUBLIC_TAG, PUBLIC_LATEST])
        index = json.loads(self.files[sync.INDEX_NAME])
        self.assertEqual(index["tag_name"], TAG)
        full = next(item for item in index["assets"] if item["name"] == PACKAGE)
        self.assertEqual(full["digest"], "sha256:" + hashlib.sha256(self.source_files[PACKAGE]).hexdigest())
        sync.main()
        with patch.dict(os.environ, CNB_VERIFY_ONLY="true"):
            sync.main()
        self.assertEqual(len(self.published), 1)

    def test_edited_release_notes_preserve_published_files_and_latest(self):
        """当前和较早版本的说明可同时修订；普通和只读重跑均只读回原快照。"""
        self.github_history.append({
            "tag_name": "v4.5.2.1", "name": None, "body": "最初的说明",
            "html_url": "https://github.com/test/source/releases/tag/v4.5.2.1",
            "published_at": "2025-12-20T00:00:00Z", "draft": False, "prerelease": False,
        })
        sync.main()
        original_files = self.files.copy()
        self.github_flags.update(name="修订标题", body="本版说明已经补充")
        self.github_history[0].update(name="补充旧标题", body="更正旧版说明")
        for latest in (TAG, OTHER):
            self.github_latest = self.cnb_latest = latest
            for mode in ("false", "true"):
                with self.subTest(latest=latest, mode=mode), patch.dict(os.environ, CNB_VERIFY_ONLY=mode):
                    sync.DIRECT.open.reset_mock()
                    sync.urlopen.reset_mock()
                    sync.main()
                    public = [PUBLIC_TAG, PUBLIC_LATEST] if latest == TAG else [PUBLIC_TAG]
                    self.assertEqual([call.args[0] for call in sync.urlopen.call_args_list], public)
                    self.assertTrue(all(call.args[0].get_method() == "GET" for call in sync.DIRECT.open.call_args_list))
                    self.assertEqual(self.files, original_files)
                    self.assertEqual(self.cnb_latest, latest)

    def test_edited_notes_cannot_hide_corrupt_index_or_download_information(self):
        """即使 CNB 登记了新的摘要，改动链接、文件属性或版本身份也不能切换 Latest。"""
        self.github_latest = OTHER
        sync.main()
        index_asset = next(item for item in self.release["assets"] if item["name"] == sync.INDEX_NAME)
        original = self.files[sync.INDEX_NAME]
        self.github_flags["body"] = "修订后的正文"
        self.github_latest = TAG
        for section, field, value in (
            ("assets", "browser_download_url", PUBLIC_LATEST), ("assets", "digest", "sha256:" + "0" * 64),
            ("assets", "size", True), ("assets", "name", PACKAGE), ("root", "tag_name", OTHER),
            ("root", "body", "与本版历史记录不一致"), ("root", "html_url", "https://example.test"),
            ("recent_releases", "published_at", "2099-01-01"), ("recent_releases", "body", {"fake": 1}),
        ):
            with self.subTest(section=section, field=field):
                snapshot = json.loads(original)
                target = snapshot if section == "root" else snapshot[section][0]
                target[field] = value
                data = self.files[sync.INDEX_NAME] = sync.encode_index(snapshot)
                index_asset.update(size=len(data), hash_value=hashlib.sha256(data).hexdigest())
                sync.DIRECT.open.reset_mock()
                with self.assertRaisesRegex(ValueError, "已发布索引"):
                    sync.main()
                self.assertTrue(all(call.args[0].get_method() == "GET" for call in sync.DIRECT.open.call_args_list))
                self.assertEqual(self.cnb_latest, OTHER)
        # 登记的摘要与真实快照不符时，同样应在重新判定 Latest 之前停止。
        self.files[sync.INDEX_NAME] = original
        index_asset.update(size=len(original), hash_value="0" * 64)
        with self.assertRaisesRegex(ValueError, "登记的摘要"):
            sync.main()
        self.assertEqual(self.cnb_latest, OTHER)

    def test_edited_notes_on_legacy_index_check_registered_digest(self):
        """旧存储登记的 MD5 也要与实际读取的索引字节匹配。"""
        sync.main()
        original = self.files[sync.INDEX_NAME]
        asset = next(item for item in self.release["assets"] if item["name"] == sync.INDEX_NAME)
        asset.update(hash_algo="md5", hash_value=hashlib.md5(original).hexdigest())
        self.github_flags["body"] = "较长的新正文，用于覆盖已发布索引大小变化"
        with patch.dict(os.environ, CNB_VERIFY_ONLY="true"):
            sync.main()
            asset["hash_value"] = "0" * 32
            with self.assertRaisesRegex(ValueError, "登记的摘要"):
                sync.main()
        self.assertEqual(self.files[sync.INDEX_NAME], original)

    def test_draft_index_still_requires_current_github_notes(self):
        """宽容说明变动仅适用于已经公开的快照，草稿仍须与本次源数据一致。"""
        self.github_latest = OTHER
        sync.main()
        self.release["draft"] = True
        self.github_flags["body"] = "待发布的新版说明"
        with self.assertRaisesRegex(ValueError, "大小不符|SHA-256"):
            sync.main()
        self.assertTrue(self.release["draft"])
        self.assertEqual(self.cnb_latest, OTHER)

    def test_invalid_github_source_stops_before_cnb(self):
        """草稿、预发布以及同大小但内容损坏的源包都必须在访问 CNB 前被拒绝。"""
        for flag in ("draft", "prerelease"):
            with self.subTest(flag=flag):
                self.github_flags = {flag: True}
                with self.assertRaisesRegex(ValueError, "正式版"):
                    sync.main()
                sync.DIRECT.open.assert_not_called()
        self.github_flags = {}
        self.download_bytes = b"X" + self.source_files[PACKAGE][1:]
        with self.assertRaisesRegex(ValueError, "完整性校验"):
            sync.main()
        sync.DIRECT.open.assert_not_called()

    def test_missing_mandatory_asset_stops_before_cnb(self):
        """GitHub 即使成功发布了其余附件，少任一必需件都不能推到 CNB。"""
        for name in list(self.source_files):
            with self.subTest(name=name), patch.dict(self.source_files):
                del self.source_files[name]
                with self.assertRaisesRegex(ValueError, "缺少必需附件"):
                    sync.main()
                sync.DIRECT.open.assert_not_called()

    def test_inconsistent_package_metadata_stops_before_cnb(self):
        """即使 GitHub 原文件摘要全部正确，也拒绝错误旁车和错配清单。"""
        for group, field, value in [
            ("manifest", "version", "4.5.2.1"), ("manifest", "schema", True),
            ("app", "asset", PACKAGE), ("app", "size", 1), ("runtime", "targets", []),
            ("app", "targets", ["../Lin-K Lyrics.exe"]), ("app", "targets", ["C:/Lin-K Lyrics.exe"]),
            ("app", "targets", ["missing.exe"]), ("app", "targets", ["Lin-K Lyrics.exe", "missing.exe"]),
            ("runtime", "sha256", "0" * 64), ("full", "sha256", "0" * 64),
        ]:
            with self.subTest(group=group, field=field), patch.dict(self.source_files):
                manifest = json.loads(self.source_files[MANIFEST])
                target = manifest if group == "manifest" else (
                    manifest["full"] if group == "full" else manifest["parts"][group])
                target[field] = value
                self.source_files[MANIFEST] = json.dumps(manifest).encode()
                with self.assertRaises(ValueError):
                    sync.main()
                sync.DIRECT.open.assert_not_called()
        self.source_files[PACKAGE + ".sha256"] = f"{'0' * 64}  {PACKAGE}\n".encode()
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            sync.main()
        sync.DIRECT.open.assert_not_called()

    def test_overlapping_windows_targets_stop_before_cnb(self):
        """两个分包不能认领同一个 Windows 路径或认领对方目录下的文件。"""
        for target in ("lin-k lyrics.exe", "Lin-K Lyrics.exe/duplicate"):
            with self.subTest(target=target), patch.dict(self.source_files):
                manifest = json.loads(self.source_files[MANIFEST])
                manifest["parts"]["runtime"]["targets"] = [target]
                self.source_files[MANIFEST] = json.dumps(manifest).encode()
                with self.assertRaisesRegex(ValueError, "路径重叠"):
                    sync.main()
                sync.DIRECT.open.assert_not_called()

    def test_historical_platform_assets_follow_release_history(self):
        """历史版本只要求当时提供的平台和包格式；v2/all-in-one 资产另行要求。"""
        windows = {PACKAGE, PACKAGE + ".sha256"}
        macos = {"KaraokeStudio-macos.zip"}
        linux_zip = {"KaraokeStudio-linux.zip", "KaraokeStudio-linux.zip.sha256"}
        linux_tar = {"KaraokeStudio-linux.tar.xz", "KaraokeStudio-linux.tar.xz.sha256"}
        self.assertEqual(sync.required_assets("v3.0.2"), windows)
        self.assertEqual(sync.required_assets("v3.0.2.1"), windows | macos)
        self.assertEqual(sync.required_assets("v4.0.0"), windows | macos)
        self.assertEqual(sync.required_assets("v4.5.0"), windows | macos | linux_zip)
        self.assertEqual(sync.required_assets("v4.5.1"), windows | macos | linux_zip | linux_tar)

    def test_verify_only_missing_release_sends_only_get(self):
        """只读模式首次查询返回 404 时，在发出创建草稿的请求前退出。"""
        with patch.dict(os.environ, CNB_VERIFY_ONLY="true"), self.assertRaisesRegex(ValueError, "只读"):
            sync.main()
        methods = [call.args[0].get_method() for call in sync.DIRECT.open.call_args_list]
        self.assertEqual(methods, ["GET"])
        self.assertIsNone(self.release)
        self.assertEqual(self.files, {})
        self.assertEqual(self.cnb_latest, OTHER)

    def test_github_latest_changes_during_upload_then_old_release_is_retried(self):
        """GitHub 在传包期间改指新版，即使随后人工重跑，旧版仍不能改动 Latest。"""
        self.latest_after_upload = OTHER
        sync.main()
        self.assertFalse(self.release["draft"])
        self.assertEqual(self.published[0]["make_latest"], "false")
        sync.main()
        self.assertEqual([call.args[0] for call in sync.urlopen.call_args_list], [PUBLIC_TAG, PUBLIC_TAG])
        self.assertEqual(self.cnb_latest, OTHER)
        self.assertEqual(len(self.published), 1)

    def test_corrupt_package_or_index_never_publishes(self):
        """任一已确认附件的摘要不匹配，CNB 草稿和原 Latest 均应保留。"""
        for name in (PACKAGE, sync.INDEX_NAME):
            with self.subTest(name=name):
                self.release = None
                self.files.clear()
                self.corrupt = name
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    sync.main()
                self.assertTrue(self.release["draft"])
                self.assertEqual(self.published, [])
                self.assertEqual(self.cnb_latest, OTHER)

    def test_retry_after_interrupted_index_upload(self):
        """安装包已核对、索引尚未获得上传地址时中断，重跑只补缺失项。"""
        self.interrupt_index_upload = True
        with self.assertRaises(HTTPError):
            sync.main()
        self.assertEqual(set(self.files), set(self.source_files))
        self.assertTrue(self.release["draft"])
        self.assertEqual(self.cnb_latest, OTHER)
        self.interrupt_index_upload = False
        sync.main()
        self.assertEqual(set(self.files), set(self.source_files) | {sync.INDEX_NAME})
        self.assertEqual(self.cnb_latest, TAG)
        self.assertFalse(self.release["draft"])

    def test_stale_public_latest_fails_then_read_only_retry_succeeds(self):
        """CDN 返回同大小的旧索引时验收失败；更新可见后只读重跑可以通过。"""
        self.corrupt_public_url = PUBLIC_LATEST
        with self.assertRaisesRegex(ValueError, "匿名索引校验失败"):
            sync.main()
        self.assertEqual([call.args[0] for call in sync.urlopen.call_args_list],
                         [PUBLIC_TAG, PUBLIC_LATEST, PUBLIC_LATEST, PUBLIC_LATEST])
        self.corrupt_public_url = None
        with patch.dict(os.environ, CNB_VERIFY_ONLY="true"):
            sync.main()
        self.assertEqual(len(self.published), 1)

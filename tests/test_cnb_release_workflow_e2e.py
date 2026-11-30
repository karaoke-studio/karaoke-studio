"""离线贯通 GitHub 附件下载、CNB 上传确认、摘要校验、发布及重跑。"""

import hashlib
import io
import json
import os
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlsplit

from scripts import sync_cnb_draft as sync


TAG = "v1.2.3"
OTHER = "v2.0.0"
PACKAGE = "KaraokeStudio-windows.zip"
DATA = b"test release package"
BASE = "/team/dist/-/releases"
PUBLIC_TAG = f"https://cnb.cool{BASE}/download/{TAG}/{sync.INDEX_NAME}"
PUBLIC_LATEST = f"https://cnb.cool{BASE}/latest/download/{sync.INDEX_NAME}"


class TestReleaseWorkflow(TestCase):
    def setUp(self):
        """只替换外部命令及 HTTP 传输，实际执行入口、校验和发布分支。"""
        self.github_latest = TAG
        self.github_flags = {}
        self.download_bytes = DATA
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
            return b""
        self.assertIn(f"repos/test/source/releases/tags/{TAG}", args)
        asset = {"name": PACKAGE, "size": len(DATA), "digest": "sha256:" + hashlib.sha256(DATA).hexdigest()}
        return json.dumps({"tag_name": TAG, "name": TAG, "body": "测试发布", "html_url": "https://example.test",
                           "published_at": "2026-01-01T00:00:00Z", "draft": False,
                           "prerelease": False, "assets": [asset], **self.github_flags}).encode()

    def github_download(self, args, check):
        """按实际 CLI 传入的目录写入可校验的二进制内容。"""
        self.assertTrue(check)
        self.assertEqual(args[:4], ["gh", "release", "download", TAG])
        (Path(args[args.index("--dir") + 1]) / PACKAGE).write_bytes(self.download_bytes)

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
        self.assertEqual(self.files[PACKAGE], DATA)
        self.assertEqual([call.args[0] for call in sync.urlopen.call_args_list], [PUBLIC_TAG, PUBLIC_LATEST])
        index = json.loads(self.files[sync.INDEX_NAME])
        self.assertEqual(index["tag_name"], TAG)
        self.assertEqual(index["assets"][0]["digest"], "sha256:" + hashlib.sha256(DATA).hexdigest())
        sync.main()
        with patch.dict(os.environ, CNB_VERIFY_ONLY="true"):
            sync.main()
        self.assertEqual(len(self.published), 1)

    def test_invalid_github_source_stops_before_cnb(self):
        """草稿、预发布以及同大小但内容损坏的源包都必须在访问 CNB 前被拒绝。"""
        for flag in ("draft", "prerelease"):
            with self.subTest(flag=flag):
                self.github_flags = {flag: True}
                with self.assertRaisesRegex(ValueError, "正式版"):
                    sync.main()
                sync.DIRECT.open.assert_not_called()
        self.github_flags = {}
        self.download_bytes = b"X" + DATA[1:]
        with self.assertRaisesRegex(ValueError, "完整性校验"):
            sync.main()
        sync.DIRECT.open.assert_not_called()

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
        self.assertEqual(set(self.files), {PACKAGE})
        self.assertTrue(self.release["draft"])
        self.assertEqual(self.cnb_latest, OTHER)
        self.interrupt_index_upload = False
        sync.main()
        self.assertEqual(set(self.files), {PACKAGE, sync.INDEX_NAME})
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

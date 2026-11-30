"""CNB 版本发现索引与幂等补传回归用例。"""

import hashlib
import json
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
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                mirror()
            self.assertEqual(calls, [sync.INDEX_NAME])

"""把已发布的 GitHub 安装包原样复制到 CNB 草稿。仅使用 Python 标准库和 gh。"""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen


class NoRedirect(HTTPRedirectHandler):
    """显式处理跳转，确保对象存储不会收到 CNB 发布凭据。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


DIRECT = build_opener(NoRedirect)
API = "https://api.cnb.cool"


def api(method, url, token, body=None, *, expect_json=True):
    """仅向 CNB 官方 API 发送凭据，确认上传时允许空响应体。"""
    if urlsplit(url).scheme != "https" or urlsplit(url).netloc != "api.cnb.cool":
        raise ValueError("CNB 接口地址不合法")
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    with DIRECT.open(Request(url, data=data, headers=headers, method=method), timeout=90) as res:
        return json.load(res) if expect_json else None


def sha256(stream):
    """流式计算原文件 SHA-256，避免把完整安装包读入内存。"""
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(chunk)
    return digest.hexdigest()


def prepare(repo, tag, directory):
    """先下载并验证全部源文件，再允许创建或修改 CNB 草稿。"""
    raw = subprocess.check_output(["gh", "api", f"repos/{repo}/releases/tags/{tag}"])
    release = json.loads(raw)
    if release["draft"] or release["prerelease"] or release["tag_name"] != tag:
        raise ValueError("仅支持指定标签的 GitHub 正式版")
    expected = {}
    for item in release["assets"]:
        name = item["name"]
        if not re.fullmatch(r"KaraokeStudio-[A-Za-z0-9._-]+", name) or name in expected:
            raise ValueError("GitHub 附件命名异常或重复")
        digest = item.get("digest") or ""
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise ValueError(f"{name} 缺少有效的 GitHub SHA-256")
        expected[name] = (item["size"], digest[7:])
    if not expected:
        raise ValueError("GitHub Release 没有附件")
    subprocess.run(["gh", "release", "download", tag, "--repo", repo, "--dir", str(directory)], check=True)
    if {p.name for p in directory.iterdir()} != set(expected):
        raise ValueError("下载结果与 GitHub Release 附件列表不同")
    for name, (size, digest) in expected.items():
        path = directory / name
        with path.open("rb") as stream:
            if path.stat().st_size != size or sha256(stream) != digest:
                raise ValueError(f"{name} 未通过 GitHub 完整性校验")
    return release, expected


def require_draft(release, tag):
    """拒绝向已公开的版本或其他标签写入。"""
    if release.get("draft") is not True or release.get("tag_name") != tag:
        raise ValueError(f"目标版本 {tag} 并非可写草稿")


def get_draft(base, token, source):
    """复用同标签草稿，仅在查询明确返回 404 时创建。"""
    tag = source["tag_name"]
    try:
        draft = api("GET", f"{base}/tags/{tag}", token)
    except HTTPError as exc:
        if exc.code != 404:
            raise
        draft = api("POST", base, token, {
            "tag_name": tag, "target_commitish": "main", "name": source["name"] or tag,
            "body": source["body"] or "", "draft": True, "make_latest": "false",
        })
    require_draft(draft, tag)
    return draft


def upload(base, token, path):
    """申请上传地址，将原文件直传对象存储，然后确认附件归属。"""
    size = path.stat().st_size
    ticket = api("POST", f"{base}/asset-upload-url", token,
                 {"asset_name": path.name, "size": size, "overwrite": False, "ttl": 0})
    target = ticket["upload_url"]
    if urlsplit(target).scheme != "https":
        raise ValueError("对象存储上传地址必须使用 HTTPS")
    with path.open("rb") as stream:
        req = Request(target, data=stream, method="PUT", headers={
            "Content-Length": str(size), "Content-Type": "application/octet-stream",
        })
        with DIRECT.open(req, timeout=600):
            pass
    api("POST", urljoin(API, ticket["verify_url"]), token, expect_json=False)


def verify_asset(base, tag, token, asset, expected):
    """优先比对 CNB 记录的 SHA-256；其他算法通过授权下载回读验证。"""
    name = asset["name"]
    size, digest = expected
    if asset["size"] != size:
        raise ValueError(f"CNB 附件大小不符：{name}")
    if str(asset.get("hash_algo")).lower().replace("-", "") == "sha256":
        actual = asset["hash_value"].lower()
    else:
        url = f"{base}/download/{tag}/{quote(name)}"
        req = Request(url, headers={"Authorization": f"Bearer {token}"})
        try:
            stream = DIRECT.open(req, timeout=90)
        except HTTPError as exc:
            if exc.code not in (301, 302, 303, 307, 308):
                raise
            target = urljoin(url, exc.headers["Location"])
            if urlsplit(target).scheme != "https":
                raise ValueError("下载跳转地址必须使用 HTTPS")
            stream = urlopen(target, timeout=180)
        with stream:
            actual = sha256(stream)
    if actual != digest:
        raise ValueError(f"CNB 附件 SHA-256 不符：{name}")


def main():
    """从受控配置读取目标，只新增缺失附件，最后复查草稿的实际内容。"""
    tag = os.environ["RELEASE_TAG"]
    repo = os.environ["CNB_RELEASE_REPO"]
    token = os.environ["CNB_RELEASE_TOKEN"]
    if not re.fullmatch(r"v[0-9]+(?:\.[0-9]+)+", tag):
        raise ValueError("请输入形如 v4.5.2.2 的正式版本号")
    if not token or not re.fullmatch(r"[\w-]+(?:/[\w-]+)+", repo, re.ASCII):
        raise ValueError("请检查 CNB_RELEASE_TOKEN 和 CNB_RELEASE_REPO")
    base = f"{API}/{repo}/-/releases"
    with tempfile.TemporaryDirectory() as folder:
        directory = Path(folder)
        source, expected = prepare(os.environ["GITHUB_REPOSITORY"], tag, directory)
        draft = get_draft(base, token, source)
        by_id = f"{base}/{quote(str(draft['id']), safe='')}"
        existing = {item["name"] for item in draft["assets"] or []}
        if existing - expected.keys():
            raise ValueError("已有草稿包含源版本以外的附件")
        for name in sorted(expected.keys() - existing):
            print(f"上传 {name}", flush=True)
            upload(by_id, token, directory / name)
        final = api("GET", by_id, token)
        require_draft(final, tag)
        assets = final["assets"] or []
        if len(assets) != len(expected) or {a["name"] for a in assets} != set(expected):
            raise ValueError("CNB 草稿附件列表与源版本不一致")
        for asset in assets:
            verify_asset(base, tag, token, asset, expected[asset["name"]])
            print(f"校验通过 {asset['name']}", flush=True)
        print(f"{repo} {tag} 草稿已核对，共 {len(assets)} 个附件。")


if __name__ == "__main__":
    # HTTP 错误可能包含签名 URL；日志仅返回状态和操作阶段。
    try:
        main()
    except HTTPError as exc:
        sys.exit(f"HTTP {exc.code}，请求失败：{exc.reason}")
    except URLError:
        sys.exit("网络请求失败，可重新运行以补传并校验草稿")

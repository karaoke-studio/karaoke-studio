"""把已发布的 GitHub 安装包原样复制到 CNB，并生成供客户端匿名读取的版本索引。仅使用 Python 标准库和 gh。"""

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


INDEX_NAME = "update-index.json"
VERSION_TAG = re.compile(r"v[0-9]+(?:\.[0-9]+)+")


def release_notes(release):
    """只保留弹窗渲染更新日志所需的公开信息。"""
    return {
        key: release[key] for key in
        ("tag_name", "name", "body", "html_url", "published_at", "draft", "prerelease")
    }


def write_update_index(github_repo, cnb_repo, source, directory):
    """构建确定性的发行索引。客户端只在查版本时使用 latest，附件绑定明确标签。"""
    tag = source["tag_name"]
    web = f"https://cnb.cool/{cnb_repo}/-/releases"
    index = release_notes(source)
    index["html_url"] = f"{web}/tag/{tag}"
    # 使用 GitHub 对原文件给出的 SHA-256，保留现有客户端识别的 digest 字段。
    index["assets"] = [
        {"name": item["name"], "size": item["size"], "digest": item["digest"],
         "browser_download_url": f"{web}/download/{tag}/{quote(item['name'])}"}
        for item in sorted(source["assets"], key=lambda item: item["name"])
    ]
    # 将范围锚定到该版本的发布时间；以后出现更新的 Release 不会改变该版本的索引。
    metadata = subprocess.check_output([
        "gh", "api", "--paginate", f"repos/{github_repo}/releases?per_page=100",
        "--jq", ".[] | select(.draft == false and .prerelease == false) "
                "| {tag_name,name,body,html_url,published_at,draft,prerelease} | @json",
    ])
    previous = [
        item for item in map(json.loads, metadata.splitlines())
        if VERSION_TAG.fullmatch(item["tag_name"]) and item["tag_name"] != tag
        and item["published_at"] <= source["published_at"]
    ]
    previous.sort(key=lambda item: (item["published_at"], item["tag_name"]), reverse=True)
    index["recent_releases"] = [release_notes(index), *previous[:99]]
    raw = (json.dumps(index, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    (directory / INDEX_NAME).write_bytes(raw)
    return len(raw), hashlib.sha256(raw).hexdigest()


def require_release(release, tag):
    """校验返回记录的标签和状态，避免把附件上传到其他版本。"""
    if not isinstance(release.get("draft"), bool) or release.get("prerelease") or release.get("tag_name") != tag:
        raise ValueError(f"CNB 返回了意外的发布状态或标签：{tag}")


def get_release(base, token, source):
    """复用同标签的已有版本；缺失时只创建草稿，正式发布由维护者决定。"""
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
    require_release(draft, tag)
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


def mirror_release(base, token, source, expected, directory, index_digest):
    """核对全部安装包后才挂上索引；正式版只允许追加缺失的索引文件。"""
    tag = source["tag_name"]
    release = get_release(base, token, source)
    by_id = f"{base}/{quote(str(release['id']), safe='')}"
    existing = {item["name"] for item in release["assets"] or []}
    if existing - expected.keys() - {INDEX_NAME}:
        raise ValueError("CNB 包含源版本以外的附件")
    missing = expected.keys() - existing
    if missing and not release["draft"]:
        raise ValueError("已发布版本缺少原始附件，不能由补索引操作改写")
    for name in sorted(missing):
        print(f"上传 {name}", flush=True)
        upload(by_id, token, directory / name)

    final = api("GET", by_id, token)
    require_release(final, tag)
    assets = {a["name"]: a for a in final["assets"] or []}
    if assets.keys() - {INDEX_NAME} != expected.keys():
        raise ValueError("CNB 附件列表与 GitHub 不一致")
    for name, digest in expected.items():
        verify_asset(base, tag, token, assets[name], digest)
        print(f"校验通过 {name}", flush=True)

    # overwrite=False；已有索引只校验，一旦内容不符即停下而不替换它。
    if INDEX_NAME not in assets:
        upload(by_id, token, directory / INDEX_NAME)
        final = api("GET", by_id, token)
        require_release(final, tag)
        assets = {a["name"]: a for a in final["assets"] or []}
    if assets.keys() != expected.keys() | {INDEX_NAME}:
        raise ValueError("版本索引上传后的 CNB 附件清单不完整")
    verify_asset(base, tag, token, assets[INDEX_NAME], index_digest)
    print(f"{tag} 已核对 {len(expected)} 个源附件和 {INDEX_NAME}。", flush=True)


def main():
    """读取发布任务配置，验证源文件与版本索引后写入分发仓。"""
    tag = os.environ["RELEASE_TAG"]
    repo = os.environ["CNB_RELEASE_REPO"]
    token = os.environ["CNB_RELEASE_TOKEN"]
    if not VERSION_TAG.fullmatch(tag):
        raise ValueError("请输入形如 v4.5.2.2 的正式版本号")
    if not token or not re.fullmatch(r"[\w-]+(?:/[\w-]+)+", repo, re.ASCII):
        raise ValueError("请检查 CNB_RELEASE_TOKEN 和 CNB_RELEASE_REPO")
    base = f"{API}/{repo}/-/releases"
    with tempfile.TemporaryDirectory() as folder:
        directory = Path(folder)
        github_repo = os.environ["GITHUB_REPOSITORY"]
        source, expected = prepare(github_repo, tag, directory)
        index_digest = write_update_index(github_repo, repo, source, directory)
        mirror_release(base, token, source, expected, directory, index_digest)


if __name__ == "__main__":
    # HTTP 错误可能包含签名 URL；日志仅返回状态和操作阶段。
    try:
        main()
    except HTTPError as exc:
        sys.exit(f"HTTP {exc.code}，请求失败：{exc.reason}")
    except URLError:
        sys.exit("网络请求失败，可重新运行以补传并校验草稿")

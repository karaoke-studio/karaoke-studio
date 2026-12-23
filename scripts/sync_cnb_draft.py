"""把已发布的 GitHub 安装包原样复制到 CNB，并生成供客户端匿名读取的版本索引。仅使用 Python 标准库和 gh。"""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import zipfile
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

# 工作流以脚本运行，离线测试以包导入；两处使用打包端同一套 ZIP 内容哈希。
if __package__:
    from .build_parts import (
        ASSET_BASE,
        BOOTSTRAP_MANIFEST_NAME,
        BOOTSTRAP_MANIFEST_SCHEMA,
        MANIFEST_SCHEMA,
        UPDATER_BOOTSTRAP_AFTER,
        UPDATER_PART_ASSET,
        content_hash_of_zip,
    )
else:
    from build_parts import (
        ASSET_BASE,
        BOOTSTRAP_MANIFEST_NAME,
        BOOTSTRAP_MANIFEST_SCHEMA,
        MANIFEST_SCHEMA,
        UPDATER_BOOTSTRAP_AFTER,
        UPDATER_PART_ASSET,
        content_hash_of_zip,
    )


class NoRedirect(HTTPRedirectHandler):
    """显式处理跳转，确保对象存储不会收到 CNB 发布凭据。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


DIRECT = build_opener(NoRedirect)
API = "https://api.cnb.cool"
#: v2 清单 chain 的版本上限，与 ``krok_helper.updater_v2.manifest.MAX_CHAIN_VERSIONS``
#: 一致（测试钉住）。同步作业只装标准库，不导入主程序包。
MAX_CHAIN_VERSIONS = 30


def api(method, url, token, body=None, *, expect_json=True):
    """仅向 CNB 官方 API 发送凭据，确认上传时允许空响应体。"""
    # 在获取上传票据、创建草稿或改变发布状态之前就阻止写请求。
    if method != "GET" and os.environ.get("CNB_VERIFY_ONLY", "false").lower() != "false":
        raise ValueError(f"只读验证需要 {method} 写操作才能继续，未向 CNB 发送该请求")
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


def required_assets(tag):
    """按各平台实际开始发布的标签确定必需资产，历史标签仍可手动补同步。

    All-in-one 发布只要求完整包；若历史 release 仍带 schema-1 manifest，
    ``verify_update_files`` 会继续校验 app/runtime part，缺失时不会强行要求。
    """
    version = tuple(map(int, tag[1:].split(".")))
    required = set()
    if version >= (3, 0, 1):
        required.add(f"{ASSET_BASE}.zip")
        required.add(f"{ASSET_BASE}.zip.sha256")
    if version >= (3, 0, 2, 1):
        required.add("KaraokeStudio-macos.zip")
    if version >= (4, 5, 0):
        required.add("KaraokeStudio-linux.zip")
    if version >= (4, 5, 1):
        required.add("KaraokeStudio-linux.tar.xz")
    if version >= (4, 6, 0):
        required.add("KaraokeStudio-linux-arm64.zip")
        required.add("KaraokeStudio-linux-arm64.tar.xz")
    for name in (
        "KaraokeStudio-linux.zip", "KaraokeStudio-linux.tar.xz",
        "KaraokeStudio-linux-arm64.zip", "KaraokeStudio-linux-arm64.tar.xz",
    ):
        if name in required:
            required.add(f"{name}.sha256")
    if version > UPDATER_BOOTSTRAP_AFTER:
        required.add(BOOTSTRAP_MANIFEST_NAME)
        required.add(UPDATER_PART_ASSET)
    return required


def windows_relative_path(value):
    """更新器会把分包路径拼在安装目录下，仅接受规范的相对路径。"""
    if not isinstance(value, str) or "\\" in value or ":" in value:
        raise ValueError(f"Windows 分包路径无效：{value!r}")
    if any(not segment or segment != segment.rstrip(" .") for segment in value.split("/")):
        raise ValueError(f"Windows 分包路径无效：{value!r}")
    return value.casefold()


def verify_part_targets(path, targets, claimed):
    """核对清单与 ZIP 中的文件；不能让一个分包替换另一个分包拥有的目录。"""
    if not isinstance(targets, list) or not targets:
        raise ValueError(f"{path.name} 缺少有效的 targets")
    declared = set()
    for target in targets:
        name = windows_relative_path(target)
        if any(name == old or name.startswith(old + "/") or old.startswith(name + "/") for old in claimed):
            raise ValueError(f"{path.name} 中的 target 路径重叠：{target}")
        declared.add(name)
        claimed.add(name)

    matched = set()
    with zipfile.ZipFile(path) as archive:
        for entry in archive.infolist():
            name = windows_relative_path(entry.filename.removesuffix("/"))
            if entry.is_dir():
                continue
            # 文件本身或其某级父目录必须对应一个 target；只有这些路径会被更新器搬回安装目录。
            while name not in declared:
                name, slash, _ = name.rpartition("/")
                if not slash:
                    raise ValueError(f"{path.name} 中有未列入 targets 的文件：{entry.filename}")
            matched.add(name)
    if matched != declared:
        raise ValueError(f"{path.name} 的 targets 在 ZIP 中找不到：" + "、".join(sorted(declared - matched)))


def verify_updater_bootstrap(directory, manifest, expected):
    """引导清单：app 分包只含 Updater.exe，大小/内容哈希与附件一致。"""
    parts = manifest.get("parts")
    if not isinstance(parts, dict) or set(parts) != {"app"}:
        raise ValueError("引导清单必须且只能包含 app 分包")
    payload = parts["app"]
    if payload.get("asset") != UPDATER_PART_ASSET or UPDATER_PART_ASSET not in expected:
        raise ValueError("引导清单的 app 分包与附件不符")
    if type(payload.get("size")) is not int or payload["size"] != expected[UPDATER_PART_ASSET][0]:
        raise ValueError("引导清单的 app 分包大小与附件不符")
    targets = payload.get("targets")
    if not isinstance(targets, list) or [windows_relative_path(t) for t in targets] != ["updater.exe"]:
        raise ValueError("引导分包 targets 必须只有 Updater.exe")
    path = directory / UPDATER_PART_ASSET
    if payload.get("sha256") != content_hash_of_zip(path):
        raise ValueError("引导清单的 app 分包内容 SHA-256 不符")
    with zipfile.ZipFile(path) as archive:
        names = [entry.filename for entry in archive.infolist() if not entry.is_dir()]
    if [windows_relative_path(name) for name in names] != ["updater.exe"]:
        raise ValueError("引导分包必须只含 Updater.exe")


def verify_update_files(directory, tag, expected):
    """校验旁车原文件哈希，以及更新器实际使用的分包清单和解压内容哈希。"""
    for name in expected:
        if name.endswith(".sha256"):
            package = name.removesuffix(".sha256")
            fields = (directory / name).read_text(encoding="ascii").split()
            if package not in expected or fields != [expected[package][1], package]:
                raise ValueError(f"{name} 与安装包的 SHA-256 或文件名不符")

    manifest_name = BOOTSTRAP_MANIFEST_NAME
    if manifest_name not in expected:
        return
    manifest = json.loads((directory / manifest_name).read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or type(manifest.get("schema")) is not int or (
        manifest.get("version") != tag[1:]
    ):
        raise ValueError(f"{manifest_name} 的 schema 或 version 与版本 {tag} 不符")
    if manifest["schema"] == BOOTSTRAP_MANIFEST_SCHEMA:
        verify_updater_bootstrap(directory, manifest, expected)
        return
    if manifest["schema"] != MANIFEST_SCHEMA:
        raise ValueError(f"{manifest_name} 的 schema 或 version 与版本 {tag} 不符")
    parts = manifest.get("parts")
    if not isinstance(parts, dict) or set(parts) != {"app", "runtime"}:
        raise ValueError(f"{manifest_name} 需要 app 和 runtime 两个分包")
    claimed = set()
    for part, payload in [*parts.items(), ("full", manifest.get("full"))]:
        name = f"{ASSET_BASE}.zip" if part == "full" else f"{ASSET_BASE}-{part}.zip"
        if not isinstance(payload, dict) or name not in expected or payload.get("asset") != name:
            raise ValueError(f"清单 {part} 的 asset 与安装包 {name} 不符")
        if type(payload.get("size")) is not int or payload["size"] != expected[name][0]:
            raise ValueError(f"清单 {part} 的 size 与安装包 {name} 不符")
        if part != "full":
            verify_part_targets(directory / name, payload.get("targets"), claimed)
        # 发布清单中是展开 ZIP 后的内容哈希，GitHub digest 和旁车中才是 ZIP 原文件哈希。
        if payload.get("sha256") != content_hash_of_zip(directory / name):
            raise ValueError(f"清单 {part} 与安装包 {name} 的内容 SHA-256 不符")


def verify_v2_assets(directory, tag, expected):
    """可选校验 v2 清单与差分包；旧版本没有 v2 资产时跳过。"""
    for asset_base, platform in (("KaraokeStudio-windows", "windows-x64"),
                                 ("KaraokeStudio-linux", "linux-x64"),
                                 ("KaraokeStudio-linux-arm64", "linux-arm64")):
        manifest_name = f"{asset_base}-v2.json"
        if manifest_name not in expected:
            continue
        sig_name = manifest_name + ".sig"
        if sig_name not in expected:
            raise ValueError(f"{manifest_name} 缺少签名附件")
        try:
            payload = json.loads((directory / manifest_name).read_text(encoding="utf-8"))
        except ValueError as exc:
            raise ValueError(f"{manifest_name} 不是合法 JSON") from exc
        if (not isinstance(payload, dict) or payload.get("schema") != 2
                or payload.get("platform") != platform or payload.get("version") != tag[1:]
                or payload.get("tag") != tag):
            raise ValueError(f"{manifest_name} 的 schema、平台或版本与版本 {tag} 不符")
        files = payload.get("files")
        if not isinstance(files, dict) or not files:
            raise ValueError(f"{manifest_name} 的 files 为空")
        full = payload.get("full")
        if not isinstance(full, dict):
            raise ValueError(f"{manifest_name} 缺少 full")
        full_name = full.get("asset")
        if full_name not in expected:
            raise ValueError(f"{manifest_name} 指向的全量包不在附件中：{full_name!r}")
        if (type(full.get("size")) is not int or full["size"] != expected[full_name][0]
                or full.get("sha256") != expected[full_name][1]):
            raise ValueError(f"{manifest_name} 的 full 与全量包 {full_name} 不符")
        chain = payload.get("chain")
        if (not isinstance(chain, list) or not 1 <= len(chain) <= MAX_CHAIN_VERSIONS
                or not all(isinstance(entry, dict) for entry in chain)):
            raise ValueError(f"{manifest_name} 的 chain 无效")
        if chain[-1].get("version") != payload.get("version") or chain[-1].get("tag") != tag:
            raise ValueError(f"{manifest_name} 的 chain 末尾版本不符")
        # 链上每一跳的差分包随该跳自己的版本发布，客户端按 ``entry.tag`` 去那个
        # 版本下载；只有本版这一跳（链尾）和顶层 delta 必须是本次附件。更早的跳
        # 已随各自版本同步过，这里只核对记录本身完整。
        deltas = []
        for entry in chain:
            delta = entry.get("delta")
            if delta is None:
                continue
            if entry.get("tag") == tag:
                deltas.append(delta)
                continue
            if (not isinstance(delta, dict)
                    or not isinstance(delta.get("asset"), str)
                    or not re.fullmatch(r"KaraokeStudio-[A-Za-z0-9._-]+\.zip", delta["asset"])
                    or type(delta.get("size")) is not int or delta["size"] <= 0
                    or not isinstance(delta.get("sha256"), str)
                    or not re.fullmatch(r"[0-9a-f]{64}", delta["sha256"])):
                raise ValueError(f"{manifest_name} 的 chain 中 {entry.get('tag')!r} 的差分记录无效")
        if payload.get("delta") is not None:
            deltas.append(payload["delta"])
        for delta in deltas:
            name = delta.get("asset") if isinstance(delta, dict) else None
            if name not in expected:
                raise ValueError(f"{manifest_name} 指向的差分包不在附件中：{name!r}")
            if (type(delta.get("size")) is not int or delta["size"] != expected[name][0]
                    or delta.get("sha256") != expected[name][1]):
                raise ValueError(f"{manifest_name} 的差分包 {name} 大小或 SHA-256 不符")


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
    missing = required_assets(tag) - expected.keys()
    if missing:
        raise ValueError(f"{tag} 的 GitHub Release 缺少必需附件：" + "、".join(sorted(missing)))
    # Historical releases without v2 assets keep the old schema-1 part contract.
    # An all-in-one release is identified by the signed v2 manifest.
    v2_name = f"{ASSET_BASE}-v2.json"
    if v2_name not in expected:
        legacy_required = {
            f"{ASSET_BASE}.json",
            f"{ASSET_BASE}-app.zip", f"{ASSET_BASE}-app.zip.sha256",
            f"{ASSET_BASE}-runtime.zip", f"{ASSET_BASE}-runtime.zip.sha256",
        }
        missing_legacy = legacy_required - expected.keys()
        if missing_legacy:
            raise ValueError(f"{tag} 的 GitHub Release 缺少必需附件：" + "、".join(sorted(missing_legacy)))
    else:
        for name in (v2_name + ".sig",):
            if name not in expected:
                raise ValueError(f"{tag} 的 GitHub Release 缺少必需附件：{name}")
    subprocess.run(["gh", "release", "download", tag, "--repo", repo, "--dir", str(directory)], check=True)
    if {p.name for p in directory.iterdir()} != set(expected):
        raise ValueError("下载结果与 GitHub Release 附件列表不同")
    for name, (size, digest) in expected.items():
        path = directory / name
        with path.open("rb") as stream:
            if path.stat().st_size != size or sha256(stream) != digest:
                raise ValueError(f"{name} 未通过 GitHub 完整性校验")
    verify_update_files(directory, tag, expected)
    verify_v2_assets(directory, tag, expected)
    return release, expected


INDEX_NAME = "update-index.json"
VERSION_TAG = re.compile(r"v[0-9]+(?:\.[0-9]+)+")


def release_notes(release):
    """只保留弹窗渲染更新日志所需的公开信息。"""
    return {
        key: release[key] for key in
        ("tag_name", "name", "body", "html_url", "published_at", "draft", "prerelease")
    }


def encode_index(index):
    """沿用已发布索引的 UTF-8 排序与换行规则，便于对快照逐字节核验。"""
    return (json.dumps(index, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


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
    raw = encode_index(index)
    (directory / INDEX_NAME).write_bytes(raw)
    return len(raw), hashlib.sha256(raw).hexdigest()


def require_release(release, tag):
    """校验返回记录的标签和状态，避免把附件上传到其他版本。"""
    if not isinstance(release.get("draft"), bool) or release.get("prerelease") or release.get("tag_name") != tag:
        raise ValueError(f"CNB 返回了意外的发布状态或标签：{tag}")


def get_release(base, token, source):
    """复用同标签的已有版本；新版本以草稿开始，等附件核验完毕后发布。"""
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


def download_asset(base, tag, token, name):
    """从固定标签读取已登记的附件，跳转到对象存储时不转发发布凭据。"""
    url = f"{base}/download/{tag}/{quote(name)}"
    req = Request(url, headers={"Authorization": f"Bearer {token}"})
    try:
        return DIRECT.open(req, timeout=90)
    except HTTPError as exc:
        if exc.code not in (301, 302, 303, 307, 308):
            raise
        target = urljoin(url, exc.headers["Location"])
        if urlsplit(target).scheme != "https":
            raise ValueError("下载跳转地址必须使用 HTTPS")
        return urlopen(target, timeout=180)


def asset_sha256(asset):
    """取 CNB 已登记的 SHA-256；使用其他算法的附件需要回读核验。"""
    if str(asset.get("hash_algo")).lower().replace("-", "") == "sha256":
        return asset["hash_value"].lower()
    return None


def verify_asset(base, tag, token, asset, expected):
    """优先比对 CNB 记录的 SHA-256；其他算法通过授权下载回读验证。"""
    name = asset["name"]
    size, digest = expected
    if asset["size"] != size:
        raise ValueError(f"CNB 附件大小不符：{name}")
    actual = asset_sha256(asset)
    if actual is None:
        with download_asset(base, tag, token, name) as stream:
            actual = sha256(stream)
    if actual != digest:
        raise ValueError(f"CNB 附件 SHA-256 不符：{name}")


def published_index_digest(base, tag, token, asset, candidate, candidate_digest):
    """保留正式版快照，只接受 GitHub 后来编辑版本标题或正文造成的差异。"""
    if (asset["size"], asset_sha256(asset)) == candidate_digest:
        return candidate_digest

    # 先确认读到的是 CNB 已登记的原附件，再核对客户端实际使用的更新数据。
    with download_asset(base, tag, token, INDEX_NAME) as stream:
        raw = stream.read(asset["size"] + 1)
    stored_digest = len(raw), hashlib.sha256(raw).hexdigest()
    if len(raw) != asset["size"]:
        raise ValueError(f"CNB 附件大小不符：{INDEX_NAME}")
    algorithm = str(asset.get("hash_algo")).lower().replace("-", "")
    if algorithm in ("sha256", "sha1", "md5", "sha512"):
        if hashlib.new(algorithm, raw).hexdigest() != asset["hash_value"].lower():
            raise ValueError(f"CNB 索引登记的摘要不符：{asset['hash_algo']}")
    elif stored_digest != candidate_digest:
        # 旧存储若未提供可核验的摘要，只能凭 GitHub 重新生成的精确字节确认身份。
        raise ValueError("CNB 索引缺少可核验的登记摘要，无法确认历史说明快照")
    if stored_digest == candidate_digest:
        return stored_digest
    current = json.loads(candidate.read_bytes())
    snapshot = json.loads(raw)
    history = snapshot.get("recent_releases") if isinstance(snapshot, dict) else None
    if not isinstance(history, list) or len(history) != len(current["recent_releases"]):
        raise ValueError("已发布索引的历史版本清单不符")
    for old, entry in zip(history, current["recent_releases"]):
        for field in ("name", "body"):
            if not isinstance(old, dict) or field not in old or not isinstance(old[field], (str, type(None))):
                raise ValueError("已发布索引中的版本说明字段无效")
            entry[field] = old[field]
    # 顶层版本说明应与历史第一条相同。其他字段（含固定下载链接）必须完整还原原始字节。
    current["name"] = current["recent_releases"][0]["name"]
    current["body"] = current["recent_releases"][0]["body"]
    if encode_index(current) != raw:
        raise ValueError("已发布索引与 GitHub 在版本说明以外的内容不符")
    return stored_digest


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

    # 缺少索引时只追加；已发布的快照保留首次发布时的说明。
    if INDEX_NAME not in assets:
        upload(by_id, token, directory / INDEX_NAME)
        final = api("GET", by_id, token)
        require_release(final, tag)
        assets = {a["name"]: a for a in final["assets"] or []}
    if assets.keys() != expected.keys() | {INDEX_NAME}:
        raise ValueError("版本索引上传后的 CNB 附件清单不完整")
    if not release["draft"] and INDEX_NAME in existing:
        index_digest = published_index_digest(base, tag, token, assets[INDEX_NAME], directory / INDEX_NAME, index_digest)
    else:
        verify_asset(base, tag, token, assets[INDEX_NAME], index_digest)
    print(f"{tag} 已核对 {len(expected)} 个源附件和 {INDEX_NAME}。", flush=True)
    return final, index_digest


def cnb_latest_tag(base, token):
    """读取 CNB 实际生效的 Latest 指针；仓库还未指定 Latest 时返回 None。"""
    try:
        latest = api("GET", f"{base}/latest", token)
    except HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    tag = latest.get("tag_name")
    if not tag or latest.get("draft") is not False or latest.get("is_latest") is not True:
        raise ValueError("CNB Latest 接口返回了无效的正式版信息")
    return tag


def github_latest_tag(repo):
    """读取 GitHub 当前指定的最新正式版，接口异常时不推测标签。"""
    latest = json.loads(subprocess.check_output(["gh", "api", f"repos/{repo}/releases/latest"]))
    tag = latest.get("tag_name")
    if not tag or latest.get("draft") is not False or latest.get("prerelease") is not False:
        raise ValueError("无法确认 GitHub 当前最新正式版，已停止发布")
    return tag


def publish_verified_release(base, token, github_repo, release):
    """校验成功后才公开草稿，并以 GitHub 此刻的 Latest 决定是否切换下载入口。"""
    tag = release["tag_name"]
    by_id = f"{base}/{quote(str(release['id']), safe='')}"
    previous = cnb_latest_tag(base, token)
    # 查询放在耗时的附件同步之后，手动补旧版和任务重试同样按当前状态判断。
    promote = github_latest_tag(github_repo) == tag
    expected_latest = tag if promote else previous
    if release["draft"]:
        api("PATCH", by_id, token, {"draft": False, "make_latest": "true" if promote else "false"},
            expect_json=False)
    elif promote and previous != tag:
        api("PATCH", by_id, token, {"make_latest": "true"}, expect_json=False)
    # 已公开的历史版本重跑时保留当前指针；即使新版仍在同步，也不能清空已有 Latest。
    final = api("GET", by_id, token)
    require_release(final, tag)
    if final["draft"] or final.get("is_latest") is not (expected_latest == tag):
        raise ValueError(f"CNB {tag} 的公开状态或 Latest 标记与预期不一致")
    if cnb_latest_tag(base, token) != expected_latest:
        raise ValueError(f"CNB Latest 与预期不一致，预期为 {expected_latest}")
    if promote and previous != tag:
        # 两个平台没有跨站事务；外部人工切换 Latest 时要求重新同步新目标。
        current = github_latest_tag(github_repo)
        if current != tag:
            raise ValueError(f"同步期间 GitHub Latest 已变为 {current}，请重新同步该标签")
    print(f"{tag} 正式版状态校验通过，CNB Latest：{expected_latest or '尚未指定'}。", flush=True)
    return expected_latest


def verify_public_index(url, expected):
    """从客户端的匿名入口回读完整索引，短暂等待 CDN 更新后再判定失败。"""
    size, digest = expected
    for attempt in range(3):
        try:
            # 多读一个字节即可发现超长响应，服务器返回错误页面也不会被当成索引。
            with urlopen(url, timeout=20) as response:
                data = response.read(size + 1)
            if len(data) == size and hashlib.sha256(data).hexdigest() == digest:
                print(f"匿名索引校验通过 {url}", flush=True)
                return
            reason = "大小或 SHA-256 不匹配"
        except (OSError, HTTPException) as exc:
            reason = f"HTTP {exc.code}" if isinstance(exc, HTTPError) else type(exc).__name__
        if attempt < 2:
            time.sleep(2)
    raise ValueError(f"正式版已公开，但匿名索引校验失败（{reason}）：{url}；可重跑同一标签复核")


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
        verified, index_digest = mirror_release(base, token, source, expected, directory, index_digest)
        latest = publish_verified_release(base, token, github_repo, verified)
        web = f"https://cnb.cool/{repo}/-/releases"
        verify_public_index(f"{web}/download/{tag}/{INDEX_NAME}", index_digest)
        if latest == tag:
            verify_public_index(f"{web}/latest/download/{INDEX_NAME}", index_digest)


if __name__ == "__main__":
    # HTTP 错误可能包含签名 URL；日志仅返回状态和操作阶段。
    try:
        main()
    except HTTPError as exc:
        sys.exit(f"HTTP {exc.code}，请求失败：{exc.reason}")
    except URLError:
        sys.exit("网络请求失败，可针对同一标签重新运行同步与校验")

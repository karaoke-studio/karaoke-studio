from __future__ import annotations

from typing import Literal
from urllib.parse import quote

REPO_OWNER = "karaoke-studio"
REPO_NAME = "karaoke-studio"

CNB_RELEASES = "https://cnb.cool/lin-k-lyrics/lin-k-releases/-/releases"
CNB_INDEX_URL = f"{CNB_RELEASES}/latest/download/update-index.json"

SourceId = Literal["cnb", "github"]
SOURCE_IDS: tuple[SourceId, ...] = ("cnb", "github")
SOURCE_LABELS: dict[SourceId, str] = {
    "cnb": "腾讯 CNB（国内推荐）",
    "github": "GitHub Release（官方）",
}
DEFAULT_ORDER: list[SourceId] = list(SOURCE_IDS)


def normalize_order(order: list[str] | tuple[str, ...]) -> list[SourceId]:
    """补齐缺少的来源，同时保留用户主动保存的优先级。

    已下线的源 id（``gh-proxy`` 及更早的 ``ghproxy`` / ``ghproxy-net``）直接
    过滤掉；旧设置的一次性重排见 ``updater.settings.SOURCE_ORDER_REVISION``。
    """
    seen: list[SourceId] = []
    for value in order:
        if value in SOURCE_IDS and value not in seen:
            seen.append(value)  # type: ignore[arg-type]
    for value in DEFAULT_ORDER:
        if value not in seen:
            seen.append(value)
    return seen


def build_download_url(source: SourceId, tag: str, asset_name: str) -> str:
    """为固定版本的资产生成可长期使用的原站或镜像地址。"""
    if source == "cnb":
        return f"{CNB_RELEASES}/download/{quote(tag, safe='')}/{quote(asset_name, safe='')}"
    path = f"{REPO_OWNER}/{REPO_NAME}/releases/download/{tag}/{asset_name}"
    if source == "github":
        return f"https://github.com/{path}"
    raise ValueError(f"未知的更新源 id: {source!r}")


def build_release_urls(order: list[str] | tuple[str, ...], tag: str, asset_name: str) -> list[tuple[SourceId, str]]:
    """按用户排序构造下载 URL 列表，元素为 ``(source_id, url)``；调用方按顺序接力。"""
    return [(source, build_download_url(source, tag, asset_name)) for source in normalize_order(order)]


def _build_api_urls_for_path(order: list[str] | tuple[str, ...], api_path: str) -> list[tuple[SourceId, str]]:
    """CNB 最新版本与历史说明来自同一个匿名可读的附件。"""
    urls: list[tuple[SourceId, str]] = []
    for source in normalize_order(order):
        if source == "github":
            urls.append((source, f"https://api.github.com/{api_path}"))
        elif source == "cnb":
            urls.append((source, CNB_INDEX_URL))
    return urls


def build_api_urls(order: list[str] | tuple[str, ...]) -> list[tuple[SourceId, str]]:
    return _build_api_urls_for_path(order, f"repos/{REPO_OWNER}/{REPO_NAME}/releases/latest")


def build_api_list_urls(order: list[str] | tuple[str, ...], per_page: int = 100) -> list[tuple[SourceId, str]]:
    """releases 列表 API（用于跨版本 changelog 聚合）。

    GitHub 默认每页 30 条，跨很多版本升级时不够，固定拉 ``per_page=100``。
    """
    return _build_api_urls_for_path(order, f"repos/{REPO_OWNER}/{REPO_NAME}/releases?per_page={per_page}")

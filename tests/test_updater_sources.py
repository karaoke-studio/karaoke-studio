"""更新源排序与 URL 契约的独立测试。"""

import pytest

from krok_helper.updater.sources import (
    CNB_INDEX_URL,
    DEFAULT_ORDER,
    REPO_NAME,
    REPO_OWNER,
    SOURCE_IDS,
    SOURCE_LABELS,
    build_api_list_urls,
    build_api_urls,
    build_download_url,
    build_release_urls,
    normalize_order,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ([], ["cnb", "github"]),
        (["github"], ["github", "cnb"]),
        (["github", "cnb"], ["github", "cnb"]),
        (["cnb", "github"], ["cnb", "github"]),
        # 已下线的源 id（gh-proxy 及更早的 ghproxy / ghproxy-net）被过滤收敛。
        (["gh-proxy", "github", "ghproxy"], ["github", "cnb"]),
        (["ghproxy-net", "cnb", "gh-proxy"], ["cnb", "github"]),
        (["bad", "cnb", "cnb"], list(DEFAULT_ORDER)),
    ],
)
def test_normalize_order(value, expected):
    assert normalize_order(value) == expected


def test_download_urls_preserve_published_asset_contract():
    direct = build_download_url("github", "v3.2.0", "KaraokeStudio-windows.zip")
    assert direct == (
        f"https://github.com/{REPO_OWNER}/{REPO_NAME}/releases/download/"
        "v3.2.0/KaraokeStudio-windows.zip"
    )
    assert build_download_url("cnb", "v3.2.0", "KaraokeStudio windows+.zip") == (
        "https://cnb.cool/lin-k-lyrics/lin-k-releases/-/releases/download/"
        "v3.2.0/KaraokeStudio%20windows%2B.zip"
    )


@pytest.mark.parametrize("source", ["retired", "gh-proxy"])
def test_unknown_download_source_raises(source):
    with pytest.raises(ValueError):
        build_download_url(source, "v3.2.0", "x.zip")  # type: ignore[arg-type]


def test_release_urls_follow_normalized_user_order():
    urls = build_release_urls(["gh-proxy", "github"], "v3.2.0", "x.zip")
    assert urls == [
        ("github", f"https://github.com/{REPO_OWNER}/{REPO_NAME}/releases/download/v3.2.0/x.zip"),
        ("cnb", "https://cnb.cool/lin-k-lyrics/lin-k-releases/-/releases/download/v3.2.0/x.zip"),
    ]


def test_api_urls_cover_all_sources_and_list_uses_100_items():
    latest = build_api_urls(SOURCE_IDS)
    listing = build_api_list_urls(SOURCE_IDS)
    assert [source for source, _url in latest] == ["cnb", "github"]
    assert [source for source, _url in listing] == ["cnb", "github"]
    assert latest[0] == listing[0] == ("cnb", CNB_INDEX_URL)
    assert latest[1][1] == f"https://api.github.com/repos/{REPO_OWNER}/{REPO_NAME}/releases/latest"
    assert listing[1][1] == f"https://api.github.com/repos/{REPO_OWNER}/{REPO_NAME}/releases?per_page=100"
    assert all("gh-proxy" not in url and "ghproxy" not in url for _source, url in [*latest, *listing])


def test_every_source_has_chinese_label():
    assert all(SOURCE_LABELS[source] for source in SOURCE_IDS)

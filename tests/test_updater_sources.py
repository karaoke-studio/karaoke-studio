"""更新源排序与 URL 契约的独立测试。"""

import pytest

from krok_helper.updater.sources import (
    CNB_INDEX_URL,
    DEFAULT_ORDER,
    GH_PROXY_PREFIXES,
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
        ([], ["github", "cnb", "gh-proxy"]),
        (["github", "gh-proxy"], ["github", "cnb", "gh-proxy"]),
        (["github", "gh-proxy", "cnb"], ["github", "gh-proxy", "cnb"]),
        (["cnb", "gh-proxy", "github"], ["cnb", "gh-proxy", "github"]),
        # 旧设置里遗留的失效源 id（ghfast.top / ghproxy.net）被过滤收敛。
        (["gh-proxy", "github", "ghproxy"], ["gh-proxy", "github", "cnb"]),
        (["ghproxy-net", "github", "ghproxy"], ["github", "cnb", "gh-proxy"]),
        (["bad", "github", "github"], list(DEFAULT_ORDER)),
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
    assert build_download_url("gh-proxy", "v3.2.0", "KaraokeStudio-windows.zip") == (
        f"{GH_PROXY_PREFIXES[0]}/{direct}"
    )
    assert build_download_url("cnb", "v3.2.0", "KaraokeStudio windows+.zip") == (
        "https://cnb.cool/lin-k-lyrics/lin-k-releases/-/releases/download/"
        "v3.2.0/KaraokeStudio%20windows%2B.zip"
    )


def test_unknown_download_source_raises():
    with pytest.raises(ValueError):
        build_download_url("retired", "v3.2.0", "x.zip")  # type: ignore[arg-type]


def test_release_urls_follow_normalized_user_order():
    urls = build_release_urls(["gh-proxy", "github"], "v3.2.0", "x.zip")
    assert [source for source, _url in urls] == [
        *(["gh-proxy"] * len(GH_PROXY_PREFIXES)),
        "github",
        "cnb",
    ]
    mirror_urls = [url for source, url in urls if source == "gh-proxy"]
    assert mirror_urls == [
        f"{prefix}/https://github.com/{REPO_OWNER}/{REPO_NAME}/releases/download/v3.2.0/x.zip"
        for prefix in GH_PROXY_PREFIXES
    ]


def test_api_urls_cover_all_sources_and_list_uses_100_items():
    latest = build_api_urls(SOURCE_IDS)
    listing = build_api_list_urls(SOURCE_IDS)
    assert [source for source, _url in latest] == ["github", "cnb", *(["gh-proxy"] * len(GH_PROXY_PREFIXES))]
    assert [source for source, _url in listing] == ["github", "cnb", *(["gh-proxy"] * len(GH_PROXY_PREFIXES))]
    assert all("releases/latest" in url for _source, url in latest)
    assert all("releases?per_page=100" in url for source, url in listing if source != "cnb")
    assert latest[1] == listing[1] == ("cnb", CNB_INDEX_URL)
    assert latest[2][1].startswith(f"{GH_PROXY_PREFIXES[0]}/https://api.github.com/")
    assert all("ghfast.top" not in url and "ghproxy.net" not in url for _source, url in [*latest, *listing])


def test_every_source_has_chinese_label():
    assert all(SOURCE_LABELS[source] for source in SOURCE_IDS)

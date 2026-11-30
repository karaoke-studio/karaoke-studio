"""验证 QQ 音乐游客歌曲搜索的请求、分页、错误提示和歌词加载。"""

import json
from urllib.parse import parse_qs, urlparse

import pytest

import krok_helper.lyrics as lyrics


def song(song_id=97773, title="晴天"):
    """构造一条歌曲，让标题、歌手、专辑和歌词标识都能单独核验。"""
    return {
        "id": song_id,
        "mid": f"mid-{song_id}",
        "title": title,
        "name": "备用歌名",
        "singer": [{"name": "歌手一"}, {"name": "歌手二"}],
        "album": {"name": "专辑"},
        "interval": 269,
    }


def response(songs):
    """按 RPC 的两层状态和歌曲列表结构构造成功响应。"""
    return {
        "code": 0,
        "req_0": {"code": 0, "data": {"body": {"song": {"list": songs}}}},
    }


def search_params(request):
    """从 POST 请求体读取当前页的检索参数。"""
    return json.loads(request.data)["req_0"]["param"]


def test_search_builds_guest_request_and_parses_song_fields(monkeypatch):
    requests = []

    def load(request):
        requests.append(request)
        return response([song()])

    monkeypatch.setattr(lyrics, "_load_json_from_request", load)
    keyword = "晴天 & King Gnu / テーゼ"
    results = lyrics.QqMusicLyricsProvider().search(keyword, limit=3)

    assert len(requests) == 1
    request = requests[0]
    assert request.get_method() == "POST"
    assert request.full_url == "https://u.y.qq.com/cgi-bin/musicu.fcg"
    assert request.get_header("Referer") == "https://i2.y.qq.com/n3/other/pages/myqq/index.html"
    assert request.get_header("Cookie") is None
    payload = json.loads(request.data)
    assert str(payload["comm"]["ct"]) == "23"
    assert str(payload["comm"]["uin"]) == "0"
    rpc = payload["req_0"]
    assert rpc["module"] == "music.search.SearchCgiService"
    assert rpc["method"] == "DoSearchForQQMusicDesktop"
    params = rpc["param"]
    assert params["remoteplace"] == "txt.mqq.all"
    assert params["query"] == keyword
    assert params["search_type"] == 0
    assert params["page_num"] == 1
    assert params["num_per_page"] == 25

    assert len(results) == 1
    candidate = results[0]
    assert candidate.track_id == "97773"
    assert candidate.title == "晴天"
    assert candidate.artist == "歌手一 / 歌手二"
    assert candidate.album == "专辑"
    assert candidate.duration_seconds == 269
    assert candidate.provider_payload == {"id": "97773", "mid": "mid-97773"}


def test_search_uses_name_when_song_has_no_title(monkeypatch):
    item = song()
    del item["title"]
    monkeypatch.setattr(lyrics, "_load_json_from_request", lambda request: response([item]))
    assert lyrics.QqMusicLyricsProvider().search("备用歌名")[0].title == "备用歌名"


def test_search_paginates_without_skipping_original_positions(monkeypatch):
    pages = []

    def load(request):
        params = search_params(request)
        page = params["page_num"]
        assert params["num_per_page"] == 25
        pages.append(page)
        return response([song((page - 1) * 25 + index) for index in range(1, 26)])

    monkeypatch.setattr(lyrics, "_load_json_from_request", load)
    results = lyrics.QqMusicLyricsProvider().search("晴天", limit=28)
    assert pages == [1, 2]
    assert [candidate.track_id for candidate in results] == [str(index) for index in range(1, 29)]
    assert [candidate.provider_position for candidate in results] == list(range(1, 29))


def test_search_starts_from_requested_page_and_stops_on_short_page(monkeypatch):
    pages = []

    def load(request):
        pages.append(search_params(request)["page_num"])
        return response([song(26), song(27)])

    monkeypatch.setattr(lyrics, "_load_json_from_request", load)
    results = lyrics.QqMusicLyricsProvider().search("晴天", limit=50, page=2)
    assert pages == [2]
    assert [candidate.provider_position for candidate in results] == [26, 27]


def test_empty_song_list_is_a_valid_empty_search(monkeypatch):
    monkeypatch.setattr(lyrics, "_load_json_from_request", lambda request: response([]))
    assert lyrics.QqMusicLyricsProvider().search("无匹配结果") == []


@pytest.mark.parametrize(("payload", "code"), [
    ({"code": 429}, 429),
    ({"code": 0, "req_0": {"code": 2001}}, 2001),
])
def test_business_errors_keep_provider_name_and_code(monkeypatch, payload, code):
    # HTTP 成功时，外层请求与内层搜索仍可能分别报错。
    monkeypatch.setattr(lyrics, "_load_json_from_request", lambda request: payload)
    with pytest.raises(lyrics.LyricsSearchError, match=rf"QQ音乐.*{code}"):
        lyrics.QqMusicLyricsProvider().search("晴天")


@pytest.mark.parametrize("payload", [[], {"code": 0}, {"code": 0, "req_0": []}])
def test_malformed_rpc_is_not_treated_as_no_matches(monkeypatch, payload):
    monkeypatch.setattr(lyrics, "_load_json_from_request", lambda request: payload)
    with pytest.raises(lyrics.LyricsSearchError, match="QQ音乐"):
        lyrics.QqMusicLyricsProvider().search("晴天")


@pytest.mark.parametrize("data", [
    None, [], {}, {"body": None}, {"body": {"song": []}}, {"body": {"song": {"list": {}}}},
])
def test_malformed_song_responses_are_not_treated_as_no_matches(monkeypatch, data):
    payload = {"code": 0, "req_0": {"code": 0, "data": data}}
    monkeypatch.setattr(lyrics, "_load_json_from_request", lambda request: payload)
    with pytest.raises(lyrics.LyricsSearchError, match="无效.*歌曲"):
        lyrics.QqMusicLyricsProvider().search("晴天")


def test_network_failure_keeps_the_provider_name(monkeypatch):
    def load(request):
        raise lyrics.LyricsSearchError("HTTP 503")

    monkeypatch.setattr(lyrics, "_load_json_from_request", load)
    with pytest.raises(lyrics.LyricsSearchError, match="QQ音乐.*HTTP 503"):
        lyrics.QqMusicLyricsProvider().search("晴天")


def test_search_result_passes_songmid_into_lyric_loading(monkeypatch):
    def load(request):
        if "fcg_query_lyric_new.fcg" in request.full_url:
            query = parse_qs(urlparse(request.full_url).query)
            assert query["songmid"] == ["mid-97773"]
            return {"code": 0, "lyric": "[00:01.00]测试歌词", "trans": "[00:01.00]测试翻译"}
        return response([song()])

    monkeypatch.setattr(lyrics, "_load_json_from_request", load)
    provider = lyrics.QqMusicLyricsProvider()
    candidate = provider.search("晴天", limit=1)[0]
    loaded = provider.fetch_lyrics(candidate)
    assert loaded.lyrics_loaded
    assert loaded.line_lyrics == "[00:01.00]测试歌词"
    assert loaded.translation_lyrics == "[00:01.00]测试翻译"


def test_qq_search_batch_keeps_more_results_available_for_the_ui(monkeypatch):
    monkeypatch.setattr(lyrics, "_load_json_from_request",
                        lambda request: response([song(index) for index in range(1, 26)]))
    batch = lyrics.LyricsSearchService([lyrics.QqMusicLyricsProvider()]).search_batch("晴天", provider_ids=("qm",))
    assert len(batch.results) == 25
    assert batch.errors == ()
    assert batch.has_more
    assert batch.next_provider_pages == {"qm": 2}

from __future__ import annotations

import http.cookiejar
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from krok_helper.bilibili_publish import api as api_module
from krok_helper.bilibili_publish.api import CreatorApi
from krok_helper.bilibili_publish.models import ArchiveDraft, ArchiveSummary, DraftError, ScheduleWindow, VideoPart
from krok_helper.bilibili_publish.session import BilibiliApiError, CreatorSession, NotLoggedInError
from krok_helper.bilibili_publish.upload import UploadCancelled, UploadError, UploadLine, UposUploader

LINE = UploadLine("bda2", "upcdn=bda2&probe_version=20211012")
CHUNK = 1000


class FakeResponse:
    def __init__(self, payload=None, status: int = 200) -> None:
        self._payload = payload if payload is not None else {}
        self.status_code = status

    def json(self):
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)


class FakeHttp:
    """Answers like Bilibili; reads streamed bodies the way requests does."""

    def __init__(self) -> None:
        self.cookies = http.cookiejar.CookieJar()
        self.headers: dict[str, str] = {}
        self.calls: list[dict] = []
        self.chunks: dict[int, bytes] = {}
        self.fail_parts: dict[int, int] = {}
        self.fail_with: int | Exception = 500  # a chunk failure: HTTP status, or an error raised
        self.complete_failures: list[int | dict | Exception] = []  # merge answers before the OK
        self.open_failures: list[int | Exception] = []  # answers to opening the upload before the id
        self.preupload_status: list[int | Exception] = []
        self.replies: dict[str, object] = {}
        self.on_chunk = None
        self._lock = threading.Lock()

    def request(self, method, url, *, params=None, data=None, json=None, headers=None, proxies=None, timeout=None):
        call = {"method": method, "url": url, "params": dict(params or {}), "data": data, "json": json,
                "headers": dict(headers or {})}
        with self._lock:
            self.calls.append(call)
        path = urlsplit(url).path
        if path == "/preupload":
            status = self.preupload_status.pop(0) if self.preupload_status else 200
            if isinstance(status, Exception):
                raise status
            if status != 200:
                return FakeResponse(status=status)
            return FakeResponse({
                "OK": 1, "chunk_size": CHUNK, "auth": "AUTH", "endpoint": "//upos-sz-upcdnbda2.bilivideo.com",
                "biz_id": 42, "upos_uri": "upos://ugcfx2lf/n2412abc.mp4",
            })
        if "upos-sz" in url and method == "POST" and "uploads" in url:
            failure = self.open_failures.pop(0) if self.open_failures else None
            if isinstance(failure, Exception):
                raise failure
            if failure is not None:
                return FakeResponse(status=failure)
            return FakeResponse({"upload_id": "UPLOAD"})
        if "upos-sz" in url and method == "PUT":
            part = params["partNumber"]
            body = bytearray()
            while block := data.read(256):
                body.extend(block)
                if self.on_chunk is not None:
                    self.on_chunk(part)
            with self._lock:
                remaining = self.fail_parts.get(part, 0)
                if remaining:
                    self.fail_parts[part] = remaining - 1
                    if isinstance(self.fail_with, Exception):
                        raise self.fail_with
                    return FakeResponse(status=self.fail_with)
                self.chunks[part] = bytes(body)
            return FakeResponse({})
        if "upos-sz" in url and method == "POST":
            failure = self.complete_failures.pop(0) if self.complete_failures else None
            if isinstance(failure, Exception):
                raise failure
            if isinstance(failure, int):
                return FakeResponse(status=failure)
            return FakeResponse(failure if failure is not None else {"OK": 1})
        reply = self.replies.get(path)
        if callable(reply):
            reply = reply(call)
        return FakeResponse(reply if reply is not None else {"code": 0, "data": {}})


def make_session(fake: FakeHttp, *, logged_in: bool = True) -> CreatorSession:
    jar = http.cookiejar.CookieJar()
    if logged_in:
        for name, value in (("bili_jct", "CSRF"), ("SESSDATA", "S"), ("DedeUserID", "7")):
            jar.set_cookie(http.cookiejar.Cookie(
                0, name, value, None, False, ".bilibili.com", True, True, "/", True, True, None, False,
                None, None, {}, False,
            ))
    return CreatorSession(fake, jar)


@pytest.fixture
def video(tmp_path):
    path = tmp_path / "成片.mp4"
    path.write_bytes(bytes(range(256)) * 10 + b"tail")  # 2564 bytes -> 3 chunks
    return path


def test_upload_sends_every_chunk_and_completes(video) -> None:
    fake = FakeHttp()
    progress: list[tuple[int, int]] = []
    part = UposUploader(make_session(fake), line=LINE, progress=lambda sent, total: progress.append((sent, total))).upload(video)

    assert part.filename == "n2412abc"
    assert part.title == "成片"
    assert b"".join(fake.chunks[index] for index in (1, 2, 3)) == video.read_bytes()
    put = next(call for call in fake.calls if call["method"] == "PUT" and call["params"]["partNumber"] == 3)
    assert put["params"] | {} == {
        "partNumber": 3, "uploadId": "UPLOAD", "chunk": 2, "chunks": 3, "size": 564,
        "start": 2000, "end": 2564, "total": 2564,
    }
    assert put["headers"]["X-Upos-Auth"] == "AUTH"
    complete = fake.calls[-1]
    assert complete["params"]["uploadId"] == "UPLOAD" and complete["params"]["biz_id"] == 42
    assert complete["json"] == {"parts": [{"partNumber": n, "eTag": "etag"} for n in (1, 2, 3)]}
    assert progress[-1] == (2564, 2564)
    preupload = fake.calls[0]
    assert preupload["url"].endswith("?" + LINE.query)
    assert preupload["params"]["size"] == 2564 and preupload["params"]["profile"] == "ugcupos/bup"


def test_failed_chunk_is_retried_and_progress_rolls_back(video) -> None:
    fake = FakeHttp()
    fake.fail_parts = {2: 2}
    progress: list[int] = []
    UposUploader(make_session(fake), line=LINE, retry_delay=0, progress=lambda sent, _t: progress.append(sent)).upload(video)

    assert b"".join(fake.chunks[index] for index in (1, 2, 3)) == video.read_bytes()
    assert sum(1 for call in fake.calls if call["method"] == "PUT" and call["params"]["partNumber"] == 2) == 3
    assert max(progress) == 2564


def test_chunk_that_keeps_failing_aborts_without_setting_user_cancel(video) -> None:
    fake = FakeHttp()
    fake.fail_parts = {1: 99}
    cancel = threading.Event()

    with pytest.raises(UploadError):
        UposUploader(make_session(fake), line=LINE, retry_delay=0, concurrency=1, cancel_event=cancel).upload(video)

    assert not cancel.is_set()
    assert not any(call["method"] == "POST" and "uploadId" in call["params"] for call in fake.calls)


def _puts(fake: FakeHttp, part: int) -> int:
    return sum(1 for call in fake.calls if call["method"] == "PUT" and call["params"]["partNumber"] == part)


def _opens(fake: FakeHttp) -> int:
    return sum(1 for call in fake.calls if call["method"] == "POST" and "uploads" in call["url"])


@pytest.mark.parametrize("failure", [500, 408, requests.ConnectionError("reset"), requests.ReadTimeout("slow")])
def test_opening_the_upload_is_retried_after_a_network_or_server_hiccup(video, failure) -> None:
    fake = FakeHttp()
    fake.open_failures = [failure]

    UposUploader(make_session(fake), line=LINE, retry_delay=0).upload(video)

    assert _opens(fake) == 2 and len(fake.chunks) == 3


def test_opening_the_upload_gives_up_after_three_hiccups(video) -> None:
    fake = FakeHttp()
    fake.open_failures = [503, 503, 503, 503]

    with pytest.raises(requests.HTTPError):
        UposUploader(make_session(fake), line=LINE, retry_delay=0).upload(video)

    assert _opens(fake) == 3 and not fake.chunks


@pytest.mark.parametrize("status", [403, 429])
def test_opening_the_upload_refused_by_bilibili_is_not_retried(video, status) -> None:
    fake = FakeHttp()
    fake.open_failures = [status, status]

    with pytest.raises(requests.HTTPError):
        UposUploader(make_session(fake), line=LINE, retry_delay=0).upload(video)

    assert _opens(fake) == 1 and not fake.chunks


def _merges(fake: FakeHttp) -> int:
    return sum(1 for call in fake.calls if call["method"] == "POST" and "uploadId" in call["params"])


@pytest.mark.parametrize("failure", [500, 503, 408, requests.ConnectionError("reset"), requests.ReadTimeout("slow")])
def test_chunk_is_retried_after_a_network_or_server_hiccup(video, failure) -> None:
    fake = FakeHttp()
    fake.fail_parts, fake.fail_with = {2: 1}, failure

    UposUploader(make_session(fake), line=LINE, retry_delay=0).upload(video)

    assert _puts(fake, 2) == 2 and b"".join(fake.chunks[index] for index in (1, 2, 3)) == video.read_bytes()


@pytest.mark.parametrize("status", [403, 404, 429])
def test_chunk_refused_by_bilibili_is_not_retried(video, status) -> None:
    fake = FakeHttp()
    fake.fail_parts, fake.fail_with = {2: 99}, status

    with pytest.raises(UploadError) as caught:
        UposUploader(make_session(fake), line=LINE, retry_delay=0, concurrency=1).upload(video)

    assert _puts(fake, 2) == 1 and _merges(fake) == 0
    assert str(status) in str(caught.value)


@pytest.mark.parametrize("failure", [502, requests.ConnectionError("reset")])
def test_merge_is_retried_after_a_network_or_server_hiccup(video, failure) -> None:
    fake = FakeHttp()
    fake.complete_failures = [failure]

    UposUploader(make_session(fake), line=LINE, retry_delay=0).upload(video)

    assert _merges(fake) == 2


@pytest.mark.parametrize("failure", [{"OK": 0}, 403, 429])
def test_merge_refused_by_bilibili_is_not_retried(video, failure) -> None:
    fake = FakeHttp()
    fake.complete_failures = [failure, failure]

    with pytest.raises(UploadError) as caught:
        UposUploader(make_session(fake), line=LINE, retry_delay=0).upload(video)

    assert _merges(fake) == 1 and "合并失败" in str(caught.value)


def test_cancel_stops_mid_chunk(video) -> None:
    fake = FakeHttp()
    cancel = threading.Event()
    fake.on_chunk = lambda _part: cancel.set()

    with pytest.raises(UploadCancelled):
        UposUploader(make_session(fake), line=LINE, cancel_event=cancel).upload(video)

    assert not any(call["method"] == "POST" and "uploadId" in call["params"] for call in fake.calls)


def _preuploads(fake: FakeHttp) -> int:
    return sum(1 for call in fake.calls if urlsplit(call["url"]).path == "/preupload")


@pytest.mark.parametrize("failure", [500, 502, 408, requests.ConnectionError("reset"), requests.ReadTimeout("slow")])
def test_preupload_is_retried_after_a_network_or_server_hiccup(video, failure) -> None:
    fake = FakeHttp()
    fake.preupload_status = [failure]

    UposUploader(make_session(fake), line=LINE, retry_delay=0).upload(video)

    assert _preuploads(fake) == 2 and len(fake.chunks) == 3


def test_preupload_gives_up_after_three_hiccups(video) -> None:
    fake = FakeHttp()
    fake.preupload_status = [503, 503, 503, 503]

    with pytest.raises(requests.HTTPError):
        UposUploader(make_session(fake), line=LINE, retry_delay=0).upload(video)

    assert _preuploads(fake) == 3


@pytest.mark.parametrize("status", [403, 429])
def test_preupload_refused_by_bilibili_is_not_retried(video, status) -> None:
    fake = FakeHttp()
    fake.preupload_status = [status, status]

    with pytest.raises(requests.HTTPError):
        UposUploader(make_session(fake), line=LINE, retry_delay=0).upload(video)

    assert _preuploads(fake) == 1


def test_rate_limited_preupload_is_not_retried(video) -> None:
    fake = FakeHttp()
    fake.preupload_status = [601]

    with pytest.raises(UploadError) as caught:
        UposUploader(make_session(fake), line=LINE, retry_delay=0).upload(video)

    assert "过于频繁" in str(caught.value)
    assert [urlsplit(call["url"]).path for call in fake.calls] == ["/preupload"]


def _draft(**overrides) -> ArchiveDraft:
    values = dict(title="【卡拉OK】测试", tid=31, tags=["卡拉OK", " 字幕 ", "卡拉OK"],
                  videos=[VideoPart("n2412abc", "成片")])
    values.update(overrides)
    return ArchiveDraft(**values)


def test_submit_posts_web_payload_with_csrf() -> None:
    fake = FakeHttp()
    fake.replies["/x/vu/web/add/v3"] = {"code": 0, "data": {"aid": 123, "bvid": "BV1xx"}}

    result = CreatorApi(make_session(fake)).submit(_draft(dtime=1_900_000_000))

    assert (result.aid, result.bvid) == (123, "BV1xx")
    call = fake.calls[-1]
    assert call["params"]["csrf"] == "CSRF" and call["params"]["t"] > 0
    assert call["headers"]["Origin"] == "https://member.bilibili.com"
    body = call["json"]
    assert body["tag"] == "卡拉OK,字幕"
    assert body["videos"] == [{"filename": "n2412abc", "title": "成片", "desc": ""}]
    assert body["dtime"] == 1_900_000_000 and body["copyright"] == 1 and "aid" not in body


def test_submit_reports_bilibili_message() -> None:
    fake = FakeHttp()
    fake.replies["/x/vu/web/add/v3"] = {"code": 21058, "message": "分P数量已达上限"}

    with pytest.raises(BilibiliApiError) as caught:
        CreatorApi(make_session(fake)).submit(_draft())

    assert caught.value.code == 21058
    assert "分P数量已达上限" in str(caught.value)


def _paths(fake: FakeHttp) -> list[str]:
    return [urlsplit(call["url"]).path for call in fake.calls]


def test_submit_asks_the_captcha_precheck_once_before_adding() -> None:
    fake = FakeHttp()
    fake.replies["/x/geetest/pre/add"] = {"code": 0, "data": {"success": 0, "gt": "", "challenge": "",
                                                              "limit": {"add": False}}}

    CreatorApi(make_session(fake)).submit(_draft())

    assert _paths(fake) == ["/x/geetest/pre/add", "/x/vu/web/add/v3"]
    assert fake.calls[0]["method"] == "GET"


def test_submit_stops_without_adding_when_a_captcha_is_issued() -> None:
    from krok_helper.bilibili_publish.api import SubmitCaptchaRequiredError

    fake = FakeHttp()
    fake.replies["/x/geetest/pre/add"] = {"code": 0, "data": {"success": 1, "gt": "g", "challenge": "c"}}

    with pytest.raises(SubmitCaptchaRequiredError) as caught:
        CreatorApi(make_session(fake)).submit(_draft())

    assert _paths(fake) == ["/x/geetest/pre/add"]
    assert "人机验证" in str(caught.value) and "网页投稿" in str(caught.value)


@pytest.mark.parametrize("reply", [{"code": -352, "message": "风控校验失败"}, lambda _call: 1 / 0])
def test_a_failed_precheck_still_submits_once(reply) -> None:
    fake = FakeHttp()
    fake.replies["/x/geetest/pre/add"] = reply

    CreatorApi(make_session(fake)).submit(_draft())

    assert _paths(fake) == ["/x/geetest/pre/add", "/x/vu/web/add/v3"]


def test_edit_does_not_ask_the_submission_precheck() -> None:
    fake = FakeHttp()

    CreatorApi(make_session(fake)).edit(_draft(aid=123))

    assert _paths(fake) == ["/x/vu/web/edit"]


def test_submit_without_login_cookie_is_refused_before_any_request() -> None:
    fake = FakeHttp()

    with pytest.raises(NotLoggedInError):
        CreatorApi(make_session(fake, logged_in=False)).submit(_draft())

    assert fake.calls == []


@pytest.mark.parametrize(
    "overrides",
    [
        {"title": "  "},
        {"title": "字" * 81},
        {"tid": 0},
        {"tags": []},
        {"tags": [f"t{i}" for i in range(11)]},
        {"videos": []},
        {"videos": [VideoPart("")]},
        {"copyright": 2, "source": ""},
    ],
)
def test_invalid_drafts_are_rejected(overrides) -> None:
    with pytest.raises(DraftError):
        _draft(**overrides).validate()


def _view(**archive_overrides):
    archive = {"aid": 123, "mid": 7, "title": "旧标题", "tid": 31, "tag": "a,b", "copyright": 1, "desc": "旧简介",
               "is_dolby": 1, "lossless_music": 1, "human_type2": {"id": 1003, "name": "音乐"}, "topic_id": 5,
               "limited_free": 1, "staffs": [], "desc_v2": [{"raw_text": "旧简介", "type_id": 1, "biz_id": ""}]}
    archive.update(archive_overrides)
    return {"code": 0, "data": {
        "archive": archive,
        "videos": [{"filename": "n1", "title": "P1", "cid": 1001}, {"filename": "n2", "title": "P2", "cid": 1002}],
        "reply": {"aid": 123, "state": 0, "up_selection": True},
    }}


def test_edit_round_trips_unmodelled_fields_and_keeps_part_cids() -> None:
    fake = FakeHttp()
    fake.replies["/x/vupre/web/archive/view"] = _view()
    fake.replies["/x/vu/web/edit"] = {"code": 0, "data": {"aid": 123, "bvid": "BV1xx"}}
    creator = CreatorApi(make_session(fake))

    draft = creator.load_draft(bvid="BV1xx")
    draft.title = "新标题"
    draft.videos.append(VideoPart("n3", "P3"))
    creator.edit(draft)

    view = next(call for call in fake.calls if urlsplit(call["url"]).path == "/x/vupre/web/archive/view")
    assert view["params"]["bvid"] == "BV1xx"
    body = fake.calls[-1]["json"]
    assert fake.calls[-1]["params"]["csrf"] == "CSRF"
    assert body["aid"] == 123 and body["title"] == "新标题" and body["tag"] == "a,b"
    assert body["human_type2"] == 1003 and body["topic_id"] == 5
    assert "mid" not in body and "staffs" not in body  # read-only view fields stay out
    assert body["dolby"] == 1 and body["lossless_music"] == 1
    assert body["up_selection_reply"] is True
    assert "up_close_reply" not in body and "up_close_danmu" not in body
    assert "limited_free" not in body
    assert body["desc_v2"] == [{"raw_text": "旧简介", "type": 1, "biz_id": ""}]
    assert [part.get("cid") for part in body["videos"]] == [1001, 1002, None]


def test_joint_submission_edit_is_refused_before_any_write() -> None:
    fake = FakeHttp()
    fake.replies["/x/vupre/web/archive/view"] = _view(staffs=[{"apply_staff_mid": 9, "apply_title": "混音"}])
    creator = CreatorApi(make_session(fake))

    draft = creator.load_draft(bvid="BV1xx")
    with pytest.raises(DraftError):
        creator.edit(draft)

    assert not any(urlsplit(call["url"]).path == "/x/vu/web/edit" for call in fake.calls)


def test_schedule_window_comes_from_creator_center_and_is_enforced() -> None:
    fake = FakeHttp()
    fake.replies["/x/vupre/web/archive/pre"] = {"code": 0, "data": {"myinfo": {
        "deftime": 1000, "deftime_end": 2000, "deftime_msg": "发布时间离当前时间必须≥5分钟且≤15天，请重新选择"}}}
    creator = CreatorApi(make_session(fake))

    window = creator.schedule_window()

    assert window == ScheduleWindow(1000, 2000, "发布时间离当前时间必须≥5分钟且≤15天，请重新选择")
    _draft(dtime=1500).validate(window)
    with pytest.raises(DraftError, match="≤15天"):
        creator.submit(_draft(dtime=2001), window)
    assert not any(urlsplit(call["url"]).path == "/x/vu/web/add/v3" for call in fake.calls)


def test_new_submission_leaves_unknown_switches_to_bilibili_defaults() -> None:
    body = _draft().to_payload()

    assert not {"up_close_reply", "up_close_danmu", "up_selection_reply", "dtime"} & body.keys()
    assert _draft(up_close_danmu=True).to_payload()["up_close_danmu"] is True


def test_watermark_is_sent_like_the_upload_page() -> None:
    assert "watermark" not in _draft().to_payload()
    assert _draft(watermark=1).to_payload()["watermark"] == {"state": 1}
    assert _draft(watermark=0).to_payload()["watermark"] == {"state": 0}
    # Reposts never carry the uploader watermark.
    assert _draft(watermark=1, copyright=2, source="BV1x").to_payload()["watermark"] == {"state": 0}


def test_watermark_default_and_edit_state_come_from_the_creator_center() -> None:
    assert CreatorApi.watermark_default({"watermark": {"state": 1, "position": 2}}) is True
    assert CreatorApi.watermark_default({"watermark": {"state": 0}}) is False
    assert CreatorApi.watermark_default({}) is False

    view = {"archive": {"title": "t", "tid": 1, "aid": 5}, "videos": [], "watermark": {"state": 1, "position": 0}}
    assert ArchiveDraft.from_archive_view(view).watermark == 1
    assert ArchiveDraft.from_archive_view({"archive": {"title": "t", "tid": 1}}).watermark is None


def test_archive_list_and_partitions_are_parsed() -> None:
    fake = FakeHttp()
    fake.replies["/x/web/archives"] = {"code": 0, "data": {
        "page": {"pn": 2, "ps": 10, "count": 31},
        "arc_audits": [
            {"Archive": {"aid": 1, "bvid": "BV1a", "mid": 7, "title": "歌", "state": -2,
                         "state_desc": "已退回", "reject_reason": "封面不合规", "ptime": 5}},
            {"Archive": {"aid": 2, "bvid": "BV1b", "mid": 99, "is_staff": 1, "title": "合作", "state": 0}},
        ],
    }}
    fake.replies["/x/vupre/web/archive/pre"] = {"code": 0, "data": {"typelist": [
        {"id": 3, "name": "音乐", "children": [{"id": 31, "name": "翻唱", "desc": "翻唱作品"}, {"id": 0}]},
    ]}}
    creator = CreatorApi(make_session(fake))

    page = creator.archives(page=2)
    partitions = creator.partitions()

    assert page.total == 31 and page.page == 2
    assert page.items[0].bvid == "BV1a" and page.items[0].reject_reason == "封面不合规"
    assert page.items[0].editable_by(7)
    assert page.items[1].is_joint and not page.items[1].editable_by(7)
    assert [(p.tid, p.name, p.parent_name) for p in partitions] == [(31, "翻唱", "音乐")]


def test_add_to_season_uses_first_part_cid() -> None:
    fake = FakeHttp()
    fake.replies["/x/vupre/web/archive/view"] = {"code": 0, "data": {"archive": {}, "videos": []}}
    fake.replies["/x/web-interface/view"] = {"code": 0, "data": {"cid": 555, "pages": [{"cid": 555}]}}

    CreatorApi(make_session(fake)).add_to_season(77, 123, "歌")

    call = fake.calls[-1]
    assert urlsplit(call["url"]).path == "/x2/creative/web/season/section/episodes/add"
    assert call["params"] == {"csrf": "CSRF"}
    assert call["json"]["sectionId"] == 77
    assert call["json"]["episodes"] == [{"aid": 123, "cid": 555, "title": "歌", "charging_pay": 0}]


def test_add_to_season_prefers_creator_view_for_archives_in_review() -> None:
    fake = FakeHttp()
    fake.replies["/x/vupre/web/archive/view"] = {"code": 0, "data": {"archive": {"aid": 123},
                                                                  "videos": [{"cid": 777, "filename": "n1"}]}}

    CreatorApi(make_session(fake)).add_to_season(77, 123, "歌")

    assert fake.calls[-1]["json"]["episodes"][0]["cid"] == 777
    assert not any(urlsplit(call["url"]).path == "/x/web-interface/view" for call in fake.calls)


def test_cover_upload_sends_data_uri() -> None:
    fake = FakeHttp()
    fake.replies["/x/vu/web/cover/up"] = {"code": 0, "data": {"url": "https://i0.hdslb.com/c.jpg"}}

    url = CreatorApi(make_session(fake)).upload_cover(b"\xff\xd8jpeg")

    assert url == "https://i0.hdslb.com/c.jpg"
    form = fake.calls[-1]["data"]
    assert form["csrf"] == "CSRF" and form["cover"].startswith("data:image/jpeg;base64,")


def test_session_copies_login_cookies_and_web_headers() -> None:
    fake = FakeHttp()
    session = make_session(fake)

    assert {cookie.name for cookie in fake.cookies} == {"bili_jct", "SESSDATA", "DedeUserID"}
    assert fake.headers["Referer"] == "https://member.bilibili.com/"
    assert session.mid == 7


def test_api_module_uses_web_endpoints_only() -> None:
    """No client app endpoints (they need app keys) may creep in."""

    urls = [value for name, value in vars(api_module).items() if name.endswith("_URL")]
    assert urls and not any("/x/vu/app/" in url or "/x/vu/client/" in url or "access_key" in url for url in urls)


# -- publish pipeline -------------------------------------------------------

from krok_helper.bilibili_publish.publish import (  # noqa: E402
    STAGE_SUBMIT,
    PartSource,
    PublishPlan,
    check_plan,
    run_publish,
)


def _publish_fake() -> FakeHttp:
    fake = FakeHttp()
    fake.replies["/x/vu/web/cover/up"] = {"code": 0, "data": {"url": "https://i0.hdslb.com/c.jpg"}}
    fake.replies["/x/vu/web/add/v3"] = {"code": 0, "data": {"aid": 321, "bvid": "BV1new"}}
    fake.replies["/x/vu/web/edit"] = {"code": 0, "data": {"aid": 123, "bvid": "BV1xx"}}
    fake.replies["/preupload"] = None
    return fake


def test_run_publish_uploads_parts_cover_then_submits(video, monkeypatch) -> None:
    from krok_helper.bilibili_publish import upload as upload_module

    monkeypatch.setattr(upload_module, "choose_line", lambda _session: LINE)
    fake = _publish_fake()
    stages: list[str] = []
    plan = PublishPlan(
        draft=ArchiveDraft(title="歌", tid=31, tags=["卡拉OK"]),
        parts=[PartSource("on_vocal", path=video), PartSource("off_vocal", path=video)],
        cover_image=b"\xff\xd8jpeg",
    )

    outcome = run_publish(CreatorApi(make_session(fake)), plan, progress=lambda p: stages.append(p.stage))

    assert outcome.result.bvid == "BV1new" and not outcome.edited
    submit = next(call for call in fake.calls if urlsplit(call["url"]).path == "/x/vu/web/add/v3")
    assert [part["title"] for part in submit["json"]["videos"]] == ["on_vocal", "off_vocal"]
    assert submit["json"]["cover"] == "https://i0.hdslb.com/c.jpg"
    assert stages[-1] == STAGE_SUBMIT and stages.index("cover") < stages.index(STAGE_SUBMIT)


def test_run_publish_edit_keeps_existing_parts_without_uploading() -> None:
    fake = _publish_fake()
    draft = ArchiveDraft(title="改", tid=31, tags=["a"], aid=123, cover="https://old/cover.jpg")
    plan = PublishPlan(draft=draft, parts=[PartSource("新标题", existing=VideoPart("n1", "P1", cid=1001))])

    outcome = run_publish(CreatorApi(make_session(fake)), plan)

    assert outcome.edited
    assert not any(urlsplit(call["url"]).path in ("/preupload", "/x/vu/web/cover/up") for call in fake.calls)
    body = fake.calls[-1]["json"]
    assert body["videos"] == [{"filename": "n1", "title": "新标题", "desc": "", "cid": 1001}]
    assert body["cover"] == "https://old/cover.jpg"


@pytest.mark.parametrize(
    "plan_kwargs",
    [
        {"parts": []},
        {"cover_image": b""},
        {"draft": ArchiveDraft(title="", tid=31, tags=["a"])},
        {"parts": [PartSource("x", path=Path("does-not-exist.mp4"))]},
    ],
)
def test_check_plan_rejects_before_any_upload(video, plan_kwargs) -> None:
    values = dict(draft=ArchiveDraft(title="歌", tid=31, tags=["a"]), parts=[PartSource("p", path=video)],
                  cover_image=b"jpeg")
    values.update(plan_kwargs)
    fake = FakeHttp()

    with pytest.raises(DraftError):
        run_publish(CreatorApi(make_session(fake)), PublishPlan(**values))

    assert fake.calls == []


def test_season_failure_is_reported_as_a_warning(video, monkeypatch) -> None:
    from krok_helper.bilibili_publish import upload as upload_module

    monkeypatch.setattr(upload_module, "choose_line", lambda _session: LINE)
    fake = _publish_fake()
    fake.replies["/x/vupre/web/archive/view"] = {"code": 0, "data": {"videos": [{"cid": 9}]}}
    fake.replies["/x2/creative/web/season/section/episodes/add"] = {"code": 20080, "message": "合集已满"}
    plan = PublishPlan(draft=ArchiveDraft(title="歌", tid=31, tags=["a"]), parts=[PartSource("p", path=video)],
                       cover_image=b"jpeg", season_section_id=5)

    outcome = run_publish(CreatorApi(make_session(fake)), plan)

    assert outcome.result.bvid == "BV1new"
    assert len(outcome.warnings) == 1 and "合集已满" in outcome.warnings[0]


@pytest.mark.parametrize(
    ("state", "reject_reason", "kind"),
    [(0, "", "published"), (-50, "", "private"), (-40, "", "scheduled"), (-2, "", "rejected"),
     (-1, "", "reviewing"), (-30, "画面问题", "rejected")],
)
def test_archive_kind_follows_creator_center_states(state, reject_reason, kind) -> None:
    archive = ArchiveSummary(1, "BV1", "t", "", state, str(state), 0, reject_reason=reject_reason)
    assert archive.kind == kind


def _season_entry(season_id=10, *, sections=((20, "正片", 3),), is_end=0, state=0):
    return {
        "season": {"id": season_id, "title": "合集", "desc": "说明", "cover": "https://c/s.jpg", "isEnd": is_end,
                   "state": state, "mtime": 5},
        "sections": {"sections": [{"id": sid, "title": title, "type": 1, "seasonId": season_id, "epCount": count}
                                  for sid, title, count in sections]},
        "seasonStat": {"view": 1200, "subscription": 34},
    }


def test_collections_parse_sections_and_counts() -> None:
    fake = FakeHttp()
    fake.replies["/x2/creative/web/seasons"] = {"code": 0, "data": {"seasons": [
        _season_entry(sections=((20, "正片", 3), (21, "番外", 2)), is_end=1), {"season": {}},
    ]}}

    (collection,) = CreatorApi(make_session(fake)).collections()

    assert collection.id == 10 and collection.is_end and collection.views == 1200 and collection.subscriptions == 34
    assert [s.id for s in collection.sections] == [20, 21]
    assert collection.episode_count == 5 and collection.main_section.title == "正片"
    sections = CreatorApi(make_session(fake)).season_sections()
    assert [(s.season_id, s.section_id, s.section_title) for s in sections] == [(10, 20, "正片"), (10, 21, "番外")]


def test_collection_episodes_come_sorted_by_order() -> None:
    fake = FakeHttp()
    fake.replies["/x2/creative/web/season/section"] = {"code": 0, "data": {"episodes": [
        {"id": 2, "title": "b", "aid": 22, "bvid": "BV2", "cid": 9, "order": 2},
        {"id": 1, "title": "a", "archiveTitle": "A", "aid": 11, "bvid": "BV1", "cid": 8, "order": 1},
    ]}}

    episodes = CreatorApi(make_session(fake)).collection_episodes(20)

    assert [e.id for e in episodes] == [1, 2] and episodes[0].archive_title == "A"
    assert fake.calls[-1]["params"] == {"id": 20}


def test_collection_writes_use_creator_center_payloads() -> None:
    from krok_helper.bilibili_publish.api import Collection

    fake = FakeHttp()
    for path in ("/x2/creative/web/season/add", "/x2/creative/web/season/edit", "/x2/creative/web/season/del",
                 "/x2/creative/web/season/section/edit", "/x2/creative/web/season/section/episode/del"):
        fake.replies[path] = {"code": 0, "data": 99}
    api = CreatorApi(make_session(fake))
    collection = Collection.from_payload(_season_entry(sections=((20, "正片", 2), (21, "番外", 0))))

    assert api.create_collection("新", "d", "https://c/n.jpg") == 99
    create = fake.calls[-1]
    assert create["params"] == {"csrf": "CSRF"} and create["json"]["title"] == "新"

    api.edit_collection(collection, title="改", desc="", cover="https://c/s.jpg", is_end=True)
    edit = fake.calls[-1]["json"]
    assert edit["season"]["id"] == 10 and edit["season"]["isEnd"] == 1 and edit["season"]["title"] == "改"
    assert edit["sorts"] == [{"id": 20, "sort": 1}, {"id": 21, "sort": 2}]

    api.reorder_episodes(collection.sections[0], [5, 3, 4])
    reorder = fake.calls[-1]["json"]
    assert reorder["section"] == {"id": 20, "type": 1, "seasonId": 10, "title": "正片"}
    assert reorder["sorts"] == [{"id": 5, "sort": 1}, {"id": 3, "sort": 2}, {"id": 4, "sort": 3}]

    from krok_helper.bilibili_publish.api import CollectionEpisode

    fake.replies["/x2/creative/web/season/section/episode/edit"] = {"code": 0, "data": None}
    episode = CollectionEpisode(3, "旧单集标题", "稿件标题", 33, "BV3", 333, 2)
    api.rename_episode(collection.sections[0], episode, "新单集标题", [5, 3, 4])
    rename = fake.calls[-1]
    assert urlsplit(rename["url"]).path.endswith("/season/section/episode/edit") and rename["params"] == {"csrf": "CSRF"}
    assert rename["json"] == {
        "id": 3, "aid": 33, "cid": 333, "title": "新单集标题", "seasonId": 10, "sectionId": 20, "order": 2,
        "sorts": [{"id": 5, "sort": 1}, {"id": 3, "sort": 2}, {"id": 4, "sort": 3}],
    }

    from krok_helper.bilibili_publish.api import EditTooFrequentError

    fake.replies["/x2/creative/web/season/section/episode/edit"] = {"code": 20111, "message": "合集编辑过于频繁"}
    with pytest.raises(EditTooFrequentError) as caught:
        api.rename_episode(collection.sections[0], episode, "又改", [5, 3, 4])
    assert caught.value.code == 20111 and "过于频繁" in str(caught.value)

    api.remove_episode(5)
    assert fake.calls[-1]["data"] == {"id": 5, "csrf": "CSRF"}
    api.delete_collection(10)
    assert urlsplit(fake.calls[-1]["url"]).path.endswith("/season/del")
    assert fake.calls[-1]["data"] == {"id": 10, "csrf": "CSRF"}


def test_captcha_demand_becomes_its_own_error() -> None:
    from krok_helper.bilibili_publish.api import CaptchaRequiredError

    fake = FakeHttp()
    fake.replies["/x2/creative/web/season/add"] = {"code": 601, "message": "", "data": {"v_voucher": "x"}}

    with pytest.raises(CaptchaRequiredError) as caught:
        CreatorApi(make_session(fake)).create_collection("新")
    assert caught.value.code == 601 and "人机验证" in str(caught.value)


def test_run_publish_uploads_the_4_3_cover_as_cover43(video, monkeypatch) -> None:
    from krok_helper.bilibili_publish import upload as upload_module

    monkeypatch.setattr(upload_module, "choose_line", lambda _session: LINE)
    fake = _publish_fake()
    plan = PublishPlan(
        draft=ArchiveDraft(title="歌", tid=31, tags=["卡拉OK"]),
        parts=[PartSource("P1", path=video)],
        cover_image=b"\xff\xd8main",
        cover43_image=b"\xff\xd8home",
    )

    run_publish(CreatorApi(make_session(fake)), plan)

    uploads = [call for call in fake.calls if urlsplit(call["url"]).path == "/x/vu/web/cover/up"]
    assert len(uploads) == 2
    submit = fake.calls[-1]["json"]
    assert submit["cover"] == submit["cover43"] == "https://i0.hdslb.com/c.jpg"


def test_edit_keeps_cover43_from_the_creator_view() -> None:
    draft = ArchiveDraft.from_archive_view({"archive": {"title": "t", "tid": 1, "cover": "https://c/16.jpg",
                                                        "cover43": "https://c/43.jpg"}, "videos": []})
    assert draft.cover43 == "https://c/43.jpg"
    assert draft.to_payload()["cover43"] == "https://c/43.jpg"
    assert ArchiveDraft(title="t", tid=1).to_payload()["cover43"] == ""


def test_desc_mentions_become_desc_v2_segments_like_the_creator_center() -> None:
    from krok_helper.bilibili_publish.models import build_desc_v2, desc_from_desc_v2, desc_with_mention_spaces

    mentions = {"沙理戰-動漫遊戲頻道-": "407183085", "ab": "1", "abc": "2"}
    desc = desc_with_mention_spaces("剪辑原作者@沙理戰-動漫遊戲頻道-  \n感谢@ab 和@abc，@路人 只是文字@ab", mentions)
    # Every linked @ gets the one space Bilibili reads back after it; an unknown @ stays text.
    assert desc == "剪辑原作者@沙理戰-動漫遊戲頻道-  \n感谢@ab 和@abc ，@路人 只是文字@ab "
    segments = build_desc_v2(desc, mentions)

    assert segments == [
        {"raw_text": "剪辑原作者", "type": 1, "biz_id": ""},
        {"raw_text": "沙理戰-動漫遊戲頻道-", "type": 2, "biz_id": "407183085"},
        {"raw_text": " \n感谢", "type": 1, "biz_id": ""},  # the @'s own space is not repeated here
        {"raw_text": "ab", "type": 2, "biz_id": "1"},
        {"raw_text": "和", "type": 1, "biz_id": ""},
        {"raw_text": "abc", "type": 2, "biz_id": "2"},  # the longer known name wins
        {"raw_text": "，@路人 只是文字", "type": 1, "biz_id": ""},
        {"raw_text": "ab", "type": 2, "biz_id": "1"},
    ]
    assert desc_from_desc_v2(segments) == desc
    assert build_desc_v2("", {"ab": "1"}) == []
    assert desc_with_mention_spaces("没有@", {}) == "没有@"


def test_resaving_an_archive_sends_desc_v2_as_the_creator_center_saved_it() -> None:
    from krok_helper.bilibili_publish.models import desc_from_desc_v2

    # Shaped like a real archive: two @ users side by side, each followed by two spaces in desc.
    saved = [{"raw_text": "现场", "type": 1, "biz_id": ""},
             {"raw_text": "甲", "type": 2, "biz_id": "12854682"},
             {"raw_text": " ", "type": 1, "biz_id": ""},
             {"raw_text": "AuroraNeko", "type": 2, "biz_id": "152248087"},
             {"raw_text": " 以及一位\n结尾", "type": 1, "biz_id": ""}]
    desc = "现场@甲  @AuroraNeko  以及一位\n结尾"
    assert desc_from_desc_v2(saved) == desc
    fake = FakeHttp()
    fake.replies["/x/vupre/web/archive/view"] = _view(desc=desc, desc_v2=saved)
    fake.replies["/x/vu/web/edit"] = {"code": 0, "data": {"aid": 123, "bvid": "BV1xx"}}
    creator = CreatorApi(make_session(fake))

    creator.edit(creator.load_draft(bvid="BV1xx"))
    body = fake.calls[-1]["json"]
    assert body["desc"] == desc and body["desc_v2"] == saved
    assert desc_from_desc_v2(body["desc_v2"]) == body["desc"]


def test_submit_sends_mentions_topic_and_activity() -> None:
    fake = FakeHttp()
    fake.replies["/x/vu/web/add/v3"] = {"code": 0, "data": {"aid": 1, "bvid": "BV1"}}
    draft = _draft(desc="感谢 @up主 的视频", mentions={"up主": "99", "没写进简介": "5"},
                   topic_id=1352734, topic_name="卡拉OK挑战", mission_id=4076159)

    CreatorApi(make_session(fake)).submit(draft)

    body = fake.calls[-1]["json"]
    assert body["desc"] == "感谢 @up主 的视频"
    assert body["desc_v2"] == [
        {"raw_text": "感谢 ", "type": 1, "biz_id": ""},
        {"raw_text": "up主", "type": 2, "biz_id": "99"},
        {"raw_text": "的视频", "type": 1, "biz_id": ""},
    ]
    assert body["topic_id"] == 1352734 and body["mission_id"] == 4076159
    assert body["topic_detail"] == {"from_topic_id": 1352734, "from_source": "arc.web.recommend"}
    assert body["tag"].split(",")[0] == "卡拉OK挑战"


def test_submit_without_topic_sends_none() -> None:
    fake = FakeHttp()
    fake.replies["/x/vu/web/add/v3"] = {"code": 0, "data": {"aid": 1, "bvid": "BV1"}}
    CreatorApi(make_session(fake)).submit(_draft())
    body = fake.calls[-1]["json"]
    assert "topic_id" not in body and "mission_id" not in body and "topic_detail" not in body


def test_edit_reads_mentions_and_topic_and_rebuilds_desc_v2_from_the_new_text() -> None:
    fake = FakeHttp()
    fake.replies["/x/vupre/web/archive/view"] = _view(
        desc="原作者@某人 ", tag="卡拉OK挑战,a", topic_id=77, topic_name="卡拉OK挑战", mission_id=88,
        desc_v2=[{"raw_text": "原作者", "type_id": 1, "biz_id": ""},
                 {"raw_text": "某人", "type_id": 2, "biz_id": "123"},
                 {"raw_text": " ", "type_id": 1, "biz_id": ""}])
    fake.replies["/x/vu/web/edit"] = {"code": 0, "data": {"aid": 123, "bvid": "BV1xx"}}
    creator = CreatorApi(make_session(fake))

    draft = creator.load_draft(bvid="BV1xx")
    assert draft.mentions == {"某人": "123"}
    assert (draft.topic_id, draft.topic_name, draft.mission_id) == (77, "卡拉OK挑战", 88)
    assert draft.tags == ["a"]  # the topic name is sent again in front, not kept twice

    draft.desc = "新简介，原作者@某人"
    creator.edit(draft)
    body = fake.calls[-1]["json"]
    assert body["desc"] == "新简介，原作者@某人 "  # the space Bilibili reads back after an @
    assert body["desc_v2"] == [{"raw_text": "新简介，原作者", "type": 1, "biz_id": ""},
                               {"raw_text": "某人", "type": 2, "biz_id": "123"}]
    assert body["tag"] == "卡拉OK挑战,a" and body["topic_id"] == 77 and body["mission_id"] == 88
    assert "topic_detail" not in body

    draft.topic_id, draft.topic_name, draft.mission_id = 0, "", 0
    creator.edit(draft)
    body = fake.calls[-1]["json"]
    assert body["topic_id"] == 0 and body["mission_id"] == 0 and body["tag"] == "a"


def test_mention_search_lists_followed_users_first_once() -> None:
    fake = FakeHttp()
    fake.replies["/x/polymer/web-dynamic/v1/mention/search"] = {"code": 0, "data": {"groups": [
        {"group_type": 4, "group_name": "其他", "items": [
            {"uid": "2", "name": "乙", "fans": 5}, {"uid": "1", "name": "甲", "fans": 9}]},
        {"group_type": 2, "group_name": "我的关注", "items": [{"uid": "1", "name": "甲", "fans": 9}]},
    ]}}
    users = CreatorApi(make_session(fake)).search_mentions(" 甲 ")

    assert fake.calls[-1]["params"] == {"keyword": "甲"}
    assert [(user.uid, user.name, user.followed) for user in users] == [("1", "甲", True), ("2", "乙", False)]
    assert CreatorApi(make_session(fake)).search_mentions("  ") == []


def test_topics_are_recommended_and_searched() -> None:
    fake = FakeHttp()
    fake.replies["/x/vupre/web/topic/type"] = {"code": 0, "data": {"topics": [
        {"topic_id": 11, "topic_name": "有奖", "mission_id": 22, "activity_text": "有奖活动",
         "activity_description": "投稿赢奖品"},
        {"topic_id": 12, "topic_name": "普通", "mission_id": 0},
    ]}}
    fake.replies["/x/vupre/web/topic/search"] = {"code": 0, "data": {"result": {"topics": [
        {"id": 31, "name": "翻唱", "mission_id": 41, "activity_sign": "有奖活动", "act_protocol": "赢大奖"},
    ]}}}
    creator = CreatorApi(make_session(fake))

    recommended = creator.recommend_topics(31, "标题")
    assert fake.calls[-1]["params"]["type_id"] == 31 and fake.calls[-1]["params"]["title"] == "标题"
    assert [(t.id, t.name, t.is_activity, t.activity_detail) for t in recommended] == [
        (11, "有奖", True, "投稿赢奖品"), (12, "普通", False, "")]
    found = creator.search_topics("翻唱")
    assert fake.calls[-1]["params"]["keywords"] == "翻唱"
    assert [(t.id, t.mission_id, t.activity) for t in found] == [(31, 41, "有奖活动")]


def _staff_pre(**qualification):
    v2 = {"staff_auth": True, "black": False, "tips": {
        "cnt_remaining_tips": [{"text": "12月剩余联合投稿发起次数："}, {"text": "6次"}],
        "cnt_empty_tips": [{"text": "本月次数已用完"}]}}
    v1 = {"black": False, "rating": True, "cnt_remaining": 6}
    v1.update(qualification)
    return {
        "myinfo": {"staff_qualification": v1, "staff_qualification_v2": v2},
        "common_staff_conf": {"max_staff": 10, "titles": ["参演", "混音", "曲绘"]},
        "staff_conf": {"typelist": [{"typeid": 28, "max_staff": 10, "titles": ["作词", "作曲", "混音"]}]},
    }


def test_staff_config_reads_qualification_and_roles_per_partition() -> None:
    from krok_helper.bilibili_publish.api import StaffConfig

    config = StaffConfig.from_pre(_staff_pre())
    assert config.allowed and config.remaining == 6 and config.max_staff == 10
    assert config.notice == "12月剩余联合投稿发起次数：6次"
    assert config.titles_for(28) == ("作词", "作曲", "混音")
    assert config.titles_for(21) == ("参演", "混音", "曲绘")  # partitions without their own list

    used_up = StaffConfig.from_pre(_staff_pre(cnt_remaining=0))
    assert not used_up.allowed and used_up.notice == "本月次数已用完"
    assert not StaffConfig.from_pre({}).allowed


# Shaped like an account with 74 followers on 2026-12-10: no qualification of its own, but
# ``archive/white`` lets it join activities, and ``archive/pre`` lists which ones count.
_STAFF_WHITE = {"staff_activity": [{"typeid": 22, "mission_ids": [12696]}]}


def _activity_pre(*, type_mode: int = 0, **qualification):
    pre = _staff_pre(rating=False, **qualification)
    pre["myinfo"]["staff_qualification_v2"]["staff_auth"] = False
    pre["type_mode"] = type_mode
    pre["common_staff_conf"]["missions"] = [4071453, 4074897]
    pre["staff_activity_conf"] = {"typelist": [
        {"typeid": 31, "max_staff": 5, "titles": ["演唱", "混音"], "mission_ids": [4071453]}]}
    return pre


def test_an_activity_opens_joint_submissions_for_one_archive() -> None:
    from krok_helper.bilibili_publish.api import StaffConfig, StaffRule

    # New partition mode: one list of activities, and the general roles.
    config = StaffConfig.from_pre(_activity_pre(type_mode=2), _STAFF_WHITE)
    assert not config.allowed and config.may_unlock
    assert config.rule_for(21, 0) is None and config.rule_for(21, 4076159) is None
    assert config.rule_for(21, 4074897) == StaffRule(("参演", "混音", "曲绘"), 10, via_activity=True)

    # Old partitions: each has its own activities, roles and limit.
    old = StaffConfig.from_pre(_activity_pre(), _STAFF_WHITE)
    assert old.rule_for(31, 4071453) == StaffRule(("演唱", "混音"), 5, via_activity=True)
    assert old.rule_for(31, 4074897) is None and old.rule_for(28, 4071453) is None

    # Not for accounts the upload page keeps off activities, banned ones, or a used-up month.
    assert not StaffConfig.from_pre(_activity_pre(type_mode=2), {"staff_activity": []}).unlocks(21, 4074897)
    assert not StaffConfig.from_pre(_activity_pre(type_mode=2)).may_unlock
    assert not StaffConfig.from_pre(_activity_pre(type_mode=2, black=True), _STAFF_WHITE).unlocks(21, 4074897)
    assert not StaffConfig.from_pre(_activity_pre(type_mode=2, cnt_remaining=0), _STAFF_WHITE).may_unlock

    # A qualified account needs no activity; in the new mode it gets the general roles.
    qualified = StaffConfig.from_pre(dict(_staff_pre(), type_mode=2), _STAFF_WHITE)
    assert not qualified.may_unlock and qualified.rule_for(28, 0) == StaffRule(("参演", "混音", "曲绘"), 10)


def test_staff_config_reads_white_and_survives_it_failing() -> None:
    fake = FakeHttp()
    fake.replies["/x/vupre/web/archive/pre"] = {"code": 0, "data": _activity_pre(type_mode=2)}
    fake.replies["/x/vupre/web/archive/white"] = {"code": 0, "data": _STAFF_WHITE}
    creator = CreatorApi(make_session(fake))
    assert creator.staff_config().unlocks(21, 4074897)

    fake.replies["/x/vupre/web/archive/white"] = {"code": -500, "message": "busy"}
    assert not creator.staff_config().may_unlock  # the account's own qualification still stands
    with pytest.raises(BilibiliApiError):
        creator.staff_config(strict=True)


def test_run_publish_asks_again_whether_the_activity_still_opens_joint_submissions(video, monkeypatch) -> None:
    from krok_helper.bilibili_publish import upload as upload_module
    from krok_helper.bilibili_publish.models import StaffMember

    monkeypatch.setattr(upload_module, "choose_line", lambda _session: LINE)
    fake = _publish_fake()
    fake.replies["/x/vupre/web/archive/pre"] = {"code": 0, "data": _activity_pre(type_mode=2)}
    fake.replies["/x/vupre/web/archive/white"] = {"code": 0, "data": _STAFF_WHITE}
    creator = CreatorApi(make_session(fake))

    def plan(mission_id: int, members: int = 1) -> PublishPlan:
        draft = ArchiveDraft(title="歌", tid=21, tags=["a"], topic_id=1, topic_name="翻唱", mission_id=mission_id,
                             staff_members=[StaffMember(100 + i, "混音") for i in range(members)])
        return PublishPlan(draft=draft, parts=[PartSource("p", path=video)], cover_image=b"jpeg")

    with pytest.raises(DraftError):
        run_publish(creator, plan(4076159))  # the activity has dropped out of Bilibili's list since
    assert not any(urlsplit(call["url"]).path in ("/preupload", "/x/vu/web/add/v3") for call in fake.calls)

    outcome = run_publish(creator, plan(4074897))
    assert outcome.result.bvid == "BV1new"
    assert fake.calls[-1]["json"]["staffs"] == [{"title": "混音", "mid": 100}]

    fake.calls.clear()
    run_publish(creator, PublishPlan(draft=ArchiveDraft(title="歌", tid=21, tags=["a"]),
                                     parts=[PartSource("p", path=video)], cover_image=b"jpeg"))
    assert not any(urlsplit(call["url"]).path == "/x/vupre/web/archive/white" for call in fake.calls)


def test_staff_search_marks_users_who_cannot_join() -> None:
    fake = FakeHttp()
    fake.replies["/x/web/staff/user/search"] = {"code": 0, "data": {"users": [
        {"mid": 348912, "name": "凛夜", "face": "http://i0/f.jpg", "can_apply": True},
        {"mid": 5, "name": "封禁", "can_apply": True, "is_black": True},
        {"mid": 6, "name": "不可", "can_apply": False},
    ]}}
    found = CreatorApi(make_session(fake)).search_staff(" 凛夜 ")
    assert fake.calls[-1]["params"] == {"kw": "凛夜"}
    assert [(user.mid, user.uid, user.can_apply) for user in found] == [
        (348912, "348912", True), (5, "5", False), (6, "6", False)]


def test_joint_submission_sends_staffs_with_roles() -> None:
    from krok_helper.bilibili_publish.models import StaffMember

    fake = FakeHttp()
    fake.replies["/x/vu/web/add/v3"] = {"code": 0, "data": {"aid": 1, "bvid": "BV1"}}
    draft = _draft(staff_members=[StaffMember(348912, "混音", "凛夜"), StaffMember(9, " 曲绘 ")])
    CreatorApi(make_session(fake)).submit(draft)
    assert fake.calls[-1]["json"]["staffs"] == [{"title": "混音", "mid": 348912}, {"title": "曲绘", "mid": 9}]


@pytest.mark.parametrize(
    "overrides",
    [
        {"copyright": 2, "source": "BV1"},  # only original works
        {"staff_members": "self"},  # never yourself (bilibili answers 21091 for the whole archive)
        {"staff_members": "dup"},
        {"staff_members": "no_title"},
        {"staff_members": "too_many"},
    ],
)
def test_invalid_joint_submissions_are_refused_before_sending(overrides) -> None:
    from krok_helper.bilibili_publish.models import StaffMember

    members = {
        "self": [StaffMember(7, "混音")],  # make_session's DedeUserID
        "dup": [StaffMember(9, "混音"), StaffMember(9, "曲绘")],
        "no_title": [StaffMember(9, " ")],
        "too_many": [StaffMember(100 + i, "混音") for i in range(11)],
    }
    values = dict(overrides)
    values["staff_members"] = members.get(values.get("staff_members"), [StaffMember(9, "混音")])
    fake = FakeHttp()
    with pytest.raises(DraftError):
        CreatorApi(make_session(fake)).submit(_draft(**values))
    assert not fake.calls


def test_edits_never_send_staffs() -> None:
    from krok_helper.bilibili_publish.models import StaffMember

    payload = _draft(aid=5, staff_members=[StaffMember(9, "混音")]).to_payload()
    assert "staffs" not in payload


def test_find_staff_adds_partial_name_matches_from_the_mention_search() -> None:
    fake = FakeHttp()
    fake.replies["/x/web/staff/user/search"] = {"code": 0, "data": {"users": [
        {"mid": 348912, "name": "凛", "can_apply": True}]}}
    fake.replies["/x/polymer/web-dynamic/v1/mention/search"] = {"code": 0, "data": {"groups": [
        {"group_type": 4, "items": [{"uid": "348912", "name": "凛"}, {"uid": "11", "name": "凛夜delin"}]},
        {"group_type": 2, "items": [{"uid": "348912", "name": "凛", "face": "f"}, {"uid": "12", "name": "小凛"}]},
    ]}}
    found = CreatorApi(make_session(fake)).find_staff("凛")
    assert [(user.mid, user.followed, user.verified) for user in found] == [
        (348912, True, True), (12, True, False), (11, False, False)]


def test_find_staff_survives_one_search_failing() -> None:
    fake = FakeHttp()
    fake.replies["/x/web/staff/user/search"] = {"code": -400, "message": "bad"}
    fake.replies["/x/polymer/web-dynamic/v1/mention/search"] = {"code": 0, "data": {"groups": [
        {"group_type": 4, "items": [{"uid": "11", "name": "凛夜delin"}]}]}}
    assert [user.mid for user in CreatorApi(make_session(fake)).find_staff("凛")] == [11]
    fake.replies["/x/polymer/web-dynamic/v1/mention/search"] = {"code": -400, "message": "bad"}
    with pytest.raises(Exception):
        CreatorApi(make_session(fake)).find_staff("凛")


def test_archive_list_can_leave_out_others_joint_submissions() -> None:
    fake = FakeHttp()
    fake.replies["/x/web/archives"] = {"code": 0, "data": {"arc_audits": [], "page": {"pn": 1, "ps": 30, "count": 0}}}
    api = CreatorApi(make_session(fake))
    api.archives(page_size=30)
    assert fake.calls[-1]["params"]["coop"] == 1
    assert "keyword" not in fake.calls[-1]["params"]
    api.archives(page_size=30, coop=False, keyword="  歌 BV1xx  ")
    assert fake.calls[-1]["params"]["coop"] == 0
    assert fake.calls[-1]["params"]["keyword"] == "歌 BV1xx"

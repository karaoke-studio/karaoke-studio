"""Creator center web endpoints: submit, edit, list and collections (合集)."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import Any

from krok_helper.messages import SourceMessage

from .models import ArchiveDraft, ArchivePage, ArchiveSummary, DraftError, ScheduleWindow
from .session import API_HOST, MEMBER_HOST, BilibiliApiError, CreatorSession, NotLoggedInError, millis

NAV_URL = f"{API_HOST}/x/web-interface/nav"
ARCHIVE_PRE_URL = f"{MEMBER_HOST}/x/vupre/web/archive/pre"
TAG_RECOMMEND_URL = f"{MEMBER_HOST}/x/vupre/web/tag/recommend"
COVER_UPLOAD_URL = f"{MEMBER_HOST}/x/vu/web/cover/up"
SUBMIT_URL = f"{MEMBER_HOST}/x/vu/web/add/v3"
EDIT_URL = f"{MEMBER_HOST}/x/vu/web/edit"
ARCHIVES_URL = f"{MEMBER_HOST}/x/web/archives"
ARCHIVE_VIEW_URL = f"{MEMBER_HOST}/x/vupre/web/archive/view"
SEASONS_URL = f"{MEMBER_HOST}/x2/creative/web/seasons"
SEASON_SECTION_URL = f"{MEMBER_HOST}/x2/creative/web/season/section"
SEASON_EPISODES_ADD_URL = f"{MEMBER_HOST}/x2/creative/web/season/section/episodes/add"
PUBLIC_VIEW_URL = f"{API_HOST}/x/web-interface/view"

# ``status`` values of the archive list, as the creator center tabs use them.
ARCHIVE_STATUS_ALL = "is_pubing,pubed,not_pubed"
ARCHIVE_STATUS_PUBLISHED = "pubed"
ARCHIVE_STATUS_IN_REVIEW = "is_pubing"
ARCHIVE_STATUS_REJECTED = "not_pubed"


@dataclass(frozen=True)
class Account:
    mid: int
    name: str
    face: str


@dataclass(frozen=True)
class Partition:
    tid: int
    name: str
    parent_name: str
    description: str = ""


@dataclass(frozen=True)
class SubmitResult:
    aid: int
    bvid: str


@dataclass(frozen=True)
class SeasonSection:
    season_id: int
    season_title: str
    section_id: int
    section_title: str


class CreatorApi:
    def __init__(self, session: CreatorSession) -> None:
        self.session = session

    # -- account and metadata -------------------------------------------------

    def account(self) -> Account:
        data = self.session.call("GET", NAV_URL, action="nav") or {}
        if not data.get("isLogin"):
            raise NotLoggedInError()
        return Account(mid=int(data.get("mid") or 0), name=str(data.get("uname") or ""), face=str(data.get("face") or ""))

    def archive_pre(self) -> dict[str, Any]:
        return self.session.call("GET", ARCHIVE_PRE_URL, action="archive_pre") or {}

    def partitions(self, pre: dict[str, Any] | None = None) -> list[Partition]:
        """Leaf partitions (二级分区) the account may submit to."""

        result: list[Partition] = []
        for parent in (pre if pre is not None else self.archive_pre()).get("typelist") or []:
            parent_name = str(parent.get("name") or "")
            for child in parent.get("children") or []:
                result.append(
                    Partition(
                        tid=int(child.get("id") or 0),
                        name=str(child.get("name") or ""),
                        parent_name=parent_name,
                        description=str(child.get("desc") or child.get("description") or ""),
                    )
                )
        return [item for item in result if item.tid > 0]

    def schedule_window(self, pre: dict[str, Any] | None = None) -> ScheduleWindow | None:
        """Allowed 定时发布 range; the creator center currently says 5 minutes to 15 days ahead."""

        info = (pre if pre is not None else self.archive_pre()).get("myinfo") or {}
        earliest, latest = int(info.get("deftime") or 0), int(info.get("deftime_end") or 0)
        if not earliest or not latest:
            return None
        return ScheduleWindow(earliest, latest, str(info.get("deftime_msg") or ""))

    def recommend_tags(self, tid: int, title: str, filename: str = "", desc: str = "") -> list[str]:
        params = {
            "upload_id": "",
            "subtype_id": tid,
            "title": title,
            "filename": filename,
            "description": desc,
            "cover_url": "",
            "t": millis(),
        }
        data = self.session.call("GET", TAG_RECOMMEND_URL, params=params, action="tag_recommend") or []
        tags: list[str] = []
        for item in data:
            name = str(item.get("tag") or item.get("tag_name") or "") if isinstance(item, dict) else str(item)
            if name and name not in tags:
                tags.append(name)
        return tags

    def upload_cover(self, image: bytes, mime_type: str = "image/jpeg") -> str:
        encoded = base64.b64encode(image).decode("ascii")
        data = self.session.call(
            "POST",
            COVER_UPLOAD_URL,
            data={"cover": f"data:{mime_type};base64,{encoded}", "csrf": self.session.csrf},
            action="cover_up",
        ) or {}
        url = str(data.get("url") or "")
        if not url:
            raise BilibiliApiError(-1, "", action="cover_up")
        return url

    # -- submit and edit ------------------------------------------------------

    def submit(self, draft: ArchiveDraft, schedule: ScheduleWindow | None = None) -> SubmitResult:
        draft.validate(schedule)
        payload = draft.to_payload()
        payload.pop("aid", None)
        data = self.session.call(
            "POST", SUBMIT_URL, params={"t": millis(), "csrf": self.session.csrf}, json=payload, action="submit"
        ) or {}
        return SubmitResult(aid=int(data.get("aid") or 0), bvid=str(data.get("bvid") or ""))

    def archive_view(self, *, bvid: str = "", aid: int = 0) -> dict[str, Any]:
        """The creator center's editable view of one own archive (``archive`` + ``videos``)."""

        params: dict[str, Any] = {"topic_grey": 1, "t": millis()}
        if bvid:
            params["bvid"] = bvid
        elif aid:
            params["aid"] = aid
        else:
            raise ValueError("bvid or aid is required")
        return self.session.call("GET", ARCHIVE_VIEW_URL, params=params, action="archive_view") or {}

    def load_draft(self, *, bvid: str = "", aid: int = 0) -> ArchiveDraft:
        return ArchiveDraft.from_archive_view(self.archive_view(bvid=bvid, aid=aid))

    def edit(self, draft: ArchiveDraft, schedule: ScheduleWindow | None = None) -> SubmitResult:
        """Save changes to an existing archive. Existing parts must keep their ``cid``."""

        if not draft.aid:
            raise ValueError("an edit needs the archive aid")
        if draft.staffs:
            # The view lists collaborators as application records; how the edit expects
            # them back is unverified, and a wrong guess could drop collaborators.
            raise DraftError(SourceMessage("暂不支持在应用内修改联合投稿，请在 B 站创作中心网页修改。"))
        draft.validate(schedule)
        data = self.session.call(
            "POST", EDIT_URL, params={"t": millis(), "csrf": self.session.csrf},
            json=draft.to_payload(), action="edit",
        ) or {}
        return SubmitResult(aid=int(data.get("aid") or draft.aid), bvid=str(data.get("bvid") or ""))

    # -- listing --------------------------------------------------------------

    def archives(self, status: str = ARCHIVE_STATUS_ALL, page: int = 1, page_size: int = 10) -> ArchivePage:
        params = {"status": status, "pn": page, "ps": page_size, "coop": 1, "interactive": 1}
        data = self.session.call("GET", ARCHIVES_URL, params=params, action="archives") or {}
        info = data.get("page") or {}
        items = tuple(ArchiveSummary.from_payload(item) for item in data.get("arc_audits") or [])
        return ArchivePage(
            items=items,
            page=int(info.get("pn") or page),
            page_size=int(info.get("ps") or page_size),
            total=int(info.get("count") or 0),
            counts={str(key): int(value or 0) for key, value in (data.get("class") or {}).items()},
        )

    # -- collections (合集) ---------------------------------------------------

    def season_sections(self, page: int = 1, page_size: int = 30) -> list[SeasonSection]:
        data = self.session.call(
            "GET", SEASONS_URL, params={"pn": page, "ps": page_size, "draft": 1}, action="seasons"
        ) or {}
        result: list[SeasonSection] = []
        for entry in data.get("seasons") or []:
            season = entry.get("season") or {}
            sections = (entry.get("sections") or {}).get("sections") or []
            for section in sections:
                result.append(
                    SeasonSection(
                        season_id=int(season.get("id") or 0),
                        season_title=str(season.get("title") or ""),
                        section_id=int(section.get("id") or 0),
                        section_title=str(section.get("title") or ""),
                    )
                )
        return [item for item in result if item.section_id > 0]

    def add_to_season(self, section_id: int, aid: int, title: str) -> None:
        """Add an archive to a collection section; it uses the first part's cid.

        A just-submitted archive is still in review and absent from the public
        view, so the cid comes from the creator view first.
        """

        cid = 0
        try:
            videos = self.archive_view(aid=aid).get("videos") or []
            cid = int(videos[0].get("cid") or 0) if videos else 0
        except BilibiliApiError:
            cid = 0
        if not cid:
            view = self.session.call("GET", PUBLIC_VIEW_URL, params={"aid": aid}, action="view") or {}
            pages = view.get("pages") or []
            cid = int(view.get("cid") or (pages[0].get("cid") if pages else 0) or 0)
        if not cid:
            raise RuntimeError(SourceMessage("稿件尚未生成视频编号，审核通过后再加入合集。"))
        csrf = self.session.csrf
        self.session.call(
            "POST",
            SEASON_EPISODES_ADD_URL,
            params={"csrf": csrf},
            json={
                "sectionId": section_id,
                "episodes": [{"aid": aid, "cid": cid, "title": title, "charging_pay": 0}],
                "csrf": csrf,
            },
            action="season_add",
        )

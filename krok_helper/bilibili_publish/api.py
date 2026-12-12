"""Creator center web endpoints: submit, edit, list and collections (合集)."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field, replace
from typing import Any

from krok_helper.messages import SourceMessage

from .models import STAFF_MAX, ArchiveDraft, ArchivePage, ArchiveSummary, DraftError, ScheduleWindow
from .session import API_HOST, MEMBER_HOST, BilibiliApiError, CreatorSession, NotLoggedInError, millis

NAV_URL = f"{API_HOST}/x/web-interface/nav"
ARCHIVE_PRE_URL = f"{MEMBER_HOST}/x/vupre/web/archive/pre"
# The upload page's feature switches; a non-empty ``staff_activity`` lets the account start a
# joint submission (联合投稿) by joining an activity. Checked against the upload page 2026-12-10.
ARCHIVE_WHITE_URL = f"{MEMBER_HOST}/x/vupre/web/archive/white"
TAG_RECOMMEND_URL = f"{MEMBER_HOST}/x/vupre/web/tag/recommend"
# Topics (话题) the upload page suggests for a partition and title, and its topic search; a topic
# with a ``mission_id`` is an activity (活动). Checked against the creator center 2026-12-10.
TOPIC_RECOMMEND_URL = f"{MEMBER_HOST}/x/vupre/web/topic/type"
TOPIC_SEARCH_URL = f"{MEMBER_HOST}/x/vupre/web/topic/search"
# The @ picker of dynamics and the upload page: followed users first, then others.
MENTION_SEARCH_URL = f"{API_HOST}/x/polymer/web-dynamic/v1/mention/search"
# Collaborator search of the upload page's 联合投稿 (parameter ``kw``); checked 2026-12-10.
STAFF_SEARCH_URL = f"{MEMBER_HOST}/x/web/staff/user/search"
# Adding yourself (or an account that cannot join) rejects the whole submission.
INVALID_STAFF_CODE = 21091
COVER_UPLOAD_URL = f"{MEMBER_HOST}/x/vu/web/cover/up"
SUBMIT_URL = f"{MEMBER_HOST}/x/vu/web/add/v3"
# Asked before a new submission, as the upload page does: ``data`` carries a Geetest ``gt`` and
# ``challenge`` when the submission needs a captcha, empty strings otherwise.
SUBMIT_PRECHECK_URL = f"{MEMBER_HOST}/x/geetest/pre/add"
EDIT_URL = f"{MEMBER_HOST}/x/vu/web/edit"
ARCHIVES_URL = f"{MEMBER_HOST}/x/web/archives"
ARCHIVE_VIEW_URL = f"{MEMBER_HOST}/x/vupre/web/archive/view"
SEASONS_URL = f"{MEMBER_HOST}/x2/creative/web/seasons"
SEASON_SECTION_URL = f"{MEMBER_HOST}/x2/creative/web/season/section"
SEASON_EPISODES_ADD_URL = f"{MEMBER_HOST}/x2/creative/web/season/section/episodes/add"
HUMAN_TYPE_LIST_URL = f"{MEMBER_HOST}/x/vupre/web/archive/human/type2/list"
HUMAN_TYPE_MODE = 2
SEASON_DETAIL_URL = f"{MEMBER_HOST}/x2/creative/web/season"
SEASON_ADD_URL = f"{MEMBER_HOST}/x2/creative/web/season/add"
SEASON_EDIT_URL = f"{MEMBER_HOST}/x2/creative/web/season/edit"
SEASON_DELETE_URL = f"{MEMBER_HOST}/x2/creative/web/season/del"
SEASON_SECTION_EDIT_URL = f"{MEMBER_HOST}/x2/creative/web/season/section/edit"
SEASON_EPISODE_DELETE_URL = f"{MEMBER_HOST}/x2/creative/web/season/section/episode/del"
SEASON_EPISODE_EDIT_URL = f"{MEMBER_HOST}/x2/creative/web/season/section/episode/edit"
# Deleting an archive needs a Geetest captcha (and sometimes an SMS code) solved by the
# user in the creator center; the app sends the user there instead of calling the API.
ARCHIVE_MANAGER_URL = f"{MEMBER_HOST}/platform/upload-manager/article"
SEASON_MANAGER_URL = f"{MEMBER_HOST}/platform/upload-manager/ugc-season"
# The creator center answers 601 with a ``v_voucher`` when it wants a captcha first.
CAPTCHA_REQUIRED_CODE = 601
# The server's own rate limit on collection edits (「合集编辑过于频繁」), not just the web page's.
EDIT_TOO_FREQUENT_CODE = 20111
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
class MentionUser:
    """A user the description can @; ``followed`` when the account follows them."""

    uid: str
    name: str
    face: str = ""
    fans: int = 0
    followed: bool = False


@dataclass(frozen=True)
class StaffCandidate:
    """A user found for 联合投稿; ``can_apply`` is False when Bilibili will not let them join.

    ``verified`` is False for users found by the fuzzy @ search only: whether they can join
    is unknown until the exact-name staff search confirms it.
    """

    mid: int
    name: str
    face: str = ""
    can_apply: bool = True
    followed: bool = False
    verified: bool = True

    @property
    def uid(self) -> str:
        return str(self.mid)


@dataclass(frozen=True)
class StaffRule:
    """What a joint submission may carry: the roles (职能) on offer and how many collaborators."""

    titles: tuple[str, ...]
    max_staff: int
    # Granted for this archive by the chosen activity, not by the account's own qualification.
    via_activity: bool = False


@dataclass(frozen=True)
class StaffActivity:
    """The activities (``mission_id``) that unlock joint submissions in one old partition."""

    missions: frozenset[int]
    titles: tuple[str, ...] = ()
    max_staff: int = STAFF_MAX


def _titles(entry: dict[str, Any]) -> tuple[str, ...]:
    return tuple(str(title) for title in entry.get("titles") or [] if title)


def _mission_ids(values: Any) -> frozenset[int]:
    return frozenset(int(value) for value in values or [] if isinstance(value, (int, float, str)) and str(value).isdigit())


@dataclass(frozen=True)
class StaffConfig:
    """Whether the account may start joint submissions (联合投稿), and the roles on offer.

    From the upload page's ``archive/pre``: ``myinfo.staff_qualification(_v2)`` and the
    roles per partition (``staff_conf``), else the general list (``common_staff_conf``).

    Accounts without the qualification (Lv3, 1000 followers) may still start one for a
    single archive that joins one of the activities Bilibili lists for it: ``archive/white``
    says whether the account may (``staff_activity``), and ``archive/pre`` lists the
    activities: ``common_staff_conf.missions`` in the new partition mode (``type_mode``),
    else ``staff_activity_conf`` per old partition. The lists change as activities come and
    go, so they are read anew with every ``archive/pre`` and never kept.
    """

    allowed: bool
    remaining: int | None = None
    notice: str = ""
    max_staff: int = STAFF_MAX
    common_titles: tuple[str, ...] = ()
    titles_by_tid: dict[int, tuple[str, ...]] = field(default_factory=dict)
    activity_gate: bool = False
    new_mode: bool = False
    common_missions: frozenset[int] = frozenset()
    activity_by_tid: dict[int, StaffActivity] = field(default_factory=dict)

    def titles_for(self, tid: int) -> tuple[str, ...]:
        if self.new_mode:
            return self.common_titles
        return self.titles_by_tid.get(tid) or self.common_titles

    @property
    def may_unlock(self) -> bool:
        """The account lacks the qualification but may gain it per archive through an activity."""

        return not self.allowed and self.activity_gate and self.remaining != 0

    def unlocks(self, tid: int, mission_id: int) -> bool:
        """Whether joining activity ``mission_id`` in partition ``tid`` opens joint submissions."""

        if not self.may_unlock or mission_id <= 0:
            return False
        if self.new_mode:
            return mission_id in self.common_missions
        activity = self.activity_by_tid.get(tid)
        return activity is not None and mission_id in activity.missions

    def rule_for(self, tid: int, mission_id: int) -> StaffRule | None:
        """The joint submission an archive in ``tid`` joining ``mission_id`` may carry; ``None`` for none.

        Mirrors the upload page's ``getStaffInfo``.
        """

        if self.allowed:
            return StaffRule(self.titles_for(tid), self.max_staff)
        if not self.unlocks(tid, mission_id):
            return None
        if self.new_mode:
            return StaffRule(self.common_titles, self.max_staff, via_activity=True)
        activity = self.activity_by_tid[tid]
        return StaffRule(activity.titles or self.common_titles, activity.max_staff, via_activity=True)

    @classmethod
    def from_pre(cls, pre: dict[str, Any], white: dict[str, Any] | None = None) -> "StaffConfig":
        info = pre.get("myinfo") or {}
        v1, v2 = info.get("staff_qualification") or {}, info.get("staff_qualification_v2") or {}
        black = bool(v1.get("black") or v2.get("black"))
        allowed = not black and bool(v2.get("staff_auth") if "staff_auth" in v2 else (v1.get("rating") or v1.get("white")))
        remaining = v1.get("cnt_remaining")
        remaining = int(remaining) if isinstance(remaining, (int, float)) else None
        if remaining is not None and remaining <= 0:
            allowed = False
        tips = v2.get("tips") or {}
        parts = tips.get("cnt_empty_tips") if remaining == 0 and tips.get("cnt_empty_tips") else tips.get("cnt_remaining_tips")
        notice = "".join(str(part.get("text") or "") for part in parts or [] if isinstance(part, dict))
        common = pre.get("common_staff_conf") or {}
        max_staff = int(common.get("max_staff") or STAFF_MAX)
        titles_by_tid = {
            int(entry.get("typeid") or 0): _titles(entry)
            for entry in (pre.get("staff_conf") or {}).get("typelist") or [] if int(entry.get("typeid") or 0) > 0
        }
        activity_by_tid = {
            int(entry.get("typeid") or 0): StaffActivity(
                _mission_ids(entry.get("mission_ids")), _titles(entry), int(entry.get("max_staff") or max_staff))
            for entry in (pre.get("staff_activity_conf") or {}).get("typelist") or []
            if int(entry.get("typeid") or 0) > 0
        }
        return cls(
            allowed=allowed, remaining=remaining, notice=notice,
            max_staff=max_staff,
            common_titles=_titles(common),
            titles_by_tid=titles_by_tid,
            activity_gate=not black and bool((white or {}).get("staff_activity")),
            new_mode=bool(pre.get("type_mode")),
            common_missions=_mission_ids(common.get("missions")),
            activity_by_tid=activity_by_tid,
        )


@dataclass(frozen=True)
class Topic:
    """A topic (话题); with a ``mission_id`` it is an activity (活动) and ``activity`` says what it offers."""

    id: int
    name: str
    description: str = ""
    mission_id: int = 0
    activity: str = ""
    activity_detail: str = ""

    @property
    def is_activity(self) -> bool:
        return self.mission_id > 0


@dataclass(frozen=True)
class SeasonSection:
    season_id: int
    season_title: str
    section_id: int
    section_title: str


@dataclass(frozen=True)
class HumanType:
    """A partition of the new flat partition list (``human_type2``)."""

    id: int
    name: str


@dataclass(frozen=True)
class CollectionSection:
    """A section (小节) of a collection; collections without sections have one, 「正片」."""

    id: int
    title: str
    type: int
    season_id: int
    episode_count: int = 0


@dataclass(frozen=True)
class Collection:
    """A collection (合集) as the creator center lists it."""

    id: int
    title: str
    desc: str
    cover: str
    is_end: bool
    state: int
    reject_reason: str
    sections: tuple[CollectionSection, ...]
    views: int = 0
    subscriptions: int = 0
    mtime: int = 0

    @property
    def episode_count(self) -> int:
        return sum(section.episode_count for section in self.sections)

    @property
    def main_section(self) -> CollectionSection | None:
        return self.sections[0] if self.sections else None

    @classmethod
    def from_payload(cls, entry: dict[str, Any]) -> "Collection":
        season = entry.get("season") or {}
        stat = entry.get("seasonStat") or {}
        sections = tuple(
            CollectionSection(
                id=int(item.get("id") or 0),
                title=str(item.get("title") or ""),
                type=int(item.get("type") or 0),
                season_id=int(item.get("seasonId") or season.get("id") or 0),
                episode_count=int(item.get("epCount") or 0),
            )
            for item in (entry.get("sections") or {}).get("sections") or []
            if item.get("id")
        )
        return cls(
            id=int(season.get("id") or 0),
            title=str(season.get("title") or ""),
            desc=str(season.get("desc") or ""),
            cover=str(season.get("cover") or ""),
            is_end=bool(season.get("isEnd")),
            state=int(season.get("state") or 0),
            reject_reason=str(season.get("rejectReason") or ""),
            sections=sections,
            views=int(stat.get("view") or 0),
            subscriptions=int(stat.get("subscription") or 0),
            mtime=int(season.get("mtime") or 0),
        )


@dataclass(frozen=True)
class CollectionEpisode:
    """One archive in a collection section; ``id`` is the episode id, not the aid."""

    id: int
    title: str
    archive_title: str
    aid: int
    bvid: str
    cid: int
    order: int
    state: int = 0
    reject_reason: str = ""

    @classmethod
    def from_payload(cls, item: dict[str, Any]) -> "CollectionEpisode":
        return cls(
            id=int(item.get("id") or 0),
            title=str(item.get("title") or ""),
            archive_title=str(item.get("archiveTitle") or ""),
            aid=int(item.get("aid") or 0),
            bvid=str(item.get("bvid") or ""),
            cid=int(item.get("cid") or 0),
            order=int(item.get("order") or 0),
            state=int(item.get("archiveState") or item.get("state") or 0),
            reject_reason=str(item.get("rejectReason") or ""),
        )


class CaptchaRequiredError(BilibiliApiError):
    """The creator center wants a captcha solved in the browser before this change."""

    def __init__(self, message: str = "", *, action: str = "") -> None:
        super().__init__(CAPTCHA_REQUIRED_CODE, message, action=action)
        self.args = (SourceMessage("B 站要求先完成人机验证，请在创作中心网页完成这项操作。"),)


class SubmitCaptchaRequiredError(CaptchaRequiredError):
    """The pre-check says this submission needs a captcha, which only the website can show."""

    def __init__(self, message: str = "", *, action: str = "") -> None:
        super().__init__(message, action=action)
        self.args = (SourceMessage("B 站要求先完成人机验证才能投稿，请到创作中心网页投稿。"),)


class EditTooFrequentError(BilibiliApiError):
    """A collection edit came too soon after the previous one.

    Measured 2026-12-09 against the creator center: two episode renames 0.1 s apart, the
    second got 20111 「合集编辑过于频繁」 and was not applied; 3 s apart, both went through.
    """

    def __init__(self, message: str = "", *, action: str = "") -> None:
        super().__init__(EDIT_TOO_FREQUENT_CODE, message, action=action)
        self.args = (SourceMessage("B 站提示合集编辑过于频繁，请过一会儿再试。"),)


class CreatorApi:
    def __init__(self, session: CreatorSession) -> None:
        self.session = session

    def _guarded(self, *args, **kwargs) -> Any:
        """``session.call`` that turns the creator center's captcha and rate limit into their own errors."""

        try:
            return self.session.call(*args, **kwargs)
        except BilibiliApiError as error:
            if error.code == CAPTCHA_REQUIRED_CODE:
                raise CaptchaRequiredError(error.message, action=error.action) from error
            if error.code == EDIT_TOO_FREQUENT_CODE:
                raise EditTooFrequentError(error.message, action=error.action) from error
            raise

    # -- account and metadata -------------------------------------------------

    def account(self) -> Account:
        data = self.session.call("GET", NAV_URL, action="nav") or {}
        if not data.get("isLogin"):
            raise NotLoggedInError()
        return Account(mid=int(data.get("mid") or 0), name=str(data.get("uname") or ""), face=str(data.get("face") or ""))

    def archive_pre(self) -> dict[str, Any]:
        return self.session.call("GET", ARCHIVE_PRE_URL, action="archive_pre") or {}

    @staticmethod
    def watermark_default(pre: dict[str, Any]) -> bool:
        """Whether the upload page starts with the watermark on: the account's setting in ``archive/pre``."""

        watermark = pre.get("watermark")
        return isinstance(watermark, dict) and bool(watermark.get("state"))

    def archive_white(self) -> dict[str, Any]:
        return self.session.call("GET", ARCHIVE_WHITE_URL, action="archive_white") or {}

    def staff_config(self, pre: dict[str, Any] | None = None, *, strict: bool = False) -> StaffConfig:
        """Joint submission rules as they stand now; ``pre`` saves reading ``archive/pre`` again.

        ``archive/white`` only adds the activity route: unless ``strict``, a failure there
        leaves the account's own qualification standing instead of failing the whole read.
        """

        pre = pre if pre is not None else self.archive_pre()
        try:
            white = self.archive_white()
        except BilibiliApiError:
            if strict:
                raise
            white = {}
        return StaffConfig.from_pre(pre, white)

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

    def human_types(self, pre: dict[str, Any] | None = None) -> list[HumanType]:
        """The flat partition list (分区) of accounts in the new partition mode (``type_mode`` 2).

        In that mode the upload page only asks for this partition, sent as
        ``human_type2``; the old two-level ``tid`` is no longer chosen by the
        user. Other accounts get an empty list and keep the two-level choice.
        """

        pre = pre if pre is not None else self.archive_pre()
        if int(pre.get("type_mode") or 0) != HUMAN_TYPE_MODE:
            return []
        data = self.session.call("GET", HUMAN_TYPE_LIST_URL, action="human_types") or {}
        return [HumanType(int(item.get("id") or 0), str(item.get("name") or ""))
                for item in data.get("type_list") or [] if int(item.get("id") or 0) > 0]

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

    def search_mentions(self, keyword: str) -> list[MentionUser]:
        """Users matching ``keyword`` for an @ in the description, followed users first."""

        keyword = keyword.strip()
        if not keyword:
            return []
        data = self.session.call("GET", MENTION_SEARCH_URL, params={"keyword": keyword}, action="mention_search") or {}
        users: list[MentionUser] = []
        seen: set[str] = set()
        groups = sorted(data.get("groups") or [], key=lambda group: int(group.get("group_type") or 0))
        for group in groups:
            followed = int(group.get("group_type") or 0) == 2  # 「我的关注」
            for item in group.get("items") or []:
                uid, name = str(item.get("uid") or "").strip(), str(item.get("name") or "").strip()
                if not uid or uid == "0" or not name or uid in seen:
                    continue
                seen.add(uid)
                users.append(MentionUser(uid, name, str(item.get("face") or ""), int(item.get("fans") or 0), followed))
        return users

    def search_staff(self, keyword: str) -> list[StaffCandidate]:
        """Users matching ``keyword`` who could be invited to a joint submission."""

        keyword = keyword.strip()
        if not keyword:
            return []
        data = self.session.call("GET", STAFF_SEARCH_URL, params={"kw": keyword}, action="staff_search") or {}
        return [
            StaffCandidate(int(item.get("mid") or 0), str(item.get("name") or ""), str(item.get("face") or ""),
                           bool(item.get("can_apply", True)) and not item.get("is_deleted")
                           and not item.get("is_block") and not item.get("is_black"))
            for item in data.get("users") or [] if int(item.get("mid") or 0) > 0 and item.get("name")
        ]

    def find_staff(self, keyword: str) -> list[StaffCandidate]:
        """Collaborator search that also finds partial names.

        The staff search only matches a whole user name, like the upload page; the @ search
        matches parts of names and lists followed users first. Exact matches come first,
        then the @ results not already there, unverified.
        """

        errors: list[Exception] = []
        try:
            exact = self.search_staff(keyword)
        except Exception as error:  # noqa: BLE001 - the other search may still answer
            exact, errors = [], [error]
        try:
            fuzzy = self.search_mentions(keyword)
        except Exception as error:  # noqa: BLE001
            fuzzy = []
            errors.append(error)
        if len(errors) == 2:
            raise errors[0]
        followed = {int(user.uid) for user in fuzzy if user.followed and user.uid.isdigit()}
        found = [replace(candidate, followed=candidate.mid in followed) for candidate in exact]
        seen = {candidate.mid for candidate in found}
        for user in fuzzy:
            if user.uid.isdigit() and int(user.uid) not in seen:
                seen.add(int(user.uid))
                found.append(StaffCandidate(int(user.uid), user.name, user.face, followed=user.followed,
                                            verified=False))
        return found

    def recommend_topics(self, tid: int, title: str = "", page_size: int = 30) -> list[Topic]:
        """Topics and activities the upload page suggests for the partition ``tid`` and ``title``."""

        params = {"type_id": tid, "pn": 0, "ps": page_size, "title": title, "t": millis()}
        data = self.session.call("GET", TOPIC_RECOMMEND_URL, params=params, action="topic_recommend") or {}
        return [
            Topic(int(item.get("topic_id") or 0), str(item.get("topic_name") or ""),
                  str(item.get("description") or ""), int(item.get("mission_id") or 0),
                  str(item.get("activity_text") or ""), str(item.get("activity_description") or ""))
            for item in data.get("topics") or [] if int(item.get("topic_id") or 0) > 0 and item.get("topic_name")
        ]

    def search_topics(self, keyword: str, page_size: int = 30) -> list[Topic]:
        keyword = keyword.strip()
        if not keyword:
            return []
        params = {"keywords": keyword, "page_size": page_size, "offset": 0, "t": millis()}
        data = self.session.call("GET", TOPIC_SEARCH_URL, params=params, action="topic_search") or {}
        return [
            Topic(int(item.get("id") or 0), str(item.get("name") or ""), str(item.get("description") or ""),
                  int(item.get("mission_id") or 0), str(item.get("activity_sign") or ""),
                  str(item.get("act_protocol") or ""))
            for item in (data.get("result") or {}).get("topics") or [] if int(item.get("id") or 0) > 0 and item.get("name")
        ]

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
        if any(member.mid == self.session.mid for member in draft.staff_members):
            raise DraftError(SourceMessage("不能把自己添加为合作成员。"))
        payload = draft.to_payload()
        payload.pop("aid", None)
        csrf = self.session.csrf
        self._check_submit_captcha()
        data = self.session.call(
            "POST", SUBMIT_URL, params={"t": millis(), "csrf": csrf}, json=payload, action="submit"
        ) or {}
        return SubmitResult(aid=int(data.get("aid") or 0), bvid=str(data.get("bvid") or ""))

    def _check_submit_captcha(self) -> None:
        """Ask once, like the upload page, whether this submission needs a captcha.

        Only a challenge Bilibili actually issued stops the submission. Any other answer or a
        failed check lets it go ahead, and the submission reports a refusal itself; nothing
        here is retried.
        """

        try:
            data = self.session.call("GET", SUBMIT_PRECHECK_URL, action="submit_precheck")
        except NotLoggedInError:
            raise
        except Exception:  # noqa: BLE001 - only advisory
            return
        if isinstance(data, dict) and data.get("gt") and data.get("challenge"):
            raise SubmitCaptchaRequiredError(action="submit_precheck")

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

    def archives(self, status: str = ARCHIVE_STATUS_ALL, page: int = 1, page_size: int = 10, *,
                 coop: bool = True, keyword: str = "") -> ArchivePage:
        """A page of the archive list; ``coop=False`` leaves out others' joint submissions you are part of."""

        params = {"status": status, "pn": page, "ps": page_size, "coop": 1 if coop else 0, "interactive": 1}
        if keyword.strip():
            params["keyword"] = keyword.strip()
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
        return [
            SeasonSection(collection.id, collection.title, section.id, section.title)
            for collection in self.collections(page, page_size)
            for section in collection.sections
        ]

    # -- collections (合集) ------------------------------------------------------

    def collections(self, page: int = 1, page_size: int = 30) -> list[Collection]:
        data = self.session.call(
            "GET", SEASONS_URL, params={"pn": page, "ps": page_size, "draft": 1}, action="seasons"
        ) or {}
        return [Collection.from_payload(entry) for entry in data.get("seasons") or [] if (entry.get("season") or {}).get("id")]

    def all_collections(self, page_size: int = 30) -> list[Collection]:
        result: list[Collection] = []
        for page in range(1, 50):
            batch = self.collections(page, page_size)
            result.extend(batch)
            if len(batch) < page_size:
                break
        return result

    def collection(self, collection_id: int) -> Collection:
        data = self.session.call("GET", SEASON_DETAIL_URL, params={"id": collection_id}, action="season") or {}
        return Collection.from_payload(data)

    def collection_episodes(self, section_id: int) -> list[CollectionEpisode]:
        data = self.session.call("GET", SEASON_SECTION_URL, params={"id": section_id}, action="season_section") or {}
        episodes = [CollectionEpisode.from_payload(item) for item in data.get("episodes") or []]
        return sorted(episodes, key=lambda episode: episode.order)

    def create_collection(self, title: str, desc: str = "", cover: str = "") -> int:
        """Create a free collection; returns its id. The creator center requires a cover (-400 without)."""

        data = self._guarded(
            "POST", SEASON_ADD_URL, params={"csrf": self.session.csrf},
            json={"title": title, "desc": desc, "cover": cover, "captcha_token": ""}, action="season_create",
        )
        return int(data or 0)

    def edit_collection(self, collection: Collection, *, title: str, desc: str, cover: str, is_end: bool) -> None:
        """Rename a collection or change its description, cover or 完结 flag; sections keep their order."""

        self._guarded(
            "POST", SEASON_EDIT_URL, params={"csrf": self.session.csrf},
            json={
                "season": {
                    "id": collection.id, "title": title, "desc": desc, "cover": cover,
                    "isEnd": int(is_end), "captcha_token": "",
                },
                "sorts": [{"id": section.id, "sort": index + 1} for index, section in enumerate(collection.sections)],
            },
            action="season_edit",
        )

    def delete_collection(self, collection_id: int) -> None:
        """Delete a collection; its archives stay, they only leave the collection."""

        self._guarded(
            "POST", SEASON_DELETE_URL, data={"id": collection_id, "csrf": self.session.csrf}, action="season_delete"
        )

    def remove_episode(self, episode_id: int) -> None:
        self._guarded(
            "POST", SEASON_EPISODE_DELETE_URL, data={"id": episode_id, "csrf": self.session.csrf},
            action="season_episode_delete",
        )

    def reorder_episodes(self, section: CollectionSection, episode_ids: list[int]) -> None:
        """Save the order of a section's episodes; ``episode_ids`` lists every episode, first to last."""

        self._guarded(
            "POST", SEASON_SECTION_EDIT_URL, params={"csrf": self.session.csrf},
            json={
                "section": {"id": section.id, "type": section.type, "seasonId": section.season_id, "title": section.title},
                "sorts": [{"id": episode_id, "sort": index + 1} for index, episode_id in enumerate(episode_ids)],
            },
            action="season_section_edit",
        )

    def rename_episode(self, section: CollectionSection, episode: CollectionEpisode, title: str,
                       episode_ids: list[int]) -> None:
        """Change an episode's title inside the collection; the archive keeps its own title.

        ``episode_ids`` is the section's saved order, first to last: the creator center sends it
        along with the edit, so it must not carry a reorder the user has not saved yet.
        """

        self._guarded(
            "POST", SEASON_EPISODE_EDIT_URL, params={"csrf": self.session.csrf},
            json={
                "id": episode.id, "aid": episode.aid, "cid": episode.cid, "title": title,
                "seasonId": section.season_id, "sectionId": section.id,
                "order": episode_ids.index(episode.id) + 1 if episode.id in episode_ids else episode.order,
                "sorts": [{"id": episode_id, "sort": index + 1} for index, episode_id in enumerate(episode_ids)],
            },
            action="season_episode_edit",
        )

    def add_archives_to_section(self, section_id: int, archives: list[tuple[int, str]]) -> None:
        """Add ``(aid, title)`` archives to a section, in that order, with each first part's cid."""

        episodes = [{"aid": aid, "cid": self._first_cid(aid), "title": title, "charging_pay": 0} for aid, title in archives]
        csrf = self.session.csrf
        self._guarded(
            "POST", SEASON_EPISODES_ADD_URL, params={"csrf": csrf},
            json={"sectionId": section_id, "episodes": episodes, "csrf": csrf}, action="season_add",
        )

    def add_to_season(self, section_id: int, aid: int, title: str) -> None:
        """Add an archive to a collection section; it uses the first part's cid."""

        self.add_archives_to_section(section_id, [(aid, title)])

    def _first_cid(self, aid: int) -> int:
        """cid of an archive's first part.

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
        return cid

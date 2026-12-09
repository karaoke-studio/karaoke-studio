"""Archive (稿件) data sent to and read from the creator center web endpoints."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from krok_helper.messages import SourceMessage

TITLE_MAX_LENGTH = 80
# The old partition the upload page falls back to (生活 › 日常) when it no longer asks for one.
DEFAULT_TID = 21
TAG_MAX_COUNT = 10
TAG_MAX_LENGTH = 20
COPYRIGHT_ORIGINAL = 1
COPYRIGHT_REPRINT = 2


class DraftError(ValueError):
    """The draft breaks a rule the creator center would reject."""


@dataclass
class VideoPart:
    """One 分P. ``filename`` is the upos file stem returned by the upload; ``cid`` exists once submitted."""

    filename: str
    title: str = ""
    desc: str = ""
    cid: int | None = None

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"filename": self.filename, "title": self.title, "desc": self.desc}
        if self.cid:
            payload["cid"] = self.cid
        return payload

    @classmethod
    def from_payload(cls, data: dict[str, Any]) -> "VideoPart":
        return cls(
            filename=str(data.get("filename") or ""),
            title=str(data.get("title") or ""),
            desc=str(data.get("desc") or ""),
            cid=int(data["cid"]) if data.get("cid") else None,
        )


# Unmodelled archive fields an edit sends back; everything else in the view is read-only.
_EDIT_PASSTHROUGH = frozenset({
    "desc_format_id", "desc_v2", "mission_id", "topic_id", "interactive", "human_type2", "charging_pay", "recreate",
})


@dataclass
class ArchiveDraft:
    """Fields of a new or edited archive, mirroring biliup's ``Studio``.

    ``extra`` carries the few editable fields this class does not model (for
    example the new ``human_type2`` partition) read from an existing archive, so
    an edit sends them back unchanged. Like biliup's ``Studio``, only fields the
    edit form owns are sent: echoing the whole archive view (state, chapter,
    tp_info …) makes the creator center answer 21001. The reply/danmaku switches
    are ``None`` when unknown and are then left out, so an edit never flips them
    by accident.
    """

    title: str
    tid: int
    tags: list[str] = field(default_factory=list)
    videos: list[VideoPart] = field(default_factory=list)
    desc: str = ""
    copyright: int = COPYRIGHT_ORIGINAL
    source: str = ""
    cover: str = ""
    # The 4:3 cover shown on the home page feed; empty lets Bilibili crop ``cover``.
    cover43: str = ""
    dynamic: str = ""
    dtime: int | None = None
    no_reprint: int = 1
    is_only_self: int = 0
    up_close_reply: bool | None = None
    up_close_danmu: bool | None = None
    up_selection_reply: bool | None = None
    lossless_music: int = 0
    dolby: int = 0
    aid: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def staffs(self) -> list[Any]:
        """Collaborators of a joint submission (联合投稿), as the archive view lists them."""

        return list(self.extra.get("staffs") or [])

    def validate(self, schedule: "ScheduleWindow | None" = None) -> None:
        title = self.title.strip()
        if not title:
            raise DraftError(SourceMessage("请填写稿件标题。"))
        if len(title) > TITLE_MAX_LENGTH:
            raise DraftError(SourceMessage("标题不能超过 {limit} 个字。", limit=TITLE_MAX_LENGTH))
        # In the new partition mode the page sets human_type2; 0 there means none was chosen.
        if self.tid <= 0 or self.extra.get("human_type2") == 0:
            raise DraftError(SourceMessage("请选择投稿分区。"))
        tags = self.clean_tags()
        if not tags:
            raise DraftError(SourceMessage("至少需要一个标签。"))
        if len(tags) > TAG_MAX_COUNT:
            raise DraftError(SourceMessage("标签不能超过 {limit} 个。", limit=TAG_MAX_COUNT))
        for tag in tags:
            if len(tag) > TAG_MAX_LENGTH:
                raise DraftError(SourceMessage("标签「{tag}」超过 {limit} 个字。", tag=tag, limit=TAG_MAX_LENGTH))
        if not self.videos:
            raise DraftError(SourceMessage("请至少上传一个视频。"))
        if any(not part.filename for part in self.videos):
            raise DraftError(SourceMessage("有分P尚未上传完成。"))
        if self.copyright == COPYRIGHT_REPRINT and not self.source.strip():
            raise DraftError(SourceMessage("转载稿件需要填写转载来源。"))
        if self.dtime and schedule is not None and not schedule.allows(self.dtime):
            raise DraftError(schedule.message or SourceMessage("定时发布时间超出允许范围。"))

    def clean_tags(self) -> list[str]:
        seen: list[str] = []
        for tag in self.tags:
            text = tag.strip()
            if text and text not in seen:
                seen.append(text)
        return seen

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            key: value for key, value in self.extra.items() if key in _EDIT_PASSTHROUGH and value is not None
        }
        payload.update(
            {
                "copyright": self.copyright,
                "source": self.source.strip() if self.copyright == COPYRIGHT_REPRINT else "",
                "tid": self.tid,
                "cover": self.cover,
                "cover43": self.cover43,
                "title": self.title.strip(),
                "desc": self.desc,
                "dynamic": self.dynamic,
                "tag": ",".join(self.clean_tags()),
                "videos": [part.to_payload() for part in self.videos],
                "no_reprint": self.no_reprint if self.copyright == COPYRIGHT_ORIGINAL else 0,
                "is_only_self": self.is_only_self,
                "lossless_music": self.lossless_music,
                "dolby": self.dolby,
            }
        )
        for key in ("up_close_reply", "up_close_danmu", "up_selection_reply"):
            value = getattr(self, key)
            if value is None:
                payload.pop(key, None)
            else:
                payload[key] = value
        if self.dtime:
            payload["dtime"] = self.dtime
        else:
            payload.pop("dtime", None)
        if self.aid:
            payload["aid"] = self.aid
        return payload

    @classmethod
    def from_archive_view(cls, data: dict[str, Any]) -> "ArchiveDraft":
        """Build an edit draft from the creator center's archive view (``archive`` + ``videos``).

        Normalised like biliup's ``archive_edit``: ``limited_free`` is dropped and
        ``desc_v2`` items use ``type`` instead of ``type_id``.
        """

        archive = dict(data.get("archive") or {})
        archive.pop("limited_free", None)
        if isinstance(archive.get("desc_v2"), list):
            archive["desc_v2"] = [
                {("type" if key == "type_id" else key): value for key, value in item.items()}
                if isinstance(item, dict) else item
                for item in archive["desc_v2"]
            ]
        videos = [VideoPart.from_payload(item) for item in data.get("videos") or []]
        reply = data.get("reply") or {}
        extra = {key: value for key, value in archive.items() if key in _EDIT_PASSTHROUGH or key == "staffs"}
        human_type2 = extra.get("human_type2")
        if isinstance(human_type2, dict):
            extra["human_type2"] = int(human_type2.get("id") or 0) or None
        recreate = extra.get("recreate")
        if isinstance(recreate, dict):
            extra["recreate"] = recreate.get("switch")
        tags = [part for part in str(archive.get("tag") or "").split(",") if part]

        def optional_flag(key: str, fallback: Any = None) -> bool | None:
            value = archive.get(key, fallback)
            return None if value is None else bool(value)

        return cls(
            title=str(archive.get("title") or ""),
            tid=int(archive.get("tid") or 0),
            tags=tags,
            videos=videos,
            desc=str(archive.get("desc") or ""),
            copyright=int(archive.get("copyright") or COPYRIGHT_ORIGINAL),
            source=str(archive.get("source") or ""),
            cover=str(archive.get("cover") or ""),
            cover43=str(archive.get("cover43") or ""),
            dynamic=str(archive.get("dynamic") or ""),
            dtime=int(archive["dtime"]) if archive.get("dtime") else None,
            no_reprint=int(archive.get("no_reprint") or 0),
            is_only_self=int(archive.get("is_only_self") or 0),
            up_close_reply=optional_flag("up_close_reply"),
            up_close_danmu=optional_flag("up_close_danmu"),
            up_selection_reply=optional_flag("up_selection_reply", reply.get("up_selection")),
            lossless_music=int(archive.get("lossless_music") or 0),
            dolby=int(archive.get("dolby", archive.get("is_dolby")) or 0),
            aid=int(archive["aid"]) if archive.get("aid") else None,
            extra=extra,
        )


@dataclass(frozen=True)
class ScheduleWindow:
    """Allowed 定时发布 range, from the creator center (``myinfo.deftime``/``deftime_end``)."""

    earliest: int
    latest: int
    message: str = ""

    def allows(self, timestamp: int) -> bool:
        return self.earliest <= timestamp <= self.latest


ARCHIVE_KIND_PUBLISHED = "published"
ARCHIVE_KIND_SCHEDULED = "scheduled"
ARCHIVE_KIND_REVIEWING = "reviewing"
ARCHIVE_KIND_REJECTED = "rejected"
ARCHIVE_KIND_PRIVATE = "private"
_REJECTED_STATES = frozenset({-2, -4, -5, -11, -16, -100})
_SCHEDULED_STATE = -40
_PRIVATE_STATE = -50  # passed review, visible only to the uploader


@dataclass(frozen=True)
class ArchiveSummary:
    """One row of the creator center archive list."""

    aid: int
    bvid: str
    title: str
    cover: str
    state: int
    state_desc: str
    ptime: int
    reject_reason: str = ""
    mid: int = 0
    tid: int = 0
    dtime: int = 0
    is_joint: bool = False
    duration: int = 0
    views: int = 0
    likes: int = 0
    replies: int = 0
    danmaku: int = 0

    @property
    def kind(self) -> str:
        """``published``, ``private``, ``scheduled``, ``rejected`` or ``reviewing``, for the status badge."""

        if self.state >= 0:
            return ARCHIVE_KIND_PUBLISHED
        if self.reject_reason or self.state in _REJECTED_STATES:
            return ARCHIVE_KIND_REJECTED
        if self.state == _SCHEDULED_STATE:
            return ARCHIVE_KIND_SCHEDULED
        if self.state == _PRIVATE_STATE:
            return ARCHIVE_KIND_PRIVATE
        return ARCHIVE_KIND_REVIEWING

    def editable_by(self, mid: int) -> bool:
        """Only the owner may edit; the list also shows others' joint submissions you are part of."""

        return bool(mid) and self.mid == mid

    @classmethod
    def from_payload(cls, item: dict[str, Any]) -> "ArchiveSummary":
        archive = item.get("Archive") or item.get("archive") or item
        stat = item.get("stat") or {}
        return cls(
            aid=int(archive.get("aid") or 0),
            bvid=str(archive.get("bvid") or ""),
            title=str(archive.get("title") or ""),
            cover=str(archive.get("cover") or ""),
            state=int(archive.get("state") or 0),
            state_desc=str(archive.get("state_desc") or ""),
            ptime=int(archive.get("ptime") or 0),
            reject_reason=str(archive.get("reject_reason") or ""),
            mid=int(archive.get("mid") or 0),
            tid=int(archive.get("tid") or 0),
            dtime=int(archive.get("dtime") or 0),
            is_joint=bool(archive.get("is_staff")),
            duration=int(archive.get("duration") or 0),
            views=int(stat.get("view") or 0),
            likes=int(stat.get("like") or 0),
            replies=int(stat.get("reply") or 0),
            danmaku=int(stat.get("danmaku") or 0),
        )


@dataclass(frozen=True)
class ArchivePage:
    items: tuple[ArchiveSummary, ...]
    page: int
    page_size: int
    total: int
    #: Archive counts per list status (``pubed`` / ``is_pubing`` / ``not_pubed``).
    counts: dict[str, int] = field(default_factory=dict)

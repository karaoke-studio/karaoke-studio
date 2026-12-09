"""Archive (稿件) data sent to and read from the creator center web endpoints."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from krok_helper.messages import SourceMessage

TITLE_MAX_LENGTH = 80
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


@dataclass
class ArchiveDraft:
    """Fields of a new or edited archive, mirroring biliup's ``Studio``.

    ``extra`` carries fields this class does not model (for example the
    collaborators of a joint submission) and fields read from an existing
    archive, so an edit sends them back unchanged.
    """

    title: str
    tid: int
    tags: list[str] = field(default_factory=list)
    videos: list[VideoPart] = field(default_factory=list)
    desc: str = ""
    copyright: int = COPYRIGHT_ORIGINAL
    source: str = ""
    cover: str = ""
    dynamic: str = ""
    dtime: int | None = None
    no_reprint: int = 1
    is_only_self: int = 0
    up_close_reply: bool = False
    up_close_danmu: bool = False
    up_selection_reply: bool = False
    lossless_music: int = 0
    dolby: int = 0
    aid: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def validate(self) -> None:
        title = self.title.strip()
        if not title:
            raise DraftError(SourceMessage("请填写稿件标题。"))
        if len(title) > TITLE_MAX_LENGTH:
            raise DraftError(SourceMessage("标题不能超过 {limit} 个字。", limit=TITLE_MAX_LENGTH))
        if self.tid <= 0:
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

    def clean_tags(self) -> list[str]:
        seen: list[str] = []
        for tag in self.tags:
            text = tag.strip()
            if text and text not in seen:
                seen.append(text)
        return seen

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = dict(self.extra)
        payload.update(
            {
                "copyright": self.copyright,
                "source": self.source.strip() if self.copyright == COPYRIGHT_REPRINT else "",
                "tid": self.tid,
                "cover": self.cover,
                "title": self.title.strip(),
                "desc": self.desc,
                "dynamic": self.dynamic,
                "tag": ",".join(self.clean_tags()),
                "videos": [part.to_payload() for part in self.videos],
                "no_reprint": self.no_reprint if self.copyright == COPYRIGHT_ORIGINAL else 0,
                "is_only_self": self.is_only_self,
                "up_close_reply": self.up_close_reply,
                "up_close_danmu": self.up_close_danmu,
                "up_selection_reply": self.up_selection_reply,
                "lossless_music": self.lossless_music,
                "dolby": self.dolby,
            }
        )
        if self.dtime:
            payload["dtime"] = self.dtime
        else:
            payload.pop("dtime", None)
        if self.aid:
            payload["aid"] = self.aid
        return payload

    @classmethod
    def from_archive_view(cls, data: dict[str, Any]) -> "ArchiveDraft":
        """Build an edit draft from the creator center's archive view (``archive`` + ``videos``)."""

        archive = dict(data.get("archive") or {})
        videos = [VideoPart.from_payload(item) for item in data.get("videos") or []]
        modelled = {
            "title", "tid", "tag", "desc", "copyright", "source", "cover", "dynamic", "dtime",
            "no_reprint", "is_only_self", "up_close_reply", "up_close_danmu", "up_selection_reply",
            "lossless_music", "dolby", "aid", "videos",
        }
        extra = {key: value for key, value in archive.items() if key not in modelled}
        tags = [part for part in str(archive.get("tag") or "").split(",") if part]
        return cls(
            title=str(archive.get("title") or ""),
            tid=int(archive.get("tid") or 0),
            tags=tags,
            videos=videos,
            desc=str(archive.get("desc") or ""),
            copyright=int(archive.get("copyright") or COPYRIGHT_ORIGINAL),
            source=str(archive.get("source") or ""),
            cover=str(archive.get("cover") or ""),
            dynamic=str(archive.get("dynamic") or ""),
            dtime=int(archive["dtime"]) if archive.get("dtime") else None,
            no_reprint=int(archive.get("no_reprint") or 0),
            is_only_self=int(archive.get("is_only_self") or 0),
            up_close_reply=bool(archive.get("up_close_reply")),
            up_close_danmu=bool(archive.get("up_close_danmu")),
            up_selection_reply=bool(archive.get("up_selection_reply")),
            lossless_music=int(archive.get("lossless_music") or 0),
            dolby=int(archive.get("dolby") or 0),
            aid=int(archive["aid"]) if archive.get("aid") else None,
            extra=extra,
        )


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

    @classmethod
    def from_payload(cls, item: dict[str, Any]) -> "ArchiveSummary":
        archive = item.get("Archive") or item.get("archive") or item
        return cls(
            aid=int(archive.get("aid") or 0),
            bvid=str(archive.get("bvid") or ""),
            title=str(archive.get("title") or ""),
            cover=str(archive.get("cover") or ""),
            state=int(archive.get("state") or 0),
            state_desc=str(archive.get("state_desc") or ""),
            ptime=int(archive.get("ptime") or 0),
            reject_reason=str(archive.get("reject_reason") or ""),
        )


@dataclass(frozen=True)
class ArchivePage:
    items: tuple[ArchiveSummary, ...]
    page: int
    page_size: int
    total: int

from __future__ import annotations

import base64
import binascii
from concurrent.futures import ThreadPoolExecutor, as_completed
import gzip
import html
from html.parser import HTMLParser
import hashlib
import json
import logging
import re
import time
import unicodedata
import zlib
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Callable, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin
from urllib.request import Request, urlopen

from krok_helper.config import APP_NAME, APP_VERSION


log = logging.getLogger(__name__)


LYRICS_PREVIEW_LINE = "line"
LYRICS_PREVIEW_VERBATIM = "verbatim"
LYRICS_LANGUAGE_ORIGINAL = "original"
LYRICS_LANGUAGE_TRANSLATION = "translation"
DEFAULT_LYRICS_PROVIDER_IDS = ("qm", "kg", "ne", "lrclib")
DEFAULT_LYRICS_SEARCH_LIMIT = 25
PROVIDER_PAGE_SIZE = 25

_TIMESTAMP_PATTERN = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{2,3}))?\]")
_TOKEN_SPLIT_PATTERN = re.compile(r"[\s\-_/\\|,.;:!?()\[\]{}'\"`~]+")
_LRC_METADATA_LINE_PATTERN = re.compile(r"^\[(?:ar|al|au|by|offset|ti|tool):.*\]$", re.IGNORECASE)
_LRC_ANY_TIMESTAMP_PATTERN = re.compile(r"[\[<](\d{1,3}):(\d{2})(?:[.:](\d{2,3}))?[\]>]")
_LRC_TIMESTAMP_TOKEN_PATTERN = re.compile(r"(?P<open>[\[<])(\d{1,3}):(\d{2})(?:[.:](\d{2,3}))?(?P<close>[\]>])")
_INTRO_CREDIT_LINE_PATTERN = re.compile(
    r"^(?:作词|作曲|编曲|制作人|作詞|作曲|編曲|詞|曲|編|词|曲|编|lyric(?:s|ist)?|composer|arranger|producer|prod|歌手|演唱|vocal|artist)\s*[:：]",
    re.IGNORECASE,
)
_LINE_DURATION_PATTERN = re.compile(r"^\[(\d+),(\d+)\](.*)$")
_KRC_WORD_PATTERN = re.compile(r"<(?P<start>\d+),(?P<duration>\d+),\d+>(?P<content>[^<]*)")
_YRC_WORD_PATTERN = re.compile(r"\((?P<start>\d+),(?P<duration>\d+),\d+\)(?P<content>[^()]*)")

_PROVIDER_DISPLAY_NAMES = {
    "ne": "网易云音乐",
    "qm": "QQ音乐",
    "kg": "酷狗音乐",
    "lrclib": "LRCLIB",
    "utaten": "UtaTen",
}
_PROVIDER_PRIORITIES = {
    "qm": 40,
    "kg": 30,
    "ne": 20,
    "utaten": 15,
    "lrclib": 10,
}
UTATEN_RUBY_MARKER = "[tool:utaten-ruby]"
_KUGOU_SEARCH_DOMAINS = (
    "mobilecdnbj.kugou.com",
    "msearch.kugou.com",
    "mobiles.kugou.com",
    "msearchcdn.kugou.com",
)
_KUGOU_SIGN_SALT = "LnT6xpN3khm36zse0QzvmgTZ3waWdRSA"
_KUGOU_KRC_KEY = b"@Gaw^2tGQ61-\xce\xd2ni"


class LyricsSearchError(RuntimeError):
    """Raised when lyrics searching or lyrics loading fails."""

    def __init__(self, source: str, *, translate: Callable[[str], str] = str, **fields) -> None:
        self.source = source
        self.fields = fields
        super().__init__(self.render(translate))

    def render(self, translate: Callable[[str], str]) -> str:
        template = translate(self.source)
        if not self.fields:
            return template
        values = self.fields.copy()
        if values.get("provider") in _PROVIDER_DISPLAY_NAMES.values():
            values["provider"] = translate(values["provider"])
        for name, value in values.items():
            if isinstance(value, LyricsSearchError):
                values[name] = value.render(translate)
        return template.format(**values)


def _check_api_response(payload: object, provider: str, *, success: int = 0, key: str = "code") -> dict:
    if not isinstance(payload, dict):
        raise LyricsSearchError("{provider} 返回了无效数据。", provider=provider)
    code = payload.get(key)
    if code is not None and str(code) != str(success):
        raise LyricsSearchError("{provider} 接口返回错误（{key}={code}）。", provider=provider, key=key, code=code)
    return payload


@dataclass(slots=True)
class LyricsSearchCandidate:
    provider_id: str
    provider_name: str
    track_id: str
    title: str
    artist: str
    album: str
    duration_seconds: float | None
    provider_payload: object | None = None
    lyrics_payload: object | None = None
    line_lyrics: str = ""
    verbatim_lyrics: str = ""
    plain_lyrics: str = ""
    translation_lyrics: str = ""
    source_url: str | None = None
    source_priority: int = 0
    provider_position: int = 10_000
    query_variant_index: int = 0
    lyrics_loaded: bool = False
    load_error: str = ""
    title_match_tier: int = 0
    title_score: float = 0.0
    artist_score: float = 0.0
    album_score: float = 0.0
    lyrics_score: float = 0.0
    display_score: float = 0.0
    match_source: str = ""

    @property
    def key(self) -> str:
        return f"{self.provider_id}:{self.track_id}"

    @property
    def has_synced_lyrics(self) -> bool:
        return bool(self.line_lyrics.strip() or self.verbatim_lyrics.strip())

    @property
    def best_available_lyrics(self) -> str:
        return self.verbatim_lyrics.strip() or self.line_lyrics.strip() or self.plain_lyrics.strip()

    @property
    def has_translation(self) -> bool:
        return bool(self.translation_lyrics.strip())


@dataclass(slots=True, frozen=True)
class LyricsPreview:
    text: str
    used_synced_lyrics: bool
    used_estimated_char_timing: bool


@dataclass(slots=True, frozen=True)
class LyricsSearchBatch:
    results: list[LyricsSearchCandidate]
    overflow_results: list[LyricsSearchCandidate]
    next_provider_pages: dict[str, int]
    has_more: bool
    errors: tuple[str, ...] = ()


class LyricsProvider(Protocol):
    provider_id: str
    provider_name: str
    source_priority: int

    def search(self, keyword: str, *, limit: int = DEFAULT_LYRICS_SEARCH_LIMIT, page: int = 1) -> list[LyricsSearchCandidate]:
        ...

    def fetch_lyrics(self, candidate: LyricsSearchCandidate) -> LyricsSearchCandidate:
        ...


class LrclibFallbackProvider:
    provider_id = "lrclib"
    provider_name = _PROVIDER_DISPLAY_NAMES["lrclib"]
    source_priority = _PROVIDER_PRIORITIES["lrclib"]

    def search(self, keyword: str, *, limit: int = DEFAULT_LYRICS_SEARCH_LIMIT, page: int = 1) -> list[LyricsSearchCandidate]:
        params = urlencode({"q": keyword})
        request = Request(
            f"https://lrclib.net/api/search?{params}",
            headers={
                "Accept": "application/json",
                "User-Agent": f"{APP_NAME}/{APP_VERSION}",
            },
        )
        try:
            payload = _load_json_from_request(request)
        except LyricsSearchError as exc:
            raise LyricsSearchError("LRCLIB 请求失败: {error}", error=exc) from exc

        if not isinstance(payload, list):
            raise LyricsSearchError("LRCLIB 返回数据格式异常。")

        page_size = max(1, limit)
        start_index = max(0, (page - 1) * page_size)
        end_index = start_index + page_size
        items: list[LyricsSearchCandidate] = []
        for entry in payload[start_index:end_index]:
            if not isinstance(entry, dict):
                continue
            plain_lyrics = str(entry.get("plainLyrics") or "").strip()
            line_lyrics = _sanitize_lrc_text(str(entry.get("syncedLyrics") or "").strip())
            items.append(
                LyricsSearchCandidate(
                    provider_id=self.provider_id,
                    provider_name=self.provider_name,
                    track_id=str(entry.get("id") or ""),
                    title=str(entry.get("trackName") or entry.get("name") or "").strip(),
                    artist=str(entry.get("artistName") or "").strip(),
                    album=str(entry.get("albumName") or "").strip(),
                    duration_seconds=_coerce_float(entry.get("duration")),
                    provider_payload=entry,
                    line_lyrics=line_lyrics,
                    verbatim_lyrics="",
                    plain_lyrics=plain_lyrics or _strip_lrc_timestamps(line_lyrics),
                    source_priority=self.source_priority,
                    provider_position=start_index + len(items) + 1,
                    lyrics_loaded=bool(plain_lyrics or line_lyrics),
                )
            )
        return items

    def fetch_lyrics(self, candidate: LyricsSearchCandidate) -> LyricsSearchCandidate:
        if candidate.lyrics_loaded:
            return candidate
        payload = candidate.provider_payload
        if not isinstance(payload, dict):
            raise LyricsSearchError("LRCLIB 候选数据无效，无法加载歌词。")
        candidate.line_lyrics = _sanitize_lrc_text(str(payload.get("syncedLyrics") or "").strip())
        candidate.verbatim_lyrics = ""
        candidate.plain_lyrics = str(payload.get("plainLyrics") or "").strip() or _strip_lrc_timestamps(candidate.line_lyrics)
        candidate.lyrics_loaded = bool(candidate.line_lyrics or candidate.plain_lyrics)
        if not candidate.lyrics_loaded:
            raise LyricsSearchError("LRCLIB 没有返回可用歌词。")
        return candidate


class NeteaseLyricsProvider:
    provider_id = "ne"
    provider_name = _PROVIDER_DISPLAY_NAMES["ne"]
    source_priority = _PROVIDER_PRIORITIES["ne"]

    def search(self, keyword: str, *, limit: int = DEFAULT_LYRICS_SEARCH_LIMIT, page: int = 1) -> list[LyricsSearchCandidate]:
        page_size = PROVIDER_PAGE_SIZE
        items: list[LyricsSearchCandidate] = []
        request_page = max(1, page)
        for current_page in range(request_page, request_page + _page_count(limit, page_size)):
            offset = (current_page - 1) * page_size
            url = "https://music.163.com/api/cloudsearch/pc?" + urlencode(
                {
                    "s": keyword,
                    "type": "1",
                    "offset": str(offset),
                    "limit": str(page_size),
                }
            )
            request = Request(
                url,
                headers={
                    "Referer": "https://music.163.com/",
                    "User-Agent": "Mozilla/5.0",
                },
            )
            try:
                payload = _load_json_from_request(request)
            except LyricsSearchError as exc:
                raise LyricsSearchError("{provider} 搜索失败: {error}", provider=self.provider_name, error=exc) from exc

            _check_api_response(payload, self.provider_name, success=200)
            songs = payload.get("result", {}).get("songs", []) if isinstance(payload, dict) else []
            if not isinstance(songs, list) or not songs:
                break
            for song in songs:
                if not isinstance(song, dict):
                    continue
                artists = song.get("ar") or song.get("artists") or []
                artist_names = [str(artist.get("name") or "").strip() for artist in artists if isinstance(artist, dict)]
                album = song.get("al") or song.get("album") or {}
                items.append(
                    LyricsSearchCandidate(
                        provider_id=self.provider_id,
                        provider_name=self.provider_name,
                        track_id=str(song.get("id") or ""),
                        title=str(song.get("name") or "").strip(),
                        artist=" / ".join([name for name in artist_names if name]),
                        album=str(album.get("name") or "").strip() if isinstance(album, dict) else "",
                        duration_seconds=_coerce_float(song.get("dt")) / 1000.0 if song.get("dt") else None,
                        provider_payload={
                            "id": str(song.get("id") or ""),
                        },
                        source_priority=self.source_priority,
                        provider_position=offset + len(items) + 1,
                    )
                )
                if len(items) >= limit:
                    return items[:limit]
            if len(songs) < page_size:
                break
        return items[:limit]

    def fetch_lyrics(self, candidate: LyricsSearchCandidate) -> LyricsSearchCandidate:
        if candidate.lyrics_loaded:
            return candidate
        track_id = candidate.track_id.strip()
        if not track_id:
            raise LyricsSearchError("{provider} 缺少歌曲 ID，无法加载歌词。", provider=self.provider_name)

        url = "https://music.163.com/api/song/lyric?" + urlencode(
            {
                "id": track_id,
                "lv": "-1",
                "kv": "-1",
                "tv": "-1",
                "rv": "-1",
                "yv": "1",
            }
        )
        request = Request(
            url,
            headers={
                "Referer": "https://music.163.com/",
                "User-Agent": "Mozilla/5.0",
            },
        )
        try:
            payload = _load_json_from_request(request)
        except LyricsSearchError as exc:
            raise LyricsSearchError("{provider} 加载歌词失败: {error}", provider=self.provider_name, error=exc) from exc

        line_lyrics = _extract_nested_lyric(payload, "lrc")
        verbatim_lyrics = ""
        yrc_lyrics = _extract_nested_lyric(payload, "yrc") or _extract_nested_lyric(payload, "klyric")
        if yrc_lyrics:
            converted_line, converted_verbatim, converted_plain = _convert_yrc_text(yrc_lyrics)
            line_lyrics = converted_line or line_lyrics
            verbatim_lyrics = converted_verbatim
            candidate.plain_lyrics = converted_plain
        plain_lyrics = candidate.plain_lyrics or _strip_lrc_timestamps(line_lyrics)
        translation_lyrics = _extract_nested_lyric(payload, "tlyric")
        if not line_lyrics and not plain_lyrics:
            raise LyricsSearchError("{provider} 没有返回可用歌词。", provider=self.provider_name)

        candidate.lyrics_payload = payload
        candidate.line_lyrics = line_lyrics
        candidate.verbatim_lyrics = verbatim_lyrics
        candidate.plain_lyrics = plain_lyrics
        candidate.translation_lyrics = translation_lyrics
        candidate.lyrics_loaded = True
        return candidate


class UtatenLyricsProvider:
    provider_id = "utaten"
    provider_name = _PROVIDER_DISPLAY_NAMES["utaten"]
    source_priority = _PROVIDER_PRIORITIES["utaten"]
    base_url = "https://utaten.com"

    def search(
        self,
        keyword: str,
        *,
        limit: int = DEFAULT_LYRICS_SEARCH_LIMIT,
        page: int = 1,
        artist: str = "",
    ) -> list[LyricsSearchCandidate]:
        errors: list[LyricsSearchError] = []
        popular: list[dict[str, str]] = []
        latest: list[dict[str, str]] = []
        responded = False
        try:
            popular = self._search_all_variants(keyword, artist=artist)
            responded = True
        except LyricsSearchError as exc:
            errors.append(exc)
        # 人气排序整条失败（不是“确实无结果”）时仍要走发行日期排序；只有
        # 歌名搜索且至少两条结果时才值得再查一次最新（用于把“其余歌曲中最新
        # 的一首”插到第二位）。纯歌手搜索没有“最新第二”的语义，只打一次。
        has_title = bool(" ".join(keyword.split()))
        if (has_title and len(popular) >= 2) or not responded:
            try:
                latest = self._search_all_variants(keyword, artist=artist, sort="release_date_desc")
                responded = True
            except LyricsSearchError as exc:
                errors.append(exc)

        if not popular and not latest:
            if not responded and errors:
                raise LyricsSearchError("{provider} 搜索失败: {error}", provider=self.provider_name, error=errors[-1])
            return []

        all_items = list(popular or latest)
        if popular and latest:
            newest = next((item for item in latest if item["url"] != all_items[0]["url"]), None)
            if newest is not None:
                all_items = [item for item in all_items if item["url"] != newest["url"]]
                all_items.insert(1, newest)
        page_size = max(1, limit)
        start_index = max(0, (page - 1) * page_size)
        items: list[LyricsSearchCandidate] = []
        for index, entry in enumerate(all_items, start=1):
            source_url = entry["url"]
            track_id = source_url.rstrip("/").rsplit("/", 1)[-1]
            items.append(
                LyricsSearchCandidate(
                    provider_id=self.provider_id,
                    provider_name=self.provider_name,
                    track_id=track_id,
                    title=entry["title"],
                    artist=entry["artist"],
                    album="",
                    duration_seconds=None,
                    provider_payload={"url": source_url},
                    plain_lyrics=entry["snippet"],
                    source_url=source_url,
                    source_priority=self.source_priority,
                    provider_position=index,
                )
            )
        # 纯歌手搜索没有歌名关键词，用歌手参与匹配度计算，预览里才不会是
        # 全 0 分 / “匹配字段：歌名”。
        rank_keyword = keyword if keyword.strip() else artist
        for candidate in items:
            _rank_candidate(candidate, rank_keyword)
        items.sort(key=_sort_key, reverse=True)
        return items[start_index : start_index + page_size]

    def _search_all_variants(
        self,
        keyword: str,
        *,
        artist: str = "",
        sort: str = "popular_sort_asc",
    ) -> list[dict[str, str]]:
        """整个关键词都当歌名，不拆歌手、不枚举切分组合。

        歌曲标题本身可以带空格，按空格拆“歌名 + 歌手”会把标题拆坏；这里
        只保留一条路径，由 :meth:`_search_once` 用完整标题去查，再本地收窄。
        歌手是独立的可选字段；只填歌手、不填歌名时直接列该歌手的歌。
        """
        title = " ".join(keyword.split())
        artist = " ".join(artist.split())
        if not title and not artist:
            return []
        return self._search_once(title=title, artist=artist, sort=sort)

    #: 新搜索接口对非浏览器请求会返回空 body，所以这里带齐浏览器常规头。
    _SEARCH_HEADERS = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": (
            "text/html,application/xhtml+xml,application/xml;q=0.9,"
            "image/avif,image/webp,*/*;q=0.8"
        ),
        "Accept-Language": "ja,en-US;q=0.7,en;q=0.3",
        "Referer": "https://utaten.com/search",
        "Upgrade-Insecure-Requests": "1",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "same-origin",
    }
    #: 旧接口（固定 HTTP 200 空 body 的那套）保持原样，只在 primary 不通时兜底。
    _LEGACY_HEADERS = {
        "Accept-Language": "ja,en;q=0.8",
        "User-Agent": f"{APP_NAME}/{APP_VERSION} (lyrics search)",
    }

    def _search_once(
        self,
        *,
        title: str,
        artist: str = "",
        sort: str = "popular_sort_asc",
    ) -> list[dict[str, str]]:
        """歌名整串 + 可选独立歌手字段。

        优先走当前可用的 ``/search?title=...&artist_name=...&...&page=1``
        查询串接口；只有它返回空 body / 无可解析结果页时才回退到旧的
        ``show_artists=1`` 接口。新接口一旦正常应答（包括“确实无结果”），
        不再打旧接口。
        """
        title = " ".join(title.split())
        artist = " ".join(artist.split())
        if not title and not artist:
            return []
        primary_params = {
            "title": title,
            "artist_name": artist,
            "sub_title": "",
            "lyricist": "",
            "composer": "",
            "beginning": "",
            "body": "",
            "tag": "",
            "sort": sort,
            "page": "1",
        }
        primary_error: LyricsSearchError | None = None
        try:
            primary_text = _load_text_from_request(
                Request(
                    f"{self.base_url}/search?{urlencode(primary_params)}",
                    headers=dict(self._SEARCH_HEADERS),
                )
            )
            entries = self._parse_search_page(primary_text)
            if entries is not None:
                return self._filter_entries(entries, title=title, artist=artist)
        except LyricsSearchError as exc:
            primary_error = exc

        legacy_params = {
            "sort": sort,
            "title": title,
            "artist_name": artist,
            "beginning": "",
            "body": "",
            "lyricist": "",
            "composer": "",
            "sub_title": "",
            "tag": "",
            "show_artists": "1",
        }
        legacy_error: LyricsSearchError | None = None
        try:
            legacy_text = _load_text_from_request(
                Request(
                    f"{self.base_url}/search?{urlencode(legacy_params)}",
                    headers=dict(self._LEGACY_HEADERS),
                )
            )
            entries = self._parse_search_page(legacy_text)
            if entries is not None:
                return self._filter_entries(entries, title=title, artist=artist)
        except LyricsSearchError as exc:
            legacy_error = exc

        # 两次都是 HTTP 200 但没有可解析结果页：UtaTen 对“确实没有匹配”
        # 和反爬拦截都可能返回空 body。这里按“没有结果”处理，避免把
        # 空结果误报成弹窗错误；真正的网络/HTTP 异常才向上抛。
        if primary_error is not None and legacy_error is not None:
            raise LyricsSearchError(
                "新接口：{primary}；回退接口：{fallback}", primary=primary_error, fallback=legacy_error
            ) from legacy_error
        if primary_error is not None:
            raise primary_error
        if legacy_error is not None:
            raise LyricsSearchError("回退接口：{fallback}", fallback=legacy_error) from legacy_error
        log.warning("UtaTen 搜索返回空页面，按无结果处理 title=%r artist=%r", title, artist)
        return []

    def _parse_search_page(self, html_text: str) -> list[dict[str, str]] | None:
        """解析搜索结果页；空 body / 不是结果页返回 ``None`` 以触发回退。"""
        if not html_text.strip() or not _has_utaten_search_table(html_text):
            return None
        return _parse_utaten_search_results(html_text, base_url=self.base_url)

    @staticmethod
    def _filter_entries(
        entries: list[dict[str, str]],
        *,
        title: str,
        artist: str,
    ) -> list[dict[str, str]]:
        if title:
            entries = [entry for entry in entries if _utaten_title_matches(entry["title"], title)]
        if artist:
            filtered = [
                entry for entry in entries
                if _utaten_artist_matches(entry["artist"], artist)
            ]
            # 服务端 artist_name 已经是权威过滤；本地过滤只用于收窄明显
            # 不匹配的返回。若本地规则（空格/写法差异）把所有项都删光，
            # 宁可保留服务端结果，也不要误报“没有结果”。
            if filtered:
                entries = filtered
        return entries

    def fetch_lyrics(self, candidate: LyricsSearchCandidate) -> LyricsSearchCandidate:
        url = ""
        if isinstance(candidate.provider_payload, dict):
            url = str(candidate.provider_payload.get("url") or "")
        url = url or candidate.source_url or ""
        if not url:
            raise LyricsSearchError("UtaTen 候选数据无效，无法加载歌词。")

        request = Request(
            url,
            headers={
                "Accept-Language": "ja,en;q=0.8",
                "User-Agent": f"{APP_NAME}/{APP_VERSION} (lyrics fetch)",
            },
        )
        try:
            html_text = _load_text_from_request(request)
            plain_text, utaten_lrc = _parse_utaten_lyrics_page(
                html_text,
                title=candidate.title,
                artist=candidate.artist,
            )
        except LyricsSearchError as exc:
            raise LyricsSearchError("{provider} 加载歌词失败: {error}", provider=self.provider_name, error=exc) from exc

        candidate.lyrics_payload = {"url": url}
        candidate.line_lyrics = ""
        candidate.verbatim_lyrics = ""
        candidate.plain_lyrics = utaten_lrc
        candidate.translation_lyrics = ""
        candidate.lyrics_loaded = bool(plain_text.strip())
        if not candidate.lyrics_loaded:
            raise LyricsSearchError("UtaTen 没有返回可用歌词。")
        return candidate


class QqMusicLyricsProvider:
    provider_id = "qm"
    provider_name = _PROVIDER_DISPLAY_NAMES["qm"]
    source_priority = _PROVIDER_PRIORITIES["qm"]

    def search(self, keyword: str, *, limit: int = DEFAULT_LYRICS_SEARCH_LIMIT, page: int = 1) -> list[LyricsSearchCandidate]:
        """按 QQ 音乐的歌曲结果分页，保留每个版本的名称和歌词标识。"""
        page_size = PROVIDER_PAGE_SIZE
        items: list[LyricsSearchCandidate] = []
        request_page = max(1, page)
        for current_page in range(request_page, request_page + _page_count(limit, page_size)):
            songs = self._search_page(keyword, current_page, page_size)
            for position, song in enumerate(songs, start=1):
                if not isinstance(song, dict):
                    continue
                singers = song.get("singer") or []
                singer_names = [str(singer.get("name") or "").strip() for singer in singers if isinstance(singer, dict)]
                album = song.get("album")
                song_id = str(song.get("id") or "")
                song_mid = str(song.get("mid") or "")
                items.append(
                    LyricsSearchCandidate(
                        provider_id=self.provider_id,
                        provider_name=self.provider_name,
                        track_id=song_id or song_mid,
                        title=str(song.get("title") or song.get("name") or "").strip(),
                        artist=" / ".join([name for name in singer_names if name]),
                        album=str(album.get("name") or "").strip() if isinstance(album, dict) else "",
                        duration_seconds=_coerce_float(song.get("interval")),
                        provider_payload={"id": song_id, "mid": song_mid},
                        source_priority=self.source_priority,
                        provider_position=((current_page - 1) * page_size) + position,
                    )
                )
                if len(items) >= limit:
                    return items[:limit]
            if len(songs) < page_size:
                break
        return items[:limit]

    def _search_page(self, keyword: str, page: int, page_size: int) -> list:
        """通过移动网页的游客搜索获取一页完整单曲记录。"""
        payload = {
            "comm": {"ct": 23, "cv": 0, "format": "json", "uin": 0},
            "req_0": {
                "module": "music.search.SearchCgiService",
                "method": "DoSearchForQQMusicDesktop",
                "param": {
                    "remoteplace": "txt.mqq.all",
                    "query": keyword,
                    "search_type": 0,
                    "page_num": page,
                    "num_per_page": page_size,
                },
            },
        }
        request = Request(
            "https://u.y.qq.com/cgi-bin/musicu.fcg",
            data=json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept-Encoding": "gzip",
                "Referer": "https://i2.y.qq.com/n3/other/pages/myqq/index.html",
                "User-Agent": "Mozilla/5.0",
            },
        )
        try:
            response = _load_json_from_request(request)
        except LyricsSearchError as exc:
            raise LyricsSearchError("{provider} 搜索失败: {error}", provider=self.provider_name, error=exc) from exc

        # 网关成功时搜索子请求仍可能失败，只有实际返回的空列表才表示没有匹配。
        response = _check_api_response(response, self.provider_name)
        search = _check_api_response(response.get("req_0"), self.provider_name)
        data = search.get("data")
        body = _check_api_response(data, self.provider_name).get("body") if isinstance(data, dict) else None
        song_group = body.get("song") if isinstance(body, dict) else None
        songs = song_group.get("list") if isinstance(song_group, dict) else None
        if not isinstance(songs, list):
            raise LyricsSearchError("{provider} 返回了无效的歌曲列表。", provider=self.provider_name)
        return songs

    def fetch_lyrics(self, candidate: LyricsSearchCandidate) -> LyricsSearchCandidate:
        if candidate.lyrics_loaded:
            return candidate
        payload = candidate.provider_payload if isinstance(candidate.provider_payload, dict) else {}
        song_mid = str(payload.get("mid") or "").strip()
        song_id = _coerce_int(payload.get("id") or candidate.track_id)
        if not song_mid:
            raise LyricsSearchError("{provider} 缺少 songmid，无法加载歌词。", provider=self.provider_name)

        url = "https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg?" + urlencode(
            {
                "songmid": song_mid,
                "g_tk": "5381",
                "loginUin": "0",
                "hostUin": "0",
                "format": "json",
                "inCharset": "utf8",
                "outCharset": "utf-8",
                "notice": "0",
                "platform": "yqq.json",
                "needNewCode": "0",
                "nobase64": "1",
            }
        )
        request = Request(
            url,
            headers={
                "Referer": "https://y.qq.com/",
                "User-Agent": "Mozilla/5.0",
            },
        )
        primary_error = None
        try:
            response = _load_json_from_request(request)
            _check_api_response(response, self.provider_name)
        except LyricsSearchError as exc:
            primary_error = exc
            response = {}

        line_lyrics = _coerce_qq_lyric(response.get("lyric"))
        plain_lyrics = _strip_lrc_timestamps(line_lyrics)
        translation_lyrics = _strip_qq_translation_placeholders(_coerce_qq_lyric(response.get("trans")))
        modern_payload: dict = {}
        if not translation_lyrics or not line_lyrics:
            try:
                modern_payload = self._fetch_play_lyric_info(song_mid, song_id)
            except LyricsSearchError as exc:
                if not line_lyrics:
                    detail = LyricsSearchError("主接口：{error}；", error=primary_error) if primary_error else ""
                    raise LyricsSearchError("{provider} 加载歌词失败：{detail}备用接口：{error}", provider=self.provider_name, detail=detail, error=exc) from exc
                modern_payload = {}
            if modern_payload:
                translation_lyrics = _strip_qq_translation_placeholders(
                    _coerce_qq_lyric(
                        modern_payload.get("trans")
                        or modern_payload.get("transLyric")
                        or modern_payload.get("translate")
                        or modern_payload.get("translation")
                        or modern_payload.get("lt_lyric")
                    )
                )
                if not line_lyrics:
                    line_lyrics = _coerce_qq_lyric(modern_payload.get("lyric"))
                    plain_lyrics = _strip_lrc_timestamps(line_lyrics)
        if not line_lyrics and not plain_lyrics:
            raise LyricsSearchError("{provider} 没有返回可用歌词。", provider=self.provider_name)

        if modern_payload:
            response = dict(response)
            response["modern"] = modern_payload
        candidate.lyrics_payload = response
        candidate.line_lyrics = line_lyrics
        candidate.verbatim_lyrics = ""
        candidate.plain_lyrics = plain_lyrics
        candidate.translation_lyrics = translation_lyrics
        candidate.lyrics_loaded = True
        return candidate

    def _fetch_play_lyric_info(self, song_mid: str, song_id: int | None = None) -> dict:
        payload = {
            "comm": {
                "ct": 11,
                "cv": "1003006",
                "v": "1003006",
                "tmeAppID": "qqmusic",
            },
            "req": {
                "module": "music.musichallSong.PlayLyricInfo",
                "method": "GetPlayLyricInfo",
                "param": {
                    "songMID": song_mid,
                    "songID": song_id or 0,
                    "qrc": 0,
                    "trans": 1,
                    "roma": 0,
                },
            },
        }
        request = Request(
            "https://u.y.qq.com/cgi-bin/musicu.fcg",
            data=json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Referer": "https://y.qq.com/",
                "User-Agent": "Mozilla/5.0",
            },
        )
        response = _load_json_from_request(request)
        if not isinstance(response, dict):
            return {}
        _check_api_response(response, self.provider_name)
        data = response.get("req", {})
        _check_api_response(data, self.provider_name)
        if not isinstance(data, dict):
            return {}
        lyric_data = data.get("data", {})
        return lyric_data if isinstance(lyric_data, dict) else {}


class KugouLyricsProvider:
    provider_id = "kg"
    provider_name = _PROVIDER_DISPLAY_NAMES["kg"]
    source_priority = _PROVIDER_PRIORITIES["kg"]

    def search(self, keyword: str, *, limit: int = DEFAULT_LYRICS_SEARCH_LIMIT, page: int = 1) -> list[LyricsSearchCandidate]:
        page_size = PROVIDER_PAGE_SIZE
        items: list[LyricsSearchCandidate] = []
        request_page = max(1, page)
        for current_page in range(request_page, request_page + _page_count(limit, page_size)):
            url = "http://mobilecdnbj.kugou.com/api/v3/search/song?" + urlencode(
                {
                    "showtype": "14",
                    "highlight": "",
                    "pagesize": str(page_size),
                    "tag_aggr": "1",
                    "plat": "0",
                    "sver": "5",
                    "keyword": keyword,
                    "correct": "1",
                    "api_ver": "1",
                    "version": "9108",
                    "page": str(current_page),
                }
            )
            request = Request(url, headers={"User-Agent": "Mozilla/5.0"})
            try:
                payload = _load_json_from_request(request)
            except LyricsSearchError as exc:
                raise LyricsSearchError("{provider} 搜索失败: {error}", provider=self.provider_name, error=exc) from exc

            _check_api_response(payload, self.provider_name, success=1, key="status")
            _check_api_response(payload, self.provider_name, key="error_code")
            _check_api_response(payload, self.provider_name, key="errcode")
            songs = payload.get("data", {}).get("info", []) if isinstance(payload, dict) else []
            if not isinstance(songs, list) or not songs:
                break
            for song in songs:
                if not isinstance(song, dict):
                    continue
                items.append(
                    LyricsSearchCandidate(
                        provider_id=self.provider_id,
                        provider_name=self.provider_name,
                        track_id=str(song.get("album_audio_id") or song.get("audio_id") or song.get("hash") or ""),
                        title=str(song.get("songname") or "").strip(),
                        artist=str(song.get("singername") or "").replace("、", " / ").strip(),
                        album=str(song.get("album_name") or "").strip(),
                        duration_seconds=_coerce_float(song.get("duration")),
                        provider_payload={
                            "hash": str(song.get("hash") or ""),
                            "album_audio_id": str(song.get("album_audio_id") or ""),
                            "duration_ms": int(_coerce_float(song.get("duration")) * 1000) if song.get("duration") else 0,
                        },
                        source_priority=self.source_priority,
                        provider_position=((current_page - 1) * page_size) + len(items) + 1,
                    )
                )
                if len(items) >= limit:
                    return items[:limit]
            if len(songs) < page_size:
                break
        return items[:limit]

    def fetch_lyrics(self, candidate: LyricsSearchCandidate) -> LyricsSearchCandidate:
        if candidate.lyrics_loaded:
            return candidate
        payload = candidate.provider_payload if isinstance(candidate.provider_payload, dict) else {}
        song_hash = str(payload.get("hash") or "").strip()
        album_audio_id = str(payload.get("album_audio_id") or candidate.track_id or "").strip()
        duration_ms = int(payload.get("duration_ms") or round((candidate.duration_seconds or 0) * 1000))
        if not song_hash or not album_audio_id or duration_ms <= 0:
            raise LyricsSearchError("{provider} 缺少必要参数，无法加载歌词。", provider=self.provider_name)

        search_params = {
            "album_audio_id": album_audio_id,
            "duration": str(duration_ms),
            "hash": song_hash,
            "keyword": f"{candidate.artist or ''} - {candidate.title or ''}".strip(" -"),
            "lrctxt": "1",
            "man": "no",
        }
        try:
            search_response = self._request_lyric_api("https://lyrics.kugou.com/v1/search", search_params)
        except LyricsSearchError as exc:
            raise LyricsSearchError("{provider} 加载歌词失败: {error}", provider=self.provider_name, error=exc) from exc

        lyric_candidates = search_response.get("candidates", []) if isinstance(search_response, dict) else []
        if not isinstance(lyric_candidates, list) or not lyric_candidates:
            raise LyricsSearchError("{provider} 没有找到歌词。", provider=self.provider_name)

        lyric_info = lyric_candidates[0]
        if not isinstance(lyric_info, dict):
            raise LyricsSearchError("{provider} 返回了无效歌词数据。", provider=self.provider_name)

        download_params = {
            "accesskey": str(lyric_info.get("accesskey") or ""),
            "charset": "utf8",
            "client": "mobi",
            "fmt": "krc",
            "id": str(lyric_info.get("id") or ""),
            "ver": "1",
        }
        try:
            download_response = self._request_lyric_api("http://lyrics.kugou.com/download", download_params)
        except LyricsSearchError as exc:
            raise LyricsSearchError("{provider} 下载歌词失败: {error}", provider=self.provider_name, error=exc) from exc

        content = str(download_response.get("content") or "")
        if not content:
            raise LyricsSearchError("{provider} 没有返回歌词内容。", provider=self.provider_name)

        content_type = int(download_response.get("contenttype") or 0)
        if content_type == 2:
            plain_text = base64.b64decode(content).decode("utf-8", "replace").strip()
            candidate.line_lyrics = _sanitize_lrc_text(plain_text) if "[" in plain_text and "]" in plain_text else ""
            candidate.verbatim_lyrics = ""
            candidate.plain_lyrics = plain_text if not candidate.line_lyrics else _strip_lrc_timestamps(candidate.line_lyrics)
        else:
            try:
                raw_krc = _decrypt_kugou_krc(base64.b64decode(content))
            except (ValueError, zlib.error, binascii.Error) as exc:
                raise LyricsSearchError("{provider} 解密歌词失败: {error}", provider=self.provider_name, error=exc) from exc
            line_lyrics, verbatim_lyrics, plain_lyrics, translation_lyrics = _convert_krc_text(raw_krc)
            candidate.line_lyrics = line_lyrics
            candidate.verbatim_lyrics = verbatim_lyrics
            candidate.plain_lyrics = plain_lyrics
            candidate.translation_lyrics = translation_lyrics

        candidate.lyrics_payload = {"lyric_info": lyric_info, "download": download_response}
        candidate.lyrics_loaded = bool(candidate.line_lyrics or candidate.verbatim_lyrics or candidate.plain_lyrics)
        if not candidate.lyrics_loaded:
            raise LyricsSearchError("{provider} 没有返回可显示的歌词。", provider=self.provider_name)
        return candidate

    def _request_lyric_api(self, url: str, params: dict[str, str]) -> dict:
        base_params = {
            "appid": "3116",
            "clientver": "11070",
            **params,
        }
        signature = _build_kugou_signature(base_params)
        request_url = url + "?" + urlencode({**base_params, "signature": signature})
        mid = hashlib.md5(str(int(time.time() * 1000)).encode("utf-8")).hexdigest()
        request = Request(
            request_url,
            headers={
                "Accept-Encoding": "gzip, deflate",
                "Connection": "Keep-Alive",
                "KG-CLIENTTIMEMS": str(int(time.time() * 1000)),
                "KG-RC": "1",
                "KG-Rec": "1",
                "User-Agent": "Android14-1070-11070-201-0-Lyric-wifi",
                "mid": mid,
            },
        )
        payload = _load_json_from_request(request)
        error_code = payload.get("error_code", payload.get("errcode", 0)) if isinstance(payload, dict) else 0
        if error_code not in (0, 200):
            detail = payload.get("error_msg") or payload.get("errmsg")
            if detail:
                raise LyricsSearchError("{detail}", detail=detail)
            raise LyricsSearchError("接口返回错误")
        return payload


class LyricsSearchService:
    def __init__(self, providers: list[LyricsProvider] | None = None, *, translate: Callable[[str], str] = str) -> None:
        self.providers = providers or build_default_providers()
        self.provider_map = {provider.provider_id: provider for provider in self.providers}
        self._translate = translate

    def search(
        self,
        keyword: str,
        *,
        provider_ids: tuple[str, ...] = DEFAULT_LYRICS_PROVIDER_IDS,
        limit: int = DEFAULT_LYRICS_SEARCH_LIMIT,
        artist: str = "",
    ) -> list[LyricsSearchCandidate]:
        return self.search_batch(
            keyword, provider_ids=provider_ids, limit=limit, artist=artist
        ).results

    def search_batch(
        self,
        keyword: str,
        *,
        provider_ids: tuple[str, ...] = DEFAULT_LYRICS_PROVIDER_IDS,
        limit: int = DEFAULT_LYRICS_SEARCH_LIMIT,
        provider_pages: dict[str, int] | None = None,
        artist: str = "",
    ) -> LyricsSearchBatch:
        normalized_keyword = " ".join(keyword.split())
        normalized_artist = " ".join(artist.split())
        if not normalized_keyword and not normalized_artist:
            return LyricsSearchBatch(results=[], overflow_results=[], next_provider_pages={}, has_more=False)
        if normalized_artist and "utaten" not in provider_ids:
            raise LyricsSearchError("歌手搜索仅支持 UtaTen。", translate=self._translate)

        allowed_providers = [provider for provider in self.providers if provider.provider_id in provider_ids]
        if not allowed_providers:
            raise LyricsSearchError("没有可用的歌词来源。", translate=self._translate)

        log.info(
            "开始检索歌词 providers=%s page_state=%s limit=%s artist=%s",
            ",".join(provider.provider_id for provider in allowed_providers),
            provider_pages or {},
            limit,
            normalized_artist or "-",
        )

        ranked: dict[str, LyricsSearchCandidate] = {}
        errors: list[str] = []
        next_provider_pages: dict[str, int] = {}
        request_pages = {provider.provider_id: max(1, (provider_pages or {}).get(provider.provider_id, 1)) for provider in allowed_providers}

        def fetch_provider_page(provider: LyricsProvider) -> tuple[str, int, list[LyricsSearchCandidate]]:
            page = request_pages[provider.provider_id]
            if provider.provider_id == "utaten":
                return provider.provider_id, page, provider.search(
                    normalized_keyword,
                    limit=PROVIDER_PAGE_SIZE,
                    page=page,
                    artist=normalized_artist,
                )
            if not normalized_keyword:
                # 歌手字段只有 UtaTen 使用；其它来源没有关键词时不要发空查询。
                return provider.provider_id, page, []
            return provider.provider_id, page, provider.search(
                normalized_keyword, limit=PROVIDER_PAGE_SIZE, page=page
            )

        with ThreadPoolExecutor(max_workers=max(1, len(allowed_providers))) as executor:
            future_map = {executor.submit(fetch_provider_page, provider): provider for provider in allowed_providers}
            for future in as_completed(future_map):
                provider = future_map[future]
                try:
                    provider_id, page, results = future.result()
                except LyricsSearchError as exc:
                    log.warning("歌词来源检索失败 provider=%s error=%s", provider.provider_id, exc)
                    errors.append(exc.render(self._translate))
                    continue
                except Exception as exc:  # noqa: BLE001
                    log.exception("歌词来源发生异常 provider=%s", provider.provider_id)
                    errors.append(LyricsSearchError("{provider} 搜索失败: {error}", provider=provider.provider_name, error=exc).render(self._translate))
                    continue

                if len(results) >= PROVIDER_PAGE_SIZE:
                    next_provider_pages[provider_id] = page + 1
                for candidate in results:
                    candidate.query_variant_index = 0
                    _rank_candidate(candidate, normalized_keyword)
                    existing = ranked.get(candidate.key)
                    if existing is None or _sort_key(candidate) > _sort_key(existing):
                        ranked[candidate.key] = candidate

        # 单个/全部来源失败不再向上抛异常：检索页统一用空结果 + InfoBar
        # 反馈，结果表、状态栏和错误提示始终来自同一份 batch。
        if not ranked and errors:
            log.warning("歌词检索没有可用结果：%s", "；".join(dict.fromkeys(errors)))

        ordered = sorted(ranked.values(), key=_sort_key, reverse=True)
        visible_results = ordered[:limit]
        overflow_results = ordered[limit:]
        batch = LyricsSearchBatch(
            results=visible_results,
            overflow_results=overflow_results,
            next_provider_pages=next_provider_pages,
            has_more=bool(next_provider_pages or overflow_results),
            errors=tuple(dict.fromkeys(errors)),
        )
        log.info(
            "歌词检索完成 results=%s overflow=%s failed_providers=%s has_more=%s",
            len(batch.results),
            len(batch.overflow_results),
            len(errors),
            batch.has_more,
        )
        return batch

    def fetch_lyrics(self, candidate: LyricsSearchCandidate) -> LyricsSearchCandidate:
        provider = self.provider_map.get(candidate.provider_id)
        if provider is None:
            raise LyricsSearchError("未找到歌词来源适配器: {provider}", provider=candidate.provider_name, translate=self._translate)
        log.info("开始获取歌词 provider=%s track_id=%s", candidate.provider_id, candidate.track_id)
        try:
            result = provider.fetch_lyrics(candidate)
        except LyricsSearchError as exc:
            raise LyricsSearchError(exc.source, translate=self._translate, **exc.fields) from exc
        log.info("歌词获取完成 provider=%s track_id=%s", candidate.provider_id, candidate.track_id)
        return result


def _strip_html_tags(text: str) -> str:
    text = re.sub(r"(?is)<script.*?</script>|<style.*?</style>", "", text or "")
    text = re.sub(r"(?is)<br\s*/?>", "\n", text)
    text = re.sub(r"(?is)<[^>]+>", "", text)
    return " ".join(html.unescape(text).split())


def _has_utaten_search_table(html_text: str) -> bool:
    return bool(re.search(r'<table[^>]*class="[^"]*\bsearchResult\b', html_text or "", re.IGNORECASE))


def _utaten_title_matches(candidate_title: str, query_title: str) -> bool:
    """本地歌名过滤：只做归一化后的包含判断，不做相似度模糊匹配。"""
    query = _normalize_text(query_title)
    candidate = _normalize_text(candidate_title)
    if not query or not candidate:
        return False
    return query in candidate


def _utaten_artist_matches(candidate_artist: str, query_artist: str) -> bool:
    """本地歌手过滤：忽略空格差异，仍不做别名/模糊匹配。"""
    query = _normalize_text(query_artist).replace(" ", "")
    candidate = _normalize_text(candidate_artist).replace(" ", "")
    if not query or not candidate:
        return False
    return query in candidate


def _parse_utaten_search_results(html_text: str, *, base_url: str) -> list[dict[str, str]]:
    table_match = re.search(
        r'<table[^>]*class="[^"]*\bsearchResult\b[^"]*"[^>]*>(?P<body>.*?)</table>',
        html_text,
        re.IGNORECASE | re.DOTALL,
    )
    if not table_match:
        return []

    items: list[dict[str, str]] = []
    for row_match in re.finditer(r"<tr\b[^>]*>(?P<row>.*?)</tr>", table_match.group("body"), re.IGNORECASE | re.DOTALL):
        row = row_match.group("row")
        title_match = re.search(
            r'class="[^"]*\bsearchResult__title\b[^"]*"[^>]*>.*?<a\s+href="(?P<href>[^"]+)"[^>]*>(?P<title>.*?)</a>',
            row,
            re.IGNORECASE | re.DOTALL,
        )
        if not title_match:
            continue
        artist_match = re.search(
            r'class="[^"]*\bsearchResult__artist\b[^"]*"[^>]*>.*?<p>\s*<a\s+href="[^"]+"[^>]*>(?P<artist>.*?)</a>',
            row,
            re.IGNORECASE | re.DOTALL,
        )
        snippet_match = re.search(
            r'class="[^"]*\blyricList__beginning\b[^"]*"[^>]*>.*?<a\s+href="[^"]+"[^>]*>(?P<snippet>.*?)</a>',
            row,
            re.IGNORECASE | re.DOTALL,
        )
        title = _strip_html_tags(title_match.group("title"))
        artist = _strip_html_tags(artist_match.group("artist")) if artist_match else ""
        snippet = _strip_html_tags(snippet_match.group("snippet")) if snippet_match else ""
        if not title:
            continue
        items.append(
            {
                "title": title,
                "artist": artist,
                "snippet": snippet,
                "url": urljoin(base_url, html.unescape(title_match.group("href"))),
            }
        )
    return items


class _UtatenRubyLyricsParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._stack: list[str] = []
        self._ruby_rb: list[str] = []
        self._ruby_rt: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "br":
            self.parts.append("\n")
            return
        if tag.lower() != "span":
            self._stack.append("")
            return
        class_names = set(str(dict(attrs).get("class") or "").split())
        if "ruby" in class_names:
            self._stack.append("ruby")
            self._ruby_rb = []
            self._ruby_rt = []
        elif "rb" in class_names:
            self._stack.append("rb")
        elif "rt" in class_names:
            self._stack.append("rt")
        else:
            self._stack.append("")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() != "span" or not self._stack:
            return
        kind = self._stack.pop()
        if kind == "ruby":
            rb = _normalize_utaten_inline_text("".join(self._ruby_rb))
            rt = _normalize_utaten_inline_text("".join(self._ruby_rt))
            if rb and rt:
                self.parts.append(f"{{{_escape_utaten_annotated_text(rb)}||{_escape_utaten_annotated_text(rt)}}}")
            elif rb:
                self.parts.append(rb)
            self._ruby_rb = []
            self._ruby_rt = []

    def handle_data(self, data: str) -> None:
        if not data:
            return
        current = self._stack[-1] if self._stack else ""
        if current == "rb":
            self._ruby_rb.append(data)
        elif current == "rt":
            self._ruby_rt.append(data)
        elif "rt" not in self._stack:
            self.parts.append(data)


def _normalize_utaten_inline_text(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(text or "").replace("\u3000", " ")).strip()


def _escape_utaten_annotated_text(text: str) -> str:
    return (text or "").replace("{", "｛").replace("}", "｝")


def _parse_utaten_lyrics_page(html_text: str, *, title: str = "", artist: str = "") -> tuple[str, str]:
    body_match = re.search(
        r'<div[^>]*class="[^"]*\blyricBody\b[^"]*"[^>]*>.*?<div[^>]*class="[^"]*\bhiragana\b[^"]*"[^>]*>(?P<body>.*?)</div>',
        html_text,
        re.IGNORECASE | re.DOTALL,
    )
    if not body_match:
        raise LyricsSearchError("未找到 UtaTen 歌词正文。")

    parser = _UtatenRubyLyricsParser()
    parser.feed(body_match.group("body"))
    raw_lines = [_normalize_utaten_inline_text(line) for line in "".join(parser.parts).splitlines()]
    lines: list[str] = []
    for line in raw_lines:
        if not line:
            continue
        lines.append(line)

    annotated = "\n".join(lines).strip()
    if not annotated:
        raise LyricsSearchError("UtaTen 歌词正文为空。")

    metadata = [UTATEN_RUBY_MARKER]
    if title.strip():
        metadata.append(f"[ti:{title.strip()}]")
    if artist.strip():
        metadata.append(f"[ar:{artist.strip()}]")
    plain_text = re.sub(r"\{([^{}|]+)\|\|([^{}]*)\}", r"\1", annotated)
    return plain_text.strip(), "\n".join(metadata + [annotated]).strip()


def build_default_providers() -> list[LyricsProvider]:
    return [
        QqMusicLyricsProvider(),
        KugouLyricsProvider(),
        NeteaseLyricsProvider(),
        UtatenLyricsProvider(),
        LrclibFallbackProvider(),
    ]


def build_lyrics_preview(
    candidate: LyricsSearchCandidate,
    preview_mode: str,
    *,
    strip_intro_lines: bool = True,
    language: str = LYRICS_LANGUAGE_ORIGINAL,
) -> LyricsPreview:
    if strip_intro_lines:
        line_lyrics = _strip_leading_intro_lines(
            candidate.line_lyrics,
            title=candidate.title,
            artist=candidate.artist,
            album=candidate.album,
        )
        verbatim_lyrics = _strip_leading_intro_lines(
            candidate.verbatim_lyrics,
            title=candidate.title,
            artist=candidate.artist,
            album=candidate.album,
        )
        plain_lyrics = _strip_leading_intro_lines(
            candidate.plain_lyrics,
            title=candidate.title,
            artist=candidate.artist,
            album=candidate.album,
        )
        translation_lyrics = _strip_leading_intro_lines(
            candidate.translation_lyrics,
            title=candidate.title,
            artist=candidate.artist,
            album=candidate.album,
        )
    else:
        line_lyrics = candidate.line_lyrics
        verbatim_lyrics = candidate.verbatim_lyrics
        plain_lyrics = candidate.plain_lyrics
        translation_lyrics = candidate.translation_lyrics

    if language == LYRICS_LANGUAGE_TRANSLATION and translation_lyrics.strip():
        return LyricsPreview(
            text=translation_lyrics.strip(),
            used_synced_lyrics=True,
            used_estimated_char_timing=False,
        )

    if preview_mode == LYRICS_PREVIEW_VERBATIM:
        if verbatim_lyrics.strip():
            return LyricsPreview(
                text=verbatim_lyrics.strip(),
                used_synced_lyrics=True,
                used_estimated_char_timing=False,
            )
        if line_lyrics.strip():
            return LyricsPreview(
                text=_build_estimated_verbatim_lrc(parse_lrc_lines(line_lyrics)),
                used_synced_lyrics=True,
                used_estimated_char_timing=True,
            )
        return LyricsPreview(
            text=plain_lyrics.strip(),
            used_synced_lyrics=False,
            used_estimated_char_timing=False,
        )

    if line_lyrics.strip():
        return LyricsPreview(
            text=line_lyrics.strip(),
            used_synced_lyrics=True,
            used_estimated_char_timing=False,
        )

    return LyricsPreview(
        text=plain_lyrics.strip(),
        used_synced_lyrics=False,
        used_estimated_char_timing=False,
    )


@dataclass(slots=True, frozen=True)
class ParsedLrcLine:
    start_ms: int
    text: str


def parse_lrc_lines(text: str) -> list[ParsedLrcLine]:
    lines: list[ParsedLrcLine] = []
    for raw_line in text.splitlines():
        matches = list(_TIMESTAMP_PATTERN.finditer(raw_line))
        if not matches:
            continue
        lyric_text = _TIMESTAMP_PATTERN.sub("", raw_line).strip()
        for match in matches:
            lines.append(ParsedLrcLine(start_ms=_parse_timestamp_match(match), text=lyric_text))
    return sorted(lines, key=lambda line: line.start_ms)


def format_lrc_timestamp(milliseconds: int) -> str:
    total_cs = max(0, int(milliseconds) + 5) // 10
    minutes = total_cs // 6_000
    seconds = (total_cs % 6_000) // 100
    hundredths = total_cs % 100
    return f"{minutes:02}:{seconds:02}.{hundredths:02}"


# 铺轴的「单元」判定：字母词组整词一个单元，其余非空白字符各自一个单元。
# 汉字 / 假名 / 谚文的 .isalpha() 同为 True，按码位范围排除后才能按单字成轴。
_LATIN_WORD_EXTRA_CHARS = "'’"
_NON_LATIN_ALPHA_CODE_RANGES = (
    (0x1100, 0x11FF),    # 谚文字母
    (0x2E80, 0x2FDF),    # CJK 部首补充
    (0x3000, 0x303F),    # CJK 符号与标点
    (0x3040, 0x30FF),    # 平假名 / 片假名
    (0x3130, 0x318F),    # 谚文兼容字母
    (0x3400, 0x4DBF),    # CJK 扩展 A
    (0x4E00, 0x9FFF),    # CJK 基本区
    (0xA960, 0xA97F),    # 谚文字母扩展 A
    (0xAC00, 0xD7AF),    # 谚文音节
    (0xF900, 0xFAFF),    # CJK 兼容表意文字
    (0xFF66, 0xFF9F),    # 半角片假名
    (0x20000, 0x2FA1F),  # CJK 扩展 B 及之后
)


def _is_latin_word_char(char: str) -> bool:
    if char in _LATIN_WORD_EXTRA_CHARS:
        return True
    if not char.isalpha():
        return False
    code = ord(char)
    return not any(start <= code <= end for start, end in _NON_LATIN_ALPHA_CODE_RANGES)


def _split_verbatim_units(text: str) -> list[tuple[int, str]]:
    """把一行文本切成铺轴单元，返回 ``[(字符偏移, 单元文本)]``。

    字母词组（``Apple``）整词一个单元；其余非空白字符各自一个单元；
    空白不占单元，由渲染方原样保留。
    """
    units: list[tuple[int, str]] = []
    word = ""
    word_start = 0
    for index, char in enumerate(text):
        if _is_latin_word_char(char):
            if not word:
                word_start = index
            word += char
            continue
        if word:
            units.append((word_start, word))
            word = ""
        if not char.isspace():
            units.append((index, char))
    if word:
        units.append((word_start, word))
    return units


def _render_verbatim_units(units: list[tuple[int, str]]) -> str:
    """把逐单元 ``(时间戳, 文本)`` 渲染成一行内联时间戳 LRC（``[ts]单元``）。

    单元粒度就是逐字粒度：汉字 / 假名 / 谚文按单字，字母词组按整词 ——
    英文（及德文等拉丁文本）的「逐字」是 word by word，与 SUG 中「英文词
    = 一个节奏点单位」的模型一致。
    """
    return "".join(
        f"[{format_lrc_timestamp(start_ms)}]{unit}" for start_ms, unit in units
    )


def _render_verbatim_pieces(pieces: list[tuple[int, str]]) -> str:
    """把来源逐段 ``(时间戳, 文本)`` 渲染成一行内联时间戳 LRC。

    纯空白段不占轴：行首空白并入其后的首个带轴段，其余贴在前一段尾部。
    """
    timed: list[tuple[int, str]] = []
    pending_prefix = ""
    for start_ms, text in pieces:
        if not text.strip():
            if timed:
                previous_start_ms, previous_text = timed[-1]
                timed[-1] = (previous_start_ms, previous_text + text)
            else:
                pending_prefix += text
            continue
        timed.append((start_ms, f"{pending_prefix}{text}"))
        pending_prefix = ""
    if not timed:
        return ""
    if pending_prefix:
        last_start_ms, last_text = timed[-1]
        timed[-1] = (last_start_ms, f"{last_text}{pending_prefix}")
    return _render_verbatim_units(timed)


def _build_estimated_verbatim_lrc(lines: list[ParsedLrcLine]) -> str:
    rendered_lines: list[str] = []
    for index, line in enumerate(lines):
        if not line.text:
            continue
        next_start_ms = lines[index + 1].start_ms if index + 1 < len(lines) else None
        line_end_ms = _estimate_line_end_ms(line.start_ms, next_start_ms, line.text)
        rendered_lines.append(_render_verbatim_line(line.start_ms, line_end_ms, line.text))
    return "\n".join(rendered_lines)


def _render_verbatim_line(start_ms: int, end_ms: int, text: str) -> str:
    units = _split_verbatim_units(text)
    if not units:
        return f"[{format_lrc_timestamp(start_ms)}]{text}"

    visible_count = sum(1 for char in text if not char.isspace())
    span_ms = max(end_ms - start_ms, visible_count * 40)
    step_ms = max(span_ms // len(units), 40)

    pieces: list[tuple[int, str]] = [
        (start_ms + min(index * step_ms, span_ms), unit)
        for index, (_offset, unit) in enumerate(units)
    ]
    # 空白原样保留：行首空白并入首个单元，其余空白贴在前一个单元尾部 ——
    # 字级形态下与旧输出一致；增强型解析按「标签到下一个标签」取段，
    # 尾随空白随之进入该段，不会丢。
    leading = text[: units[0][0]]
    if leading:
        piece_start_ms, piece_text = pieces[0]
        pieces[0] = (piece_start_ms, leading + piece_text)
    for index, (offset, unit) in enumerate(units):
        gap_start = offset + len(unit)
        gap_end = units[index + 1][0] if index + 1 < len(units) else len(text)
        if gap_end > gap_start:
            piece_start_ms, piece_text = pieces[index]
            pieces[index] = (piece_start_ms, piece_text + text[gap_start:gap_end])
    return _render_verbatim_units(pieces)


def _estimate_line_end_ms(start_ms: int, next_start_ms: int | None, text: str) -> int:
    if next_start_ms is not None and next_start_ms > start_ms:
        return next_start_ms
    visible_chars = max(1, sum(1 for char in text if not char.isspace()))
    estimated_span = min(max(visible_chars * 140, 1_200), 7_000)
    return start_ms + estimated_span


def _build_query_variants(keyword: str) -> list[str]:
    variants: list[str] = []

    def add(candidate: str) -> None:
        cleaned = " ".join(candidate.split())
        if cleaned and cleaned not in variants:
            variants.append(cleaned)

    add(keyword)
    for separator in (" - ", " / ", "、", "|"):
        if separator in keyword:
            parts = [part.strip() for part in keyword.split(separator) if part.strip()]
            if len(parts) >= 2:
                add(" ".join(parts))
                for part in parts:
                    add(part)
            break
    return variants


def _rank_candidate(candidate: LyricsSearchCandidate, keyword: str) -> None:
    candidate.title_match_tier = _title_match_tier(keyword, candidate.title)
    candidate.title_score = _score_text(keyword, candidate.title)
    candidate.artist_score = _score_text(keyword, candidate.artist)
    candidate.album_score = _score_text(keyword, candidate.album)
    candidate.lyrics_score = _score_text(keyword, candidate.plain_lyrics or candidate.line_lyrics)
    candidate.display_score = round(
        candidate.title_score * 0.55
        + candidate.artist_score * 0.25
        + candidate.album_score * 0.12
        + candidate.lyrics_score * 0.08
        + (candidate.source_priority / 20.0),
        1,
    )
    candidate.match_source = _best_match_source(candidate)


def _best_match_source(candidate: LyricsSearchCandidate) -> str:
    field_scores = {
        "歌名": candidate.title_score,
        "歌手": candidate.artist_score,
        "专辑": candidate.album_score,
        "歌词片段": candidate.lyrics_score,
    }
    return max(field_scores.items(), key=lambda item: item[1])[0]


def _sort_key(candidate: LyricsSearchCandidate) -> tuple:
    if candidate.provider_id == "utaten":
        # Reserve the popular/newest slots; rank the remainder by relevance.
        pinned = 3 - candidate.provider_position if candidate.provider_position <= 2 else 0
        return (
            pinned, candidate.title_match_tier, candidate.title_score,
            candidate.artist_score, candidate.album_score, candidate.lyrics_score,
            candidate.display_score, -candidate.query_variant_index, -candidate.provider_position,
        )
    return (
        candidate.title_match_tier,
        -candidate.query_variant_index,
        -candidate.provider_position,
        candidate.source_priority,
        candidate.title_score,
        candidate.artist_score,
        candidate.album_score,
        candidate.lyrics_score,
        candidate.display_score,
    )


def _title_match_tier(keyword: str, title: str) -> int:
    normalized_keyword = _normalize_text(keyword)
    normalized_title = _normalize_text(title)
    if not normalized_keyword or not normalized_title:
        return 0
    if normalized_keyword == normalized_title:
        return 4

    compact_keyword = re.sub(r"[^0-9a-z\u3040-\u30ff\u3400-\u9fff]+", "", normalized_keyword)
    compact_title = re.sub(r"[^0-9a-z\u3040-\u30ff\u3400-\u9fff]+", "", normalized_title)
    if compact_keyword and compact_keyword == compact_title:
        return 4
    if normalized_title.startswith(normalized_keyword) or compact_title.startswith(compact_keyword):
        return 3
    if normalized_keyword in normalized_title or (compact_keyword and compact_keyword in compact_title):
        return 2
    return 1 if _score_text(keyword, title) >= 80 else 0


def _score_text(keyword: str, text: str) -> float:
    normalized_keyword = _normalize_text(keyword)
    normalized_text = _normalize_text(text)
    if not normalized_keyword or not normalized_text:
        return 0.0
    if normalized_keyword == normalized_text:
        return 100.0

    score = SequenceMatcher(None, normalized_keyword, normalized_text).ratio() * 100
    if normalized_keyword in normalized_text:
        score = max(score, 92.0)

    keyword_tokens = _tokenize(normalized_keyword)
    text_tokens = _tokenize(normalized_text)
    if keyword_tokens and text_tokens:
        overlap = sum(1 for token in keyword_tokens if token in text_tokens)
        coverage = overlap / len(keyword_tokens)
        if coverage:
            score = max(score, coverage * 95.0)
        prefix_hits = sum(1 for token in keyword_tokens if any(text_token.startswith(token) for text_token in text_tokens))
        if prefix_hits:
            score = max(score, prefix_hits / len(keyword_tokens) * 90.0)

    return round(min(score, 100.0), 2)


def _tokenize(text: str) -> list[str]:
    return [token for token in _TOKEN_SPLIT_PATTERN.split(text) if token]


def _normalize_text(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text or "")
    normalized = normalized.casefold()
    normalized = re.sub(r"\s+", " ", normalized)
    return normalized.strip()


def _parse_timestamp_match(match: re.Match[str]) -> int:
    minutes = int(match.group(1))
    seconds = int(match.group(2))
    fraction = match.group(3) or "00"
    milliseconds = int(fraction.ljust(3, "0")[:3])
    return minutes * 60_000 + seconds * 1_000 + milliseconds


def _coerce_float(value: object) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _coerce_int(value: object) -> int | None:
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _sanitize_lrc_text(text: str) -> str:
    if not text.strip():
        return ""
    raw_lines = [_normalize_lyric_spacing(line).strip() for line in text.splitlines()]
    has_timestamped_lines = any(_LRC_ANY_TIMESTAMP_PATTERN.search(line) for line in raw_lines)
    kept_lines: list[str] = []
    for raw_line in raw_lines:
        if not raw_line or _LRC_METADATA_LINE_PATTERN.match(raw_line):
            continue
        if has_timestamped_lines and not _LRC_ANY_TIMESTAMP_PATTERN.search(raw_line):
            continue
        normalized_line = _normalize_lrc_timestamp_tokens(raw_line)
        normalized_line = _remove_spaces_after_timestamps(normalized_line)
        lyric_body = _LRC_TIMESTAMP_TOKEN_PATTERN.sub("", normalized_line).strip()
        if not lyric_body:
            continue
        kept_lines.append(normalized_line)
    return "\n".join(kept_lines).strip()


def _strip_lrc_timestamps(text: str) -> str:
    if not text.strip():
        return ""
    body_lines: list[str] = []
    for raw_line in text.splitlines():
        line = _normalize_lyric_spacing(raw_line).strip()
        if not line or _LRC_METADATA_LINE_PATTERN.match(line):
            continue
        body_lines.append(_LRC_TIMESTAMP_TOKEN_PATTERN.sub("", line).strip())
    return "\n".join([line for line in body_lines if line]).strip()


def _normalize_lrc_timestamp_tokens(text: str) -> str:
    def repl(match: re.Match[str]) -> str:
        open_token = match.group("open")
        close_token = match.group("close")
        minutes = int(match.group(2))
        seconds = int(match.group(3))
        fraction = match.group(4) or "00"
        timestamp_ms = minutes * 60_000 + seconds * 1_000 + int(fraction.ljust(3, "0")[:3])
        return f"{open_token}{format_lrc_timestamp(timestamp_ms)}{close_token}"

    return _LRC_TIMESTAMP_TOKEN_PATTERN.sub(repl, text)


def _remove_spaces_after_timestamps(text: str) -> str:
    return re.sub(r"(?<=[\]>])[ \t]+", "", text)


def _normalize_lyric_spacing(text: str) -> str:
    return str(text or "").replace("\u3000", " ")


def _strip_leading_intro_lines(text: str, *, title: str = "", artist: str = "", album: str = "") -> str:
    if not text.strip():
        return ""

    raw_lines = [line.strip() for line in text.splitlines() if line.strip()]

    # UtaTen 标记 LRC 头部固定是 `[tool:utaten-ruby]` + 可选 `[ti:]`/`[ar:]`，这些行的
    # 冒号位置和长度恰好命中 _looks_like_intro_credit_line_v2，会被当作 intro credit
    # 删掉。但删掉头行 marker 后 SUG 就无法识别 utaten 格式、会重新分词+注音，
    # 整条 ruby 链路失效。保留头部连续的 LRC 元数据行（含 utaten marker），
    # 只对其后的内容行做 intro 探测。
    header_end = 0
    while header_end < len(raw_lines) and _LRC_METADATA_LINE_PATTERN.match(raw_lines[header_end]):
        header_end += 1

    header_lines = raw_lines[:header_end]
    body_lines = raw_lines[header_end:]

    drop_count = 0
    max_probe_lines = min(5, len(body_lines))
    for index in range(max_probe_lines):
        content = _LRC_TIMESTAMP_TOKEN_PATTERN.sub("", body_lines[index]).strip()
        if _looks_like_intro_credit_line_v2(content, title=title, artist=artist, album=album):
            drop_count += 1
            continue
        break
    return "\n".join(header_lines + body_lines[drop_count:]).strip()


def _looks_like_intro_credit_line(text: str, *, title: str = "", artist: str = "", album: str = "") -> bool:
    content = text.strip()
    if not content:
        return False
    if _INTRO_CREDIT_LINE_PATTERN.match(content):
        return True
    separator_index = min((index for index in (content.find(":"), content.find("：")) if index >= 0), default=-1)
    if 0 < separator_index <= 6 and len(content) <= 40:
        return True

    compact_content = _compact_compare_text(content)
    compact_title = _compact_compare_text(title)
    compact_artist = _compact_compare_text(artist)
    compact_album = _compact_compare_text(album)

    if compact_title and compact_artist and compact_title in compact_content and compact_artist in compact_content:
        remainder = compact_content.replace(compact_title, "", 1).replace(compact_artist, "", 1)
        if len(remainder) <= 4:
            return True
    if compact_title and compact_album and compact_title in compact_content and compact_album in compact_content:
        remainder = compact_content.replace(compact_title, "", 1).replace(compact_album, "", 1)
        if len(remainder) <= 4:
            return True
    normalized_content = _normalize_text(content)
    normalized_title = _normalize_text(title)
    if normalized_title and normalized_content.startswith(normalized_title) and len(content) <= 80:
        tail = normalized_content[len(normalized_title):].strip()
        if tail.startswith(("-", "–", "—", "/", "／")) or any(separator in content for separator in (" - ", " / ", "/", "／")):
            return True
    return False


def _compact_compare_text(text: str) -> str:
    return re.sub(r"[^0-9a-z\u3040-\u30ff\u3400-\u9fff]+", "", _normalize_text(text))


def _looks_like_intro_credit_line_v2(text: str, *, title: str = "", artist: str = "", album: str = "") -> bool:
    content = text.strip()
    if not content:
        return False
    if _INTRO_CREDIT_LINE_PATTERN.match(content):
        return True

    separator_index = min((index for index in (content.find(":"), content.find("：")) if index >= 0), default=-1)
    if 0 < separator_index <= 8 and len(content) <= 48:
        return True

    compact_content = _compact_compare_text(content)
    compact_title = _compact_compare_text(title)
    compact_artist = _compact_compare_text(artist)
    compact_album = _compact_compare_text(album)
    compact_title_base = _compact_compare_text(_strip_parenthetical_segments(title))
    compact_artist_base = _compact_compare_text(_strip_parenthetical_segments(artist))
    compact_album_base = _compact_compare_text(_strip_parenthetical_segments(album))

    if compact_title and compact_artist and compact_title in compact_content and compact_artist in compact_content:
        remainder = compact_content.replace(compact_title, "", 1).replace(compact_artist, "", 1)
        if len(remainder) <= 8:
            return True
    if compact_title and compact_album and compact_title in compact_content and compact_album in compact_content:
        remainder = compact_content.replace(compact_title, "", 1).replace(compact_album, "", 1)
        if len(remainder) <= 8:
            return True
    if compact_title_base and compact_artist_base and compact_title_base in compact_content and compact_artist_base in compact_content:
        remainder = compact_content.replace(compact_title_base, "", 1).replace(compact_artist_base, "", 1)
        if len(remainder) <= 14:
            return True
    if compact_title_base and compact_album_base and compact_title_base in compact_content and compact_album_base in compact_content:
        remainder = compact_content.replace(compact_title_base, "", 1).replace(compact_album_base, "", 1)
        if len(remainder) <= 14:
            return True

    normalized_content = _normalize_text(content)
    normalized_title = _normalize_text(title)
    normalized_title_base = _normalize_text(_strip_parenthetical_segments(title))
    if normalized_title and normalized_content.startswith(normalized_title) and len(content) <= 96:
        tail = normalized_content[len(normalized_title):].strip()
        if tail.startswith(("-", "–", "—", "/", "／")) or any(separator in content for separator in (" - ", " / ", "/", "／")):
            return True
    if normalized_title_base and normalized_content.startswith(normalized_title_base) and len(content) <= 96:
        tail = normalized_content[len(normalized_title_base):].strip()
        if tail.startswith(("-", "–", "—", "/", "／")) or any(separator in content for separator in (" - ", " / ", "/", "／")):
            return True
    return False


def _strip_parenthetical_segments(text: str) -> str:
    return re.sub(r"[\(\[\{（【「『].*?[\)\]\}）】」』]", "", text or "").strip()


def _page_count(limit: int, page_size: int) -> int:
    return max(1, (max(limit, 1) + page_size - 1) // page_size)


def _load_json_from_request(request: Request) -> dict | list:
    try:
        try:
            from krok_helper.network import build_urllib_opener_for_current_settings

            open_request = build_urllib_opener_for_current_settings().open
        except Exception:
            open_request = urlopen
        with open_request(request, timeout=20) as response:
            payload = response.read()
            content_encoding = response.headers.get("Content-Encoding", "")
    except HTTPError as exc:
        raise LyricsSearchError("HTTP {code}", code=exc.code) from exc
    except URLError as exc:
        raise LyricsSearchError("网络错误: {reason}", reason=exc.reason) from exc
    except TimeoutError as exc:
        raise LyricsSearchError("请求超时") from exc

    if "gzip" in content_encoding.lower() or payload[:2] == b"\x1f\x8b":
        payload = gzip.decompress(payload)
    try:
        return json.loads(payload.decode("utf-8", "replace"))
    except json.JSONDecodeError as exc:
        raise LyricsSearchError("返回了无法解析的数据") from exc


def _load_text_from_request(request: Request) -> str:
    try:
        try:
            from krok_helper.network import build_urllib_opener_for_current_settings

            open_request = build_urllib_opener_for_current_settings().open
        except Exception:
            open_request = urlopen
        with open_request(request, timeout=20) as response:
            payload = response.read()
            content_encoding = response.headers.get("Content-Encoding", "")
            content_type = response.headers.get("Content-Type", "")
    except HTTPError as exc:
        raise LyricsSearchError("HTTP {code}", code=exc.code) from exc
    except URLError as exc:
        raise LyricsSearchError("网络错误: {reason}", reason=exc.reason) from exc
    except TimeoutError as exc:
        raise LyricsSearchError("请求超时") from exc

    if "gzip" in content_encoding.lower() or payload[:2] == b"\x1f\x8b":
        payload = gzip.decompress(payload)
    charset_match = re.search(r"charset=([\w.-]+)", content_type, re.IGNORECASE)
    encoding = charset_match.group(1) if charset_match else "utf-8"
    return payload.decode(encoding, "replace")


def _extract_nested_lyric(payload: object, key: str) -> str:
    if not isinstance(payload, dict):
        return ""
    value = payload.get(key)
    if not isinstance(value, dict):
        return ""
    lyric = str(value.get("lyric") or "").strip()
    if not lyric:
        return ""
    return _sanitize_lrc_text(lyric)


def _coerce_qq_lyric(value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if "[" in text and "]" in text:
        return _sanitize_lrc_text(text)
    try:
        decoded = base64.b64decode(text).decode("utf-8", "replace").strip()
    except (binascii.Error, ValueError):
        return _sanitize_lrc_text(text)
    return _sanitize_lrc_text(decoded)


def _strip_qq_translation_placeholders(text: str) -> str:
    if not text.strip():
        return ""
    kept_lines: list[str] = []
    for line in text.splitlines():
        body = _LRC_TIMESTAMP_TOKEN_PATTERN.sub("", line).strip()
        if body == "//":
            continue
        kept_lines.append(line)
    return "\n".join(kept_lines).strip()


def _build_kugou_signature(params: dict[str, str]) -> str:
    joined = "".join(
        f"{key}={json.dumps(value, ensure_ascii=False) if isinstance(value, dict) else value}"
        for key, value in sorted(params.items())
    )
    raw = f"{_KUGOU_SIGN_SALT}{joined}{_KUGOU_SIGN_SALT}".encode("utf-8")
    return hashlib.md5(raw).hexdigest()


def _decrypt_kugou_krc(payload: bytes) -> str:
    encrypted = payload[4:] if payload.startswith(b"krc1") else payload[4:]
    decrypted = bytearray()
    for index, item in enumerate(encrypted):
        decrypted.append(item ^ _KUGOU_KRC_KEY[index % len(_KUGOU_KRC_KEY)])
    return zlib.decompress(bytes(decrypted)).decode("utf-8", "replace").lstrip("\ufeff")


def _convert_krc_text(text: str) -> tuple[str, str, str, str]:
    line_parts: list[str] = []
    verbatim_parts: list[str] = []
    line_starts: list[int] = []

    for raw_line in text.splitlines():
        line = raw_line.strip()
        match = _LINE_DURATION_PATTERN.match(line)
        if not match:
            continue
        line_start = int(match.group(1))
        line_starts.append(line_start)
        line_content = match.group(3)
        words = list(_KRC_WORD_PATTERN.finditer(line_content))
        if not words:
            clean_text = line_content.strip()
            if clean_text:
                line_parts.append(f"[{format_lrc_timestamp(line_start)}]{clean_text}")
            continue

        text_parts: list[str] = []
        pieces: list[tuple[int, str]] = []
        for word_match in words:
            word_text = word_match.group("content")
            if not word_text:
                continue
            word_start = line_start + int(word_match.group("start"))
            text_parts.append(word_text)
            pieces.append((word_start, word_text))
        merged_text = "".join(text_parts).strip()
        if merged_text:
            line_parts.append(f"[{format_lrc_timestamp(line_start)}]{merged_text}")
            verbatim_parts.append(_render_verbatim_pieces(pieces))

    line_lyrics = _sanitize_lrc_text("\n".join(line_parts))
    verbatim_lyrics = _sanitize_lrc_text("\n".join([part for part in verbatim_parts if part]))
    plain_lyrics = _strip_lrc_timestamps(line_lyrics) or _strip_lrc_timestamps(verbatim_lyrics)
    translation_lyrics = _extract_kugou_language_translation(text, line_starts)
    return line_lyrics, verbatim_lyrics, plain_lyrics, translation_lyrics


def _extract_kugou_language_translation(text: str, line_starts: list[int]) -> str:
    translation_parts: list[str] = []
    for raw_match in re.finditer(r"^\[language:([^\]]+)\]", text, flags=re.MULTILINE):
        encoded = raw_match.group(1).strip()
        if not encoded:
            continue
        try:
            padding = "=" * (-len(encoded) % 4)
            payload = json.loads(base64.b64decode(encoded + padding).decode("utf-8", "replace"))
        except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        for language_item in payload.get("content", []):
            if not isinstance(language_item, dict):
                continue
            try:
                item_type = int(language_item.get("type") or -1)
            except (TypeError, ValueError):
                continue
            if item_type != 1:
                continue
            lyric_rows = language_item.get("lyricContent")
            if not isinstance(lyric_rows, list):
                continue
            for index, row in enumerate(lyric_rows):
                if index >= len(line_starts):
                    break
                translated_text = _flatten_kugou_language_row(row)
                if not translated_text or _is_kugou_translation_credit(translated_text):
                    continue
                translation_parts.append(f"[{format_lrc_timestamp(line_starts[index])}]{translated_text}")
    return _sanitize_lrc_text("\n".join(translation_parts))


def _flatten_kugou_language_row(row: object) -> str:
    if isinstance(row, list):
        text = "".join(str(part or "") for part in row)
    else:
        text = str(row or "")
    return re.sub(r"\s+", " ", text).strip()


def _is_kugou_translation_credit(text: str) -> bool:
    normalized = _normalize_text(text)
    return any(
        marker in normalized
        for marker in (
            "以下歌词翻译由",
            "歌词翻译由",
            "文曲大模型提供",
        )
    )


def _convert_yrc_text(text: str) -> tuple[str, str, str]:
    line_parts: list[str] = []
    verbatim_parts: list[str] = []

    for raw_line in text.splitlines():
        line = raw_line.strip()
        match = _LINE_DURATION_PATTERN.match(line)
        if not match:
            continue
        line_start = int(match.group(1))
        line_content = match.group(3)
        words = list(_YRC_WORD_PATTERN.finditer(line_content))
        if not words:
            clean_text = re.sub(r"\(\d+,\d+,\d+\)", "", line_content).strip()
            if clean_text:
                line_parts.append(f"[{format_lrc_timestamp(line_start)}]{clean_text}")
            continue

        text_parts: list[str] = []
        pieces: list[tuple[int, str]] = []
        for word_match in words:
            word_text = word_match.group("content")
            if not word_text:
                continue
            word_start = int(word_match.group("start"))
            text_parts.append(word_text)
            pieces.append((word_start, word_text))
        merged_text = "".join(text_parts).strip()
        if merged_text:
            line_parts.append(f"[{format_lrc_timestamp(line_start)}]{merged_text}")
            verbatim_parts.append(_render_verbatim_pieces(pieces))

    line_lyrics = _sanitize_lrc_text("\n".join(line_parts))
    verbatim_lyrics = _sanitize_lrc_text("\n".join([part for part in verbatim_parts if part]))
    plain_lyrics = _strip_lrc_timestamps(line_lyrics) or _strip_lrc_timestamps(verbatim_lyrics)
    return line_lyrics, verbatim_lyrics, plain_lyrics


# 用于从拖入的歌词文件提取检索关键词。
# 优先从 LRC 头部的 ``[ti:...]`` / ``[ar:...]`` 标签读取；缺失则回落到文件名（去后缀）。
_LRC_TI_PATTERN = re.compile(r"^\[ti:\s*(.+?)\s*\]\s*$", re.IGNORECASE)
_LRC_AR_PATTERN = re.compile(r"^\[ar:\s*(.+?)\s*\]\s*$", re.IGNORECASE)


def extract_lyrics_query_from_file(path) -> str:
    """从用户拖入的歌词文件里提取一个适合直接放进搜索框的关键词。

    策略：
    1. 若文件可按文本读取且头部含 LRC ``[ti:]`` 标签，返回 ``"title artist"``
       （``[ar:]`` 缺失时只返回 title）。``[ti:]`` 优先于文件名是因为很多用户
       的下载文件名是 ``track01.lrc`` 这种无意义命名，而 LRC 内部标签才是歌名。
    2. 否则返回文件名 stem（去后缀）。

    任何异常（编码失败、IO 错误等）都吞掉，最终至少返回 stem 兜底。
    """
    from pathlib import Path as _Path
    p = _Path(path)
    stem = p.stem.strip() or p.name

    try:
        # 大多数 LRC 标签都在前 20 行内；读全文件没必要。读不到也无所谓——
        # stem 兜底已经足够。utf-8-sig 兼容 BOM；errors=replace 不抛。
        text = p.read_text(encoding="utf-8-sig", errors="replace")
    except Exception:
        return stem

    title = ""
    artist = ""
    for line in text.splitlines()[:40]:
        line = line.strip()
        if not line:
            continue
        if not title:
            m = _LRC_TI_PATTERN.match(line)
            if m:
                title = m.group(1).strip()
                if title and artist:
                    break
                continue
        if not artist:
            m = _LRC_AR_PATTERN.match(line)
            if m:
                artist = m.group(1).strip()
                if title and artist:
                    break

    if title and artist:
        return f"{title} {artist}".strip()
    if title:
        return title
    return stem

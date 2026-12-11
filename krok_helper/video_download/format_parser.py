from __future__ import annotations

import re
from dataclasses import replace
from typing import Any
from urllib.parse import unquote, urlsplit

from krok_helper.messages import SourceMessage

from .download_task import AudioTrackOption, FormatOption


QUALITY_LABEL_PATTERN = re.compile(r"(\d{3,4})p(?:\d{2})?", flags=re.IGNORECASE)
FPS_LABEL_PATTERN = re.compile(r"(\d{2,3})帧")
# YouTube 纯音频的 format_note 形如「English (US) original (default), medium, DRC」：
# 逗号后的码率档与 DRC 不属于音轨本身，分组时去掉。
AUDIO_NOTE_QUALITY_TOKENS = frozenset({"ultralow", "low", "medium", "high", "drc"})


def apply_audio_track(option: FormatOption, track: AudioTrackOption | None) -> FormatOption:
    """把需要合并音频的格式换成指定音轨；自带音频的格式原样返回。"""
    if (
        track is None
        or not option.requires_merge
        or not option.video_format_id
        or not track.format_id
        or option.audio_track_id == track.track_id
    ):
        return option
    filesize = option.video_filesize + track.filesize if option.video_filesize and track.filesize else None
    return replace(
        option,
        download_format=f"{option.video_format_id}+{track.format_id}",
        filesize=filesize,
        filesize_is_estimate=bool(
            filesize and (option.video_filesize_is_estimate or track.filesize_is_estimate)
        ),
        audio_codec=FormatParser._normalize_codec(track.audio_codec),
        audio_track_id=track.track_id,
    )


def format_bytes(size: int | None, *, estimated: bool = False) -> str:
    if size is None or size <= 0:
        return "-"

    units = ["B", "KB", "MB", "GB", "TB"]
    value = float(size)
    for unit in units:
        if value < 1024 or unit == units[-1]:
            if unit == "B":
                return f"{'约 ' if estimated else ''}{int(value)} {unit}"
            return f"{'约 ' if estimated else ''}{value:.1f} {unit}"
        value /= 1024
    return "-"


class FormatParser:
    def parse_formats(
        self,
        raw_formats: list[dict[str, Any]] | None,
        *,
        preferred_audio_ext: str = "",
        duration: float | None = None,
    ) -> list[FormatOption]:
        formats = list(raw_formats or [])
        if not formats:
            return []

        audio_tracks = self._audio_track_candidates(formats, preferred_ext=preferred_audio_ext, duration=duration)
        default_track, best_audio = audio_tracks[0] if audio_tracks else (None, None)
        candidates: dict[str, tuple[tuple[float, float, int], FormatOption]] = {}

        for item in formats:
            # Older Bilibili progressive MP4 formats may omit both codec fields.
            # A missing codec is unknown, not an explicit audio-only stream.
            vcodec = str(item.get("vcodec") or "")
            if vcodec == "none":
                continue

            height = int(item.get("height") or 0)
            width = int(item.get("width") or 0)
            if height <= 0 and width <= 0:
                # Some extractors provide a resolution label without numeric
                # dimensions. Keep those video formats selectable too.
                for key in ("resolution", "quality_label", "format_note", "format"):
                    label = str(item.get(key) or "")
                    quality = QUALITY_LABEL_PATTERN.search(label)
                    dimensions = re.search(r"(?<!\d)(\d{3,5})[xX×](\d{3,5})(?!\d)", label)
                    if quality:
                        height = int(quality.group(1))
                        break
                    if dimensions:
                        width, height = map(int, dimensions.groups())
                        break
            if height <= 0 and width <= 0:
                continue

            resolution = self._build_resolution_label(item, width, height)
            acodec = str(item.get("acodec") or "")
            ext = str(item.get("ext") or "").lower()
            format_id = str(item.get("format_id") or "")
            if not format_id:
                continue

            # 真实体积用于排序，估算体积只用于显示：不能让「估出来的数」把无体积的
            # HLS 变体重新顶回各档清晰度的代表位。
            video_size = self._coalesce_size(item)
            filesize = video_size or self._estimate_size(item, duration)
            filesize_is_estimate = not self._has_exact_size(item)
            video_only_size = filesize
            video_only_size_is_estimate = filesize_is_estimate
            requires_merge = acodec == "none" and best_audio is not None
            if requires_merge:
                audio_id = str(best_audio.get("format_id") or "")
                if not audio_id:
                    continue
                download_format = f"{format_id}+{audio_id}"
                # 两轨都能确定或估算体积时才相加，避免把单轨体积当成总大小。
                audio_size = self._coalesce_size(best_audio) or self._estimate_size(best_audio, duration)
                filesize = filesize + audio_size if filesize and audio_size else None
                filesize_is_estimate = filesize_is_estimate or not self._has_exact_size(best_audio)
                audio_codec = str(best_audio.get("acodec") or "unknown")
                format_label = f"{ext.upper() or '视频'} + 音频"
            else:
                download_format = format_id
                audio_codec = acodec
                format_label = ext.upper() or "默认"

            fps = self._coalesce_fps(item)
            note = self._clean_note(str(item.get("format_note") or ""))
            option = FormatOption(
                option_id=f"{format_id}:{resolution}",
                download_format=download_format,
                format_label=format_label,
                resolution=resolution,
                video_codec=self._normalize_codec(vcodec),
                audio_codec=self._normalize_codec(audio_codec),
                filesize=filesize,
                ext=ext,
                note=note,
                height=height,
                width=width,
                requires_merge=requires_merge,
                filesize_is_estimate=bool(filesize and filesize_is_estimate),
                video_format_id=format_id if requires_merge else "",
                video_filesize=video_only_size if requires_merge else None,
                video_filesize_is_estimate=bool(requires_merge and video_only_size_is_estimate),
                audio_track_id=default_track.track_id if requires_merge and default_track else "",
            )

            # 同一档清晰度里选谁当代表：**能报出体积的优先**。
            # YouTube 从 2026-08 起在格式表里混进了 HLS（``m3u8_native``）变体，
            # 它们的 ``tbr`` 普遍比同画质的 DASH 条目高（1080p: 4684 vs 1859），
            # 却完全没有 filesize/filesize_approx。只按 tbr 排的话每档都会被这些
            # 无体积条目占据，界面上全部清晰度都显示不出真实大小。
            score = (
                1 if video_size else 0,
                float(item.get("tbr") or item.get("vbr") or 0),
                fps,
                filesize or 0,
            )
            variant_key = self._build_variant_key(item, resolution, note, fps)
            current = candidates.get(variant_key)
            if current is None or score >= current[0]:
                candidates[variant_key] = (score, option)

        ordered = sorted(
            (entry[1] for entry in candidates.values()),
            key=lambda option: (
                self._resolution_rank(option),
                self._resolution_fps_rank(option),
                self._note_priority(option.note),
                option.filesize or 0,
            ),
            reverse=True,
        )
        if not ordered:
            return []

        recommended = self.build_recommended_option(ordered)
        result = [recommended]
        for option in ordered:
            if option.resolution == recommended.resolution and option.download_format == recommended.download_format:
                continue
            result.append(option)
        return result

    def build_recommended_option(self, options: list[FormatOption]) -> FormatOption:
        if not options:
            raise ValueError("formats cannot be empty")

        best = options[0]
        return replace(
            best,
            option_id=f"recommended:{best.option_id}",
            format_label="最佳质量",
            is_recommended=True,
        )

    def parse_audio_tracks(
        self,
        raw_formats: list[dict[str, Any]] | None,
        *,
        preferred_audio_ext: str = "",
        duration: float | None = None,
    ) -> list[AudioTrackOption]:
        """按语言/音轨名分组纯音频格式；第一条为默认（原声）音轨。"""
        return [
            track
            for track, _item in self._audio_track_candidates(
                list(raw_formats or []), preferred_ext=preferred_audio_ext, duration=duration
            )
        ]

    def _audio_track_candidates(
        self,
        formats: list[dict[str, Any]],
        *,
        preferred_ext: str = "",
        duration: float | None = None,
    ) -> list[tuple[AudioTrackOption, dict[str, Any]]]:
        groups: dict[str, list[dict[str, Any]]] = {}
        labels: dict[str, tuple[str, str]] = {}
        for item in formats:
            if str(item.get("vcodec") or "none") != "none" or str(item.get("acodec") or "none") == "none":
                continue
            language = str(item.get("language") or "").strip()
            label = self._audio_track_label(str(item.get("format_note") or "")) if language else ""
            key = f"{language}|{label}" if language else ""
            groups.setdefault(key, []).append(item)
            labels.setdefault(key, (language, label))
        if not groups:
            return []
        if "" in groups and len(groups) > 1:
            # 未标语言的条目不是另一条配音，并入默认音轨，避免凭空多出一个选项。
            orphans = groups.pop("")
            labels.pop("")
        else:
            orphans = []

        def preference(key: str) -> tuple[float, int]:
            values = [
                item.get("language_preference")
                for item in groups[key]
                if isinstance(item.get("language_preference"), (int, float))
            ]
            label = labels[key][1].lower()
            return (max(values) if values else -1.0, 1 if "default" in label or "original" in label else 0)

        keys = list(groups)
        default_key = max(keys, key=lambda key: (preference(key), -keys.index(key)))
        groups[default_key].extend(orphans)

        result: list[tuple[AudioTrackOption, dict[str, Any]]] = []
        for key in keys:
            best = self._pick_best_audio(groups[key], preferred_ext=preferred_ext)
            if best is None:
                continue
            language, label = labels[key]
            name = re.sub(r"\s*\(default\)|\s+original\b", "", label, flags=re.IGNORECASE).strip()
            size = self._coalesce_size(best) or self._estimate_size(best, duration)
            result.append((
                AudioTrackOption(
                    track_id=key or "default",
                    format_id=str(best.get("format_id") or ""),
                    name=name or language,
                    language=language,
                    is_original="original" in label.lower(),
                    is_default=key == default_key,
                    audio_codec=str(best.get("acodec") or ""),
                    filesize=size,
                    filesize_is_estimate=bool(size and not self._has_exact_size(best)),
                ),
                best,
            ))
        result.sort(key=lambda entry: (not entry[0].is_default, entry[0].name.casefold(), entry[0].language))
        return result

    @staticmethod
    def _audio_track_label(note: str) -> str:
        parts = [part.strip() for part in note.split(",")]
        return ", ".join(part for part in parts if part and part.lower() not in AUDIO_NOTE_QUALITY_TOKENS)

    def _pick_best_audio(self, formats: list[dict[str, Any]], *, preferred_ext: str = "") -> dict[str, Any] | None:
        audio_only = [
            item
            for item in formats
            if str(item.get("vcodec") or "none") == "none" and str(item.get("acodec") or "none") != "none"
        ]
        if not audio_only:
            return None
        preferred_ext = preferred_ext.lower().strip()
        if preferred_ext:
            preferred_audio = [item for item in audio_only if str(item.get("ext") or "").lower() == preferred_ext]
            if preferred_audio:
                audio_only = preferred_audio
        return max(
            audio_only,
            key=lambda item: (
                # DRC（动态范围压缩）与原始音频码率相同，同档时要原始的那条。
                not self._is_drc_audio(item),
                float(item.get("abr") or 0),
                float(item.get("tbr") or 0),
                self._coalesce_size(item) or 0,
            ),
        )

    @staticmethod
    def _is_drc_audio(item: dict[str, Any]) -> bool:
        if str(item.get("format_id") or "").lower().endswith("-drc"):
            return True
        return any(part.strip().lower() == "drc" for part in str(item.get("format_note") or "").split(","))

    def _build_resolution_label(self, item: dict[str, Any], width: int, height: int) -> str:
        base_label = self._extract_quality_label(item)
        if not base_label:
            if width > 0 and height > 0:
                base_label = f"{min(width, height)}p"
            elif height > 0:
                base_label = f"{height}p"
            elif width > 0:
                base_label = f"{width}px"
            else:
                base_label = SourceMessage("未知")

        suffixes: list[str] = []
        fps = self._coalesce_fps(item)
        if fps >= 49 and "60" not in base_label and "50" not in base_label:
            suffixes.append(SourceMessage("{fps}帧", fps=int(round(fps))))

        note = self._clean_note(str(item.get("format_note") or ""))
        if note and not self._note_redundant(note, base_label):
            suffixes.append(note)

        dynamic_range = str(item.get("dynamic_range") or "").strip().upper()
        if dynamic_range and dynamic_range != "SDR" and dynamic_range not in suffixes:
            suffixes.append(dynamic_range)

        return SourceMessage.join_parts("{left} {right}", [base_label, *suffixes])

    def _extract_quality_label(self, item: dict[str, Any]) -> str:
        quality_label = str(item.get("quality_label") or "").strip()
        if quality_label:
            return quality_label

        for text in (
            str(item.get("format_note") or "").strip(),
            str(item.get("format") or "").strip(),
            str(item.get("resolution") or "").strip(),
        ):
            match = QUALITY_LABEL_PATTERN.search(text)
            if match:
                return f"{match.group(1)}p"

        width = int(item.get("width") or 0)
        height = int(item.get("height") or 0)
        if width > 0 and height > 0:
            return f"{min(width, height)}p"
        return ""

    def _build_variant_key(self, item: dict[str, Any], resolution: str, note: str, fps: float) -> str:
        dynamic_range = str(item.get("dynamic_range") or "").strip().upper()
        parts = [resolution]
        if fps >= 49 and "帧" not in resolution:
            parts.append(f"{int(round(fps))}fps")
        if note and not self._note_redundant(note, resolution):
            parts.append(note.lower())
        if dynamic_range and dynamic_range != "SDR":
            parts.append(dynamic_range)
        return "|".join(parts)

    def _note_redundant(self, note: str, resolution: str) -> bool:
        note_lower = note.lower().strip()
        resolution_lower = resolution.lower().strip()
        if not note_lower:
            return True
        if note_lower in resolution_lower or resolution_lower in note_lower:
            return True
        simplified_note = re.sub(r"[\s_/-]+", "", note_lower)
        simplified_resolution = re.sub(r"[\s_/-]+", "", resolution_lower)
        return simplified_note == simplified_resolution

    def _clean_note(self, note: str) -> str:
        if not note:
            return ""
        cleaned = note.strip()
        cleaned = QUALITY_LABEL_PATTERN.sub("", cleaned)
        cleaned = re.sub(r"\bDASH\b", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\bvideo only\b", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\baudio only\b", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\bHLS\b", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s+", " ", cleaned).strip(" -_/")
        return cleaned

    def _coalesce_fps(self, item: dict[str, Any]) -> float:
        value = item.get("fps")
        if isinstance(value, (int, float)) and value > 0:
            return float(value)
        return 0.0

    def _resolution_rank(self, option: FormatOption) -> int:
        match = QUALITY_LABEL_PATTERN.search(option.resolution)
        if match:
            return int(match.group(1))
        return min(value for value in (option.height, option.width) if value > 0) if (option.height > 0 or option.width > 0) else 0

    def _resolution_fps_rank(self, option: FormatOption) -> int:
        match = FPS_LABEL_PATTERN.search(option.resolution)
        if match:
            return int(match.group(1))
        return 0

    def _note_priority(self, note: str) -> int:
        lower = (note or "").lower()
        score = 0
        for keyword, weight in (
            ("premium", 5),
            ("hdr", 4),
            ("dolby", 4),
            ("高码率", 3),
            ("高帧率", 3),
            ("会员", 2),
        ):
            if keyword in lower:
                score += weight
        return score

    @staticmethod
    def _normalize_codec(codec: str) -> str:
        if not codec or codec == "none":
            return "-"
        return codec.split(".")[0]

    def _coalesce_size(self, item: dict[str, Any]) -> int | None:
        for key in ("filesize", "filesize_approx"):
            value = item.get(key)
            if isinstance(value, (int, float)) and value > 0:
                return int(value)
        return None

    def _has_exact_size(self, item: dict[str, Any]) -> bool:
        value = item.get("filesize")
        return isinstance(value, (int, float)) and value > 0

    def _youtube_hls_source_size(self, item: dict[str, Any]) -> int | None:
        """YouTube HLS URL 中的源轨 clen；重新封装会有少量开销差异。"""
        try:
            url = urlsplit(str(item.get("url") or ""))
        except ValueError:
            return None
        host = (url.hostname or "").lower()
        if host != "googlevideo.com" and not host.endswith(".googlevideo.com"):
            return None
        parts = url.path.split("/")
        keys = []
        if str(item.get("vcodec") or "none") != "none":
            keys.append("sgovp")
        if str(item.get("acodec") or "none") != "none":
            keys.append("sgoap")
        if not keys:
            return None
        total = 0
        for key in keys:
            try:
                metadata = unquote(parts[parts.index(key) + 1])
            except (ValueError, IndexError):
                return None
            match = re.search(r"(?:^|;)clen=([0-9]{1,20})(?:;|$)", metadata)
            if not match or int(match.group(1)) <= 0:
                return None
            total += int(match.group(1))
        return total

    def _estimate_size(self, item: dict[str, Any], duration: float | None) -> int | None:
        """优先读取 HLS 源轨长度；普通格式可按码率 × 时长估体积。"""

        if str(item.get("protocol") or "").startswith("m3u8"):
            # HLS tbr 可能来自 BANDWIDTH（峰值且可能含外置音频），不能当
            # 平均视频码率。取不到源轨长度就保持未知，不再制造成倍虚高的值。
            return self._youtube_hls_source_size(item)

        if not duration or duration <= 0:
            return None
        tbr = item.get("tbr") or item.get("vbr")
        if not isinstance(tbr, (int, float)) or tbr <= 0:
            return None
        return int(float(tbr) * 1000 / 8 * float(duration))

# -*- coding: utf-8 -*-
# SI-HYX — Copyright (C) 2026 GoldensFire; GNU GPL v3 or later.
# See LICENSE and the public module for attribution and API.
"""PgsExtractor. Public namespace: edit_tab_workers."""
import edit_tab_workers as _api
import pgs_subtitles
from si_hyx_parts.edit_tab_workers.subtitle_extractor import (
    _SubCache, _SubExtractBase, _is_large_file, _sub_file_key,
    _sub_window_bounds,
)


_PGS_CACHE = _SubCache(max_items=4)


class PgsExtractor(_SubExtractBase):
    """Копирует дорожку PGS (картиночные субтитры Blu-ray) потоком .sup и
    разбирает её (pgs_subtitles.parse_sup) — в фоне. На больших файлах сначала
    быстро отдаёт окно вокруг плейхеда (partial), затем весь файл (done).
    Эмитит (token, PgsTrack|None). Плееру Qt такие дорожки не отдаются: см.
    pgs_subtitles."""
    done = _api.pyqtSignal(int, object)                   # (token, PgsTrack|None)
    partial = _api.pyqtSignal(int, object, float, float)  # (token, PgsTrack|None, w0, w1)

    def _extract_window(self, w0, w1):
        cmd = [
            _api.FFMPEG, "-nostdin", "-v", "error",
            "-ss", f"{w0:.3f}", "-i", self.src,
            "-to", f"{w1:.3f}",
            "-vn", "-an", "-dn", "-map", f"0:s:{self.sub_index}",
            "-copyts", "-c:s", "copy", "-f", "sup", "-",
        ]
        raw = self._run_ffmpeg(cmd, timeout=45, capture_stdout=True)
        if not raw or self._stopped:
            return None
        track = pgs_subtitles.parse_sup(raw)
        return track if track.has_images() else None

    def run(self):
        track = None
        try:
            cache_key = (None if self.window_only
                         else _sub_file_key(self.src, self.sub_index))
            cached = _PGS_CACHE.get(cache_key)
            if cached is not None:
                if not self._stopped:
                    self.done.emit(self.token, cached)
                return

            if (self.around_s is not None
                    and (self.window_only or _is_large_file(self.src))):
                w0, w1 = _sub_window_bounds(self.around_s)
                win_track = self._extract_window(w0, w1)
                if not self._stopped:
                    self.partial.emit(self.token, win_track, w0, w1)
                if self.window_only or self._stopped:
                    return

            # Копия без перекодирования — только демультиплексирование файла.
            cmd = [_api.FFMPEG, "-nostdin", "-v", "error", "-i", self.src,
                   "-vn", "-an", "-dn", "-map", f"0:s:{self.sub_index}",
                   "-c:s", "copy", "-f", "sup", "-"]
            raw = self._run_ffmpeg(cmd, timeout=300, capture_stdout=True)
            if raw and not self._stopped:
                track = pgs_subtitles.parse_sup(raw)
                if not track.has_images():
                    track = None
                else:
                    _PGS_CACHE.put(cache_key, track)
        except Exception:
            track = None
        if not self._stopped and not self.window_only:
            self.done.emit(self.token, track)


PgsExtractor.__module__ = _api.__name__
_api.PgsExtractor = PgsExtractor

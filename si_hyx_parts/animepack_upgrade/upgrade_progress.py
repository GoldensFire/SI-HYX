# -*- coding: utf-8 -*-
# SI-HYX — Copyright (C) 2026 GoldensFire; GNU GPL v3 or later.
# See LICENSE and the public module for attribution and API.
"""Взвешенный прогресс апгрейда пака. Public namespace: animepack_upgrade."""
from __future__ import annotations
import threading
import animepack_upgrade as _api

# Условные веса этапов (оценка времени в секундах). Точность до секунды не
# нужна — важно соотношение между быстрыми правками XML, сетью, картинками,
# аудио, долгим перекодом видео в AV1 и записью итогового .siq, чтобы полоса
# не упиралась в 99 % задолго до конца работы.
_Q_XML_SEC = 0.002
_Q_TITLES_SEC = 0.4
_POSTER_TAIL_PER_Q = 0.15
_INFO_MIN_SEC = 1.0
_INFO_PER_Q = 0.05
_WRITE_MB_SEC = 0.05
_WRITE_MIN_SEC = 0.5
_HTML_SEC = 0.2
_SCALE = 100


def image_weight(size_bytes: int, jobs: int) -> float:
    size_mb = max(0.0, float(size_bytes)) / (1024.0 * 1024.0)
    return (1.2 + size_mb * 0.4) / max(1, int(jobs))


def audio_weight(size_bytes: int, jobs: int, norm: bool = False) -> float:
    size_mb = max(0.0, float(size_bytes)) / (1024.0 * 1024.0)
    mult = 1.5 if norm else 1.0
    return (1.5 + size_mb * 0.35) * mult / max(1, int(jobs))


def video_weight(size_bytes: int, preset: int = 13) -> float:
    size_mb = max(0.0, float(size_bytes)) / (1024.0 * 1024.0)
    preset = max(0, min(13, int(preset)))
    mult = 1.0 + max(0, 12 - preset) * 0.25
    return (8.0 + size_mb * 2.5) * mult


def write_weight(archive_bytes: int) -> float:
    size_mb = max(0.0, float(archive_bytes)) / (1024.0 * 1024.0)
    return max(_WRITE_MIN_SEC, size_mb * _WRITE_MB_SEC)


class UpgradeProgress:
    """Переводит разнородные этапы апгрейда в монотонный взвешенный прогресс
    для колбэка ``progress(done: int, total: int, msg: str)``."""

    def __init__(self, callback, *, questions: int, s,
                 heavy_images: list, heavy_audio: list, heavy_video: list,
                 archive_bytes: int = 0):
        self._cb = callback
        self._lock = threading.Lock()
        self.q_step = _Q_TITLES_SEC if s.add_titles else _Q_XML_SEC
        self.q_total = max(0.0, float(questions) * self.q_step)
        self.info_total = (
            max(_INFO_MIN_SEC, float(questions) * _INFO_PER_Q)
            if (s.add_titles and getattr(s, "generator_answers", False))
            else 0.0
        )
        self.posters_total = (
            float(questions) * _POSTER_TAIL_PER_Q
            if (s.add_titles and s.add_poster)
            else 0.0
        )
        img_jobs = _api.media_jobs(_api.IMAGE_JOBS)
        aud_jobs = _api.media_jobs(_api.AUDIO_JOBS)
        self.img_weights = [image_weight(sz, img_jobs) for _n, sz in heavy_images]
        self.aud_weights = [audio_weight(sz, aud_jobs, bool(s.audio_norm))
                            for _n, sz in heavy_audio]
        self.vid_weights = [video_weight(sz, s.video_preset)
                            for _n, sz in heavy_video]
        self.html_total = _HTML_SEC if getattr(s, "mask_html", False) else 0.0
        self.write_total = write_weight(archive_bytes)

        self.total_weight = max(
            0.01,
            self.q_total + self.info_total + self.posters_total
            + sum(self.img_weights) + sum(self.aud_weights)
            + sum(self.vid_weights) + self.html_total + self.write_total,
        )
        self._total_int = max(2, int(round(self.total_weight * _SCALE)))
        self._done = 0.0
        self._last = 0

    def _emit_locked(self, current: float, msg: str, allow_full: bool = False) -> None:
        raw = int(round(max(0.0, min(self.total_weight, current)) * _SCALE))
        if not allow_full:
            raw = min(self._total_int - 1, raw)
        if raw < self._last:
            raw = self._last
        self._last = raw
        self._cb(raw, self._total_int, msg)

    def advance(self, weight: float, msg: str) -> None:
        with self._lock:
            self._done = min(self.total_weight, self._done + max(0.0, float(weight)))
            self._emit_locked(self._done, msg)

    def sub(self, active_weight: float, msg: str) -> None:
        """Промежуточный прогресс внутри текущего шага (без изменения базы)."""
        with self._lock:
            self._emit_locked(self._done + max(0.0, float(active_weight)), msg)

    def jump_to(self, target_done: float, msg: str = "") -> None:
        """Подтягивает базу к границе этапа (если этап оказался быстрее оценки)."""
        with self._lock:
            if target_done > self._done:
                self._done = min(self.total_weight, float(target_done))
            if msg:
                self._emit_locked(self._done, msg)

    @property
    def done_weight(self) -> float:
        with self._lock:
            return self._done


UpgradeProgress.__module__ = _api.__name__
_api.UpgradeProgress = UpgradeProgress

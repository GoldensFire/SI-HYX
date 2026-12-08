# -*- coding: utf-8 -*-
#
# SI-HYX — медиа-загрузчик и перекодировщик.
# Copyright (C) 2026 GoldensFire
#
# Свободное ПО: GNU GPL v3 (или новее). БЕЗ ВСЯКИХ ГАРАНТИЙ. См. LICENSE.
#
# avif_fit.py — кодирование картинки в AVIF под лимит размера (libaom-av1).
# Здесь НЕТ Qt: модуль общий для вкладки «Обработка» (workers.ProcessWorker,
# оттуда логика и переехала) и генератора аниме-паков (animepack.py), чтобы
# флаги кодера и стратегия подбора CQ не разъезжались между ними.
from __future__ import annotations

import io
import math
import os
import re
import subprocess
import time
import uuid
from dataclasses import dataclass
from typing import Callable, Optional

try:
    from config import CREATE_NO_WINDOW, FFMPEG, FFPROBE, TEMP_DIR
except Exception:  # pragma: no cover — модуль должен жить и без приложения
    import tempfile
    FFMPEG, FFPROBE, CREATE_NO_WINDOW, TEMP_DIR = (
        "ffmpeg", "ffprobe", 0, tempfile.gettempdir())

# Диапазон CQ у libaom: 0 — максимальное качество (quasi-lossless, резкий скачок
# размера и времени), 1..63 — рабочий гладкий диапазон подбора.
CQ_BEST, CQ_WORST = 0, 63
CQ_SEARCH_MIN = 1
# Цель поиска берётся чуть НИЖЕ лимита: на гладкой кривой интерполяция к самому
# лимиту почти всегда промахивается вверх, и проход теряется впустую.
_TARGET_BIAS = 0.9
# Эмпирический сдвиг size(speed) / size(cpu-used=6) у libaom-av1 (allintra, tune=iq):
# медленный энкод сжимает на 5-15% компактнее быстрого; чуть консервативнее медианы,
# чтобы в ~90% случаев укладываться с одного финального прохода на выбранной скорости.
_PRIOR_SPEED_SHIFT = {0: 0.93, 1: 0.93, 2: 0.94, 3: 0.95, 4: 0.96, 5: 0.98}


def alpha_crf_for(crf_val: int, relaxed: bool = False) -> int:
    """CRF для альфа-канала при заданном CRF цвета.

    При жёстком сжатии цвета (CRF 50-63) одинаковый CRF на альфе даёт рваные
    ступенчатые края прозрачности, тогда как удержание альфы на 30-32 стоит
    всего ~1-2 КБ. При crf <= 25 оба потока равны; relaxed=True снимает
    защиту альфы в крайнем случае (CRF=63 перед даунскейлом)."""
    crf = max(CQ_BEST, min(CQ_WORST, int(crf_val)))
    if relaxed:
        return crf
    return min(crf, max(25, min(32, int(round(crf * 0.6)))))


def avif_pix_fmt(has_alpha: bool, chroma: str = "420") -> str:
    """pix_fmt для AVIF по выбранной цветовой субдискретизации. Всегда 10 бит:
    у AV1 это дешевле по битрейту и убирает бандинг на градиентах."""
    if has_alpha:
        return "yuva420p10le"
    return {"444": "yuv444p10le", "422": "yuv422p10le"}.get(str(chroma), "yuv420p10le")


# Ограничения AV1 на тайл: ширина не больше 4096 px, площадь не больше
# 4096×2304 (MAX_TILE_WIDTH / MAX_TILE_AREA). Тайлы режутся по суперблокам 64 px.
_MAX_TILE_W = 4096
_MAX_TILE_AREA = 4096 * 2304
_SB = 64


def aom_tile_log2(width: int, height: int, threads: int = 0) -> tuple[int, int]:
    """log2 числа колонок и строк тайлов для картинки width×height и threads.

    Адаптивный минимум по итоговому размеру кадра и числу потоков:
      - ≤ 500 000 px (≈700×700) или threads == 1 → (0, 0) (1 тайл: лучший битрейт);
      - threads == 2 → (1, 0) при ширине ≥ 512, иначе (0, 0);
      - threads == 0 (авто) или threads >= 3 при > 500 000 px → (1, 1) (4 тайла).
    Сверх этого колонки и строки добавляются, пока каждый тайл не уложится в
    ограничения стандарта AV1 (ширина ≤ 4096 px, площадь ≤ 4096×2304)."""
    w, h = int(width or 0), int(height or 0)
    thr = int(threads or 0)
    if w <= 0 or h <= 0:
        if thr == 1:
            return 0, 0
        if thr == 2:
            return 1, 0
        return 1, 1
    if w * h <= 500_000 or thr == 1:
        cols_log2, rows_log2 = 0, 0
    elif thr == 2:
        cols_log2, rows_log2 = (1, 0) if w >= 512 else (0, 0)
    else:
        cols_log2, rows_log2 = 1, 1
    sb_cols, sb_rows = -(-w // _SB), -(-h // _SB)

    def _tile_px(sb_count, log2):
        return -(-sb_count // (1 << log2)) * _SB

    while cols_log2 < 6 and _tile_px(sb_cols, cols_log2) > _MAX_TILE_W:
        cols_log2 += 1
    while (rows_log2 < 6 and _tile_px(sb_cols, cols_log2)
           * _tile_px(sb_rows, rows_log2) > _MAX_TILE_AREA):
        rows_log2 += 1
    return cols_log2, rows_log2


_SRGB_SETPARAMS = (
    "setparams=color_primaries=bt709:color_trc=iec61966-2-1"
    ":colorspace=bt709:range=full"
)
_NON_SRGB_PRIMARIES = frozenset({
    "bt2020", "smpte432", "smpte431", "bt470m", "film",
})
_NON_SRGB_TRANSFERS = frozenset({
    "smpte2084", "arib-std-b67", "linear", "log", "log_sqrt", "smpte428",
})
_HDR_CHECK_EXTS = frozenset({".avif", ".heic", ".heif", ".hif", ".jxl"})


def is_sdr_srgb_source(path: str) -> bool:
    """True, если вход можно безопасно тегировать как sRGB / BT.709 full-range.

    Обычные SDR-картинки (PNG/JPG/WebP/BMP/TIFF после icc_to_srgb_pil) всегда
    возвращают True без запуска ffprobe. Для контейнеров, которые умеют нести
    HDR/wide-gamut без ICC (AVIF/HEIC/JXL), сверяем color_primaries и
    color_transfer через ffprobe, чтобы не перебить HDR (BT.2020/PQ/HLG) на sRGB."""
    ext = os.path.splitext(str(path or ""))[1].lower()
    if ext not in _HDR_CHECK_EXTS:
        return True
    try:
        kw = {"creationflags": CREATE_NO_WINDOW} if os.name == "nt" else {}
        r = subprocess.run(
            [FFPROBE, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=color_primaries,color_transfer",
             "-of", "default=noprint_wrappers=1", path],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=10, **kw)
        if r.returncode != 0:
            return True
        vals = {}
        for line in (r.stdout or "").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip().lower()
        if vals.get("color_primaries") in _NON_SRGB_PRIMARIES:
            return False
        if vals.get("color_transfer") in _NON_SRGB_TRANSFERS:
            return False
    except Exception:
        return True
    return True


def _apply_srgb_scale(scale_vf: Optional[str], *,
                      color_converted: bool = False) -> str:
    """Строит цепочку фильтров для перевода кадра в BT.709 full-range sRGB.

    Если вход уже в BT.709 full-range (напр. пре-масштабированный .y4m, у
    которого заголовок не хранит color_space=bt709), НЕ запускает повторную
    конвертацию матрицы: сначала помечает вход как bt709/full, затем (если есть)
    масштабирует и выставляет полные теги sRGB."""
    if color_converted:
        if scale_vf:
            return f"setparams=colorspace=bt709:range=full,{scale_vf},{_SRGB_SETPARAMS}"
        return _SRGB_SETPARAMS
    if scale_vf:
        if scale_vf.startswith("scale=") and "," not in scale_vf:
            return f"{scale_vf}:out_color_matrix=bt709:out_range=full,{_SRGB_SETPARAMS}"
        return f"{scale_vf},scale=out_color_matrix=bt709:out_range=full,{_SRGB_SETPARAMS}"
    return f"scale=out_color_matrix=bt709:out_range=full,{_SRGB_SETPARAMS}"


def avif_encode_cmd(src, tmp_out, crf_val, scale_vf, has_alpha, pix_fmt, aspd,
                    size=None, threads: int = 0,
                    alpha_crf: Optional[int] = None,
                    tag_srgb: bool = True,
                    color_converted: bool = False):
    """Команда ffmpeg для одного кодирования картинки в AVIF (libaom-av1).

    size — (ширина, высота) итогового кадра (после ресайза); без него размер
    читается из src. По нему и числу потоков выбирается число тайлов
    (aom_tile_log2).
    alpha_crf — отдельный CRF для альфа-канала при has_alpha=True; по умолчанию
    подбирается через alpha_crf_for(crf_val) (не хуже 32 на жёстких лимитах).
    tag_srgb — явно кодировать и тегировать цвет как BT.709 / sRGB full-range
    (color_primaries=bt709, color_trc=iec61966-2-1, colorspace=bt709, range=pc).
    color_converted — True, если src уже переведён в BT.709 full-range (напр.
    временный .y4m) и повторный scale матрицы не нужен.

    tune=iq («Image Quality») — режим тюнинга libaom именно под неподвижные
    изображения; передаётся через -aom-params, т.к. ffmpeg-обёртка -tune
    знает только psnr/ssim. Проверено: -aom-params валидирует ключи по-
    настоящему (bogus-значение роняет открытие энкодера), так что принятый
    tune=iq — реально применяемый режим, не тихая заглушка.

    has_alpha=True: цвет (yuva420p10le) и извлечённая альфа (gray10le) идут
    двумя av1-потоками, avif-муксер сшивает их в файл с прозрачностью.
    ВАЖНО: split ДО scale — если масштабировать перед split, ffmpeg при
    согласовании форматов роняет альфу (alphaextract «could not choose
    format»). Поэтому делим из yuva420p10le, затем масштабируем каждую
    ветку отдельно (цвет и альфа одного размера)."""
    # -usage allintra — режим libaom «только внутрикадровое кодирование», ровно
    # то, чем и является одиночная картинка.
    #
    # Замеры на живых картинках Shikimori (подбор CQ под 150 КБ, ssim/psnr
    # против оригинала):
    #   кадр 1280×720   good@8 0,55 с psnr 52,97 │ allintra@8 0,09 с psnr 52,30
    #   постер 685×975  good@8 1,40 с psnr 45,47 │ allintra@8 0,26 с psnr 44,91
    # То есть при ОДИНАКОВОМ -cpu-used allintra впятеро-вшестеро быстрее и
    # отдаёт за это примерно полдецибела. Но время можно вернуть в качество:
    #   кадр   allintra@4 0,49 с psnr 52,97 — ровно как good@8, и всё равно быстрее
    #   постер allintra@6 0,31 с psnr 45,66 — ЛУЧШЕ good@8 вчетверо быстрее
    # Поэтому режим включён всегда: при равном времени он выигрывает, а при
    # равной скорости разница в полдецибела на 45-53 дБ незаметна глазом.
    #
    # Старые сборки ffmpeg этого значения не знают — тогда _run повторит команду
    # без него (см. _ALLINTRA), а «Обработка» делает то же в ProcessWorker.
    sw, sh = size if size else _dimensions(src)
    tile_cols, tile_rows = aom_tile_log2(sw, sh, threads=threads)
    aom_common = ["-usage", "allintra",
                  "-cpu-used", str(max(0, min(8, aspd))),
                  "-aom-params", "tune=iq",
                  "-tile-columns", str(tile_cols), "-tile-rows", str(tile_rows),
                  "-row-mt", "1"]
    thr = str(max(0, int(threads or 0)))
    if has_alpha:
        if tag_srgb:
            c_chain = _apply_srgb_scale(scale_vf, color_converted=color_converted)
            a_chain = (f"alphaextract,{scale_vf},setparams=range=full"
                       if scale_vf else "alphaextract,setparams=range=full")
            fc = (f"[0:v]format=yuva420p10le,split[c][a];"
                  f"[c]{c_chain}[main];[a]{a_chain}[alf]")
            color_args = [
                "-color_primaries:v:0", "bt709",
                "-color_trc:v:0", "iec61966-2-1",
                "-colorspace:v:0", "bt709",
                "-color_range:v:0", "pc",
                "-color_range:v:1", "pc",
            ]
        else:
            if scale_vf:
                fc = (f"[0:v]format=yuva420p10le,split[c][a];"
                      f"[c]{scale_vf}[main];[a]alphaextract,{scale_vf}[alf]")
            else:
                fc = "[0:v]format=yuva420p10le,split[main][a];[a]alphaextract[alf]"
            color_args = []
        eff_alpha_crf = (alpha_crf_for(crf_val) if alpha_crf is None
                         else max(CQ_BEST, min(CQ_WORST, int(alpha_crf))))
        return [FFMPEG, "-y", "-i", src, "-filter_complex", fc,
                "-map", "[main]", "-map", "[alf]", "-map_metadata", "-1",
                "-c:v", "libaom-av1",
                "-crf:v:0", str(crf_val), "-crf:v:1", str(eff_alpha_crf),
                "-b:v", "0"] + aom_common + color_args + \
               ["-still-picture", "1", "-threads", thr, tmp_out]
    cmd = [FFMPEG, "-y", "-i", src]
    if tag_srgb:
        cmd += ["-vf", _apply_srgb_scale(scale_vf, color_converted=color_converted)]
        color_args = [
            "-color_primaries", "bt709",
            "-color_trc", "iec61966-2-1",
            "-colorspace", "bt709",
            "-color_range", "pc",
        ]
    else:
        if scale_vf:
            cmd += ["-vf", scale_vf]
        color_args = []
    return cmd + ["-frames:v", "1", "-map_metadata", "-1", "-c:v", "libaom-av1",
                  "-crf", str(crf_val), "-b:v", "0"] + aom_common + \
                 ["-still-picture", "1", "-pix_fmt", pix_fmt] + color_args + \
                 ["-threads", thr, tmp_out]


def downscale_side(orig_w, orig_h, baseline_kb, limit_kb) -> int:
    """Макс. сторона для первой попытки даунскейла, когда ни один CQ не влез.

    Оценка от известной точки (размер на CQ=63): считаем, что размер файла
    примерно пропорционален числу пикселей, берём нужную долю площади и
    переводим её в сторону (корень), с запасом 2% вниз. Параметры baseline_kb
    и limit_kb могут быть в любых одинаковых единицах (байты или КиБ)."""
    orig_pixels = orig_w * orig_h
    approx_ratio = float(limit_kb) / float(baseline_kb) if baseline_kb > 0 else 0.5
    approx_ratio = max(0.01, min(1.0, approx_ratio))
    target_pixels = max(1, int(orig_pixels * approx_ratio * 0.98))
    scale_factor = (target_pixels / orig_pixels) ** 0.5
    new_max_side = max(1, int(max(orig_w, orig_h) * scale_factor))
    if new_max_side >= max(orig_w, orig_h):
        new_max_side = max(1, int(max(orig_w, orig_h) * 0.9))
    return new_max_side


def next_probe_cq(bad_cq, bad_size, good_cq, good_size, limit_kb) -> int:
    """Следующий CQ для пробы между «не влезло» (bad) и «влезло» (good).

    log(size) у AV1 примерно линеен по CQ, поэтому вилка сужается не слепым
    делением пополам, а интерполяцией по логарифмам размеров (байты или КиБ)."""
    if bad_size == good_size:
        mid = (bad_cq + good_cq) // 2
    else:
        lt = math.log(max(1.0, float(limit_kb) * _TARGET_BIAS))
        lo, hi = math.log(max(1.0, float(bad_size))), math.log(max(1.0, float(good_size)))
        frac = max(0.0, min(1.0, (lo - lt) / (lo - hi)))
        mid = int(round(bad_cq + frac * (good_cq - bad_cq)))
    lo_cq, hi_cq = min(bad_cq, good_cq), max(bad_cq, good_cq)
    return max(lo_cq + 1, min(hi_cq - 1, mid))


# Кодирование идёт фоном к обычной работе за компьютером, поэтому процессы
# запускаются с низким приоритетом — тот же IDLE_PRIORITY_CLASS, что ставит
# «Обработка» при выборе «Низкий» (ProcessWorker._priority_creationflag).
_LOW_PRIORITY = (getattr(subprocess, "IDLE_PRIORITY_CLASS", 0)
                 if os.name == "nt" else 0)


_ALLINTRA = ["-usage", "allintra"]
# Знает ли местный ffmpeg про allintra: None — ещё не проверяли. Проверка идёт
# по факту первого неудачного кодирования, отдельного пробного запуска нет.
_allintra_ok: Optional[bool] = None


def strip_allintra(cmd) -> list:
    """Та же команда, но без `-usage allintra` — для сборок ffmpeg, которые
    этого значения не знают (значение появилось в libaom 3.2)."""
    for i in range(len(cmd) - 1):
        if cmd[i] == "-usage" and cmd[i + 1] == "allintra":
            return list(cmd[:i]) + list(cmd[i + 2:])
    return list(cmd)


_strip_allintra = strip_allintra          # прежнее внутреннее имя


def _run(cmd, should_stop=None, runner=None) -> bool:
    """Одно кодирование. Если сборка ffmpeg не знает `-usage allintra`, команда
    повторяется без него и дальше он больше не подставляется."""
    global _allintra_ok
    if _allintra_ok is False:
        cmd = _strip_allintra(cmd)
    run = runner if runner is not None else lambda command: _run_once(command, should_stop)
    ok = run(cmd)
    if ok:
        if _allintra_ok is None and _ALLINTRA[0] in cmd:
            _allintra_ok = True
        return True
    if _allintra_ok is None and not (should_stop and should_stop()):
        plain = _strip_allintra(cmd)
        if plain != list(cmd) and run(plain):
            _allintra_ok = False
            return True
    return False


def _run_once(cmd, should_stop=None) -> bool:
    kw = ({"creationflags": CREATE_NO_WINDOW | _LOW_PRIORITY}
          if os.name == "nt" else {})
    if should_stop is None:
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace",
                                  timeout=600, **kw)
        except Exception:
            return False
        return proc.returncode == 0
    # С should_stop процесс ждём короткими шагами и убиваем по первому же
    # сигналу: иначе «Стоп» в генераторе паков ждал бы конца кодирования.
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, **kw)
    except Exception:
        return False
    deadline = time.monotonic() + 600
    while True:
        # Ждём именно wait(timeout=…), а не sleep: он возвращается В МОМЕНТ
        # выхода процесса, тогда как сон досыпал свой шаг до конца. На пачке
        # картинок это заметно — кодирование одной пробы идёт полсекунды, а
        # досыпалось в среднем по 75 мс (замер: 29 проб, 13,8 с против 12,9 с).
        try:
            proc.wait(timeout=0.1)
            return proc.returncode == 0
        except subprocess.TimeoutExpired:
            pass
        if should_stop() or time.monotonic() > deadline:
            try:
                proc.kill()
                proc.wait(timeout=5)
            except Exception:
                pass
            return False


def start_cq_guess(width: int, height: int, limit_kb: float,
                   chroma: str = "420", has_alpha: bool = False) -> int:
    """С какого CQ начинать подбор, чтобы не тратить проход впустую.

    У libaom больше CQ = сильнее сжатие = меньше файл: больше пикселей →
    выше стартовый CQ (+6 за удвоение площади), больше лимит → ниже CQ
    (−15 за удвоение лимита). Для 4:2:2 / 4:4:4 и альфа-канала добавляется
    поправка вверх."""
    pixels = max(1, int(width) * int(height))
    limit = max(1.0, float(limit_kb))
    chroma_delta = (0.0 if has_alpha
                    else {"444": 6.0, "422": 3.0}.get(str(chroma), 0.0))
    alpha_delta = 3.0 if has_alpha else 0.0
    cq = (28.0
          + 6.0 * math.log2(pixels / 921_600.0)
          - 15.0 * math.log2(limit / 150.0)
          + chroma_delta + alpha_delta)
    return int(max(4, min(58, round(cq))))


@dataclass
class AvifFitResult:
    """Итог подбора CQ под лимит размера."""
    tmp_path: Optional[str]
    size_bytes: int
    chosen_cq: Optional[int]
    used_speed: int
    downscaled_dims: Optional[tuple[int, int]] = None
    fast_probes: int = 0
    slow_probes: int = 0
    alpha_relaxed: bool = False
    used_fast_search: bool = False
    downscale_reason: str = ""


def _local_slope(probed: dict[int, int], ref_cq: int,
                 default: float = 18.0) -> float:
    """Локальный наклон dCQ / d(ln size) по двум ближайшим измеренным точкам."""
    pts = sorted(probed.items())
    if len(pts) < 2:
        return default
    pair = None
    for i in range(len(pts) - 1):
        if pts[i][0] <= ref_cq <= pts[i + 1][0]:
            pair = (pts[i], pts[i + 1])
            break
    if pair is None:
        if ref_cq < pts[0][0]:
            pair = (pts[0], pts[1])
        else:
            pair = (pts[-2], pts[-1])
    (c1, b1), (c2, b2) = pair
    if b1 > b2 and c2 > c1:
        return max(5.0, min(38.0, (c2 - c1) / math.log(b1 / b2)))
    (c1, b1), (c2, b2) = pts[0], pts[-1]
    if b1 > b2 and c2 > c1:
        return max(5.0, min(38.0, (c2 - c1) / math.log(b1 / b2)))
    return default


def _split_bracket(probed: dict[int, int], threshold: float):
    """Делит пробы на above (> threshold) и below (<= threshold) и ищет
    тесную упорядоченную вилку (bad_c < good_c)."""
    pts = sorted(probed.items())
    above = [(c, b) for c, b in pts if b > threshold]
    below = [(c, b) for c, b in pts if b <= threshold]
    bracket = None
    if above and below:
        bad_c, bad_b = max(above, key=lambda x: x[0])
        good_after = [(c, b) for c, b in below if c > bad_c]
        if good_after:
            good_c, good_b = min(good_after, key=lambda x: x[0])
            bracket = (bad_c, bad_b, good_c, good_b)
        else:
            good_c, good_b = min(below, key=lambda x: x[0])
            bad_before = [(c, b) for c, b in above if c < good_c]
            if bad_before:
                bad_c, bad_b = max(bad_before, key=lambda x: x[0])
                bracket = (bad_c, bad_b, good_c, good_b)
    return above, below, bracket


def _interpolate_cq(bad_c: int, bad_b: int, good_c: int, good_b: int,
                    target: float) -> float:
    """Логарифмическая интерполяция CQ в вилке (bad_c, good_c) под target байт."""
    if bad_b <= good_b:
        return 0.5 * (bad_c + good_c)
    lt = math.log(max(1.0, float(target)))
    lo = math.log(max(1.0, float(bad_b)))
    hi = math.log(max(1.0, float(good_b)))
    frac = max(0.0, min(1.0, (lo - lt) / (lo - hi)))
    return bad_c + frac * (good_c - bad_c)


def _pick_candidate_cq(probed: dict[int, int], target: float) -> int:
    """Выбирает целочисленный CQ ∈ [1, 63] по накопленной кривой probed."""
    above, below, bracket = _split_bracket(probed, target)
    if bracket is not None:
        bad_c, bad_b, good_c, good_b = bracket
        est = _interpolate_cq(bad_c, bad_b, good_c, good_b, target)
        return max(CQ_SEARCH_MIN, min(CQ_WORST, int(round(est))))
    pts = sorted(probed.items())
    if not pts:
        return 28
    if below:
        min_c, min_b = pts[0]
        if min_c <= CQ_SEARCH_MIN:
            return CQ_SEARCH_MIN
        slope = _local_slope(probed, min_c, default=16.0)
        delta = int(round(slope * math.log(max(1.0, target / max(1.0, float(min_b))))))
        return max(CQ_SEARCH_MIN, min_c - max(0, min(16, delta)))
    max_c, max_b = pts[-1]
    if max_c >= CQ_WORST:
        return CQ_WORST
    slope = _local_slope(probed, max_c, default=18.0)
    delta = int(round(slope * math.log(max(1.0, float(max_b) / max(1.0, target)))))
    return min(CQ_WORST, max_c + max(0, min(16, delta)))


def search_cq_for_limit(
    probe_fn: Callable[..., tuple[Optional[str], int]],
    limit_bytes: int,
    *,
    out_w: int = 0,
    out_h: int = 0,
    speed: int = 4,
    passes: int = 4,
    chroma: str = "420",
    has_alpha: bool = False,
    start_cq: Optional[int] = None,
    search_speed_floor: int = 6,
    allow_downscale: bool = True,
    max_cq_before_downscale: Optional[int] = None,
    max_downscale_attempts: int = 5,
    should_stop: Optional[Callable[[], bool]] = None,
    on_phase: Optional[Callable[[str, int, int], None]] = None,
    discard_fn: Optional[Callable[[str], None]] = None,
) -> AvifFitResult:
    """Единый движок подбора CQ под строгий лимит байт (без Qt и subprocess).

    Этапы:
      1. Быстрый поиск по полной истории проб (Safeguarded Log-Secant / Illinois
         в вилке, локальная секущая вне вилки, рабочий диапазон CQ 1..cq_cap).
         При speed < search_speed_floor и passes >= 2 пробы идут на быстром
         search_speed с калиброванной целью по таблице _PRIOR_SPEED_SHIFT.
      2. Финальное кодирование на speed + калиброванная доводка:
         - при перелёте > limit_bytes: поправка вверх, при повторном промахе —
           точная секущая по двум точкам самого speed (без отката на search_speed);
         - при сильном недолёте (< 86% лимита, passes >= 4 и быстром энкоде < 8 с):
           одна безопасная попытка улучшить качество (при перелёте остаётся финал #1).
      3. Перед даунскейлом для картинок с альфой пробуется ослабленный alpha_crf.
      4. Умный даунскейл: подбор стороны на быстром search_speed с возвратом CQ
         от cq_cap к целевому бюджету (если размер упал < 80% лимита) и финалом на speed.
         При заданном max_cq_before_downscale (< 63) даунскейл включается раньше —
         как только исходное разрешение не влезает в лимит при CQ <= порога.
    """
    limit_b = max(1, int(limit_bytes))
    spd = max(0, min(8, int(speed)))
    budget = max(1, min(8, int(passes)))
    search_speed = max(spd, int(search_speed_floor))
    use_fast_search = (search_speed > spd) and (budget >= 2)
    probe_speed = search_speed if use_fast_search else spd
    can_downscale = bool(allow_downscale and out_w > 0 and out_h > 0)
    if (can_downscale and max_cq_before_downscale is not None
            and int(max_cq_before_downscale) > 0):
        cq_cap = max(CQ_SEARCH_MIN, min(CQ_WORST, int(max_cq_before_downscale)))
    else:
        cq_cap = CQ_WORST

    if use_fast_search:
        prior_shift = _PRIOR_SPEED_SHIFT.get(spd, 1.0)
        search_target = max(1.0, (0.97 * limit_b) / prior_shift)
    else:
        search_target = max(1.0, 0.96 * limit_b)

    if start_cq is not None:
        first_cq = max(CQ_SEARCH_MIN, min(cq_cap, int(start_cq)))
    elif out_w > 0 and out_h > 0:
        first_cq = min(cq_cap, start_cq_guess(
            out_w, out_h, search_target / 1024.0,
            chroma=chroma, has_alpha=bool(has_alpha)))
    else:
        first_cq = min(cq_cap, 28)

    fast_probes = 0
    slow_probes = 0
    held_tmp: Optional[str] = None

    def _safe_discard(p: Optional[str]) -> None:
        if not p:
            return
        if discard_fn is not None:
            try:
                discard_fn(p)
            except Exception:
                pass
            return
        try:
            if os.path.exists(p):
                os.remove(p)
        except OSError:
            pass

    def _stopped() -> bool:
        return bool(should_stop and should_stop())

    def _notify(phase: str, cur: int, tot: int) -> None:
        if on_phase is not None:
            on_phase(phase, cur, tot)

    def _call_probe(cq: int, run_speed: int, scale_vf: Optional[str] = None,
                    size_override: Optional[tuple[int, int]] = None,
                    alpha_crf: Optional[int] = None) -> tuple[Optional[str], int]:
        nonlocal fast_probes, slow_probes
        if _stopped():
            return None, 0
        if use_fast_search and run_speed != spd:
            fast_probes += 1
        else:
            slow_probes += 1
        return probe_fn(cq, run_speed, scale_vf=scale_vf,
                        size_override=size_override, alpha_crf=alpha_crf)

    def _fail() -> AvifFitResult:
        nonlocal held_tmp
        _safe_discard(held_tmp)
        held_tmp = None
        return AvifFitResult(
            tmp_path=None, size_bytes=0, chosen_cq=None, used_speed=spd,
            downscaled_dims=None, fast_probes=fast_probes,
            slow_probes=slow_probes, alpha_relaxed=False,
            used_fast_search=use_fast_search)

    try:
        # ── Этап 3: Поиск по полной истории точек ─────────────────────────────
        probed: dict[int, int] = {}
        best_fit_bytes = -1
        best_fit_cq: Optional[int] = None
        size_cap_slow: Optional[int] = None
        prev_bracket: Optional[tuple[int, int]] = None
        stall_side: Optional[str] = None
        stall_count = 0

        split_threshold = search_target if use_fast_search else float(limit_b)

        for step_idx in range(1, budget + 1):
            if step_idx == 1:
                cq = first_cq
            else:
                above, below, bracket = _split_bracket(probed, split_threshold)
                if bracket is not None:
                    bad_c, bad_b, good_c, good_b = bracket
                    if good_c - bad_c <= 1:
                        break
                    if use_fast_search:
                        if any(0.97 * search_target <= b <= 1.03 * search_target
                               for b in probed.values()):
                            break
                    elif held_tmp is not None and best_fit_bytes >= 0.96 * limit_b:
                        break

                    if prev_bracket is not None:
                        prev_bad, prev_good = prev_bracket
                        if bad_c != prev_bad and good_c == prev_good:
                            stall_count = stall_count + 1 if stall_side == "good" else 1
                            stall_side = "good"
                        elif good_c != prev_good and bad_c == prev_bad:
                            stall_count = stall_count + 1 if stall_side == "bad" else 1
                            stall_side = "bad"
                        else:
                            stall_side = None
                            stall_count = 0
                    prev_bracket = (bad_c, good_c)

                    if bad_b <= good_b:
                        frac = 0.5
                    else:
                        lt = math.log(max(1.0, search_target))
                        lo = math.log(max(1.0, float(bad_b)))
                        hi = math.log(max(1.0, float(good_b)))
                        frac = max(0.0, min(1.0, (lo - lt) / (lo - hi)))
                    if stall_count >= 2:
                        frac = 0.5 * frac + 0.25
                    cq = int(round(bad_c + frac * (good_c - bad_c)))
                    cq = max(bad_c + 1, min(good_c - 1, cq))
                else:
                    pts = sorted(probed.items())
                    if not above:
                        c_near, b_near = pts[0]
                        if c_near <= CQ_SEARCH_MIN:
                            break
                        if use_fast_search and b_near >= 0.97 * search_target:
                            break
                        if not use_fast_search and held_tmp is not None and best_fit_bytes >= 0.96 * limit_b:
                            break
                        slope = _local_slope(probed, c_near, default=16.0)
                        delta = int(round(slope * math.log(
                            max(1.01, search_target / max(1.0, float(b_near))))))
                        delta = max(1, min(22, delta))
                        cq = max(CQ_SEARCH_MIN, c_near - delta)
                    else:
                        c_near, b_near = pts[-1]
                        if c_near >= cq_cap:
                            break
                        if use_fast_search and b_near <= 1.03 * search_target:
                            break
                        if step_idx == budget:
                            cq = cq_cap
                        else:
                            slope = _local_slope(probed, c_near, default=18.0)
                            delta = int(round(slope * math.log(
                                max(1.01, float(b_near) / search_target))))
                            delta = max(1, min(22, delta))
                            cq = min(cq_cap, c_near + delta)
                if cq in probed:
                    break

            _notify("search", step_idx, budget)
            tmp, size = _call_probe(cq, probe_speed)
            if tmp is None:
                return _fail()
            probed[cq] = size
            if not use_fast_search:
                if cq == cq_cap:
                    size_cap_slow = size
                if size <= limit_b and size > best_fit_bytes:
                    _safe_discard(held_tmp)
                    held_tmp, best_fit_bytes, best_fit_cq = tmp, size, cq
                else:
                    _safe_discard(tmp)
                if cq == CQ_SEARCH_MIN and size <= limit_b:
                    break
            else:
                _safe_discard(tmp)
                if cq == CQ_SEARCH_MIN and size <= search_target:
                    break

        # ── Этап 4: Финальное кодирование на speed + калиброванная доводка ────
        if not use_fast_search:
            if held_tmp is not None:
                out_tmp = held_tmp
                held_tmp = None
                return AvifFitResult(
                    tmp_path=out_tmp, size_bytes=best_fit_bytes,
                    chosen_cq=best_fit_cq, used_speed=spd,
                    downscaled_dims=None, fast_probes=fast_probes,
                    slow_probes=slow_probes, alpha_relaxed=False,
                    used_fast_search=False)
            # При passes=1 и перелёте делаем одну умную поправку вверх, чтобы
            # не прыгать сразу на CQ=63 при небольшом промахе стартовой оценки.
            if budget == 1 and first_cq < cq_cap and first_cq in probed:
                b_1 = probed[first_cq]
                delta = max(1, int(math.ceil(
                    18.0 * math.log(b_1 / max(1.0, 0.96 * limit_b)))))
                c_2 = min(cq_cap, first_cq + delta)
                _notify("correct", 1, 1)
                t_2, b_2 = _call_probe(c_2, spd)
                if t_2 is None:
                    return _fail()
                if c_2 == cq_cap:
                    size_cap_slow = b_2
                if b_2 <= limit_b:
                    return AvifFitResult(
                        tmp_path=t_2, size_bytes=b_2, chosen_cq=c_2,
                        used_speed=spd, downscaled_dims=None,
                        fast_probes=fast_probes, slow_probes=slow_probes,
                        alpha_relaxed=False, used_fast_search=False)
                _safe_discard(t_2)
        else:
            cand_cq = min(cq_cap, _pick_candidate_cq(probed, search_target))
            _notify("final", 1, 1)
            t_start = time.monotonic()
            out_1, b_1 = _call_probe(cand_cq, spd)
            t_fin1 = time.monotonic() - t_start
            if out_1 is None:
                return _fail()
            if cand_cq == cq_cap:
                size_cap_slow = b_1
            slope = _local_slope(probed, cand_cq, default=18.0)

            if b_1 <= limit_b:
                held_tmp = out_1
                # Исход 3: сильный недолёт (< 86% лимита) → одна безопасная
                # доводка вниз по CQ на быстрых картинках (< 8 с) при passes >= 4.
                if (b_1 < 0.86 * limit_b and cand_cq > CQ_SEARCH_MIN
                        and budget >= 4 and t_fin1 < 8.0):
                    delta = max(1, int(math.floor(slope * math.log(
                        max(1.01, (0.97 * limit_b) / max(1.0, float(b_1)))))))
                    c_2 = max(CQ_SEARCH_MIN, cand_cq - delta)
                    if c_2 < cand_cq:
                        _notify("correct", 1, 1)
                        out_2, b_2 = _call_probe(c_2, spd)
                        if out_2 is not None and b_2 <= limit_b and b_2 > b_1:
                            _safe_discard(held_tmp)
                            held_tmp = None
                            return AvifFitResult(
                                tmp_path=out_2, size_bytes=b_2, chosen_cq=c_2,
                                used_speed=spd, downscaled_dims=None,
                                fast_probes=fast_probes,
                                slow_probes=slow_probes,
                                alpha_relaxed=False, used_fast_search=True)
                        _safe_discard(out_2)
                out_tmp = held_tmp
                held_tmp = None
                return AvifFitResult(
                    tmp_path=out_tmp, size_bytes=b_1, chosen_cq=cand_cq,
                    used_speed=spd, downscaled_dims=None,
                    fast_probes=fast_probes, slow_probes=slow_probes,
                    alpha_relaxed=False, used_fast_search=True)

            # Исход 2: перелёт > limit_bytes — доводка вверх без отката на s6
            _safe_discard(out_1)
            if cand_cq < cq_cap:
                delta = max(1, int(math.ceil(
                    slope * math.log(b_1 / max(1.0, 0.97 * limit_b)))))
                c_2 = min(cq_cap, cand_cq + delta)
                _notify("correct", 1, 1)
                out_2, b_2 = _call_probe(c_2, spd)
                if out_2 is None:
                    return _fail()
                if c_2 == cq_cap:
                    size_cap_slow = b_2
                if b_2 <= limit_b:
                    return AvifFitResult(
                        tmp_path=out_2, size_bytes=b_2, chosen_cq=c_2,
                        used_speed=spd, downscaled_dims=None,
                        fast_probes=fast_probes, slow_probes=slow_probes,
                        alpha_relaxed=False, used_fast_search=True)
                _safe_discard(out_2)

                if c_2 < cq_cap:
                    if b_1 > b_2:
                        slope_real = max(
                            4.0,
                            min(40.0, (c_2 - cand_cq) / math.log(b_1 / b_2)))
                    else:
                        slope_real = 25.0
                    delta2 = max(1, int(math.ceil(
                        slope_real * math.log(b_2 / max(1.0, 0.95 * limit_b)))))
                    c_3 = min(cq_cap, c_2 + delta2)
                    _notify("correct", 2, 2)
                    out_3, b_3 = _call_probe(c_3, spd)
                    if out_3 is None:
                        return _fail()
                    if c_3 == cq_cap:
                        size_cap_slow = b_3
                    if b_3 <= limit_b:
                        return AvifFitResult(
                            tmp_path=out_3, size_bytes=b_3, chosen_cq=c_3,
                            used_speed=spd, downscaled_dims=None,
                            fast_probes=fast_probes, slow_probes=slow_probes,
                            alpha_relaxed=False, used_fast_search=True)
                    _safe_discard(out_3)

        # ── Этап 5: Проверка cq_cap (63 или порога качества), альфы и даунскейл ─
        if size_cap_slow is None:
            _notify("correct", 1, 1)
            t_cap, b_cap = _call_probe(cq_cap, spd)
            if t_cap is None:
                return _fail()
            size_cap_slow = b_cap
            if b_cap <= limit_b:
                return AvifFitResult(
                    tmp_path=t_cap, size_bytes=b_cap, chosen_cq=cq_cap,
                    used_speed=spd, downscaled_dims=None,
                    fast_probes=fast_probes, slow_probes=slow_probes,
                    alpha_relaxed=False, used_fast_search=use_fast_search)
            _safe_discard(t_cap)

        size_cap_baseline = size_cap_slow
        alpha_relaxed = False
        if has_alpha and alpha_crf_for(cq_cap) < cq_cap:
            # Снимаем защиту альфы (alpha_crf=cq_cap) прежде чем резать разрешение
            _notify("correct", 1, 1)
            t_rel, b_rel = _call_probe(cq_cap, spd, alpha_crf=cq_cap)
            if t_rel is None:
                return _fail()
            if b_rel <= limit_b:
                return AvifFitResult(
                    tmp_path=t_rel, size_bytes=b_rel, chosen_cq=cq_cap,
                    used_speed=spd, downscaled_dims=None,
                    fast_probes=fast_probes, slow_probes=slow_probes,
                    alpha_relaxed=True, used_fast_search=use_fast_search)
            _safe_discard(t_rel)
            size_cap_baseline = min(size_cap_baseline, b_rel)
            alpha_relaxed = True

        if not can_downscale:
            return _fail()

        down_reason = "quality_floor" if cq_cap < CQ_WORST else "limit"
        down_speed = search_speed if use_fast_search else spd
        eff_max = max(out_w, out_h)
        current_side = downscale_side(out_w, out_h, size_cap_baseline, limit_b)
        if eff_max > 16 and current_side >= eff_max:
            current_side = max(16, int(eff_max * 0.85))
        down_cq = cq_cap
        rel_alpha_cap = (down_cq if (has_alpha and alpha_relaxed
                                     and alpha_crf_for(down_cq) < down_cq)
                         else None)

        for attempt in range(1, max(1, int(max_downscale_attempts)) + 1):
            _notify("downscale", attempt, max_downscale_attempts)
            vf_down = (f"scale=if(gte(iw\\,ih)\\,{current_side}\\,-2)"
                       f":if(gt(ih\\,iw)\\,{current_side}\\,-2)")
            k_down = float(current_side) / eff_max
            dw = max(1, int(out_w * k_down))
            dh = max(1, int(out_h * k_down))

            tmp_d, size_d = _call_probe(
                down_cq, down_speed, scale_vf=vf_down,
                size_override=(dw, dh), alpha_crf=rel_alpha_cap)
            if tmp_d is None:
                return _fail()

            if size_d > limit_b:
                _safe_discard(tmp_d)
                next_side = max(16, int(current_side * 0.85))
                if next_side == current_side and down_cq < CQ_WORST:
                    # Крайний случай: сторона уже 16 px — снимаем порог CQ,
                    # чтобы всё равно уложиться в жёсткий лимит.
                    down_cq = CQ_WORST
                    rel_alpha_cap = CQ_WORST if (has_alpha and alpha_relaxed) else None
                current_side = next_side
                continue

            # Сторона найдена! Если на down_cq остался заметный запас бюджета
            # (< 88% цели на быстром поиске или < 80% лимита на целевой скорости),
            # возвращаем CQ к целевому бюджету, чтобы не сохранять «мыло» при
            # свободном месте.
            recover_thresh = (0.88 * search_target if use_fast_search
                              else 0.80 * limit_b)
            if size_d < recover_thresh and down_cq > CQ_SEARCH_MIN:
                if use_fast_search:
                    _safe_discard(tmp_d)
                else:
                    held_tmp = tmp_d
                best_d_bytes, best_d_cq = size_d, down_cq
                down_probed = {down_cq: size_d}
                down_target = (search_target if use_fast_search
                               else max(1.0, 0.94 * limit_b))

                d1 = max(2, min(28, int(round(16.0 * math.log(
                    max(1.05, down_target / max(1.0, float(size_d))))))))
                cq1 = max(CQ_SEARCH_MIN, down_cq - d1)
                t_r1, b_r1 = _call_probe(
                    cq1, down_speed, scale_vf=vf_down, size_override=(dw, dh))
                if t_r1 is None:
                    return _fail()
                down_probed[cq1] = b_r1
                if not use_fast_search:
                    if b_r1 <= limit_b and b_r1 > best_d_bytes:
                        _safe_discard(held_tmp)
                        held_tmp, best_d_bytes, best_d_cq = t_r1, b_r1, cq1
                    else:
                        _safe_discard(t_r1)
                else:
                    _safe_discard(t_r1)

                cq2 = None
                if b_r1 > down_target and down_cq - cq1 > 2:
                    est2 = _interpolate_cq(cq1, b_r1, down_cq, size_d, down_target)
                    cq2 = max(cq1 + 1, min(down_cq - 1, int(round(est2))))
                elif b_r1 < 0.78 * down_target and cq1 > CQ_SEARCH_MIN:
                    sl_d = _local_slope(down_probed, cq1, default=16.0)
                    d2 = max(1, min(20, int(round(sl_d * math.log(
                        max(1.05, down_target / max(1.0, float(b_r1))))))))
                    cq2 = max(CQ_SEARCH_MIN, cq1 - d2)
                if cq2 is not None and cq2 not in down_probed:
                    t_r2, b_r2 = _call_probe(
                        cq2, down_speed, scale_vf=vf_down, size_override=(dw, dh))
                    if t_r2 is None:
                        return _fail()
                    down_probed[cq2] = b_r2
                    if not use_fast_search:
                        if b_r2 <= limit_b and b_r2 > best_d_bytes:
                            _safe_discard(held_tmp)
                            held_tmp, best_d_bytes, best_d_cq = t_r2, b_r2, cq2
                        else:
                            _safe_discard(t_r2)
                    else:
                        _safe_discard(t_r2)

                if not use_fast_search:
                    out_tmp = held_tmp
                    held_tmp = None
                    return AvifFitResult(
                        tmp_path=out_tmp, size_bytes=best_d_bytes,
                        chosen_cq=best_d_cq, used_speed=spd,
                        downscaled_dims=(dw, dh), fast_probes=fast_probes,
                        slow_probes=slow_probes,
                        alpha_relaxed=(best_d_cq == down_cq and bool(rel_alpha_cap)),
                        used_fast_search=False,
                        downscale_reason=down_reason)

                cand_d = min(down_cq, _pick_candidate_cq(down_probed, down_target))
                _notify("final", 1, 1)
                ac_d = rel_alpha_cap if cand_d == down_cq else None
                t_df, b_df = _call_probe(
                    cand_d, spd, scale_vf=vf_down,
                    size_override=(dw, dh), alpha_crf=ac_d)
                if t_df is None:
                    return _fail()
                if b_df <= limit_b:
                    return AvifFitResult(
                        tmp_path=t_df, size_bytes=b_df, chosen_cq=cand_d,
                        used_speed=spd, downscaled_dims=(dw, dh),
                        fast_probes=fast_probes, slow_probes=slow_probes,
                        alpha_relaxed=bool(ac_d),
                        used_fast_search=True,
                        downscale_reason=down_reason)
                _safe_discard(t_df)

                if cand_d < down_cq:
                    sl_d = _local_slope(down_probed, cand_d, default=18.0)
                    dd = max(1, int(math.ceil(
                        sl_d * math.log(b_df / max(1.0, 0.95 * limit_b)))))
                    c_df2 = min(down_cq, cand_d + dd)
                    _notify("correct", 1, 1)
                    ac_d2 = rel_alpha_cap if c_df2 == down_cq else None
                    t_df2, b_df2 = _call_probe(
                        c_df2, spd, scale_vf=vf_down,
                        size_override=(dw, dh), alpha_crf=ac_d2)
                    if t_df2 is None:
                        return _fail()
                    if b_df2 <= limit_b:
                        return AvifFitResult(
                            tmp_path=t_df2, size_bytes=b_df2, chosen_cq=c_df2,
                            used_speed=spd, downscaled_dims=(dw, dh),
                            fast_probes=fast_probes, slow_probes=slow_probes,
                            alpha_relaxed=bool(ac_d2),
                            used_fast_search=True,
                            downscale_reason=down_reason)
                    _safe_discard(t_df2)
                    if c_df2 < down_cq:
                        t_dfc, b_dfc = _call_probe(
                            down_cq, spd, scale_vf=vf_down,
                            size_override=(dw, dh), alpha_crf=rel_alpha_cap)
                        if t_dfc is None:
                            return _fail()
                        if b_dfc <= limit_b:
                            return AvifFitResult(
                                tmp_path=t_dfc, size_bytes=b_dfc,
                                chosen_cq=down_cq, used_speed=spd,
                                downscaled_dims=(dw, dh),
                                fast_probes=fast_probes,
                                slow_probes=slow_probes,
                                alpha_relaxed=bool(rel_alpha_cap),
                                used_fast_search=True,
                                downscale_reason=down_reason)
                        _safe_discard(t_dfc)
                current_side = max(16, int(current_side * 0.85))
                continue

            # Размер на down_cq уже >= 80% лимита
            if not use_fast_search:
                return AvifFitResult(
                    tmp_path=tmp_d, size_bytes=size_d, chosen_cq=down_cq,
                    used_speed=spd, downscaled_dims=(dw, dh),
                    fast_probes=fast_probes, slow_probes=slow_probes,
                    alpha_relaxed=bool(rel_alpha_cap), used_fast_search=False,
                    downscale_reason=down_reason)
            _safe_discard(tmp_d)
            _notify("final", 1, 1)
            t_df, b_df = _call_probe(
                down_cq, spd, scale_vf=vf_down,
                size_override=(dw, dh), alpha_crf=rel_alpha_cap)
            if t_df is None:
                return _fail()
            if b_df <= limit_b:
                return AvifFitResult(
                    tmp_path=t_df, size_bytes=b_df, chosen_cq=down_cq,
                    used_speed=spd, downscaled_dims=(dw, dh),
                    fast_probes=fast_probes, slow_probes=slow_probes,
                    alpha_relaxed=bool(rel_alpha_cap), used_fast_search=True,
                    downscale_reason=down_reason)
            _safe_discard(t_df)
            current_side = max(16, int(current_side * 0.85))

        return _fail()
    except BaseException:
        _safe_discard(held_tmp)
        raise


_RE_XPSNR = re.compile(
    r"XPSNR\s+y:\s*(-?[\d.]+|inf)\s+u:\s*(-?[\d.]+|inf)\s+v:\s*(-?[\d.]+|inf)"
)


def measure_avif_xpsnr(orig_path: str, enc_path: str, *, ref_vf: str = "",
                       tag_srgb: bool = True, color_converted: bool = False,
                       timeout: int = 120) -> Optional[float]:
    """Измеряет XPSNR (дБ, взвешивание 4:1:1 в MSE) между orig_path и enc_path.

    Оба потока переводятся в 8-битный yuv420p (обходит баг 10-битного xpsnr на
    некратных 32 ширинах) в единой матрице/диапазоне (при tag_srgb — BT.709
    full-range), чтобы теги цвета AVIF не давали ложного сдвига метрики.
    Явная индексация [0:v:0] и [1:v:0] берёт цвет даже для AVIF с альфой."""
    if not (orig_path and enc_path and os.path.exists(enc_path)):
        return None
    if ref_vf:
        ref_in = (f"[0:v:0]setparams=colorspace=bt709:range=full,{ref_vf}[pre];[pre]"
                  if color_converted else f"[0:v:0]{ref_vf}[pre];[pre]")
    elif color_converted:
        ref_in = "[0:v:0]setparams=colorspace=bt709:range=full[pre];[pre]"
    else:
        ref_in = "[0:v:0]"
    if tag_srgb:
        ref_norm = ("format=yuv420p" if color_converted
                    else "scale=out_color_matrix=bt709:out_range=full,format=yuv420p")
        enc_norm = "scale=out_color_matrix=bt709:out_range=full,format=yuv420p"
    else:
        ref_norm = "format=yuv420p"
        enc_norm = "format=yuv420p"
    fc = (f"{ref_in}[1:v:0]scale2ref=flags=bicubic[ref][enc];"
          f"[ref]{ref_norm}[ref8];[enc]{enc_norm}[enc8];[enc8][ref8]xpsnr")
    cmd = [FFMPEG, "-i", orig_path, "-i", enc_path,
           "-filter_complex", fc, "-f", "null", "-"]
    kw = {"creationflags": CREATE_NO_WINDOW | _LOW_PRIORITY} if os.name == "nt" else {}
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace",
                           timeout=timeout, **kw)
    except Exception:
        return None
    m = _RE_XPSNR.search((r.stderr or "") + (r.stdout or ""))
    if not m:
        return None
    try:
        y, u, v = float(m.group(1)), float(m.group(2)), float(m.group(3))
    except ValueError:
        return None
    lin = (4.0 * (10.0 ** (-y / 10.0)) + (10.0 ** (-u / 10.0))
           + (10.0 ** (-v / 10.0))) / 6.0
    return -10.0 * math.log10(lin) if lin > 0 else 99.0


@dataclass
class AvifXpsnrResult:
    """Итог подбора CQ для AVIF по целевому XPSNR (дБ)."""
    tmp_path: Optional[str]
    size_bytes: int
    chosen_cq: Optional[int]
    achieved_xpsnr: Optional[float]
    used_speed: int
    fast_probes: int = 0
    slow_probes: int = 0
    used_fast_search: bool = False
    target_met: bool = False


def _xpsnr_slope(probed: dict[int, float], ref_cq: int,
                 default: float = -0.35) -> float:
    """Локальный наклон d(XPSNR)/dCQ (< 0) по двум ближайшим точкам."""
    pts = sorted(probed.items())
    if len(pts) < 2:
        return default
    pair = None
    for i in range(len(pts) - 1):
        if pts[i][0] <= ref_cq <= pts[i + 1][0]:
            pair = (pts[i], pts[i + 1])
            break
    if pair is None:
        pair = (pts[0], pts[1]) if ref_cq < pts[0][0] else (pts[-2], pts[-1])
    (c1, x1), (c2, x2) = pair
    if c2 > c1 and x1 > x2:
        return max(-1.5, min(-0.08, (x2 - x1) / (c2 - c1)))
    (c1, x1), (c2, x2) = pts[0], pts[-1]
    if c2 > c1 and x1 > x2:
        return max(-1.5, min(-0.08, (x2 - x1) / (c2 - c1)))
    return default


def search_cq_for_xpsnr(
    probe_fn: Callable[[int, int], tuple[Optional[str], int]],
    measure_fn: Callable[[str], Optional[float]],
    target_db: float,
    *,
    speed: int = 4,
    passes: int = 6,
    search_speed_floor: int = 6,
    should_stop: Optional[Callable[[], bool]] = None,
    on_phase: Optional[Callable[[str, int, int], None]] = None,
    discard_fn: Optional[Callable[[str], None]] = None,
) -> AvifXpsnrResult:
    """Подбирает максимальный CQ ∈ [1, 63] (= минимальный вес) с XPSNR ≥ target_db.

    При speed < search_speed_floor быстрые пробы идут на search_speed (обычно 6):
    на медленных скоростях (0–4) XPSNR при том же CQ обычно на 0.1–0.7 дБ выше,
    поэтому финал на speed почти всегда попадает в цель с одного прохода."""
    target = float(target_db)
    spd = max(0, min(8, int(speed)))
    budget = max(1, min(8, int(passes)))
    search_speed = max(spd, int(search_speed_floor))
    use_fast_search = (search_speed > spd) and (budget >= 2)
    probe_speed = search_speed if use_fast_search else spd

    fast_probes = 0
    slow_probes = 0
    held_tmp: Optional[str] = None
    held_bytes = 0
    held_cq: Optional[int] = None
    held_xpsnr: Optional[float] = None

    def _safe_discard(p: Optional[str]) -> None:
        if not p:
            return
        if discard_fn is not None:
            try:
                discard_fn(p)
            except Exception:
                pass
            return
        try:
            if os.path.exists(p):
                os.remove(p)
        except OSError:
            pass

    def _notify(phase: str, cur: int, tot: int) -> None:
        if on_phase is not None:
            on_phase(phase, cur, tot)

    def _run_probe(cq: int, run_speed: int):
        nonlocal fast_probes, slow_probes
        if should_stop and should_stop():
            return None, 0, None
        if use_fast_search and run_speed != spd:
            fast_probes += 1
        else:
            slow_probes += 1
        tmp, sz = probe_fn(cq, run_speed)
        if tmp is None:
            return None, 0, None
        score = measure_fn(tmp)
        return tmp, sz, score

    def _fail() -> AvifXpsnrResult:
        nonlocal held_tmp
        _safe_discard(held_tmp)
        held_tmp = None
        return AvifXpsnrResult(
            tmp_path=None, size_bytes=0, chosen_cq=None,
            achieved_xpsnr=None, used_speed=spd,
            fast_probes=fast_probes, slow_probes=slow_probes,
            used_fast_search=use_fast_search, target_met=False)

    try:
        probed: dict[int, float] = {}
        lo, hi = CQ_SEARCH_MIN, CQ_WORST
        best_ok_cq: Optional[int] = None
        best_ok_xpsnr: Optional[float] = None
        fallback_tmp: Optional[str] = None
        fallback_bytes = 0
        fallback_cq: Optional[int] = None
        fallback_xpsnr: Optional[float] = None

        for step_idx in range(1, budget + 1):
            if step_idx == 1:
                cq = 32
            else:
                if lo > hi:
                    break
                if best_ok_cq is not None and (best_ok_cq + 1) in probed and probed[best_ok_cq + 1] < target:
                    break
                ok_pts = [(c, x) for c, x in sorted(probed.items()) if x >= target]
                low_pts = [(c, x) for c, x in sorted(probed.items()) if x < target]
                if ok_pts and low_pts:
                    c_ok, x_ok = max(ok_pts, key=lambda p: p[0])
                    c_bad, x_bad = min(low_pts, key=lambda p: p[0])
                    if c_bad - c_ok <= 1:
                        break
                    if x_ok > x_bad:
                        frac = max(0.0, min(1.0, (x_ok - target) / (x_ok - x_bad)))
                        cand = int(round(c_ok + frac * (c_bad - c_ok)))
                    else:
                        cand = (c_ok + c_bad) // 2
                    cq = max(c_ok + 1, min(c_bad - 1, cand))
                else:
                    pts = sorted(probed.items())
                    if ok_pts:
                        c_near, x_near = pts[-1]
                        if c_near >= CQ_WORST:
                            break
                        sl = _xpsnr_slope(probed, c_near)
                        step = max(1, min(20, int(round((target - x_near) / sl))))
                        cq = min(CQ_WORST, c_near + step)
                    else:
                        c_near, x_near = pts[0]
                        if c_near <= CQ_SEARCH_MIN:
                            break
                        if step_idx == budget:
                            cq = CQ_SEARCH_MIN
                        else:
                            sl = _xpsnr_slope(probed, c_near)
                            step = max(1, min(24, int(round((x_near - target) / sl))))
                            cq = max(CQ_SEARCH_MIN, c_near - step)
                if cq in probed:
                    mid = (lo + hi) // 2
                    if mid in probed:
                        unprobed = [c for c in range(lo, hi + 1) if c not in probed]
                        if not unprobed:
                            break
                        cq = unprobed[len(unprobed) // 2]
                    else:
                        cq = mid

            _notify("search", step_idx, budget)
            tmp, sz, score = _run_probe(cq, probe_speed)
            if tmp is None or score is None:
                _safe_discard(tmp)
                _safe_discard(fallback_tmp)
                return _fail()
            probed[cq] = score
            if score >= target:
                if best_ok_cq is None or cq > best_ok_cq:
                    best_ok_cq, best_ok_xpsnr = cq, score
                lo = max(lo, cq + 1)
                if not use_fast_search:
                    if held_cq is None or cq > held_cq:
                        _safe_discard(held_tmp)
                        held_tmp, held_bytes, held_cq, held_xpsnr = tmp, sz, cq, score
                    else:
                        _safe_discard(tmp)
                else:
                    _safe_discard(tmp)
            else:
                hi = min(hi, cq - 1)
                if not use_fast_search and (fallback_cq is None or cq < fallback_cq):
                    _safe_discard(fallback_tmp)
                    fallback_tmp, fallback_bytes, fallback_cq, fallback_xpsnr = (
                        tmp, sz, cq, score)
                else:
                    _safe_discard(tmp)

        if best_ok_cq is None and CQ_SEARCH_MIN not in probed:
            _notify("correct", 1, 1)
            tmp, sz, score = _run_probe(CQ_SEARCH_MIN, probe_speed)
            if tmp is None or score is None:
                _safe_discard(tmp)
                _safe_discard(fallback_tmp)
                return _fail()
            probed[CQ_SEARCH_MIN] = score
            if score >= target:
                best_ok_cq, best_ok_xpsnr = CQ_SEARCH_MIN, score
                if not use_fast_search:
                    _safe_discard(held_tmp)
                    held_tmp, held_bytes, held_cq, held_xpsnr = tmp, sz, CQ_SEARCH_MIN, score
                else:
                    _safe_discard(tmp)
            else:
                if not use_fast_search:
                    _safe_discard(fallback_tmp)
                    fallback_tmp, fallback_bytes, fallback_cq, fallback_xpsnr = (
                        tmp, sz, CQ_SEARCH_MIN, score)
                else:
                    _safe_discard(tmp)

        if not use_fast_search:
            if held_tmp is not None:
                _safe_discard(fallback_tmp)
                out_tmp = held_tmp
                held_tmp = None
                return AvifXpsnrResult(
                    tmp_path=out_tmp, size_bytes=held_bytes,
                    chosen_cq=held_cq, achieved_xpsnr=held_xpsnr,
                    used_speed=spd, fast_probes=fast_probes,
                    slow_probes=slow_probes, used_fast_search=False,
                    target_met=True)
            out_tmp = fallback_tmp
            fallback_tmp = None
            return AvifXpsnrResult(
                tmp_path=out_tmp, size_bytes=fallback_bytes,
                chosen_cq=fallback_cq, achieved_xpsnr=fallback_xpsnr,
                used_speed=spd, fast_probes=fast_probes,
                slow_probes=slow_probes, used_fast_search=False,
                target_met=False)

        _safe_discard(fallback_tmp)
        cand_cq = best_ok_cq if best_ok_cq is not None else CQ_SEARCH_MIN
        _notify("final", 1, 1)
        out_1, b_1, sc_1 = _run_probe(cand_cq, spd)
        if out_1 is None or sc_1 is None:
            _safe_discard(out_1)
            return _fail()
        if sc_1 >= target - 0.1 or cand_cq <= CQ_SEARCH_MIN or best_ok_cq is None:
            return AvifXpsnrResult(
                tmp_path=out_1, size_bytes=b_1, chosen_cq=cand_cq,
                achieved_xpsnr=sc_1, used_speed=spd,
                fast_probes=fast_probes, slow_probes=slow_probes,
                used_fast_search=True, target_met=(sc_1 >= target - 0.1))

        # Редкий недолёт на финальной скорости — одна поправка вниз по CQ
        sl = abs(_xpsnr_slope(probed, cand_cq))
        delta = max(1, min(10, int(math.ceil((target - sc_1) / max(0.08, sl)))))
        c_2 = max(CQ_SEARCH_MIN, cand_cq - delta)
        _notify("correct", 1, 1)
        out_2, b_2, sc_2 = _run_probe(c_2, spd)
        if out_2 is not None and sc_2 is not None and sc_2 > sc_1:
            _safe_discard(out_1)
            return AvifXpsnrResult(
                tmp_path=out_2, size_bytes=b_2, chosen_cq=c_2,
                achieved_xpsnr=sc_2, used_speed=spd,
                fast_probes=fast_probes, slow_probes=slow_probes,
                used_fast_search=True, target_met=(sc_2 >= target - 0.1))
        _safe_discard(out_2)
        return AvifXpsnrResult(
            tmp_path=out_1, size_bytes=b_1, chosen_cq=cand_cq,
            achieved_xpsnr=sc_1, used_speed=spd,
            fast_probes=fast_probes, slow_probes=slow_probes,
            used_fast_search=True, target_met=(sc_1 >= target - 0.1))
    except BaseException:
        _safe_discard(held_tmp)
        raise


def fit_to_limit(src: str, out: str, limit_kb: int = 150, *, speed: int = 5,
                 passes: int = 4, chroma: str = "420",
                 start_cq: Optional[int] = None, max_side: int = 0,
                 should_stop=None, log=None, runner=None) -> bool:
    """Кодирует src в AVIF ≤ limit_kb килобайт (строго ≤ limit_kb * 1024 байт)
    и кладёт результат в out через общий движок search_cq_for_limit.

    Упрощения против «Обработки» (там это настройки пользователя): без альфы,
    без EXIF-поворота и без резервного WebP — сюда приходят уже готовые JPEG
    с Shikimori, а пак не должен зависеть от настроек вкладки «Обработка»."""
    tmp_files: list[str] = []
    limit_bytes = max(1, int(limit_kb)) * 1024
    best_tmp: Optional[str] = None
    src_in = src
    src_size = (0, 0)
    pre_vf = ""
    try:
        from config import Image
        if Image is not None:
            with Image.open(src) as im:
                src_size = im.size
                icc = im.info.get("icc_profile")
                if icc:
                    im_srgb, converted = icc_to_srgb_pil(im, icc)
                    if converted:
                        w_s, h_s = im_srgb.size
                        if max_side and max(w_s, h_s) > int(max_side):
                            k = float(max_side) / max(w_s, h_s)
                            w_s, h_s = max(1, int(w_s * k)), max(1, int(h_s * k))
                            im_srgb = im_srgb.resize((w_s, h_s), Image.LANCZOS)
                            src_size = (w_s, h_s)
                        tmp_srgb = os.path.join(TEMP_DIR, f"srgb_{uuid.uuid4().hex}.png")
                        im_srgb.save(tmp_srgb, format="PNG", compress_level=1)
                        tmp_files.append(tmp_srgb)
                        src_in = tmp_srgb
    except Exception:
        if not all(src_size):
            src_size = _dimensions(src)
    w0, h0 = src_size
    # Предварительный даунскейл (max_side): гнать 1200×1700 постер целиком, чтобы
    # потом ужать его до полутора сотен килобайт, — это лишние пиксели, а время
    # кодирования почти прямо пропорционально их числу.
    if max_side and w0 and h0 and max(w0, h0) > int(max_side):
        side = int(max_side)
        pre_vf = (f"scale=if(gte(iw\\,ih)\\,{side}\\,-2)"
                  f":if(gt(ih\\,iw)\\,{side}\\,-2)")
        k = float(side) / max(w0, h0)
        w0, h0 = max(1, int(w0 * k)), max(1, int(h0 * k))

    pix_fmt = avif_pix_fmt(False, chroma)
    tag_srgb = is_sdr_srgb_source(src_in)

    def _probe(cq, run_speed, scale_vf=None, size_override=None, alpha_crf=None):
        vf = scale_vf or pre_vf or None
        eff_size = (size_override if size_override is not None
                    else ((w0, h0) if (w0 and h0) else None))
        tmp = os.path.join(TEMP_DIR, f"avif_{uuid.uuid4().hex}_{cq}.avif")
        tmp_files.append(tmp)
        if not _run(avif_encode_cmd(src_in, tmp, cq, vf, False,
                                    pix_fmt, run_speed, size=eff_size,
                                    alpha_crf=alpha_crf, tag_srgb=tag_srgb),
                    should_stop, runner):
            return None, 0
        if not os.path.exists(tmp):
            return None, 0
        return tmp, max(1, os.path.getsize(tmp))

    def _discard(p: str) -> None:
        try:
            if os.path.exists(p):
                os.remove(p)
        except OSError:
            pass

    try:
        res = search_cq_for_limit(
            _probe, limit_bytes,
            out_w=w0, out_h=h0, speed=speed, passes=passes,
            chroma=chroma, has_alpha=False, start_cq=start_cq,
            allow_downscale=True, should_stop=should_stop,
            discard_fn=_discard,
        )
        best_tmp = res.tmp_path
        if best_tmp is None or not os.path.exists(best_tmp):
            return False
        os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
        if os.path.exists(out):
            try:
                os.remove(out)
            except OSError:
                pass
        os.replace(best_tmp, out)
        if log:
            probes_str = (f"{res.fast_probes}+{res.slow_probes}"
                          if res.used_fast_search else str(res.slow_probes))
            if res.downscaled_dims:
                log(f"AVIF {os.path.basename(out)}: {res.size_bytes / 1024:.1f}/{limit_kb} КБ "
                    f"(CQ={res.chosen_cq}, скорость={res.used_speed}, "
                    f"уменьшено до {res.downscaled_dims[0]}×{res.downscaled_dims[1]}, "
                    f"пробы: {probes_str})")
            else:
                log(f"AVIF {os.path.basename(out)}: {res.size_bytes / 1024:.1f}/{limit_kb} КБ "
                    f"(CQ={res.chosen_cq}, скорость={res.used_speed}, пробы: {probes_str})")
        return True
    finally:
        for tmp in tmp_files:
            if tmp != best_tmp and os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass


def icc_to_srgb_pil(im, icc_bytes: bytes | None, has_alpha: Optional[bool] = None):
    """Переводит PIL.Image с встроенным не-sRGB ICC-профилем (Display P3,
    Adobe RGB, CMYK и т.п.) в sRGB перед кодированием в AVIF.

    FFmpeg при декодировании картинок ICC-профиль игнорирует и с -map_metadata -1
    не переносит его в AVIF, поэтому широкоохватные фото (iPhone Display P3,
    Adobe RGB) выглядят блёкло. Для уже-sRGB профилей быстрая проба на 5 пикселях
    возвращает (im, False), избегая лишнего пересохранения в PNG.
    """
    if not (icc_bytes and im is not None):
        return im, False
    try:
        from config import Image, ImageCms
    except Exception:
        try:
            from PIL import Image, ImageCms
        except Exception:
            return im, False
    if Image is None or ImageCms is None:
        return im, False
    try:
        src_prof = ImageCms.ImageCmsProfile(io.BytesIO(icc_bytes))
        srgb_prof = ImageCms.createProfile("sRGB")
        cs = (getattr(src_prof.profile, "xcolor_space", "") or "").strip().upper()
        intent_ns = getattr(ImageCms, "Intent", None)
        ri = intent_ns.PERCEPTUAL if intent_ns is not None else 0
        flags_ns = getattr(ImageCms, "Flags", None)
        flags = getattr(flags_ns, "BLACKPOINTCOMPENSATION", 0) if flags_ns is not None else 0

        if cs == "RGB" and im.mode != "CMYK":
            probe_px = [(200, 50, 50), (50, 200, 50), (50, 50, 200),
                        (128, 128, 128), (180, 120, 60)]
            probe = Image.new("RGB", (len(probe_px), 1))
            probe.putdata(probe_px)
            tested = ImageCms.profileToProfile(
                probe, src_prof, srgb_prof,
                renderingIntent=ri, outputMode="RGB", flags=flags)
            if max((abs(a - b) for a, b in zip(probe.tobytes(), tested.tobytes())),
                   default=0) <= 1:
                return im, False

        work = im
        if work.mode.startswith("I;16"):
            work = work.point(lambda x: x >> 8, "L")
        elif work.mode == "I":
            lo, hi = work.getextrema()
            if hi > 255:
                scale = 255.0 / max(1, hi - lo)
                work = work.point(lambda x, _lo=lo, _sc=scale: int((x - _lo) * _sc), "L")
            else:
                work = work.convert("L")

        if has_alpha is None:
            has_alpha = (
                (work.mode == "P" and "transparency" in work.info)
                or work.mode in ("LA", "PA", "La", "RGBa")
                or (work.mode == "RGBA" and work.getchannel("A").getextrema()[0] < 255)
            )

        if cs == "CMYK" or work.mode == "CMYK":
            src_im = work if work.mode == "CMYK" else work.convert("CMYK")
            out_mode = "RGB"
        elif cs == "GRAY":
            if has_alpha:
                rgba = work.convert("RGBA")
                alpha_ch = rgba.getchannel("A")
                rgb_out = ImageCms.profileToProfile(
                    rgba.convert("L"), src_prof, srgb_prof,
                    renderingIntent=ri, outputMode="RGB", flags=flags)
                out_im = rgb_out.convert("RGBA")
                out_im.putalpha(alpha_ch)
                return out_im, True
            src_im = work if work.mode == "L" else work.convert("L")
            out_mode = "RGB"
        else:
            out_mode = "RGBA" if has_alpha else "RGB"
            src_im = work if work.mode == out_mode else work.convert(out_mode)

        converted = ImageCms.profileToProfile(
            src_im, src_prof, srgb_prof,
            renderingIntent=ri, outputMode=out_mode, flags=flags)
        return converted, True
    except Exception:
        return im, False


def _dimensions(path) -> tuple[int, int]:
    try:
        from config import Image
        if Image is not None:
            with Image.open(path) as im:
                return im.size
    except Exception:
        pass
    return 0, 0

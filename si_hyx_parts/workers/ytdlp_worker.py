# -*- coding: utf-8 -*-
# SI-HYX — Copyright (C) 2026 GoldensFire; GNU GPL v3 or later.
# See LICENSE and the public module for attribution and API.
"""YtdlpWorker. Public namespace: workers."""
import codecs
from urllib.parse import urlsplit

import workers as _api
import process_guard
from .download_network import is_network_error, is_ssl_error, network_hint
from .download_process import (
    copy_cookies_for_job, remove_temp_cookie, stop_process, stop_process_async,
    strip_cookies_arg,
)
from . import doh_proxy
from .vk_direct import (
    USER_AGENT as VK_USER_AGENT, VkResolveError, best_mp4, is_vk_video_url,
    resolve_vk_media, safe_filename,
)
from si_hyx_parts.workers.download_network import terminal_ffmpeg_error
from si_hyx_parts.workers.download_validation import positive_seconds
from si_hyx_parts.workers.download_result import probe_download, verified_download


class YtdlpWorker(_api.QThread):
    log_sig = _api.pyqtSignal(str)
    progress_sig = _api.pyqtSignal(str, float, str)
    finished_sig = _api.pyqtSignal(str, str, str, str, object)
    error_sig = _api.pyqtSignal(str, str)
    thumb_sig = _api.pyqtSignal(str, str)

    def __init__(self, config):
        super().__init__()
        self.c = config
        self.is_running = True
        self._proc = None
        self._iid = self.c.get('iid', '')
        self._dl_start_ts = None
        self._last_real_progress = 0.0
        self._last_pct = 0.0
        # Реальная загрузка началась (виден before_dl/@@META@@ или кадр прогресса).
        # До этого идёт ИЗВЛЕЧЕНИЕ — оно может падать (нестабильный TikTok-challenge),
        # и его нельзя выдавать за «Скачивание…».
        self._download_phase = False
        self._dl_phase_ts = None
        self._download_failure = ""
        self._source_duration = None
        self._expected_audio = None
        self._thumb_emitted = False
        self._section_dur = None
        self._section_start = None
        self._is_section = False

    def _enter_download_phase(self):
        """Отмечаем переход «извлечение → реальная загрузка». До этого момента
        watchdog не тикает «Скачивание…», а в панели задач нет индикатора — чтобы
        провалившееся извлечение не выглядело как идущая загрузка."""
        if not self._download_phase:
            self._download_phase = True
            self._dl_phase_ts = _api.time.time()

    def _watchdog(self, proc):
        """Пока РЕАЛЬНО идёт скачивание, а yt-dlp молчит (например download-sections
        через ffmpeg даёт 0% и тишину на минуты) — тикаем «Скачивание… mm:ss», чтобы
        строка не висела на «Подготовка…»/0%. Настоящий прогресс имеет приоритет.

        ВАЖНО:
          • тикаем ТОЛЬКО после начала загрузки (self._download_phase). На этапе
            извлечения (которое у TikTok нестабильно и часто падает) «Скачивание…»
            выдавать нельзя — иначе провалившаяся попытка выглядит как загрузка;
          • следим за СВОИМ процессом (proc) и перепроверяем его ПОСЛЕ сна. Иначе
            «опоздавший» тик мог прилететь уже после ошибки и навсегда повесить
            строку на «Скачивание…», а иконку в панели задач — на «бегущую полосу»
            (воркер уже завершён, снять их некому). Каждая повторная попытка
            запускает свой watchdog — проверка `proc is self._proc` гасит чужие."""
        while self.is_running and proc.poll() is None:
            _api.time.sleep(1.0)
            # Перепроверяем после сна: процесс мог завершиться (ошибкой/успехом),
            # могла стартовать новая попытка (proc != self._proc) или прийти стоп.
            if (not self.is_running or proc.poll() is not None
                    or proc is not self._proc):
                return
            if not self._download_phase or not self._dl_phase_ts:
                continue
            now = _api.time.time()
            if (now - self._last_real_progress) > 2.0:
                el = int(now - self._dl_phase_ts)
                # pct=-1 → UI покажет «…» вместо ложного «0.0%»
                self.progress_sig.emit(self._iid, -1.0,
                                       f"Скачивание… {el // 60}:{el % 60:02d}")

    def stop(self):
        self.is_running = False
        stop_process_async(self._proc)

    def _sleep_interruptible(self, seconds):
        """Пауза, прерываемая кнопкой СТОП: спим мелкими квантами и выходим, как
        только is_running сброшен."""
        end = _api.time.time() + max(0.0, seconds)
        while self.is_running and _api.time.time() < end:
            _api.time.sleep(0.1)

    @staticmethod
    def _media_info_summary(path: str) -> dict:
        """Собирает краткие сведения о файле в потоке воркера (не в GUI)."""
        try:
            _dur, br_str, size, a_br, _a_codec = _api.get_media_info(path)
            return {"size": size, "br_str": br_str, "a_br": a_br}
        except Exception:
            try:
                size = _api.os.path.getsize(path)
            except OSError:
                size = 0
            return {"size": size, "br_str": "-", "a_br": "-"}

    @staticmethod
    def _iter_stream_lines(stream):
        """Итерирует поток, разбивая строки И по '\\n', И по '\\r'.

        Обычный `for line in stream` режет только по '\\n'. Но ffmpeg (которым
        yt-dlp качает отрезок через --download-sections) печатает прогресс
        «frame=… time=… speed=…» через ВОЗВРАТ КАРЕТКИ '\\r' без перевода строки.
        Читаем чанками через read1() на бинарном буфере (без блокировки в ожидании
        заполнения буфера) и делим на строки по '\\r'/'\\n'."""
        raw = getattr(stream, "buffer", None)
        use_raw = raw is not None and hasattr(raw, "read1")
        decoder = (codecs.getincrementaldecoder(getattr(stream, "encoding", None) or "utf-8")(
            getattr(stream, "errors", None) or "replace") if use_raw else None)
        pending = ""
        while True:
            if use_raw:
                data = raw.read1(4096)
                if not data:
                    chunk = decoder.decode(b"", final=True)
                    pending += chunk
                    if pending:
                        for part in _api.re.split(r"[\r\n]+", pending):
                            if part:
                                yield part
                    return
                chunk = decoder.decode(data)
            else:
                chunk = stream.read(4096)
                if not chunk:
                    if pending:
                        for part in _api.re.split(r"[\r\n]+", pending):
                            if part:
                                yield part
                    return
            if not chunk:
                continue
            pending += chunk
            parts = _api.re.split(r"[\r\n]+", pending)
            pending = parts.pop()
            for part in parts:
                if part:
                    yield part

    def _exec_ytdlp(self, cmd: list, iid: str, is_audio_only: bool):
        """
        Запускает yt-dlp, читает stdout построчно.
        Возвращает (returncode, out_fullpath, clean_res_str, tail_lines).
        Вынесено из run() для поддержки fallback-retry без дублирования кода.
        """
        out_fullpath = ""
        clean_res_str = ""
        tail = _api.deque(maxlen=40)

        self._dl_start_ts = _api.time.time()
        self._last_real_progress = _api.time.time()
        self._last_pct = 0.0  # новая попытка качает с нуля — не тянуть % с прошлой
        # Новая попытка снова начинается с извлечения — сбрасываем фазу загрузки.
        self._download_phase = False
        self._dl_phase_ts = None
        self._download_failure = ""
        self._source_duration = None
        self._expected_audio = True if is_audio_only else None

        if not self.is_running:
            return None, "", "", []
        self._proc = _api.subprocess.Popen(
            cmd, stdout=_api.subprocess.PIPE, stderr=_api.subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
            creationflags=_api.CREATE_NO_WINDOW, bufsize=1, env=_api.subprocess_env())
        process_guard.assign_to_job(self._proc)
        if not self.is_running:
            stop_process(self._proc)
        _api.threading.Thread(target=self._watchdog, args=(self._proc,), daemon=True).start()

        for raw in self._iter_stream_lines(self._proc.stdout):
            if not self.is_running:
                break
            line = _api.clean_ansi(raw.rstrip("\r\n"))
            if not line:
                continue
            if line.startswith("@@@"):
                self._parse_progress(line[3:])
                continue
            if "@@CHECK@@" in line:
                fields = (line.split("@@CHECK@@", 1)[1].split("\t") + ["", "", ""])[:3]
                self._source_duration = positive_seconds(fields[0])
                if (self._section_dur is None and self._section_start is not None
                        and self._source_duration is not None
                        and self._source_duration > self._section_start):
                    self._section_dur = float(self._source_duration - self._section_start)
                if fields[2] not in ("", "NA"):
                    self._expected_audio = fields[2] != "none"
                continue
            if "@@META@@" in line:
                # before_dl: извлечение прошло, начинается реальная загрузка.
                self._enter_download_phase()
                try:
                    th, w, h, abr = (line.split("@@META@@", 1)[1].split("\t") + ["", "", "", ""])[:4]
                    if th and th != "NA" and not self._thumb_emitted:
                        self._thumb_emitted = True
                        self.thumb_sig.emit(iid, th)
                    if not clean_res_str:
                        if is_audio_only and abr and abr != "NA":
                            clean_res_str = f"{int(float(abr))} кбит/с"
                        elif w not in ("", "NA") and h not in ("", "NA"):
                            clean_res_str = f"{w}x{h}"
                except Exception:
                    pass
                continue
            if "@@PATH@@" in line:
                out_fullpath = line.split("@@PATH@@", 1)[1].strip()
                continue
            # Прогресс НАРЕЗКИ: при --download-sections качает ffmpeg (не нативный
            # загрузчик yt-dlp), поэтому строк @@@ нет — реальный процент берём из
            # ffmpeg-строк «frame=… time=HH:MM:SS… speed=Nx» относительно длины
            # отрезка. Отрицательный time (стартовый префрейм) regex не ловит —
            # пропускаем. Эти строки НЕ льём в лог, чтобы не спамить консоль и не
            # забивать 40-строчный tail.
            if ((getattr(self, "_section_dur", None) or getattr(self, "_is_section", False))
                    and "time=" in line and ("frame=" in line or "size=" in line)):
                self._enter_download_phase()
                self._last_real_progress = _api.time.time()
                sec_dur = getattr(self, "_section_dur", None)
                m = _api.re.search(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)", line)
                if m and sec_dur:
                    t = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
                    pct = max(0.0, min(99.9, t / sec_dur * 100.0))
                    sp = _api.re.search(r"speed=\s*([\d.]+x)", line)
                    self._last_pct = pct
                    self.progress_sig.emit(
                        self._iid, pct,
                        f"Нарезка {sp.group(1)}" if sp else "Нарезка…")
                continue
            failure = terminal_ffmpeg_error(line)
            if failure and not self._download_failure:
                self._download_failure = failure
            tail.append(line)
            self.log_sig.emit(line)
            low = line.lower()
            if "[download] destination:" in low:
                # Новый поток (например, аудиопоток после видеопотока): сбрасываем
                # монотонную полку _last_pct, чтобы прогресс не залипал на 100%.
                self._last_pct = 0.0
            if not out_fullpath and "has already been downloaded" in low:
                # Файл уже на месте — yt-dlp пропускает скачивание и НЕ печатает
                # after_move (@@PATH@@). Достаём путь из самой строки, иначе
                # «успех без файла» → ложное «файл не найден».
                m = _api.re.search(r"\[download\]\s+(.+?)\s+has already been downloaded", line)
                if m and _api.os.path.exists(m.group(1).strip()):
                    out_fullpath = m.group(1).strip()
            if "[merger]" in low or "[extractaudio]" in low or "merging formats" in low:
                self.progress_sig.emit(iid, 100.0, "Обработка...")

        self._proc.wait()
        return self._proc.returncode, out_fullpath, clean_res_str, list(tail)

    @staticmethod
    def _insert_before_url(cmd: list, extra: list) -> list:
        """Вставляет дополнительные флаги yt-dlp перед URL (и перед '--', если он есть)."""
        if not cmd:
            return list(extra)
        if len(cmd) >= 2 and cmd[-2] == "--":
            return list(cmd[:-2]) + list(extra) + list(cmd[-2:])
        return list(cmd[:-1]) + list(extra) + [cmd[-1]]

    @staticmethod
    def _inject_tiktok_headers(cmd: list, ua: str, header_values) -> list:
        """Копия cmd с добавленным Desktop-UA (Chrome 125) и браузерными
        заголовками TikTok, вставленными ПЕРЕД URL (последний элемент cmd).

        Это ЗАПАСНОЙ режим: первый проход идёт НАТИВНЫМ экстрактором yt-dlp (его
        JS challenge-solver сам ставит правильный UA). Навязывать Chrome-UA на
        первом проходе нельзя — он ломает challenge и yt-dlp падает с «Unable to
        extract universal data for rehydration». UA нужен только если нативный
        путь упёрся в TLS-фингерпринт (пустой ответ → status 0 / JSONDecodeError)."""
        extra = ["--user-agent", ua]
        for h in header_values:
            extra += ["--add-header", h]
        return YtdlpWorker._insert_before_url(cmd, extra)

    @staticmethod
    def _height_from_fmt(fmt: str) -> int:
        """Желаемая высота из строки формата yt-dlp (height<=1080 → 1080)."""
        m = _api.re.search(r"height<=?(\d+)", fmt or "")
        return int(m.group(1)) if m else 720

    def _download_vk_direct(self, media: dict, out_dir: str, iid: str,
                            is_audio_only: bool, start_s, end_s):
        """Качает видео VK по прямой ссылке из API (ffmpeg, без перекодирования).

        Возвращает путь готового файла или "" (тогда вызывающий код откатывается
        на yt-dlp). Прогресс считается по `out_time` ffmpeg относительно длины
        ролика/отрезка."""
        picked = best_mp4(media.get("files") or {})
        if not picked:
            return ""
        quality, media_url = picked
        title = safe_filename(media.get("title") or "", "vk_video")
        start = max(0, int(start_s or 0))
        end = int(end_s) if end_s else None
        if end is not None and end <= start:
            end = None
        e_tag = f"{end}s" if end is not None else "end"
        tag = f" [{start}s-{e_tag}]" if (start or end) else ""
        ext = "m4a" if is_audio_only else "mp4"
        out_path = _api.os.path.join(out_dir, f"{title}{tag}.{ext}")
        # ffmpeg пишет напрямую в конечный файл — при обрыве/СТОПе остался бы
        # битый файл с «готовым» именем, и повторная загрузка сочла бы его
        # скачанным. Поэтому сначала .part, потом атомарная замена.
        root, suffix = _api.os.path.splitext(out_path)
        tmp_path = f"{root}.part{suffix}"

        if _api.os.path.exists(out_path) and not self.c.get("overwrite"):
            self.log_sig.emit(f"VK: файл уже скачан — {out_path}")
            return out_path

        duration = float(media.get("duration") or 0)
        total = float(end - start) if end else max(0.0, duration - start)
        self.log_sig.emit(f"VK: качаю {quality} → {_api.os.path.basename(out_path)}")
        self._enter_download_phase()
        self._last_real_progress = _api.time.time()

        cmd = [
            _api.FFMPEG, "-hide_banner", "-loglevel", "error", "-nostats",
            "-progress", "pipe:1", "-y",
            "-user_agent", VK_USER_AGENT,
            "-headers", "Referer: https://vkvideo.ru/\r\n",
        ]
        # -ss ПЕРЕД -i (input seeking): ffmpeg делает Range-запрос сразу к точке
        # старта, не выкачивая поток с начала ролика.
        if start:
            cmd += ["-ss", str(start)]
        cmd += ["-i", media_url]
        if end:
            cmd += ["-t", str(end - start)]
        if is_audio_only:
            cmd += ["-vn", "-c:a", "copy", tmp_path]
        else:
            cmd += ["-c", "copy", "-movflags", "+faststart", tmp_path]

        if not self.is_running:
            raise Exception("остановлена пользователем")
        self._proc = _api.subprocess.Popen(
            cmd, stdout=_api.subprocess.PIPE, stderr=_api.subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
            creationflags=_api.CREATE_NO_WINDOW, bufsize=1, env=_api.subprocess_env())
        process_guard.assign_to_job(self._proc)
        if not self.is_running:
            stop_process(self._proc)
        _api.threading.Thread(target=self._watchdog, args=(self._proc,), daemon=True).start()

        tail = _api.deque(maxlen=20)
        us_seen = False
        ignored = ("frame=", "fps=", "bitrate=", "total_size=", "out_time=",
                   "out_time_us=", "out_time_ms=", "dup_frames=", "drop_frames=",
                   "speed=", "progress=", "stream_")
        for raw in self._iter_stream_lines(self._proc.stdout):
            if not self.is_running:
                break
            line = raw.strip()
            if not line:
                continue
            # ffmpeg печатает и out_time_us, и out_time_ms (оба в микросекундах) —
            # берём первый, иначе каждый процент приходит дважды.
            m = _api.re.match(r"out_time_us=(\d+)", line)
            if m:
                us_seen = True
            elif not us_seen:
                m = _api.re.match(r"out_time_ms=(\d+)", line)
            if m:
                if total > 0:
                    pct = min(99.0, int(m.group(1)) / 1_000_000 / total * 100.0)
                    self._last_real_progress = _api.time.time()
                    self._last_pct = pct
                    self.progress_sig.emit(iid, pct, "Скачивание…")
                continue
            if line.startswith(ignored):
                continue
            tail.append(line)
        self._proc.wait()
        rc = self._proc.returncode

        if not self.is_running:
            try:
                if _api.os.path.exists(tmp_path):
                    _api.os.remove(tmp_path)
            except Exception:
                pass
            raise Exception("остановлена пользователем")
        if rc != 0 or not _api.os.path.exists(tmp_path):
            detail = tail[-1] if tail else f"ffmpeg rc={rc}"
            try:
                if _api.os.path.exists(tmp_path):
                    _api.os.remove(tmp_path)
            except Exception:
                pass
            raise Exception(detail)
        try:
            size = _api.os.path.getsize(tmp_path)
        except OSError:
            size = 0
        if size <= 0:
            try:
                _api.os.remove(tmp_path)
            except Exception:
                pass
            raise Exception("получен пустой файл")
        try:
            _api.os.replace(tmp_path, out_path)
        except OSError as e:
            raise Exception(f"не удалось сохранить файл: {e}")
        return out_path

    def _postprocess_cdn_file(self, src_path: str, out_dir: str, iid: str,
                              is_audio_only: bool, start_s, end_s, force_kf: bool) -> str:
        """Обрезает и/или извлекает аудио из скачанного CDN-файла через ffmpeg."""
        from pathlib import Path
        from filenames import unique_path

        start = max(0, int(start_s or 0))
        end = int(end_s) if (end_s and int(end_s) > start) else None
        has_range = bool((start and start > 0) or end)
        if not is_audio_only and not has_range:
            return src_path

        base_name, src_ext = _api.os.path.splitext(_api.os.path.basename(src_path))
        e_tag = f"{end}s" if end is not None else "end"
        tag = f" [{start}s-{e_tag}]" if has_range else ""
        out_ext = ".m4a" if is_audio_only else (src_ext or ".mp4")
        out_path = str(unique_path(Path(out_dir) / f"{base_name}{tag}{out_ext}"))
        root, suffix = _api.os.path.splitext(out_path)
        tmp_path = f"{root}.part{suffix}"

        self.progress_sig.emit(iid, 99.0, "Обработка CDN…")

        def _build_cmd(reencode_audio: bool = False) -> list:
            cmd = [_api.FFMPEG, "-hide_banner", "-loglevel", "error", "-y"]
            if start and not (force_kf and not is_audio_only):
                cmd += ["-ss", str(start)]
            cmd += ["-i", src_path]
            if start and force_kf and not is_audio_only:
                cmd += ["-ss", str(start)]
            if end is not None:
                cmd += ["-t", str(end - start)]
            if is_audio_only:
                if reencode_audio:
                    cmd += ["-vn", "-c:a", "aac", "-b:a", "192k", tmp_path]
                else:
                    cmd += ["-vn", "-c:a", "copy", tmp_path]
            elif force_kf and has_range:
                cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", tmp_path]
            else:
                cmd += ["-c", "copy", "-movflags", "+faststart", tmp_path]
            return cmd

        def _run_ffmpeg(cmd: list):
            if not self.is_running:
                raise RuntimeError("Загрузка остановлена пользователем")
            self._proc = _api.subprocess.Popen(
                cmd, stdout=_api.subprocess.PIPE, stderr=_api.subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace",
                creationflags=_api.CREATE_NO_WINDOW, env=_api.subprocess_env())
            process_guard.assign_to_job(self._proc)
            if not self.is_running:
                stop_process(self._proc)
            _out, err = self._proc.communicate()
            return self._proc.returncode, (err or "").strip()

        try:
            rc, err = _run_ffmpeg(_build_cmd(reencode_audio=False))
            if rc != 0 and is_audio_only and self.is_running:
                if _api.os.path.exists(tmp_path):
                    try:
                        _api.os.remove(tmp_path)
                    except OSError:
                        pass
                rc, err = _run_ffmpeg(_build_cmd(reencode_audio=True))
            if not self.is_running:
                raise RuntimeError("Загрузка остановлена пользователем")
            if rc != 0 or not _api.os.path.isfile(tmp_path) or _api.os.path.getsize(tmp_path) <= 0:
                raise RuntimeError(err or f"ffmpeg завершился с кодом {rc}")
            _api.os.replace(tmp_path, out_path)
            if _api.os.path.abspath(src_path) != _api.os.path.abspath(out_path):
                try:
                    _api.os.remove(src_path)
                except OSError:
                    pass
            return out_path
        except Exception:
            if _api.os.path.exists(tmp_path):
                try:
                    _api.os.remove(tmp_path)
                except OSError:
                    pass
            raise

    def run(self):
        iid = self.c.get('iid', '')
        self._iid = iid
        # Старт ВСЕГО задания (а не отдельной попытки): по нему ищем итоговый файл,
        # чтобы найти его, даже если он скачался на ранней попытке, а @@PATH@@ не
        # пришёл (mtime-порог переживает повторы).
        self._job_start_ts = _api.time.time()
        self.progress_sig.emit(iid, 0.0, "Подготовка...")
        cookie_job_path, cookie_is_temp = "", False
        try:
            raw_url = (self.c.get('url') or '').strip()
            if not _api.re.match(r'^https?://\S+', raw_url, _api.re.I):
                raise Exception("Некорректный URL: поддерживаются только ссылки http:// и https://")

            out_dir = _api.os.path.abspath(
                (self.c.get('outdir') or '').strip() or _api.default_download_dir()
            )
            self._out_dir = out_dir
            is_audio_only = bool(self.c.get('audio_only', False))

            # Прямые CDN-ссылки (Instagram fbcdn.net и др.) — по RAW URL, до clean_url
            if _api.is_direct_cdn_video(raw_url):
                start_s = self.c.get('start_s')
                end_s = self.c.get('end_s')
                source_duration = self.c.get('source_duration')
                if source_duration and end_s and end_s >= source_duration:
                    end_s = None
                    self.c['end_s'] = None
                self.log_sig.emit("Определена прямая CDN-ссылка, скачиваю без yt-dlp...")
                self.progress_sig.emit(iid, 1.0, "Загрузка CDN...")
                out_path = _api.download_cdn_direct(
                    raw_url, out_dir, log_fn=self.log_sig.emit,
                    progress_fn=lambda pct, msg: self.progress_sig.emit(iid, pct, msg),
                    is_running=lambda: self.is_running)
                out_path = self._postprocess_cdn_file(
                    out_path, out_dir, iid, is_audio_only,
                    start_s, end_s, bool(self.c.get('force_kf', False)))
                self._expected_audio = True if is_audio_only else None
                media_summary = probe_download(self, out_path, is_audio_only)
                if not self.is_running:
                    raise RuntimeError("Загрузка остановлена пользователем")
                self.progress_sig.emit(iid, 100.0, "Готово")
                self.finished_sig.emit(iid, "Готово", "", out_path, media_summary)
                return

            base = _api.ytdlp_base_cmd()
            if not base:
                raise Exception("yt-dlp не найден. Положите yt-dlp.exe в папку bin рядом с программой.")

            url = _api.clean_url(raw_url)
            if url != raw_url: self.log_sig.emit(f"Ссылка очищена: {raw_url} -> {url}")

            merge = self.c.get('merge') or 'mp4'
            proxy = (self.c.get('proxy') or '').strip()

            # Встроенный плеер Kodik (animego и др. — yt-dlp их не поддерживает):
            # резолвим страницу в прямой m3u8 и качаем уже его.
            kodik = {}
            if not is_audio_only and _api.is_embed_candidate(url):
                want_h = self._height_from_fmt(self.c.get('fmt', ''))
                ep = self.c.get('kodik_episode')
                ep = int(ep) if ep else None
                tr = self.c.get('kodik_translation', '')
                # Резолв Kodik/animego бывает флапающим (AJAX-плеер или сам
                # Kodik временно не отвечает) — как и с TikTok, повтор почти
                # всегда лечит: до 3 попыток с короткой паузой перед сдачей.
                KODIK_MAX = 3
                is_known_embed = _api.is_animego_site(url) or _api.is_dreamerscast_site(url)
                for kodik_try in range(1, KODIK_MAX + 1):
                    net_failed = False
                    try:
                        kodik = _api.resolve_kodik(url, want_height=want_h, proxy=proxy,
                                              episode=ep, translation=tr,
                                              log_fn=self.log_sig.emit,
                                              raise_on_network=True)
                    except TypeError:
                        # Совместимость с тестами/подменённым resolve_kodik без raise_on_network
                        try:
                            kodik = _api.resolve_kodik(url, want_height=want_h, proxy=proxy,
                                                  episode=ep, translation=tr,
                                                  log_fn=self.log_sig.emit)
                        except Exception as e:
                            self.log_sig.emit(f"Kodik resolve error: {e}")
                            kodik = {}
                            net_failed = True
                    except Exception as e:
                        self.log_sig.emit(f"Kodik resolve error: {e}")
                        kodik = {}
                        net_failed = True
                    if kodik or not self.is_running:
                        break
                    # Повторяем только при сетевом исключении или на известных
                    # Kodik/Dream Cast сайтах; «iframe не найден» на обычном сайте
                    # не является временным сбоем.
                    if not net_failed and not is_known_embed:
                        break
                    if kodik_try < KODIK_MAX:
                        self.log_sig.emit(
                            f"Плеер: сбой ответа — повтор {kodik_try}/{KODIK_MAX}…")
                        self._sleep_interruptible(1.5)
            if kodik:
                player = kodik.get('name') or 'Kodik'
                self.log_sig.emit(f"Встроенный плеер {player} → качаю {kodik['height']}p (m3u8)")
                url = kodik['url']
            elif _api.is_animego_site(url):
                # Аниме-сайт без полученного Kodik-плеера: yt-dlp его не качает.
                # Не имитируем «скачивание» (раньше падало в generic → Unsupported
                # URL), а сразу честно сообщаем об ошибке.
                raise Exception("Не удалось получить видео с аниме-сайта: Kodik-плеер не отдал ссылку. "
                                "Проверьте выбор серии/озвучки или повторите позже.")
            elif (_api.is_dreamerscast_site(url)
                  and not url.lower().split("?", 1)[0].endswith((".m3u8", ".mpd"))):
                # Страница Dream Cast без ссылки от плеера — yt-dlp видит только
                # HTML и падает в generic. Сообщаем причину, а не «Unsupported URL».
                raise Exception("Не удалось получить видео с Dream Cast: плеер не отдал ссылку. "
                                "Повторите позже.")

            outtmpl = _api.os.path.join(out_dir, '%(title)s.%(ext)s')

            # download-sections — уникальное имя на каждый отрезок
            section_arg = None
            self._section_dur = None   # длительность отрезка → % прогресса ffmpeg
            self._section_start = None
            self._is_section = False
            start_s = self.c.get('start_s')
            end_s = self.c.get('end_s')
            source_duration = self.c.get('source_duration')
            if source_duration and end_s and end_s >= source_duration:
                end_s = None
                self.c['end_s'] = None
            if start_s is not None or end_s is not None:
                s_val = int(start_s) if start_s else 0
                e_val = int(end_s) if (end_s and end_s > s_val) else None
                if (s_val and s_val > 0) or e_val:
                    section_arg = f"*{s_val}-{e_val if e_val else 'inf'}"
                    self._is_section = True
                    if e_val:
                        self._section_dur = float(e_val - s_val)
                    else:
                        self._section_start = s_val
                        if source_duration and source_duration > s_val:
                            self._section_dur = float(source_duration - s_val)
                    s_tag = f"{s_val}s"
                    e_tag = f"{e_val}s" if e_val else "end"
                    outtmpl = _api.os.path.join(out_dir, f'%(title)s [{s_tag}-{e_tag}].%(ext)s')

            # Для Kodik имя из URL-страницы (иначе yt-dlp возьмёт «720.mp4:hls:manifest»).
            # raw_url — это страница АНИМЕ, одна на все серии, поэтому без номера
            # серии в имени все серии тайтла бьются в один файл: первая скачивается,
            # а любая следующая видит «уже скачано» и молча выходит без файла
            # (rc=0, файла нет — выглядело как случайный сбой скачивания).
            if kodik:
                from urllib.parse import urlparse as _urlparse
                slug = _api.os.path.splitext(_api.os.path.basename(_urlparse(raw_url).path))[0] or "video"
                ep_tag = f" - {ep} серия" if ep else ""
                outtmpl = _api.os.path.join(out_dir, f"{slug}{ep_tag} [{kodik['height']}p].%(ext)s")

            import app_paths as _app_paths
            cmd = base + [
                # Вывод в PIPE читаем как UTF-8; без этого yt-dlp.exe пишет в
                # cp1251 и путь из @@PATH@@ приходит кракозябрами.
                "--encoding", "utf-8",
                *_app_paths.ytdlp_cache_args(),
                "--newline", "--no-playlist", "--no-mtime", "--progress",
                "--socket-timeout", "30", "--windows-filenames",
                "--trim-filenames", "150",
                # Устойчивость к обрывам соединения (DPI/блокировки провайдера, ошибка 10054)
                "--retries", "10", "--fragment-retries", "20",
                "--extractor-retries", "5", "--retry-sleep", "3",
                "-o", outtmpl,
                "--progress-template",
                "download:@@@%(progress._percent_str)s|%(progress._speed_str)s|"
                "%(progress._eta_str)s|%(progress.downloaded_bytes)s|%(progress.total_bytes_estimate)s",
                "--no-simulate",
                # ВАЖНО: --print НЕЯВНО включает --quiet. Из-за этого yt-dlp молчал
                # обо всём, кроме наших @@-строк: ни «[youtube] Extracting URL», ни
                # «[download] Destination», ни WARNING, ни «has already been
                # downloaded». Когда загрузка срывалась без ошибки (rc=0, но файла
                # нет), в лог уходило «вывод пуст — процесс оборвался без единой
                # строки лога» — причина терялась целиком. --no-quiet возвращает
                # обычный вывод; строки прогресса им НЕ дублируются (их формат
                # задан --progress-template).
                "--no-quiet",
                "--print", "before_dl:@@META@@%(thumbnail)s\t%(width)s\t%(height)s\t%(abr)s",
                "--print", "before_dl:@@CHECK@@%(duration)s\t%(vcodec)s\t%(acodec)s",
                "--print", "after_move:@@PATH@@%(filepath)s",
            ]
            if self.c.get('overwrite'):
                cmd += ["--force-overwrites"]

            # Указываем yt-dlp на наш ffmpeg (bundled в bin/) — иначе отдельный
            # процесс yt-dlp не найдёт ffmpeg для склейки/извлечения аудио.
            # ВАЖНО: для нарезки отрезка (--download-sections) подсовываем ОТДЕЛЬНЫЙ
            # ffmpeg 7.x (bin/ffmpeg7) — основной 8.x ломает нарезку (см. FFMPEG7_DIR
            # в config.py и yt-dlp #16546: битый/audio-only отрезок). Для обычных
            # загрузок остаётся основной ffmpeg.
            ffloc = None
            if section_arg and _api.FFMPEG7_DIR:
                ffloc = _api.FFMPEG7_DIR
            elif _api.os.path.isabs(_api.FFMPEG) and _api.os.path.isfile(_api.FFMPEG):
                ffloc = _api.os.path.dirname(_api.FFMPEG)
            if ffloc:
                cmd += ["--ffmpeg-location", ffloc]
                if section_arg and _api.FFMPEG7_DIR:
                    self.log_sig.emit("Отрезок: использую ffmpeg 7.x для нарезки (bin/ffmpeg7).")
                elif section_arg:
                    self.log_sig.emit("ВНИМАНИЕ: ffmpeg 7.x (bin/ffmpeg7) не найден — "
                                      "нарезка отрезка на ffmpeg 8.x может дать битый файл.")

            # Прокси (если задан в настройках вкладки загрузок)
            if proxy:
                cmd += ["--proxy", proxy]
            elif doh_proxy.host_needs_bypass(urlsplit(url).hostname):
                # На этом сайте системный DNS уже подвёл — сразу через DoH.
                cmd += ["--proxy", doh_proxy.proxy_url()]

            # Kodik m3u8 требует Referer на домен плеера
            if kodik and kodik.get('referer'):
                cmd += ["--add-header", f"Referer:{kodik['referer']}"]
                # CDN Kodik троттлит КАЖДОЕ соединение (одиночный поток даёт
                # десятки KiB/s) — сегменты HLS качаем параллельно, а не по
                # одному, иначе загрузка ползёт часами. Прошлый сбой на 32
                # был из-за коллизии имён файлов (см. outtmpl ниже), не из-за
                # числа потоков.
                cmd += ["--concurrent-fragments", "32"]

            audio_lang = (self.c.get('audio') or '').strip()
            if (audio_lang == 'Original'
                    or not _api.re.fullmatch(r'[A-Za-z0-9_-]+', audio_lang)):
                audio_lang = ''

            if is_audio_only:
                # ТОЛЬКО аудио: берём ЧИСТЫЙ аудиопоток (vcodec=none) — иначе на сайтах
                # без отдельной аудиодорожки fallback `best` тащит ВИДЕО. `--audio-format
                # best` сохраняет исходный кодек (m4a→m4a, opus→opus идут БЕЗ
                # перекодирования: быстрее, без потерь, меньше размер) и не упирается в
                # баг самоперемещения 'X.m4a'->'X.m4a' при совпадении форматов.
                audio_fmt = (
                    f"bestaudio[vcodec=none][language={audio_lang}]/"
                    f"bestaudio[language={audio_lang}]/"
                    "bestaudio[vcodec=none]/bestaudio/best"
                    if audio_lang else "bestaudio[vcodec=none]/bestaudio/best"
                )
                cmd += ["-f", audio_fmt,
                        "-x", "--audio-format", "best", "--audio-quality", "0"]
            elif kodik:
                # одиночный m3u8 — берём лучшее из манифеста (качество уже выбрано)
                cmd += ["-f", "best", "--merge-output-format", merge]
            else:
                base_fmt = self.c.get('fmt') or "bestvideo+bestaudio/best"
                if audio_lang:
                    if "+bestaudio" in base_fmt:
                        pref = base_fmt.split("/", 1)[0].replace(
                            "+bestaudio", f"+bestaudio[language={audio_lang}]", 1)
                        fmt_arg = f"{pref}/{base_fmt}"
                    else:
                        fmt_arg = f"bestvideo+bestaudio[language={audio_lang}]/{base_fmt}"
                else:
                    fmt_arg = base_fmt
                cmd += ["-f", fmt_arg, "--merge-output-format", merge]

            # Константы заданы здесь, чтобы _inject_tiktok_headers знал, какой UA и
            # какие заголовки добавлять в запасном Desktop-режиме (см. ниже).
            _is_tiktok = _api.host_matches(url, 'tiktok.com')
            _TIKTOK_UA = (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/125.0.0.0 Safari/537.36"
            )
            _TIKTOK_EXTRA_HEADERS = {
                "Accept-Language:en-US,en;q=0.9",
                "Referer:https://www.tiktok.com/",
                "Accept:text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
                'sec-ch-ua:"Google Chrome";v="125", "Chromium";v="125", "Not.A/Brand";v="24"',
                "sec-ch-ua-mobile:?0",
                'sec-ch-ua-platform:"Windows"',
            }

            if _is_tiktok:
                # TikTok качаем НАТИВНЫМ экстрактором yt-dlp: его JS challenge-solver
                # сам выставляет нужный UA/заголовки и решает challenge. Навязанный
                # Chrome-UA ЛОМАЛ этот путь → «Unable to extract universal data for
                # rehydration» (воспроизведено: с нашим UA — ошибка, без него — успех).
                # Поэтому Desktop-UA здесь НЕ добавляем — он остаётся ЗАПАСНЫМ
                # вариантом ниже (если нативный путь упрётся в TLS-фингерпринт:
                # пустой ответ → status 0 / JSONDecodeError). api_hostname (Mobile
                # API) тоже не трогаем — без подписей X-Gorgon/X-Khronos он даёт RST.
                self.log_sig.emit("TikTok обнаружен: нативный экстрактор yt-dlp (JS challenge-solver)...")

            if _api.host_matches(url, 'youtube.com', 'youtu.be'):
                self.log_sig.emit("YouTube: клиенты default + web_safari (n-challenge через Deno)...")
                if not _api.deno_available():
                    self.log_sig.emit("ВНИМАНИЕ: Deno не найден — YouTube может отдать только 360p. Положите deno.exe в bin.")
                cmd += ["--extractor-args", "youtube:player_client=default,web_safari"]

            if _api.host_matches(url, 'bilibili.com', 'b23.tv'):
                self.log_sig.emit("BiliBili обнаружен: добавляю Referer + User-Agent (фикс HTTP 412 Precondition Failed).")
                cmd += ["--referer", "https://www.bilibili.com/", "--user-agent", _api.USER_AGENT]

            # Куки: domain-specific имеет приоритет над общим UI-полем
            ui_cookie = self.c.get('cookie_path', '').strip()
            c_path = _api.get_cookies_path(url)
            chosen_cookie = None
            if _api.os.path.exists(c_path) and c_path != _api.COOKIE_PATHS['default']:
                chosen_cookie = c_path
                self.log_sig.emit(f"OK: Cookies для {url[:40]}... -> {c_path}")
            elif ui_cookie and _api.os.path.exists(ui_cookie) and _api._cookie_matches_domain(ui_cookie, url):
                chosen_cookie = ui_cookie
                self.log_sig.emit(f"OK: Cookies из настроек: {ui_cookie}")
            elif ui_cookie and _api.os.path.exists(ui_cookie) and not _api._cookie_matches_domain(ui_cookie, url):
                self.log_sig.emit(f"Предупреждение: куки из настроек не подходят для {url[:40]} (пропущены)")
                if _api.os.path.exists(_api.COOKIE_PATHS['default']):
                    chosen_cookie = _api.COOKIE_PATHS['default']
                    self.log_sig.emit(f"OK: Используем общие cookies: {_api.COOKIE_PATHS['default']}")
            elif _api.os.path.exists(_api.COOKIE_PATHS['default']):
                chosen_cookie = _api.COOKIE_PATHS['default']
                self.log_sig.emit(f"OK: Используем общие cookies: {_api.COOKIE_PATHS['default']}")
            if chosen_cookie:
                cookie_job_path, cookie_is_temp = copy_cookies_for_job(chosen_cookie)
                cmd += ["--cookies", cookie_job_path]

            # ── VK: прямой путь через API нового веб-плеера ──────────────────
            # yt-dlp-экстрактор VK упирается в «нужен вход»: старый al_video.php
            # больше не отдаёт данные даже с валидными куками, а новый SPA-плеер
            # берёт их из api.vk.ru/method/video.getByIds. Повторяем путь браузера
            # (headless Chrome + куки) и качаем найденный файл напрямую.
            if not kodik and is_vk_video_url(url):
                media = None
                try:
                    media = resolve_vk_media(url, chosen_cookie or "",
                                             log_fn=self.log_sig.emit)
                except VkResolveError as e:
                    self.log_sig.emit(f"VK: {e} — пробую yt-dlp")
                if not self.is_running:
                    raise Exception("Загрузка остановлена пользователем")
                if media:
                    try:
                        vk_path = self._download_vk_direct(
                            media, out_dir, iid, is_audio_only, start_s, end_s)
                    except Exception as e:
                        if not self.is_running:
                            raise
                        self.log_sig.emit(f"VK: прямая загрузка не удалась ({e}) — пробую yt-dlp")
                        vk_path = ""
                    if vk_path:
                        res = (f"{media['width']}x{media['height']}"
                               if media.get("width") and media.get("height") else "")
                        media_summary = self._media_info_summary(vk_path)
                        self.progress_sig.emit(iid, 100.0, "Готово")
                        self.finished_sig.emit(iid, "Готово", res, vk_path, media_summary)
                        return

            if self.c.get('sub_lang') and self.c['sub_lang'] != 'Выкл':
                cmd += ["--write-subs", "--sub-langs",
                        "all,-live_chat" if self.c['sub_lang'] == 'all' else self.c['sub_lang']]

            if section_arg:
                cmd += ["--download-sections", section_arg]
                # _i applies to BOTH remote inputs. EOF reconnection is deliberately
                # omitted: a normally completed finite video must stop at EOF.
                cmd += ["--downloader-args", "ffmpeg_i:-reconnect 1 -reconnect_streamed 1 "
                        "-reconnect_on_network_error 1 -reconnect_delay_max 5 "
                        "-reconnect_on_http_error 408,429,500,502,503,504 -rw_timeout 30000000",
                        "--downloader-args", "ffmpeg_o:-xerror"]
                # Force KF → точный рез с перекодированием в точках; иначе быстрый
                # рез копированием (по ближайшим ключевым кадрам).
                if not is_audio_only and self.c.get('force_kf'):
                    cmd += ["--force-keyframes-at-cuts"]

            cmd += ["--", url]

            rc, out_fullpath, clean_res_str, tail = self._exec_ytdlp(cmd, iid, is_audio_only)

            # ── TikTok: ДОБИВАЕМСЯ файла повторами процесса ─────────────────────
            # JS-challenge у TikTok НЕСТАБИЛЕН: каждый запуск НЕЗАВИСИМО от UA и
            # cookies (замеры: успех ~50%, в плохие минуты ~17%) либо отдаёт данные,
            # либо страницу-заглушку → «Unable to extract universal data for
            # rehydration» ЛИБО «Unexpected response from webpage request». Внутри
            # одного yt-dlp это НЕ-retryable (--extractor-retries не помогает: сбой
            # «липнет» к процессу — подтверждено), но КАЖДЫЙ НОВЫЙ процесс снова
            # имеет шанс. Встречается и «успех без файла» (rc=0, но after_move/@@PATH@@
            # не пришёл или CDN отдал пусто) — его тоже лечит новый процесс. Поэтому
            # крутим до 20 раз, ПОКА не получим реальный файл. Сбой — на ЭКСТРАКЦИИ
            # (до загрузки): попытки быстрые (~3с) и без .part-файлов.
            def _tt_flaky(lines):
                j = " ".join(lines or []).lower()
                return ("rehydration" in j or "universal data" in j
                        or "unexpected response" in j)
            # Пустой ответ из-за TLS-фингерпринта (status 0 / JSONDecodeError) — это
            # НЕ флапающий challenge; его лечит ТОЛЬКО Desktop-режим (ниже).
            def _tt_tls_block(lines):
                j = " ".join(lines or []).lower()
                return ("status code 0" in j or "failed to parse json" in j
                        or "jsondecodeerror" in j or "expecting value" in j)

            def _resolved():
                """Готовый файл этой загрузки: путь из after_move (@@PATH@@),
                строки 'has already been downloaded' или свежесозданный медиафайл."""
                if rc not in (0, None):
                    return ""
                if out_fullpath and _api.os.path.isfile(out_fullpath):
                    return out_fullpath
                return self._find_recent_output(out_dir)

            TT_MAX = 20
            tt_try = 0
            # Повторяем, ПОКА нет готового файла И сбой лечится повтором: флапающий
            # challenge ЛИБО «успех без файла» (rc=0/None, но файла нет).
            while (_is_tiktok and self.is_running and not _resolved()
                   and (_tt_flaky(tail) or rc in (0, None)) and tt_try < TT_MAX):
                tt_try += 1
                self.log_sig.emit(
                    f"TikTok: нестабильный ответ сервера — повтор {tt_try}/{TT_MAX}…")
                # pct=0 → строка показывает прогресс повторов, но размер/таскбар не
                # выглядят как идущая загрузка (это всё ещё извлечение).
                self.progress_sig.emit(iid, 0.0, f"Повтор {tt_try}/{TT_MAX}…")
                # Бэкофф: первые попытки — без пауз (обычную флапу ловим быстро),
                # дальше короткая пауза. Учащённый долбёж только продлевает
                # троттлинг TikTok; пауза даёт ограничению «остыть».
                if tt_try > 3:
                    self._sleep_interruptible(2.0)
                    if not self.is_running:
                        break
                rc, out_fullpath, clean_res_str, tail = self._exec_ytdlp(
                    cmd, iid, is_audio_only)

            # Desktop Browser (Chrome 125 UA + браузерные заголовки) — ТОЛЬКО для
            # TLS-блокировки. Для флапающего challenge он ВРЕДЕН: навязанный Chrome-UA
            # ломает challenge и даёт HTTP 403 (воспроизведено), поэтому на _tt_flaky
            # его НЕ запускаем.
            if (_is_tiktok and self.is_running and not _resolved()
                    and _tt_tls_block(tail) and not _tt_flaky(tail)):
                self.log_sig.emit(
                    "TikTok fallback: режим Desktop Browser (Chrome 125 / Windows 11)…")
                cmd_fallback = self._inject_tiktok_headers(
                    cmd, _TIKTOK_UA, _TIKTOK_EXTRA_HEADERS)
                rc, out_fullpath, clean_res_str, tail = self._exec_ytdlp(
                    cmd_fallback, iid, is_audio_only)

            # Если clean_url срезал query-параметры (например ?token=...) и сервер
            # ответил 401/403 — повторяем с исходной ссылкой.
            if (self.is_running and url != raw_url and not kodik
                    and not _resolved()
                    and _api.re.search(
                        r"HTTP Error 40[13]|\b40[13]\b|Forbidden|Unauthorized",
                        " ".join(tail), _api.re.I)):
                self.log_sig.emit(
                    "HTTP 401/403 на очищенной ссылке — повтор с исходной ссылкой (с параметрами)…")
                url = raw_url
                cmd = list(cmd[:-1]) + [raw_url]
                rc, out_fullpath, clean_res_str, tail = self._exec_ytdlp(
                    cmd, iid, is_audio_only)

            # Ошибка проверки TLS-сертификата: повторяем с --no-check-certificate
            # ТОЛЬКО если пользователь явно включил опцию в настройках, и ОБЯЗАТЕЛЬНО
            # убираем --cookies, чтобы не отправлять сессионные куки при подмене сертификата.
            if (self.is_running and "--no-check-certificate" not in cmd
                    and not _resolved() and is_ssl_error(" ".join(tail))):
                if self.c.get("allow_insecure_tls"):
                    self.log_sig.emit(
                        "ВНИМАНИЕ: ошибка проверки TLS-сертификата — повтор без проверки "
                        "(--no-check-certificate, cookies отключены для безопасности)…")
                    cmd = self._insert_before_url(
                        strip_cookies_arg(cmd), ["--no-check-certificate"])
                    rc, out_fullpath, clean_res_str, tail = self._exec_ytdlp(
                        cmd, iid, is_audio_only)
                else:
                    self.log_sig.emit(
                        "ВНИМАНИЕ: ошибка проверки TLS-сертификата. Автоповтор без проверки TLS "
                        "отключён для защиты cookies (при необходимости включите в Настройках → Основное).")

            # DNS провайдера не отдал адрес (подмена/блокировка: getaddrinfo
            # 11001/11003), хотя сам сайт доступен. Повторяем через локальный
            # прокси, который резолвит хосты по DNS-over-HTTPS.
            if (self.is_running and not proxy and "--proxy" not in cmd
                    and not _resolved() and doh_proxy.is_dns_error(" ".join(tail))):
                host = urlsplit(url).hostname or ""
                self.log_sig.emit(f"DNS провайдера не отдаёт адрес {host} — "
                                  "повтор через DNS-over-HTTPS (1.1.1.1)…")
                doh_proxy.remember_host(host)
                cmd = self._insert_before_url(cmd, ["--proxy", doh_proxy.proxy_url()])
                rc, out_fullpath, clean_res_str, tail = self._exec_ytdlp(
                    cmd, iid, is_audio_only)

            out_fullpath, clean_res_str, media_summary = verified_download(
                self, cmd, iid, is_audio_only,
                (rc, out_fullpath, clean_res_str, tail))

            try: self._cleanup_partials(out_dir, out_fullpath)
            except Exception: pass
            self.progress_sig.emit(iid, 100.0, "Готово")
            self.finished_sig.emit(iid, "Готово", clean_res_str or "", out_fullpath, media_summary)

        except Exception as e:
            err_msg = str(e)
            if "остановлена пользователем" in err_msg:
                self.error_sig.emit(iid, "Остановлено")
                self.log_sig.emit("Загрузка отменена.")
            else:
                self.error_sig.emit(iid, err_msg)
                self.log_sig.emit(f"Ошибка: {err_msg}")
            self._emit_hints(err_msg)
        finally:
            remove_temp_cookie(cookie_job_path, cookie_is_temp)

    def _cleanup_partials(self, out_dir, final_path):
        """Удаляет осиротевшие промежуточные файлы (.part/.ytdl/.fdash/.fhls) от
        неудачных попыток формата (напр. DASH-таймаут на VK), чтобы рядом с
        итоговым видео не оставался .part. Скоупится строго по полному stem
        итогового файла (+ '.'), чтобы не задеть параллельные загрузки с общим
        началом названия."""
        try:
            final = _api.os.path.basename(final_path)
            stem, _ = _api.os.path.splitext(final)
            if not stem:
                return
            prefix = stem + "."
            for name in _api.os.listdir(out_dir):
                if name == final:
                    continue
                low = name.lower()
                is_partial = (low.endswith(".part") or low.endswith(".ytdl")
                              or low.endswith(".incomplete") or ".incomplete-" in low
                              or ".fdash" in low or ".fhls" in low)
                if is_partial and name.startswith(prefix):
                    try: _api.os.remove(_api.os.path.join(out_dir, name))
                    except Exception: pass
        except Exception:
            pass

    def _parse_progress(self, payload):
        try:
            parts = payload.split("|")
            pct_str = parts[0].strip().rstrip("%")
            pct = float(pct_str) if pct_str and pct_str != "NA" else 0.0
            speed = parts[1].strip() if len(parts) > 1 else ""
            eta = parts[2].strip() if len(parts) > 2 else ""
            downloaded = parts[3].strip() if len(parts) > 3 else ""
            total = parts[4].strip() if len(parts) > 4 else ""
            if (not total or total == "NA") and downloaded not in ("", "NA"):
                try: msg = f"{speed} (Скачано: {_api.human_size(int(downloaded))})"
                except Exception: msg = speed
            else:
                msg = f"{speed} ETA: {eta}"
            # С параллельными фрагментами (--concurrent-fragments) yt-dlp
            # периодически пересчитывает total_bytes_estimate по среднему
            # размеру уже скачанных сегментов — процент от этого может
            # временно проседать, хотя реально скачанные байты не уменьшаются.
            # Не даём прогресс-бару идти назад.
            pct = max(pct, self._last_pct)
            self._enter_download_phase()  # реальный кадр прогресса = загрузка идёт
            self._last_real_progress = _api.time.time()
            self._last_pct = pct
            self.progress_sig.emit(self._iid, pct, msg)
        except Exception:
            pass

    _MEDIA_EXTS = (".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi", ".flv",
                   ".ts", ".m4a", ".mp3", ".opus", ".ogg", ".aac", ".wav", ".3gp")

    def _find_recent_output(self, out_dir):
        """Фолбэк, когда yt-dlp не напечатал итоговый путь. Берём ТОЛЬКО
        медиафайл, изменённый в ходе ЭТОГО задания (mtime ≥ старта задания, не
        отдельной попытки — иначе файл с ранней попытки «пропадает» при повторах),
        чтобы не подхватить чужой файл из папки (напр. .siq)."""
        try:
            floor = getattr(self, "_job_start_ts", None)
            if floor is None:
                floor = getattr(self, "_dl_start_ts", 0)
            floor -= 2
            cands = [
                _api.os.path.join(out_dir, fn) for fn in _api.os.listdir(out_dir)
                if _api.os.path.isfile(_api.os.path.join(out_dir, fn))
                and fn.lower().endswith(self._MEDIA_EXTS)
                and _api.os.path.getmtime(_api.os.path.join(out_dir, fn)) >= floor
            ]
            if cands:
                return max(cands, key=_api.os.path.getmtime)
        except Exception:
            pass
        return ""

    def _emit_hints(self, err_msg):
        low = err_msg.lower()
        if is_network_error(err_msg):
            self.log_sig.emit("СОВЕТ: Сетевое соединение оборвалось или сервер не ответил.")
            self.log_sig.emit(network_hint())
            return
        if "Sign in to confirm" in err_msg or "not a bot" in err_msg:
            self.log_sig.emit("СОВЕТ: YouTube требует «не бот» — куки без данных входа.")
            self.log_sig.emit("  Экспортируйте куки залогиненного YouTube (нужны LOGIN_INFO, __Secure-1PSID, SID, SAPISID).")
        elif ("[youtube]" in low and (
                "n challenge solving failed" in low
                or "signature solving failed" in low
                or "[jsc]" in low
                or "the page needs to be reloaded" in low)):
            self.log_sig.emit(
                "СОВЕТ (YouTube): устаревший yt-dlp не смог решить JS-challenge "
                "нового плеера YouTube.")
            self.log_sig.emit(
                "  Нажмите «Обновить yt-dlp» в настройках программы (или обновите "
                "bin/yt-dlp.exe командой `yt-dlp --update-to nightly`).")
        elif ("[vk]" in low or "vkvideo" in low) and (
                "registered users" in low or "login required" in low):
            self.log_sig.emit(
                "СОВЕТ (VK): новый веб-плеер VK не отдаёт видео старому API "
                "(al_video.php), поэтому yt-dlp его не поддерживает. "
                "Прямой путь через браузер тоже не сработал.")
            self.log_sig.emit(
                "  Проверьте: cookies.txt содержит remixsid залогиненного VK, "
                "установлен Chrome или Edge, страница видео открывается в браузере.")

    # Добавить ПЕРЕД блоком: elif "Forbidden" in err_msg or "403" in err_msg:
        elif ("tiktok" in low and (
                "status code 0" in low or
                "failed to parse json" in low or
                "video not available" in low)):
            self.log_sig.emit(
                "СОВЕТ (TikTok status 0 / JSONDecodeError): сервер TikTok оборвал соединение "
                "до отправки ответа — это TLS-fingerprint или rate-limit блокировка."
            )
            self.log_sig.emit(
                "  Варианты решения:\n"
                "  1) Обновите cookies_tiktok.txt — авторизованные куки снижают агрессивность "
                "rate-limit (нужны sessionid, tt_csrf_token, ttwid).\n"
                "  2) Включите VPN/прокси — смена IP часто снимает бан по rate-limit.\n"
                "  3) Обновите yt-dlp: pip install -U yt-dlp  (экстрактор TikTok меняется часто)."
            )

        elif ("tiktok" in low and ("unexpected response" in low
                                   or "rehydration" in low or "universal data" in low)):
            self.log_sig.emit(
                "СОВЕТ: TikTok временно ограничил запросы (anti-bot/throttling) — это НЕ "
                "ошибка программы, а защита сайта после частых обращений.")
            self.log_sig.emit(
                "  Подождите 2–5 минут и повторите — после паузы обычно качается с "
                "1–2 попытки. Ускорить помогает VPN/смена IP. Долбить подряд не нужно: "
                "это только продлевает ограничение.")
        elif "[rutube]" in low and "options json" in low and "404" in low:
            # Rutube на гео-блок отвечает 404 на play/options (blocking_rule).
            self.log_sig.emit(
                "СОВЕТ (Rutube): видео закрыто для вашей страны (гео-блок, часто «только РФ»). "
                "Укажите в поле «Прокси» прокси с российским IP, например "
                "socks5h://127.0.0.1:ПОРТ от VPN-клиента с российским сервером.")
        elif doh_proxy.is_dns_error(err_msg):
            self.log_sig.emit(
                "СОВЕТ: DNS не отдал адрес сайта даже через DNS-over-HTTPS. "
                "Проверьте подключение к интернету или укажите прокси.")
        elif "Forbidden" in err_msg or _api.re.search(r"HTTP Error 403|\b403\b", err_msg):
            u = self.c.get("url", "")
            if _api.host_matches(u, "tiktok.com"):
                self.log_sig.emit("СОВЕТ: 403 на TikTok. Удалите/переименуйте cookies_tiktok.txt.")
            elif _api.host_matches(u, "fbcdn.net", "instagram.com", "cdninstagram.com"):
                self.log_sig.emit("СОВЕТ: 403 на Instagram CDN. Ссылка устарела — откройте видео заново.")
            else:
                self.log_sig.emit("СОВЕТ: 403 Forbidden. Возможно, нужны куки или ссылка устарела.")
        elif "Precondition Failed" in err_msg or _api.re.search(r"HTTP Error 412|\b412\b", err_msg):
            u = self.c.get("url", "")
            if _api.host_matches(u, "bilibili.com", "b23.tv"):
                self.log_sig.emit("СОВЕТ: 412 на BiliBili — их анти-бот (риск-контроль) режет playurl для гостей.")
                self.log_sig.emit("  Нужны cookies залогиненного аккаунта (SESSDATA). Войдите на bilibili.com в браузере, "
                                  "экспортируйте cookies.txt и укажите его в поле «Cookies» (или положите cookies_bilibili.txt в папку настроек).")
            else:
                self.log_sig.emit("СОВЕТ: 412 Precondition Failed — сайт отклонил запрос. Часто помогают cookies залогиненного аккаунта.")


YtdlpWorker.__module__ = _api.__name__
_api.YtdlpWorker = YtdlpWorker

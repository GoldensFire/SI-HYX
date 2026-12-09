# -*- coding: utf-8 -*-
# SI-HYX — Copyright (C) 2026 GoldensFire; GNU GPL v3 or later.
# See LICENSE and the public module for attribution and API.
"""Извлечение дорожки субтитров в фоне. Public namespace: edit_tab_workers."""
import edit_tab_workers as _api


# Выше этого порога полное чтение контейнера ощутимо (секунды–десятки секунд на
# больших MKV): сначала быстро извлекаем окно вокруг плейхеда (~100–250 мс), а
# целиком дорожку дочитываем следом в фоне.
_SUB_FAST_MIN_BYTES = 32 * 1024 * 1024
_SUB_WIN_BACK_S = 10.0
_SUB_WIN_AHEAD_S = 30.0


def _sub_file_key(src, *extra):
    try:
        st = _api.os.stat(src)
        return (_api.os.path.normcase(_api.os.path.abspath(str(src))),
                st.st_size, st.st_mtime_ns, *extra)
    except (OSError, ValueError):
        return None


def _is_large_file(src) -> bool:
    try:
        return _api.os.path.getsize(src) >= _SUB_FAST_MIN_BYTES
    except OSError:
        return False


def _sub_window_bounds(around_s: float):
    pos = max(0.0, float(around_s))
    return max(0.0, pos - _SUB_WIN_BACK_S), pos + _SUB_WIN_AHEAD_S


class _SubCache:
    """Ограниченный потокобезопасный LRU-кэш полностью извлечённых дорожек."""

    def __init__(self, max_items=16):
        self._max = max(1, int(max_items))
        self._data = _api.collections.OrderedDict()
        self._lock = _api.threading.Lock()

    def get(self, key):
        if key is None:
            return None
        with self._lock:
            if key not in self._data:
                return None
            self._data.move_to_end(key)
            return self._data[key]

    def put(self, key, value):
        if key is None or value is None:
            return
        with self._lock:
            self._data[key] = value
            self._data.move_to_end(key)
            while len(self._data) > self._max:
                self._data.popitem(last=False)


class _SubExtractBase(_api.QThread):
    """Общая база фоновых извлекателей субтитров с отменяемым ffmpeg."""

    def __init__(self, src, sub_index, token, around_s=None, window_only=False):
        super().__init__()
        self.src = str(src)
        self.sub_index = int(sub_index)
        self.token = int(token)
        self.around_s = None if around_s is None else max(0.0, float(around_s))
        self.window_only = bool(window_only)
        self._stopped = False
        self._proc = None
        self._proc_lock = _api.threading.Lock()

    def stop(self):
        self._stopped = True
        with self._proc_lock:
            proc = self._proc
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass

    def _run_ffmpeg(self, cmd, timeout=180, capture_stdout=True):
        if self._stopped:
            return None if capture_stdout else False
        kw = {'creationflags': _api.CREATE_NO_WINDOW} if _api.os.name == 'nt' else {}
        proc = None
        try:
            proc = _api.subprocess.Popen(
                cmd,
                stdin=_api.subprocess.DEVNULL,
                stdout=_api.subprocess.PIPE if capture_stdout else _api.subprocess.DEVNULL,
                stderr=_api.subprocess.DEVNULL,
                **kw,
            )
            with self._proc_lock:
                self._proc = proc
            if self._stopped:
                try:
                    proc.kill()
                except Exception:
                    pass
                return None if capture_stdout else False
            if capture_stdout:
                out, _ = proc.communicate(timeout=timeout)
                if self._stopped:
                    return None
                return out
            proc.wait(timeout=timeout)
            return (not self._stopped) and proc.returncode == 0
        except Exception:
            if proc is not None:
                try:
                    proc.kill()
                except Exception:
                    pass
            return None if capture_stdout else False
        finally:
            with self._proc_lock:
                self._proc = None
            if proc is not None:
                try:
                    proc.wait(timeout=2)
                except Exception:
                    pass


_SRT_CACHE = _SubCache(max_items=16)


class SubtitleExtractor(_SubExtractBase):
    """Извлекает выбранную текстовую дорожку субтитров в SRT и парсит её —
    в фоне, чтобы не подвешивать GUI. На больших файлах сначала быстро отдаёт
    окно вокруг плейхеда (partial), затем дочитывает весь файл (done)."""
    done = _api.pyqtSignal(int, object)                   # (token, cues|None)
    partial = _api.pyqtSignal(int, object, float, float)  # (token, cues, w0, w1)

    def _extract_window(self, w0, w1):
        cmd = [
            _api.FFMPEG, "-nostdin", "-v", "error",
            "-ss", f"{w0:.3f}", "-i", self.src,
            "-to", f"{w1:.3f}",
            "-vn", "-an", "-dn", "-map", f"0:s:{self.sub_index}",
            "-copyts", "-f", "srt", "-",
        ]
        raw = self._run_ffmpeg(cmd, timeout=30, capture_stdout=True)
        if raw is None or self._stopped:
            return None
        return _api._parse_srt(raw.decode("utf-8", errors="replace")) if raw else []

    def run(self):
        cues = None
        try:
            ext = _api.os.path.splitext(self.src)[1].lower()
            if self.sub_index == 0 and ext == '.srt':
                # Внешний SRT читаем сами: ffmpeg считает его UTF-8 и
                # заменяет кириллицу из cp1251 на «» (см. read_subtitle_text).
                cues = _api._parse_srt(_api.read_subtitle_text(self.src))
                if not self._stopped:
                    self.done.emit(self.token, cues)
                return

            is_ext_ass = self.sub_index == 0 and ext in ('.ass', '.ssa')
            cache_key = (None if (self.window_only or is_ext_ass)
                         else _sub_file_key(self.src, self.sub_index))
            cached = _SRT_CACHE.get(cache_key)
            if cached is not None:
                if not self._stopped:
                    self.done.emit(self.token, list(cached))
                return

            if (not is_ext_ass and self.around_s is not None
                    and (self.window_only or _is_large_file(self.src))):
                w0, w1 = _sub_window_bounds(self.around_s)
                win_cues = self._extract_window(w0, w1)
                if win_cues is not None and not self._stopped:
                    self.partial.emit(self.token, win_cues, w0, w1)
                if self.window_only or self._stopped:
                    return

            cmd = [_api.FFMPEG, "-nostdin", "-v", "error"]
            if is_ext_ass:
                # Внешний ASS/SSA в cp1251: без sub_charenc ffmpeg либо
                # отказывается его читать, либо заменяет кириллицу на «».
                try:
                    cmd += ["-sub_charenc", _api.subtitle_text_encoding(self.src)]
                except Exception:
                    pass
            cmd += ["-i", self.src, "-vn", "-an", "-dn",
                    "-map", f"0:s:{self.sub_index}", "-f", "srt", "-"]
            raw = self._run_ffmpeg(cmd, timeout=180, capture_stdout=True)
            if raw and not self._stopped:
                cues = _api._parse_srt(raw.decode("utf-8", errors="replace"))
                if cues:
                    _SRT_CACHE.put(cache_key, tuple(cues))
        except Exception:
            cues = None
        if not self._stopped and not self.window_only:
            self.done.emit(self.token, cues)


SubtitleExtractor.__module__ = _api.__name__
_api.SubtitleExtractor = SubtitleExtractor

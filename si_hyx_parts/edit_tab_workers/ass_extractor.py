# -*- coding: utf-8 -*-
# SI-HYX — Copyright (C) 2026 GoldensFire; GNU GPL v3 or later.
# See LICENSE and the public module for attribution and API.
"""AssExtractor. Public namespace: edit_tab_workers."""
import edit_tab_workers as _api
from si_hyx_parts.edit_tab_workers.subtitle_extractor import (
    _SubCache, _SubExtractBase, _is_large_file, _sub_file_key,
    _sub_window_bounds,
)


_ASS_CACHE = _SubCache(max_items=12)


class AssExtractor(_SubExtractBase):
    """Извлекает выбранную дорожку субтитров в .ass (для рендера через libass) —
    в фоне. Эмитит (token, путь_к_ass|None). На больших файлах сначала быстро
    отдаёт окно вокруг плейхеда (partial), затем дочитывает весь файл (done).
    post(path) — доводка готового файла в том же потоке (холст mov_text, см.
    subtitle_style.fit_canvas_file)."""
    done = _api.pyqtSignal(int, object)                   # (token, ass_path|None)
    partial = _api.pyqtSignal(int, object, float, float)  # (token, ass_path, w0, w1)

    def __init__(self, src, sub_index, token, post=None,
                 around_s=None, window_only=False):
        super().__init__(src, sub_index, token,
                         around_s=around_s, window_only=window_only)
        self.post = post

    @staticmethod
    def _write_temp_bytes(data: bytes):
        tf = _api.tempfile.NamedTemporaryFile(delete=False, suffix=".ass")
        out = tf.name
        try:
            tf.write(data)
        finally:
            tf.close()
        return out

    def _extract_window(self, w0, w1):
        cmd = [
            _api.FFMPEG, "-nostdin", "-v", "error",
            "-ss", f"{w0:.3f}", "-i", self.src,
            "-to", f"{w1:.3f}",
            "-vn", "-an", "-dn", "-map", f"0:s:{self.sub_index}",
            "-copyts", "-c:s", "ass", "-f", "ass", "-",
        ]
        raw = self._run_ffmpeg(cmd, timeout=30, capture_stdout=True)
        if not raw or self._stopped:
            return None
        tmp = None
        try:
            tmp = self._write_temp_bytes(raw)
            if self.post is not None and not self._stopped:
                self.post(tmp)
            if self._stopped:
                try:
                    _api.os.remove(tmp)
                except OSError:
                    pass
                return None
            return tmp
        except Exception:
            if tmp:
                try:
                    _api.os.remove(tmp)
                except OSError:
                    pass
            return None

    def run(self):
        out = None
        try:
            ext = _api.os.path.splitext(self.src)[1].lower()
            is_ext_ass = self.sub_index == 0 and ext in ('.ass', '.ssa')
            if is_ext_ass:
                # Внешний ASS/SSA бывает в cp1251: ffmpeg читает его как UTF-8
                # и портит кириллицу. Декодируем сами и отдаём libass
                # уже UTF-8 — стили, теги и события не меняются.
                text = _api.read_subtitle_text(self.src)
                if text and not self._stopped:
                    out = self._write_temp_bytes(text.encode("utf-8"))
                    if self.post is not None and not self._stopped:
                        self.post(out)
                if self._stopped and out:
                    try:
                        _api.os.remove(out)
                    except OSError:
                        pass
                    return
                if not self._stopped:
                    self.done.emit(self.token, out)
                return

            cache_key = (None if self.window_only
                         else _sub_file_key(self.src, self.sub_index,
                                            bool(self.post)))
            cached = _ASS_CACHE.get(cache_key)
            if cached is not None:
                if not self._stopped:
                    out = self._write_temp_bytes(cached)
                    self.done.emit(self.token, out)
                return

            if (self.around_s is not None
                    and (self.window_only or _is_large_file(self.src))):
                w0, w1 = _sub_window_bounds(self.around_s)
                win_path = self._extract_window(w0, w1)
                if not self._stopped:
                    self.partial.emit(self.token, win_path, w0, w1)
                elif win_path:
                    try:
                        _api.os.remove(win_path)
                    except OSError:
                        pass
                if self.window_only or self._stopped:
                    return

            tf = _api.tempfile.NamedTemporaryFile(delete=False, suffix=".ass")
            out = tf.name
            tf.close()
            cmd = [_api.FFMPEG, "-nostdin", "-y", "-v", "error", "-i", self.src,
                   "-vn", "-an", "-dn", "-map", f"0:s:{self.sub_index}",
                   "-c:s", "ass", out]
            ok = self._run_ffmpeg(cmd, timeout=180, capture_stdout=False)
            if (not ok or self._stopped
                    or not (_api.os.path.exists(out) and _api.os.path.getsize(out) > 0)):
                try:
                    _api.os.remove(out)
                except OSError:
                    pass
                out = None
            else:
                if self.post is not None and not self._stopped:
                    self.post(out)
                if self._stopped:
                    try:
                        _api.os.remove(out)
                    except OSError:
                        pass
                    return
                try:
                    with open(out, "rb") as f:
                        _ASS_CACHE.put(cache_key, f.read())
                except OSError:
                    pass
        except Exception:
            if out:
                try:
                    _api.os.remove(out)
                except OSError:
                    pass
            out = None
        if not self._stopped and not self.window_only:
            self.done.emit(self.token, out)


AssExtractor.__module__ = _api.__name__
_api.AssExtractor = AssExtractor


class _SeekThumbnailer(_api.QThread):
    """Фоновый извлекатель кадров для превью полосы воспроизведения. Держит одну
    «целевую» позицию; пока идёт извлечение, новые запросы лишь обновляют цель
    (промежуточные отбрасываются — на быстром движении мыши не копится очередь)."""
    ready = _api.pyqtSignal(object, object)   # (файл, quantized_sec), QImage

    def __init__(self):
        super().__init__()
        self._src = None
        self._pending = None
        self._stop = False
        self._cond = _api.threading.Condition()

    def set_source(self, src):
        with self._cond:
            self._src = str(src) if src else None
            self._pending = None

    def request(self, sec, src=None):
        """Кадр в sec файла src (None — файла set_source): у проекта «Монтажа»
        кадры полосы идут из разных файлов."""
        with self._cond:
            self._pending = (float(sec), str(src) if src else None)
            self._cond.notify()

    def stop(self):
        with self._cond:
            self._stop = True
            self._cond.notify()

    def run(self):
        while True:
            with self._cond:
                while self._pending is None and not self._stop:
                    self._cond.wait()
                if self._stop:
                    return
                sec, src = self._pending
                src = src or self._src
                self._pending = None
            if src is None:
                continue
            img = self._extract(src, sec)
            if img is not None and not img.isNull():
                self.ready.emit((src, sec), img)

    @staticmethod
    def _extract(src, sec):
        try:
            # Скорость превью важнее точности кадра, поэтому жертвуем качеством:
            #   -noaccurate_seek — прыжок СРАЗУ на ближайший ключевой кадр, без
            #     декодирования от него до точной позиции (главный источник
            #     задержки при наведении);
            #   -probesize/-analyzeduration — короткий анализ входа (не сканируем
            #     весь файл ради одного кадра);
            #   scale=160 + -q:v 8 — мелкий кадр пониженного качества кодируется и
            #     передаётся через pipe быстрее.
            cmd = [_api.FFMPEG, "-nostdin",
                   "-probesize", "2M", "-analyzeduration", "0",
                   "-noaccurate_seek", "-ss", f"{max(0.0, sec):.3f}",
                   "-i", str(src), "-frames:v", "1", "-an", "-sn",
                   "-vf", "scale=160:-2", "-q:v", "8", "-threads", "1",
                   "-f", "image2pipe", "-vcodec", "mjpeg", "-"]
            pr = _api.subprocess.run(cmd, capture_output=True,
                                creationflags=_api.CREATE_NO_WINDOW, timeout=8)
            if pr.returncode == 0 and pr.stdout:
                im = _api.QImage.fromData(pr.stdout, "JPG")
                return im
        except Exception:
            pass
        return None


_SeekThumbnailer.__module__ = _api.__name__
_api._SeekThumbnailer = _SeekThumbnailer

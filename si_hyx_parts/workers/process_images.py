# -*- coding: utf-8 -*-
# SI-HYX — Copyright (C) 2026 GoldensFire; GNU GPL v3 or later.
# See LICENSE and the public module for attribution and API.
"""Обработка: картинки и AVIF с подбором качества под предел размера."""
import workers as _api


class ProcessImagesMixin:
    """Обработка: картинки и AVIF с подбором качества под предел размера."""

    @staticmethod
    def _pil_has_alpha(im) -> bool:
        """True только если в уже открытом PIL.Image есть реальная прозрачность."""
        if im.mode == 'P' and 'transparency' in im.info:
            return True
        if im.mode in ('LA', 'PA', 'La', 'RGBa'):
            return True
        if im.mode == 'RGBA':
            return im.getchannel('A').getextrema()[0] < 255
        return False

    @staticmethod
    def _is_animated_pil(im) -> bool:
        """True только для действительно анимированных форматов (GIF/APNG/WebP/…).
        MPO (multi-picture JPEG с камер и телефонов) и ICO не считаются анимацией."""
        if getattr(im, 'n_frames', 1) <= 1:
            return False
        fmt = (getattr(im, 'format', None) or '').upper()
        if fmt in ('MPO', 'JPEG', 'JPG', 'ICO'):
            return False
        return bool(getattr(im, 'is_animated', True))

    @staticmethod
    def _normalize_16bit_pil(im):
        """16-битный серый (I;16/I) → 8-битный L без обрезки в белый."""
        if im.mode.startswith('I;16'):
            return im.point(lambda x: x * (1 / 256)).convert('L')
        if im.mode == 'I':
            lo, hi = im.getextrema()
            if hi > 255:
                scale = 255.0 / max(1, hi - lo)
                return im.point(lambda x, _lo=lo, _sc=scale: (x - _lo) * _sc).convert('L')
            return im.convert('L')
        return im

    @staticmethod
    def _commit_output_file(src_tmp: str, out_path: str):
        """Атомарно переносит готовый временный файл в out_path через временный
        файл в целевой папке + os.replace. Если копирование сорвётся (другой
        диск, нет места), исходный out_path остаётся нетронутым."""
        if not (_api.os.path.exists(src_tmp) and _api.os.path.getsize(src_tmp) > 0):
            raise Exception("Результат конвертации пуст или не создан.")
        out_dir = _api.os.path.dirname(_api.os.path.abspath(out_path)) or "."
        ext = _api.os.path.splitext(out_path)[1]
        staged = _api.os.path.join(out_dir, f".sihyx_tmp_{_api.uuid.uuid4().hex}{ext}")
        try:
            _api.shutil.copy2(src_tmp, staged)
            if not (_api.os.path.exists(staged) and _api.os.path.getsize(staged) > 0):
                raise Exception("Не удалось записать итоговый файл (пустой файл).")
            _api.os.replace(staged, out_path)
        except Exception:
            try:
                if _api.os.path.exists(staged):
                    _api.os.remove(staged)
            except Exception:
                pass
            raise
        try:
            if _api.os.path.exists(src_tmp):
                _api.os.remove(src_tmp)
        except Exception:
            pass

    @staticmethod
    def _save_pil_atomic(img, out_path: str, **save_kw):
        """Сохраняет PIL.Image во временный файл рядом с out_path и атомарно
        подменяет через os.replace — исходник не портится при ошибке записи."""
        out_dir = _api.os.path.dirname(_api.os.path.abspath(out_path)) or "."
        ext = _api.os.path.splitext(out_path)[1]
        staged = _api.os.path.join(out_dir, f".sihyx_tmp_{_api.uuid.uuid4().hex}{ext}")
        try:
            img.save(staged, **save_kw)
            if not (_api.os.path.exists(staged) and _api.os.path.getsize(staged) > 0):
                raise Exception("Не удалось сохранить изображение (пустой файл).")
            _api.os.replace(staged, out_path)
        except Exception:
            try:
                if _api.os.path.exists(staged):
                    _api.os.remove(staged)
            except Exception:
                pass
            raise

    def _search_quality_under_limit(self, save_to_tmp, limit_kb, passes, q_lo=10, q_hi=95,
                                    on_pass=None, cancel_check=None, return_best_file=False):
        """Бинарный поиск макс. quality (q_lo..q_hi), при котором размер файла ≤ limit_kb.
        save_to_tmp(q) -> путь к временному файлу.
        passes — число проб (1..8). on_pass(n, total) — колбэк прогресса подбора.
        При return_best_file=False возвращает выбранное quality (int) и удаляет все
        временные файлы. При return_best_file=True возвращает
        (chosen_q, best_tmp, best_size_kb, found), сохраняя лучший временный файл
        (удалить/перенести его обязан вызывающий)."""
        passes = max(1, min(8, int(passes or 4)))
        lo, hi = int(q_lo), int(q_hi)
        chosen, found, n = q_lo, False, 0
        best_tmp, best_size_kb = None, None
        smallest_tmp, smallest_size_kb, smallest_q = None, None, q_lo

        def _rm(p):
            if p:
                try:
                    if _api.os.path.exists(p):
                        _api.os.remove(p)
                except Exception:
                    pass

        try:
            while lo <= hi and n < passes:
                if self.stop_flag or (cancel_check is not None and cancel_check()):
                    raise Exception("StoppedByUser")
                n += 1
                if on_pass:
                    try:
                        on_pass(n, passes)
                    except Exception:
                        pass
                mid = (lo + hi) // 2
                tmp = save_to_tmp(mid)
                size_kb = max(1, _api.os.path.getsize(tmp) // 1024)
                fits = size_kb <= limit_kb
                if return_best_file:
                    if fits:
                        _rm(best_tmp)
                        best_tmp, best_size_kb = tmp, size_kb
                    else:
                        if smallest_size_kb is None or size_kb < smallest_size_kb:
                            _rm(smallest_tmp)
                            smallest_tmp, smallest_size_kb, smallest_q = tmp, size_kb, mid
                        else:
                            _rm(tmp)
                else:
                    _rm(tmp)
                if fits:
                    chosen, found, lo = mid, True, mid + 1
                else:
                    hi = mid - 1
        except Exception:
            _rm(best_tmp)
            _rm(smallest_tmp)
            raise

        if not return_best_file:
            return chosen if found else q_lo

        if found:
            _rm(smallest_tmp)
            return chosen, best_tmp, best_size_kb, True
        _rm(best_tmp)
        return smallest_q, smallest_tmp, smallest_size_kb, False

    def _convert_simple_image(self, item, src_path, out_dir, sanitized, adim, av, fmt, cb,
                              *, pil_im=None, icc=None, overwrite_src=None):
        """Конвертация изображения в png / jpg / ico / webp через Pillow (без ffmpeg).
        Учитывает лимит разрешения (adim) и для jpg/webp/png — лимит размера файла.
        """
        if not _api.Image:
            raise Exception("Pillow (PIL) не установлен — конвертация в этот формат недоступна.")
        iid = item['iid']
        cancel_check = lambda: self._is_cancelled(iid)
        self._check_cancelled(iid)

        fmt = fmt.lower()
        ext = {'jpeg': 'jpg', 'jpg': 'jpg', 'png': 'png', 'ico': 'ico', 'webp': 'webp'}.get(fmt, fmt)
        ow_flag = bool(av.get('overwrite_src')) if overwrite_src is None else bool(overwrite_src)
        suffix = "" if ow_flag else "_Сжатый"
        orig_path = item.get('path') or src_path
        out_path = _api._reserve_out_path(
            self, out_dir, sanitized, suffix, f".{ext}", orig_path,
            allow_overwrite_src=ow_flag)

        def _on_pass(n, total):
            cb(int((n - 1) / total * 100), f"Конвертация картинки {n}/{total}")

        cb(0, "Конвертация картинки")

        owned_im = None
        try:
            if pil_im is not None:
                im = pil_im
            else:
                owned_im = _api.Image.open(src_path)
                if getattr(owned_im, 'n_frames', 1) > 1:
                    self.log.emit(
                        f"⚠ Анимированное изображение ({owned_im.n_frames} кадров) пропущено "
                        f"(исходник не изменён): {_api.os.path.basename(orig_path)}")
                    item['_skipped_anim'] = True
                    cb(100, "Пропущено (анимация)")
                    return orig_path
                icc = owned_im.info.get('icc_profile')
                im = owned_im
                if _api.ImageOps:
                    orient = 1
                    try:
                        orient = im.getexif().get(0x0112, 1)
                    except Exception:
                        orient = 1
                    if orient != 1:
                        im = _api.ImageOps.exif_transpose(im)

            self._check_cancelled(iid)
            im = self._normalize_16bit_pil(im)
            had_alpha = self._pil_has_alpha(im)

            # JPEG не поддерживает альфу — кладём на белую подложку вместо чёрной.
            if ext == 'jpg':
                if had_alpha:
                    rgba = im.convert('RGBA')
                    bg = _api.Image.new('RGB', rgba.size, (255, 255, 255))
                    bg.paste(rgba, mask=rgba.getchannel('A'))
                    im = bg
                else:
                    im = im.convert('RGB')
            elif ext == 'ico':
                im = im.convert('RGBA')
            elif ext == 'webp':
                im = im.convert('RGBA') if had_alpha else im.convert('RGB')
            else:  # png
                im = im.convert('RGBA') if had_alpha else im.convert('RGB')

            # Лимит разрешения; для ICO жёсткий потолок 256px
            awidth = av.get('awidth', 0) or 0
            aheight = av.get('aheight', 0) or 0
            if ext == 'ico':
                cap = min(256, adim) if (adim and adim > 0) else 256
                if max(im.width, im.height) > cap:
                    sc = cap / max(im.width, im.height)
                    im = im.resize((max(1, int(im.width * sc)), max(1, int(im.height * sc))), _api.Image.LANCZOS)
            else:
                tgt = self._target_dims(im.width, im.height, adim, awidth, aheight)
                if tgt:
                    im = im.resize(tgt, _api.Image.LANCZOS)

            self._check_cancelled(iid)
            limit_kb = int(av.get('limit', 0) or 0) if av.get('limit_on', True) else 0
            if limit_kb <= 0:
                cb(55, "Конвертация картинки")

            icc_kw = {'icc_profile': icc} if icc else {}

            if ext == 'ico':
                side = max(im.width, im.height)
                if im.width != im.height:
                    canvas = _api.Image.new("RGBA", (side, side), (0, 0, 0, 0))
                    canvas.paste(im, ((side - im.width) // 2, (side - im.height) // 2))
                    im = canvas
                cand = [16, 24, 32, 48, 64, 128, 256]
                sizes = [(s, s) for s in cand if s <= side] or [(side, side)]
                self._save_pil_atomic(im, out_path, format='ICO', sizes=sizes)
            elif ext in ('jpg', 'webp', 'png'):
                def _save_kwargs(q, _ext=ext):
                    if _ext == 'jpg':
                        return dict(format='JPEG', quality=q, optimize=True, **icc_kw)
                    if _ext == 'webp':
                        return dict(format='WEBP', quality=q, method=6, **icc_kw)
                    return dict(format='PNG', optimize=True, **icc_kw)

                def _mk_tmp(img, q, _ext=ext):
                    self._check_cancelled(iid)
                    t = _api.os.path.join(_api.TEMP_DIR, f"{_ext}_{_api.uuid.uuid4().hex}.{_ext}")
                    img.save(t, **_save_kwargs(q, _ext))
                    return t

                if limit_kb <= 0:
                    self._save_pil_atomic(im, out_path, **_save_kwargs({'jpg': 92, 'webp': 90}.get(ext, 0)))
                else:
                    q_lo, q_hi = 10, 95
                    passes = av.get('fit_passes', 4)
                    cur = im
                    saved = False
                    for attempt in range(6):
                        self._check_cancelled(iid)
                        if ext == 'png':
                            t = _mk_tmp(cur, 0)
                            size_kb = max(1, _api.os.path.getsize(t) // 1024)
                            if size_kb <= limit_kb:
                                self._commit_output_file(t, out_path)
                                saved = True
                                break
                            try:
                                _api.os.remove(t)
                            except Exception:
                                pass
                        else:
                            chosen, best_tmp, size_kb, fits = self._search_quality_under_limit(
                                lambda q, _im=cur: _mk_tmp(_im, q), limit_kb, passes,
                                q_lo=q_lo, q_hi=q_hi,
                                on_pass=_on_pass if attempt == 0 else None,
                                cancel_check=cancel_check,
                                return_best_file=True)
                            if fits and best_tmp:
                                self._commit_output_file(best_tmp, out_path)
                                saved = True
                                break
                            # Не влезло: замеряем q_lo только если в поиске его ещё не пробовали.
                            if chosen != q_lo or best_tmp is None:
                                if best_tmp:
                                    try:
                                        _api.os.remove(best_tmp)
                                    except Exception:
                                        pass
                                t_lo = _mk_tmp(cur, q_lo)
                                size_kb = max(1, _api.os.path.getsize(t_lo) // 1024)
                                if size_kb <= limit_kb:
                                    self._commit_output_file(t_lo, out_path)
                                    saved = True
                                    break
                                try:
                                    _api.os.remove(t_lo)
                                except Exception:
                                    pass
                            else:
                                try:
                                    _api.os.remove(best_tmp)
                                except Exception:
                                    pass
                        # Не влезли даже на минимальном качестве → уменьшаем сторону.
                        if attempt == 0:
                            side = self._avif_downscale_side(cur.width, cur.height,
                                                             size_kb or limit_kb * 2, limit_kb)
                        else:
                            side = int(max(cur.width, cur.height) * 0.85)
                        side = max(16, min(side, max(cur.width, cur.height) - 1))
                        sc = side / max(cur.width, cur.height)
                        cur = cur.resize((max(1, int(cur.width * sc)),
                                          max(1, int(cur.height * sc))), _api.Image.LANCZOS)
                        self.log.emit(
                            f"{ext.upper()}: лимит {limit_kb} КБ не достигнут "
                            f"({size_kb} КБ) → уменьшаю до {cur.width}x{cur.height}")
                    if not saved:
                        self._check_cancelled(iid)
                        self._save_pil_atomic(cur, out_path, **_save_kwargs(q_lo if ext != 'png' else 0))
        finally:
            if owned_im is not None:
                try:
                    owned_im.close()
                except Exception:
                    pass

        cb(100, "Конвертация картинки")
        try:
            self.update_item_sig.emit(item['iid'], _api.human_size(_api.os.path.getsize(out_path)), "-")
        except Exception:
            pass
        return out_path

    def _avif_prepare_input(self, path):
        """Готовит вход для AVIF-конвейера → (path, rot_tmp_file, ширина, высота).

        Авто-поворот по EXIF делается ТОЛЬКО когда тег ориентации != 1:
        exif_transpose всегда возвращает копию, поэтому без проверки тега
        каждая картинка лишний раз сохранялась в PNG во TEMP."""
        rot_tmp_file = None
        orig_w, orig_h = 0, 0
        try:
            if _api.Image and _api.ImageOps:
                with _api.Image.open(path) as im:
                    orient = 1
                    try:
                        orient = im.getexif().get(0x0112, 1)
                    except Exception:
                        orient = 1
                    if orient != 1:
                        icc = im.info.get('icc_profile')
                        im_t = _api.ImageOps.exif_transpose(im)
                        orig_w, orig_h = im_t.size
                        tmp_rot = _api.os.path.join(_api.TEMP_DIR, f"rot_{_api.uuid.uuid4().hex}.png")
                        im_t.save(tmp_rot, **({'icc_profile': icc} if icc else {}))
                        path = tmp_rot
                        rot_tmp_file = tmp_rot
                    else:
                        orig_w, orig_h = im.size
        except Exception as e:
            self.log.emit(f"EXIF rotation notice: {e}")

        if not orig_w:
            try:
                p = _api.subprocess.run(
                    [_api.FFPROBE, "-v", "error", "-select_streams", "v:0",
                     "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", path],
                    stdout=_api.subprocess.PIPE, stderr=_api.subprocess.DEVNULL,
                    text=True, encoding="utf-8", errors="replace",
                    creationflags=_api.CREATE_NO_WINDOW)
                parts = _api.csv_fields(p.stdout, 'x')
                if len(parts) >= 2:
                    orig_w, orig_h = int(parts[0]), int(parts[1])
            except Exception:
                pass

        return path, rot_tmp_file, orig_w, orig_h

    def _strip_ai_watermarks_pil(self, im, orig_path, raw_name, av):
        """Ищет и снимает вотермарки Gemini и Meta AI на уже открытом PIL.Image,
        сканируя только правый нижний угол (без декодирования всей картинки в numpy).
        Возвращает (im, removed_list)."""
        if not av.get('gemini_wm', True) or im is None:
            return im, []
        try:
            import numpy as np
            import gemini_watermark
            import meta_watermark
            if gemini_watermark.cv2 is None and meta_watermark.cv2 is None:
                return im, []
            w, h = im.size
            if min(w, h) < 120:
                return im, []
            # Правый нижний угол достаточен и для Gemini (до scale 3.0 → ~475 px),
            # и для Meta AI (45% ширины / 28% высоты, но не меньше 400×120).
            cw = min(w, max(720, int(w * 0.45)))
            ch = min(h, max(720, int(h * 0.30)))
            cx0, cy0 = w - cw, h - ch
            corner = im.crop((cx0, cy0, w, h))
            has_alpha = self._pil_has_alpha(im)
            arr = np.asarray(corner.convert('RGBA' if has_alpha else 'RGB'))
            removed = []
            if gemini_watermark.cv2 is not None and min(cw, ch) >= 160:
                found = gemini_watermark.find_watermark(
                    arr, hint=raw_name.startswith('Gemini_Generated_Image'))
                if found:
                    arr = gemini_watermark.remove_watermark(arr, found)
                    removed.append('Gemini')
            if meta_watermark.cv2 is not None:
                found = meta_watermark.find_watermark(arr, search_all=True)
                if found:
                    lama = self._meta_inpainter()
                    try:
                        arr = meta_watermark.remove_watermark(arr, found, lama)
                    except Exception as e:
                        if lama is None:
                            raise
                        self.log.emit(f"LaMa не сработала ({e}), знак Meta AI "
                                      "залит по соседям")
                        self._meta_lama = False
                        arr = meta_watermark.remove_watermark(arr, found)
                    removed.append('Meta AI')
            if not removed:
                return im, []
            base_im = im.convert('RGBA' if has_alpha else 'RGB')
            base_im.paste(_api.Image.fromarray(arr), (cx0, cy0))
            self.log.emit(f"Вотермарка {' и '.join(removed)} снята: {_api.os.path.basename(orig_path)}")
            return base_im, removed
        except Exception as e:
            self.log.emit(f"Вотермарки не сняты ({_api.os.path.basename(orig_path)}): {e}")
            return im, []

    def _strip_ai_watermarks(self, path, raw_name, av, tmp_files):
        """Совместимая обёртка снятия вотермарок по пути к файлу."""
        if not av.get('gemini_wm', True) or not (_api.Image and _api.ImageOps):
            return path
        try:
            with _api.Image.open(path) as src:
                if self._is_animated_pil(src):
                    return path
                icc = src.info.get('icc_profile')
                orient = 1
                try:
                    orient = src.getexif().get(0x0112, 1)
                except Exception:
                    orient = 1
                im = _api.ImageOps.exif_transpose(src) if orient != 1 else src
                im_clean, removed = self._strip_ai_watermarks_pil(im, path, raw_name, av)
                if not removed:
                    return path
                tmp = _api.os.path.join(_api.TEMP_DIR, f"ai_wm_{_api.uuid.uuid4().hex}.png")
                im_clean.save(tmp, **({'icc_profile': icc} if icc else {}))
                tmp_files.append(tmp)
                return tmp
        except Exception as e:
            self.log.emit(f"Вотермарки не сняты ({_api.os.path.basename(path)}): {e}")
            return path

    def _meta_inpainter(self):
        """LaMa для знака Meta AI или None, если модели нет или она уже
        отказала в этом запуске. Сессия ONNX живёт в дочернем процессе:
        её сборка держит GIL ~20 с и заморозила бы окно. Один на запуск,
        выгружается в конце run()."""
        with self._meta_lama_lock:
            if self._meta_lama is None:
                self._meta_lama = False
                try:
                    import lama_inpaint
                    lama = lama_inpaint.LaMaProcessInpainter()
                    if lama.is_available():
                        self._meta_lama = lama
                except Exception:
                    pass
            return self._meta_lama or None

    def process_avif(self, item, cb):
        # Временные PNG (поворот/вотермарки/HEIC) чистятся гарантированно в finally.
        tmp_files = []
        try:
            return self._process_image_item(item, cb, tmp_files)
        finally:
            for t in tmp_files:
                try:
                    if _api.os.path.exists(t):
                        _api.os.remove(t)
                except Exception:
                    pass

    def _process_image_item(self, item, cb, tmp_files):
        iid = item['iid']
        self._check_cancelled(iid)
        path = item['path']
        base, ext = _api.os.path.splitext(path)
        ext_low = ext.lower()

        # Пропускаем файлы, которые сами являются результатом предыдущей конвертации
        if _api.os.path.basename(base).endswith("_Сжатый"):
            self.log.emit(f"Пропущен уже обработанный файл: {_api.os.path.basename(path)}")
            item['_skipped_done'] = True
            cb(100, "Пропущен")
            return path
        out_dir = self._out_dir_for(path)
        orig_path = path
        av = self.settings.get('avif', {})
        ow_flag = (bool(item['_overwrite_src']) if '_overwrite_src' in item
                   else bool(av.get('overwrite_src')))
        adim = av.get('adim', 0) or 0
        aspd = int(av['aspd']) if av.get('aspd') is not None else 4
        raw_name = _api.os.path.basename(base)
        sanitized = self._sanitize_name(raw_name)
        if sanitized != raw_name:
            self.log.emit(f"Имя переименовано (AI-бренд): «{raw_name}» → «{sanitized}»")
        suffix = "" if ow_flag else "_Сжатый"
        img_fmt = (av.get('img_fmt') or 'avif').lower()

        # Единожды открываем картинку в Pillow: проверяем анимацию, EXIF-поворот,
        # альфу, ICC-профиль и снимаем вотермарки в кропе угла.
        pil_opened = None
        pil_im = None
        icc = None
        orig_w, orig_h = 0, 0
        has_alpha = None
        orient = 1
        wm_removed = []

        try:
            if _api.Image:
                try:
                    pil_opened = _api.Image.open(orig_path)
                    if self._is_animated_pil(pil_opened):
                        n_frames = getattr(pil_opened, 'n_frames', 1)
                        self.log.emit(
                            f"⚠ Анимированное изображение ({n_frames} кадров) пропущено "
                            f"(исходник не изменён): {_api.os.path.basename(orig_path)}")
                        item['_skipped_anim'] = True
                        cb(100, "Пропущено (анимация)")
                        return orig_path
                    icc = pil_opened.info.get('icc_profile')
                    try:
                        orient = pil_opened.getexif().get(0x0112, 1)
                    except Exception:
                        orient = 1
                    pil_im = (_api.ImageOps.exif_transpose(pil_opened)
                              if (_api.ImageOps and orient != 1) else pil_opened)
                    orig_w, orig_h = pil_im.size
                    has_alpha = self._pil_has_alpha(pil_im)
                    self._check_cancelled(iid)
                    pil_im, wm_removed = self._strip_ai_watermarks_pil(
                        pil_im, orig_path, raw_name, av)
                except Exception as e:
                    if "StoppedByUser" in str(e):
                        raise
                    pil_im = None

            self._check_cancelled(iid)

            # Бюджет пикселей для параллельного пула: не даём нескольким 24+ Мп
            # картинкам одновременно сжечь память и CPU.
            px_budget = self._acquire_pixel_budget(orig_w * orig_h, iid)
            try:
                # Выбранный пользователем формат: png/jpg/ico/webp обрабатываем через Pillow
                if img_fmt in ('png', 'jpg', 'jpeg', 'ico', 'webp'):
                    self.log.emit(f"Формат изображения: {img_fmt.upper()}")
                    return self._convert_simple_image(
                        item, path, out_dir, sanitized, adim, av, img_fmt, cb,
                        pil_im=pil_im, icc=icc, overwrite_src=ow_flag)

                if 'libaom-av1' not in _api.detect_ffmpeg_encoders():
                    raise Exception(
                        "libaom-av1 не доступен в вашей сборке ffmpeg — AVIF перекодирование "
                        "настроено работать ТОЛЬКО через libaom (libaom-av1).")

                # Переводим не-sRGB ICC (Display P3 / Adobe RGB / CMYK) в sRGB
                # до кодирования в AVIF: ffmpeg при декодировании профиль
                # игнорирует и с -map_metadata -1 теряет его.
                icc_converted = False
                if pil_im is not None and icc:
                    pil_srgb, icc_converted = _api.icc_to_srgb_pil(pil_im, icc, has_alpha)
                    if icc_converted:
                        pil_im = pil_srgb
                        icc = None

                awidth = av.get('awidth', 0) or 0
                aheight = av.get('aheight', 0) or 0

                # Пишем временный PNG только когда это реально нужно:
                # есть EXIF-поворот, снята вотермарка, конвертирован ICC или
                # формат, который ffmpeg не читает напрямую (HEIC/HEIF/ICO).
                # Обычные sRGB PNG/JPG/WebP/AVIF идут в ffmpeg напрямую!
                need_png = (pil_im is not None and (
                    orient != 1 or bool(wm_removed) or icc_converted
                    or ext_low in ('.heic', '.heif', '.hif', '.ico')))
                if not need_png and not orig_w:
                    path, rot_tmp, orig_w, orig_h = self._avif_prepare_input(path)
                    if rot_tmp:
                        tmp_files.append(rot_tmp)

                _tgt = self._target_dims(orig_w, orig_h, adim, awidth, aheight)
                out_w, out_h = _tgt if _tgt else (orig_w, orig_h)
                vf = None
                if need_png:
                    pil_save = (pil_im.resize(_tgt, _api.Image.LANCZOS)
                                if _tgt else pil_im)
                    tmp_in = _api.os.path.join(_api.TEMP_DIR, f"img_in_{_api.uuid.uuid4().hex}.png")
                    save_kw = {'compress_level': 1}
                    if icc:
                        save_kw['icc_profile'] = icc
                    pil_save.save(tmp_in, format="PNG", **save_kw)
                    tmp_files.append(tmp_in)
                    path = tmp_in
                elif _tgt:
                    vf = f"scale={_tgt[0]}:{_tgt[1]}"
                elif (adim and adim > 0) and not (orig_w and orig_h):
                    vf = f"scale=if(gte(iw\\,ih)\\,{adim}\\,-2):if(gt(ih\\,iw)\\,{adim}\\,-2)"

                out = _api._reserve_out_path(
                    self, out_dir, sanitized, suffix, ".avif", orig_path,
                    allow_overwrite_src=ow_flag)

                px_out = out_w * out_h
                if px_out > 16_000_000:
                    if aspd < 6:
                        self.log.emit(
                            f"Очень большое изображение ({out_w}×{out_h}, "
                            f"{px_out / 1_000_000:.1f} Мп) → "
                            f"скорость AVIF повышена с {aspd} до 6")
                        aspd = 6
                elif px_out > 8_500_000:
                    if aspd < 4:
                        self.log.emit(
                            f"Большое изображение ({out_w}×{out_h}, "
                            f"{px_out / 1_000_000:.1f} Мп) → "
                            f"скорость AVIF повышена с {aspd} до 4")
                        aspd = 4

                if has_alpha is None:
                    has_alpha = self._source_has_alpha(path)
                chroma = av.get('chroma', '420')
                pix_fmt_avif = self._avif_pix_fmt(has_alpha, chroma)
                tag_srgb = (True if (need_png or icc_converted)
                            else _api.is_sdr_srgb_source(path))
                color_converted = False

                tried_tmp_files = []

                def _cleanup(files):
                    for t in list(files):
                        try:
                            if _api.os.path.exists(t):
                                _api.os.remove(t)
                        except Exception:
                            pass

                def _alpha_webp_fallback():
                    self._check_cancelled(iid)
                    self.log.emit("AVIF с альфой не удался → резерв: WebP (RGBA)")
                    cb(0, "Конвертация картинки")

                    def _on_pass_a(n, total):
                        cb(int((n - 1) / total * 100), f"Конвертация картинки {n}/{total}")

                    icc_kw_a = {'icc_profile': icc} if icc else {}
                    if pil_im is not None:
                        im_a = pil_im.convert('RGBA')
                    else:
                        with _api.Image.open(path) as _im:
                            im_a = _im.convert('RGBA')
                    _tgt_a = self._target_dims(im_a.width, im_a.height, adim,
                                               av.get('awidth', 0) or 0, av.get('aheight', 0) or 0)
                    if _tgt_a:
                        im_a = im_a.resize(_tgt_a, _api.Image.LANCZOS)

                    out_webp = _api._reserve_out_path(
                        self, out_dir, sanitized, suffix, ".webp", orig_path,
                        allow_overwrite_src=ow_flag)
                    limit_kb_l = int(av.get('limit', 0) or 0)

                    if limit_kb_l > 0:
                        def _save_webp_a(q):
                            self._check_cancelled(iid)
                            t = _api.os.path.join(_api.TEMP_DIR, f"wp_{_api.uuid.uuid4().hex}.webp")
                            im_a.save(t, format="WEBP", quality=q, lossless=False, **icc_kw_a)
                            return t
                        chosen_q, best_wp, _, fits_wp = self._search_quality_under_limit(
                            _save_webp_a, limit_kb_l, av.get('fit_passes', 4), q_lo=10, q_hi=85,
                            on_pass=_on_pass_a,
                            cancel_check=lambda: self._is_cancelled(iid),
                            return_best_file=True)
                        if fits_wp and best_wp:
                            self._commit_output_file(best_wp, out_webp)
                        else:
                            if best_wp:
                                try:
                                    _api.os.remove(best_wp)
                                except Exception:
                                    pass
                            self._check_cancelled(iid)
                            self._save_pil_atomic(
                                im_a, out_webp, format="WEBP", quality=chosen_q,
                                lossless=False, **icc_kw_a)
                    else:
                        cb(50, "Конвертация картинки")
                        self._check_cancelled(iid)
                        self._save_pil_atomic(
                            im_a, out_webp, format="WEBP", quality=85,
                            lossless=False, **icc_kw_a)

                    cb(100, "Конвертация картинки")
                    size_new = _api.os.path.getsize(out_webp)
                    self.update_item_sig.emit(item['iid'], _api.human_size(size_new), "-")
                    _cleanup(tried_tmp_files)
                    return out_webp

                limit_kb = int(av.get('limit', 0) or 0)
                avif_metric = str(av.get('metric') or 'none').lower()
                avif_target_metric = float(av.get('target_metric', 42.0) or 42.0)
                max_cq_floor = int(av.get('max_cq', 0) or 0)
                show_metric_col = bool(
                    av.get('show_metric_col')
                    or (self.settings.get('video') or {}).get('show_metric_col'))
                if has_alpha:
                    self.log.emit("Альфа-канал обнаружен → AVIF с прозрачностью (alphaextract, libaom-av1, tune=IQ)")
                else:
                    self.log.emit("AVIF: libaom-av1, tune=IQ, 10-бит")

                _AVIF_SEARCH_SPEED_FLOOR = 6
                _limit_on = bool(limit_kb and limit_kb > 0)
                _xpsnr_on = (not _limit_on) and (avif_metric == 'xpsnr')
                max_iterations = max(1, min(8, int(av.get('fit_passes', 4))))
                search_aspd = max(aspd, _AVIF_SEARCH_SPEED_FLOOR)
                use_fast_search = (
                    (_limit_on and (search_aspd > aspd) and (max_iterations >= 2))
                    or (_xpsnr_on and (search_aspd > aspd))
                )

                # При крупном исходнике (> 4 Мп) с ресайзом и многопроходным подбором
                # (под лимит или под XPSNR, без альфы) однократно готовим
                # пре-масштабированный .y4m: последующие проходы libaom не тратят
                # время на повторный декод исходника и swscale.
                if (not need_png and not has_alpha and _tgt is not None
                        and vf is not None
                        and ((_limit_on and max_iterations >= 2) or _xpsnr_on)
                        and orig_w * orig_h > 4_000_000
                        and out_w * out_h <= 16_000_000):
                    self._check_cancelled(iid)
                    y4m_tmp = _api.os.path.join(
                        _api.TEMP_DIR, f"avif_pre_{_api.uuid.uuid4().hex}.y4m")
                    tmp_files.append(y4m_tmp)
                    if tag_srgb:
                        y4m_vf = (
                            f"{vf}:out_color_matrix=bt709:out_range=full,"
                            "setparams=color_primaries=bt709:color_trc=iec61966-2-1"
                            ":colorspace=bt709:range=full"
                            if (vf.startswith("scale=") and "," not in vf)
                            else f"{vf},scale=out_color_matrix=bt709:out_range=full,"
                                 "setparams=color_primaries=bt709:color_trc=iec61966-2-1"
                                 ":colorspace=bt709:range=full"
                        )
                    else:
                        y4m_vf = vf
                    y4m_cmd = [
                        _api.FFMPEG, "-y", "-i", path,
                        "-vf", y4m_vf, "-frames:v", "1",
                        "-pix_fmt", pix_fmt_avif,
                        "-strict", "-1", "-f", "yuv4mpegpipe", y4m_tmp,
                    ]
                    try:
                        self.run_ffmpeg_capture(
                            y4m_cmd, 1, lambda _p, _l=None: None,
                            cancel_check=lambda: item["iid"] in self.removed_ids)
                        if (_api.os.path.exists(y4m_tmp)
                                and _api.os.path.getsize(y4m_tmp) > 0):
                            path = y4m_tmp
                            vf = None
                            color_converted = tag_srgb
                    except Exception as e:
                        if "StoppedByUser" in str(e) or self._is_cancelled(iid):
                            raise Exception("StoppedByUser")
                        try:
                            if _api.os.path.exists(y4m_tmp):
                                _api.os.remove(y4m_tmp)
                        except Exception:
                            pass

                phase_state = {'phase': 'single', 'cur': 1, 'tot': 1, 'max_pct': 0}

                def _phase_label():
                    ph = phase_state['phase']
                    if ph == 'search':
                        tot = phase_state['tot']
                        return f"Подбор {phase_state['cur']}/{tot}" if tot > 1 else "Подбор"
                    if ph == 'final':
                        return "Финал"
                    if ph == 'correct':
                        return "Коррекция"
                    if ph == 'downscale':
                        return "Уменьшение"
                    return "Конвертация картинки"

                def _pass_cb(pct, _label=None):
                    ph = phase_state['phase']
                    p = max(0.0, min(100.0, float(pct or 0)))
                    if ph == 'single':
                        overall = int(p)
                    elif ph == 'search':
                        span = 55.0 if use_fast_search else 95.0
                        tot = max(1, phase_state['tot'])
                        raw = ((phase_state['cur'] - 1) + p / 100.0) / tot * span
                        overall = max(phase_state['max_pct'], min(99, int(raw)))
                    elif ph == 'final':
                        raw = 55.0 + p * 0.40
                        overall = max(phase_state['max_pct'], min(99, int(raw)))
                    elif ph == 'correct':
                        raw = 95.0 + p * 0.04
                        overall = max(phase_state['max_pct'], min(99, int(raw)))
                    elif ph == 'downscale':
                        tot = max(1, phase_state['tot'])
                        raw = 80.0 + ((phase_state['cur'] - 1) + p / 100.0) / tot * 18.0
                        overall = max(phase_state['max_pct'], min(99, int(raw)))
                    else:
                        overall = max(phase_state['max_pct'], min(99, int(p)))
                    phase_state['max_pct'] = overall
                    cb(overall, _phase_label())

                def _on_phase(phase, cur, tot):
                    phase_state['phase'] = phase
                    phase_state['cur'] = max(1, int(cur))
                    phase_state['tot'] = max(1, int(tot))
                    _pass_cb(0)

                aom_threads = getattr(self, '_img_aom_threads', 0)

                def _encode_to(tmp_out, crf_val, vf_override=None, speed_override=None,
                               size_override=None, alpha_crf=None):
                    self._check_cancelled(iid)
                    spd_use = aspd if speed_override is None else speed_override
                    eff_size = (size_override if size_override is not None
                                else ((out_w, out_h) if (out_w and out_h) else None))
                    cmd = self._avif_encode_cmd(
                        path, tmp_out, crf_val,
                        vf_override if vf_override is not None else vf,
                        has_alpha, pix_fmt_avif, spd_use,
                        size=eff_size,
                        threads=aom_threads,
                        alpha_crf=alpha_crf,
                        tag_srgb=tag_srgb,
                        color_converted=color_converted)
                    orig_size = _api.os.path.getsize(path) if _api.os.path.exists(path) else 1
                    est_seconds = max(1, int(orig_size / 400_000))

                    def _try(c):
                        try:
                            self.run_ffmpeg_capture(
                                c, est_seconds, _pass_cb,
                                cancel_check=lambda: item["iid"] in self.removed_ids)
                            return True, None
                        except _api.subprocess.CalledProcessError as e:
                            return False, (e.stderr[:4000] if hasattr(e, 'stderr') else str(e))
                        except Exception as e:
                            if "StoppedByUser" in str(e) or self._is_cancelled(iid):
                                raise Exception("StoppedByUser")
                            return False, str(e)

                    ok, err = _try(cmd)
                    if ok:
                        return True, None
                    self._check_cancelled(iid)
                    plain = _api.strip_allintra(cmd)
                    if plain != cmd:
                        ok2, err2 = _try(plain)
                        if ok2:
                            self.log.emit("ffmpeg не знает -usage allintra — кодирую без него")
                            return True, None
                        return False, err2 or err
                    return False, err

                def _measure_out_xpsnr(enc_path):
                    return _api.measure_avif_xpsnr(
                        path, enc_path, ref_vf=vf or "",
                        tag_srgb=tag_srgb, color_converted=color_converted)

                if not limit_kb or limit_kb <= 0:
                    if _xpsnr_on:
                        try:
                            def _probe_x(crf_val, run_speed):
                                t = _api.os.path.join(
                                    _api.TEMP_DIR,
                                    f"avif_{_api.uuid.uuid4().hex}_{crf_val}.avif")
                                tried_tmp_files.append(t)
                                ok, err = _encode_to(t, crf_val, speed_override=run_speed)
                                if not ok:
                                    if _api.os.path.exists(t):
                                        try:
                                            _api.os.remove(t)
                                        except Exception:
                                            pass
                                    raise Exception(f"AVIF conversion failed: {err}")
                                return t, max(1, _api.os.path.getsize(t))

                            def _discard_x(t):
                                try:
                                    if _api.os.path.exists(t):
                                        _api.os.remove(t)
                                    if t in tried_tmp_files:
                                        tried_tmp_files.remove(t)
                                except Exception:
                                    pass

                            res_x = _api.search_cq_for_xpsnr(
                                _probe_x, _measure_out_xpsnr, avif_target_metric,
                                speed=aspd, passes=6,
                                search_speed_floor=_AVIF_SEARCH_SPEED_FLOOR,
                                should_stop=lambda: self._is_cancelled(iid),
                                on_phase=_on_phase, discard_fn=_discard_x,
                            )
                            self._check_cancelled(iid)
                            if res_x.tmp_path and _api.os.path.exists(res_x.tmp_path):
                                self._commit_output_file(res_x.tmp_path, out)
                                size_new = _api.os.path.getsize(out)
                                _cleanup(tried_tmp_files)
                                probes_str = (
                                    f"{res_x.fast_probes}+{res_x.slow_probes}"
                                    if res_x.used_fast_search else str(res_x.slow_probes))
                                dim_str = f", {out_w}×{out_h}" if (out_w and out_h) else ""
                                sc_str = (f"{res_x.achieved_xpsnr:.2f}"
                                          if res_x.achieved_xpsnr is not None else "—")
                                pref = "" if res_x.target_met else "⚠ "
                                self.log.emit(
                                    f"{pref}AVIF {_api.os.path.basename(out)}: "
                                    f"{size_new / 1024:.1f} КБ "
                                    f"(CQ={res_x.chosen_cq}, XPSNR={sc_str} дБ / "
                                    f"цель {avif_target_metric:.0f} дБ, "
                                    f"скорость={res_x.used_speed}{dim_str}, "
                                    f"пробы: {probes_str})")
                                self.xpsnr_sig.emit(item['iid'], res_x.achieved_xpsnr)
                                self.update_item_sig.emit(
                                    item['iid'], _api.human_size(size_new), "-")
                                return out
                            _cleanup(tried_tmp_files)
                            self.log.emit(
                                "⚠ Не удалось подобрать CQ AVIF по XPSNR — "
                                f"использую ручной CQ={int(av.get('cq', 30))}")
                        except Exception as e:
                            _cleanup(tried_tmp_files)
                            if "StoppedByUser" in str(e) or self._is_cancelled(iid):
                                raise Exception("StoppedByUser")
                            if has_alpha and _api.Image:
                                return _alpha_webp_fallback()
                            self.log.emit(
                                f"⚠ Подбор AVIF по XPSNR не удался ({e}) — "
                                f"использую ручной CQ={int(av.get('cq', 30))}")
                        phase_state.update({'phase': 'single', 'cur': 1, 'tot': 1, 'max_pct': 0})

                    cq_fixed = int(av.get('cq', 30))
                    tmp = _api.os.path.join(_api.TEMP_DIR, f"avif_{_api.uuid.uuid4().hex}.avif")
                    try:
                        ok, err = _encode_to(tmp, cq_fixed)
                        if not ok:
                            if _api.os.path.exists(tmp):
                                try:
                                    _api.os.remove(tmp)
                                except Exception:
                                    pass
                            self._check_cancelled(iid)
                            if has_alpha and _api.Image:
                                return _alpha_webp_fallback()
                            raise Exception(f"AVIF conversion failed: {err}")
                        self._commit_output_file(tmp, out)
                        size_new = _api.os.path.getsize(out)
                        dim_str = f", {out_w}×{out_h}" if (out_w and out_h) else ""
                        self.log.emit(
                            f"AVIF {_api.os.path.basename(out)}: {size_new / 1024:.1f} КБ "
                            f"(CQ={cq_fixed}, скорость={aspd}{dim_str})")
                        if show_metric_col:
                            self.xpsnr_sig.emit(item['iid'], _measure_out_xpsnr(out))
                        self.update_item_sig.emit(item['iid'], _api.human_size(size_new), "-")
                        return out
                    finally:
                        if _api.os.path.exists(tmp):
                            try:
                                _api.os.remove(tmp)
                            except Exception:
                                pass
                        _cleanup(tried_tmp_files)

                limit_bytes = int(limit_kb) * 1024

                try:
                    def _probe(crf_val, run_speed, scale_vf=None,
                               size_override=None, alpha_crf=None):
                        t = _api.os.path.join(
                            _api.TEMP_DIR, f"avif_{_api.uuid.uuid4().hex}_{crf_val}.avif")
                        tried_tmp_files.append(t)
                        ok, err = _encode_to(
                            t, crf_val, vf_override=scale_vf,
                            speed_override=run_speed,
                            size_override=size_override,
                            alpha_crf=alpha_crf)
                        if not ok:
                            if _api.os.path.exists(t):
                                try:
                                    _api.os.remove(t)
                                except Exception:
                                    pass
                            raise Exception(f"AVIF conversion failed: {err}")
                        return t, max(1, _api.os.path.getsize(t))

                    def _discard(t):
                        try:
                            if _api.os.path.exists(t):
                                _api.os.remove(t)
                            if t in tried_tmp_files:
                                tried_tmp_files.remove(t)
                        except Exception:
                            pass

                    res = _api.search_cq_for_limit(
                        _probe, limit_bytes,
                        out_w=out_w, out_h=out_h,
                        speed=aspd, passes=max_iterations,
                        chroma=chroma, has_alpha=bool(has_alpha),
                        search_speed_floor=_AVIF_SEARCH_SPEED_FLOOR,
                        allow_downscale=True,
                        max_cq_before_downscale=(
                            max_cq_floor if 0 < max_cq_floor < 63 else None),
                        should_stop=lambda: self._is_cancelled(iid),
                        on_phase=_on_phase,
                        discard_fn=_discard,
                    )
                    self._check_cancelled(iid)

                    if res.tmp_path and _api.os.path.exists(res.tmp_path):
                        self._commit_output_file(res.tmp_path, out)
                        size_new = _api.os.path.getsize(out)
                        _cleanup(tried_tmp_files)
                        probes_str = (f"{res.fast_probes}+{res.slow_probes}"
                                      if res.used_fast_search else str(res.slow_probes))
                        alpha_note = ", альфа ослаблена" if res.alpha_relaxed else ""
                        if res.downscaled_dims:
                            dw, dh = res.downscaled_dims
                            reason_note = (
                                f", порог CQ≤{max_cq_floor}"
                                if res.downscale_reason == "quality_floor" else "")
                            self.log.emit(
                                f"⚠ AVIF {_api.os.path.basename(out)}: {size_new / 1024:.1f}/{limit_kb} КБ "
                                f"(CQ={res.chosen_cq}, скорость={res.used_speed}, "
                                f"уменьшено {out_w}×{out_h} → {dw}×{dh}{reason_note}{alpha_note}, "
                                f"пробы: {probes_str})")
                        else:
                            dim_str = f", {out_w}×{out_h}" if (out_w and out_h) else ""
                            self.log.emit(
                                f"AVIF {_api.os.path.basename(out)}: {size_new / 1024:.1f}/{limit_kb} КБ "
                                f"(CQ={res.chosen_cq}, скорость={res.used_speed}{dim_str}"
                                f"{alpha_note}, пробы: {probes_str})")
                        if show_metric_col:
                            self.xpsnr_sig.emit(item['iid'], _measure_out_xpsnr(out))
                        self.update_item_sig.emit(item['iid'], _api.human_size(size_new), "-")
                        return out

                    _cleanup(tried_tmp_files)
                    raise Exception("Не удалось достичь указанного лимита AVIF.")

                except _api.subprocess.CalledProcessError as e:
                    stderr_tail = e.stderr if hasattr(e, 'stderr') else ''
                    _cleanup(tried_tmp_files)
                    if has_alpha and _api.Image and not self._is_cancelled(iid):
                        return _alpha_webp_fallback()
                    raise Exception(f"AVIF conversion failed: {stderr_tail[:4000]}")
                except Exception as e:
                    _cleanup(tried_tmp_files)
                    if "StoppedByUser" in str(e) or self._is_cancelled(iid):
                        raise Exception("StoppedByUser")
                    if has_alpha and _api.Image:
                        return _alpha_webp_fallback()
                    raise
            finally:
                self._release_pixel_budget(px_budget)
        finally:
            if pil_opened is not None:
                try:
                    pil_opened.close()
                except Exception:
                    pass

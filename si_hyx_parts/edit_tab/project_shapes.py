# -*- coding: utf-8 -*-
# SI-HYX — Copyright (C) 2026 GoldensFire; GNU GPL v3 or later.
# See LICENSE and the public module for attribution and API.
"""Монтаж: фигуры и плашки с надписью (как «Элементы → Фигуры» в Filmora).

Фигура — обычный наложенный клип-картинка (одноцветный PNG в CONFIG_DIR/shapes/,
живёт между перезапусками, поэтому сохранённые проекты не теряют файл) с
fit='fill', box и mask (скругление, круг/эллипс). Благодаря этому на фигуру
сразу работают перенос и размер в окне просмотра, обводка, тень, эффекты,
ключевые кадры и экспорт тем же графом ffmpeg.

«Плашка над видео» (place='above') увеличивает высоту кадра проекта на высоту
полосы (кратно 4, чтобы fit_chain + place_chain поставили видео ровно под
полосу), сдвигает вниз основное видео, наложения и тексты, и кладёт полосу
вверх. Если в окне введена надпись — рядом создаётся TextItem по центру фигуры
без обводки и тени."""
import re

import montage_project as _mp

import edit_tab as _api

_COLOR_RX = re.compile(r"#[0-9A-Fa-f]{6}")
_SHAPE_PX = 64


def _shape_png(color):
    """Путь к PNG-плашке цвета color (#rrggbb) в CONFIG_DIR/shapes/."""
    col = str(color or "#ffffff").strip().lower()
    if not _COLOR_RX.fullmatch(col):
        col = "#ffffff"
    folder = _api.os.path.join(_api.CONFIG_DIR, "shapes")
    _api.os.makedirs(folder, exist_ok=True)
    path = _api.os.path.join(folder, f"shape_{col[1:]}.png")
    if _api.os.path.isfile(path):
        return path
    img = _api.QImage(_SHAPE_PX, _SHAPE_PX, _api.QImage.Format.Format_RGB32)
    img.fill(_api.QColor(col))
    tmp = f"{path}.{_api.os.getpid()}.tmp.png"
    img.save(tmp, "PNG")
    try:
        _api.os.replace(tmp, path)
    except OSError:
        try:
            _api.os.remove(tmp)
        except OSError:
            pass
    return path


def _is_shape_png(path):
    """Файл — одноцветная PNG-плашка из CONFIG_DIR/shapes/."""
    if not path:
        return False
    try:
        folder = _api.os.path.normcase(_api.os.path.abspath(
            _api.os.path.join(_api.CONFIG_DIR, "shapes")))
        p = _api.os.path.normcase(_api.os.path.abspath(str(path)))
        base = _api.os.path.basename(p)
        return (_api.os.path.dirname(p) == folder
                and base.startswith("shape_") and base.endswith(".png"))
    except OSError:
        return False


class EditTabProjectShapesMixin:
    """Монтаж: добавление фигур и плашек над видео с надписью."""

    def project_add_shape(self, kind="rect", place="top"):
        """Окно новой фигуры и вставка её (и надписи) в проект."""
        p = self.project
        W, H, _fps = p.output_format()
        has_video = p.has_video()
        if place == "above" and not has_video:
            place = "top"
        dlg = _api.ShapeDialog(W, H, kind=kind, place=place, has_video=has_video, parent=self)
        if dlg.exec() != _api.QDialog.DialogCode.Accepted:
            return None
        return self._apply_shape(dlg.values())

    def _shape_expand_top(self, W, H, bar):
        """Увеличить высоту кадра проекта на bar сверху и опустить содержимое
        под полосу: основное видео, наложения и тексты остаются на своих местах."""
        p = self.project
        H2 = H + bar
        main = p.main_track
        p.settings.width = W
        p.settings.height = H2
        for c in p.clips:
            if not c.has_video:
                continue
            if c.track == main and not c.fit and p.settings.fit != "fit":
                c.fit = "fit"
            c.pos_y = round((bar + c.pos_y * H) / float(H2), 6)
            if c.track != main and c.box:
                c.box = _mp.sanitize_box([c.box[0], c.box[1] * H / float(H2)])
        for t in p.texts:
            if t.pos_y is not None:
                t.pos_y = round((bar + t.pos_y * H) / float(H2), 6)

    def _shape_top_bar_px(self, clip):
        """Высота верхней полосы (px), которую эта плашка добавила над видео,
        или 0 — обычная фигура поверх видео."""
        p = self.project
        if (clip is None or not clip.has_video or not clip.is_image
                or clip.track == p.main_track or not clip.box
                or p.settings.height <= 0 or not _is_shape_png(clip.src)):
            return 0
        bw, bh = clip.box[0], clip.box[1]
        if bw < 0.99 or bh <= 0.01 or bh >= 0.95:
            return 0
        if abs(clip.pos_x - 0.5) >= 0.02 or abs(clip.pos_y - bh / 2.0) >= 0.02:
            return 0
        main_clips = [mc for mc in p.clips_on(p.main_track) if mc.has_video]
        if not main_clips:
            return 0
        if not all(self._frame_clip_rect(mc).top() >= bh - 0.02 for mc in main_clips):
            return 0
        _W, H2, _fps = p.output_format()
        est = int(round(H2 * bh / 2.0)) * 2
        bars = getattr(self, "_shape_top_bars", None) or {}
        saved = int(bars.get(clip.id, 0) or 0)
        if saved > 0 and abs(saved - est) <= 4:
            return saved
        return est

    def _shape_collapse_top(self, bar):
        """Убрать сверху полосу высотой bar пикселей (обратно _shape_expand_top):
        уменьшить высоту кадра проекта и поднять содержимое на место."""
        p = self.project
        W, H2, _fps = p.output_format()
        bar = int(round(bar / 2.0)) * 2
        H = H2 - bar
        if bar <= 0 or H < 16:
            return False
        main = p.main_track
        for c in p.clips:
            if not c.has_video:
                continue
            c.pos_y = round((c.pos_y * H2 - bar) / float(H), 6)
            if abs(c.pos_y - 0.5) < 0.002:
                c.pos_y = 0.5
            if c.track != main and c.box:
                c.box = _mp.sanitize_box([c.box[0], c.box[1] * H2 / float(H)])
        for t in p.texts:
            if t.pos_y is not None:
                t.pos_y = round(max(0.0, min(1.0, (t.pos_y * H2 - bar) / float(H))), 6)
        first = next((c for c in p.clips_on(main) if c.has_video and c.width > 0), None)
        if first is not None and (int(first.width) // 2 * 2, int(first.height) // 2 * 2) == (W, H):
            p.settings.width = 0
            p.settings.height = 0
        else:
            p.settings.width = W
            p.settings.height = H
        return True

    def _shape_after_delete(self, removed):
        """После удаления клипов: если среди них была «плашка над видео»,
        схлопываем созданную ею пустую полосу сверху."""
        cands = sorted([c for c in removed if c is not None], key=lambda c: c.pos_y)
        for idx, c in enumerate(cands):
            bar = self._shape_top_bar_px(c)
            if bar <= 0:
                continue
            _W, H2, _fps = self.project.output_format()
            if not self._shape_collapse_top(bar):
                continue
            H = H2 - bar
            for other in cands[idx + 1:]:
                if other.has_video:
                    other.pos_y = round((other.pos_y * H2 - bar) / float(H), 6)
                    if other.box:
                        other.box = _mp.sanitize_box([other.box[0], other.box[1] * H2 / float(H)])

    def _apply_shape(self, v):
        """Поставить фигуру (и надпись, если задана) по значениям ShapeDialog."""
        p = self.project
        W, H, fps = p.output_format()
        lay = _api.shape_layout(v, W, H)
        path = _shape_png(v.get("color") or "#ffffff")
        proj_dur = p.duration()
        if v.get("whole") and proj_dur >= _mp.MIN_CLIP_S:
            start, dur = 0.0, proj_dur
        else:
            start = _mp.snap_to_frame(self.project_timeline.playhead, fps)
            dur = max(_mp.MIN_CLIP_S, float(v.get("duration") or 5.0))
        self._project_snapshot()
        if lay["bar"] > 0:
            self._shape_expand_top(W, H, lay["bar"])
        track = self._frame_free_track(start, start + dur)
        clip = _mp.Clip(
            src=path, in_s=0.0, out_s=dur, track=track, start=start,
            has_video=True, is_image=True, width=_SHAPE_PX, height=_SHAPE_PX,
            fps=0.0, src_duration=dur, fit="fill",
            pos_x=lay["pos"][0], pos_y=lay["pos"][1], scale=1.0,
            opacity=max(0.0, min(1.0, float(v.get("opacity", 1.0)))),
            box=list(lay["box"]), mask=dict(lay["mask"]),
        )
        p.append(clip)
        if lay["bar"] > 0:
            bars = getattr(self, "_shape_top_bars", None)
            if bars is None:
                bars = self._shape_top_bars = {}
            bars[clip.id] = int(lay["bar"])
        text = lay["text"]
        added_text = None
        if text.strip():
            style = {
                "size": float(lay["text_size"]),
                "bold": bool(v.get("bold", True)),
                "italic": False,
                "align": 5,
                "color": v.get("text_color") or "#000000",
                "outline": 0.0,
                "shadow": 0.0,
                "animation": "none",
            }
            font = str(v.get("font") or "").strip()
            if font:
                style["font"] = font
            added_text = _mp.TextItem(
                start=clip.start, end=clip.end, text=text, style=style,
                pos_x=clip.pos_x, pos_y=clip.pos_y,
            )
            p.texts.append(added_text)
            p.texts.sort(key=lambda t: (t.start, t.end))
        self._project_changed()
        self.project_timeline.select([clip.id], clip.id)
        if lay["bar"] > 0:
            self._proj_status("добавлена плашка над видео — двойной клик по надписи на "
                              "таймлайне, чтобы поправить текст")
        else:
            self._proj_status("добавлена фигура — тяните её и уголки рамки в окне просмотра; "
                              "обводка, тень и цвет — через ПКМ по клипу")
        return clip, added_text

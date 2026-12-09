# -*- coding: utf-8 -*-
# SI-HYX — Copyright (C) 2026 GoldensFire; GNU GPL v3 or later.
# See LICENSE and the public module for attribution and API.
"""FxPreviewView — экран просмотра проекта с эффектами. Public namespace:
edit_tab_widgets.

Обычный ЦП-виджет: кадр (QImage от FxPreview) вписан в виджет с полями,
поверх — короткая подпись состояния (рендер кадра, готовность кэша). На время
режима «просмотр с эффектами» он стоит в контейнере видео вместо холста
плеера (холст — нативное окно Qt Quick, поверх него обычный виджет не
нарисовать). Рамка выбранного клипа (ClipFrameEditor) — та же, что у
холста плеера, и с теми же сигналами.

Перенос рамки — вживую: кадр с эффектами рендерит ffmpeg, поэтому на время
переноса клип вырезается из показанного кадра и едет за курсором поверх
фона — того же кадра без этого клипа (set_ghost, рендер заранее). После
отпускания слой держится, пока не придёт новый кадр, — картинка не прыгает
назад. Фона ещё нет — клип едет поверх старого кадра."""
import math

import numpy as np

import edit_tab_widgets as _api

_DIFF = 24      # отличие от фона (0…255 по каналу), с которого пиксель — клипа


def _argb_array(img):
    """Копия QImage как массив (h, w, 4) uint8 в порядке ARGB32 (B, G, R, A)."""
    img = img.convertToFormat(_api.QImage.Format.Format_ARGB32)
    w, h, bpl = img.width(), img.height(), img.bytesPerLine()
    ptr = img.constBits()
    ptr.setsize(bpl * h)
    buf = np.frombuffer(ptr, np.uint8).reshape(h, bpl)
    return buf[:, :w * 4].reshape(h, w, 4).copy()


class FxPreviewView(_api.QWidget):
    """Кадр просмотра с эффектами и подпись состояния."""

    clipFrameEdited = _api.pyqtSignal(_api.QRectF, _api.QRectF)
    clipFramePicked = _api.pyqtSignal(_api.QPointF)
    cropApplied = _api.pyqtSignal()
    cropCancelled = _api.pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._img = None
        self._note = ""
        self._clip_frame = _api.ClipFrameEditor()
        self._ghost = None      # см. set_ghost
        self._layer = None      # слой клипа на время переноса (_build_layer)
        self._hold = False      # перенос отпущен — слой держится до нового кадра
        self._crop_mode = False
        self._crop_norm = None
        self._crop_drag = None
        self._crop_anchor = None
        self._crop_start_rect = None
        self._crop_apply_btn = _api.make_icon_btn("Применить", icon='fa5s.check', accent=True)
        self._crop_apply_btn.setParent(self)
        self._crop_apply_btn.setCursor(_api.Qt.CursorShape.PointingHandCursor)
        self._crop_apply_btn.setToolTip("Применить кадрирование (Enter)")
        self._crop_apply_btn.clicked.connect(self.apply_crop)
        self._crop_cancel_btn = _api.make_icon_btn("Отмена", icon='fa5s.times')
        self._crop_cancel_btn.setParent(self)
        self._crop_cancel_btn.setCursor(_api.Qt.CursorShape.PointingHandCursor)
        self._crop_cancel_btn.setToolTip("Отменить кадрирование (Esc)")
        self._crop_cancel_btn.clicked.connect(self.cancel_crop)
        for _b in (self._crop_apply_btn, self._crop_cancel_btn):
            _b.setVisible(False)
        self.setMouseTracking(True)
        self.setSizePolicy(_api.QSizePolicy.Policy.Expanding, _api.QSizePolicy.Policy.Expanding)
        self.setMinimumSize(160, 90)

    def set_image(self, img):
        self._img = img
        self._hold = False
        if not self._clip_frame.dragging():
            self._layer = None
        self._update_crop_buttons()
        self.update()

    def set_note(self, text):
        text = text or ""
        if text != self._note:
            self._note = text
            self.update()

    def has_image(self):
        return self._img is not None and not self._img.isNull()

    def clear(self):
        self._img = None
        self._ghost = self._layer = None
        self._hold = False
        self.update()

    def image_rect(self):
        img = self._img
        if img is None or img.isNull() or img.width() <= 0 or img.height() <= 0:
            return _api.QRectF(self.rect())
        k = min(self.width() / img.width(), self.height() / img.height())
        w, h = img.width() * k, img.height() * k
        return _api.QRectF((self.width() - w) / 2.0, (self.height() - h) / 2.0, w, h)

    # ── Рамка клипа проекта ───────────────────────────────────────────────────
    def set_clip_frame(self, rect):
        if self._clip_frame.set_rect(rect):
            self.update()

    def clip_frame_dragging(self):
        return self._clip_frame.dragging()

    # ── Живой перенос ────────────────────────────────────────────────────────
    def set_ghost(self, ghost):
        """Что нужно для переноса рамки вживую или None: {'clip' — рамка
        клипа, 'pad' — она же с обводкой и тенью (доли кадра), 'bg' — кадр
        без клипа (QImage) или None, 'opaque' — клип непрозрачен в своей
        рамке}. Фон пришёл посреди переноса — слой пересобирается с ним."""
        self._ghost = ghost
        lay = self._layer
        if (ghost is not None and ghost.get('bg') is not None and lay is not None
                and lay['bg'] is None and self._clip_frame.dragging()
                and self._same_rect(ghost['clip'], lay['clip'])):
            self._layer = self._build_layer(ghost) or lay
            self.update()

    @staticmethod
    def _same_rect(a, b):
        return (abs(a.x() - b.x()) < 1e-4 and abs(a.y() - b.y()) < 1e-4
                and abs(a.width() - b.width()) < 1e-4 and abs(a.height() - b.height()) < 1e-4)

    def _build_layer(self, g):
        """Слой клипа из показанного кадра: {'img', 'rect' (доли кадра),
        'clip' — рамка клипа на старте, 'bg'} или None. С фоном пиксели
        клипа (и его обводки, тени, прозрачных краёв) — те, что отличаются от
        фона; без фона — просто прямоугольник рамки."""
        img = self._img
        if img is None or img.isNull():
            return None
        W, H = img.width(), img.height()
        bg = g.get('bg')
        if bg is not None and (bg.isNull() or bg.size() != img.size()):
            bg = None
        clip = _api.QRectF(g['clip'])
        outer = _api.QRectF(g['pad']) if bg is not None else clip

        def px(r):
            x0 = max(0, int(math.floor(r.left() * W)))
            y0 = max(0, int(math.floor(r.top() * H)))
            x1 = min(W, int(math.ceil(r.right() * W)))
            y1 = min(H, int(math.ceil(r.bottom() * H)))
            return x0, y0, x1, y1

        x0, y0, x1, y1 = px(outer)
        if x1 - x0 < 2 or y1 - y0 < 2:
            return None
        crop = img.copy(x0, y0, x1 - x0, y1 - y0)
        if bg is not None:
            a = _argb_array(crop)
            b = _argb_array(bg.copy(x0, y0, x1 - x0, y1 - y0))
            diff = np.abs(a[..., :3].astype(np.int16) - b[..., :3].astype(np.int16)).max(axis=2)
            alpha = np.where(diff > _DIFF, 255, 0).astype(np.uint8)
            if g.get('opaque'):
                ix0, iy0, ix1, iy1 = px(clip)
                alpha[max(0, iy0 - y0):max(0, iy1 - y0), max(0, ix0 - x0):max(0, ix1 - x0)] = 255
            a[..., 3] = alpha
            a = np.ascontiguousarray(a)
            h, w = a.shape[:2]
            crop = _api.QImage(a.data, w, h, 4 * w, _api.QImage.Format.Format_ARGB32).copy()
        return {'img': crop, 'rect': _api.QRectF(x0 / W, y0 / H, (x1 - x0) / W, (y1 - y0) / H),
                'clip': clip, 'bg': bg}

    def _layer_live(self):
        return (self._layer is not None and self._clip_frame.rect is not None
                and (self._clip_frame.dragging() or self._hold))

    def _paint_layer(self, p, area):
        """Фон (или старый кадр) и слой клипа в рамке, где она сейчас."""
        lay = self._layer
        p.drawImage(area, lay['bg'] if lay['bg'] is not None else self._img)
        r0, r1, lr = lay['clip'], self._clip_frame.rect, lay['rect']
        kx = r1.width() / max(1e-9, r0.width())
        ky = r1.height() / max(1e-9, r0.height())
        tgt = _api.QRectF(r1.x() + (lr.x() - r0.x()) * kx, r1.y() + (lr.y() - r0.y()) * ky,
                          lr.width() * kx, lr.height() * ky)
        p.drawImage(self._clip_frame.screen_rect(tgt, area), lay['img'])

    # ── Кадрирование кадра проекта ───────────────────────────────────────────
    def set_crop_mode(self, on):
        on = bool(on)
        if on == self._crop_mode:
            return
        self._crop_mode = on
        if on:
            if self._crop_norm is None:
                self._crop_norm = _api.QRectF(0.0, 0.0, 1.0, 1.0)
            self.setFocusPolicy(_api.Qt.FocusPolicy.StrongFocus)
            self.setFocus()
        else:
            self._crop_drag = None
        self.setCursor(_api.Qt.CursorShape.CrossCursor if on else _api.Qt.CursorShape.ArrowCursor)
        self._update_crop_buttons()
        self.update()

    def has_crop(self):
        return self._crop_norm is not None

    def crop_norm(self):
        n = self._crop_norm
        if n is None or (n.width() >= 0.999 and n.height() >= 0.999):
            return None
        return n

    def apply_crop(self):
        n = self._crop_norm
        if n is not None and n.width() >= 0.999 and n.height() >= 0.999:
            self._crop_norm = None
        self._crop_mode = False
        self._crop_drag = None
        self.setCursor(_api.Qt.CursorShape.ArrowCursor)
        self._update_crop_buttons()
        self.update()
        self.cropApplied.emit()

    def cancel_crop(self):
        self.clear_crop()
        self.cropCancelled.emit()

    def clear_crop(self):
        self._crop_norm = None
        self._crop_mode = False
        self._crop_drag = None
        self.setCursor(_api.Qt.CursorShape.ArrowCursor)
        self._update_crop_buttons()
        self.update()

    def _widget_to_norm(self, wpt, clamp=True):
        vr = self.image_rect()
        if vr.width() <= 0 or vr.height() <= 0:
            return None
        nx = (wpt.x() - vr.left()) / vr.width()
        ny = (wpt.y() - vr.top()) / vr.height()
        if clamp:
            nx, ny = min(1.0, max(0.0, nx)), min(1.0, max(0.0, ny))
        return _api.QPointF(nx, ny)

    def _crop_rect_screen(self):
        n, vr = self._crop_norm, self.image_rect()
        if n is None or vr.width() <= 0:
            return _api.QRectF()
        return _api.QRectF(vr.left() + n.left() * vr.width(), vr.top() + n.top() * vr.height(),
                           n.width() * vr.width(), n.height() * vr.height())

    def _crop_handle_at(self, wpt):
        if not self.has_crop():
            return None
        r = self._crop_rect_screen()
        tol = 12.0
        mx, my = wpt.x(), wpt.y()
        if not (r.left() - tol <= mx <= r.right() + tol
                and r.top() - tol <= my <= r.bottom() + tol):
            return None
        near_l = abs(mx - r.left()) <= tol
        near_r = abs(mx - r.right()) <= tol
        near_t = abs(my - r.top()) <= tol
        near_b = abs(my - r.bottom()) <= tol
        if near_t and near_l: return 'tl'
        if near_t and near_r: return 'tr'
        if near_b and near_l: return 'bl'
        if near_b and near_r: return 'br'
        if near_t: return 't'
        if near_b: return 'b'
        if near_l: return 'l'
        if near_r: return 'r'
        if r.left() < mx < r.right() and r.top() < my < r.bottom():
            return 'move'
        return None

    @staticmethod
    def _crop_cursor(handle):
        return {
            'tl': _api.Qt.CursorShape.SizeFDiagCursor, 'br': _api.Qt.CursorShape.SizeFDiagCursor,
            'tr': _api.Qt.CursorShape.SizeBDiagCursor, 'bl': _api.Qt.CursorShape.SizeBDiagCursor,
            't': _api.Qt.CursorShape.SizeVerCursor, 'b': _api.Qt.CursorShape.SizeVerCursor,
            'l': _api.Qt.CursorShape.SizeHorCursor, 'r': _api.Qt.CursorShape.SizeHorCursor,
            'move': _api.Qt.CursorShape.SizeAllCursor,
        }.get(handle, _api.Qt.CursorShape.CrossCursor)

    def _drag_crop(self, npt):
        d, sr = self._crop_drag, self._crop_start_rect
        if sr is None:
            return
        l, t, r, bo = sr.left(), sr.top(), sr.right(), sr.bottom()
        minsz = 0.02
        if d == 'move':
            bw, bh = r - l, bo - t
            nl = min(max(l + npt.x() - self._crop_anchor.x(), 0.0), 1.0 - bw)
            nt = min(max(t + npt.y() - self._crop_anchor.y(), 0.0), 1.0 - bh)
            self._crop_norm = _api.QRectF(nl, nt, bw, bh)
            return
        if d == 'new':
            ax, ay = self._crop_anchor.x(), self._crop_anchor.y()
            x, y = min(max(npt.x(), 0.0), 1.0), min(max(npt.y(), 0.0), 1.0)
            self._crop_norm = _api.QRectF(
                min(ax, x), min(ay, y), abs(x - ax), abs(y - ay))
            return
        x, y = min(max(npt.x(), 0.0), 1.0), min(max(npt.y(), 0.0), 1.0)
        if 'l' in d: l = min(x, r - minsz)
        if 'r' in d: r = max(x, l + minsz)
        if 't' in d: t = min(y, bo - minsz)
        if 'b' in d: bo = max(y, t + minsz)
        self._crop_norm = _api.QRectF(l, t, r - l, bo - t)

    def _update_crop_buttons(self):
        show = self._crop_mode and self.has_crop() and self.has_image()
        if not show:
            if self._crop_apply_btn.isVisible():
                self._crop_apply_btn.setVisible(False)
                self._crop_cancel_btn.setVisible(False)
            return
        r = self._crop_rect_screen()
        aw, cw = self._crop_apply_btn.sizeHint(), self._crop_cancel_btn.sizeHint()
        gap = 6
        h = max(aw.height(), cw.height())
        total = aw.width() + cw.width() + gap
        x = int(r.right() - total)
        y = int(r.bottom() + gap)
        if y + h > self.height():
            y = int(r.bottom() - h - gap)
        x = max(2, min(x, self.width() - total - 2))
        y = max(2, min(y, self.height() - h - 2))
        self._crop_apply_btn.setGeometry(x, y, aw.width(), h)
        self._crop_cancel_btn.setGeometry(x + aw.width() + gap, y, cw.width(), h)
        self._crop_apply_btn.setVisible(True)
        self._crop_cancel_btn.setVisible(True)
        self._crop_apply_btn.raise_()
        self._crop_cancel_btn.raise_()

    def _paint_crop_overlay(self, p, vr):
        n = self._crop_norm
        r = _api.QRectF(vr.left() + n.left() * vr.width(), vr.top() + n.top() * vr.height(),
                        n.width() * vr.width(), n.height() * vr.height())
        clip = _api.QRectF(vr).intersected(_api.QRectF(self.rect()))
        r = r.intersected(clip)
        p.save()
        p.setRenderHint(_api.QPainter.RenderHint.Antialiasing, False)
        p.setPen(_api.Qt.PenStyle.NoPen)
        p.setBrush(_api.QColor(0, 0, 0, 120))
        p.drawRect(_api.QRectF(clip.left(), clip.top(), clip.width(), r.top() - clip.top()))
        p.drawRect(_api.QRectF(clip.left(), r.bottom(), clip.width(), clip.bottom() - r.bottom()))
        p.drawRect(_api.QRectF(clip.left(), r.top(), r.left() - clip.left(), r.height()))
        p.drawRect(_api.QRectF(r.right(), r.top(), clip.right() - r.right(), r.height()))
        p.setBrush(_api.Qt.BrushStyle.NoBrush)
        p.setPen(_api.QPen(_api.QColor(255, 255, 255, 80), 1))
        for i in (1, 2):
            gx = r.left() + r.width() * i / 3.0
            gy = r.top() + r.height() * i / 3.0
            p.drawLine(_api.QPointF(gx, r.top()), _api.QPointF(gx, r.bottom()))
            p.drawLine(_api.QPointF(r.left(), gy), _api.QPointF(r.right(), gy))
        p.setPen(_api.QPen(_api.QColor("#cdd6f4"), 1.5))
        p.drawRect(r)
        hs = 7.0
        p.setPen(_api.QPen(_api.QColor("#11111b"), 1))
        p.setBrush(_api.QColor("#cdd6f4"))
        cx, cy = (r.left() + r.right()) / 2.0, (r.top() + r.bottom()) / 2.0
        for hx, hy in ((r.left(), r.top()), (r.right(), r.top()),
                       (r.left(), r.bottom()), (r.right(), r.bottom()),
                       (cx, r.top()), (cx, r.bottom()),
                       (r.left(), cy), (r.right(), cy)):
            p.drawRect(_api.QRectF(hx - hs / 2, hy - hs / 2, hs, hs))
        p.restore()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._update_crop_buttons()

    def keyPressEvent(self, ev):
        if self._crop_mode:
            if ev.key() == _api.Qt.Key.Key_Escape:
                self.cancel_crop(); ev.accept(); return
            if self.has_crop() and ev.key() in (_api.Qt.Key.Key_Return, _api.Qt.Key.Key_Enter):
                self.apply_crop(); ev.accept(); return
        super().keyPressEvent(ev)

    def mousePressEvent(self, ev):
        if (self._crop_mode and ev.button() == _api.Qt.MouseButton.LeftButton
                and self.has_image()):
            pos = ev.position()
            vr = self.image_rect()
            handle = self._crop_handle_at(pos)
            if handle is not None:
                self._crop_drag = handle
                self._crop_anchor = self._widget_to_norm(pos, clamp=False)
                self._crop_start_rect = _api.QRectF(self._crop_norm)
                self.setCursor(self._crop_cursor(self._crop_drag))
            elif vr.contains(pos):
                n = self._widget_to_norm(pos)
                if n is not None:
                    self._crop_norm = _api.QRectF(n.x(), n.y(), 0.0, 0.0)
                    self._crop_drag = 'new'
                    self._crop_anchor = n
                    self._crop_start_rect = _api.QRectF(self._crop_norm)
                self.setCursor(self._crop_cursor(self._crop_drag))
            else:
                self._crop_norm = None
                self._crop_drag = None
                self.setCursor(_api.Qt.CursorShape.ArrowCursor)
            self._update_crop_buttons()
            self.update()
            ev.accept()
            return
        if ev.button() == _api.Qt.MouseButton.LeftButton and self.has_image():
            area = self.image_rect()
            pos = ev.position()
            if not self._clip_frame.press(pos, area):
                self.clipFramePicked.emit(_api.QPointF(
                    (pos.x() - area.left()) / max(1.0, area.width()),
                    (pos.y() - area.top()) / max(1.0, area.height())))
                self._clip_frame.press(pos, area)
            if self._clip_frame.dragging():
                self._hold = False
                g = self._ghost
                self._layer = (self._build_layer(g) if g is not None and self._clip_frame.rect
                               is not None and self._same_rect(g['clip'], self._clip_frame.rect)
                               else None)
                self.setCursor(self._clip_frame.cursor(self._clip_frame.hit(pos, area)))
                self.update()
            ev.accept()
            return
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev):
        if self._crop_mode and self.has_image():
            if self._crop_drag and (ev.buttons() & _api.Qt.MouseButton.LeftButton):
                npt = self._widget_to_norm(ev.position(), clamp=False)
                if npt is not None:
                    self._drag_crop(npt)
                    self._update_crop_buttons()
                    self.update()
                ev.accept()
                return
            pos = ev.position()
            handle = self._crop_handle_at(pos)
            if handle is not None or self.image_rect().contains(pos):
                self.setCursor(self._crop_cursor(handle))
            else:
                self.setCursor(_api.Qt.CursorShape.ArrowCursor)
            ev.accept()
            return
        area = self.image_rect()
        if self._clip_frame.dragging():
            if (ev.buttons() & _api.Qt.MouseButton.LeftButton
                    and self._clip_frame.move(ev.position(), area, ev.modifiers())):
                self.update()
            ev.accept()
            return
        handle = self._clip_frame.hit(ev.position(), area) if self.has_image() else None
        if handle is not None:
            self.setCursor(self._clip_frame.cursor(handle))
        else:
            self.unsetCursor()
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev):
        if (self._crop_mode and self._crop_drag is not None
                and ev.button() == _api.Qt.MouseButton.LeftButton):
            self._crop_drag = None
            n = self._crop_norm
            if n is not None and (n.width() < 0.02 or n.height() < 0.02):
                self._crop_norm = _api.QRectF(0.0, 0.0, 1.0, 1.0)
            else:
                self._crop_norm = _api.QRectF(n).normalized()
            self._update_crop_buttons()
            self.update()
            ev.accept()
            return
        if self._clip_frame.dragging() and ev.button() == _api.Qt.MouseButton.LeftButton:
            change = self._clip_frame.release()
            self._hold = change is not None and self._layer is not None
            if not self._hold:
                self._layer = None
            self.update()
            if change is not None:
                self.clipFrameEdited.emit(*change)
            ev.accept()
            return
        super().mouseReleaseEvent(ev)

    def paintEvent(self, ev):
        p = _api.QPainter(self)
        # В окне полного экрана поля вокруг кадра — чёрные, как у плеера.
        p.fillRect(self.rect(), _api.QColor(0, 0, 0) if self.window().isFullScreen()
                   else _api.QColor(_api.C['bg']))
        if self.has_image():
            p.setRenderHint(_api.QPainter.RenderHint.SmoothPixmapTransform, True)
            if self._layer_live():
                self._paint_layer(p, self.image_rect())
            else:
                p.drawImage(self.image_rect(), self._img)
            if self._crop_mode and self._crop_norm is not None:
                self._paint_crop_overlay(p, self.image_rect())
            else:
                self._clip_frame.paint(p, self.image_rect())
        if self._note:
            font = _api.QFont(self.font())
            font.setPixelSize(11)
            p.setFont(font)
            fm = _api.QFontMetrics(font)
            tw = fm.horizontalAdvance(self._note) + 12
            box = _api.QRectF(8, 8, tw, 18)
            p.setPen(_api.Qt.PenStyle.NoPen)
            p.setBrush(_api.QColor(0, 0, 0, 150))
            p.drawRoundedRect(box, 4, 4)
            p.setPen(_api.QColor("#ffffff"))
            p.drawText(box, int(_api.Qt.AlignmentFlag.AlignCenter), self._note)
        p.end()


FxPreviewView.__module__ = _api.__name__

# -*- coding: utf-8 -*-
# SI-HYX — Copyright (C) 2026 GoldensFire; GNU GPL v3 or later.
# See LICENSE and the public module for attribution and API.
"""Фигуры «Монтажа» (как «Элементы → Фигуры» в Filmora): окно новой фигуры
или плашки с надписью. Public namespace: edit_tab_dialogs.

Окно только собирает значения (ShapeDialog.values) и рисует схему кадра
(_ShapePreview); клип и текст проекта ставит вкладка
(si_hyx_parts/edit_tab/project_shapes.py). Раскладка фигуры в кадре —
shape_layout: ею пользуются и схема окна, и вкладка, поэтому схема совпадает
с тем, что ляжет в проект.

Места фигуры: «над видео» — кадр проекта становится выше на полосу, видео —
под ней (подпись как в мемах); «поверх видео» — сверху, по центру или снизу
кадра.

Текст проекта меряется в холсте высотой 288 (graph._TEXT_RES_Y): в режиме
«Авто» (fit_text_to_box) текст сам переносится по словам с выравниванием
строк по ширине, центрируется и получает максимальный кегль, при котором
целиком и с отступами помещается в фигуру."""
from PyQt6.QtCore import QRectF
from PyQt6.QtGui import (QBrush, QColor, QFont, QFontMetricsF, QLinearGradient,
                         QPainter, QPainterPath, QPen)
from PyQt6.QtWidgets import QApplication

import edit_tab_dialogs as _api
from si_hyx_parts.edit_tab_dialogs.project_props_dialog import _ColorButton

SHAPE_KINDS = (("rect", "Прямоугольник"), ("rounded", "Скруглённый прямоугольник"),
               ("square", "Квадрат"), ("circle", "Круг"), ("ellipse", "Эллипс"))
SHAPE_PLACES = (("above", "Над видео — кадр станет выше (подпись как в мемах)"),
                ("top", "Поверх видео, сверху"), ("center", "Поверх видео, по центру"),
                ("bottom", "Поверх видео, снизу"))
ROUND_RADIUS = 0.25          # скругление «скруглённого» — доля меньшей стороны
TEXT_RES_Y = 288             # холст текста проекта по высоте (graph._TEXT_RES_Y)
_MIN_PART = 0.02             # сторона фигуры — не меньше (layers.MIN_PART)
_MAX_SIDE = 8192             # сторона кадра проекта — не больше (schema._MAX_SIDE)
_EDGE = 0.03                 # отступ неполной по ширине фигуры от края кадра


def _font_metrics(font_family, bold):
    """QFontMetricsF при опорном размере 100 px (или None без QApplication)."""
    if QApplication.instance() is None:
        return None
    f = QFont(str(font_family or ""))
    f.setBold(bool(bold))
    f.setPixelSize(100)
    return QFontMetricsF(f)


def _greedy_wrap_words(words, max_w, measure_w):
    """Разбить список слов на строки не шире max_w; слово длиннее max_w
    режется по символам, чтобы строка не вылезала за край фигуры."""
    lines = []
    cur = ""
    for w in words:
        cand = f"{cur} {w}" if cur else w
        if measure_w(cand) <= max_w:
            cur = cand
            continue
        if cur:
            lines.append(cur)
            cur = ""
        if measure_w(w) <= max_w:
            cur = w
        else:
            part = ""
            for ch in w:
                if part and measure_w(part + ch) > max_w:
                    lines.append(part)
                    part = ch
                else:
                    part += ch
            cur = part
    if cur:
        lines.append(cur)
    return lines


def _wrap_text(text, max_w, measure_w, balance=False):
    """Перенос абзацев text по ширине max_w. При balance=True выравнивает
    ширину строк абзаца (без сиротского последнего слова)."""
    out = []
    for para in str(text or "").splitlines():
        words = para.split()
        if not words:
            out.append("")
            continue
        lines = _greedy_wrap_words(words, max_w, measure_w)
        if balance and len(lines) >= 2 and all(measure_w(w) <= max_w for w in words):
            target_n = len(lines)
            lo = max(measure_w(w) for w in words)
            hi = max_w
            best = lines
            for _ in range(9):
                mid = (lo + hi) * 0.5
                cand = _greedy_wrap_words(words, mid, measure_w)
                if len(cand) <= target_n:
                    best = cand
                    hi = mid
                else:
                    lo = mid
            lines = best
        out.extend(lines)
    return out


def fit_text_to_box(text, box_w, box_h, frame_w, frame_h, font_family="",
                    bold=True, round_shape=False, auto=True, manual_size=0.0):
    """Подогнать надпись в прямоугольник box_w × box_h (доли кадра
    frame_w × frame_h). Возвращает (текст_с_переносами, кегль_в_холсте_288).

    При auto=True: подбирает максимальный кегль с автоматическим переносом
    строк по словам и балансировкой ширины строк. При auto=False: берёт
    manual_size и переносит только строки, не влезающие по ширине."""
    raw = str(text or "").strip("\n")
    res_x = TEXT_RES_Y * frame_w / float(max(1, frame_h))
    avail_w = max(8.0, box_w * res_x * (0.72 if round_shape else 0.88))
    avail_h = max(8.0, box_h * TEXT_RES_Y * (0.72 if round_shape else 0.82))
    fm = _font_metrics(font_family, bold)
    if fm is not None and fm.height() > 0:
        # В ASS Fontsize = полная высота строки (ascent + descent), а не em-квадрат.
        h_ref = float(fm.height())
        measure_w = lambda s: fm.horizontalAdvance(s) / h_ref * 105.0
        line_ratio = max(1.05, fm.lineSpacing() / h_ref)
    else:
        measure_w = lambda s: len(s) * 56.0
        line_ratio = 1.15
    if not raw.strip():
        return "", round(max(6.0, min(32.0, avail_h * 0.45)), 1)

    if not auto and manual_size > 0:
        sz = max(4.0, min(200.0, float(manual_size)))
        max_w_100 = avail_w / (sz / 100.0)
        lines = _wrap_text(raw, max_w_100, measure_w, balance=False)
        return "\n".join(lines), round(sz, 1)

    max_cap = 56.0 if box_h <= 0.35 else 160.0
    hi = max(6.0, min(max_cap, avail_h / line_ratio * 0.92))
    lo = 4.0

    def fits(sz):
        max_w_100 = avail_w / (sz / 100.0)
        lines = _wrap_text(raw, max_w_100, measure_w, balance=False)
        if not lines:
            return True
        return (len(lines) * sz * line_ratio <= avail_h + 1e-6
                and all(measure_w(ln) <= max_w_100 + 1e-3 for ln in lines))

    best = lo
    if fits(hi):
        best = hi
    else:
        for _ in range(18):
            mid = (lo + hi) * 0.5
            if fits(mid):
                best = mid
                lo = mid
            else:
                hi = mid
    lines = _wrap_text(raw, avail_w / (best / 100.0), measure_w, balance=True)
    return "\n".join(lines), round(best, 1)


def auto_text_size(text, box_w, box_h, frame_w, frame_h, round_shape=False):
    """Кегль текста проекта (холст высотой 288) для заданного прямоугольника."""
    _wrapped, sz = fit_text_to_box(text, box_w, box_h, frame_w, frame_h,
                                   round_shape=round_shape, auto=True)
    return sz


def shape_layout(v, frame_w, frame_h):
    """Где фигура из значений окна v (ShapeDialog.values) в кадре проекта
    frame_w × frame_h. Возвращает словарь: frame — (ширина, высота) кадра
    после правки (у «над видео» выше на bar пикселей), bar — высота полосы
    (0 у «поверх видео»), box — [ширина, высота] фигуры в долях нового
    кадра, pos — её центр, mask — форма (поле Clip.mask), text — надпись
    с переносами строк, text_size — кегль надписи."""
    W, H = max(2, int(frame_w)), max(2, int(frame_h))
    kind, place = v.get("kind", "rect"), v.get("place", "top")
    if place == "above":
        # Кратно 4: половина полосы чётная, fit_chain + place_chain ставят
        # видео ровно под полосу без сдвига на пиксель.
        want = max(4, int(round(H * max(_MIN_PART, float(v.get("height", 0.25))) / 4.0)) * 4)
        bar = max(0, min(want, (_MAX_SIDE - H) // 4 * 4))
        H2 = H + bar
        box = [1.0, max(_MIN_PART, round(bar / float(H2), 6))]
        pos = (0.5, round(bar / 2.0 / H2, 6))
        frame = (W, H2)
        kind = "rect"
    else:
        bar, frame = 0, (W, H)
        bh = max(_MIN_PART, min(1.0, float(v.get("height", 0.2))))
        bw = max(_MIN_PART, min(1.0, float(v.get("width", 1.0))))
        if kind in ("square", "circle"):
            bw = max(_MIN_PART, bh * H / float(W))
        m = 0.0 if bw >= 0.999 else _EDGE
        y = {"top": bh / 2.0 + m, "bottom": 1.0 - bh / 2.0 - m}.get(place, 0.5)
        box, pos = [round(bw, 6), round(bh, 6)], (0.5, round(y, 6))
    if kind == "rounded":
        mask = {"shape": "rect", "radius": ROUND_RADIUS}
    elif kind in ("circle", "ellipse"):
        mask = {"shape": "ellipse"}
    else:
        mask = {}
    auto = bool(v.get("auto_text", float(v.get("size") or 0.0) <= 0))
    wrapped, size = fit_text_to_box(
        v.get("text", ""), box[0], box[1], frame[0], frame[1],
        font_family=v.get("font", ""), bold=bool(v.get("bold", True)),
        round_shape=bool(mask.get("shape") == "ellipse"),
        auto=auto, manual_size=float(v.get("size") or 0.0),
    )
    return {"frame": frame, "bar": bar, "box": box, "pos": pos, "mask": mask,
            "text": wrapped, "text_size": size, "kind": kind}


class _ShapePreview(_api.QWidget):
    """Схема кадра: где ляжет фигура, какого она цвета и как на ней надпись."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(360, 200)
        self._v, self._frame = {}, (1280, 720)

    def set_state(self, values, frame_w, frame_h):
        self._v, self._frame = dict(values), (frame_w, frame_h)
        self.update()

    def paintEvent(self, _e):
        v = self._v
        if not v:
            return
        lay = shape_layout(v, *self._frame)
        W2, H2 = lay["frame"]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        k = min((self.width() - 8) / float(W2), (self.height() - 8) / float(H2))
        fw, fh = W2 * k, H2 * k
        fr = QRectF((self.width() - fw) / 2.0, (self.height() - fh) / 2.0, fw, fh)
        p.fillRect(fr, QColor("#000000"))
        # Видео: под полосой «над видео» или во весь кадр.
        top = fr.top() + lay["bar"] * k
        vid = QRectF(fr.left(), top, fw, fr.bottom() - top)
        grad = QLinearGradient(vid.topLeft(), vid.bottomRight())
        grad.setColorAt(0.0, QColor("#3b4261"))
        grad.setColorAt(1.0, QColor("#1f2335"))
        p.fillRect(vid, QBrush(grad))
        p.setPen(QColor("#7f849c"))
        f = QFont(self.font())
        f.setPointSize(10)
        p.setFont(f)
        p.drawText(vid, int(_api.Qt.AlignmentFlag.AlignCenter), "видео")
        # Фигура.
        bw, bh = lay["box"][0] * fw, lay["box"][1] * fh
        cx, cy = fr.left() + lay["pos"][0] * fw, fr.top() + lay["pos"][1] * fh
        sr = QRectF(cx - bw / 2.0, cy - bh / 2.0, bw, bh)
        col = QColor(v.get("color") or "#ffffff")
        col.setAlphaF(max(0.0, min(1.0, float(v.get("opacity", 1.0)))))
        path = QPainterPath()
        if lay["mask"].get("shape") == "ellipse":
            path.addEllipse(sr)
        elif lay["mask"].get("radius"):
            r = lay["mask"]["radius"] * min(bw, bh)
            path.addRoundedRect(sr, r, r)
        else:
            path.addRect(sr)
        p.save()
        p.setClipRect(fr)
        p.fillPath(path, col)
        text = lay["text"]
        if text.strip():
            tf = QFont(str(v.get("font") or ""))
            tf.setBold(bool(v.get("bold", True)))
            fm = _font_metrics(v.get("font", ""), bool(v.get("bold", True)))
            em_k = (100.0 / fm.height()) if (fm is not None and fm.height() > 0) else 0.85
            tf.setPixelSize(max(1, int(round(lay["text_size"] / TEXT_RES_Y * fh * em_k))))
            p.setFont(tf)
            p.setPen(QPen(QColor(v.get("text_color") or "#000000")))
            p.drawText(sr, int(_api.Qt.AlignmentFlag.AlignCenter), text)
        p.restore()
        p.setPen(QPen(QColor("#585b70"), 1))
        p.setBrush(_api.Qt.BrushStyle.NoBrush)
        p.drawRect(fr)
        p.end()


class ShapeDialog(_api.QDialog):
    """Новая фигура или плашка с надписью: вид, место, размер, цвет, надпись
    и длина. frame_w/frame_h — кадр проекта сейчас; has_video — в проекте
    есть видео (без него нет места «над видео»)."""

    def __init__(self, frame_w, frame_h, kind="rect", place="top", has_video=True,
                 parent=None):
        super().__init__(parent)
        self.setWindowTitle("Фигура")
        self.setMinimumWidth(560)
        self._frame = (max(2, int(frame_w)), max(2, int(frame_h)))
        lay = _api.QVBoxLayout(self)
        self.preview = _ShapePreview()
        lay.addWidget(self.preview, 1)

        form = _api.QFormLayout()
        lay.addLayout(form)
        self.kind = _api.QComboBox()
        for key, name in SHAPE_KINDS:
            self.kind.addItem(name, key)
        self.kind.setCurrentIndex(max(0, self.kind.findData(kind)))
        form.addRow("Фигура", self.kind)
        self.place = _api.QComboBox()
        for key, name in SHAPE_PLACES:
            if key == "above" and not has_video:
                continue
            self.place.addItem(name, key)
        self.place.setCurrentIndex(max(0, self.place.findData(place)))
        form.addRow("Где", self.place)
        self.width_pct = _api.QSpinBox()
        self.width_pct.setRange(2, 100)
        self.width_pct.setSuffix(" %")
        self.height_pct = _api.QSpinBox()
        self.height_pct.setRange(2, 100)
        self.height_pct.setSuffix(" %")
        self.lbl_width = _api.QLabel("Ширина (от кадра)")
        self.lbl_height = _api.QLabel("Высота (от кадра)")
        form.addRow(self.lbl_width, self.width_pct)
        form.addRow(self.lbl_height, self.height_pct)
        color_row = _api.QHBoxLayout()
        self.color = _ColorButton("#ffffff")
        self.opacity = _api.QSpinBox()
        self.opacity.setRange(5, 100)
        self.opacity.setSuffix(" %")
        self.opacity.setValue(100)
        self.opacity.setToolTip("Непрозрачность фигуры")
        color_row.addWidget(self.color)
        color_row.addWidget(_api.QLabel("непрозрачность"))
        color_row.addWidget(self.opacity)
        color_row.addStretch(1)
        form.addRow("Цвет", color_row)

        form.addRow(_api.make_divider())
        self.text = _api.QPlainTextEdit()
        self.text.setPlaceholderText("Надпись на фигуре (можно оставить пустой)")
        self.text.setFixedHeight(64)
        form.addRow("Надпись", self.text)
        st = _api.DEFAULT_SUBTITLE_STYLE
        font_row = _api.QHBoxLayout()
        self.font = _api.QFontComboBox()
        self.font.setCurrentFont(QFont(str(st.get("font") or "")))
        self.bold = _api.QCheckBox("Жирный")
        self.bold.setChecked(True)
        font_row.addWidget(self.font, 1)
        font_row.addWidget(self.bold)
        form.addRow("Шрифт", font_row)
        text_row = _api.QHBoxLayout()
        self.text_color = _ColorButton("#000000")
        self.auto_text = _api.QCheckBox("Авто (размер и перенос)")
        self.auto_text.setChecked(True)
        self.auto_text.setToolTip("Сам подбирает размер шрифта, центрирует и "
                                  "переносит текст на следующую строку")
        self.size = _api.QDoubleSpinBox()
        self.size.setRange(4.0, 200.0)
        self.size.setDecimals(1)
        self.size.setSingleStep(1.0)
        self.size.setValue(24.0)
        self.size.setToolTip("Кегль в кадре высотой 288")
        text_row.addWidget(self.text_color)
        text_row.addWidget(self.auto_text)
        text_row.addWidget(_api.QLabel("кегль"))
        text_row.addWidget(self.size)
        text_row.addStretch(1)
        form.addRow("Цвет текста", text_row)

        form.addRow(_api.make_divider())
        dur_row = _api.QHBoxLayout()
        self.whole = _api.QCheckBox("На всё видео")
        self.whole.setChecked(has_video)
        self.duration = _api.QDoubleSpinBox()
        self.duration.setRange(0.1, 3600.0)
        self.duration.setDecimals(1)
        self.duration.setSuffix(" с")
        self.duration.setValue(5.0)
        self.lbl_from = _api.QLabel("или от плейхеда:")
        dur_row.addWidget(self.whole)
        dur_row.addSpacing(10)
        dur_row.addWidget(self.lbl_from)
        dur_row.addWidget(self.duration)
        dur_row.addStretch(1)
        form.addRow("Длина", dur_row)
        self.hint = _api.QLabel("")
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet(f"color: {_api.C['text3']};")
        lay.addWidget(self.hint)

        bb = _api.QDialogButtonBox(_api.QDialogButtonBox.StandardButton.Ok
                                   | _api.QDialogButtonBox.StandardButton.Cancel)
        bb.button(_api.QDialogButtonBox.StandardButton.Ok).setText("Добавить")
        bb.button(_api.QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

        if self.place.currentData() == "above":
            self.width_pct.setValue(100)
            self.height_pct.setValue(25)
        else:
            self._kind_defaults()
        for sig in (self.kind.currentIndexChanged, self.place.currentIndexChanged,
                    self.width_pct.valueChanged, self.height_pct.valueChanged,
                    self.opacity.valueChanged, self.text.textChanged,
                    self.font.currentFontChanged, self.bold.toggled,
                    self.auto_text.toggled, self.size.valueChanged, self.whole.toggled):
            sig.connect(self._sync)
        self.color.clicked.connect(self._sync)
        self.text_color.clicked.connect(self._sync)
        self.kind.currentIndexChanged.connect(self._kind_defaults)
        self._sync()
        self.text.setFocus()

    def _kind_defaults(self):
        """Размер по умолчанию для выбранной фигуры: прямоугольник — полоса во
        всю ширину, квадрат и круг — по высоте, эллипс — овал."""
        if self.place.currentData() == "above":
            return
        w, h = {"rect": (100, 20), "rounded": (80, 20), "square": (60, 40),
                "circle": (60, 40), "ellipse": (60, 30)}.get(self.kind.currentData(), (100, 20))
        self.width_pct.setValue(w)
        self.height_pct.setValue(h)

    def _sync(self, *_a):
        above = self.place.currentData() == "above"
        kind = self.kind.currentData()
        self.kind.setEnabled(not above)
        self.width_pct.setEnabled(not above and kind not in ("square", "circle"))
        self.lbl_height.setText("Высота полосы (от видео)" if above else "Высота (от кадра)")
        self.whole.setEnabled(not above)
        if above and not self.whole.isChecked():
            self.whole.setChecked(True)
        whole = self.whole.isChecked()
        self.duration.setEnabled(not whole)
        self.lbl_from.setEnabled(not whole)
        auto = self.auto_text.isChecked()
        self.size.setEnabled(not auto)
        v = self.values()
        if auto:
            lay = shape_layout(v, *self._frame)
            self.size.blockSignals(True)
            self.size.setValue(lay["text_size"])
            self.size.blockSignals(False)
        if above:
            self.hint.setText("Кадр проекта станет выше на полосу, видео опустится под неё; "
                              "в режиме «Авто» надпись сама переносится по строкам и "
                              "центрируется. Отменить — Ctrl+Z.")
        else:
            self.hint.setText("Фигуру потом можно двигать и тянуть за уголки прямо в окне "
                              "просмотра — надпись на ней поедет следом. Обводка, тень и "
                              "эффекты — в свойствах клипа.")
        self.preview.set_state(v, *self._frame)

    def values(self):
        auto = self.auto_text.isChecked()
        return {"kind": self.kind.currentData(), "place": self.place.currentData(),
                "width": self.width_pct.value() / 100.0,
                "height": self.height_pct.value() / 100.0,
                "color": self.color.color(), "opacity": self.opacity.value() / 100.0,
                "text": self.text.toPlainText(), "font": self.font.currentFont().family(),
                "bold": self.bold.isChecked(), "text_color": self.text_color.color(),
                "auto_text": auto, "size": 0.0 if auto else self.size.value(),
                "whole": self.whole.isChecked(), "duration": self.duration.value()}


ShapeDialog.__module__ = _api.__name__

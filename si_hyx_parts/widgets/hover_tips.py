# -*- coding: utf-8 -*-
# SI-HYX — Copyright (C) 2026 GoldensFire; GNU GPL v3 or later.
# See LICENSE and the public module for attribution and API.
"""Подсказки при наведении: всплывающее окно и менеджер наведения. Public namespace: widgets."""
import ctypes as _ctypes
import os as _os
import sys as _sys
import time
import widgets as _api
from PyQt6.QtGui import QCursor, QPalette
from PyQt6.QtWidgets import QGroupBox, QStyleOptionGroupBox, QStylePainter
from .info_tip_frame import source_is_current
from weakref import ref
from PyQt6.QtCore import Qt


_SCREENSHOT_KEYS = frozenset((
    Qt.Key.Key_Shift, Qt.Key.Key_Control, Qt.Key.Key_Alt, Qt.Key.Key_AltGr,
    Qt.Key.Key_Meta, Qt.Key.Key_Super_L, Qt.Key.Key_Super_R,
    Qt.Key.Key_Print, Qt.Key.Key_SysReq,
))

_SCREENSHOT_PROCS = frozenset((
    "screenclippinghost.exe", "snippingtool.exe", "snipandsketch.exe",
    "sharex.exe", "lightshot.exe", "flameshot.exe", "greenshot.exe",
    "picpick.exe", "gyazo.exe", "monosnap.exe", "joxi.exe",
))


def _is_screenshot_key_event(ev) -> bool:
    """Клавиши-модификаторы, PrintScreen и сочетания с Win (напр. Win+Shift+S)
    не должны прятать всплывающую подсказку."""
    try:
        key = ev.key()
        mods = ev.modifiers()
    except Exception:
        return False
    if key in _SCREENSHOT_KEYS:
        return True
    if mods & Qt.KeyboardModifier.MetaModifier:
        return True
    return False


def _is_screenshot_capture_active() -> bool:
    """True на Windows во время захвата скриншота (Win+Shift+S, PrintScreen,
    оверлей Snipping Tool / ShareX и т.п.), чтобы подсказка осталась на снимке."""
    if _sys.platform != "win32":
        return False
    try:
        user32 = _ctypes.windll.user32
        # Физически зажаты Win (левая/правая) или PrintScreen.
        for vk in (0x5B, 0x5C, 0x2C):
            if user32.GetAsyncKeyState(vk) & 0x8000:
                return True
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False
        pid = _ctypes.c_ulong(0)
        user32.GetWindowThreadProcessId(hwnd, _ctypes.byref(pid))
        if not pid.value:
            return False
        kernel32 = _ctypes.windll.kernel32
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not hproc:
            return False
        try:
            buf = _ctypes.create_unicode_buffer(512)
            size = _ctypes.c_ulong(len(buf))
            if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, _ctypes.byref(size)):
                exe = _os.path.basename(buf.value).lower()
                if exe in _SCREENSHOT_PROCS:
                    return True
        finally:
            kernel32.CloseHandle(hproc)
    except Exception:
        pass
    return False


def _dev_tip_editor():
    """Dev-only редактор подсказок (в релизной сборке всегда None)."""
    if getattr(_sys, "frozen", False):
        return None
    try:
        from .dev_tooltip_editor import get_dev_tooltip_editor
        return get_dev_tooltip_editor()
    except Exception:
        return None


# --- Информационные подсказки "ⓘ" для пунктов настроек ---
class _InfoTipPopup(_api.QLabel):
    """Единый всплывающий ярлык-подсказка для значков ⓘ.

    Почему не QToolTip: его глобальный менеджер на крошечном виджете реагирует
    на каждое микродвижение мыши, повторно показывая/пряча окно — отсюда
    «мерцание» и «подлагивание» первые 1-2 секунды. Здесь собственный
    фреймлес-попап: прозрачен для мыши и не активируется, показывается строго
    по enter и прячется по leave значка — циклов enter/leave не возникает."""
    _instance = None

    @classmethod
    def instance(cls):
        if cls._instance is None:
            cls._instance = _api._InfoTipPopup()
        return cls._instance

    def __init__(self):
        super().__init__(None)
        self._anchor = None
        self._anchor_obj = None
        self._source_ref = None
        self._source_point = None
        self._source_region = None
        self._hover_managed = False
        # WindowTransparentForInput — прозрачность для мыши на уровне САМОЙ
        # Windows. Одного WA_TransparentForMouseEvents у окна верхнего уровня
        # мало: курсор, заехавший на попап (он стоит справа-снизу от курсора,
        # а таблицы читают сверху вниз), уводил Leave у таблицы — попап
        # прятался, курсор снова над таблицей, и подсказка появлялась заново
        # только после паузы. Выглядело это как «лагающая» подсказка.
        self.setWindowFlags(_api.Qt.WindowType.ToolTip
                            | _api.Qt.WindowType.FramelessWindowHint
                            | _api.Qt.WindowType.WindowTransparentForInput)
        self.setAttribute(_api.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(_api.Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setWordWrap(True)
        self.setMaximumWidth(360)
        self.setObjectName("infoTip")
        self.setStyleSheet(
            "#infoTip{background:#1e1e2e;color:#cdd6f4;border:1px solid #585b70;"
            "border-radius:6px;padding:6px 8px;font-size:12px;}")

    def _fit_size(self, text):
        """Ставит текст и приводит попап к его настоящему размеру.

        При включённом wordWrap() QLabel::sizeHint() применяет эвристику
        соотношения сторон и сжимает даже короткую фразу из двух слов до
        двух строк, а длинный абзац — в узкую колонку с заниженной высотой.
        Поэтому сначала замеряем естественную ширину без переноса: если
        текст влезает в maximumWidth(), показываем его без лишних переносов;
        иначе ужимаем ровно до maximumWidth() и считаем высоту через
        heightForWidth()."""
        self.setWordWrap(False)
        self.setText(text)
        unwrapped = self.sizeHint()
        max_w = self.maximumWidth()
        if unwrapped.width() <= max_w:
            w, h = unwrapped.width(), unwrapped.height()
            self.setWordWrap(True)
            h_wrap = self.heightForWidth(w) or 0
            if h_wrap > h:
                w = min(w + 2, max_w)
                h = max(h, self.heightForWidth(w) or 0)
        else:
            self.setWordWrap(True)
            w = max_w
            h = max(unwrapped.height(), self.heightForWidth(w) or 0)
        self.resize(w, h)

    def _place(self, x, y, flip_top, screen_geo):
        """Двигает попап в (x, y), не выпуская его за пределы экрана.

        Не влезает снизу — уходит НАД точкой привязки (flip_top), а не просто
        прижимается к нижнему краю: иначе попап накрыл бы то, к чему относится."""
        try:
            sg = screen_geo
            if sg is not None:
                if x + self.width() > sg.right(): x = sg.right() - self.width() - 4
                if x < sg.left(): x = sg.left() + 4
                if y + self.height() > sg.bottom():
                    y = flip_top - self.height() - 4
                if y < sg.top(): y = sg.top() + 4
        except Exception:
            pass
        self.move(x, y); self.show(); self.raise_()
        dev = _dev_tip_editor()
        if dev is not None:
            dev.on_popup_shown(self)

    def show_for(self, badge, text):
        if _api.QApplication.activePopupWidget() is not None:
            self.hide()
            return
        # Уже показываем ровно эту подсказку — не дёргаем show()/move() повторно.
        # При перестроении виджетов под курсором (списки/плитки) ToolTip-события
        # повторяются с тем же текстом; без этой проверки попап моргал.
        if self.isVisible() and self.text() == text and self._anchor == id(badge):
            return
        self._prepare_new_tip(badge, managed=True)
        self._fit_size(text)
        # Для высокого QGroupBox (напр. «Дописать варианты названий») нижний край
        # всего виджета находится на сотни пикселей ниже заголовка/галочки —
        # привязываем подсказку непосредственно к заголовку группы.
        anchor_rect = badge.rect()
        if isinstance(badge, QGroupBox) and badge.title():
            try:
                opt = QStyleOptionGroupBox()
                badge.initStyleOption(opt)
                st = badge.style()
                lbl_r = st.subControlRect(
                    _api.QStyle.ComplexControl.CC_GroupBox, opt,
                    _api.QStyle.SubControl.SC_GroupBoxLabel, badge)
                chk_r = st.subControlRect(
                    _api.QStyle.ComplexControl.CC_GroupBox, opt,
                    _api.QStyle.SubControl.SC_GroupBoxCheckBox, badge)
                if lbl_r.isValid() and chk_r.isValid():
                    title_r = lbl_r.united(chk_r)
                elif lbl_r.isValid():
                    title_r = lbl_r
                else:
                    title_r = chk_r
                if title_r.isValid() and title_r.height() > 0:
                    anchor_rect = title_r
            except Exception:
                pass
        # Ниже-правее значка — курсор на значке не попадёт на попап (иначе цикл).
        gp = badge.mapToGlobal(anchor_rect.bottomLeft())
        try:
            scr = badge.screen()
            sg = scr.availableGeometry() if scr else None
        except Exception:
            sg = None
        # Не влезло снизу — показываем над самим виджетом (его верхний край).
        top = badge.mapToGlobal(anchor_rect.topLeft()).y()
        self._place(gp.x(), gp.y() + 4, top, sg)

    def show_at(self, global_point, text, owner=None, managed=False, region=None):
        """Показывает подсказку у заданной глобальной точки (напр. у курсора над
        ячейкой дерева). Тот же стабильный попап, что и у значков ⓘ."""
        if _api.QApplication.activePopupWidget() is not None:
            self.hide()
            return
        if not text:
            return
        if owner is not None and not source_is_current(owner, global_point, region):
            return
        if (self.isVisible() and self.text() == text
                and self._anchor == (id(owner) if owner is not None else None)):
            self._source_point = global_point if owner is not None else None
            self._source_region = region
            return
        self._prepare_new_tip(owner, global_point if owner is not None else None,
                              managed=managed, region=region)
        self._fit_size(text)
        try:
            scr = _api.QApplication.screenAt(global_point)
            sg = scr.availableGeometry() if scr else None
        except Exception:
            sg = None
        self._place(global_point.x() + 16, global_point.y() + 18,
                    global_point.y() - 2, sg)

    def hideEvent(self, event):
        # Когда спрятана последняя подсказка: следующая в ближайшие секунды
        # показывается без задержки (HoverTipManager.TIP_ASLEEP_MS).
        self._hidden_at = time.monotonic()
        dev = _dev_tip_editor()
        if dev is not None:
            dev.on_popup_hidden(self)
        super().hideEvent(event)

    def hide_for(self, widget):
        """Уход старого виджета не должен закрывать подсказку нового."""
        if self._anchor == id(widget):
            dev = _dev_tip_editor()
            if dev is not None and dev.defer_hide(self):
                return
            self.hide()

    def _prepare_new_tip(self, owner, point=None, managed=False, region=None):
        """Готовит попап к НОВОЙ подсказке: своё нативное окно и её источник.

    Попап один на всё приложение, но окно Windows у каждой новой подсказки
    своё. Спрятанное окно DWM не забывает: на следующий show() он выводит
    ПОСЛЕДНИЙ кадр этого окна — текст прошлой подсказки, обрезанный под новый
    размер, — а новая отрисовка доходит до экрана кадром позже. Это и было
    «первые доли секунды видна не та подсказка» (снимки экрана по кадрам:
    26 показов из 32). Прятать окно прозрачностью до первой отрисовки
    бесполезно: смена прозрачности доходит до DWM раньше нового содержимого.
    У нового окна прошлого кадра нет, и DWM не выводит его до первой
    отрисовки (0 из 32). destroy() — штатный путь Qt: show() создаст окно
    заново, флаги, атрибуты и стиль виджета сохраняются."""
        if self.testAttribute(Qt.WidgetAttribute.WA_WState_Created):
            self.hide()
            self.destroy()
        # Якорь держим самим объектом, а не одним id(). Виджетам, которые
        # создал Qt или чья питоновская обёртка уже собрана (значки первых
        # вкладок, viewport таблиц), PyQt на каждый вызов выдаёт НОВУЮ обёртку:
        # id() того же значка менялся, а освободившийся адрес доставался чужой
        # обёртке. Повторный показ выглядел новой подсказкой и пересоздавал
        # окно, а hide_for(посторонний QWindow) прятал её — подсказка мигала
        # десятки раз в секунду и вставала лишь случайно, через секунды. Пока
        # ссылка жива, PyQt отдаёт для того же объекта эту же обёртку.
        self._anchor_obj = owner
        self._anchor = id(owner) if owner is not None else None
        self._source_ref = ref(owner) if owner is not None else None
        self._source_point = point
        self._source_region = region
        self._hover_managed = managed

_InfoTipPopup.__module__ = _api.__name__
_api._InfoTipPopup = _InfoTipPopup

def _enable_clear_button(ed) -> None:
    """Включает крестик «очистить» у поля ввода, если он там уместен.

    Не трогаем: поля только для чтения (стирать нечего), пароли (крестик выдаёт
    длину), внутренние строки счётчиков/выпадающих списков (там свои кнопки, и
    крестик влезал бы в стрелку) и редакторы ячеек в таблицах (правку и так
    завершают Enter/Esc).
    """
    try:
        if ed.isReadOnly() or ed.echoMode() != _api.QLineEdit.EchoMode.Normal:
            return
        parent = ed.parentWidget()
        if isinstance(parent, (_api.QAbstractSpinBox, _api.QComboBox)):
            return
        # редактор ячейки живёт на viewport'е таблицы/списка
        if parent is not None and isinstance(parent.parentWidget(), _api.QAbstractItemView):
            return
        ed.setClearButtonEnabled(True)
    except Exception:
        pass

_enable_clear_button.__module__ = _api.__name__
_api._enable_clear_button = _enable_clear_button

# Отступ текста от левой рамки счётчика: рамка 1 px + padding 7 px из правила
# QSpinBox в config.STYLESHEET.
_SPIN_EDIT_INSET = 8


def _inset_spin_edit(ed) -> None:
    """Возвращает отступ текста в счётчиках (QSpinBox/QDoubleSpinBox).

    До Qt 6.12 таблица стилей ставила поле ввода счётчика внутрь его padding
    (x = 8), с 6.12 поле начинается от самой рамки (x = 0) и padding из QSS на
    него не действует — числа во всей программе прилипли к левому краю. Добираем
    недостающее полями текста; если Qt снова даст отступ сам, добавка станет 0.
    """
    try:
        if not isinstance(ed.parentWidget(), _api.QAbstractSpinBox):
            return
        left = max(0, _SPIN_EDIT_INSET - ed.x())
        m = ed.textMargins()
        if m.left() != left:
            ed.setTextMargins(left, m.top(), m.right(), m.bottom())
    except Exception:
        pass

_inset_spin_edit.__module__ = _api.__name__
_api._inset_spin_edit = _inset_spin_edit

def _widen_truncated_combo(combo) -> None:
    """Обрезанному выпадающему списку — свободную ширину рядом с ним.

    Компактные списки (политика Ignored или Preferred при подгонке под
    короткую длину) не растут дальше своей подсказки, а в сетке колонку
    вдобавок держит максимум соседнего счётчика: длинный пункт («Русские
    обязательны») резался, хотя рядом с подписью оставалось пустое место
    (просьба пользователя). Такой список переводим в Expanding — минимум
    остаётся прежним, поэтому в тесном месте ничего не распирает, а там, где
    места достаточно, текст виден целиком. Трогаем только реально
    обрезанные списки."""
    try:
        policy = combo.sizePolicy()
        horizontal = policy.horizontalPolicy()
        if horizontal.value & _api.QSizePolicy.PolicyFlag.ExpandFlag.value:
            return
        parent = combo.parentWidget()
        if parent is None or parent.layout() is None                 or parent.layout().indexOf(combo) < 0:
            return
        fm = combo.fontMetrics()
        text = max((fm.horizontalAdvance(combo.itemText(i))
                    for i in range(min(combo.count(), 64))), default=0)
        opt = _api.QStyleOptionComboBox()
        combo.initStyleOption(opt)
        need = combo.style().sizeFromContents(
            _api.QStyle.ContentsType.CT_ComboBox, opt,
            _api.QSize(text, fm.height()), combo).width()
        if combo.width() >= need:
            return
        if horizontal == _api.QSizePolicy.Policy.Ignored:
            # Ignored не смотрел на минимум вовсе: явная единица сохраняет
            # прежнюю способность сжиматься в узкой колонке.
            combo.setMinimumWidth(max(1, combo.minimumWidth()))
        policy.setHorizontalPolicy(_api.QSizePolicy.Policy.Expanding)
        combo.setSizePolicy(policy)
    except Exception:
        pass

_widen_truncated_combo.__module__ = _api.__name__
_api._widen_truncated_combo = _widen_truncated_combo

# Отступ значка пункта от текста в QStyleSheetStyle (spacing по умолчанию).
_COMBO_ICON_SPACING = 6


def _paint_elided_combo(combo) -> bool:
    """Рисует не влезающий текст выпадающего списка с «…» по ширине поля.

    Под стилями приложения QComboBox текст не сокращает, а обрезает рамкой
    поля: «Macross Plus OV» без многоточия и с пустой полосой перед стрелкой —
    казалось, что место есть, а текст режется (просьба пользователя). Повторяем
    QComboBox::paintEvent, но с сокращённым текстом. True — список нарисован.
    Списки с полем ввода и со своей отрисовкой не трогаем."""
    try:
        if combo.isEditable():
            return False
        owner = next((k for k in type(combo).__mro__ if "paintEvent" in vars(k)), None)
        if owner is not _api.QComboBox:
            return False
        opt = _api.QStyleOptionComboBox()
        combo.initStyleOption(opt)
        text = opt.currentText
        if not text:
            return False
        style = combo.style()
        field = style.subControlRect(_api.QStyle.ComplexControl.CC_ComboBox, opt,
                                     _api.QStyle.SubControl.SC_ComboBoxEditField, combo)
        avail = field.width() - 1
        if not opt.currentIcon.isNull():
            avail -= opt.iconSize.width() + _COMBO_ICON_SPACING
        fm = combo.fontMetrics()
        if fm.horizontalAdvance(text) <= avail:
            return False
        opt.currentText = fm.elidedText(text, _api.Qt.TextElideMode.ElideRight, max(0, avail))
        painter = QStylePainter(combo)
        painter.setPen(combo.palette().color(QPalette.ColorRole.Text))
        painter.drawComplexControl(_api.QStyle.ComplexControl.CC_ComboBox, opt)
        painter.drawControl(_api.QStyle.ControlElement.CE_ComboBoxLabel, opt)
        painter.end()
        return True
    except Exception:
        return False

_paint_elided_combo.__module__ = _api.__name__
_api._paint_elided_combo = _paint_elided_combo

class HoverTipManager(_api.QObject):
    """Глобальный фильтр событий: заменяет системные QToolTip на тот же
    стабильный фирменный попап, что и у значков ⓘ (_InfoTipPopup). QToolTip
    реагирует на каждое микродвижение мыши и потому мерцает/подлагивает; здесь
    же попап показывается один раз по событию ToolTip и прячется по уходу
    курсора — без мерцания. Достаточно установить на QApplication, и ВСЕ
    виджеты с setToolTip(...) автоматически получают стабильную подсказку."""

    # Задержка как у обычных программ (и у самого QToolTip): подсказка
    # появляется, когда курсор постоял на месте ~0.7 с. Если только что была
    # видна другая подсказка, следующая показывается сразу — так водят мышью
    # по ряду кнопок, читая подсказки подряд.
    TIP_WAKE_MS = 700
    TIP_ASLEEP_MS = 2000

    def __init__(self, parent=None):
        super().__init__(parent)
        self._hover_pos = None
        self._hover_version = 0
        self._last_pointer_timestamp = 0
        self._wake_at = 0.0
        self._wake_timer = _api.QTimer(self)
        self._wake_timer.setSingleShot(True)
        self._wake_version = 0
        self._wake_timer.timeout.connect(
            lambda: self._refresh_hover_tip(self._wake_version))
        self._disabled_watch = _api.QTimer(self)
        self._disabled_watch.setInterval(120)
        self._disabled_watch.timeout.connect(self._poll_disabled_anchor)
        self._screenshot_hold_until = 0.0
        self._screenshot_watch = _api.QTimer(self)
        self._screenshot_watch.setInterval(300)
        self._screenshot_watch.timeout.connect(self._poll_screenshot_watch)

    @classmethod
    def _tip_at(cls, point):
        """Return the deepest tip at a global point, including item views."""
        if _api.QApplication.activePopupWidget() is not None:
            return None, "", False
        hovered = _api.QApplication.widgetAt(point)
        if hovered is None:
            return None, "", False
        badge_tip = hovered.property("infoTipText")
        text = str(badge_tip) if badge_tip else hovered.toolTip()
        if text:
            return hovered, text, False
        text = cls._item_tip(hovered, hovered.mapFromGlobal(point))
        if text:
            return hovered, text, True
        current = hovered.parentWidget()
        while current is not None:
            badge_tip = current.property("infoTipText")
            text = str(badge_tip) if badge_tip else current.toolTip()
            if text:
                return current, text, False
            current = current.parentWidget()
        return None, "", False

    def _refresh_hover_tip(self, version):
        if version != self._hover_version:
            return
        point = QCursor.pos()
        # Enter may arrive before Qt updates QCursor. Never show a tip for the
        # previous position while the newer pointer event names another one.
        if (self._hover_pos is not None
                and (point - self._hover_pos).manhattanLength() > 2):
            _api.QTimer.singleShot(40, lambda: self._settle_hover_tip(version))
            return
        popup = _api._InfoTipPopup.instance()
        dev = _dev_tip_editor()
        if dev is not None and dev.is_pointer_on_edit_button():
            return
        owner, text, is_item = self._tip_at(point)
        if owner is None:
            if dev is not None and dev.is_pointer_in_tip_zone(popup):
                return
            if popup._hover_managed:
                if dev is not None and dev.defer_hide(popup):
                    return
                popup.hide()
            return
        if (dev is not None and popup.isVisible()
                and (popup._anchor != id(owner) or popup.text() != text)):
            dev.cancel_defer()
        wait = self._wake_at - time.monotonic()
        if wait > 0 and not popup.isVisible():
            # Версия наведения — как у отложенного вызова: устаревший таймер
            # (курсор ушёл, открылся список) подсказку уже не покажет.
            self._wake_version = version
            self._wake_timer.start(max(1, int(wait * 1000) + 1))
            return
        if is_item:
            if not (popup.isVisible() and popup._anchor == id(owner)
                    and popup.text() == text):
                popup.show_at(point, text, owner=owner, managed=True)
        else:
            popup.show_for(owner, text)
        try:
            if not owner.isEnabled():
                if not self._disabled_watch.isActive():
                    self._disabled_watch.start()
            elif self._disabled_watch.isActive():
                self._disabled_watch.stop()
        except RuntimeError:
            self._disabled_watch.stop()

    def _poll_disabled_anchor(self):
        """Отслеживает уход курсора с отключённого виджета (Qt не шлёт ему Leave)."""
        popup = _api._InfoTipPopup.instance()
        if not popup.isVisible():
            self._disabled_watch.stop()
            return
        anchor = getattr(popup, "_anchor_obj", None)
        if anchor is None:
            self._disabled_watch.stop()
            return
        try:
            if anchor.isEnabled():
                self._disabled_watch.stop()
                return
        except RuntimeError:
            self._disabled_watch.stop()
            popup.hide()
            return
        dev = _dev_tip_editor()
        if dev is not None and dev.is_pointer_on_edit_button():
            return
        point = QCursor.pos()
        owner, text, _ = self._tip_at(point)
        if owner is anchor and text == popup.text():
            return
        if owner is not None:
            self._hover_pos = point
            self._hover_version += 1
            self._wake_at = 0.0
            if dev is not None:
                dev.cancel_defer()
            popup.hide()
            self._queue_hover_tip()
            return
        if dev is not None and dev.is_pointer_in_tip_zone(popup):
            return
        if dev is not None and dev.defer_hide(popup):
            return
        self._disabled_watch.stop()
        popup.hide()

    def _poll_screenshot_watch(self):
        """Держит подсказку открытой, пока активен оверлей скриншота (Win+Shift+S),
        и прячет её, если после скриншота фокус ушёл в другое окно."""
        popup = _api._InfoTipPopup.instance()
        if not popup.isVisible():
            self._screenshot_watch.stop()
            return
        if _api.QApplication.activeWindow() is not None:
            self._screenshot_watch.stop()
            return
        if _is_screenshot_capture_active() or time.monotonic() < self._screenshot_hold_until:
            return
        self._screenshot_watch.stop()
        popup.hide()

    def _settle_hover_tip(self, version):
        if version != self._hover_version:
            return
        # If Qt sent a stale Enter, no new MouseMove is guaranteed while the
        # cursor is stationary. Reconcile after Qt has updated its cursor state.
        self._hover_pos = QCursor.pos()
        self._hover_version += 1
        self._refresh_hover_tip(self._hover_version)

    def _queue_hover_tip(self):
        version = self._hover_version
        _api.QTimer.singleShot(0, lambda: self._refresh_hover_tip(version))

    def _pointer_moved(self, obj, ev):
        if not isinstance(obj, _api.QWidget):
            return
        timestamp = ev.timestamp() if hasattr(ev, "timestamp") else 0
        if timestamp and timestamp < self._last_pointer_timestamp:
            return
        if timestamp:
            self._last_pointer_timestamp = timestamp
        point = ev.globalPosition().toPoint()
        popup = _api._InfoTipPopup.instance()
        dev = _dev_tip_editor()
        if dev is not None and (dev.is_edit_widget(obj)
                                or dev.is_pointer_on_edit_button()):
            return
        owner, text, _ = self._tip_at(point)
        if owner is None and dev is not None and dev.is_pointer_in_tip_zone(popup):
            return
        self._hover_pos = point
        self._hover_version += 1
        now = time.monotonic()
        # Как в Qt: каждое движение заново заводит ожидание, пока подсказка
        # не видна; сразу после другой подсказки ждать не нужно.
        warm = (popup.isVisible() or now - getattr(popup, "_hidden_at", -1e9)
                < self.TIP_ASLEEP_MS / 1000.0)
        self._wake_at = now if warm else now + self.TIP_WAKE_MS / 1000.0
        if popup.isVisible() and (popup._anchor is not None or owner is not None):
            custom_here = (not popup._hover_managed and owner is None
                           and popup._source_ref is not None
                           and popup._source_ref() is not None
                           # A queued Enter may name the previous cell after
                           # the row watcher has already shown the current one.
                           and source_is_current(popup._source_ref(), QCursor.pos(),
                                                 popup._source_region))
            if not custom_here and (owner is None or popup._anchor != id(owner)
                                    or popup.text() != text):
                if dev is not None and owner is None and dev.defer_hide(popup):
                    pass
                else:
                    if dev is not None:
                        dev.cancel_defer()
                    popup.hide()
        self._queue_hover_tip()

    # Фильтр стоит на ВСЁМ приложении и зовётся из C++ на каждое событие Qt
    # (на постройке одной вкладки — десятки тысяч). Неинтересные типы —
    # сразу назад, без цепочки сравнений ниже.
    _HANDLED_EVENTS = None

    @classmethod
    def _handled_events(cls):
        if cls._HANDLED_EVENTS is None:
            T = _api.QEvent.Type
            cls._HANDLED_EVENTS = frozenset((
                T.Show, T.Enter, T.MouseMove, T.Polish, T.Resize, T.Paint,
                T.Wheel, T.MouseButtonPress, T.ContextMenu, T.ToolTip, T.Hide,
                T.Move, T.ChildRemoved, T.Leave, T.KeyPress, T.WindowDeactivate))
        return cls._HANDLED_EVENTS

    # Колесо над полями (WheelBlocker главного окна) — тем же фильтром, а не
    # третьим на приложении: каждый лишний фильтр — ещё один переход C++→Python
    # на каждое событие. Зовётся первым, как раньше стоял (поставлен позже).
    wheel_hook = None

    def eventFilter(self, obj, ev):
        try:
            et = ev.type()
            if et not in self._handled_events():
                return False
            if (et == _api.QEvent.Type.Wheel and self.wheel_hook is not None
                    and self.wheel_hook(obj, ev)):
                return True
            if (et == _api.QEvent.Type.Show and isinstance(obj, _api.QWidget)
                    and obj.windowType() == _api.Qt.WindowType.Popup):
                self._hover_version += 1
                _api._InfoTipPopup.instance().hide()
            # Курсор-«рука» на ЛЮБОЙ кнопке при наведении (как в вебе): большинство
            # кнопок в проге не задавали курсор явно и оставались со стрелкой — теперь
            # везде единообразно. Ставим только если у кнопки ДЕФОЛТНЫЙ курсор-стрелка
            # (не перетираем кастомные SizeAll/OpenHand у drag-кнопок) и она активна.
            if et == _api.QEvent.Type.Enter and isinstance(obj, _api.QAbstractButton):
                if (obj.isEnabled()
                        and obj.cursor().shape() == _api.Qt.CursorShape.ArrowCursor):
                    obj.setCursor(_api.Qt.CursorShape.PointingHandCursor)
            if et in (_api.QEvent.Type.Enter, _api.QEvent.Type.MouseMove):
                if hasattr(ev, "globalPosition"):
                    self._pointer_moved(obj, ev)
            # Крестик «очистить» в КАЖДОМ поле ввода: раньше его ставили руками
            # и только части полей, из-за чего в одних текст стирался одним
            # кликом, а в других приходилось выделять и удалять. Ставим по
            # Polish — он приходит один раз, ещё до показа виджета.
            if et == _api.QEvent.Type.Polish and isinstance(obj, _api.QLineEdit):
                _api._enable_clear_button(obj)
                return False
            if et == _api.QEvent.Type.Resize and isinstance(obj, _api.QLineEdit):
                _api._inset_spin_edit(obj)
                return False
            if et == _api.QEvent.Type.Resize and isinstance(obj, _api.QComboBox):
                _api._widen_truncated_combo(obj)
                return False
            if et == _api.QEvent.Type.Paint and isinstance(obj, _api.QComboBox):
                return _api._paint_elided_combo(obj)
            # Шаг значения у спинбокса выделяет весь его текст (Qt делает
            # selectAll в stepBy) — и это выделение остаётся висеть синим, будто
            # в поле что-то редактируют, хотя фокус там даже не побывал: колесо
            # фокус спинбоксу НЕ отдаёт (проверено на живом окне — после колеса
            # hasFocus=False, фокус остаётся на QScrollArea панели). Значит и
            # снимать выделение надо не по уходу фокуса, а сразу: покрутили
            # колесом над НЕсфокусированным полем — выделять там нечего.
            if et == _api.QEvent.Type.Wheel:
                # Alt + колесо в Qt прокручивает область ПО ГОРИЗОНТАЛИ — и
                # список/таблица уезжали вбок от случайно зажатого Alt. По всей
                # программе такую прокрутку выключаем: событие съедаем, до
                # области прокрутки оно не доходит (просьба пользователя).
                # modifiers() есть у QWheelEvent, но не у голого QEvent — фильтр
                # обязан пережить и такой (его шлют, например, тесты).
                mods = (ev.modifiers() if hasattr(ev, "modifiers")
                        else _api.Qt.KeyboardModifier.NoModifier)
                if (mods & _api.Qt.KeyboardModifier.AltModifier
                        and self._is_scroll_area(obj)):
                    _api._InfoTipPopup.instance().hide()
                    ev.accept()
                    return True
                self._drop_wheel_selection(obj)
            # Второй случай: в поле реально работали (кликнули внутрь, набрали/
            # покрутили) и оно сфокусировано. Клик по «пустому» месту окна фокус
            # не забирает — под курсором нефокусируемый виджет (лейбл, фон
            # формы), — и выделение опять залипает. Снимаем фокус: QLineEdit по
            # focusOut сам убирает выделение, а спинбокс заодно дочитывает
            # набранное (editingFinished), как при обычном уходе.
            if et == _api.QEvent.Type.MouseButtonPress:
                dev = _dev_tip_editor()
                if dev is not None and dev.handle_mouse_press(obj, ev):
                    return True
                self._release_spinbox_focus(obj)
            if et == _api.QEvent.Type.ContextMenu:
                dev = _dev_tip_editor()
                if dev is not None and dev.should_suppress_context_menu():
                    ev.accept()
                    return True
            if et == _api.QEvent.Type.ToolTip:
                if not isinstance(obj, _api.QWidget):
                    return False
                # QHelpEvent can be delivered after the pointer has moved.
                # It may only request a refresh; it must never choose or show
                # the text itself. That happens after the event has finished.
                # Сам ToolTip Qt шлёт уже после своей задержки — ждать дальше
                # незачем.
                current = obj
                while current is not None:
                    if current.property("infoTipText") or current.toolTip():
                        self._wake_at = 0.0
                        self._queue_hover_tip()
                        return True
                    current = current.parentWidget()
                if self._item_tip(obj, ev.pos()):
                    self._wake_at = 0.0
                    self._queue_hover_tip()
                    return True
                # Отключённые виджеты не получают Enter/MouseMove, а ToolTip
                # Qt шлёт их активному родителю: проверяем виджет прямо под
                # курсором через _tip_at, чтобы подсказки показывались везде.
                gp = ev.globalPos() if hasattr(ev, "globalPos") else QCursor.pos()
                tip_owner, tip_text, _ = self._tip_at(gp)
                if tip_owner is not None and tip_text:
                    self._hover_pos = gp
                    self._hover_version += 1
                    self._wake_at = 0.0
                    self._queue_hover_tip()
                    return True
                return False
            if et == _api.QEvent.Type.Hide and isinstance(obj, _api.QWidget):
                _api._InfoTipPopup.instance().hide_for(obj)
            if et in (_api.QEvent.Type.Move, _api.QEvent.Type.Resize):
                popup = _api._InfoTipPopup.instance()
                if popup._anchor == id(obj):
                    if _api.QApplication.widgetAt(QCursor.pos()) is not obj:
                        popup.hide_for(obj)
                    self._queue_hover_tip()
            if et == _api.QEvent.Type.ChildRemoved:
                self._queue_hover_tip()
            # ВАЖНО: НЕ прячем попап по QEvent.Hide любого виджета. Этот фильтр
            # стоит на ВСЁМ приложении, и Hide прилетает от каждого скрывающегося
            # виджета — при активной перестройке UI (напр. вкладка SiQuesterHYX
            # пересобирает списки/плитки) Hide сыпется пачками, попап моргал:
            # show(ToolTip)→hide(Hide)→show(ToolTip)→… — это и есть «мерцающее
            # окошко, которое появляется и исчезает». Скрытие виджета под курсором
            # и так доставляет Leave, поэтому подсказка корректно убирается и без
            # реакции на Hide.
            if et == _api.QEvent.Type.Leave:
                popup = _api._InfoTipPopup.instance()
                if (popup.isVisible()
                        and _api.QApplication.activeWindow() is None
                        and (_is_screenshot_capture_active()
                             or time.monotonic() < self._screenshot_hold_until)):
                    if not self._screenshot_watch.isActive():
                        self._screenshot_watch.start()
                    return False
                dev = _dev_tip_editor()
                if dev is not None and dev.is_edit_widget(obj):
                    dev.defer_hide(popup)
                elif popup._anchor is None:
                    if not (dev is not None and dev.defer_hide(popup)):
                        popup.hide()
                else:
                    popup.hide_for(obj)
            elif et in (_api.QEvent.Type.MouseButtonPress, _api.QEvent.Type.KeyPress,
                        _api.QEvent.Type.Wheel,
                        _api.QEvent.Type.WindowDeactivate):
                if et == _api.QEvent.Type.KeyPress and _is_screenshot_key_event(ev):
                    self._screenshot_hold_until = time.monotonic() + 1.5
                    return False
                if (et == _api.QEvent.Type.WindowDeactivate
                        and _api._InfoTipPopup.instance().isVisible()
                        and (_is_screenshot_capture_active()
                             or time.monotonic() < self._screenshot_hold_until)):
                    if not self._screenshot_watch.isActive():
                        self._screenshot_watch.start()
                    return False
                dev = _dev_tip_editor()
                if (et == _api.QEvent.Type.MouseButtonPress
                        and dev is not None and dev.is_edit_widget(obj)):
                    return False
                if (et == _api.QEvent.Type.WindowDeactivate
                        and dev is not None
                        and (dev.is_edit_widget(_api.QApplication.activeWindow())
                             or dev.is_edit_widget(_api.QApplication.widgetAt(QCursor.pos())))):
                    return False
                if dev is not None:
                    dev.cancel_defer()
                _api._InfoTipPopup.instance().hide()
        except Exception:
            pass
        return False

    @staticmethod
    def _item_tip(obj, pos) -> str:
        """Текст ToolTipRole ячейки (или заголовка) под курсором, либо «».

        Делегат со своим helpEvent (значки индекса в Shikimori, подсказки
        таблицы состава) сам решает, что и где показать, — его не трогаем."""
        view = obj.parentWidget() if isinstance(obj, _api.QWidget) else None
        if isinstance(obj, _api.QHeaderView):
            view = obj
        if not isinstance(view, _api.QAbstractItemView):
            return ""
        if getattr(view, "_custom_item_tooltips", False):
            return ""
        if view is not obj and view.viewport() is not obj:
            return ""
        model = view.model()
        if model is None:
            return ""
        role = _api.Qt.ItemDataRole.ToolTipRole
        if isinstance(view, _api.QHeaderView):
            section = view.logicalIndexAt(pos)
            if section < 0:
                return ""
            text = model.headerData(section, view.orientation(), role)
            return str(text) if text else ""
        index = view.indexAt(pos)
        if not index.isValid():
            return ""
        delegate = view.itemDelegateForIndex(index)
        if any("helpEvent" in vars(cls) for cls in type(delegate).__mro__
               if not cls.__module__.startswith("PyQt")):
            return ""
        text = index.data(role)
        return str(text) if text else ""

    @staticmethod
    def _is_scroll_area(obj) -> bool:
        """Прокручиваемая область, её viewport или сама полоса прокрутки —
        то есть всё, что Qt двигает по Alt + колесо. Обычные виджеты со своей
        обработкой колеса (холст с зумом) сюда не попадают."""
        if isinstance(obj, (_api.QScrollBar, _api.QAbstractScrollArea)):
            return True
        parent = obj.parentWidget() if isinstance(obj, _api.QWidget) else None
        return (isinstance(parent, _api.QAbstractScrollArea)
                and parent.viewport() is obj)

    @staticmethod
    def _spinbox_under(obj):
        """Спинбокс, которому адресовано событие: колесо/нажатие приходит и его
        потомкам (поле ввода, стрелки), поэтому поднимаемся по родителям."""
        node = obj if isinstance(obj, _api.QWidget) else None
        while node is not None:
            if isinstance(node, _api.QAbstractSpinBox):
                return node
            node = node.parentWidget()
        return None

    @classmethod
    def _drop_wheel_selection(cls, obj):
        """Снимает выделение, которое шаг колеса ставит в НЕсфокусированном
        спинбоксе (см. вызов). Отложенно (singleShot 0): фильтр приложения видит
        колесо ДО того, как спинбокс его обработает, — сначала пусть шагнёт
        значение и выделит текст, потом убираем выделение. Сфокусированное поле
        не трогаем: там выделение осмысленно (набор заменит значение)."""
        spin = cls._spinbox_under(obj)
        if spin is None or spin.hasFocus():
            return

        def _deselect():
            try:
                if not spin.hasFocus():
                    ed = spin.lineEdit()
                    if ed is not None:
                        ed.deselect()
            except RuntimeError:
                pass    # виджет успели удалить, пока ждали таймер
        _api.QTimer.singleShot(0, _deselect)

    @staticmethod
    def _release_spinbox_focus(obj):
        """Снимает фокус со спинбокса, если кликнули ВНЕ него (см. вызов).
        Клик по самому спинбоксу или его потомку (поле ввода, стрелки) не
        трогаем — иначе поле теряло бы фокус ровно в момент клика по нему."""
        app = _api.QApplication.instance()
        fw = app.focusWidget() if app is not None else None
        if not isinstance(fw, _api.QAbstractSpinBox):
            return
        node = obj if isinstance(obj, _api.QWidget) else None
        while node is not None:
            if node is fw:
                return
            node = node.parentWidget()
        fw.clearFocus()

HoverTipManager.__module__ = _api.__name__
_api.HoverTipManager = HoverTipManager

def install_hover_tips(app):
    """Ставит HoverTipManager на приложение (один экземпляр живёт с приложением)."""
    try:
        mgr = _api.HoverTipManager(app)
        app._hover_tip_mgr = mgr  # держим ссылку, чтобы не собрался GC
        app.installEventFilter(mgr)
    except Exception:
        pass

install_hover_tips.__module__ = _api.__name__
_api.install_hover_tips = install_hover_tips

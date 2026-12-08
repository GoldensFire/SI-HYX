# -*- coding: utf-8 -*-
# SI-HYX — Copyright (C) 2026 GoldensFire; GNU GPL v3 or later.
"""Панель «Обновить базу»: что в базе лежит и как обновить её по частям.

Кэш каталога Shikimori копится месяцами, а увидеть его было нечем: по какому
именно индексу тайтл попал в «десятку» и почему вопрос-персонаж вышел лёгким,
приходилось догадываться по готовому паку. Панель показывает базу таблицей — с
поиском и сортировкой по любой колонке.

Кнопок про базу было две («Обновить базу Shikimori» и «Что в базе…»), и
обновление шло одним куском на десятки минут. Теперь кнопка одна и открывает
эту панель, а обновляется каждая часть базы отдельно (просьба пользователя):
каталог аниме, каталог манги, узнаваемость франшиз и «хвосты» — то, что
копится генерациями по одному запросу. У каждого блока и у каждой строки есть
подсказка, как это посчиталось.

Считает панель в РАБОЧЕМ потоке: чтение базы с диска — четыре секунды, разбор
каталога книг — ещё три, и раньше на это время замирало всё окно. Пока идёт
счёт, вкладка так и говорит; таблица встаёт целиком и сразу.

Полный счёт всех ~100 тысяч тайтлов на большой базе — минуты, поэтому его
итог хранится снимком (db_snapshot): открытие показывает снимок сразу, а
пересчитывает в фоне только при изменившейся базе или «Перечитать с диска».
"""
from __future__ import annotations

from PyQt6.QtCore import (
    QCoreApplication, QObject, QRunnable, Qt, QThreadPool, pyqtSignal,
)
from PyQt6.QtWidgets import (
    QDialog, QHBoxLayout, QPushButton, QTabWidget, QToolButton, QVBoxLayout,
    QWidget,
)

import animepack_tab as api

from .db_part_blocks import build_blocks
from .manga_refresh_controls import MANGA_PARTS
from .db_table_view import Page, build_cells

TITLE_HEADERS = ("Место", "Название", "Тип", "Год", "Оценка", "База",
                 "В избранном", "Индекс", "Ур.", "Цена")
CHAR_HEADERS = ("Место", "Персонаж", "Тайтл", "Роль", "В избранном",
                "Ур. тайтла", "Цена")


def _fmt(number) -> str:
    return f"{int(round(float(number or 0))):,}".replace(",", " ")


class _JobSignals(QObject):
    done = pyqtSignal(int, object, object)
    failed = pyqtSignal(int, object, str)


class _Job(QRunnable):
    """Один счёт в рабочем потоке: чтение базы или разбор одной вкладки."""

    def __init__(self, age: int, task, work, signals: _JobSignals):
        super().__init__()
        self._age, self._task, self._work = age, task, work
        self._signals = signals

    def run(self):                           # noqa: D102 — имя из Qt
        try:
            result = self._work(self._age, self._task)
        except Exception as exc:  # noqa: BLE001 — окно не должно падать
            self._emit(self._signals.failed, str(exc))
            return
        self._emit(self._signals.done, result)

    def _emit(self, signal, payload) -> None:
        try:
            signal.emit(self._age, self._task, payload)
        except RuntimeError:     # pragma: no cover — панель уже закрыли
            pass


class DbTableDialog(QDialog):
    """Панель базы: блоки частей сверху, таблицы разбора снизу."""

    def __init__(self, cache, tab=None, parent=None):
        # Владельцем окна может быть только виджет: вкладка им и является, но
        # в проверках на её месте стоит заглушка.
        owner = parent if parent is not None else tab
        super().__init__(owner if isinstance(owner, QWidget) else None)
        self._cache = cache
        self._tab = tab
        self._age = 0                     # счёт этого поколения, старые — вон
        self._counts: dict = {}
        self._title_rows: dict = {}
        self._title_stamps: dict = {}
        self._force = False
        self._filled: set = set()
        self._pending: set = set()
        self._in_flight: int = 0
        from .db_view_filters import defaults
        self._filter_kinds = defaults()
        self.setWindowTitle("База Shikimori: что в ней и как её обновить")
        self.resize(1050, 700)
        # Один поток на всю панель: разбор вкладок ходит по одному и тому же
        # кэшу, и считать их разом было бы гонкой без всякой выгоды.
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._signals = _JobSignals(self)
        self._signals.done.connect(self._job_done)
        self._signals.failed.connect(self._job_failed)
        layout = QVBoxLayout(self)
        self.blocks = build_blocks(self._on_part_action, self)
        blocks_row = QHBoxLayout()
        blocks_row.setSpacing(8)
        for block in self.blocks.values():
            blocks_row.addWidget(block, 1)
        layout.addLayout(blocks_row)
        self.tabs = QTabWidget()
        from . import db_rows
        self.anime = Page(TITLE_HEADERS, db_rows.explain_title,
                          hierarchical=True, refresh_title=self._refresh_title,
                          refresh_franchise=self._refresh_franchise)
        self.manga = Page(TITLE_HEADERS, db_rows.explain_title,
                          hierarchical=True, refresh_title=self._refresh_title,
                          refresh_franchise=self._refresh_franchise)
        self.chars = Page(CHAR_HEADERS, db_rows.explain_character,
                          refresh_title=self._refresh_character)
        # Фильтры — значком справа от поиска на каждой вкладке, а не
        # отдельной строкой кнопки над таблицами (просьба пользователя).
        self._filter_buttons = []
        for page in (self.anime, self.manga, self.chars):
            button = QToolButton()
            button.setIcon(api.get_icon("fa5s.filter"))
            button.setAutoRaise(True)
            button.setCheckable(True)
            button.clicked.connect(self._open_filters)
            page.add_tool(button)
            self._filter_buttons.append(button)
        self.btn_filters = self._filter_buttons[0]
        self._show_filter_state(False)
        self.tabs.addTab(self.anime, "Аниме")
        self.tabs.addTab(self.manga, "Манга")
        self.tabs.addTab(self.chars, "Персонажи")
        # Вкладку наполняем только когда её открыли: карточек в базе под
        # шестьдесят тысяч, и сборка всех трёх таблиц разом стоила бы секунд
        # десять на каждом открытии панели.
        self.tabs.currentChanged.connect(lambda *_: self._fill_current())
        layout.addWidget(self.tabs, 1)
        row = QHBoxLayout()
        self.btn_all = QPushButton("Обновить всю базу")
        self.btn_all.setToolTip(
            "Каталог аниме, каталог манги, популярность ReManga и MangaLib "
            "и узнаваемость франшиз подряд — то "
            "же самое, что делала прежняя кнопка «Обновить базу Shikimori». "
            "Идти может десятки минут; остановить можно там же, а набранное "
            "останется в базе.\n"
            "«В избранном» и «хвосты» этим не трогаются: каждое такое число "
            "стоит отдельного запроса к странице тайтла, и ни терять их "
            "вместе с каталогом, ни собирать заодно с ним незачем — у них "
            "свои кнопки.")
        self.btn_all.clicked.connect(lambda: self._on_part_action("all"))
        row.addWidget(self.btn_all)
        # Отдельная «Стоп» для любого идущего обновления (просьба
        # пользователя): у блоков кнопка тоже становится «Остановить», но
        # только у собираемой части, и её легко не заметить.
        self.btn_stop = QPushButton("Остановить обновление")
        self.btn_stop.setObjectName("b_stop")
        self.btn_stop.setIcon(api.get_icon("fa5s.stop"))
        self.btn_stop.setToolTip("Прервать идущее обновление базы. Набранное "
                                 "к этому моменту сохранится в базе.")
        self.btn_stop.clicked.connect(self._stop_refresh)
        self.btn_stop.setVisible(False)
        row.addWidget(self.btn_stop)
        row.addStretch(1)
        refresh = QPushButton("Перечитать с диска")
        refresh.setToolTip("Перечитать базу с диска и пересчитать таблицы.\n"
                           "Обычно панель показывает сохранённый снимок таблиц "
                           "и пересчитывает их сама, только когда база менялась.")
        refresh.clicked.connect(lambda: self.refresh(force=True))
        close = QPushButton("Закрыть")
        close.clicked.connect(self.close)
        row.addWidget(refresh)
        row.addWidget(close)
        layout.addLayout(row)
        # В QDialog каждая QPushButton по умолчанию autoDefault: Enter в поле
        # поиска таблицы «нажимал» первую из них — «Обновить» блока «Аниме», и
        # база начинала обновляться сама. Кнопки жмутся только мышью/пробелом.
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
            button.setDefault(False)
        self.refresh()

    def keyPressEvent(self, event):          # noqa: N802 — имя из Qt
        """Enter/Return панели ничего не запускает (см. autoDefault выше):
        до QDialog он доходит, только если его не взял сам виджет — поле
        поиска своё returnPressed получает раньше."""
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            event.accept()
            return
        super().keyPressEvent(event)

    # ── обновление по частям ──────────────────────────────────────────────
    def _on_part_action(self, part: str) -> None:
        """Кнопка блока: запустить обновление этой части или остановить его."""
        if self._tab is None:
            return
        # Кнопка обещает обновить ВСЮ базу независимо от текущего состава
        # пака. ``None`` здесь оставляло мангу нетронутой, когда её доля в
        # настройках была нулевой, хотя подпись и подсказка говорили обратное.
        from animepack import db_refresh_parts
        parts = (db_refresh_parts() if part == "all" else
                 MANGA_PARTS if part == "manga_all" else (part,))
        self._tab._refresh_db(parts)
        self.sync_state()

    def _stop_refresh(self) -> None:
        """«Остановить обновление»: повторный вызов обновления у вкладки и
        есть остановка (_refresh_db останавливает идущую задачу)."""
        task = getattr(self._tab, "_db_task", None)
        if task is None:
            self.sync_state()
            return
        self._tab._refresh_db(getattr(self._tab, "_db_parts", None) or None)
        self.sync_state()

    def sync_state(self) -> None:
        """Подписи блоков под то, что сейчас делает база."""
        task = getattr(self._tab, "_db_task", None)
        running = task is not None
        stopping = bool(getattr(task, "_stop", False))
        self.btn_stop.setVisible(running)
        self.btn_stop.setEnabled(running and not stopping)
        self.btn_stop.setText("Останавливаю…" if stopping else "Остановить обновление")
        active = set(getattr(self._tab, "_db_parts", ()) or ())
        for part, block in self.blocks.items():
            row = self._counts.get(part) or {}
            collecting = part in active or (part == "manga" and bool(active & set(MANGA_PARTS)))
            block.set_state(row.get("count", 0), row.get("fetched", 0.0),
                            running and collecting, running)
        self.btn_all.setEnabled(not running)

    def refresh(self, force: bool = False):
        """Перечитать базу с диска и пересобрать таблицы.

        Сначала показывается снимок таблиц (db_snapshot) — за секунды, а не
        минуты полного счёта. Пересчёт идёт следом в фоне, если база с тех пор
        менялась; force — пересчитать в любом случае («Перечитать с диска»)."""
        self._age += 1
        self._force = bool(force)
        self._counts = {}
        self._title_rows = {}             # разбор каталога, посчитанный разок
        self._title_stamps = {}           # отметка базы, с которой его считали
        self._filled = set()              # какие вкладки уже наполнены
        self._pending = set()
        for page in (self.anime, self.manga, self.chars):
            page.set_busy("Читаю базу…")
        self.sync_state()
        self._start(("counts", self._filters_snapshot(), not self._force))
        self._fill_current()

    def closeEvent(self, event):             # noqa: N802 — имя из Qt
        """Закрыли окно — считать дальше некому: старые ответы не нужны."""
        self._age += 1
        super().closeEvent(event)

    def flush(self, timeout_ms: int = 60000) -> None:
        """Дождаться всех расчётов панели (тесты и «покажи прямо сейчас»).

        Расчёты идут цепочкой (снимок → полный счёт, устаревшие числа → свежие):
        следующее звено ставится по ответу предыдущего, поэтому ждём, пока
        после доставки ответов не останется ни одной задачи."""
        import time
        deadline = time.monotonic() + max(0, int(timeout_ms)) / 1000
        while True:
            left = max(0, int((deadline - time.monotonic()) * 1000))
            self._pool.waitForDone(left)
            QCoreApplication.sendPostedEvents(self._signals, 0)
            QCoreApplication.processEvents()
            if (self._in_flight <= 0 and self._pool.waitForDone(0)) or time.monotonic() >= deadline:
                return

    # ── счёт в рабочем потоке ─────────────────────────────────────────────
    def _start(self, task) -> None:
        self._in_flight += 1
        self._pool.start(_Job(self._age, task, self._work, self._signals))

    def _work(self, age: int, task):
        """Рабочий поток: ни одного виджета, только разбор кэша в строки.

        Пока считалось, панель могли перечитать заново — тогда бросаем:
        разобранные строки легли бы в уже чужой набор."""
        if age != self._age:
            return None
        # Сборщик мусора на время счёта выключен: строк таблицы десятки
        # тысяч, и его проходы по ним шли очередью по 0.1–0.3 с — главный поток
        # за это время не получал GIL ни разу, и окно «не отвечало».
        import gc
        was_on = gc.isenabled()
        gc.disable()
        try:
            if task[0] == "counts":
                return self._read_counts(task[1], len(task) > 2 and bool(task[2]))
            if task[0] == "snap":
                return self._read_snapshot(task[1])
            if task[0] == "title":
                return self._read_title(task[1], task[2])
            if task[0] == "franchise":
                from .db_refresh import read_franchise
                return read_franchise(self._cache, task[1], task[2])
            if task[0] == "character":
                return self._read_character(*task[1:])
            return self._read_page(task[1], task[2])
        finally:
            if was_on:
                gc.enable()

    def _job_done(self, age: int, task, result) -> None:
        self._in_flight = max(0, self._in_flight - 1)
        if age != self._age:
            return
        if task[0] == "counts":
            counts = dict(result or {})
            # Числа из снимка устарели — показываем их, а свежие досчитаем.
            if counts.pop("_stale", False):
                self._start(("counts", self._filters_snapshot(), False))
            self._counts = counts
            self.sync_state()
            return
        if task[0] == "snap":
            self._snapshot_done(task[1], result)
            return
        if task[0] in ("title", "franchise"):
            self._pending.discard(task[:3])
            if result:
                # Карточка могла сменить франшизу, а её новый индекс влияет и
                # на соседние части. Забываем только рассчитанные строки, но
                # не очищаем видимые таблицы и не перечитываем счётчики базы.
                # Текущую вкладку заменим с сохранением прокрутки, выделения и
                # раскрытых веток; остальные лениво пересчитаются при открытии.
                self._title_rows = {}
                self._filled.difference_update(
                    (self.anime, self.manga, self.chars))
                target = task[1]
                self._pending.add(target)
                self._start(("page", target, self._filters_snapshot(), True))
            return
        if task[0] == "character":
            self._pending.discard(task)
            if result is not None:
                self._filled.discard(self.chars)
                self._pending.add("chars")
                self._start(("page", "chars", self._filters_snapshot(), True))
            return
        self._pending.discard(task[1])
        page = self._page_for(task[1])
        if page is None or not result:
            return
        rows, texts, sorts, hay, sort_by, *tail = result
        preserve = len(task) > 3 and bool(task[3])
        page.set_data(rows, texts, sorts, hay, sort_by,
                      tail[0] if tail else None, preserve_state=preserve)
        self._filled.add(page)

    def _job_failed(self, age: int, task, error: str) -> None:
        self._in_flight = max(0, self._in_flight - 1)
        if age != self._age:
            return
        if task[0] == "counts":
            return
        if task[0] == "snap":
            # Снимок не прочёлся — считаем таблицу как раньше, целиком.
            self._snapshot_done(task[1], None)
            return
        if task[0] in ("title", "franchise", "character"):
            if task[0] == "character":
                self._pending.discard(task)
                page = self.chars
            else:
                self._pending.discard(task[:3])
                page = self._page_for(task[1])
            if page is not None:
                what = {"character": "Персонаж",
                        "franchise": "Франшиза"}.get(task[0], "Тайтл")
                page.count.setText(f"{what} не обновился: {error}")
            return
        self._pending.discard(task[1])
        page = self._page_for(task[1])
        if page is not None:
            if len(task) > 3 and task[3]:
                page.count.setText(f"Таблица не обновилась: {error}")
                return
            page.set_busy(f"Не прочиталось: {error}")

    def _page_for(self, target: str):
        return {"anime": self.anime, "manga": self.manga,
                "chars": self.chars}.get(target)

    def _fill_current(self) -> None:
        """Поставить открытую вкладку в очередь, если её ещё не наполняли."""
        page = self.tabs.currentWidget()
        if page is None or page in self._filled:
            return
        target = ("chars" if page is self.chars
                  else "manga" if page is self.manga else "anime")
        if target in self._pending:
            return
        self._pending.add(target)
        page.set_busy("Собираю таблицу…")
        from .db_view_filters import active
        filters = self._filters_snapshot()
        # Снимок хранит только таблицу без фильтров: с фильтрами считаем.
        use_snapshot = not getattr(self, "_force", False) and not active(filters)
        self._start(("snap" if use_snapshot else "page", target, filters))

    def _snapshot_done(self, target: str, result) -> None:
        """Снимок вкладки прочитан: показать его и, если надо, пересчитать."""
        page = self._page_for(target)
        if page is None:
            self._pending.discard(target)
            return
        if not result:
            # Снимка нет (первое открытие) — полный счёт, как раньше.
            self._start(("page", target, self._filters_snapshot()))
            return
        (rows, texts, sorts, hay, sort_by, *tail), stale = result
        page.set_data(rows, texts, sorts, hay, sort_by,
                      tail[0] if tail else None)
        self._filled.add(page)
        if not stale:
            self._pending.discard(target)
            return
        # База с тех пор менялась: таблица уже на экране, а свежая заменит
        # её с сохранением прокрутки и раскрытых веток.
        page.count.setText(page.count.text() + " · из снимка, сверяю с базой…")
        self._start(("page", target, self._filters_snapshot(), True))

    # ── разбор кэша (всё это идёт в рабочем потоке) ───────────────────────
    def _read_counts(self, kinds, use_snapshot: bool = False) -> dict:
        from . import db_snapshot
        if use_snapshot:
            known = db_snapshot.load_counts(self._cache)
            if known is not None:
                counts, stale = known
                return dict(counts, _stale=True) if stale else dict(counts)
        made = db_snapshot.stamp(self._cache)
        self._cache.reload()              # базу собирает другой экземпляр кэша
        # Один рабочий поток: прежний расчёт уже завершился. Он мог вернуть
        # старые строки в кэш после refresh(), пока ещё читал прежнюю базу.
        self._title_rows = {}
        self._title_stamps = {}
        # Блоки показывают всю базу; выбранные фильтры относятся к таблицам.
        counts = dict(self._cache.part_counts())
        db_snapshot.save_counts(self._cache, made, counts)
        return counts

    def _read_snapshot(self, target: str):
        """(готовые строки вкладки, устарел ли снимок) или None."""
        from . import db_snapshot
        known = db_snapshot.load_page(self._cache, target)
        if known is None:
            return None
        rows, parents, sort_by, stale = known
        if target == "chars":
            texts, sorts, hay = build_cells(rows, _char_cells)
            return (rows, texts, sorts, hay, sort_by), stale
        texts, sorts, hay = build_cells(rows, _title_cells)
        return (rows, texts, sorts, hay, sort_by, parents), stale

    def _read_page(self, target: str, kinds):
        from . import db_rows, db_snapshot
        from .db_view_filters import active
        filtered = bool(kinds) and active(kinds)
        if target == "chars":
            levels = db_rows.title_levels(self._rows_for("anime", None),
                                          "anime")
            levels.update(db_rows.title_levels(
                self._rows_for("manga", None), "manga"))
            stamps = [self._title_stamps.get(t) for t in ("anime", "manga")]
            # Тайтлы считали в разное время — такой снимок честно устаревший.
            made = stamps[0] if stamps[0] == stamps[1] else []
            rows = db_rows.character_rows(self._cache, levels)
            if filtered:
                visible = {(row["media"], row["id"])
                           for target in ("anime", "manga")
                           for row in self._rows_for(target, kinds)}
                rows = [row for row in rows if (row["owner_media"], row["owner_id"]) in visible]
            sort_by = CHAR_HEADERS.index("В избранном")
            if not filtered:
                db_snapshot.save_page(self._cache, "chars", made, rows,
                                      None, sort_by)
            texts, sorts, hay = build_cells(rows, _char_cells)
            return rows, texts, sorts, hay, sort_by
        rows = self._rows_for(target, kinds)
        from .db_title_tree import group_title_rows
        rows, parents = group_title_rows(rows, self._cache.franchise)
        sort_by = TITLE_HEADERS.index("Индекс")
        if not filtered:
            db_snapshot.save_page(self._cache, target,
                                  self._title_stamps.get(target) or [],
                                  rows, parents, sort_by)
        texts, sorts, hay = build_cells(rows, _title_cells)
        return (rows, texts, sorts, hay, sort_by, parents)

    def _refresh_title(self, row: dict) -> None:
        """Поставить точечное обновление карточки в рабочий поток."""
        target = "manga" if row.get("media") == "manga" else "anime"
        try:
            ident = int(row.get("id") or 0)
        except (TypeError, ValueError):
            ident = 0
        if not ident:
            return
        key = ("title", target, ident)
        if key in self._pending:
            return
        self._pending.add(key)
        page = self._page_for(target)
        if page is not None:
            page.count.setText(f"Обновляю «{row.get('title') or ident}»…")
        self._start(key)

    def _refresh_character(self, row: dict) -> None:
        """Точечно перечитать число «в избранном» у персонажа."""
        try:
            ident = int(row.get("id") or 0)
        except (TypeError, ValueError):
            ident = 0
        if not ident:
            return
        target = str(row.get("owner_media") or "anime")
        key = ("character", ident, target,
               int(row.get("owner_id") or 0), int(row.get("owner_mal") or 0))
        if key in self._pending:
            return
        self._pending.add(key)
        self.chars.count.setText(
            f"Обновляю «{row.get('name') or ident}»…")
        self._start(key)

    def _read_title(self, target: str, ident: int) -> str:
        """Перечитать одну карточку, её избранное и части франшизы."""
        from .db_refresh import read_title
        return read_title(self._cache, target, ident)

    def _refresh_franchise(self, row: dict) -> None:
        """ПКМ по франшизе: перечитать все её части, что лежат в базе."""
        target = "manga" if row.get("media") == "manga" else "anime"
        franchise = str(row.get("franchise") or "").strip()
        if not franchise:
            return
        key = ("franchise", target, franchise)
        if key in self._pending:
            return
        self._pending.add(key)
        page = self._page_for(target)
        if page is not None:
            page.count.setText(f"Обновляю франшизу «{franchise}»…")
        self._start(key)

    def _read_character(self, ident: int, target: str,
                        owner_id: int, owner_mal: int) -> int:
        """Обновить карточку персонажа, его роль и число избранного."""
        from animepack_api import ShikimoriApi
        shiki = ShikimoriApi()
        if owner_id and owner_mal:
            groups = shiki.characters_by_anime_ids([owner_id], target=target)
            people = groups.get(owner_mal)
            if people is not None:
                self._cache.remember_memo(
                    "characters", f"{target}:{owner_mal}", people)
        value = int(shiki.character_favorites(ident))
        if value < 0:
            raise RuntimeError("Shikimori не вернул число избранного")
        self._cache.remember_memo("character_favorites", ident, value)
        self._cache.save()
        return value

    def _rows_for(self, target: str, kinds) -> list:
        """Разбор каталога с оглядкой на уже посчитанное: тайтлы нужны и
        вкладке персонажей — их уровень берётся у их же тайтлов.

        Аниме и книги используют собственные независимые фильтры типов."""
        if target not in self._title_rows:
            from . import db_rows, db_snapshot
            # Отметка базы ДО счёта: поменяется база по ходу — снимок с этими
            # строками сразу окажется устаревшим и пересчитается.
            self._title_stamps[target] = db_snapshot.stamp(self._cache)
            self._title_rows[target] = db_rows.title_rows(
                self._cache, target)
        from .db_view_filters import title_rows
        return title_rows(self._title_rows[target], kinds)

    def _filters_snapshot(self):
        """Снимок собственных фильтров для расчёта таблиц в рабочем потоке."""
        return dict(self._filter_kinds)

    def _open_filters(self):
        from .db_filters import DbFiltersDialog
        dialog = DbFiltersDialog(self._filter_kinds, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._set_filters(dialog.values())
        else:
            self._show_filter_state(
                any(value is not None for value in self._filter_kinds.values()))

    def _set_filters(self, filters):
        self._filter_kinds = dict(filters)
        self._show_filter_state(
            any(value is not None for value in filters.values()))
        self.refresh()

    def _show_filter_state(self, active: bool) -> None:
        tip = ("Фильтры отображения (включены)" if active
               else "Фильтры отображения")
        tip += (".\nТолько отображение таблиц. Обновление всегда собирает "
                "всю базу.")
        for button in self._filter_buttons:
            button.setChecked(active)
            button.setToolTip(tip)


def _kind_label(kind: str) -> str:
    """Тип тайтла по-русски. Типы книг живут в своём словаре: «manga»,
    «light_novel» и «manhwa» в KIND_LABELS не значатся."""
    kind = str(kind or "")
    return (api.KIND_LABELS.get(kind)
            or api.MANGA_KIND_LABELS.get(kind) or kind)


def _title_cells(row):
    """Ячейки строки тайтла: (подпись, значение для сортировки)."""
    fav = int(row["favorites"])
    kind = "франшиза" if row.get("_franchise_header") else _kind_label(
        row["kind"])
    return (
        (str(row["place"]), row["place"]),
        (row["title"], None),
        (kind, None),
        # Нет числа у самого Shikimori (оценка 0.0 без голосов, дата выхода
        # не указана) — прочерк, а не пустая ячейка, похожая на сбой.
        (str(row["year"] or "—"), row["year"]),
        (f"{row['score']:.2f}" if row["score"] else "—", row["score"]),
        (_fmt(row["base"]), row["base"]),
        # −1 значит «не спрашивали»: ноль был бы неправдой.
        ({"AGE_RESTRICTED": "Требуется вход", "NOT_FOUND": "404",
          "ACCESS_DENIED": "Нет доступа", "ERROR": "Ошибка"}.get(
              row.get("favorites_status"), "—") if fav < 0 else _fmt(fav), fav),
        (_fmt(row["index"]), row["index"]),
        (str(row["level"]), row["level"]),
        (str(row["price"]), row["price"]),
    )


def _char_cells(row):
    fav = int(row["favorites"])
    return (
        (str(row["place"]), row["place"]),
        (row["name"], None),
        (row["title"], None),
        (row["role"], None),
        ("—" if fav < 0 else _fmt(fav), fav),
        (str(row["title_level"]), row["title_level"]),
        (str(row["price"]), row["price"]),
    )


def open_db_table(tab):
    dialog = getattr(tab, "_db_table_dialog", None)
    if dialog is None:
        from animepack import ShikimoriDbCache
        dialog = DbTableDialog(ShikimoriDbCache(), tab)
        tab._db_table_dialog = dialog
    else:
        dialog.refresh()
    dialog.show()
    dialog.raise_()
    dialog.activateWindow()
    return dialog

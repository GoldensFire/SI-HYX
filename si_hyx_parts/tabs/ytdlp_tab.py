# -*- coding: utf-8 -*-
# SI-HYX — Copyright (C) 2026 GoldensFire; GNU GPL v3 or later.
# See LICENSE and the public module for attribution and API.
"""YtdlpTab. Public namespace: tabs."""
import tabs as _api


class YtdlpTab(_api.QWidget):
    MAX_CONCURRENT_DOWNLOADS = 3
    thumb_sig = _api.pyqtSignal(str, object)
    kodik_info_sig = _api.pyqtSignal(str, object, int, str, int)  # (url, озвучки, число серий, тек.озвучка, тек.серия)
    kodik_err_sig = _api.pyqtSignal(str, str)  # (url, error_msg)

    def __init__(self, main_win):
        super().__init__()
        self.main = main_win
        self.items = {}
        self.pool = _api.QThreadPool()
        self.active_workers: dict = {}  # iid → YtdlpWorker, O(1) поиск
        self._dl_queue: list = []       # очередь конфигов, ожидающих слот загрузки
        self._dl_pct: dict = {}         # iid → последний % загрузки (для прогресса в таскбаре)
        self._kodik_last_url = ""       # для какой ссылки уже запрошены списки
        self._kodik_populated_url = ""  # для какой ссылки реально заполнены выпадашки
        self._user_edited_timings = False

        self.fetch_timer = _api.QTimer()
        self.fetch_timer.setSingleShot(True)
        self.fetch_timer.setInterval(800)
        self.fetch_timer.timeout.connect(self._start_fetch)
        self.info_worker = None
        self._info_workers = set()  # retain cancelled threads until they actually finish
        self._source_duration = None
        self._source_url = ""
        self._timing_url = ""
        self._url_start_s = None    # тайминг из ?t=/&t= ссылки (None — не задан)
        self._pref_sub_lang = ""    # сохранённый/выбранный язык субтитров до прихода метаданных
        self._pref_audio_lang = ""  # сохранённый/выбранный язык аудио до прихода метаданных
        self.setup_ui()
        self.kodik_info_sig.connect(self._populate_kodik)
        self.kodik_err_sig.connect(self._on_kodik_error)

    def setup_ui(self):
        root = _api.QHBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6); root.setSpacing(8)
        # ЛЕВО — добавление ссылки + список результатов (как очередь в 1-й вкладке)
        left_w = _api.QWidget(); left = _api.QVBoxLayout(left_w)
        left.setContentsMargins(0, 0, 0, 0); left.setSpacing(6)
        # ПРАВО — все настройки в прокручиваемой панели
        right_scroll = _api.QScrollArea(); right_scroll.setWidgetResizable(True)
        right_scroll.setFixedWidth(460)                       # всегда полноразмерно, как в 1-й вкладке
        right_scroll.setFrameShape(_api.QFrame.Shape.NoFrame)
        # AsNeeded (не Off) — страховка: если контент чуть шире, он остаётся
        # доступным прокруткой, а не обрезается. После ужатия строк ниже
        # полоса в норме не появляется.
        right_scroll.setHorizontalScrollBarPolicy(_api.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        right_scroll.setVerticalScrollBarPolicy(_api.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        left_w.setMinimumWidth(140)
        right_w = _api.QWidget(); layout = _api.QVBoxLayout(right_w)
        layout.setContentsMargins(6, 4, 6, 4); layout.setSpacing(8)
        right_scroll.setWidget(right_w)
        root.addWidget(left_w, 1); root.addWidget(right_scroll, 0)
        grp = _api.QGroupBox("Источник"); fl = _api.QFormLayout()
        fl.setSpacing(6)

        self.url_edit = _api.QLineEdit(); self.url_edit.setPlaceholderText("Вставьте ссылку.")
        self.url_edit.setClearButtonEnabled(True)
        self.url_edit.setContextMenuPolicy(_api.Qt.ContextMenuPolicy.CustomContextMenu)
        self.url_edit.customContextMenuRequested.connect(self.on_url_ctx)

        # Отдельной кнопки «Проверить ссылку» нет — длительность/инфо и списки
        # Kodik подтягиваются автоматически при вставке/изменении ссылки.
        self.url_edit.textChanged.connect(self._on_url_edited)

        h = _api.QHBoxLayout()
        btn_v = _api._icon_btn("Скачать", 'fa5s.download'); btn_v.clicked.connect(lambda: self.add_dl(False))
        btn_a = _api._icon_btn("Скачать (аудио)", 'fa5s.music'); btn_a.clicked.connect(lambda: self.add_dl(True))
        self.btn_stop = _api._icon_btn("СТОП", 'fa5s.stop', color='#1e1e2e'); self.btn_stop.setObjectName("b_stop")
        self.btn_stop.clicked.connect(self.stop_all_dl)
        self.btn_stop.setEnabled(False)   # активна только при активных загрузках

        h.addWidget(self.url_edit); h.addWidget(btn_v); h.addWidget(btn_a); h.addWidget(self.btn_stop)

        self.out = _api.QLineEdit(_api.default_download_dir())
        btn_p = _api._icon_btn("", 'fa5s.folder-open'); btn_p.clicked.connect(self.ch_dir)
        ho = _api.QHBoxLayout(); ho.addWidget(self.out); ho.addWidget(btn_p)

        self.cookie_edit = _api.QLineEdit(); self.cookie_edit.setPlaceholderText("Путь к файлу cookies.txt (необязательно)")
        self.cookie_edit.setClearButtonEnabled(True)
        btn_ck = _api._icon_btn("", 'fa5s.folder-open')
        btn_ck.clicked.connect(self._choose_cookie)
        ho_ck = _api.QHBoxLayout(); ho_ck.addWidget(self.cookie_edit); ho_ck.addWidget(btn_ck)

        self.proxy_edit = _api.QLineEdit()
        self.proxy_edit.setPlaceholderText("http://host:port")
        self.proxy_edit.setClearButtonEnabled(True)
        ho_px = _api.QHBoxLayout(); ho_px.addWidget(self.proxy_edit)

        # Аниме-сайты с плеером Kodik (animego и т.п.): выбор серии и озвучки.
        # Списки заполняются автоматически после вставки ссылки. Только выбор.
        self.kodik_ep = _api.QComboBox()
        self.kodik_ep.addItem("—")              # пока ссылка не вставлена
        self.kodik_ep.setFixedWidth(64)
        self.kodik_trans = _api.QComboBox()
        self.kodik_trans.addItem("—")
        # узкие min/max + короткие подписи — длинные названия озвучек не
        # распирают правую панель (в выпадающем списке текст эллипсизируется).
        self.kodik_trans.setMinimumWidth(90)
        self.kodik_trans.setMaximumWidth(128)
        # Высота ряда Kodik выставляется ниже, вместе с остальными строками
        # (общая константа _ROW_H) — иначе ряд «выпадает» из ритма и отступ от
        # Прокси выглядит неровным.
        ho_kd = _api.QHBoxLayout(); ho_kd.setSpacing(4)
        ho_kd.addWidget(_api.QLabel("Серия:")); ho_kd.addWidget(self.kodik_ep)
        ho_kd.addWidget(_api.QLabel("Озвучка:")); ho_kd.addWidget(self.kodik_trans)
        ho_kd.addStretch()

        # URL + кнопки скачивания — слева (это «добавление»)
        left.addWidget(_api.QLabel("Ссылка для скачивания:"))
        left.addLayout(h)
        fl.addRow(_api.label_with_info("Папка:", "Папка, куда сохраняются скачанные файлы. "
                                  ), ho)
        fl.addRow(_api.label_with_info("Cookies:", "Файл cookies.txt для приватных/возрастных видео. Получите файл cookies "
                                                   "через любое расширение браузера и выберите к нему путь. В ином случае, "
                                                   "половина видео может не скачиваться."), ho_ck)
        fl.addRow(_api.label_with_info("Прокси:", "Прокси для скачивания (yt-dlp). Помогает при блокировке YouTube "
                                  "провайдером. Примеры: http://127.0.0.1:8080, socks5://127.0.0.1:1080"), ho_px)
        fl.addRow(_api.label_with_info("Kodik:", "Для сайтов с плеером Kodik (animego и т.п.): номер серии и название "
                                  "озвучки. Примечание: 1080p на таких сайтах обычно ложь, реальный "
                                  "максимум — 720p."), ho_kd)
        # Единая высота строк Папка/Cookies/Прокси/Kodik.
        #
        # Глобальный STYLESHEET задаёт QPushButton{min-height:24px;
        # padding:5px 14px} → 36px, а QLineEdit{min-height:22px; padding:4px 7px}
        # → 32px, из-за чего кнопки «папка» торчали выше строк ввода. Одного
        # setFixedSize тут мало: QStyleSheetStyle при полировке виджета
        # выставляет minimumSize из min-width/min-height таблицы стилей и
        # затирает всё, что проставлено руками (кнопка сжималась до 20px по
        # ширине — соседнее поле забирало место). Поэтому размер кнопок задаём
        # ИМЕННО их собственным правилом; фон, рамка и hover при этом
        # по-прежнему приходят каскадом из глобального листа.
        # 30px содержимого + рамка 1px с каждой стороны = 32×32 — ровно высота
        # строки, кнопка квадратная.
        _ROW_H = 32
        _BTN_QSS = ("QPushButton{padding:0px;"
                    f"min-width:{_ROW_H - 2}px;max-width:{_ROW_H - 2}px;"
                    f"min-height:{_ROW_H - 2}px;max-height:{_ROW_H - 2}px;}}")
        for _b in (btn_p, btn_ck):
            _b.setStyleSheet(_BTN_QSS)
            # Значок 20×20 (умолчание _icon_btn) в такой кнопке занимал почти
            # всю её высоту и выглядел крупнее строки ввода рядом.
            _b.setIconSize(_api.QSize(14, 14))
        for _w in (self.out, self.cookie_edit, self.proxy_edit):
            _w.setFixedHeight(_ROW_H)
        self.kodik_ep.setFixedHeight(_ROW_H)
        self.kodik_trans.setFixedHeight(_ROW_H)
        fl.setVerticalSpacing(4)
        grp.setLayout(fl); layout.addWidget(grp)

        opt = _api.QGroupBox("Опции"); ho = _api.QHBoxLayout()
        self.c_q = _api.QComboBox(); self.c_q.addItems(list(_api.FORMAT_OPTIONS.keys())); self.c_q.setCurrentText("1080p")
        self.c_c = _api.QComboBox(); self.c_c.addItems(_api.MERGE_OPTIONS)
        # Списки субтитров/языка пусты, пока не добавлено видео. Заполняются
        # реально доступными дорожками после пробы метаданных (см.
        # _on_info_success/_populate_lang_combos). Так в них не висят ru/en/…,
        # когда видео ещё не добавлено или других дорожек у него нет.
        self.c_s = _api.QComboBox()
        self.c_a = _api.QComboBox()
        self.c_s.currentTextChanged.connect(self._on_sub_lang_changed)
        self.c_a.currentTextChanged.connect(self._on_audio_lang_changed)
        # компактные комбобоксы опций — чтобы ряд Кач./Конт. не распирал панель
        self.c_q.setMaximumWidth(96); self.c_c.setMaximumWidth(72)
        self.c_s.setMaximumWidth(84); self.c_a.setMaximumWidth(120)
        self.chk_k = _api.QCheckBox("Force KF")
        ho.addWidget(_api.QLabel("Качество:")); ho.addWidget(self.c_q)
        ho.addWidget(_api.info_badge("Максимальная высота видео. Качается лучшее видео до выбранной высоты + лучшее аудио, затем склейка."))
        ho.addWidget(_api.QLabel("Контейнер:")); ho.addWidget(self.c_c)
        ho.addWidget(_api.info_badge("Контейнер: mp4 (по умолчанию) — макс. совместимость, mkv — SIQuester не "
                                     "поддерживает, webm автоматически используется для VP9/Opus."))
        ho.addStretch()
        # Субтитры и язык — отдельной строкой
        ho_sl = _api.QHBoxLayout()
        ho_sl.addWidget(_api.QLabel("Субтитры:")); ho_sl.addWidget(self.c_s)
        ho_sl.addWidget(_api.info_badge("Скачивать субтитры выбранного языка. all — все доступные дорожки субтитров."))
        ho_sl.addWidget(_api.QLabel("Язык:")); ho_sl.addWidget(self.c_a)
        ho_sl.addWidget(_api.info_badge("Предпочитаемая аудиодорожка — для видео с несколькими озвучками."))
        ho_sl.addStretch()
        # Force KF — отдельной строкой (в ряд с Кач-во/Конт. не помещается).
        ho_kf = _api.QHBoxLayout()
        ho_kf.addWidget(self.chk_k)
        ho_kf.addWidget(_api.info_badge("Force KF — точная нарезка по таймингам: вставляет ключевые кадры в "
                                        "точках реза."))
        ho_kf.addStretch()
        v = _api.QVBoxLayout(); v.addLayout(ho); v.addLayout(ho_sl); v.addLayout(ho_kf)

        ht = _api.QVBoxLayout()
        start_box = _api.QHBoxLayout(); start_box.setSpacing(2)
        self.ts = [_api.ZeroSpinBox() for _ in range(3)]
        for s in self.ts:
            s.setRange(0,59); s.setButtonSymbols(_api.QAbstractSpinBox.ButtonSymbols.NoButtons); s.setFixedWidth(34)
            s.valueChanged.connect(self._spin_to_sliders)
            s.editingFinished.connect(self._finalize_spin_timings)
        start_box.addWidget(_api.QLabel("С:"))
        for w in self.ts: start_box.addWidget(w)

        end_box = _api.QHBoxLayout(); end_box.setSpacing(2)
        self.te = [_api.ZeroSpinBox() for _ in range(3)]
        for s in self.te:
            s.setRange(0,59); s.setButtonSymbols(_api.QAbstractSpinBox.ButtonSymbols.NoButtons); s.setFixedWidth(34)
            s.valueChanged.connect(self._spin_to_sliders)
            s.editingFinished.connect(self._finalize_spin_timings)
        end_box.addWidget(_api.QLabel("По:"))
        for w in self.te: end_box.addWidget(w)

        btn_clear_time = _api._icon_btn("", 'fa5s.times')
        # Равная высота с полями-циферками слева (С: / По:), чтобы стоять с ними в одну строку
        btn_clear_time.setFixedHeight(self.ts[0].sizeHint().height())
        btn_clear_time.setFixedWidth(40)
        btn_clear_time.setToolTip("Сбросить тайминги")
        btn_clear_time.clicked.connect(self._clear_timings)

        sliders_box = _api.QVBoxLayout()
        # _JumpSlider — клик по дорожке сразу ставит ползунок в точку клика
        # (а не «ползёт» на pageStep). Двигать можно и кликом, и протаскиванием.
        self.slider_start = _api._JumpSlider(_api.Qt.Orientation.Horizontal)
        self.slider_end = _api._JumpSlider(_api.Qt.Orientation.Horizontal)
        self.slider_start.setRange(0, 36000); self.slider_end.setRange(0, 36000)
        self.slider_start.valueChanged.connect(self._slider_to_spins)
        self.slider_end.valueChanged.connect(self._slider_to_spins)

        _time_lbl = _api.QHBoxLayout()
        _time_lbl.addWidget(_api.QLabel("Обрезка:"))
        _time_lbl.addWidget(_api.info_badge("Обрезка: можно выбрать тайминги что нужно скачать, вместо фулл файла. "
                                            "Пусто = всё видео. Точность нарезки зависит от Force KF."))
        _time_lbl.addStretch()
        sliders_box.addLayout(_time_lbl)
        sliders_box.addWidget(self.slider_start); sliders_box.addWidget(self.slider_end)

        # Быстрые кнопки длины отрезка: ставят ползунок «По» на +N от ползунка «С».
        # Удобно, когда нужен ровный кусок фиксированной длины от выбранной точки.
        dur_box = _api.QHBoxLayout(); dur_box.setSpacing(4)
        dur_box.addWidget(_api.QLabel("Длина:"))
        for _lbl, _sec in (("+30с", 30), ("+1 мин", 60), ("+3 мин", 180), ("+5 мин", 300)):
            _b = _api.QPushButton(_lbl)
            _b.setToolTip(f"Поставить «По» на +{_lbl.lstrip('+')} от ползунка «С»")
            _b.clicked.connect(lambda _=False, s=_sec: self._add_duration(s))
            dur_box.addWidget(_b)
        dur_box.addStretch()
        sliders_box.addLayout(dur_box)

        # Спинбоксы С:/По: + Сбросить — одной строкой; ползунки — ниже (чтобы
        # всё влезало в фиксированную ширину правой панели, как в 1-й вкладке).
        ht_top = _api.QHBoxLayout()
        ht_top.addLayout(start_box); ht_top.addSpacing(8); ht_top.addLayout(end_box); ht_top.addSpacing(8)
        ht_top.addWidget(btn_clear_time, 0, _api.Qt.AlignmentFlag.AlignVCenter); ht_top.addStretch()
        ht.addLayout(ht_top); ht.addLayout(sliders_box)
        v.setSpacing(10)
        v.addLayout(ht); opt.setLayout(v); layout.addWidget(opt)
        layout.addStretch()

        self.tree = _api.QTreeWidget(); self.tree.setHeaderLabels(["URL", "Размер", "Инфо", "Статус"])
        self.tree.setColumnWidth(0, 380); self.tree.setColumnWidth(3, 100)
        self.tree.setIconSize(_api.QSize(160,90)); self.tree.setContextMenuPolicy(_api.Qt.ContextMenuPolicy.CustomContextMenu)
        # Список плоский (вложенности нет) — убираем отступ-«ветку» и стрелку
        # раскрытия слева, из-за которых у строк появлялась пустая область слева.
        self.tree.setIndentation(0); self.tree.setRootIsDecorated(False)
        # Цветовая подсветка строк по статусу (синий — качается, зелёный — готово,
        # красный — ошибка) + видимое выделение при клике — как на странице обработки.
        self.tree.setItemDelegate(_api.StatusColorDelegate(self.tree))
        self.tree.customContextMenuRequested.connect(self.ctx)
        left.addWidget(self.tree, 1)
        # Клавиша Delete — удалить выделенные загрузки из списка
        self._sc_delete = _api.QShortcut(_api.QKeySequence(_api.Qt.Key.Key_Delete), self.tree)
        self._sc_delete.setContext(_api.Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._sc_delete.activated.connect(self.delete_sel)

        hb = _api.QHBoxLayout()
        b_del = _api._icon_btn("Удалить", 'fa5s.times'); b_del.clicked.connect(self.delete_sel)
        b_clr = _api._icon_btn("Очистить", 'fa5s.trash'); b_clr.clicked.connect(self.clear_all)
        hb.addWidget(b_del); hb.addWidget(b_clr); hb.addStretch(); left.addLayout(hb)

    def _spin_to_sliders(self, _value=None, *, clamp_boxes=False):
        try:
            self._user_edited_timings = True
            raw_start = self.ts[0].value()*3600 + self.ts[1].value()*60 + self.ts[2].value()
            raw_end = self.te[0].value()*3600 + self.te[1].value()*60 + self.te[2].value()
            max_start = max(self.slider_start.maximum(), 1)
            max_end = max(self.slider_end.maximum(), 1)
            start_s = max(0, min(raw_start, max_start))
            if clamp_boxes and start_s != raw_start:
                self._fill_time_boxes(start_s, self.ts)
            if raw_end == 0:
                # 00:00:00 в «По:» означает «до конца видео» — ставим ползунок в конец
                end_slider = self.slider_end.maximum()
            else:
                end_s = max(0, min(raw_end, max_end))
                if end_s < start_s:
                    end_s = start_s
                if clamp_boxes and end_s != raw_end:
                    self._fill_time_boxes(end_s, self.te)
                end_slider = end_s
            self.slider_start.blockSignals(True); self.slider_end.blockSignals(True)
            self.slider_start.setValue(start_s); self.slider_end.setValue(end_slider)
            self.slider_start.blockSignals(False); self.slider_end.blockSignals(False)
        except Exception: pass

    def _finalize_spin_timings(self):
        self._spin_to_sliders(clamp_boxes=True)

    def _add_duration(self, seconds):
        """Ставит ползунок «По» на +seconds от текущего ползунка «С»
        (кнопки быстрой длины отрезка). Спинбоксы обновятся через сигнал."""
        try:
            start_s = self.slider_start.value()
            end_s = min(start_s + seconds, self.slider_end.maximum())
            self.slider_end.setValue(end_s)
        except Exception: pass

    def _fill_time_boxes(self, sec, boxes):
        """Заполняет три спинбокса (ч, м, с) из значения в секундах."""
        h = sec // 3600; m = (sec % 3600) // 60; s = sec % 60
        for box in boxes: box.blockSignals(True)
        boxes[0].setValue(h); boxes[1].setValue(m); boxes[2].setValue(s)
        for box in boxes: box.blockSignals(False)

    def _slider_to_spins(self, _value=None, *, user=True):
        try:
            if user:
                self._user_edited_timings = True
            start_s = self.slider_start.value()
            end_s = self.slider_end.value()
            if end_s < start_s:
                end_s = start_s
                self.slider_end.blockSignals(True); self.slider_end.setValue(end_s); self.slider_end.blockSignals(False)
            self._fill_time_boxes(start_s, self.ts)
            self._fill_time_boxes(end_s, self.te)
        except Exception: pass

    def _reset_kodik_combos(self):
        self._kodik_last_url = ""
        self._kodik_populated_url = ""
        try:
            self.kodik_ep.blockSignals(True)
            self.kodik_ep.clear()
            self.kodik_ep.addItem("—")
            self.kodik_ep.blockSignals(False)
            self.kodik_trans.blockSignals(True)
            self.kodik_trans.clear()
            self.kodik_trans.addItem("—")
            self.kodik_trans.blockSignals(False)
        except Exception:
            pass

    def _on_url_edited(self):
        self.fetch_timer.start()
        # Ссылка вида youtu.be/xxx?t=9182 — сразу выставляем «С:» на этот тайминг
        # (не дожидаясь ответа InfoWorker с длительностью).
        url = self.url_edit.text().strip()
        if url != self._timing_url:
            if self.info_worker:
                self.info_worker.cancel()
            self._timing_url = url
            self._source_duration = None
            self._source_url = ""
            self._reset_kodik_combos()
            self._clear_timings()
        ts = _api.parse_youtube_start_seconds(url) if url else None
        self._url_start_s = ts
        if ts is not None:
            if ts > self.slider_start.maximum():
                self.slider_start.setRange(0, ts)
                if self.slider_end.maximum() < ts:
                    self.slider_end.setRange(0, ts)
            self.slider_start.setValue(ts)
            if self.slider_end.value() < ts:
                self.slider_end.setValue(self.slider_end.maximum())
            self._user_edited_timings = False
            self.main.log(f"Ссылка содержит тайминг: качаю с {ts} сек.")

    @staticmethod
    def _is_http_url(url: str) -> bool:
        return bool(_api.re.match(r'^https?://\S+', (url or "").strip(), _api.re.I))

    def _start_fetch(self):
        url = self.url_edit.text().strip()
        if not self._is_http_url(url): return
        self.main.log(f"Запрос метаданных для: {url[:30]}...")

        # Для Kodik-сайтов (animego и т.п.) — подгружаем списки озвучек и серий
        # в выпадашки (один раз на ссылку).
        if _api.is_embed_candidate(url) and url != self._kodik_last_url:
            self._kodik_last_url = url
            def _kinfo(u=url, px=self.proxy_edit.text().strip()):
                try:
                    info = _api.kodik_get_info(u, proxy=px)
                    tr = info.get("translations") or []
                    if tr:
                        self.kodik_info_sig.emit(
                            u, tr, int(info.get("episodes", 0)),
                            info.get("cur_translation", "") or "",
                            int(info.get("cur_episode", 0) or 0))
                    elif _api.is_animego_site(u):
                        self.kodik_err_sig.emit(u, "не удалось получить списки озвучек и серий")
                except Exception as exc:
                    self.kodik_err_sig.emit(u, str(exc))
            _api.threading.Thread(target=_kinfo, daemon=True).start()
        # Stop the subprocess, retaining the QThread until its finished signal.
        if self.info_worker and self.info_worker.isRunning():
            self.info_worker.cancel()
            # Отключаем сигналы старого воркера чтобы не получить stale callback
            try: self.info_worker.success.disconnect()
            except Exception: pass
            try: self.info_worker.error.disconnect()
            except Exception: pass
        allow_insecure = bool(getattr(self.main, '_ytdlp_allow_insecure_tls', False))
        iw_kwargs = {
            'proxy': self.proxy_edit.text().strip(),
            'cookie_path': self.cookie_edit.text().strip(),
        }
        if allow_insecure:
            iw_kwargs['allow_insecure_tls'] = True
        self.info_worker = _api.InfoWorker(url, **iw_kwargs)
        worker = self.info_worker
        self._info_workers.add(worker)
        worker.finished.connect(lambda w=worker: self._info_workers.discard(w))
        worker.success.connect(lambda *args, w=worker: self._on_info_success(*args)
                               if w is self.info_worker and not w.cancelled else None)
        worker.error.connect(lambda message, w=worker: self._on_info_error(message)
                             if w is self.info_worker and not w.cancelled else None)
        worker.start()

    def _kodik_episode_value(self):
        """Номер выбранной серии (int) или None, если список ещё не заполнен."""
        txt = self.kodik_ep.currentText().strip()
        return int(txt) if txt.isdigit() else None

    def _populate_kodik(self, url, translations, episodes, cur_translation, cur_episode):
        """Заполняет выпадашки серий и озвучек (только выбор, не ввод).
        По умолчанию выбирает то, что отмечено в плеере; иначе — первый пункт."""
        if url != self.url_edit.text().strip():
            return
        try:
            self.kodik_trans.blockSignals(True)
            self.kodik_trans.clear()
            for t in translations:
                self.kodik_trans.addItem(t)
            idx = self.kodik_trans.findText(cur_translation) if cur_translation else -1
            self.kodik_trans.setCurrentIndex(idx if idx >= 0 else 0)
            self.kodik_trans.blockSignals(False)

            self.kodik_ep.blockSignals(True)
            self.kodik_ep.clear()
            for i in range(1, int(episodes) + 1):
                self.kodik_ep.addItem(str(i))
            if episodes <= 0:
                self.kodik_ep.addItem("—")
            ep_idx = self.kodik_ep.findText(str(cur_episode)) if cur_episode else -1
            self.kodik_ep.setCurrentIndex(ep_idx if ep_idx >= 0 else 0)
            self.kodik_ep.blockSignals(False)
            self._kodik_populated_url = url

            self.main.log(f"Kodik: озвучек {len(translations)}, серий {episodes}. "
                          f"Выбрано: серия {self.kodik_ep.currentText()}, "
                          f"озвучка «{self.kodik_trans.currentText()}».")
        except Exception as e:
            self.main.log(f"_populate_kodik error: {e}")

    def _on_kodik_error(self, url: str, err_msg: str):
        if self._kodik_last_url == url:
            self._kodik_last_url = ""
        self.main.log(f"Kodik: ошибка загрузки списков ({err_msg})")

    def _on_info_success(self, duration, thumb_url, sub_langs=None, audio_langs=None):
        self.main.log(f"Длительность получена: {duration} сек.")
        self._source_duration = duration if duration > 0 else None
        self._source_url = self.info_worker.url if self.info_worker else self.url_edit.text().strip()
        try:
            if duration > 0:
                if self._user_edited_timings:
                    cur_start = min(self.get_sec(self.ts), duration)
                    raw_end = self.get_sec(self.te)
                    end_val = duration if (raw_end == 0 or raw_end >= duration) else max(cur_start, raw_end)
                    self.slider_start.blockSignals(True); self.slider_end.blockSignals(True)
                    self.slider_start.setRange(0, duration); self.slider_end.setRange(0, duration)
                    self.slider_start.setValue(cur_start); self.slider_end.setValue(end_val)
                    self.slider_start.blockSignals(False); self.slider_end.blockSignals(False)
                    self._fill_time_boxes(cur_start, self.ts)
                    if raw_end > 0:
                        self._fill_time_boxes(end_val, self.te)
                else:
                    self.slider_start.blockSignals(True); self.slider_end.blockSignals(True)
                    self.slider_start.setRange(0, duration); self.slider_end.setRange(0, duration)
                    start_val = min(self._url_start_s, duration) if self._url_start_s else 0
                    self.slider_start.setValue(start_val); self.slider_end.setValue(duration)
                    self.slider_start.blockSignals(False); self.slider_end.blockSignals(False)
                    self._slider_to_spins(user=False)
        except Exception: pass
        try:
            self._populate_lang_combos(sub_langs or [], audio_langs or [])
        except Exception: pass

    def _on_sub_lang_changed(self, text: str):
        if text:
            self._pref_sub_lang = text

    def _on_audio_lang_changed(self, text: str):
        if text:
            self._pref_audio_lang = text

    def set_saved_lang_prefs(self, sub_lang: str = "", audio_lang: str = ""):
        """Запоминает сохранённые языки субтитров и аудио, даже пока списки пусты."""
        self._pref_sub_lang = (sub_lang or "").strip()
        self._pref_audio_lang = (audio_lang or "").strip()
        if self._pref_sub_lang and self.c_s.findText(self._pref_sub_lang) >= 0:
            self.c_s.setCurrentText(self._pref_sub_lang)
        if self._pref_audio_lang and self.c_a.findText(self._pref_audio_lang) >= 0:
            self.c_a.setCurrentText(self._pref_audio_lang)

    def saved_sub_lang(self) -> str:
        return self.c_s.currentText() or self._pref_sub_lang

    def saved_audio_lang(self) -> str:
        return self.c_a.currentText() or self._pref_audio_lang

    def _populate_lang_combos(self, sub_langs, audio_langs):
        """Заполняет «Суб.» и «Язык» реально доступными дорожками видео.
        Субтитры показываем, только если они есть; «Язык» — только если у видео
        больше одной аудиодорожки (иначе выбирать нечего → список пуст)."""
        # Субтитры
        cur_s = self.c_s.currentText() or self._pref_sub_lang
        self.c_s.blockSignals(True); self.c_s.clear()
        if sub_langs:
            items = ["Выкл", "all"] + list(sub_langs)
            self.c_s.addItems(items)
            if cur_s in items:
                self.c_s.setCurrentText(cur_s)
        self.c_s.blockSignals(False)
        # Язык (аудиодорожка)
        cur_a = self.c_a.currentText() or self._pref_audio_lang
        self.c_a.blockSignals(True); self.c_a.clear()
        if len(audio_langs) > 1:
            items = ["Original"] + list(audio_langs)
            self.c_a.addItems(items)
            if cur_a in items:
                self.c_a.setCurrentText(cur_a)
        self.c_a.blockSignals(False)

    def _on_info_error(self, err_msg):
        self.main.log(f"[Ошибка метаданных] {err_msg}")

    def _clear_timings(self):
        self._url_start_s = None
        self._user_edited_timings = False
        for box in self.ts + self.te:
            box.blockSignals(True); box.setValue(0); box.blockSignals(False)
        self.slider_start.blockSignals(True); self.slider_start.setValue(0); self.slider_start.blockSignals(False)
        self.slider_end.blockSignals(True);   self.slider_end.setValue(self.slider_end.maximum()); self.slider_end.blockSignals(False)

    def on_url_ctx(self, pos):
        m = _api.QMenu()
        try: cb = _api.QApplication.clipboard().text().strip()
        except Exception: cb = ""
        if cb and cb.startswith("http"):
            a = _api.QAction("Скачать из буфера", self)
            a.triggered.connect(lambda checked=False, cbv=cb: (self.url_edit.setText(cbv), self.add_dl(False)))
            a2 = _api.QAction("Скачать аудио из буфера", self)
            a2.triggered.connect(lambda checked=False, cbv=cb: (self.url_edit.setText(cbv), self.add_dl(True)))
            m.addAction(a); m.addAction(a2); m.addSeparator()
        m.addAction(_api.QAction("Вставить", self, triggered=self.url_edit.paste))
        m.exec(self.url_edit.mapToGlobal(pos))

    def _mark_item_stopped(self, iid: str):
        entry = self.items.get(iid)
        if not entry:
            return
        item = entry.get('item')
        if item:
            try:
                item.setText(3, "Остановлено")
                item.setToolTip(3, "Загрузка остановлена пользователем")
                item.setData(0, _api.ITEM_STATUS_ROLE, 'stop')
                self.tree.viewport().update()
            except RuntimeError:
                pass

    def stop_all_dl(self):
        for entry in self.items.values():
            entry.pop('restart_config', None)
        queued = list(self._dl_queue)
        self._dl_queue.clear()
        for cfg in queued:
            self._mark_item_stopped(cfg.get('iid', ''))
        for w in list(self.active_workers.values()):
            try: w.stop()
            except Exception: pass
        self._update_stop_btn()

    def stop_sel_dl(self):
        selected_iids = set()
        for it in self.tree.selectedItems():
            iid = it.data(0, _api.Qt.ItemDataRole.UserRole)
            if not iid:
                continue
            selected_iids.add(iid)
            self.items.get(iid, {}).pop('restart_config', None)
            w = self.active_workers.get(iid)
            if w:
                try: w.stop()
                except Exception: pass
        if selected_iids and self._dl_queue:
            remaining = []
            for cfg in self._dl_queue:
                if cfg.get('iid') in selected_iids:
                    self._mark_item_stopped(cfg.get('iid', ''))
                else:
                    remaining.append(cfg)
            self._dl_queue = remaining
        self._update_stop_btn()

    def ctx(self, pos):
        m = _api.QMenu()
        sel = self.tree.itemAt(pos)
        if sel:
            m.addAction(_api.QAction("Перейти к URL (копировать в буфер)", self, triggered=lambda checked=False, it=sel: _api.QApplication.clipboard().setText(it.text(0))))
            m.addAction(_api.QAction(_api.get_icon('fa5s.redo'), "Скачать заново", self, triggered=self.redownload_sel))
            m.addAction(_api.QAction("Остановить загрузку", self, triggered=self.stop_sel_dl))
            m.addSeparator()
        try: cb = _api.QApplication.clipboard().text().strip()
        except Exception: cb = ""
        if cb and cb.startswith('http'):
            a_cb = _api.QAction('Скачать из буфера', self); 
            a_cb.triggered.connect(lambda checked=False, cbv=cb: (self.url_edit.setText(cbv), self.add_dl(False)))
            a_cba = _api.QAction('Скачать аудио из буфера', self); 
            a_cba.triggered.connect(lambda checked=False, cbv=cb: (self.url_edit.setText(cbv), self.add_dl(True)))
            m.addAction(a_cb); m.addAction(a_cba); m.addSeparator()
        m.addAction(_api.QAction('Удалить', self, triggered=self.delete_sel))
        m.addAction(_api.QAction('Очистить', self, triggered=self.clear_all))
        m.exec(self.tree.mapToGlobal(pos))

    def _choose_cookie(self):
        path, _ = _api.QFileDialog.getOpenFileName(self, "Выбрать файл cookies", "", "Text files (*.txt);;All files (*)")
        if path:
            self.cookie_edit.setText(path)

    def ch_dir(self):
        d = _api.QFileDialog.getExistingDirectory(self, "Папка", self.out.text())
        if d:
            self.out.setText(d)
            try: self.main.recent_strip.refresh(d)
            except Exception: pass

    def get_sec(self, arr):
        return arr[0].value()*3600 + arr[1].value()*60 + arr[2].value()

    def _connect_worker_signals(self, w: '_api.YtdlpWorker', iid: str):
        """Подключает стандартные сигналы воркера к обработчикам дерева."""
        def on_prog(iid_, p, t):
            # Опоздавший тик уже завершённого воркера (его watchdog мог эмитнуть
            # «Скачивание…» в момент гибели процесса) не должен воскрешать строку
            # и индикатор в панели задач после ошибки/остановки.
            if self.active_workers.get(iid_) is not w:
                return
            entry = self.items.get(iid_)
            if not entry:
                return
            item = entry.get('item')
            if item:
                try:
                    # p <= 0 — индикатор активности без реального % (подготовка/повторы
                    # извлечения/тихий ffmpeg); реальный процент показываем от >0.
                    item.setText(1, "…" if p <= 0 else f"{p:.1f}%"); item.setText(3, t)
                except RuntimeError:
                    return  # QTreeWidgetItem уже удалён пользователем
            self._dl_pct[iid_] = p
            self._update_dl_taskbar()

        def on_done(iid_, status, clean_info, file_path, media_info=None):
            if self.active_workers.get(iid_) is not w:
                return
            self._dl_pct.pop(iid_, None); self._update_dl_taskbar()
            entry = self.items.get(iid_)
            if not entry:
                return
            item = entry.get('item')
            if item:
                try:
                    item.setText(3, status)
                    # Зелёная подсветка строки — как на странице обработки (делегат
                    # StatusColorDelegate рисует фон по статусу из 0-й колонки).
                    item.setData(0, _api.ITEM_STATUS_ROLE, 'done')
                    self.tree.viewport().update()
                    if isinstance(media_info, dict):
                        size = media_info.get('size', 0)
                        br_str = media_info.get('br_str', '-')
                        a_br = media_info.get('a_br', '-')
                        item.setText(1, _api.human_size(size))
                        item.setText(2, clean_info if clean_info and clean_info != "Unknown" else br_str)
                        if file_path:
                            self.main.log(f"Загружено: {file_path} ({_api.human_size(size)}, {a_br})")
                    elif clean_info and clean_info != "Unknown":
                        item.setText(2, clean_info)
                except RuntimeError:
                    pass  # QTreeWidgetItem уже удалён пользователем

        def on_err(iid_, msg):
            if self.active_workers.get(iid_) is not w:
                return
            self._dl_pct.pop(iid_, None); self._update_dl_taskbar()
            try:
                item = self.items.get(iid_, {}).get('item')
                if not item: return
                if msg == "Остановлено":
                    item.setText(3, "Остановлено")
                    item.setToolTip(3, "Загрузка остановлена пользователем")
                    item.setData(0, _api.ITEM_STATUS_ROLE, 'stop')
                else:
                    item.setText(3, "Ошибка"); item.setToolTip(3, msg)
                    # Красная подсветка строки — как на странице обработки.
                    item.setData(0, _api.ITEM_STATUS_ROLE, 'err')
                self.tree.viewport().update()
            except RuntimeError:
                pass  # QTreeWidgetItem уже удалён пользователем

        def on_thumb(iid_, thumb_url):
            if thumb_url:
                px = self.proxy_edit.text().strip() if hasattr(self, 'proxy_edit') else ''
                self.pool.start(_api.RemoteThumbnailRunnable(thumb_url, iid_, self.thumb_sig, proxy=px))

        w.progress_sig.connect(on_prog); w.finished_sig.connect(on_done)
        w.error_sig.connect(on_err); w.thumb_sig.connect(on_thumb)
        w.log_sig.connect(lambda m: self.main.log(str(m)))

    def add_dl_direct(self, url: str, audio_only: bool = False, outdir: str = ""):
        """Запускает загрузку с готовым URL — не читает поля UI.
        Используется при скачивании с вкладки MediaTab, чтобы элемент
        с прогрессом и миниатюрой появлялся именно здесь.
        """
        try:
            url = (url or "").strip()
            if not url: return
            if not self._is_http_url(url):
                self.main.log(f"Отклонена некорректная ссылка (нужен http/https): {url[:60]}")
                return
            if not outdir:
                outdir = self.out.text()
            if not outdir or not _api.os.path.exists(outdir):
                outdir = _api.default_download_dir()

            iid = _api.uuid.uuid4().hex
            it = _api.QTreeWidgetItem(self.tree)
            it.setText(0, url); it.setText(1, "-"); it.setText(2, "-"); it.setText(3, "В очереди")
            it.setData(0, _api.Qt.ItemDataRole.UserRole, iid)
            it.setData(0, _api.ITEM_STATUS_ROLE, 'proc')  # синяя подсветка «в работе»
            self.items[iid] = {'item': it, 'url': url, 'audio_only': bool(audio_only)}

            quality_key = self.c_q.currentText() if hasattr(self, 'c_q') else '1080p'
            merge_fmt = (self.c_c.currentText() if hasattr(self, 'c_c') else 'mp4') or 'mp4'
            sub_lang = (self.saved_sub_lang() if hasattr(self, 'c_s') else '') or 'Выкл'
            audio_lang = (self.saved_audio_lang() if hasattr(self, 'c_a') else '') or 'Original'
            force_kf = bool(self.chk_k.isChecked()) if hasattr(self, 'chk_k') else False
            config = {
                'iid': iid, 'url': url,
                'fmt': _api.FORMAT_OPTIONS.get(quality_key, 'bestvideo[height<=1080]+bestaudio/best'),
                'outdir': outdir, 'merge': merge_fmt, 'sub_lang': sub_lang,
                'audio': audio_lang, 'force_kf': force_kf,
                'audio_only': bool(audio_only),
                'cookie_path': self.cookie_edit.text().strip() if hasattr(self, 'cookie_edit') else '',
                'proxy': self.proxy_edit.text().strip() if hasattr(self, 'proxy_edit') else '',
                'allow_insecure_tls': bool(getattr(self.main, '_ytdlp_allow_insecure_tls', False)),
            }
            self._start_download(config)
            self.main.log(f"Загрузка добавлена: {url}")
        except Exception as e:
            self.main.log(f"add_dl_direct error: {e}")

    def add_dl(self, audio_only=False):
        self.fetch_timer.stop()
        try:
            url = self.url_edit.text().strip()
            if not url: return
            if not self._is_http_url(url):
                self.main.log(f"Отклонена некорректная ссылка (нужен http/https): {url[:60]}")
                return
            iid = _api.uuid.uuid4().hex
            config = self._dl_config(iid, url, audio_only)
            self.url_edit.clear()
            it = _api.QTreeWidgetItem(self.tree)
            it.setText(0, url); it.setText(1, "-"); it.setText(2, "-"); it.setText(3, "В очереди")
            it.setData(0, _api.Qt.ItemDataRole.UserRole, iid)
            it.setData(0, _api.ITEM_STATUS_ROLE, 'proc')  # синяя подсветка «в работе»
            self.items[iid] = {'item': it, 'url': url, 'audio_only': bool(audio_only)}
            self._start_download(config)
        except Exception as e:
            self.main.log(f"add_dl error: {e}")

    def _update_stop_btn(self):
        """Кнопка СТОП активна, пока есть активные или стоящие в очереди загрузки."""
        active = bool(self.active_workers or self._dl_queue)
        try: self.btn_stop.setEnabled(active)
        except Exception: pass
        # Зеркалим состояние на кнопку СТОП в строке «Быстрая загрузка»
        # вкладки «Обработка» — быстрые загрузки идут через этот же пул.
        try: self.main.tab_media.btn_qdl_stop.setEnabled(active)
        except Exception: pass

    def _update_dl_taskbar(self):
        """Сводный прогресс загрузок на иконке в панели задач:
          • есть реальный % (v>0) — средний % (обычный режим);
          • идёт загрузка, но % неизвестен (тихий ffmpeg, v==-1) — бегущая полоса;
          • только подготовка/извлечение (v==0) или активных нет — снять индикатор,
            чтобы падающее извлечение не выглядело как «что-то грузится»."""
        try:
            vals = [v for v in self._dl_pct.values() if v is not None]
            if any(v > 0 for v in vals):
                known = [v for v in vals if v >= 0]
                self.main.set_taskbar_progress(int(sum(known) / len(known)), 100)
            elif any(v < 0 for v in vals):
                self.main.set_taskbar_progress(0, 100)  # 0 → неопределённый режим
            else:
                self.main.clear_taskbar_progress()
        except Exception:
            pass

    def _remove_worker(self, iid, worker=None):
        if worker is not None and self.active_workers.get(iid) is not worker:
            return
        self.active_workers.pop(iid, None)
        # Сигнал finished у потока срабатывает ВСЕГДА при его завершении — даже если
        # загрузка упала, не отправив error_sig/finished_sig (тогда в _dl_pct оставался
        # бы «-1», и на иконке в панели задач навсегда зависала «бегущая полоса»
        # загрузки, хотя по факту ошибка). Снимаем элемент из прогресса здесь —
        # это гарантированно убирает индикатор после ошибочной/прерванной загрузки.
        self._dl_pct.pop(iid, None)
        self._drain_queue()
        self._update_dl_taskbar()
        self._update_stop_btn()

    def _dl_config(self, iid, url, audio_only):
        """Конфиг загрузки из текущих настроек вкладки. Общий для add_dl и
        перезапуска (redownload), чтобы режимы не расходились."""
        start = self.get_sec(self.ts) or None
        end = self.get_sec(self.te) or None
        duration = self._source_duration if self._source_url == url else None
        if start and duration and start >= duration:
            start = None
        if end and start and end <= start:
            end = None
        if duration and end and end >= duration:
            end = None
        outdir = self.out.text().strip() or _api.default_download_dir()
        kodik_match = (self._kodik_populated_url == url)
        return {
            'iid': iid, 'url': url, 'fmt': _api.FORMAT_OPTIONS.get(self.c_q.currentText(), 'best'),
            'outdir': outdir, 'merge': self.c_c.currentText(), 'sub_lang': self.saved_sub_lang(),
            'audio': self.saved_audio_lang(), 'force_kf': self.chk_k.isChecked(),
            'start_s': start, 'end_s': end, 'source_duration': duration,
            'audio_only': bool(audio_only),
            'cookie_path': self.cookie_edit.text().strip(),
            'proxy': self.proxy_edit.text().strip(),
            'allow_insecure_tls': bool(getattr(self.main, '_ytdlp_allow_insecure_tls', False)),
            'kodik_episode': self._kodik_episode_value() if kodik_match else None,
            'kodik_translation': (
                (lambda t: "" if t in ("", "—") else t)(self.kodik_trans.currentText().strip())
                if kodik_match else ""
            ),
        }

    def _launch_download(self, config):
        iid = config['iid']
        worker = _api.YtdlpWorker(config)
        self.active_workers[iid] = worker
        worker.finished.connect(lambda i=iid, w=worker: self._remove_worker(i, w))
        self._connect_worker_signals(worker, iid)
        worker.start()
        self._update_stop_btn()

    def _download_conflict_key(self, config):
        """Ключ потенциального конфликта выходного файла/.part между параллельными загрузками."""
        raw_url = (config.get('url') or '').strip()
        try:
            norm_url = _api.clean_url(raw_url)
        except Exception:
            norm_url = raw_url
        out_dir = (config.get('outdir') or '').strip() or _api.default_download_dir()
        try:
            norm_dir = _api.os.path.normcase(_api.os.path.abspath(out_dir))
        except Exception:
            norm_dir = out_dir
        return (
            norm_url,
            norm_dir,
            config.get('start_s'),
            config.get('end_s'),
            config.get('kodik_episode'),
        )

    def _has_active_conflict(self, config):
        key = self._download_conflict_key(config)
        for active_worker in self.active_workers.values():
            active_cfg = getattr(active_worker, 'c', None)
            if isinstance(active_cfg, dict) and self._download_conflict_key(active_cfg) == key:
                return True
        return False

    def _drain_queue(self):
        remaining = []
        for cfg in self._dl_queue:
            iid = cfg.get('iid', '')
            if iid not in self.items:
                continue
            if (len(self.active_workers) < self.MAX_CONCURRENT_DOWNLOADS
                    and iid not in self.active_workers
                    and not self._has_active_conflict(cfg)):
                self._launch_download(cfg)
            else:
                remaining.append(cfg)
        self._dl_queue = remaining

    def _start_download(self, config):
        iid = config['iid']
        self.items[iid]['config'] = dict(config)
        self._dl_queue = [c for c in self._dl_queue if c.get('iid') != iid]
        if (len(self.active_workers) >= self.MAX_CONCURRENT_DOWNLOADS
                or self._has_active_conflict(config)):
            self._dl_queue.append(config)
            self._update_stop_btn()
            return
        self._launch_download(config)

    def redownload_sel(self):
        """Скачать выбранные заново В ТОЙ ЖЕ строке — без дубля в списке.
        Если по элементу ещё идёт воркер, СНАЧАЛА останавливаем его: иначе два
        процесса пишут один и тот же выходной файл и падают с WinError 32
        («файл занят другим процессом», 'X.m4a'->'X.m4a')."""
        for it in list(self.tree.selectedItems()):
            try:
                iid = it.data(0, _api.Qt.ItemDataRole.UserRole)
                entry = self.items.get(iid, {}) if iid else {}
                url = (entry.get('url') if isinstance(entry, dict) else "") or it.text(0)
                if not (url and url.strip().startswith('http')):
                    continue
                url = url.strip()
                audio_only = bool(entry.get('audio_only', False)) if isinstance(entry, dict) else False
                # Гасим прежний воркер этого же элемента (если ещё активен) —
                # не плодим второй процесс на тот же файл.
                old = self.active_workers.get(iid)
                current = self._dl_config(iid, url, audio_only)
                config = dict(entry.get('config') or current)
                # Retain this video's range/episode, while allowing the user to
                # retry with a different proxy, cookies or quality.
                for key in ('fmt', 'merge', 'sub_lang', 'audio', 'force_kf', 'cookie_path', 'proxy'):
                    config[key] = current[key]
                config['overwrite'] = True
                entry['restart_config'] = config

                def restart(i=iid, item=it, saved=entry, settings=config, address=url):
                    if self.items.get(i) is not saved or saved.get('restart_config') is not settings:
                        return
                    saved.pop('restart_config', None)
                    item.setText(1, "-"); item.setText(2, "-"); item.setText(3, "В очереди")
                    item.setToolTip(3, "")
                    item.setData(0, _api.ITEM_STATUS_ROLE, 'proc')
                    self.tree.viewport().update()
                    self._start_download(settings)
                    self.main.log(f"Повторная загрузка: {address}")

                if old and old.isRunning():
                    old.finished.connect(restart)
                    old.stop()
                else:
                    restart()
            except Exception as e:
                self.main.log(f"redownload error: {e}")

    def clear_all(self):
        """Останавливает активные загрузки и очищает список без краша от
        запоздалых сигналов удалённых QTreeWidgetItem."""
        self.stop_all_dl()
        self.items.clear()
        self._dl_pct.clear()
        self.tree.clear()
        self._update_dl_taskbar()
        self._update_stop_btn()

    def delete_sel(self):
        try:
            removed = set()
            for it in list(self.tree.selectedItems()):
                iid = it.data(0, _api.Qt.ItemDataRole.UserRole)
                if iid:
                    removed.add(iid)
                    worker = self.active_workers.get(iid)
                    if worker:
                        worker.stop()
                    self.items.pop(iid, None)
                    self._dl_pct.pop(iid, None)
                self.tree.invisibleRootItem().removeChild(it)
            if removed and self._dl_queue:
                self._dl_queue = [c for c in self._dl_queue if c.get('iid') not in removed]
            self._update_dl_taskbar()
            self._update_stop_btn()
        except Exception: pass

    def set_thumb(self, iid, icon):
        try:
            entry = self.items.get(iid)
            if entry and isinstance(entry, dict):
                it = entry.get('item')
                if it and isinstance(it, _api.QTreeWidgetItem):
                    if isinstance(icon, _api.QImage):
                        if icon.isNull():
                            return
                        icon = _api.QIcon(_api.QPixmap.fromImage(icon))
                    it.setIcon(0, icon)
        except Exception: pass


YtdlpTab.__module__ = _api.__name__
_api.YtdlpTab = YtdlpTab

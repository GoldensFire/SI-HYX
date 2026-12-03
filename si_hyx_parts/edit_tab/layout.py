# -*- coding: utf-8 -*-
# SI-HYX — Copyright (C) 2026 GoldensFire; GNU GPL v3 or later.
# See LICENSE and the public module for attribution and API.
"""Монтаж: построение интерфейса, прогресс и подгонка видеовыхода."""
import edit_tab as _api


# Подпись с «…» посередине — общая с «Обработкой» (widgets.ElidedLabel).
_ElidedLabel = _api.ElidedLabel


class EditTabLayoutMixin:
    """Монтаж: построение интерфейса, прогресс и подгонка видеовыхода."""

    def _build_sidebar(self):
        """Правая колонка общей боковой панели: файл, инфо, экспорт.
        Возвращает её виджет и layout — секции «качество» и «прокси»
        дозаполняют ту же колонку, а _build_center_area ставит её рядом с
        колонкой дорожек в одну прокрутку."""
        sb_content = _api.QWidget()
        sb_content.setFixedWidth(264)
        sb_layout = _api.QVBoxLayout(sb_content)
        # Правый отступ 14px — «дорожка» для вертикального скроллбара общей
        # панели, чтобы он не перекрывал содержимое.
        sb_layout.setContentsMargins(16, 16, 14, 16)
        sb_layout.setSpacing(12)

        # File section
        self.lbl_file = _ElidedLabel("Нет файла")
        self.lbl_file.setStyleSheet(f"""
            color: {_api.C['text3']};
            font-size: 11px;
            padding: 8px;
            background: {_api.C['surface2']};
            border: 1px dashed {_api.C['border2']};
            border-radius: 6px;
        """)
        self.lbl_file.setAlignment(_api.Qt.AlignmentFlag.AlignCenter)
        sb_layout.addWidget(self.lbl_file)

        # Кнопки работы с файлом в одну строку: «Открыть» занимает половину
        # ширины, рядом — «Очистить» (убирает текущий файл и сбрасывает редактор).
        file_btn_row = _api.QHBoxLayout()
        file_btn_row.setSpacing(8)
        btn_open = _api.make_icon_btn("Открыть", accent=True, icon='fa5s.folder-open')
        self._relax_width(btn_open)  # не заставляем панель расширяться под текст
        btn_open.clicked.connect(self.open_file)
        btn_clear = _api.make_icon_btn("Очистить", icon='fa5s.trash')
        self._relax_width(btn_clear)
        btn_clear.setToolTip("Убрать текущий файл и очистить редактор")
        btn_clear.clicked.connect(self.clear_file)
        file_btn_row.addWidget(btn_open, 1)
        file_btn_row.addWidget(btn_clear, 1)
        sb_layout.addLayout(file_btn_row)

        sb_layout.addWidget(_api.make_divider())

        # Media info card
        info_card = _api.InfoCard("МЕДИА ИНФОРМАЦИЯ")
        self.lbl_duration = info_card.add_row("Длительность", "lbl_duration")
        self.lbl_fps      = info_card.add_row("FPS",          "lbl_fps")
        self.lbl_vstream  = info_card.add_row("Видео",        "lbl_vstream")
        self.lbl_astream  = info_card.add_row("Аудио",        "lbl_astream")
        self.lbl_abitrate = info_card.add_row("Битрейт аудио", "lbl_abitrate")
        sb_layout.addWidget(info_card)

        sb_layout.addWidget(_api.make_divider())

        # Export settings card
        export_card = _api.InfoCard("НАСТРОЙКИ ЭКСПОРТА")

        mode_lbl = _api.QLabel("Режим обрезки")
        mode_lbl.setStyleSheet(f"color: {_api.C['text3']}; font-size: 12px;")
        export_card._body.addWidget(mode_lbl)

        self.cmb_mode = _api.QComboBox()
        self.cmb_mode.addItems([
            "Быстро (без потерь)",
            "Перекодировать",
            "Только аудио (MP3)",
            "Smart Cut (умная)",
            "Перекодировать настройками «Обработки»",
            "(Аудио) Перекодировать настройками «Обработки»",
        ])
        # По умолчанию — «Перекодировать» (кадрово точная обрезка).
        self.cmb_mode.setCurrentIndex(1)
        self.cmb_mode.setToolTip(
            "Быстро — copy без перекодировки (начало прилипает к ключевому кадру).\n"
            "Перекодировать — кадрово точно, но медленно и с потерями.\n"
            "Smart Cut — точные границы реза перекодируются, середина копируется "
            "без потерь (быстро и с сохранением качества).\n"
            "Перекодировать настройками «Обработки» — точный рез и текущие настройки "
            "вкладки «Обработка» (кодек/CRF/скорость/громкость/fps) ОДНИМ проходом, "
            "без двойной перекодировки. Наложенные картинки вшиваются тем же "
            "проходом; кодировщик и «Вшить субтитры»/кадрирование/пикселизация "
            "в этом режиме не применяются.\n"
            "(Аудио) Перекодировать настройками «Обработки» — то же самое, но "
            "видеоряд отбрасывается: на выходе ТОЛЬКО звуковая дорожка (.opus) с "
            "текущими настройками звука «Обработки» (битрейт/громкость/фейды/"
            "скорость).")
        # Не даём комбобоксу диктовать ширину панели по длине пункта (иначе панель
        # переполняется и обрезается). Закрытый комбо подстраивается под N символов,
        # полный текст пунктов виден в выпадающем списке.
        self.cmb_mode.setSizeAdjustPolicy(
            _api.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_mode.setMinimumContentsLength(8)
        self._relax_width(self.cmb_mode)
        self.cmb_mode.setStyleSheet(f"""
            QComboBox {{
                background: {_api.C['surface3']};
                color: {_api.C['text']};
                border: 1px solid {_api.C['border2']};
                border-radius: 5px;
                padding: 6px 10px;
                font-size: 12px;
            }}
            QComboBox::drop-down {{ border: none; width: 20px; }}
            QComboBox QAbstractItemView {{
                background: {_api.C['surface3']};
                color: {_api.C['text']};
                selection-background-color: {_api.C['accent']};
                border: 1px solid {_api.C['border2']};
            }}
        """)
        export_card._body.addWidget(self.cmb_mode)

        # Кодировщик для перекодировки (режим «Перекодировать» и границы Smart Cut):
        # CPU (libx264) — лучшее качество/совместимость; GPU — быстрее, грузит
        # видеокарту. На «Быстро (без потерь)» не влияет (там copy без кодека).
        enc_lbl = _api.QLabel("Кодировщик (перекодировка)")
        enc_lbl.setStyleSheet(f"color: {_api.C['text3']}; font-size: 12px;")
        export_card._body.addWidget(enc_lbl)

        self.cmb_encoder = _api.QComboBox()
        self.cmb_encoder.addItems([
            "Авто",
            "Процессор (CPU)",
            "Видеокарта (GPU)",
        ])
        self.cmb_encoder.setToolTip(
            "Чем перекодировать видео при обрезке с перекодировкой и на границах "
            "Smart Cut.\n"
            "Процессор (CPU) — libx264, лучшее качество и совместимость, медленнее.\n"
            "Видеокарта (GPU) — аппаратный кодек (NVENC/QSV/AMF), быстрее, "
            "нагружает видеокарту.\n"
            "Если выбранного варианта нет в сборке — автоматический откат.")
        self.cmb_encoder.setSizeAdjustPolicy(
            _api.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_encoder.setMinimumContentsLength(8)
        self._relax_width(self.cmb_encoder)
        self.cmb_encoder.setStyleSheet(self.cmb_mode.styleSheet())
        export_card._body.addWidget(self.cmb_encoder)

        self.chk_overwrite = _api.QCheckBox("Перезаписать файл")
        self.chk_overwrite.setChecked(True)
        self._relax_width(self.chk_overwrite)
        self.chk_overwrite.setStyleSheet(f"""
            QCheckBox {{
                color: {_api.C['text2']};
                font-size: 12px;
                spacing: 6px;
                /* Своя таблица стилей иначе красит строку цветом окна —
                   тёмная полоса поперёк карточки. */
                background: transparent;
            }}
            QCheckBox::indicator {{
                width: 15px; height: 15px;
                border: 1px solid {_api.C['border2']};
                border-radius: 3px;
                background: {_api.C['surface3']};
            }}
            QCheckBox::indicator:checked {{
                background: {_api.C['accent']};
                border-color: {_api.C['accent']};
            }}
        """)
        export_card._body.addWidget(self.chk_overwrite)

        # Вшивание (hardsub) выбранных субтитров прямо в картинку. ВНИМАНИЕ:
        # это всегда требует ПЕРЕКОДИРОВКИ видео (пиксели субтитров рисуются на
        # кадрах) — без перекодировки можно лишь встроить субтитры отдельной
        # дорожкой, но не «вжечь» в изображение. Сам чекбокс размещаем НЕ здесь,
        # а в правой панели рядом с кнопками «Сохранить кадр»/«Удалить исходник»
        # (см. сборку side-панели ниже) — создаём заранее, добавим туда.
        self.chk_burn_subs = _api.QCheckBox("Вшить субтитры")
        self.chk_burn_subs.setChecked(False)
        self._relax_width(self.chk_burn_subs)
        self.chk_burn_subs.setToolTip(
            "Жёстко впечатывает выбранную дорожку субтитров в кадр.\n"
            "Требует перекодировки видео (режим обрезки будет проигнорирован).\n"
            "Субтитры выбираются в панели справа от видео.")
        self.chk_burn_subs.setStyleSheet(self.chk_overwrite.styleSheet())

        # Папка сохранения результата ("" = рядом с исходником)
        dst_lbl = _api.QLabel("Папка сохранения")
        dst_lbl.setStyleSheet(f"color: {_api.C['text3']}; font-size: 12px;")
        self._relax_width(dst_lbl)
        export_card._body.addWidget(dst_lbl)
        # Длинный путь сокращается в середине по ширине метки (_ElidedLabel)
        # и панель не распирает.
        self.lbl_export_dir = _ElidedLabel("Рядом с исходником")
        self.lbl_export_dir.setStyleSheet(
            f"color: {_api.C['text2']}; font-size: 11px; padding: 4px 6px; "
            f"background: {_api.C['surface3']}; border: 1px solid {_api.C['border2']}; border-radius: 5px;")
        export_card._body.addWidget(self.lbl_export_dir)
        dst_row = _api.QHBoxLayout(); dst_row.setSpacing(6)
        btn_dst = _api.make_icon_btn("Выбрать", icon='fa5s.folder')
        self._relax_width(btn_dst)
        btn_dst.clicked.connect(self._choose_export_dir)
        btn_dst_reset = _api.make_icon_btn("", icon='fa5s.undo')
        # Узкая квадратная кнопка: убираем боковой паддинг make_icon_btn,
        # фиксируем размер.
        btn_dst_reset.setStyleSheet(btn_dst_reset.styleSheet()
                                    + "\nQPushButton { padding: 5px 0; }")
        btn_dst_reset.setFixedSize(34, 32)
        btn_dst_reset.setToolTip("Сбросить — сохранять рядом с исходником")
        btn_dst_reset.clicked.connect(self._reset_export_dir)
        dst_row.addWidget(btn_dst, 1); dst_row.addWidget(btn_dst_reset, 0)
        export_card._body.addLayout(dst_row)

        sb_layout.addWidget(export_card)

        return sb_content, sb_layout

    def _build_quality_card(self):
        """Карточка «Качество воспроизведения» в боковой панели. Возвращает карточку
        (следующая секция вставляет карточку прокси сразу после неё)."""
        # ── Качество воспроизведения (как в Filmora) ──────────────────────────
        # Понижает разрешение ТОЛЬКО предпросмотра (через прокси), чтобы плеер и
        # перемотка работали шустрее на слабом железе/тяжёлых файлах. На экспорт
        # не влияет — он всегда из оригинала.
        pbq_card = _api.InfoCard("ВОСПРОИЗВЕДЕНИЕ")
        pbq_lbl = _api.QLabel("Качество воспроизведения")
        pbq_lbl.setStyleSheet(f"color: {_api.C['text3']}; font-size: 12px;")
        self.cmb_pb_quality = _api.QComboBox()
        self.cmb_pb_quality.addItems([
            "Полное качество",
            "1/2 — быстрее",
            "1/4 — ещё быстрее",
        ])
        self.cmb_pb_quality.setToolTip(
            "Качество предпросмотра (не влияет на экспорт).\n"
            "Полное — играет оригинал без прокси. Исключение — AV1: его "
            "QtMultimedia не тянет напрямую, поэтому для него прокси строится "
            "всегда (это единственный случай «не поддерживается»).\n"
            "1/2 и 1/4 — плеер всегда показывает уменьшенную копию (прокси): "
            "воспроизведение и перемотка работают быстрее на тяжёлых файлах.")
        self.cmb_pb_quality.setSizeAdjustPolicy(
            _api.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_pb_quality.setMinimumContentsLength(8)
        self._relax_width(self.cmb_pb_quality)
        self.cmb_pb_quality.setStyleSheet(self.cmb_mode.styleSheet())
        self.cmb_pb_quality.currentIndexChanged.connect(self._on_pb_quality_changed)
        pbq_card._body.addWidget(pbq_lbl)
        pbq_card._body.addWidget(self.cmb_pb_quality)

        return pbq_card

    def _build_proxy_card(self, pbq_card, sb_layout):
        """Карточка «Прокси только для части файла» — ставится под карточкой качества."""
        # ── Прокси только для части файла ─────────────────────────────────────
        # Сколько МИНУТ исходника превращать в прокси (0 = весь файл). Усечённый
        # прокси собирается быстрее на длинных/тяжёлых видео; предпросмотр тогда
        # ограничен этим отрезком, на экспорт/обрезку не влияет (она из оригинала).
        pmin_lbl = _api.QLabel("Минут для прокси")
        pmin_lbl.setStyleSheet(f"color: {_api.C['text3']}; font-size: 12px;")
        self.spin_proxy_min = _api.QSpinBox()
        self.spin_proxy_min.setRange(0, 600)
        self.spin_proxy_min.setValue(0)
        self.spin_proxy_min.setSpecialValueText("Весь файл")
        self.spin_proxy_min.setSuffix(" мин")
        self.spin_proxy_min.setToolTip(
            "Создавать прокси только для первых N минут видео (0 — весь файл).\n"
            "Усечённый прокси собирается быстрее на длинных/тяжёлых файлах.\n"
            "Предпросмотр ограничится этим отрезком; на экспорт и обрезку не влияет.")
        self._relax_width(self.spin_proxy_min)
        self.spin_proxy_min.valueChanged.connect(lambda *_: self._on_pb_quality_changed())
        pbq_card._body.addWidget(pmin_lbl)
        pbq_card._body.addWidget(self.spin_proxy_min)
        sb_layout.addWidget(pbq_card)

        # Proxy badge
        self.lbl_proxy = _api.QLabel("")
        self.lbl_proxy.setStyleSheet(f"""
            color: {_api.C['yellow']};
            font-size: 11px;
            font-weight: 600;
            padding: 4px 8px;
            background: rgba(245,158,11,0.12);
            border: 1px solid rgba(245,158,11,0.3);
            border-radius: 4px;
        """)
        self.lbl_proxy.setVisible(False)
        sb_layout.addWidget(self.lbl_proxy)

        sb_layout.addStretch()

    def _build_export_button(self):
        """Кнопка «Экспорт» (встаёт в конец строки плеера, длительность итога —
        прямо на подписи). Прогресс экспорта — в общей полосе внизу окна:
        отдельная метка внизу боковой панели висела поверх настроек экспорта."""
        self.btn_cut = _api.QPushButton("Экспорт")
        self._export_btn_label = "Экспорт"
        self._export_btn_icon = 'fa5s.file-export'
        self.btn_cut.setIcon(_api.get_icon('fa5s.file-export', color='#1e1e2e'))
        self.btn_cut.setIconSize(_api.QSize(18, 18))
        # Ширина — как у правой колонки панели над кнопкой; длинная подпись
        # («Создать видео · …») раздвигает её. Жёсткого минимума нет: строка
        # плеера не влезала в окно шириной меньше ~1400 px, и правый край кнопки уходил
        # за край окна. Теперь в тесноте кнопка сжимается, а длительность из
        # подписи прячет _refresh_export_btn (пределы ширины ставит он же).
        self.btn_cut.setSizePolicy(_api.QSizePolicy.Policy.Expanding,
                                   _api.QSizePolicy.Policy.Fixed)
        self.btn_cut.installEventFilter(self)
        self.btn_cut.setFocusPolicy(_api.Qt.FocusPolicy.NoFocus)
        self.btn_cut.clicked.connect(self.start_cut)
        # Зелёная, как кнопка «НАЧАТЬ» во вкладке «Обработка» (#b_run в config.py).
        self.btn_cut.setStyleSheet(f"""
            QPushButton {{
                background: #a6e3a1;
                color: #1e1e2e;
                border: none;
                border-radius: 6px;
                padding: 0 14px;
                font-weight: 700;
                font-size: 13px;
                letter-spacing: 0.3px;
            }}
            QPushButton:hover {{ background: #94e2d5; }}
            QPushButton:pressed {{ background: #74c7ec; }}
            QPushButton:disabled {{ background: {_api.C['surface3']}; color: {_api.C['text3']}; }}
        """)

        # Шестерёнка рядом — настройки «Обработки» для режимов «Перекодировать
        # настройками «Обработки»» (_open_export_settings). Её место отнято у
        # «Экспорт»: вместе они не шире правой колонки (см. _refresh_export_btn).
        self.btn_export_settings = _api.make_icon_btn("", icon='fa5s.cog')
        self.btn_export_settings.setIconSize(_api.QSize(16, 16))
        self.btn_export_settings.setFixedWidth(self._EXPORT_GEAR_W)
        self.btn_export_settings.setFocusPolicy(_api.Qt.FocusPolicy.NoFocus)
        self.btn_export_settings.setToolTip(
            "Настройки экспорта «Перекодировать настройками «Обработки»»: звук и "
            "видео — те же, что во вкладке «Обработка» (связаны в обе стороны)")
        self.btn_export_settings.clicked.connect(self._open_export_settings)

        # progress/log_label больше не показываются в интерфейсе (прогресс идёт в
        # общий прогрессбар окна). Оставлены скрытыми, чтобы существующий код,
        # дёргающий .setText()/.setValue(), не падал.
        self.progress = _api.QProgressBar()
        self.progress.setValue(0)
        self.progress.setVisible(False)
        self.log_label = _api.QLabel("")
        self.log_label.setVisible(False)

    def _build_center_area(self, sb_content):
        """Центральная область: холст видео и справа общая боковая панель —
        колонка дорожек и колонка файла/экспорта (sb_content) в одной
        прокрутке. Возвращает layout center."""
        # ── Center area ───────────────────────────────────────────────────
        center = _api.QVBoxLayout()
        center.setContentsMargins(0, 0, 0, 0)
        center.setSpacing(0)

        # Video player area + правая панель (дорожки/субтитры/индикатор звука).
        # Панель занимает место, где раньше были чёрные поля сбоку от видео.
        video_row = _api.QHBoxLayout()
        video_row.setContentsMargins(0, 0, 0, 0)
        video_row.setSpacing(0)

        self.video_container = _api.QFrame()
        self.video_container.setObjectName("VideoContainer")
        # Фон — цвет интерфейса (а не чёрный): пустота вокруг кадра сливается с UI.
        self.video_container.setStyleSheet(f"#VideoContainer {{ background: {_api.C['bg']}; }}")
        vc_layout = _api.QHBoxLayout(self.video_container)
        self.vc_layout = vc_layout
        vc_layout.setContentsMargins(0, 0, 0, 0)
        # Видео центрировано (по горизонтали и вертикали); точный аспект кадра
        # задаётся в _adjust_video_height → внутри виджета полей нет, а свободное
        # место по бокам — это фон цвета интерфейса.
        vc_layout.addWidget(self.video_widget, 0, _api.Qt.AlignmentFlag.AlignCenter)
        # Размер холста задаёт _adjust_video_height по месту, которое осталось
        # контейнеру, а не наоборот: иначе минимум холста держал контейнер, и
        # когда таймлайн рос (добавились дорожки), раскладка сжимала контейнер
        # ниже этого минимума — холст (нативное окно сцены, его соседи не
        # перекрывают) вылезал на строку кнопок. Поэтому пересчёт — на каждый
        # ресайз самого контейнера (eventFilter), а не только вкладки.
        _ign = _api.QSizePolicy.Policy.Ignored
        self.video_container.setSizePolicy(_ign, _ign)
        self.video_container.installEventFilter(self)
        # Оверлей субтитров (VLC-стиль) создаётся лениво как отдельное окно поверх
        # видео — см. _ensure_overlay/_position_overlay (QVideoWidget нативный,
        # обычный дочерний виджет под ним не виден).
        video_row.addWidget(self.video_container, 1)

        # Боковая панель ОДНА: слева колонка дорожек/субтитров/кнопок, справа —
        # файл, инфо и настройки экспорта. Раньше это были две панели, каждая
        # со своей прокруткой; теперь общий скроллбар у правого края. В
        # прокрутке каждый элемент держит свой размер: в невысоком окне Qt
        # раньше ужимал виджеты НИЖЕ их минимума (список слоёв сплющивался в
        # полоску, подпись «Прозрачность» налезала на кнопки слоя).
        side = _api.QFrame()
        side.setObjectName("SidePanel")
        side.setFixedWidth(196 + 1 + 264)
        side.setStyleSheet(f"#SidePanel {{ background: {_api.C['surface']}; border-left: 1px solid {_api.C['border']}; }}")
        side_outer = _api.QVBoxLayout(side)
        side_outer.setContentsMargins(0, 0, 0, 0)
        side_outer.setSpacing(0)
        side_scroll = _api.QScrollArea()
        side_scroll.setObjectName("SidePanelScroll")
        side_scroll.setWidgetResizable(True)
        side_scroll.setFrameShape(_api.QFrame.Shape.NoFrame)
        side_scroll.setHorizontalScrollBarPolicy(_api.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        side_scroll.setVerticalScrollBarPolicy(_api.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        # Свой стиль скроллбара не задаём — общий стиль приложения; фон тоже
        # (контент прозрачный → виден surface самой панели).
        side_scroll.setStyleSheet("QScrollArea#SidePanelScroll { border: none; }")
        panel = _api.QWidget()
        panel_l = _api.QHBoxLayout(panel)
        panel_l.setContentsMargins(0, 0, 0, 0)
        panel_l.setSpacing(0)
        side_content = _api.QWidget()
        side_content.setFixedWidth(196)
        side_l = _api.QVBoxLayout(side_content)
        side_l.setContentsMargins(10, 10, 10, 10)
        side_l.setSpacing(6)
        col_sep = _api.QFrame()
        col_sep.setFixedWidth(1)
        col_sep.setStyleSheet(f"background: {_api.C['border']};")
        panel_l.addWidget(side_content, 0)
        panel_l.addWidget(col_sep, 0)
        panel_l.addWidget(sb_content, 0)
        side_scroll.setWidget(panel)
        side_outer.addWidget(side_scroll, 1)

        _combo_css = f"""
            QComboBox {{
                background: {_api.C['surface3']}; color: {_api.C['text']};
                border: 1px solid {_api.C['border2']}; border-radius: 5px;
                padding: 5px 0px 5px 8px; font-size: 12px;
            }}
            QComboBox::drop-down {{ border: none; width: 18px; }}
            QComboBox QAbstractItemView {{
                background: {_api.C['surface3']}; color: {_api.C['text']};
                selection-background-color: {_api.C['accent']};
                border: 1px solid {_api.C['border2']};
            }}
        """
        def _find_btn(tip, slot):
            b = _api.QPushButton()
            b.setIcon(_api.get_icon('fa5s.folder-open'))
            b.setIconSize(_api.QSize(20, 20))
            b.setToolTip(tip)
            b.setCursor(_api.Qt.CursorShape.PointingHandCursor)
            b.setFixedSize(30, 28)
            b.setStyleSheet(f"""
                QPushButton {{ background: {_api.C['surface3']}; color: {_api.C['text']};
                    border: 1px solid {_api.C['border2']}; border-radius: 5px;
                    padding: 0; font-size: 13px; }}
                QPushButton:hover {{ background: {_api.C['border2']};
                    border-color: {_api.C['accent']}; }}
            """)
            b.clicked.connect(slot)
            return b

        lbl_at = _api.QLabel("Аудиодорожка")
        lbl_at.setStyleSheet(f"color: {_api.C['text3']}; font-size: 11px; font-weight: 700;")
        side_l.addWidget(lbl_at)
        at_row = _api.QHBoxLayout(); at_row.setContentsMargins(0, 0, 0, 0); at_row.setSpacing(5)
        self.cmb_audio = _api.QComboBox()
        self.cmb_audio.setStyleSheet(_combo_css)
        self.cmb_audio.setSizeAdjustPolicy(
            _api.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_audio.setMinimumContentsLength(6)
        self.cmb_audio.currentIndexChanged.connect(self.on_audio_track_changed)
        at_row.addWidget(self.cmb_audio, 1)
        self.btn_find_audio = _find_btn(
            "Найти внешний аудиофайл (озвучку) на ПК", self.find_external_audio)
        at_row.addWidget(self.btn_find_audio, 0)
        side_l.addLayout(at_row)

        # Заголовок «Субтитры» + кнопка-карандаш (правка текста субтитров прямо тут).
        # Карандаш — сразу за подписью и не выше её строки: прежняя кнопка 24×20
        # стояла у правого края выше текста и раздувала отступы вокруг строки.
        st_hdr = _api.QHBoxLayout(); st_hdr.setContentsMargins(0, 0, 0, 0); st_hdr.setSpacing(4)
        lbl_st = _api.QLabel("Субтитры")
        lbl_st.setStyleSheet(f"color: {_api.C['text3']}; font-size: 11px; font-weight: 700;")
        st_hdr.addWidget(lbl_st, 0, _api.Qt.AlignmentFlag.AlignVCenter)
        self.btn_edit_subs = _api.QPushButton()
        self.btn_edit_subs.setIcon(_api.get_icon('fa5s.edit', color=_api.C['text2']))
        lbl_st.ensurePolished()   # размер шрифта из styleSheet — до замера
        row_h = max(14, lbl_st.sizeHint().height())
        self.btn_edit_subs.setIconSize(_api.QSize(row_h - 3, row_h - 3))
        self.btn_edit_subs.setFixedSize(row_h + 4, row_h)
        self.btn_edit_subs.setCursor(_api.Qt.CursorShape.PointingHandCursor)
        self.btn_edit_subs.setToolTip(
            "Редактировать выбранные субтитры в окне «Создать субтитры»: "
            "текст, тайминг и стиль реплик")
        self.btn_edit_subs.setStyleSheet(f"""
            QPushButton {{ background: transparent; border: none; border-radius: 4px; }}
            QPushButton:hover {{ background: {_api.C['surface3']}; }}
            QPushButton:pressed {{ background: {_api.C['border2']}; }}
        """)
        self.btn_edit_subs.clicked.connect(self.edit_subtitles)
        st_hdr.addWidget(self.btn_edit_subs, 0, _api.Qt.AlignmentFlag.AlignVCenter)
        # Автосинхронизация: реплики отстают или спешат на пару секунд —
        # сдвинуть их к речи выбранной аудиодорожки (subtitle_sync).
        self.btn_sync_subs = _api.QPushButton()
        self.btn_sync_subs.setIcon(_api.get_icon('mdi6.timer-sync-outline', color=_api.C['text2']))
        self.btn_sync_subs.setIconSize(_api.QSize(row_h, row_h))
        self.btn_sync_subs.setFixedSize(row_h + 4, row_h)
        self.btn_sync_subs.setCursor(_api.Qt.CursorShape.PointingHandCursor)
        self.btn_sync_subs.setToolTip(
            "Синхронизировать субтитры со звуком: если реплики отстают или "
            "спешат на пару секунд, они сдвигаются к речи выбранной "
            "аудиодорожки. Результат — копия субтитров, она сразу выбирается; "
            "исходная дорожка остаётся в списке")
        self.btn_sync_subs.setStyleSheet(self.btn_edit_subs.styleSheet())
        self.btn_sync_subs.clicked.connect(self.sync_subtitles)
        st_hdr.addWidget(self.btn_sync_subs, 0, _api.Qt.AlignmentFlag.AlignVCenter)
        st_hdr.addStretch(1)
        side_l.addLayout(st_hdr)
        st_row = _api.QHBoxLayout(); st_row.setContentsMargins(0, 0, 0, 0); st_row.setSpacing(5)
        self.cmb_subs = _api.QComboBox()
        self.cmb_subs.setStyleSheet(_combo_css)
        self.cmb_subs.setSizeAdjustPolicy(
            _api.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_subs.setMinimumContentsLength(6)
        self.cmb_subs.currentIndexChanged.connect(self.on_sub_track_changed)
        st_row.addWidget(self.cmb_subs, 1)
        self.btn_find_subs = _find_btn(
            "Найти внешний файл субтитров на ПК", self.find_external_subs)
        st_row.addWidget(self.btn_find_subs, 0)
        side_l.addLayout(st_row)

        # Стиль вшиваемых субтитров (hardsub): как в программе или как в оригинале.
        lbl_ss = _api.QLabel("Стиль вшитых субтитров")
        lbl_ss.setStyleSheet(f"color: {_api.C['text3']}; font-size: 11px; font-weight: 700;")
        side_l.addWidget(lbl_ss)
        self.cmb_sub_style = _api.QComboBox()
        self.cmb_sub_style.addItems(["Авто", "Как в программе", "Как в оригинале"])
        # По умолчанию — «Как в оригинале» (стиль из самих субтитров, ничего не навязываем).
        self.cmb_sub_style.setCurrentIndex(2)
        self.cmb_sub_style.setToolTip(
            "Стиль субтитров при вшивании в кадр — им же они видны в плеере.\n"
            "Стиль программы — как у караоке\n"
            "в генерации паков: шрифт Karaoke Rounded, обводка и тень.\n"
            "Авто — стиль программы для SRT/VTT и субтитров MP4, у ASS/SSA свой.\n"
            "Как в программе — стиль программы даже поверх ASS/SSA.\n"
            "Как в оригинале — собственный стиль ASS/SSA и субтитров MP4;\n"
            "у SRT/VTT своего стиля нет — им стиль программы, как в превью.")
        self.cmb_sub_style.setStyleSheet(_combo_css)
        self.cmb_sub_style.setSizeAdjustPolicy(
            _api.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_sub_style.setMinimumContentsLength(6)
        # Превью рисует субтитры тем же стилем, что вшьёт экспорт.
        self.cmb_sub_style.currentIndexChanged.connect(self._on_sub_style_changed)
        side_l.addWidget(self.cmb_sub_style)

        # Чекбокс «Вшить субтитры» — НАД индикатором уровня звука (по просьбе
        # пользователя). Кнопки кадра/удаления переехали в самый низ панели.
        # Список наложенных картинок (появляется, только когда слои есть).
        self.overlay_panel = _api.OverlayLayersPanel()
        self.overlay_panel.selected.connect(self._on_overlay_selected)
        self.overlay_panel.cropRequested.connect(self._crop_image_overlay)
        self.overlay_panel.deleteRequested.connect(self._delete_image_overlay)
        self.overlay_panel.opacityChanged.connect(self._set_overlay_opacity)
        self.overlay_panel.resetRequested.connect(self._reset_image_overlay)
        side_l.addSpacing(6)
        side_l.addWidget(self.overlay_panel)

        side_l.addSpacing(6)
        side_l.addWidget(self.chk_burn_subs)

        # Низ боковой панели: СЛЕВА — кнопки «Сохранить кадр»/«Удалить исходник»
        # (столбиком), СПРАВА — индикатор уровня звука. Прежде кнопки лежали ПОД
        # индикатором и перекрывали подписи каналов L/R (см. скрин); теперь они
        # сбоку, и шкала уровня занимает всю доступную высоту панели.
        # «Кадрировать видео» — значок над «Сохранить кадр»: включаешь, выделяешь
        # область прямо на видео, и при «Экспорт» итоговое ВИДЕО кадрируется по
        # этой рамке (а не только сохраняемый кадр). Повторное нажатие выключает и
        # сбрасывает рамку. Кадрирование требует перекодировки (copy не умеет
        # crop), поэтому при активной рамке быстрый режим переключается на
        # «Перекодировать» автоматически.
        self.btn_crop_frame = _api.make_icon_btn("")
        self.btn_crop_frame.setIcon(_api.get_icon('fa5s.crop-alt'))
        self.btn_crop_frame.setIconSize(_api.QSize(18, 18))
        self._relax_width(self.btn_crop_frame)
        self.btn_crop_frame.setCheckable(True)
        self.btn_crop_frame.setToolTip("Кадрировать видео: выделите область на видео — "
                                       "при «Экспорт» сохранится только она "
                                       "(требует перекодировки)")
        self.btn_crop_frame.toggled.connect(self._toggle_frame_crop)
        self.btn_crop_frame.setEnabled(False)
        # «Эффект проявления»: видео стартует спрятанным (крупные блоки или
        # другой эффект кадров генератора паков) и постепенно проясняется (для
        # угадайки). Параметры задаются в диалоге, эффект применяется при
        # «Экспорт» (требует перекодировки, как и кадрирование).
        self._pixelize_active = False
        self._pixelize_effect = "pixelize"
        self._pixelize_steps = 6
        self._pixelize_block = 64
        # «+ Файлы» диалога эффекта: ещё картинки, из каждой — своё видео.
        self._still_batch = []
        self.btn_pixelize = _api.make_icon_btn("")
        self.btn_pixelize.setIcon(_api.get_icon('fa5s.th'))
        self.btn_pixelize.setIconSize(_api.QSize(18, 18))
        self._relax_width(self.btn_pixelize)
        self.btn_pixelize.setCheckable(True)
        self.btn_pixelize.setToolTip("Эффект проявления: видео начнётся крупными "
                                     "«пикселями» или другим эффектом кадров из "
                                     "генератора паков и постепенно станет чётким "
                                     "(для угадайки). Применяется при «Экспорт» "
                                     "(перекодировка)")
        self.btn_pixelize.toggled.connect(self._toggle_pixelize)
        self.btn_pixelize.setEnabled(False)
        # ВИДИМОЕ состояние «включено»: make_icon_btn не стилизует :checked, и
        # армированная пикселизация выглядела как обычная кнопка (пользователь не
        # видел, что эффект активен). Подсвечиваем активную кнопку акцентом.
        self.btn_pixelize.setStyleSheet(self.btn_pixelize.styleSheet() + f"""
            QPushButton:checked {{
                background: {_api.C['accent']}; color: #11111b;
                border: 1px solid transparent;
            }}
            QPushButton:checked:hover {{ background: {_api.C['accent2']}; }}
        """)
        self.btn_save_frame = _api.make_icon_btn("")
        self.btn_save_frame.setIcon(_api.get_icon('fa5s.save'))
        self.btn_save_frame.setIconSize(_api.QSize(20, 20))
        self._relax_width(self.btn_save_frame)
        self.btn_save_frame.setToolTip("Сохранить текущий кадр в PNG (в папку сохранения)")
        self.btn_save_frame.clicked.connect(self.save_frame)
        self.btn_save_frame.setEnabled(False)   # активна только при загруженном видео
        # «Удалить объект» — покадровое удаление водяного знака/эмодзи с видео тем же
        # движком LaMa, что и в фоторедакторе (см. remove_object_from_video).
        self.btn_remove_object = _api.make_icon_btn("")
        self.btn_remove_object.setIcon(_api.get_icon('fa5s.magic'))
        self.btn_remove_object.setIconSize(_api.QSize(18, 18))
        self._relax_width(self.btn_remove_object)
        self.btn_remove_object.setToolTip(
            "Удалить объект с видео (водяной знак, эмодзи, логотип): закрасьте его "
            "кистью на кадре — нейросеть LaMa уберёт его со всех кадров")
        self.btn_remove_object.clicked.connect(self.remove_object_from_video)
        self.btn_remove_object.setEnabled(False)
        # «Создать субтитры» — реплики (текст+тайминг) и позиция на экране задаются
        # в отдельном окне (SubtitleCreatorDialog), результат — новая .ass-дорожка.
        self.btn_create_subs = _api.make_icon_btn("")
        self.btn_create_subs.setIcon(_api.get_icon('fa5s.closed-captioning'))
        self.btn_create_subs.setIconSize(_api.QSize(18, 18))
        self._relax_width(self.btn_create_subs)
        self.btn_create_subs.setToolTip(
            "Создать субтитры: текст, тайминг и позиция на экране "
            "задаются в отдельном окне. Если сейчас выбрана дорожка "
            "субтитров — открывает её же на редактирование")
        self.btn_create_subs.clicked.connect(self.create_subtitles)
        self.btn_create_subs.setEnabled(False)
        # «Привязать к объекту» — отслеживание выбранной области (DyHiT/HiT, ONNX;
        # запасной трекер — CSRT из OpenCV) и накладка (текст/картинка), едущая
        # вместе с объектом. См. track_object_overlay.
        self.btn_track_object = _api.make_icon_btn("")
        self.btn_track_object.setIcon(_api.get_icon('fa5s.crosshairs'))
        self.btn_track_object.setIconSize(_api.QSize(18, 18))
        self._relax_width(self.btn_track_object)
        self.btn_track_object.setToolTip(
            "Привязать к объекту: обведите движущийся объект (руку, лицо, "
            "машину) — нейросеть проследит за ним, и выбранный текст или "
            "картинка поедут вместе с ним. Накладка сразу видна в плеере; "
            "в файл её вшивает «Экспорт», повторное нажатие — убирает")
        self.btn_track_object.clicked.connect(self.track_object_overlay)
        self.btn_track_object.setEnabled(False)
        # «Наложить картинку» — неподвижный логотип/водяной знак/рамка поверх
        # видео: картинка появляется прямо в плеере, её двигают/тянут/крутят
        # мышью, кадрируют отдельным окном, а «Экспорт» вшивает её в файл
        # (overlay=…, требует перекодировки — как кадрирование).
        self.btn_image_overlay = _api.make_icon_btn("")
        self.btn_image_overlay.setIcon(_api.get_icon('fa5s.image'))
        self.btn_image_overlay.setIconSize(_api.QSize(18, 18))
        self._relax_width(self.btn_image_overlay)
        self.btn_image_overlay.setToolTip(
            "Наложить картинку: выберите файл — он ляжет слоем поверх видео. "
            "Перетаскивайте мышью, тяните за уголки, крутите за «антенну» "
            "сверху (Shift — шаг 15°), Ctrl+стрелки — точная сдвижка, "
            "Delete — убрать слой; обрезать саму картинку и задать "
            "прозрачность — в списке слоёв справа. "
            "Вшивается при «Экспорт» (перекодировка)")
        self.btn_image_overlay.clicked.connect(self.add_image_overlay)
        self.btn_image_overlay.setEnabled(False)
        self._build_more_actions()

        # Две колонки по 4 квадратные кнопки (место под 8 штук) — левая и правая,
        # сразу под «Вшить субтитры» (раньше их прижимало к низу панели, и между
        # галочкой и значками зияла пустота). Дополнительные действия собраны в
        # нижней кнопке с тремя точками.
        self._montage_side_btns = [self.btn_crop_frame, self.btn_pixelize,
                                   self.btn_save_frame, self.btn_remove_object,
                                   self.btn_create_subs, self.btn_track_object,
                                   self.btn_image_overlay, self.btn_more_actions]
        col_l = _api.QVBoxLayout(); col_l.setContentsMargins(0, 0, 0, 0)
        col_l.setSpacing(self._MSIDE_GAP)
        for _b in (self.btn_crop_frame, self.btn_pixelize,
                   self.btn_save_frame, self.btn_remove_object):
            col_l.addWidget(_b)
        col_l.addStretch(1)
        col_r = _api.QVBoxLayout(); col_r.setContentsMargins(0, 0, 0, 0)
        col_r.setSpacing(self._MSIDE_GAP)
        for _b in (self.btn_create_subs, self.btn_track_object,
                   self.btn_image_overlay, self.btn_more_actions):
            col_r.addWidget(_b)
        col_r.addStretch(1)
        btn_col = _api.QHBoxLayout(); btn_col.setContentsMargins(0, 0, 0, 0)
        btn_col.setSpacing(self._MSIDE_GAP)
        btn_col.addLayout(col_l)
        btn_col.addLayout(col_r)
        btn_col.addStretch(1)   # не растягивать колонки шире квадратных кнопок

        # Правая колонка — шкала уровня звука высотой с колонку кнопок (без
        # подписи). Во всю высоту она больше не тянется: общая панель длиннее
        # окна, и шкала уходила бы под прокрутку.
        vu_col = _api.QVBoxLayout(); vu_col.setContentsMargins(0, 0, 0, 0); vu_col.setSpacing(0)
        self.audio_meter = _api.AudioMeter()
        self.audio_meter.setFixedWidth(54)
        self.audio_meter.setFixedHeight(4 * 40 + 3 * self._MSIDE_GAP)
        meter_row = _api.QHBoxLayout(); meter_row.setContentsMargins(0, 0, 0, 0)
        meter_row.addStretch(1)
        meter_row.addWidget(self.audio_meter)
        meter_row.addStretch(1)
        vu_col.addLayout(meter_row, 1)
        # Высота шкалы == высоте колонки кнопок → по её ресайзу пересчитываем кнопки.
        self.audio_meter.installEventFilter(self)

        bottom_row = _api.QHBoxLayout(); bottom_row.setContentsMargins(0, 0, 0, 0)
        bottom_row.setSpacing(10)
        bottom_row.addLayout(btn_col, 1)
        bottom_row.addLayout(vu_col, 0)
        side_l.addLayout(bottom_row, 0)
        side_l.addStretch(1)

        # Колесо мыши над выпадающими списками колонки экспорта прокручивает
        # панель, а не меняет значение поля. Иначе при включённой в Настройках
        # опции «колесо меняет значения» скролл «застревал» на блоке режима
        # обрезки — комбобокс съедал событие колеса.
        for _w in sb_content.findChildren(_api.QComboBox):
            self._install_wheel_scroll(_w)

        video_row.addWidget(side, 0)
        center.addLayout(video_row, stretch=1)

        return center

    def _build_player_bar(self, center):
        """Одна строка под видео: транспорт, время проекта, правка у плейхеда,
        громкость. Шкала у вкладки ОДНА — таймлайн проекта под всем остальным:
        отдельные полоса воспроизведения и волна источника убраны (они
        повторяли таймлайн и съедали высоту видео)."""
        player_bar = _api.QFrame()
        player_bar.setObjectName("PlayerBar")
        player_bar.setStyleSheet(f"#PlayerBar {{ background: {_api.C['surface']}; border-top: 1px solid {_api.C['border']}; }}")
        pb_layout = _api.QVBoxLayout(player_bar)
        pb_layout.setContentsMargins(10, 5, 10, 5)
        pb_layout.setSpacing(0)

        # Скрытые держатели прежних элементов: на них завязан остальной код
        # (полноэкранный режим, превью кадров, IN/OUT источника при обрезке).
        # Родитель — скрытый виджет: setVisible(True) где-то в глубине кода не
        # превратит их в отдельные окна.
        hidden = _api.QWidget(player_bar)
        hidden.hide()
        self._hidden_holder = hidden
        hid_l = _api.QHBoxLayout(hidden)
        self.slider = _api.SeekSlider(_api.Qt.Orientation.Horizontal)
        self.slider.setRange(0, 1000)
        self.slider.sliderMoved.connect(self.on_slider_moved)
        self.slider.setStyleSheet(self._slider_style(_api.C["playhead"]))
        # Превью кадров при наведении на полосу полноэкранного режима — по
        # шкале проекта, как сама полоса (EditTabFullscreenMixin).
        self.seek_preview = _api.SeekPreview(self._fs_span, self._fs_preview_locate)
        self.slider.attach_preview(self.seek_preview)
        self.in_time_edit = _api.QLineEdit("00:00:00.000")
        self.in_time_edit.returnPressed.connect(self.set_in_point)
        self.in_frame_spin = _api.QSpinBox(); self.in_frame_spin.setMaximum(100000000)
        self.in_frame_spin.valueChanged.connect(self.on_in_frame_changed)
        self.out_time_edit = _api.QLineEdit("00:00:05.000")
        self.out_time_edit.returnPressed.connect(self.set_out_point)
        self.out_frame_spin = _api.QSpinBox(); self.out_frame_spin.setMaximum(100000000)
        self.out_frame_spin.valueChanged.connect(self.on_out_frame_changed)
        self.lbl_seg_dur = _api.TimecodeLabel("00:00:00.000")
        for _w in (self.slider, self.in_time_edit, self.in_frame_spin,
                   self.out_time_edit, self.out_frame_spin, self.lbl_seg_dur):
            hid_l.addWidget(_w)

        row = _api.QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(5)

        def _tbtn(icon, tip, slot, width=36, accent=False, std=None):
            b = _api.make_icon_btn("", icon_std=std, icon=icon, accent=accent)
            if icon:
                big = icon.startswith('mdi6.')      # у mdi-значков больше поля
                b.setIconSize(_api.QSize(21, 21) if big else _api.QSize(17, 17))
            b.setFixedWidth(width)
            b.setToolTip(tip)
            # NoFocus: клик не уводит фокус с вкладки — Пробел, Ctrl+Z и стрелки
            # остаются у монтажа, а не жмут кнопку повторно.
            b.setFocusPolicy(_api.Qt.FocusPolicy.NoFocus)
            b.clicked.connect(slot)
            row.addWidget(b)
            return b

        def _sep():
            line = _api.QFrame()
            line.setFixedSize(1, 22)
            line.setStyleSheet(f"background: {_api.C['border2']};")
            row.addSpacing(3)
            row.addWidget(line)
            row.addSpacing(3)

        SP = _api.QStyle.StandardPixmap
        self.btn_stop = _tbtn(None, "Стоп — в начало", self.stop_playback, std=SP.SP_MediaStop)
        self.btn_step_back = _tbtn(None, "Кадр назад (← / A)",
                                   _api.partial(self.step_frame_scrub, -1), std=SP.SP_MediaSeekBackward)
        self.btn_play = _tbtn(None, "Воспроизвести / пауза (Пробел)", self.toggle_play,
                              width=44, accent=True, std=SP.SP_MediaPlay)
        self.btn_step_fwd = _tbtn(None, "Кадр вперёд (→ / D)",
                                  _api.partial(self.step_frame_scrub, 1), std=SP.SP_MediaSeekForward)
        self.btn_jump_end = _tbtn(None, "В конец", self.jump_to_end, std=SP.SP_MediaSkipForward)

        row.addSpacing(4)
        time_frame = _api.QFrame()
        time_frame.setStyleSheet(f"""
            background: {_api.C['bg']};
            border: 1px solid {_api.C['border']};
            border-radius: 6px;
        """)
        time_fl = _api.QHBoxLayout(time_frame)
        time_fl.setContentsMargins(7, 3, 7, 3)
        time_fl.setSpacing(3)
        _mono = _api.QFont("Courier New" if _api.os.name == 'nt' else "Courier")
        _mono.setBold(True); _mono.setPointSize(10)
        self.lbl_current_time = _api.TimecodeLabel("00:00:00.000")
        self.lbl_current_time.setFont(_mono)
        self.lbl_current_time.setStyleSheet(f"color: {_api.C['green2']}; background: transparent; border: none;")
        sep_time = _api.QLabel("/")
        sep_time.setStyleSheet(f"color: {_api.C['text3']}; background: transparent; border: none;")
        self.lbl_total_time = _api.QLabel("00:00:00.000")
        self.lbl_total_time.setFont(_mono)
        self.lbl_total_time.setStyleSheet(f"color: {_api.C['text3']}; background: transparent; border: none;")
        self.lbl_total_time.setToolTip("Длина проекта")
        time_fl.addWidget(self.lbl_current_time)
        time_fl.addWidget(sep_time)
        time_fl.addWidget(self.lbl_total_time)
        row.addWidget(time_frame)

        # ── Правка у плейхеда — то же, что в Filmora над таймлайном ──────────
        _sep()
        _ss = getattr(self, "trim_start_seq", "Shift+C")
        _es = getattr(self, "trim_end_seq", "Shift+V")
        self.btn_proj_split = _tbtn('fa5s.cut', "Разрезать клип у плейхеда (Ctrl+B)",
                                    lambda: self.project_split())
        self.btn_trim_start = _tbtn('mdi6.format-horizontal-align-left',
                                    f"Обрезать начало клипа до плейхеда ({_ss})",
                                    self.trim_start_to_playhead)
        self.btn_trim_end = _tbtn('mdi6.format-horizontal-align-right',
                                  f"Обрезать конец клипа до плейхеда ({_es})",
                                  self.trim_end_to_playhead)
        self.btn_proj_delete = _tbtn('fa5s.trash-alt', "Удалить выбранный клип (Delete)",
                                     lambda: self.project_delete())
        _sep()
        self.btn_proj_undo = _tbtn('fa5s.undo', "Отменить (Ctrl+Z)", self.undo)
        self.btn_proj_redo = _tbtn('fa5s.redo', "Повторить (Ctrl+Y)", self.redo)
        _sep()
        self.btn_proj_add = _tbtn('fa5s.plus', "Добавить файл в конец проекта\n"
                                  "(или перетащите файл на таймлайн)", self.project_add_file)
        self.btn_proj_shape = _tbtn('fa5s.shapes',
                                    "Добавить фигуру (плашку над видео с надписью, "
                                    "квадрат, круг…)", lambda: None)
        shape_menu = _api.QMenu(self.btn_proj_shape)
        shape_menu.addAction("Плашка над видео с надписью…",
                             lambda: self.project_add_shape("rect", "above"))
        shape_menu.addSeparator()
        shape_menu.addAction("Прямоугольник…", lambda: self.project_add_shape("rect", "top"))
        shape_menu.addAction("Скруглённый прямоугольник…",
                             lambda: self.project_add_shape("rounded", "center"))
        shape_menu.addAction("Квадрат…", lambda: self.project_add_shape("square", "center"))
        shape_menu.addAction("Круг…", lambda: self.project_add_shape("circle", "center"))
        shape_menu.addAction("Эллипс…", lambda: self.project_add_shape("ellipse", "center"))
        self.btn_proj_shape.setMenu(shape_menu)
        self.btn_proj_shape.setStyleSheet(self.btn_proj_shape.styleSheet()
                                          + "QPushButton::menu-indicator { width: 0; }")
        self.btn_proj_fit = _tbtn('fa5s.expand-arrows-alt', "Весь проект в окне",
                                  lambda: self.project_timeline.zoom_to_fit())
        # Эффекты и текст проекта просмотр показывает всегда (project_fx).
        self.btn_proj_more = _tbtn('fa5s.ellipsis-h', "Ещё", lambda: None)
        more = _api.QMenu(self.btn_proj_more)
        more.addAction("Добавить файл в проект…", self.project_add_file)
        more.addAction("Добавить фигуру…", lambda: self.project_add_shape("rect", "above"))
        more.addAction("Добавить текст у плейхеда…", self.project_text_add)
        more.addSeparator()
        more.addAction("Открыть проект…", self.project_open_dialog)
        more.addAction("Сохранить проект как…", self.project_save_as)
        more.addAction("Настройки проекта…", self.project_settings_dialog)
        more.addAction("Свойства выделенного клипа…", lambda: self.project_clip_props())
        ai_menu = more.addMenu("Проекты нейросети")
        ai_menu.setToolTipsVisible(True)
        ai_menu.aboutToShow.connect(lambda m=ai_menu: self._aiproj_fill_menu(m))
        more.addSeparator()
        more.addAction("Добавить видеодорожку", lambda: self._project_action('add_track:video', ''))
        more.addAction("Добавить аудиодорожку", lambda: self._project_action('add_track:audio', ''))
        more.addSeparator()
        more.addAction("Очистить проект…", self.project_clear)
        self.btn_proj_more.setMenu(more)
        self.btn_proj_more.setStyleSheet(self.btn_proj_more.styleSheet()
                                         + "QPushButton::menu-indicator { width: 0; }")

        row.addStretch(1)

        # «Только звук» — снимает видеодорожку с ПЛЕЕРА. На тяжёлых исходниках
        # (AV1/HEVC 1080p60, ЦП-декод) отрисовка кадров съедает главный поток и
        # монтаж начинает лагать, а картинка нужна не всегда: половину работы
        # режут по волне и на слух. На РЕЗУЛЬТАТ обрезки это не влияет.
        self.btn_audio_only = _api.make_icon_btn("")
        self.btn_audio_only.setIcon(_api.get_icon('fa5s.headphones'))
        self.btn_audio_only.setIconSize(_api.QSize(17, 17))
        self.btn_audio_only.setFixedWidth(36)
        self.btn_audio_only.setCheckable(True)
        self.btn_audio_only.setFocusPolicy(_api.Qt.FocusPolicy.NoFocus)
        self.btn_audio_only.setToolTip(
            "Только звук: отключить видео в плеере, чтобы не лагало.\n"
            "На обрезку и экспорт не влияет — там видео остаётся.")
        self.btn_audio_only.setStyleSheet(self.btn_audio_only.styleSheet() + f"""
            QPushButton:checked {{
                background: {_api.C['accent']}; color: #11111b;
                border: 1px solid transparent;
            }}
            QPushButton:checked:hover {{ background: {_api.C['accent2']}; }}
        """)
        self.btn_audio_only.toggled.connect(self._toggle_audio_only)
        self.btn_audio_only.setEnabled(False)   # активна только при видео
        row.addWidget(self.btn_audio_only)

        row.addSpacing(4)
        self.vol_lbl = _api.VolumeLabel(lambda: getattr(self, "vol_slider", None))
        self.vol_lbl.setStyleSheet(f"color: {_api.C['text2']}; font-size: 14px;")
        # Клик по динамику — mute/unmute с возвратом прежнего уровня.
        self.vol_lbl.clicked.connect(self.toggle_mute)
        row.addWidget(self.vol_lbl)
        self.vol_slider = _api.VolumeSlider(_api.Qt.Orientation.Horizontal)
        self.vol_slider.setRange(0, 100)
        self.vol_slider.setValue(100)
        self.vol_slider.setFixedWidth(84)
        # Вид — как у ползунка полноэкранного режима.
        self.vol_slider.setStyleSheet(_api.VolumeSlider.bar_style())
        self.vol_slider.valueChanged.connect(self._on_volume_changed)
        row.addWidget(self.vol_slider)

        row.addSpacing(4)
        self.btn_fullscreen = _api.make_icon_btn("", accent=True)
        # Стартует без видео → disabled и приглушённая иконка (станет белой при
        # загрузке видео в _update_media_buttons).
        self.btn_fullscreen.setIcon(_api._fullscreen_icon(expand=True, color=_api.C['text3']))
        self.btn_fullscreen.setIconSize(_api.QSize(18, 18))
        self.btn_fullscreen.setFixedWidth(40)
        self.btn_fullscreen.setToolTip("Полноэкранный режим (F / двойной клик по видео)")
        self.btn_fullscreen.clicked.connect(self.toggle_fullscreen)
        self.btn_fullscreen.setEnabled(False)   # активна только при загруженном видео
        row.addWidget(self.btn_fullscreen)

        # «Экспорт» — в конце строки плеера, под правой колонкой панели.
        row.addSpacing(10)
        self.btn_cut.setFixedHeight(max(32, self.btn_fullscreen.sizeHint().height()))
        # Большой коэффициент: свободное место сперва дотягивает кнопку до
        # полной подписи (максимум ширины), остаток уходит распорке.
        row.addWidget(self.btn_cut, 1000)
        # «В очередь» — видна, пока идёт экспорт (кнопка «Экспорт» тогда —
        # «Отмена»): готовит экспорт того, что открыто сейчас, и ставит его за
        # текущим. Стрелка — список ждущих: снять один или очистить всё
        # (см. _sync_export_queue_ui).
        from PyQt6.QtWidgets import QToolButton
        self.btn_export_queue = QToolButton()
        self.btn_export_queue.setText("В очередь")
        self.btn_export_queue.setIcon(_api.get_icon('fa5s.plus'))
        self.btn_export_queue.setIconSize(_api.QSize(14, 14))
        self.btn_export_queue.setToolButtonStyle(
            _api.Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.btn_export_queue.setPopupMode(
            QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.btn_export_queue.setMenu(_api.QMenu(self.btn_export_queue))
        self.btn_export_queue.setFocusPolicy(_api.Qt.FocusPolicy.NoFocus)
        self.btn_export_queue.setFixedHeight(self.btn_cut.maximumHeight())
        self.btn_export_queue.setToolTip(
            "Добавить в очередь экспорта то, что открыто сейчас (файл, отрезок "
            "или проект, с текущими настройками). Начнётся, когда закончится "
            "текущий экспорт.\nСтрелка справа — что ждёт в очереди: снять или "
            "очистить очередь.")
        self.btn_export_queue.clicked.connect(self._enqueue_export)
        self.btn_export_queue.setVisible(False)
        row.addWidget(self.btn_export_queue)
        self.btn_export_settings.setFixedHeight(self.btn_cut.maximumHeight())
        row.addWidget(self.btn_export_settings)
        self._refresh_export_btn()

        pb_layout.addLayout(row)
        center.addWidget(player_bar)

        # Состояние полноэкранного режима (окно создаётся по запросу).
        self._fs_window = None

    def _build_timeline_panel(self, center, root):
        """Финальная сборка вкладки: таймлайн проекта во всю ширину внизу.

        Волна источника (WaveformWidget) больше не показывается — шкала одна,
        а звук виден прямо на клипах. Объект волны остаётся СКРЫТЫМ: он строит
        волну файла (её рисуют клипы) и держит IN/OUT источника, на которых
        стоит обрезка одного куска (Smart Cut, кадрирование, субтитры)."""
        hid_l = self._hidden_holder.layout()
        self.wave_scroll = _api.QScrollBar(_api.Qt.Orientation.Horizontal)
        self.wave_scroll.setObjectName("WaveScroll")
        self.wave_scroll.setRange(0, 0)
        self.wave_scroll.valueChanged.connect(self.on_wave_scroll)
        self.wave_scroll.setStyleSheet(f"""
            QScrollBar:horizontal {{
                background: {_api.C['surface2']};
                height: 10px;
                border-radius: 5px;
                margin: 0;
            }}
            QScrollBar::handle:horizontal {{
                background: {_api.C['border2']};
                border-radius: 4px;
                min-width: 28px;
            }}
            QScrollBar::handle:horizontal:hover {{ background: {_api.C['accent']}; }}
            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
            QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: transparent; }}
        """)
        hid_l.addWidget(self.wave_scroll)
        self.waveform = _api.WaveformWidget()
        self.waveform.seekRequested.connect(self.on_wave_seek)
        self.waveform.playSeekRequested.connect(self.on_wave_playseek)
        # ВНИМАНИЕ: inSetRequested/outSetRequested НЕ подключаем — selectionChanged
        # уже синхронизирует state/поля/кадры (иначе двойной вызов, баг #10).
        self.waveform.selectionChanged.connect(self.on_wave_selection_changed)
        self.waveform.viewChanged.connect(self.on_wave_view_changed)
        self.waveform.interactionStarted.connect(self.push_undo)
        hid_l.addWidget(self.waveform)
        # pan_slider — скрытый объект без родителя (update_pan_slider_values).
        self.pan_slider = _api.QSlider(_api.Qt.Orientation.Horizontal)
        self.pan_slider.setRange(0, 1000)
        self.pan_slider.setEnabled(False)
        self.pan_slider.sliderMoved.connect(self.on_pan_moved)

        root.addLayout(center, stretch=1)
        # Таймлайн проекта (как в Filmora) — во всю ширину под всем остальным.
        self._outer_layout.addWidget(self._build_project_panel(), 0)

    # ── Style helpers ──────────────────────────────────────────────────────
    def _slider_style(self, color, compact=False):
        h = "4px" if compact else "5px"
        return f"""
            QSlider::groove:horizontal {{
                background: {_api.C['surface3']};
                border-radius: 3px;
                height: {h};
            }}
            QSlider::handle:horizontal {{
                background: {color};
                border: 2px solid {_api.C['bg']};
                width: 13px; height: 13px;
                margin: -4px 0;
                border-radius: 7px;
            }}
            QSlider::sub-page:horizontal {{
                background: {color};
                border-radius: 3px;
            }}
        """

    def apply_theme(self):
        # Тёмная тема редактора применяется к этому виджету и его потомкам,
        # переопределяя общий стиль приложения только в пределах вкладки.
        self.setStyleSheet(f"""
            QWidget {{
                background: {_api.C['bg']};
                color: {_api.C['text']};
                font-family: 'Segoe UI', 'SF Pro Display', 'Helvetica Neue', Arial, sans-serif;
                font-size: 13px;
            }}
            QToolTip {{
                background: {_api.C['surface3']};
                color: {_api.C['text']};
                border: 1px solid {_api.C['border2']};
                border-radius: 4px;
                padding: 4px 8px;
                font-size: 12px;
            }}
            QLabel {{ background: transparent; }}
            QMessageBox {{ background: {_api.C['surface']}; }}
            QFileDialog {{ background: {_api.C['surface']}; }}
        """)

    def _install_wheel_scroll(self, widget):
        """Заставляет виджет (комбобокс и т.п.) НЕ менять значение на колесо
        мыши, а прокручивать ближайшую QScrollArea-родителя — так колесо над
        полем прокручивает панель, как и над пустым местом."""
        def handler(event, _w=widget):
            sa = _w.parent()
            while sa is not None and not isinstance(sa, _api.QScrollArea):
                sa = sa.parent()
            if isinstance(sa, _api.QScrollArea):
                _api.QApplication.sendEvent(sa.viewport(), event)
            else:
                event.ignore()
        widget.wheelEvent = handler

    @staticmethod
    def _fmt_mmss(sec):
        sec = int(max(0, sec))
        return f"{sec // 60:d}:{sec % 60:02d}"

    def _report_progress(self, pct, text=""):
        """Прогресс вкладки → общий прогрессбар окна (main.pbar). В standalone-
        режиме (без главного окна) обновляет собственный скрытый прогрессбар.
        pct < 0 → неопределённый («busy») режим — полоса пульсирует."""
        busy = (pct is not None and pct < 0)
        if not busy:
            pct = int(max(0, min(100, pct)))
        try:
            if self.main is not None and hasattr(self.main, 'update_global_progress'):
                if not busy and pct <= 0 and hasattr(self.main, 'clear_global_result'):
                    self.main.clear_global_result()
                self.main.update_global_progress(
                    -1 if busy else pct,
                    text or ("Монтаж" if busy or 0 < pct < 100 else
                             ("Готово" if pct >= 100 else "Ожидание")))
                return
        except Exception:
            pass
        try:
            if busy:
                self.progress.setRange(0, 0)
            else:
                if self.progress.maximum() == 0:
                    self.progress.setRange(0, 100)
                self.progress.setValue(pct)
        except Exception:
            pass

    # ── Видеовыход и метод субтитров ─────────────────────────────────────────
    def _read_subs_in_frame_pref(self):
        """Метод субтитров теперь зафиксирован значением по умолчанию (рендер
        прямо в кадр, как в VLC) — настройка убрана из UI по просьбе пользователя."""
        return True

    def _build_video_output(self):
        """Создаёт виджет видео под текущий метод субтитров и подключает плеер.
        frame-режим: VideoCanvas (рисуем кадр сами + субтитры в кадр).
        overlay-режим: QVideoWidget (нативная поверхность) + окно-оверлей."""
        if self._subs_in_frame:
            self.video_widget = _api.VideoCanvas()
            try:
                self.player.setVideoSink(self.video_widget.videoSink())
            except Exception:
                pass
        else:
            self.video_widget = _api.QVideoWidget()
            try:
                self.video_widget.setAspectRatioMode(_api.Qt.AspectRatioMode.KeepAspectRatio)
            except Exception:
                pass
            self.player.setVideoOutput(self.video_widget)
        self.video_widget.setStyleSheet(f"background: {_api.C['bg']};")
        # Анти-overshoot: VideoCanvas сам ловит кадр за OUT по PTS → просит паузу.
        if isinstance(self.video_widget, _api.VideoCanvas):
            self.video_widget.boundaryReached.connect(self._on_play_boundary)
            # Кадрирование завершено кнопкой на холсте — снимаем чек с «Кадрировать».
            self.video_widget.cropApplied.connect(
            lambda: self._on_crop_applied(self.video_widget))
            self.video_widget.cropCancelled.connect(self._on_crop_cancelled)
            self.video_widget.overlaysChanged.connect(self._on_overlays_changed)
            self.video_widget.overlaySelected.connect(self._on_overlay_picked)
            self._frame_connect(self.video_widget)
            # Формат кадров плеера — точным кадрам предекодера (HDR).
            self.video_widget.playerFrameFormat.connect(self._on_player_frame_format)
        try:
            self.video_widget.setAcceptDrops(True)
            self.video_widget.installEventFilter(self)
        except Exception:
            pass
        # Кадр выводит сцена Qt Quick (GPU). Если она не поднялась (нет модулей
        # в сборке, не создался графический контекст), холст молча переходит на
        # ЦП-отрисовку — она в разы дороже, и об этом надо знать, а не гадать,
        # почему «Монтаж вдруг лагает».
        if (isinstance(self.video_widget, _api.VideoCanvas)
                and getattr(self.video_widget, "_quick", None) is None):
            try:
                if self.main is not None and hasattr(self.main, "log"):
                    self.main.log("Монтаж: сцена Qt Quick не поднялась — кадры "
                                  "рисуются на ЦП (заметно медленнее)")
            except Exception:
                pass

    def _prepare_sub_display(self):
        """Готовит цель для показа субтитров: окно-оверлей (overlay-режим) либо
        ничего (frame-режим — рисует сам холст)."""
        if self._subs_in_frame:
            return
        self._ensure_overlay()
        self._position_overlay()

    def _hide_sub_display(self):
        """Сбрасывает показанные субтитры в текущей цели."""
        if self._subs_in_frame:
            vw = self.video_widget
            if isinstance(vw, _api.VideoCanvas):
                vw.clear_subtitle()
        else:
            ov = self.sub_overlay
            if ov is not None:
                ov.clear_subtitle(); ov.hide()

    def _adjust_video_height(self):
        """Подгоняет окно видео ровно под аспект кадра (без чёрных полей внутри
        QVideoWidget), вписывая его в доступную область. «Максимум 16:9»: если
        кадр шире 16:9, бокс не растягивается выше этого соотношения по высоте."""
        # В полноэкранном режиме видео живёт в отдельном окне — не навязываем ему
        # фиксированный размер контейнера вкладки.
        if getattr(self, "_fs_window", None) is not None:
            return
        try:
            cont = getattr(self, "video_container", None)
            cw = cont.width() if cont is not None else self.video_widget.width()
            ch = cont.height() if cont is not None else int(self.height() * 0.55)
            if cw <= 0:
                cw = max(320, int(self.width() * 0.55))
            if ch <= 0:
                ch = max(180, int(self.height() * 0.55))
            # Кадр не должен занимать слишком много по высоте на больших окнах.
            ch = min(ch, int(self.height() * 0.62)) or ch
            aspect = self.video_aspect if (self.video_aspect and self.video_aspect > 0) else (16.0 / 9.0)
            # «Не более 16:9»: ограничиваем минимальный аспект (для очень узких
            # вертикалок бокс не становится чрезмерно высоким — режется по ch).
            fit_w = cw
            fit_h = int(round(fit_w / aspect))
            if fit_h > ch:
                fit_h = ch
                fit_w = int(round(fit_h * aspect))
            # Нижние пределы — не больше самого контейнера: холст крупнее
            # контейнера перекрыл бы соседние кнопки.
            fit_w = min(max(80, fit_w), cw)
            fit_h = min(max(60, fit_h), ch)
            self.video_widget.setMinimumSize(fit_w, fit_h)
            self.video_widget.setMaximumSize(fit_w, fit_h)
            # Оверлей субтитров подгоняем под экранную область видео.
            self._position_overlay()
        except Exception:
            pass

    # ── Resize ────────────────────────────────────────────────────────────
    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if self._ready:
            self._adjust_video_height()

    def showEvent(self, ev):
        super().showEvent(ev)
        # Пересчитать размер холста ДО отрисовки — иначе виджет мигает старым
        # размером и лишь на resizeEvent долетает до нужного (визуальный сдвиг).
        if self._ready:
            self._adjust_video_height()
        # Вкладку показали (вернулись на «Монтаж») — вернуть оверлей субтитров.
        _api.QTimer.singleShot(0, self._position_overlay)
        # QTabWidget помнит, какой дочерний виджет был в фокусе на этой странице
        # в прошлый раз (например, кнопка «Открыть» или комбобокс «Режим
        # обрезки») и возвращает фокус ЕМУ при переключении на вкладку. Из-за
        # этого мгновенный Space сразу после переключения на «Монтаж» не играл
        # видео (шорткат Space зарегистрирован на self), а активировал
        # сфокусированный виджет — жал кнопку/раскрывал комбобокс. Перехватываем
        # фокус на себя при каждом показе вкладки, чтобы Space гарантированно
        # доставался toggle_play, а не случайному виджету боковой панели.
        if self._ready:
            _api.QTimer.singleShot(0, self.setFocus)
            # Первый показ — плейхед, вид таймлайна и кадр прошлого запуска.
            self._session_schedule_restore()

    def hideEvent(self, ev):
        super().hideEvent(ev)
        # Ушли с вкладки — прячем оверлей-окно, чтобы оно не висело поверх других.
        ov = getattr(self, "sub_overlay", None)
        if ov is not None:
            ov.hide()

    def _adjust_video_aspect_once(self):
        self._adjust_video_height()

    # ── Drag & Drop ───────────────────────────────────────────────────────
    def enable_global_drag_drop(self):
        for w in self.findChildren(_api.QWidget):
            try:
                w.setAcceptDrops(True)
                w.installEventFilter(self)
            except Exception:
                pass
        self.installEventFilter(self)

    # ── Папка экспорта ──────────────────────────────────────────────────────
    def _choose_export_dir(self):
        start = self.export_dir or (str(self.actual_source_file.parent)
                                    if self.actual_source_file else "")
        d = _api.QFileDialog.getExistingDirectory(self, "Папка для сохранения обрезки", start)
        if d:
            self.export_dir = d
            self._update_export_dir_label()
            self.save_settings()

    def _reset_export_dir(self):
        self.export_dir = ""
        self._update_export_dir_label()
        self.save_settings()

    def _update_export_dir_label(self):
        lbl = getattr(self, "lbl_export_dir", None)
        if lbl is None:
            return
        if self.export_dir and _api.os.path.isdir(self.export_dir):
            # Полный путь — в подсказке.
            lbl.set_full_text(self.export_dir)
            lbl.setToolTip(self.export_dir)
        else:
            lbl.clear_full_text("Рядом с исходником")
            lbl.setToolTip("Файл сохраняется в папке исходника")

# -*- coding: utf-8 -*-
# SI-HYX — Copyright (C) 2026 GoldensFire; GNU GPL v3 or later.
# See LICENSE and the public module for attribution and API.
"""EditTab. Public namespace: edit_tab."""
import edit_tab as _api
from sip_notify import prime_disconnect_notify
from si_hyx_parts.edit_tab.layout import EditTabLayoutMixin
from si_hyx_parts.edit_tab.tracks import EditTabTracksMixin
from si_hyx_parts.edit_tab.playback import EditTabPlaybackMixin
from si_hyx_parts.edit_tab.fullscreen import EditTabFullscreenMixin
from si_hyx_parts.edit_tab.timeline import EditTabTimelineMixin
from si_hyx_parts.edit_tab.effects import EditTabEffectsMixin
from si_hyx_parts.edit_tab.export import EditTabExportMixin
from si_hyx_parts.edit_tab.entrance_actions import EditTabEntranceMixin
from si_hyx_parts.edit_tab.project import EditTabProjectMixin
from si_hyx_parts.edit_tab.project_link import EditTabProjectLinkMixin
from si_hyx_parts.edit_tab.project_texts import EditTabProjectTextsMixin
from si_hyx_parts.edit_tab.project_fx import EditTabProjectFxMixin
from si_hyx_parts.edit_tab.project_props import EditTabProjectPropsMixin
from si_hyx_parts.edit_tab.project_frame import EditTabProjectFrameMixin
from si_hyx_parts.edit_tab.project_shapes import EditTabProjectShapesMixin
from si_hyx_parts.edit_tab.timeline_seek import EditTabTimelineSeekMixin
from si_hyx_parts.edit_tab.subtitle_sync import EditTabSubtitleSyncMixin
from si_hyx_parts.edit_tab.project_audio import EditTabProjectAudioMixin
from si_hyx_parts.edit_tab.splice_bridge import EditTabSpliceBridgeMixin
from si_hyx_parts.edit_tab.project_sound import EditTabProjectSoundMixin
from si_hyx_parts.edit_tab.project_decks import EditTabProjectDecksMixin
from si_hyx_parts.edit_tab.session_state import EditTabSessionMixin


# ─── Edit Tab ─────────────────────────────────────────────────────────────────
class EditTab(
    EditTabLayoutMixin,
    EditTabTracksMixin,
    EditTabSubtitleSyncMixin,
    EditTabPlaybackMixin,
    EditTabFullscreenMixin,
    EditTabTimelineMixin,
    EditTabTimelineSeekMixin,
    EditTabEffectsMixin,
    EditTabExportMixin,
    EditTabEntranceMixin,
    EditTabProjectMixin,
    EditTabProjectLinkMixin,
    EditTabProjectTextsMixin,
    EditTabProjectFxMixin,
    EditTabProjectPropsMixin,
    EditTabProjectFrameMixin,
    EditTabProjectShapesMixin,
    EditTabProjectAudioMixin,
    EditTabSpliceBridgeMixin,
    EditTabProjectSoundMixin,
    EditTabProjectDecksMixin,
    EditTabSessionMixin,
    _api.QWidget,
):
    # Боковая панель монтажа: кнопки масштабируются под ровно столько значков в высоту.
    _MSIDE_COUNT = 8
    _MSIDE_GAP = 6
    # Шестерёнка настроек экспорта справа от «Экспорт» (её ширина отнята у кнопки).
    _EXPORT_GEAR_W = 36

    def __init__(self, main_window=None):
        super().__init__()
        self.main = main_window
        self._ready = False

        if not _api._HAS_MULTIMEDIA:
            self._build_unavailable_ui()
            return

        self.filepath = None
        self.actual_source_file = None
        self.is_proxy_active = False
        self._source_is_av1 = False
        self._pending_pb_seek = None   # (pos_ms, was_playing) для swap источника
        self._pb_restore = None
        self.duration = 0.0
        self.current_in = 0.0
        self.current_out = 0.0
        self.fps = None
        self.video_aspect = None          # ширина/высота кадра (для точного 16:9-бокса)
        self.video_stream_index = None
        self.audio_stream_index = None
        # Режим «картинка → видео-проявление»: монтаж загрузил still-картинку
        # (png/jpg/…), плеер/обрезка не применимы, активна только пикселизация
        # (и кадрирование). Экспорт собирает видео из картинки через -loop 1.
        self.is_still_image = False
        self.still_image_path = None
        self._still_w = 0; self._still_h = 0
        self._still_duration = 5.0
        self._still_fps = 25
        self.tmp_proxy_file = None
        # Дорожки контейнера (заполняются из ffprobe при загрузке файла)
        self._audio_streams = []
        self._sub_streams = []
        # Внешние дорожки (отдельные файлы рядом с видео / выбранные кнопкой
        # «найти»). _*_ext — список путей; _*_entries — карта пунктов комбобокса
        # на источник: ('emb', i) встроенная дорожка | ('ext', path) внешний файл.
        self._audio_ext = []
        self._audio_ext_hidden = []  # отложено _scan_external_audio, см. _expand_external_audio
        self._audio_sel_entry = None # последняя РЕАЛЬНО выбранная аудиодорожка
        self._sub_ext = []
        self._sub_ext_hidden = []   # отфильтровано _scan_external_subs, см. _expand_external_subs
        self._sub_sel_entry = None  # последняя РЕАЛЬНО выбранная дорожка субтитров
        self._audio_entries = []
        self._sub_entries = []
        # Внешняя озвучка: отдельный аудиоплеер, синхронный с основным (звук видео
        # при этом глушится). Создаётся лениво при первом выборе внешнего аудио.
        self._ext_audio_player = None
        self._ext_audio_output = None
        self._ext_audio_active = False
        self._ext_audio_sync_pending = False
        self.selected_audio_abs_index = None   # абсолютный индекс выбранной аудиодорожки (для экспорта)
        self.selected_audio_ext_path = None    # путь к выбранной внешней озвучке (для экспорта)
        self.selected_sub_ext_path = None      # путь к выбранному внешнему файлу субтитров
        self._loading_tracks = False
        # Субтитры в превью: для текстовых дорожек рисуем свой VLC-стиль оверлеем
        # (QtMultimedia рисует их с плашкой и стиль не настраивается). Картиночные
        # дорожки плееру Qt не отдаются вовсе (Qt 6.12 на них падает): PGS
        # рисуем сами (pgs_subtitles), DVD/DVB в превью не показываются.
        self._sub_cues = []
        self._sub_extractor = None
        self._sub_threads = []        # живые QThread'ы извлечения (чтобы не собрал GC)
        self._sub_token = 0           # защита от устаревших результатов извлечения
        self._sub_use_overlay = False
        self.sub_overlay = None       # окно-оверлей субтитров (ленивое)
        self._overlay_win = None      # верхнеуровневое окно, на чьи Move/Resize реагируем
        # ASS/SSA в превью: рендер через libass на оверлей (полный стиль + караоке).
        self._sub_use_ass = False
        self._ass = None              # libass_renderer.AssRenderer (ленивый)
        self._ass_extractor = None
        self._ass_path = None         # временный .ass-файл (удаляем при смене)
        self._ass_timer = None        # таймер перерисовки караоке во время игры
        # PGS в превью: своя распаковка картинок дорожки (pgs_subtitles).
        self._sub_use_pgs = False
        self._pgs = None              # pgs_subtitles.PgsTrack выбранной дорожки
        self._pgs_extractor = None
        self._pgs_key = None          # (событие, цель, размер) показанной картинки
        # ── Покадровый движок (см. edit_tab_frames.py) ───────────────────────
        # Вся арифметика перемотки ведётся в НОМЕРАХ кадров, а не в миллисекундах:
        # плеер принимает мс, и при дробном fps (23.976/29.97) шаг «позиция ±
        # 1000/fps» копил ошибку округления (каждый ~60-й шаг терял кадр), а
        # попадание ровно на границу кадра давало то текущий, то соседний кадр.
        self._grid = _api.FrameGrid(0.0, 0.0)
        # Номер кадра, на котором стоит монтаж НА ПАУЗЕ (во время игры — None:
        # там истина у самих кадров плеера, см. _current_frame_index).
        self._frame_idx = None
        # Предекодер соседних кадров: держит вокруг плейхеда буфер точных кадров,
        # поэтому шаг стрелкой рисуется мгновенно и ровно тем кадром, что просили.
        self._frames = None
        self._frames_src = None
        # Флаг «скраб кадрами»: во время покадрового шага плеер кратко play→pause,
        # чтобы отрисовать кадр; кнопку play/pause при этом НЕ переключаем (иначе
        # она дёргается). См. step_frame_scrub / on_playback_changed.
        self._scrubbing = False
        self._scrub_target = None     # последняя цель покадрового шага (мс)
        self._frame_seek_busy = False    # в полёте не больше одного player.setPosition()
        self._frame_seek_pending = None  # см. step_frame/_dispatch_frame_seek
        self._frame_seek_target_ms = None
        self._frame_seek_gen = 0
        # Позиция, накопленная серией шагов и ещё не отданная плееру, и время
        # последней отдачи: во время удержания стрелки плеер получает позицию не
        # чаще _SCRUB_SEEK_MS (см. _dispatch_frame_seek / _flush_frame_seek).
        self._frame_seek_deferred_ms = None
        self._frame_seek_last_at = 0.0
        # Отложенный возврат звука после прогрева (см. _restore_preroll_mute).
        self._preroll_unmute_pending = False
        self._preroll_unmute_gen = 0
        # Флаг «прогрев аудио»: беззвучно поднимаем аудио-декодер в точке, где
        # встал плейхед, чтобы следующее «Воспроизвести» стартовало со звуком
        # без задержки (см. _preroll_at). ЖЕЛЕЗНОЕ правило: прогрев не имеет
        # права быть виден — пока он идёт, интерфейс заморожен на цели
        # (см. _ui_pinned_ms), кнопку/иконку он не трогает.
        self._prerolling = False
        self._preroll_prev_muted = False
        self._preroll_target_ms = None   # цель прогрева «с разбега» (см. _preroll_at)
        self._preroll_gen = 0
        # «Воспроизвести» нажато посреди разбега: доигрываем разбег под mute и
        # снимаем mute на цели, не трогая позицию (см. toggle_play).
        self._preroll_handoff = False
        self._preroll_watch_timer = None
        # Скраб-звук: при покадровом шаге (WASD/стрелки) играем короткий звуковой
        # блип в новой позиции — как в Filmora. В painted-режиме основной плеер
        # кадр доставляет setPosition'ом БЕЗ play() (иначе мерцает), поэтому звука
        # не было; даём его ОТДЕЛЬНЫМ лёгким аудиоплеером по оригиналу файла, не
        # трогая видео. Включается/выключается в Настройках → «Монтаж».
        self._scrub_audio_enabled = True
        # Позиция блипа (мс) = НАЧАЛО показанного кадра. Плееру мы отдаём
        # середину кадра (так он не промахивается мимо кадра), но звук обязан
        # начинаться там же, где кадр — иначе слышно не то, что видно.
        self._scrub_audio_ms = None
        # Звук шага играет НЕ второй QMediaPlayer (он перематывался по границе
        # аудиопакета и опаздывал на 140–160 мс — см. AudioScrubber), а точный
        # PCM-срез из фонового окна, записанный прямо в QAudioSink.
        self._audio_scrub = None      # AudioScrubber (окна PCM вокруг плейхеда)
        self._scrub_sink_obj = None   # QAudioSink (открыт, пока жива вкладка)
        self._scrub_sink_io = None
        self._scrub_sink_asleep = False   # suspend() после тишины, см. _sleep_scrub_sink
        self._scrub_fmt = None
        self._scrub_wait = None       # (proj_t, время звука, когда) — шаг ждёт окно PCM
        # Громкость до выключения звука кликом по динамику (см. toggle_mute).
        self._vol_before_mute = 100
        # Режим «только звук» (кнопка наушников): видео снято с плеера, чтобы
        # тяжёлый файл не лагал. Переживает перезапуск, как и остальное
        # состояние вкладки (session_state): почему нет картинки и как её
        # вернуть, на холсте написано (_update_audio_only_placeholder).
        self._audio_only_mode = False
        self._audio_only_prev_track = 0
        # Папка экспорта обрезки ("" = рядом с исходником)
        self.export_dir = ""
        self.undo_stack: _api.deque = _api.deque(maxlen=50)
        self.redo_stack: _api.deque = _api.deque(maxlen=50)

        # Настраиваемые сочетания обрезки до точки воспроизведения (Монтаж →
        # Настройки). Применяются в register_shortcuts / set_trim_shortcuts.
        self.trim_start_seq = "Shift+C"   # обрезать СТАРТ (IN) до плейхеда
        self.trim_end_seq   = "Shift+V"   # обрезать КОНЕЦ (OUT) до плейхеда

        self.player = _api.QMediaPlayer()
        # Первый disconnectNotify выхода — здесь, под нашим GIL: иначе его зовёт
        # поток ffmpeg-плагина под мьютексом Qt и ждёт GIL (см. sip_notify).
        self.audio_output = prime_disconnect_notify(_api.QAudioOutput())
        self.player.setAudioOutput(self.audio_output)
        # Отключили наушники / сменилось устройство вывода — переезжаем на
        # живое, иначе сеанс WASAPI аннулируется и звук пропадает до
        # перезапуска (см. install_audio_device_recovery).
        self._audio_dev_watch = _api.install_audio_device_recovery(self.audio_output)
        # Звук после перемотки на ходу и протяжка плейхеда (timeline_seek).
        self._seek_audio_init()
        # Метод субтитров: True (по умолчанию) — рендер ПРЯМО В КАДР (VideoCanvas,
        # как в VLC: субтитры обрезаются по видео и перекрываются окнами сверху);
        # False — старый метод (QVideoWidget + отдельное окно-оверлей). Значение
        # читаем из настроек редактора ДО создания виджета видео.
        self._subs_in_frame = self._read_subs_in_frame_pref()
        self.video_widget = None
        self._build_video_output()
        # Переключение активных дорожек применяем, когда плеер их обнаружит.
        try:
            self.player.tracksChanged.connect(self._apply_active_tracks)
        except Exception:
            pass

        self.sync_timer = _api.QTimer(self)
        self.sync_timer.setInterval(80)
        self.sync_timer.timeout.connect(self.sync_ui)

        # Идле-таймер «активной перемотки» для VideoCanvas.set_scrub_active — см.
        # seek_to(). Пока идут seek'и (протяжка слайдера/волны), таймер постоянно
        # перезапускается; как только он ОТРАБОТАЛ (перемотка утихла) — возвращаем
        # сглаживание кадра.
        self._scrub_idle_timer = _api.QTimer(self)
        self._scrub_idle_timer.setSingleShot(True)
        self._scrub_idle_timer.setInterval(150)
        self._scrub_idle_timer.timeout.connect(self._on_scrub_idle)
        # Часы интерфейса во время игры: цель клика по шкале, пока плеер до неё
        # не доехал, и «пол», ниже которого метка на ходу не опускается
        # (см. _play_seek_hold_ms и _ui_time_s).
        self._play_seek_hold = None
        self._play_clock_floor = None
        # Граница OUT во время игры действует, только если играть начали ДО неё
        # (см. _play_limit_s): клик за OUT значит «смотреть оттуда».
        self._play_past_out = False

        self.ffmpeg_thread = None
        # Очередь экспорта («В очередь», EditTabExportMixin._launch_cut_worker):
        # подготовленные, но не запущенные рабочие потоки экспорта.
        self._export_queue = []
        self._export_enqueue = False      # True — пока «В очередь» готовит экспорт
        self._export_current_final = ""   # результат идущего экспорта
        self.proxy_thread = None
        self.audio_worker = None
        self._audio_partial_worker = None   # быстрый предпросмотр волны выделения при смене дорожки
        self._waveform_gen = 0              # отбрасывает устаревшие ответы воркеров волны
        self._waveform_cache = {}   # (path, mtime, size, audio_index) -> (samples, duration, left, right)
        self._subtitle_fonts_cache = {}   # (path, mtime, size) -> fonts_dir
        # Проект из кусков (как в Filmora) — модель и состояние просмотра.
        self._project_init()
        # Состояние вкладки между запусками (плейхед, дорожки файлов).
        self._session_init()

        self.init_ui()
        self.apply_theme()
        self.register_shortcuts()

        self.player.positionChanged.connect(self.on_position_changed)
        self.player.durationChanged.connect(self.on_player_duration_changed)
        self.player.playbackStateChanged.connect(self.on_playback_changed)
        # Конец воспроизведения: не оставляем чёрный кадр (QtMultimedia гасит
        # поверхность на EndOfMedia) — см. on_media_status_changed.
        self.player.mediaStatusChanged.connect(self.on_media_status_changed)

        self.setAcceptDrops(True)
        self.enable_global_drag_drop()
        self.load_settings()

        self.setFocusPolicy(_api.Qt.FocusPolicy.StrongFocus)
        self._ready = True

    def _build_unavailable_ui(self):
        lay = _api.QVBoxLayout(self)
        lbl = _api.QLabel(
            "Модуль мультимедиа PyQt6 недоступен.\n\n"
            "Видеоредактор требует QtMultimedia. Установите PyQt6 с поддержкой "
            "мультимедиа, чтобы пользоваться вкладкой «Монтаж».")
        lbl.setAlignment(_api.Qt.AlignmentFlag.AlignCenter)
        lbl.setWordWrap(True)
        lbl.setStyleSheet("color:#a6adc8; font-size:13px;")
        lay.addStretch()
        lay.addWidget(lbl)
        lay.addStretch()

    # ── UI Construction ────────────────────────────────────────────────────
    # ── UI Construction ────────────────────────────────────────────────────
    def init_ui(self):
        """Сборка интерфейса вкладки.

        Раньше это был один метод на ~900 строк. Разбит на секции-строители
        по тем же границам, что были обозначены комментариями внутри; порядок
        вызовов и сами операции не изменились. Промежуточные контейнеры
        передаются явными параметрами (а не через self), чтобы было видно,
        какая секция что использует."""
        root = self._build_root_layout()
        sb_content, sb_layout = self._build_sidebar()
        pbq_card = self._build_quality_card()
        self._build_proxy_card(pbq_card, sb_layout)
        self._build_export_button()
        center = self._build_center_area(sb_content)
        self._build_player_bar(center)
        self._build_timeline_panel(center, root)

    def _build_root_layout(self):
        """Корневой горизонтальный layout вкладки. Возвращает root."""
        # Снаружи — столбец: сверху вкладка как была (видео, шкала, правая
        # панель), снизу во всю ширину — панель проекта, как таймлайн Filmora.
        outer = _api.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        root = _api.QHBoxLayout()
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        outer.addLayout(root, 1)
        self._outer_layout = outer
        return root

    def _notify_busy_rename(self, wanted, saved):
        """Сообщает, что целевой файл был занят и обрезка сохранена под другим
        именем (а не потеряна с ошибкой WinError 32)."""
        msg = (f"Файл «{_api.os.path.basename(wanted)}» был занят другим процессом "
               f"(скорее всего, его перекодирует вкладка «Обработка»).\n\n"
               f"Обрезка сохранена под именем «{_api.os.path.basename(saved)}».")
        try:
            if self.main is not None and hasattr(self.main, "log"):
                self.main.log(msg.replace("\n\n", " "))
        except Exception:
            pass
        try:
            _api.msgbox_information(self, "Файл был занят", msg)
        except Exception:
            pass

    def eventFilter(self, watched, event):
        # Колесо мыши НЕ меняет значения полей (спинбоксы кадров, комбобоксы
        # дорожек/режима, ползунки громкости/позиции) — частая причина случайных
        # изменений. Виджет волны (WaveformWidget) не входит в эти типы → его
        # зум колесом сохраняется.
        # Шкала уровня звука изменила высоту → пересчёт размера кнопок (ровно 8).
        if (event.type() == _api.QEvent.Type.Resize
                and watched is getattr(self, "audio_meter", None)):
            self._resize_montage_side_btns(watched.height())
        # Кнопку экспорта сжала теснота в строке плеера → подпись по ширине.
        if (event.type() == _api.QEvent.Type.Resize
                and watched is getattr(self, "btn_cut", None)):
            self._refresh_export_btn()
        # Место под видео изменилось (рос таймлайн, ресайз окна) → холст заново
        # вписывается в контейнер, иначе вылезет на кнопки под ним.
        if (event.type() == _api.QEvent.Type.Resize
                and watched is getattr(self, "video_container", None)
                and getattr(self, "_ready", False)):
            self._adjust_video_height()
        if event.type() == _api.QEvent.Type.Wheel and isinstance(
                watched, (_api.QSpinBox, _api.QComboBox, _api.QSlider)):
            # Виджеты с пометкой wheelAlways (ползунок громкости) — колесо меняет
            # значение ВСЕГДА: пропускаем событие к их собственному wheelEvent.
            if watched.property("wheelAlways"):
                return False
            return True
        # Двойной клик по видео → переключение полноэкранного режима.
        if (event.type() == _api.QEvent.Type.MouseButtonDblClick
                and (watched is self.video_widget
                     or watched is getattr(self, "_fx_view", None))):
            self.toggle_fullscreen()
            return True
        # Главное окно подвинули/изменили → ведём за ним оверлей субтитров.
        if (watched is self._overlay_win
                and event.type() in (_api.QEvent.Type.Move, _api.QEvent.Type.Resize,
                                     _api.QEvent.Type.WindowStateChange)):
            self._position_overlay()
        if event.type() == _api.QEvent.Type.DragEnter:
            md = event.mimeData()
            if md.hasUrls() or md.hasText():
                event.acceptProposedAction(); return True
        if event.type() == _api.QEvent.Type.DragMove:
            md = event.mimeData()
            if md.hasUrls() or md.hasText():
                event.acceptProposedAction(); return True
        if event.type() == _api.QEvent.Type.Drop:
            md = event.mimeData(); loaded = False
            # Файлы, брошенные на таймлайн, ложатся в конец проекта целиком
            # (как перетаскивание медиа на таймлайн в Filmora); брошенные на
            # видео — открываются (новый проект или, по выбору, в конец).
            tl = getattr(self, "project_timeline", None)
            if tl is not None and isinstance(watched, _api.QWidget) and (
                    watched is tl or tl.isAncestorOf(watched)):
                paths = [u.toLocalFile() for u in md.urls()] if md.hasUrls() else []
                paths = [x for x in paths if x and _api.os.path.isfile(x)]
                if paths:
                    self._project_drop(paths)
                    event.acceptProposedAction()
                    return True
            self._project_leave()
            try:
                urls = md.urls()
                if urls:
                    local = urls[0].toLocalFile()
                    if local and _api.os.path.exists(local):
                        self.load_file(local); loaded = True
            except Exception:
                pass
            if not loaded:
                try:
                    txt = md.text()
                    if txt:
                        path = txt.strip()
                        if _api.os.path.exists(path):
                            self.load_file(path); loaded = True
                except Exception:
                    pass
            if loaded:
                event.acceptProposedAction()
                return True
        return super().eventFilter(watched, event)

    # ── Внешняя озвучка (отдельный аудиофайл, синхронный с видео) ──────────────
    _SUB_EXTS = ('.srt', '.ass', '.ssa', '.vtt', '.sub')
    _AUDIO_EXTS = ('.mp3', '.aac', '.m4a', '.ac3', '.eac3', '.flac', '.wav',
                   '.opus', '.ogg', '.dts', '.mka', '.wma')

    # Типовые названия папок с субтитрами — подпапка с таким именем считается
    # «своей» для видео даже если её имя не перекликается со стемом файла.
    _SUB_FOLDER_NAMES = {'subs', 'sub', 'subtitles', 'subtitle', 'ass', 'srt',
                          'субтитры', 'сабы'}

    # Битмап-субтитры (картинками): текстом их не извлечь. Плееру Qt их не
    # отдаём — он рисует только текст, а дорожку PGS Qt 6.12 разбирает как текст
    # и роняет процесс. PGS рисует pgs_subtitles, остальные в превью не видны.
    _BITMAP_SUB_CODECS = {
        'hdmv_pgs_subtitle', 'pgssub', 'dvd_subtitle', 'dvdsub',
        'dvb_subtitle', 'dvbsub', 'xsub',
    }

    # Сколько миллисекунд играем ДО целевой точки при прогреве («разбег»).
    # Замерено на живых файлах: после перемотки QtMultimedia раскручивает
    # конвейер ~300 мс, и ВСЁ это время часы плеера стоят, а потом одним скачком
    # догоняют реальное время. С коротким разбегом (было 140 мс) этот скачок
    # перелетал цель на 240–540 мс, из-за чего прогрев всегда заканчивался
    # обратной перемоткой — то есть ровно тем, чего он и должен избегать
    # (см. _preroll_finish). 500 мс разбега скачок поглощают: промах падает до
    # ±40 мс, обратной перемотки не остаётся вовсе.
    _PREROLL_LEAD_MS = 500
    # Короче этого разбег бессмыслен и ОПАСЕН: play() и pause() попадают в один
    # такт, и пауза теряется (см. _preroll_at).
    _PREROLL_MIN_LEAD_MS = 120
    # Как часто щупаем позицию во время разбега. Сигнал positionChanged приходит
    # раз в ~50 мс — этого мало: за такт плеер успевал уехать за цель дальше, чем
    # на кадр, и снова включалась обратная перемотка. Свой таймер на 5 мс ловит
    # цель настолько рано, насколько плеер вообще о ней сообщает.
    _PREROLL_POLL_MS = 5
    # Упреждение: тормозим чуть РАНЬШЕ цели — промахнуться назад безопаснее
    # (ничего не теряется), чем вперёд.
    _PREROLL_GUARD_MS = 8
    # Промах больше этого правим перемоткой, меньше — оставляем как есть.
    # Цена перемотки — ~350 мс тишины на старте (аудио-конвейер после seek'а
    # поднимается только на play(), проверено: пауза любой длины его не греет).
    # Цена промаха — столько же миллисекунд, срезанных со старта отрезка, причём
    # на экране всё равно пришпилен точный кадр цели. 80 мс — верх реального
    # разброса с разбегом 500 мс.
    _PREROLL_SNAP_MS = 80
    # Нажали «Воспроизвести» ПОСРЕДИ разбега и до цели осталось не больше этого —
    # не перематываем (это остудило бы звук), а доигрываем разбег под mute и
    # снимаем mute ровно на цели. Дальше этого порога ждать дольше, чем стоит
    # перемотка, — тогда перематываем.
    _PREROLL_HANDOFF_MS = 250
    # Через сколько после pause() возвращать звук. Пауза останавливает подачу
    # сэмплов, но устройство доигрывает уже принятую очередь, а mute у
    # ffmpeg-бэкенда гасит выход сессии, а не её вход: снятый сразу mute
    # открывал этот хвост, и покадровый шаг звучал дважды. Замер щупом WASAPI
    # (пик аудиосессии процесса): хвост держится до +200 мс после pause,
    # с задержкой 250 мс слышимых замеров не остаётся вовсе.
    _PREROLL_UNMUTE_MS = 260
    # Как часто во время серии покадровых шагов подтягивать ПЛЕЕР к выбранному
    # кадру. Картинку на шаге даёт предекодер, звук — скраббер, поэтому плееру
    # каждый шаг не нужен, а его setPosition на тяжёлом источнике — полная
    # раскрутка GOP (см. _dispatch_frame_seek). Итоговую позицию серии досылает
    # _flush_frame_seek, так что «Воспроизвести» стартует там, где стоит монтаж.
    _SCRUB_SEEK_MS = 250
    # Клик по шкале во время игры: сколько максимум держать интерфейс на цели,
    # ожидая первый кадр новой точки (см. _play_seek_hold_ms). Обычно кадр
    # приезжает за 0.2–0.5 с; дольше — значит, кадров не будет вовсе.
    _PLAY_SEEK_HOLD_MAX_S = 2.0
    # Во время игры плейхед, метки времени и шкалу уровня ведёт positionChanged
    # плеера (таймер ffmpeg-бэкенда, 50 мс), а sync_ui (80 мс) рисует их, только
    # если тот молчит дольше этого. Два несинхронных источника одних и тех же
    # перерисовок удваивали выводы окна на экран, а при занятом GPU (игра)
    # GUI-поток ждёт каждый такой вывод (BitBlt в QBackingStore::flush).
    _SYNC_UI_PAINT_GAP_S = 0.09

    # ── Скраб-звук при покадровой перемотке ─────────────────────────────────
    # Длина «блипа»: кадр, но не короче — на 60 fps один кадр (16.7 мс) на слух
    # почти щелчок. При удержании клавиши срезы идут подряд и складываются в
    # непрерывную перемотку по звуку, как в монтажках.
    _SCRUB_BLIP_MIN_S = 0.045
    _SCRUB_BLIP_MAX_S = 0.120
    # Через сколько тишины усыплять QAudioSink скраб-звука (suspend). Открытый
    # поток Qt 6.10 будит главный поток ~200 раз в секунду (событие «в буфере
    # есть место» на каждый период WASAPI) — всё воспроизведение и всё время
    # простоя. suspend/resume — это Stop/Start клиента WASAPI (доли мс), а не
    # start() с подъёмом сеанса (~45 мс), так что первый шаг не опаздывает.
    _SCRUB_SINK_SLEEP_MS = 1500

    # ── Shortcuts ─────────────────────────────────────────────────────────
    def register_shortcuts(self, target=None):
        """Один набор команд для вкладки, полноэкранного окна и его панели."""
        if target is None:
            target = self
        # Контекст WidgetWithChildren: хоткеи работают только когда вкладка
        # «Монтаж» в фокусе — не перехватывают Space/I/O на других вкладках.
        ctx = _api.Qt.ShortcutContext.WidgetWithChildrenShortcut

        def add_shortcut(seq, handler):
            act = _api.QAction(target)
            act.setShortcut(_api.QKeySequence(seq))
            act.setShortcutContext(ctx)
            act.triggered.connect(handler)
            target.addAction(act)

        try:
            add_shortcut(_api.Qt.Key.Key_Space, self.toggle_play)
            add_shortcut(_api.Qt.Key.Key_Left,  _api.partial(self.step_frame_scrub, -1))
            add_shortcut(_api.Qt.Key.Key_Right, _api.partial(self.step_frame_scrub,  1))
            # F/I/O/WASD/Ctrl+S НЕ регистрируем через QKeySequence-строку — на
            # кириллической раскладке физическая клавиша шлёт Qt переведённый
            # код кириллической буквы (Ф/Ш/Щ/Ц/Ы/В/Ы), а не Key_F/I/O/A/S/D/W,
            # и такой QShortcut на ней молча не срабатывает вовсе (та же
            # природа бага, что и с Ctrl+Z/Ctrl+Y — см. keyPressEvent ниже и
            # _pan_dir_from_event в tabs.py). Обрабатываем их там же, через
            # nativeVirtualKey — независимо от раскладки.
            # Обрезка до точки воспроизведения (настраиваемые сочетания) —
            # храним QShortcut, чтобы можно было переназначить в Настройках.
            target._sc_trim_start = _api.QShortcut(_api.QKeySequence(self.trim_start_seq), target)
            target._sc_trim_start.setContext(ctx)
            target._sc_trim_start.activated.connect(self.trim_start_to_playhead)
            target._sc_trim_end = _api.QShortcut(_api.QKeySequence(self.trim_end_seq), target)
            target._sc_trim_end.setContext(ctx)
            target._sc_trim_end.activated.connect(self.trim_end_to_playhead)
            # Undo/redo: ВСЕ сочетания вешаем на ОДНО действие каждого типа через
            # setShortcuts([...]). Раньше StandardKey.Redo и явный "Ctrl+Y" были
            # ДВУМЯ разными QAction с одинаковым сочетанием (на Windows
            # StandardKey.Redo == Ctrl+Y) — Qt считал это «неоднозначным
            # сочетанием» и не срабатывал НИ ОДИН из них: Ctrl+Z работал, а
            # Ctrl+Y — нет. Один QAction с несколькими сочетаниями неоднозначности
            # не создаёт (после дедупликации ниже).
            #
            # РАСКЛАДОЧНЫЕ ЛИТЕРАЛЫ "Ctrl+Я"/"Ctrl+Н" (рус. Я=Z, Н=Y по месту
            # клавиши) СЮДА НЕ ДОБАВЛЯЕМ — повторный баг-репорт ("Ambiguous
            # shortcut overload: Ctrl+Z"/"Ctrl+?") показал, что именно они и
            # ЛОМАЮТ act_undo/act_redo: физическое нажатие Ctrl+Z на кириллице
            # Qt внутренне сопоставляет С ОБОИМИ кандидатами сразу (и с
            # "Ctrl+Z" через ASCII-фолбэк Windows для Ctrl+буква, и с
            # "Ctrl+Я"/"Ctrl+Н" через переведённый раскладкой символ) — два
            # разных QKeySequence в списке ОДНОГО QAction, оба совпавшие с
            # одним и тем же событием, Qt тоже считает неоднозначностью и не
            # срабатывает вообще. Кириллицу целиком закрывает keyPressEvent
            # ниже через nativeVirtualKey (не зависит от раскладки в принципе).
            def _dedup_seqs(seqs):
                seen = set(); out = []
                for s in seqs:
                    key = s.toString()
                    if key and key not in seen:
                        seen.add(key); out.append(s)
                return out

            act_undo = _api.QAction(target)
            act_undo.setShortcuts(_dedup_seqs([_api.QKeySequence(_api.QKeySequence.StandardKey.Undo),
                                   _api.QKeySequence("Ctrl+Z")]))
            act_undo.setShortcutContext(ctx)
            act_undo.triggered.connect(self.undo)
            target.addAction(act_undo)
            act_redo = _api.QAction(target)
            act_redo.setShortcuts(_dedup_seqs([_api.QKeySequence(_api.QKeySequence.StandardKey.Redo),
                                   _api.QKeySequence("Ctrl+Y"), _api.QKeySequence("Ctrl+Shift+Z")]))
            act_redo.setShortcutContext(ctx)
            act_redo.triggered.connect(self.redo)
            target.addAction(act_redo)
            # Раньше тут ещё висела «подстраховка» — те же Ctrl+Z/Ctrl+Y вторым
            # QShortcut'ом WidgetShortcut прямо на self.waveform (на случай, если
            # после перетаскивания маркеров IN/OUT фокус остаётся на волне, а
            # WidgetWithChildrenShortcut выше по дереву почему-то не срабатывает).
            # На самом деле причиной был дубль сочетания ВНУТРИ act_undo/act_redo
            # (см. выше) — Qt считал его неоднозначным и не срабатывал act_undo/
            # act_redo вообще, независимо от фокуса. После дедупликации
            # WidgetWithChildrenShortcut сам покрывает фокус на волне (она —
            # дочерний виджет self), а второй QShortcut с тем же сочетанием на
            # самой волне лишь СОЗДАВАЛ неоднозначность — убран.
        except Exception as e:
            self.main.log(f"shortcuts error: {e}")

    # Кириллица: QKeySequence-строкой ("Ctrl+Я"/"Ctrl+Н") её ловить нельзя —
    # QShortcut сопоставляет события по УЖЕ переведённому раскладкой Qt-коду
    # клавиши, а не по физической клавише, и вдобавок такая строка сама
    # ломала act_undo/act_redo неоднозначностью (см. комментарий выше). Единый
    # надёжный способ — как WASD-пан в фоторедакторе (tabs.py,
    # _pan_dir_from_event): читать ФИЗИЧЕСКУЮ клавишу через nativeVirtualKey
    # (Windows VK_Z=0x5A, VK_Y=0x59) — не зависит от раскладки. Событие сюда
    # доходит только если ни один QAction/QShortcut/дочерний виджет его не
    # поглотил раньше — для латиницы Ctrl+Z уже работает через act_undo выше,
    # это лишь докрывает случай, когда переведённый код клавиши не совпал.
    _VK_Z = 0x5A
    _VK_Y = 0x59
    _VK_W = 0x57
    _VK_A = 0x41
    _VK_S = 0x53
    _VK_D = 0x44
    _VK_F = 0x46
    _VK_I = 0x49
    _VK_O = 0x4F
    _VK_B = 0x42
    _VK_C = 0x43
    _VK_V = 0x56

    def keyPressEvent(self, event):
        if event.modifiers() & _api.Qt.KeyboardModifier.ControlModifier:
            try:
                vk = event.nativeVirtualKey()
            except Exception:
                vk = 0
            if vk == self._VK_Z:
                self.redo() if (event.modifiers() & _api.Qt.KeyboardModifier.ShiftModifier) else self.undo()
                event.accept()
                return
            if vk == self._VK_Y:
                self.redo()
                event.accept()
                return
            # Ctrl+S («Экспорт») — тот же баг, что и Ctrl+Z/Y на кириллице:
            # QShortcut("Ctrl+S") на переведённом коде клавиши не срабатывает.
            if vk == self._VK_S or event.key() == _api.Qt.Key.Key_S:
                self.start_cut()
                event.accept()
                return
            # Ctrl+B — разрезать клип проекта у плейхеда (как в Filmora).
            if vk == self._VK_B or event.key() == _api.Qt.Key.Key_B:
                self.project_split()
                event.accept()
                return
            # Ctrl+C / Ctrl+V — копировать клипы и вставить их у плейхеда. Поле
            # ввода в фокусе забирает их себе раньше (копирует свой текст).
            if vk == self._VK_C or event.key() == _api.Qt.Key.Key_C:
                self.project_copy()
                event.accept()
                return
            if vk == self._VK_V or event.key() == _api.Qt.Key.Key_V:
                self.project_paste()
                event.accept()
                return
        elif not (event.modifiers() & (_api.Qt.KeyboardModifier.AltModifier
                                        | _api.Qt.KeyboardModifier.ShiftModifier)):
            # WASD покадрового шага + F/I/O — по физической клавише
            # (nativeVirtualKey), с фолбэком на event.key() для латиницы (см.
            # register_shortcuts выше и _pan_dir_from_event в tabs.py — тот же приём).
            try:
                vk = event.nativeVirtualKey()
            except Exception:
                vk = 0
            if vk in (self._VK_A, self._VK_S) or event.key() in (_api.Qt.Key.Key_A, _api.Qt.Key.Key_S):
                self.step_frame_scrub(-1)
                event.accept()
                return
            if vk in (self._VK_D, self._VK_W) or event.key() in (_api.Qt.Key.Key_D, _api.Qt.Key.Key_W):
                self.step_frame_scrub(1)
                event.accept()
                return
            if vk == self._VK_F or event.key() == _api.Qt.Key.Key_F:
                self.toggle_fullscreen()
                event.accept()
                return
            # I / O — начало и конец клипа до плейхеда (как Shift+C / Shift+V).
            if vk == self._VK_I or event.key() == _api.Qt.Key.Key_I:
                self.trim_start_to_playhead()
                event.accept()
                return
            if vk == self._VK_O or event.key() == _api.Qt.Key.Key_O:
                self.trim_end_to_playhead()
                event.accept()
                return
        super().keyPressEvent(event)

    def get_trim_shortcuts(self):
        """(start_seq, end_seq) — для отображения/редактирования в Настройках."""
        return (self.trim_start_seq, self.trim_end_seq)

    def set_trim_shortcuts(self, start_seq, end_seq, save=True):
        """Переназначает сочетания обрезки. Пустое значение → дефолт."""
        self.trim_start_seq = (start_seq or "Shift+C").strip() or "Shift+C"
        self.trim_end_seq   = (end_seq or "Shift+V").strip() or "Shift+V"
        try:
            fs = getattr(self, "_fs_window", None)
            for target in (self, fs, getattr(fs, "bar", None)):
                if getattr(target, "_sc_trim_start", None) is not None:
                    target._sc_trim_start.setKey(_api.QKeySequence(self.trim_start_seq))
                if getattr(target, "_sc_trim_end", None) is not None:
                    target._sc_trim_end.setKey(_api.QKeySequence(self.trim_end_seq))
        except Exception:
            pass
        if save:
            self.save_settings()

    # ── Settings ──────────────────────────────────────────────────────────
    def save_settings(self):
        try:
            settings = {
                'mode_index': int(self.cmb_mode.currentIndex()),
                'encoder_index': int(self.cmb_encoder.currentIndex()),
                'sub_style_index': int(self.cmb_sub_style.currentIndex()),
                'overwrite':  bool(self.chk_overwrite.isChecked()),
                'burn_subs':  bool(self.chk_burn_subs.isChecked()),
                'zoom':       float(self.waveform.zoom),
                'view_offset': float(self.waveform.view_offset),
                'volume':     int(self.vol_slider.value()),   # громкость теперь сохраняется (пункт B)
                'volume_before_mute': int(getattr(self, '_vol_before_mute', 100) or 0),
                'audio_only': bool(getattr(self, '_audio_only_mode', False)),
                'trim_start_seq': self.trim_start_seq,
                'trim_end_seq':   self.trim_end_seq,
                'export_dir':     self.export_dir or "",
                'subs_in_frame':  bool(getattr(self, '_subs_in_frame', True)),
                'scrub_audio':    bool(getattr(self, '_scrub_audio_enabled', True)),
                'pb_quality_index': int(self.cmb_pb_quality.currentIndex())
                    if hasattr(self, 'cmb_pb_quality') else 0,
                'proxy_min': int(self.spin_proxy_min.value())
                    if hasattr(self, 'spin_proxy_min') else 0,
                'subtitle_style': dict(getattr(self, '_last_subtitle_style', None) or {}) or None,
                'project_collapsed': bool(getattr(self, '_proj_collapsed', False)),
                'session': self._session_settings(),
                'amv_markup': dict(getattr(self, '_amv_markup_prefs', None) or {}),
            }
            # Атомарно (временный файл + подмена): прямая запись обрезала файл
            # ДО того, как в него ляжет новое содержимое, и жёсткое завершение
            # процесса в этот момент теряло настройки Монтажа целиком.
            _api.save_json_atomic(_api.EDITOR_SETTINGS_PATH, settings)
        except Exception:
            pass

    def load_settings(self):
        if not _api.os.path.exists(_api.EDITOR_SETTINGS_PATH):
            return
        try:
            with open(_api.EDITOR_SETTINGS_PATH, "r", encoding="utf-8") as f:
                settings = _api.json.load(f)
            self.cmb_mode.setCurrentIndex(int(settings.get('mode_index', 4)))
            self.cmb_encoder.setCurrentIndex(int(settings.get('encoder_index', 0)))
            if hasattr(self, 'cmb_pb_quality'):
                # Без сигнала: файла ещё нет, применится при загрузке.
                self.cmb_pb_quality.blockSignals(True)
                self.cmb_pb_quality.setCurrentIndex(int(settings.get('pb_quality_index', 0)))
                self.cmb_pb_quality.blockSignals(False)
            if hasattr(self, 'spin_proxy_min'):
                self.spin_proxy_min.blockSignals(True)
                self.spin_proxy_min.setValue(int(settings.get('proxy_min', 0)))
                self.spin_proxy_min.blockSignals(False)
            self.cmb_sub_style.setCurrentIndex(int(settings.get('sub_style_index', 2)))
            self.chk_overwrite.setChecked(bool(settings.get('overwrite', True)))
            self.chk_burn_subs.setChecked(bool(settings.get('burn_subs', False)))
            self.waveform.zoom        = max(0.25, min(200.0, float(settings.get('zoom', 1.0))))
            self.waveform.view_offset = max(0.0, float(settings.get('view_offset', 0.0)))
            vol = max(0, min(100, int(settings.get('volume', 100))))
            self.vol_slider.setValue(vol)
            self._apply_output_volume()
            self._vol_before_mute = max(0, min(100, int(settings.get('volume_before_mute', 100))))
            if settings.get('audio_only') and hasattr(self, 'btn_audio_only'):
                # Без сигнала: файла ещё нет — плееру режим применится на
                # LoadedMedia (on_media_status_changed), холсту — при открытии.
                self._audio_only_mode = True
                self.btn_audio_only.blockSignals(True)
                self.btn_audio_only.setChecked(True)
                self.btn_audio_only.blockSignals(False)
            self.set_trim_shortcuts(
                settings.get('trim_start_seq', self.trim_start_seq),
                settings.get('trim_end_seq', self.trim_end_seq),
                save=False)
            self.export_dir = settings.get('export_dir', "") or ""
            self._update_export_dir_label()
            if self.export_dir:
                import process_guard
                process_guard.start_stale_temp_cleanup([self.export_dir])
            # Покадровый скраб-звук теперь всегда включён (настройка убрана из UI).
            self._scrub_audio_enabled = True
            # Последние настройки стиля «Создать субтитры» (шрифт/размер/цвет/…) —
            # см. create_subtitles/SubtitleCreatorDialog.default_style.
            self._last_subtitle_style = settings.get('subtitle_style') or None
            self._amv_markup_prefs = dict(settings.get('amv_markup') or {})
            self._proj_collapsed = bool(settings.get('project_collapsed', False))
            self._project_apply_collapsed()
            self._session_load(settings.get('session'))
            self._project_update_ui()
        except Exception:
            pass

    # ── Cleanup (вызывается из главного окна при закрытии) ──────────────────
    def shutdown(self):
        if not self._ready:
            return
        try:
            self._clear_export_queue()   # временные файлы ждущих экспортов
        except Exception:
            pass
        try:
            self.save_settings()
        except Exception:
            pass
        try:
            self.sync_timer.stop()
        except Exception:
            pass
        try:
            self.player.stop()
        except Exception:
            pass
        self._project_shutdown()
        try:
            if getattr(self, '_amv_markup', None) is not None:
                self._amv_markup.shutdown()
        except Exception:
            pass
        # Останавливаем звук покадровой перемотки: устройство вывода и фоновый
        # декодер окон PCM (он держит запущенный ffmpeg).
        try:
            self._release_scrub_sink()
        except Exception:
            pass
        try:
            eng = getattr(self, "_audio_scrub", None)
            if eng is not None:
                eng.stop()
                eng.wait(1500)
                self._audio_scrub = None
        except Exception:
            pass
        # Останавливаем фоновый поток превью кадров полосы воспроизведения.
        try:
            if getattr(self, 'seek_preview', None) is not None:
                self.seek_preview.shutdown()
        except Exception:
            pass
        # …и поток предекодера точных кадров (он держит запущенный ffmpeg).
        try:
            eng = getattr(self, '_frames', None)
            if eng is not None:
                eng.stop(); eng.wait(1500)
        except Exception:
            pass
        # Убиваем все фоновые ffmpeg-процессы, чтобы не остались зомби (баг #3).
        for attr in ('ffmpeg_thread', 'proxy_thread', 'audio_worker',
                     '_audio_partial_worker', '_vinp_worker', '_trk_worker',
                     '_entrance_worker', '_sub_sync_worker', '_sub_edit_worker',
                     '_proj_prep_worker'):
            w = getattr(self, attr, None)
            if w is None:
                continue
            try:
                if hasattr(w, 'stop'):
                    w.stop()
                if w.isRunning():
                    if not w.wait(3000):
                        w.terminate(); w.wait(1000)
            except Exception:
                pass
        for attr in ('audio_worker', '_audio_partial_worker'):
            try:
                w = getattr(self, attr, None)
                if w and w.tmp_wav and _api.os.path.exists(w.tmp_wav):
                    _api.os.remove(w.tmp_wav)
            except Exception:
                pass
        try:
            if self.tmp_proxy_file and _api.os.path.exists(self.tmp_proxy_file):
                _api.os.remove(self.tmp_proxy_file)
        except Exception:
            pass
        # Останавливаем и дожидаемся фоновых извлечений субтитров.
        for ex in list(getattr(self, '_sub_threads', [])):
            try:
                if hasattr(ex, 'stop'):
                    ex.stop()
                if ex.isRunning():
                    if not ex.wait(2000):
                        ex.terminate(); ex.wait()
            except Exception:
                pass
        # Останавливаем ASS-рендер (таймер + libass + временный файл).
        try:
            self._stop_ass()
        except Exception:
            pass
        # Закрываем полноэкранное окно, если открыто.
        try:
            if getattr(self, '_fs_window', None) is not None:
                self.exit_fullscreen()
        except Exception:
            pass
        # Закрываем окно-оверлей субтитров.
        try:
            if self.sub_overlay is not None:
                self.sub_overlay.close()
                self.sub_overlay.deleteLater()
                self.sub_overlay = None
        except Exception:
            pass
        # Чистим временные папки извлечённых шрифтов, накопленные кэшем (см.
        # _extract_subtitle_fonts) — они больше не удаляются сразу после экспорта.
        try:
            import shutil
            for d in self._subtitle_fonts_cache.values():
                shutil.rmtree(d, ignore_errors=True)
            self._subtitle_fonts_cache.clear()
        except Exception:
            pass
        # …и временные PNG наложенных картинок (см. _render_export_overlays).
        try:
            import shutil
            d = getattr(self, "_overlay_tmp_dir", None)
            if d:
                shutil.rmtree(d, ignore_errors=True)
            self._overlay_tmp_dir = None
        except Exception:
            pass

    def closeEvent(self, ev):
        # На случай использования вкладки как самостоятельного окна.
        self.shutdown()
        super().closeEvent(ev)


EditTab.__module__ = _api.__name__
_api.EditTab = EditTab

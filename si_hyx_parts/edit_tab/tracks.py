# -*- coding: utf-8 -*-
# SI-HYX — Copyright (C) 2026 GoldensFire; GNU GPL v3 or later.
# See LICENSE and the public module for attribution and API.
"""Монтаж: аудиодорожки, внешняя озвучка и субтитры (поиск, оверлей, правка)."""
import re

from PyQt6.QtCore import QThread, pyqtSignal

import edit_tab as _api
import pgs_subtitles
from sip_notify import prime_disconnect_notify
from si_hyx_parts.edit_tab import subtitle_style


AUDIO_OFF_LABEL = "Нет"
MORE_FILES_LABEL = "Показать другие файлы в папке… ({})"

# Теги в скобках у имён релизов: «[Group] Title - 01 [1080p] (BD)».
_NAME_TAGS = re.compile(r"\[[^\]]*\]|\([^)]*\)|\{[^}]*\}")
_NAME_SEPS = re.compile(r"[._]+")
_NAME_SPACES = re.compile(r"\s+")
_NAME_NUMBERS = re.compile(r"\d+")


def media_name_key(path) -> str:
    """Имя файла без расширения и тегов в скобках, в нижнем регистре:
    «[Group] Title - 01 [1080p].mkv» и «[Dub] Title - 01.mka» → «title - 01»."""
    name = _api.os.path.splitext(_api.os.path.basename(str(path)))[0].lower()
    name = _NAME_SEPS.sub(" ", _NAME_TAGS.sub(" ", name))
    return _NAME_SPACES.sub(" ", name).strip(" -")


def names_relate(a: str, b: str) -> bool:
    """Ключи имён (media_name_key) про один и тот же фильм/серию: один
    содержит другой, а последние числа (номер серии) совпадают, если есть у
    обоих — «title - 01» не родня «title - 011»."""
    if not a or not b or not (a == b or a in b or b in a):
        return False
    na, nb = _NAME_NUMBERS.findall(a), _NAME_NUMBERS.findall(b)
    return not na or not nb or int(na[-1]) == int(nb[-1])


def _audio_is_off(self) -> bool:
    return bool(getattr(self, "audio_disabled", False))


def route_player_audio(player, output, buffer_out=False) -> None:
    """Аудиовыход плеера: output (None — снять) и, если buffer_out не False,
    приёмник копии звука (timeline_seek; None — снять).

    Смена «есть выход ↔ нет выхода» у ffmpeg-бэкенда пересобирает конвейер
    плеера с места последнего СЫГРАННОГО кадра, а перемотку на паузе теряет,
    хотя position() её показывает. Замер: стоял на 5.3 с, клик по шкале на 0,
    «Пробел» (просмотр проекта снимает выход) — плеер поехал с 5.3, а его часы
    — с нуля по стене: картинка стояла ~5 с, звук проекта шёл с 0. Поэтому на
    паузе позицию ставим заново, без сверки с position() — он уже врёт."""
    try:
        paused = player.playbackState() != _api.QMediaPlayer.PlaybackState.PlayingState
        pos = player.position()
    except Exception:
        paused, pos = False, None
    player.setAudioOutput(output)
    if buffer_out is not False:
        player.setAudioBufferOutput(buffer_out)
    if paused and pos is not None:
        player.setPosition(int(pos))


def _track_title(tags: dict) -> str:
    """Имя дорожки из тегов ffprobe. MKV кладёт его в title, MP4/M4V — в name
    (атом udta), иногда только в handler_name. Служебные handler_name
    («SoundHandler», «Core Media Audio», «ISO Media file produced by…»)
    именем не считаются."""
    for key in ('title', 'TITLE', 'name', 'NAME'):
        value = str(tags.get(key) or '').strip()
        if value:
            return value
    handler = str(tags.get('handler_name') or tags.get('HANDLER_NAME') or '').strip()
    low = handler.casefold()
    if not handler or 'handler' in low or low.startswith(('core media', 'iso media')):
        return ''
    return handler


def drop_audio(cmd: list, out: str) -> list:
    """Команда ffmpeg без звука на выходе: -an прямо перед путём вывода."""
    if cmd and cmd[-1] == out and "-an" not in cmd:
        cmd = cmd[:-1] + ["-an", out]
    return cmd


class _SubEditLoadWorker(QThread):
    """Фоновое извлечение дорожки субтитров для окна «Редактировать субтитры».
    Не блокирует интерфейс на тяжёлых контейнерах (4K MKV и т.п.)."""

    done = pyqtSignal(int, object, object, object, object)

    def __init__(self, src, rel_idx, codec, kind, ref, token,
                 try_ass=True, parent=None):
        super().__init__(parent)
        self.src = str(src)
        self.rel_idx = int(rel_idx)
        self.codec = (codec or "").lower()
        self.kind = kind
        self.ref = ref
        self.token = int(token)
        self.try_ass = bool(try_ass)
        self._stopped = False
        self._proc = None

    def stop(self):
        self._stopped = True
        p = self._proc
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass

    def _run_ffmpeg(self, cmd, timeout=180):
        if self._stopped:
            return False
        kw = {'creationflags': _api.CREATE_NO_WINDOW} if _api.os.name == 'nt' else {}
        proc = None
        try:
            proc = _api.subprocess.Popen(
                cmd, stdout=_api.subprocess.DEVNULL,
                stderr=_api.subprocess.DEVNULL, **kw)
            self._proc = proc
            if self._stopped:
                try:
                    proc.kill()
                except Exception:
                    pass
                return False
            proc.wait(timeout=timeout)
            return (not self._stopped) and proc.returncode == 0
        except Exception:
            if proc is not None:
                try:
                    proc.kill()
                except Exception:
                    pass
            return False
        finally:
            self._proc = None
            if proc is not None:
                try:
                    proc.wait(timeout=2)
                except Exception:
                    pass

    def _extract_ass(self):
        tmp = None
        try:
            tf = _api.tempfile.NamedTemporaryFile(delete=False, suffix=".ass")
            tmp = tf.name
            tf.close()
            cmd = [_api.FFMPEG, "-y"]
            ext = _api.os.path.splitext(self.src)[1].lower()
            if ext in ('.ass', '.ssa'):
                try:
                    cmd += ["-sub_charenc", _api.subtitle_text_encoding(self.src)]
                except Exception:
                    pass
            cmd += ["-i", self.src, "-map", f"0:s:{self.rel_idx}",
                    "-c:s", "ass", tmp]
            if not self._run_ffmpeg(cmd):
                return None
            if not _api.os.path.exists(tmp) or _api.os.path.getsize(tmp) <= 0:
                return None
            with open(tmp, "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
        except Exception:
            return None
        finally:
            if tmp:
                try:
                    _api.os.remove(tmp)
                except OSError:
                    pass
        if self.codec == "mov_text" and not self._stopped:
            size = subtitle_style.video_size(self.src)
            if size:
                text = subtitle_style.set_play_res(text, size)
        return text

    def _extract_srt(self):
        if self.kind == 'ext' and self.src.lower().endswith('.srt'):
            try:
                return _api.read_subtitle_text(self.src)
            except Exception:
                pass
        tmp = None
        try:
            tf = _api.tempfile.NamedTemporaryFile(delete=False, suffix=".srt")
            tmp = tf.name
            tf.close()
            cmd = [_api.FFMPEG, "-y", "-i", self.src,
                   "-map", f"0:s:{self.rel_idx}", tmp]
            if not self._run_ffmpeg(cmd):
                return None
            if _api.os.path.exists(tmp) and _api.os.path.getsize(tmp) > 0:
                with open(tmp, "r", encoding="utf-8", errors="replace") as f:
                    return f.read()
        except Exception:
            return None
        finally:
            if tmp:
                try:
                    _api.os.remove(tmp)
                except OSError:
                    pass
        return None

    def run(self):
        cues, original = None, None
        try:
            if self.try_ass and self.codec in ('ass', 'ssa', 'mov_text'):
                original = self._extract_ass()
                cues = subtitle_style.edit_cues(original) if original else None
                if not cues:
                    original = None
            if not cues and not self._stopped:
                srt = self._extract_srt()
                cues = _api._parse_srt(srt) if srt else None
        except Exception:
            cues, original = None, None
        if self._stopped:
            cues, original = None, None
        self.done.emit(self.token, self.kind, self.ref, cues, original)


class EditTabTracksMixin:
    """Монтаж: аудиодорожки, внешняя озвучка и субтитры (поиск, оверлей, правка)."""

    # ── Аудио/субтитры: дорожки ─────────────────────────────────────────────
    @staticmethod
    def _fmt_bitrate(ainfo):
        raw = (ainfo or {}).get('bit_rate')
        if not raw:
            # Контейнеры mkvmerge (MKV) не пишут bit_rate в поток, а кладут его в
            # тег статистики — обычно «BPS-eng» (язык в суффиксе), реже «BPS».
            # Берём первый тег, чьё имя начинается на BPS (без учёта регистра).
            tags = (ainfo or {}).get('tags', {}) or {}
            raw = tags.get('BPS') or tags.get('BPS-eng')
            if not raw:
                for k, v in tags.items():
                    if k.upper().startswith('BPS'):
                        raw = v
                        break
        try:
            return f"{round(int(raw) / 1000)} кбит/с"
        except Exception:
            return "—"

    @staticmethod
    def _track_label(s, i, kind, total=1):
        """Подпись дорожки — её имя из файла целиком («English DUB from
        StudioCanal Stereo»). Безымянная — язык и кодек («2. eng AAC»)."""
        tags = s.get('tags', {}) or {}
        lang = tags.get('language') or tags.get('LANGUAGE') or ''
        title = _track_title(tags)
        if title:
            return f"{i + 1}. {title}"
        codec = (s.get('codec_name') or '').upper()
        parts = [f"{i + 1}."]
        # Тег языка показываем ТОЛЬКО когда дорожек несколько — иначе выбирать
        # нечего, а тег часто врёт (YouTube помечает единственную/оригинальную
        # дорожку как "eng" независимо от реального языка озвучки).
        if lang and total > 1: parts.append(lang)
        if codec: parts.append(codec)
        return " ".join(parts) or f"Дорожка {i + 1}"

    def _tracks_file(self):
        """Файл, о котором панель звука и субтитров: открытый, а на ходу
        просмотра проекта — файл куска, который играет дека (project_decks)."""
        tv = getattr(self, "_deck_tv", None)
        return tv['src'] if tv is not None else getattr(self, "actual_source_file", None)

    def _sub_now_s(self):
        """Время файла для показа субтитров: на деке — её кадр."""
        if getattr(self, "_deck_on", False) and getattr(self, "_deck_shown", -1) >= 0:
            return self._deck_shown / 1_000_000.0
        return self._ui_time_s()

    def _populate_track_combos(self):
        # Списки нового файла — панель снова о файле основного плеера.
        self._deck_tv = None
        self._loading_tracks = True
        # Новый файл → сбрасываем оверлей субтитров от предыдущего (combo
        # переустанавливается на «Выкл», но on_sub_track_changed под флагом молчит).
        self._cancel_sub_edit_load()
        self._stop_sub_extractor()
        self._stop_ass()
        self._sub_cues = []
        self._sub_use_overlay = False
        self._hide_sub_display()
        try:
            # ── Аудио: встроенные дорожки + внешние файлы (озвучка), «Нет» —
            # выключить звук (превью молчит, экспорт без звука) ──
            self._fill_audio_combo()
            self._audio_sel_entry = self._audio_entries[0] if self._audio_entries else None

            # ── Субтитры: «Выкл» + встроенные + внешние файлы ──
            self.cmb_subs.clear()
            self.cmb_subs.addItem("Выкл")
            self._sub_entries = []
            self._sub_sel_entry = None
            for i, s in enumerate(self._sub_streams):
                self.cmb_subs.addItem(self._track_label(s, i, "Субтитры", total=len(self._sub_streams)))
                self._sub_entries.append(('emb', i))
            for p in self._sub_ext:
                self.cmb_subs.addItem(_api.os.path.basename(p))
                self._sub_entries.append(('ext', p))
            if getattr(self, "_sub_ext_hidden", None):
                self.cmb_subs.addItem(_api.get_icon('fa5s.folder-open'),
                                       f"Показать другие файлы в папке… ({len(self._sub_ext_hidden)})")
                self._sub_entries.append(('more', None))
            self.cmb_subs.setEnabled(len(self._sub_entries) > 0)
        finally:
            self._loading_tracks = False
        self.selected_audio_abs_index = (
            self._audio_streams[0].get('index') if self._audio_streams else None)
        self.selected_audio_ext_path = None
        self.selected_sub_ext_path = None
        self._clear_external_audio()
        self._set_audio_disabled(False)

    def on_audio_track_changed(self, idx):
        if self._loading_tracks or idx < 0 or idx >= len(self._audio_entries):
            return
        kind, ref = self._audio_entries[idx]
        if kind == 'more':
            # Как у субтитров: досыпать отложенные файлы, остаться на прежнем
            # выборе и снова раскрыть список — его открывали, чтобы выбрать.
            self._expand_external_audio()
            _api.QTimer.singleShot(0, self._reopen_audio_popup)
            return
        self._audio_sel_entry = (kind, ref)
        remember = getattr(self, "_session_remember_tracks", None)
        if remember is not None:
            remember()                  # выбор этого файла — до следующего запуска
        if getattr(self, "_deck_tv", None) is not None:
            self._deck_tracks_audio_changed(kind, ref)  # файл куска на деке, не плеера
            return
        if kind == 'none':
            # Звук выключен: гасим и внешнюю озвучку, волну оставляем как есть.
            self.selected_audio_ext_path = None
            self._clear_external_audio()
            self.selected_audio_abs_index = None
            self._set_audio_disabled(True)
            self._update_audio_info_labels(None)
            self._project_retarget_audio()
            return
        self._set_audio_disabled(False)
        if kind == 'emb':
            # Встроенная дорожка → возвращаем звук видео, гасим внешнюю озвучку.
            self.selected_audio_ext_path = None
            self._clear_external_audio()
            st = self._audio_streams[ref]
            self.selected_audio_abs_index = st.get('index')
            try:
                self.player.setActiveAudioTrack(ref)
            except Exception:
                pass
            # Инфо-метки (кодек/каналы/битрейт) и аудиоволна — под новую дорожку.
            # prioritize_selection: сперва быстро строим волну на выделенном
            # отрезке, полный файл досчитывается следом в фоне.
            self._update_audio_info_labels(st)
            self._start_waveform(self.actual_source_file, st.get('index'), prioritize_selection=True)
        else:
            # Внешний файл озвучки → играет отдельный синхронный плеер.
            self.selected_audio_abs_index = None
            self.selected_audio_ext_path = ref
            self._set_external_audio(ref)
            self._update_audio_info_labels(self._probe_audio_stream(ref))
            # Волну строим из самого файла озвучки (единственная дорожка).
            self._start_waveform(ref, None, prioritize_selection=True)
        # Клипы этого файла в проекте — тем же звуком (просмотр и сборка).
        self._project_retarget_audio()

    def _update_audio_info_labels(self, ainfo):
        """Обновляет метки «кодек/каналы» и «битрейт» под выбранную аудиодорожку
        (встроенную или внешний файл озвучки)."""
        if ainfo:
            codec_a = (ainfo.get('codec_name') or '?').upper()
            self.lbl_astream.setText(f"{codec_a} {_api._fmt_channels(ainfo)}")
            self.lbl_abitrate.setText(self._fmt_bitrate(ainfo))
        else:
            self.lbl_astream.setText("—")
            self.lbl_abitrate.setText("—")

    def _probe_audio_stream(self, path):
        """Возвращает первую аудиодорожку внешнего файла озвучки (для инфо-меток).
        Лёгкий ffprobe; при ошибке — None (метки покажут «—»)."""
        try:
            cmd = [_api.FFPROBE, "-v", "error", "-select_streams", "a:0",
                   "-show_entries", "stream=codec_name,channels,bit_rate,"
                   "channel_layout:stream_tags=BPS,BPS-eng",
                   "-of", "json", str(path)]
            r = _api.subprocess.run(cmd, capture_output=True, text=True,
                               encoding="utf-8", errors="replace",
                               creationflags=_api.CREATE_NO_WINDOW, timeout=15)
            if r.returncode == 0:
                data = _api.json.loads(r.stdout or "{}")
                streams = data.get('streams') or []
                if streams:
                    return streams[0]
        except Exception:
            pass
        return None

    def _set_audio_disabled(self, on: bool) -> None:
        """Включает/выключает звук превью по пункту «Нет»."""
        on = bool(on)
        if _audio_is_off(self) == on:
            return
        self.audio_disabled = on
        if getattr(self, "_snd_detached", False):
            return      # просмотр проекта: звук играет свой тракт (project_sound)
        try:
            route_player_audio(self.player, None if on else self.audio_output)
        except Exception:
            pass

    def _add_audio_off_entry(self) -> None:
        """Пункт «Нет» в конце списка дорожек (если звук у файла вообще есть)."""
        if not self._audio_entries:
            return
        self.cmb_audio.addItem(_api.get_icon('fa5s.volume-mute'), AUDIO_OFF_LABEL)
        self._audio_entries.append(('none', None))

    def _external_audio_insert_at(self) -> int:
        """Куда вставить новый файл озвучки: перед пунктом «Нет»."""
        for i, (kind, _ref) in enumerate(self._audio_entries):
            if kind in ('none', 'more'):
                return i
        return len(self._audio_entries)

    def _add_audio_more_entry(self) -> None:
        """«Показать другие файлы в папке…» — последним пунктом, если поиск
        озвучки что-то отложил (см. _scan_external_audio)."""
        hidden = getattr(self, "_audio_ext_hidden", None)
        if not hidden:
            return
        if not self._audio_entries:
            # У файла нет своего звука: плейсхолдер «— нет —» и значит «Нет».
            self._audio_entries.append(('none', None))
        self.cmb_audio.addItem(_api.get_icon('fa5s.folder-open'),
                               MORE_FILES_LABEL.format(len(hidden)))
        self._audio_entries.append(('more', None))

    def _external_audio_label(self, path):
        """Подпись внешней озвучки. Файл из подпапки — вместе с её путём
        («Eng Sound / файл.mka»): по папке обычно и видно, чья это озвучка."""
        base = _api.os.path.basename(str(path))
        src = self._tracks_file()
        if not src:
            return base
        try:
            rel = _api.os.path.relpath(_api.os.path.dirname(str(path)),
                                       _api.os.path.dirname(str(src)))
        except (ValueError, TypeError):
            return base
        if rel in (".", "") or rel.startswith(".."):
            return base
        return f"{rel.replace(_api.os.sep, ' / ')} / {base}"

    def _fill_audio_combo(self):
        """Список аудиодорожек: встроенные, внешние файлы, «Нет» и «ещё»."""
        self.cmb_audio.clear()
        self._audio_entries = []
        for i, s in enumerate(self._audio_streams):
            self.cmb_audio.addItem(self._track_label(s, i, "Аудио", total=len(self._audio_streams)))
            self._audio_entries.append(('emb', i))
        for p in self._audio_ext:
            self.cmb_audio.addItem(self._external_audio_label(p))
            self._audio_entries.append(('ext', p))
        if not self._audio_entries:
            self.cmb_audio.addItem("— нет —")
        self._add_audio_off_entry()
        self._add_audio_more_entry()
        self.cmb_audio.setEnabled(len(self._audio_entries) > 1)

    def _expand_external_audio(self):
        """«Показать другие файлы» у звука: отложенные файлы — в список, выбор
        остаётся на той дорожке, что играет сейчас."""
        hidden = getattr(self, "_audio_ext_hidden", None) or []
        self._audio_ext_hidden = []
        for p in hidden:
            if p not in self._audio_ext:
                self._audio_ext.append(p)
        sel = getattr(self, "_audio_sel_entry", None)
        self._loading_tracks = True
        try:
            self._fill_audio_combo()
            if sel is not None and sel in self._audio_entries:
                self.cmb_audio.setCurrentIndex(self._audio_entries.index(sel))
        finally:
            self._loading_tracks = False

    def _reopen_audio_popup(self):
        cmb = getattr(self, "cmb_audio", None)
        if cmb is None or not cmb.isEnabled() or not cmb.isVisible():
            return
        try:
            cmb.showPopup()
        except Exception:
            pass

    # Слова в названии папки с озвучкой: Rus Sound, Eng Sound [Studio], Audio,
    # Dub, Озвучка, Звук…
    _AUDIO_FOLDER_WORDS = ('sound', 'audio', 'dub', 'voice', 'звук', 'озвуч', 'аудио')

    def _scan_external_audio(self, src):
        """Внешняя озвучка рядом с видео и в подпапках (до 3 уровней) — как у
        субтитров. Сразу в список: файлы, чьё имя совпадает с видео без тегов в
        скобках (media_name_key), и единственный звуковой файл папки озвучки
        (Rus Sound, Audio, Озвучка…) — у фильма с переводом имя бывает своё.
        Остальное (папка озвучки на весь сезон, чужие mp3 рядом) откладывается
        в self._audio_ext_hidden — его открывает «Показать другие файлы…»."""
        found, self._audio_ext_hidden = self._external_audio_files(src)
        return found

    def _external_audio_files(self, src):
        """(сразу в список, отложенные) для _scan_external_audio — без записи
        в состояние вкладки: зовётся и из потока разбора файлов дек."""
        found, hidden, folders = [], [], {}
        try:
            base = _api.os.path.dirname(str(src))
            if not base or not _api.os.path.isdir(base):
                return [], []
            own = _api.os.path.normcase(_api.os.path.abspath(str(src)))
            key = media_name_key(src)
            seen = 0
            for root, dirs, files in _api.os.walk(base):
                rel_dir = root[len(base):].lstrip(_api.os.sep)
                depth = rel_dir.count(_api.os.sep) + (1 if rel_dir else 0)
                if depth >= 3:
                    dirs[:] = []
                # Папка озвучки — подпапка самого видео (Rus Sound/Студия/…), а
                # не «Rus Sound» соседнего фильма в его собственной папке.
                segs = [s.lower() for s in rel_dir.split(_api.os.sep) if s]
                audio_dir = bool(segs) and any(w in segs[0] for w in self._AUDIO_FOLDER_WORDS)
                for fn in files:
                    if _api.os.path.splitext(fn)[1].lower() not in self._AUDIO_EXTS:
                        continue
                    p = _api.os.path.join(root, fn)
                    if _api.os.path.normcase(_api.os.path.abspath(p)) == own:
                        continue
                    seen += 1
                    if names_relate(media_name_key(fn), key):
                        found.append(p)
                    elif audio_dir:
                        folders.setdefault(root, []).append(p)
                    else:
                        hidden.append(p)
                if seen >= 500:
                    break
            for paths in folders.values():
                (found if len(paths) == 1 else hidden).extend(paths)
        except Exception:
            pass
        return self._sort_external_subs(found, src), self._sort_external_subs(hidden, src)

    def _ensure_ext_audio_player(self):
        if self._ext_audio_player is None:
            self._ext_audio_player = _api.QMediaPlayer()
            self._ext_audio_output = prime_disconnect_notify(_api.QAudioOutput())
            self._ext_audio_player.setAudioOutput(self._ext_audio_output)
            self._ext_audio_player.mediaStatusChanged.connect(
                self._on_ext_audio_status)
        return self._ext_audio_player

    def _set_external_audio(self, path):
        if not path or not _api.os.path.exists(path):
            return
        p = self._ensure_ext_audio_player()
        try:
            self.audio_output.setMuted(True)   # глушим звук видео
        except Exception:
            pass
        try:
            self._ext_audio_output.setVolume(self._output_volume())
        except Exception:
            pass
        self._ext_audio_active = True
        self._ext_audio_sync_pending = True
        p.setSource(_api.QUrl.fromLocalFile(str(path)))

        # Точную синхронизацию делаем по событию загрузки (_on_ext_audio_status).

    def _on_ext_audio_status(self, status):
        """Первая синхронизация озвучки с видео — ОДИН раз после загрузки.

        Раньше она срабатывала на каждый BufferedMedia, а её же setPosition
        снова запускает буферизацию: плеер озвучки перематывался по кругу
        (70 раз за 3 с), позиция шла, а звук так и не начинался —
        после перемотки аудио-конвейеру нужно ~0.4 с на раскрутку."""
        if not self._ext_audio_active or self._ext_audio_player is None:
            return
        if not getattr(self, "_ext_audio_sync_pending", False):
            return
        if status in (_api.QMediaPlayer.MediaStatus.LoadedMedia,
                      _api.QMediaPlayer.MediaStatus.BufferedMedia):
            self._ext_audio_sync_pending = False
            try:
                self._ext_audio_player.setPosition(self.player.position())
                if (self.player.playbackState()
                        == _api.QMediaPlayer.PlaybackState.PlayingState):
                    self._ext_audio_player.play()
                else:
                    self._ext_audio_player.pause()
            except Exception:
                pass

    def _ext_audio_seek(self, ms):
        if self._ext_audio_active and self._ext_audio_player is not None:
            try:
                self._ext_audio_player.setPosition(int(max(0, ms)))
            except Exception:
                pass

    def _ext_audio_set_state(self, playing):
        if not self._ext_audio_active or self._ext_audio_player is None:
            return
        if playing and getattr(self, "_snd_active", False):
            playing = False             # просмотр проекта: озвучку играет тракт
        try:
            self._ext_audio_player.setPosition(self.player.position())
            if playing:
                self._ext_audio_player.play()
            else:
                self._ext_audio_player.pause()
        except Exception:
            pass

    def _clear_external_audio(self):
        if not getattr(self, "_ext_audio_active", False):
            return
        self._ext_audio_active = False
        self._ext_audio_sync_pending = False
        p = self._ext_audio_player
        if p is not None:
            try: p.pause()
            except Exception: pass
            try: p.setSource(_api.QUrl())
            except Exception: pass
        try:
            self.audio_output.setMuted(False)
        except Exception:
            pass

    @classmethod
    def _path_relates_to_stem(cls, rel_dir, stem):
        """True, если относительный путь подпапки (от папки видео) похож на
        подпапку ИМЕННО этого фильма/серии — по имени сегмента пути или по
        типовому названию папки субтитров. Не считаем «своей» произвольную
        подпапку общего каталога с раздачами — см. _scan_external_subs."""
        if not rel_dir:
            return True
        for seg in rel_dir.replace('\\', '/').split('/'):
            seg_l = seg.lower()
            if seg_l in cls._SUB_FOLDER_NAMES:
                return True
            if stem and (stem in seg_l or seg_l in stem):
                return True
        return False

    def _scan_external_subs(self, src, expanded=False):
        """Ищет внешние файлы субтитров рядом с видео и в подпапках (до 3
        уровней). По умолчанию (expanded=False) включает только «свои»:
        файлы прямо в папке видео + файлы в подпапках самого фильма/серии
        (см. _path_relates_to_stem) — иначе общая папка с чужими раздачами
        (шрифты/сабы десятков разных тайтлов лежат рядом) засоряла список
        посторонними файлами. Отфильтрованные складываются в
        self._sub_ext_hidden — доступны через пункт «Показать другие файлы»
        в списке дорожек (см. _expand_external_subs)."""
        found, self._sub_ext_hidden = self._external_sub_files(src, expanded)
        return found

    def _external_sub_files(self, src, expanded=False):
        """(свои, отложенные) для _scan_external_subs — без записи в состояние
        вкладки: зовётся и из потока разбора файлов дек."""
        found, hidden = [], []
        try:
            base = _api.os.path.dirname(str(src))
            if not base or not _api.os.path.isdir(base):
                return [], []
            stem = _api.os.path.splitext(_api.os.path.basename(str(src)))[0].lower()
            key = media_name_key(src)
            for root, dirs, files in _api.os.walk(base):
                rel_dir = root[len(base):].lstrip(_api.os.sep)
                depth = rel_dir.count(_api.os.sep) + (1 if rel_dir else 0)
                if depth >= 3:
                    dirs[:] = []
                related = expanded or self._path_relates_to_stem(rel_dir, stem)
                for fn in files:
                    if _api.os.path.splitext(fn)[1].lower() in self._SUB_EXTS:
                        p = _api.os.path.join(root, fn)
                        # Имя совпадает с видео без тегов в скобках («Rus Sub/
                        # Фильм.srt», «[Group] Title - 01.ass») — свой файл в
                        # любой подпапке.
                        own = related or names_relate(media_name_key(fn), key)
                        (found if own else hidden).append(p)
                        if len(found) + len(hidden) >= 500:
                            return (self._sort_external_subs(found, src),
                                    self._sort_external_subs(hidden, src))
        except Exception:
            pass
        return self._sort_external_subs(found, src), self._sort_external_subs(hidden, src)

    def _expand_external_subs(self):
        """«Показать другие файлы» — досыпает в cmb_subs файлы, отфильтрованные
        _scan_external_subs как не относящиеся к этому фильму/серии."""
        hidden = getattr(self, "_sub_ext_hidden", None)
        if not hidden:
            return
        self._sub_ext_hidden = []
        for p in hidden:
            if p not in self._sub_ext:
                self._sub_ext.append(p)
        self._populate_track_combos_subs_only()

    def _populate_track_combos_subs_only(self):
        """Перестраивает только cmb_subs (список дорожек субтитров), не трогая
        аудио/сброс текущего показа — используется _expand_external_subs, чтобы
        клик «Показать другие файлы» не гасил уже выбранную дорожку.

        Что восстановить, берём из _sub_sel_entry (последняя РЕАЛЬНО выбранная
        дорожка), а не из текущего пункта комбобокса: «Показать другие файлы» —
        сам пункт списка, и на момент перестройки выбран именно он. Раньше
        отсюда и брали — в итоге восстанавливать было нечего (после раскрытия
        этого пункта в списке уже нет), комбобокс молча вставал на «Выкл», и
        выбор дорожки расходился с тем, что на самом деле показано."""
        cur_kind_ref = getattr(self, "_sub_sel_entry", None)
        self._loading_tracks = True
        try:
            self.cmb_subs.clear()
            self.cmb_subs.addItem("Выкл")
            self._sub_entries = []
            for i, s in enumerate(self._sub_streams):
                self.cmb_subs.addItem(self._track_label(s, i, "Субтитры", total=len(self._sub_streams)))
                self._sub_entries.append(('emb', i))
            for p in self._sub_ext:
                self.cmb_subs.addItem(_api.os.path.basename(p))
                self._sub_entries.append(('ext', p))
            if getattr(self, "_sub_ext_hidden", None):
                self.cmb_subs.addItem(_api.get_icon('fa5s.folder-open'),
                                       f"Показать другие файлы в папке… ({len(self._sub_ext_hidden)})")
                self._sub_entries.append(('more', None))
            self.cmb_subs.setEnabled(len(self._sub_entries) > 0)
            if cur_kind_ref is not None and cur_kind_ref in self._sub_entries:
                self.cmb_subs.setCurrentIndex(self._sub_entries.index(cur_kind_ref) + 1)
        finally:
            self._loading_tracks = False

    @staticmethod
    def _sort_external_subs(paths, src):
        stem = _api.os.path.splitext(_api.os.path.basename(str(src)))[0].lower()

        def key(p):
            name = _api.os.path.splitext(_api.os.path.basename(p))[0].lower()
            match = 0 if (stem and (stem in name or name in stem)) else 1
            return (match, _api.os.path.basename(p).lower())

        return sorted(dict.fromkeys(paths), key=key)

    # ── Кнопки «найти» (внешние аудио/субтитры с ПК) ──────────────────────────
    def find_external_subs(self):
        if not self.actual_source_file:
            return
        start = str(self.actual_source_file.parent)
        fname, _ = _api.QFileDialog.getOpenFileName(
            self, "Выбрать файл субтитров", start,
            "Субтитры (*.srt *.ass *.ssa *.vtt *.sub);;Все файлы (*)")
        if fname:
            self._add_external_sub(_api.os.path.normpath(fname))

    def find_external_audio(self):
        if not self.actual_source_file:
            return
        start = str(self.actual_source_file.parent)
        fname, _ = _api.QFileDialog.getOpenFileName(
            self, "Выбрать аудиофайл (озвучку)", start,
            "Аудио (*.mp3 *.aac *.m4a *.ac3 *.eac3 *.flac *.wav *.opus *.ogg "
            "*.dts *.mka *.wma);;Все файлы (*)")
        if fname:
            self._add_external_audio(_api.os.path.normpath(fname))

    def _add_external_sub(self, path):
        target = ('ext', path)
        if path not in self._sub_ext:
            self._sub_ext.append(path)
            self._loading_tracks = True
            # «Показать другие файлы…», если есть, всегда должен остаться
            # последним пунктом списка — новую дорожку вставляем ПЕРЕД ним,
            # а не просто в конец (иначе выбор «Показать другие» смещался бы).
            more_at = next((i for i, e in enumerate(self._sub_entries)
                            if e[0] == 'more'), None)
            if more_at is None:
                self._sub_entries.append(target)
                self.cmb_subs.addItem(_api.os.path.basename(path))
            else:
                self._sub_entries.insert(more_at, target)
                self.cmb_subs.insertItem(more_at + 1, _api.os.path.basename(path))
            self.cmb_subs.setEnabled(True)
            self._loading_tracks = False
        try:
            idx = self._sub_entries.index(target) + 1   # +1: пункт 0 = «Выкл»
        except ValueError:
            return
        if self.cmb_subs.currentIndex() == idx:
            self.on_sub_track_changed(idx)
        else:
            self.cmb_subs.setCurrentIndex(idx)

    # ── Правка текста субтитров ──────────────────────────────────────────────
    @staticmethod
    def _cues_to_srt(cues):
        def _ts(t):
            return _api.s_to_time(t).replace('.', ',')
        out = []
        for i, (start, end, body) in enumerate(cues, 1):
            out.append(str(i))
            out.append(f"{_ts(start)} --> {_ts(end)}")
            out.append(body)
            out.append("")
        return "\n".join(out)

    def _extract_srt_for_entry(self, kind, ref):
        """Текст произвольной дорожки (self._sub_entries) в виде SRT — не
        трогает текущий выбор в cmb_subs/состояние плеера. Нужен окну правки
        для дорожек без своего стиля (SRT/VTT) и как запасной путь, когда
        события ASS разобрать не удалось."""
        if kind == 'emb':
            src, idx = self.actual_source_file, ref
        else:
            src, idx = ref, 0
            if str(ref).lower().endswith('.srt'):
                try:
                    return _api.read_subtitle_text(ref)
                except Exception:
                    pass
        if not src:
            return None
        tmp = None
        try:
            tf = _api.tempfile.NamedTemporaryFile(delete=False, suffix=".srt")
            tmp = tf.name; tf.close()
            cmd = [_api.FFMPEG, "-y", "-i", str(src), "-map", f"0:s:{idx}", tmp]
            kw = {'creationflags': _api.CREATE_NO_WINDOW} if _api.os.name == 'nt' else {}
            _api.subprocess.run(cmd, stdout=_api.subprocess.DEVNULL,
                           stderr=_api.subprocess.DEVNULL, timeout=60, **kw)
            if _api.os.path.exists(tmp) and _api.os.path.getsize(tmp) > 0:
                with open(tmp, 'r', encoding='utf-8', errors='replace') as f:
                    return f.read()
        except Exception:
            return None
        finally:
            if tmp:
                try: _api.os.remove(tmp)
                except Exception: pass
        return None

    def _entry_is_bitmap(self, kind, ref) -> bool:
        """Дорожка субтитров — картинки (PGS/DVD/DVB), а не текст."""
        try:
            if kind == 'emb':
                codec = (self._sub_streams[ref].get('codec_name') or '').lower()
            elif kind == 'ext':
                codec = _api.os.path.splitext(str(ref))[1].lower().lstrip('.')
            else:
                return False
        except Exception:
            return False
        return codec in self._BITMAP_SUB_CODECS or codec in ('sup', 'idx')

    def _entry_ass_text(self, kind, ref):
        """Исходный ASS дорожки со своими стилями (ASS/SSA/mov_text) для окна
        правки, или None — своего стиля у дорожки нет (SRT/VTT) либо прочитать
        её не удалось."""
        try:
            if kind == 'emb':
                src, idx = self.actual_source_file, ref
                codec = (self._sub_streams[ref].get('codec_name') or '').lower()
            elif kind == 'ext':
                src, idx = ref, 0
                codec = _api.os.path.splitext(str(ref))[1].lower().lstrip('.')
            else:
                return None
        except Exception:
            return None
        if codec not in ('ass', 'ssa', 'mov_text') or not src:
            return None
        path = None
        if kind == 'ext' and codec in ('ass', 'ssa'):
            path = ref
        elif (codec in ('ass', 'ssa') and getattr(self, "_sub_use_ass", False)
              and getattr(self, "_sub_full_ready", True)
              and getattr(self, "_sub_sel_entry", None) == (kind, ref)):
            # Дорожку уже показывает плеер — её .ass извлечён тем же ffmpeg
            # (AssExtractor); второй проход по всему контейнеру долог.
            path = getattr(self, "_ass_path", None)
        if path:
            try:
                return _api.read_subtitle_text(path)
            except Exception:
                pass
        return subtitle_style.extract_ass(src, idx, codec)

    def edit_subtitles(self):
        """«Редактировать субтитры»: выбранная дорожка открывается в окне
        «Создать субтитры» — реплики, тайминг и стиль правятся там же."""
        idx = self.cmb_subs.currentIndex()
        if not (0 < idx <= len(self._sub_entries)) or self._sub_entries[idx - 1][0] == 'more':
            _api.msgbox_information(self, "Субтитры",
                                    "Сначала выберите дорожку субтитров.")
            return
        self.create_subtitles()

    def _sub_entry_info(self, kind, ref):
        """(src, rel_idx, codec) для элемента self._sub_entries или (None, 0, '')."""
        try:
            if kind == 'emb':
                src, idx = self.actual_source_file, ref
                codec = (self._sub_streams[ref].get('codec_name') or '').lower()
                return src, idx, codec
            if kind == 'ext':
                codec = _api.os.path.splitext(str(ref))[1].lower().lstrip('.')
                return ref, 0, codec
        except Exception:
            pass
        return None, 0, ''

    def _fast_subtitles_for_edit(self, kind, ref):
        """Пробует получить (cues, original_ass) для правки без запуска ffmpeg —
        из уже извлечённых дорожек плеера или внешнего текстового файла."""
        src, _idx, codec = self._sub_entry_info(kind, ref)
        if not src:
            return None, None
        if codec in ('ass', 'ssa', 'mov_text'):
            path = None
            if kind == 'ext' and codec in ('ass', 'ssa'):
                path = ref
            elif (getattr(self, "_sub_use_ass", False)
                  and getattr(self, "_sub_full_ready", True)
                  and getattr(self, "_sub_sel_entry", None) == (kind, ref)):
                path = getattr(self, "_ass_path", None)
            if path:
                try:
                    text = _api.read_subtitle_text(path)
                except Exception:
                    text = None
                cues = subtitle_style.edit_cues(text) if text else None
                if cues:
                    return cues, text
        else:
            shown = list(getattr(self, "_sub_cues", None) or [])
            if (shown and getattr(self, "_sub_full_ready", True)
                    and getattr(self, "_sub_sel_entry", None) == (kind, ref)):
                return shown, None
            if kind == 'ext' and str(ref).lower().endswith('.srt'):
                try:
                    srt = _api.read_subtitle_text(ref)
                    cues = _api._parse_srt(srt) if srt else None
                    if cues:
                        return cues, None
                except Exception:
                    pass
        return None, None

    def _set_sub_edit_busy(self, busy, status=""):
        self._sub_edit_busy = bool(busy)
        btn_edit = getattr(self, "btn_edit_subs", None)
        if btn_edit is not None:
            btn_edit.setEnabled(not busy)
        btn_create = getattr(self, "btn_create_subs", None)
        if btn_create is not None:
            has_visual = bool(self.actual_source_file
                              or getattr(self, "is_still_image", False))
            btn_create.setEnabled((not busy) and has_visual)
        try:
            if status:
                self.log_label.setText(status)
                self._report_progress(0, status)
            elif not busy:
                self._report_progress(0, "")
        except Exception:
            pass

    def _cancel_sub_edit_load(self):
        """Отменяет ожидающееся/идущее фоновое извлечение субтитров для правки."""
        self._pending_sub_edit = None
        w = getattr(self, "_sub_edit_worker", None)
        if w is not None:
            try:
                w.done.disconnect()
            except Exception:
                pass
            try:
                w.stop()
            except Exception:
                pass
            self._sub_edit_worker = None
        if getattr(self, "_sub_edit_busy", False):
            self._set_sub_edit_busy(False)

    def _start_sub_edit_worker(self, src, sub_idx, codec, kind, ref, try_ass=True):
        worker = _SubEditLoadWorker(
            src, sub_idx, codec, kind, ref, self._sub_token,
            try_ass=try_ass, parent=self)
        worker.done.connect(self._on_sub_edit_loaded)
        worker.finished.connect(worker.deleteLater)
        self._sub_edit_worker = worker
        self._set_sub_edit_busy(True, "Извлекаю субтитры для редактирования…")
        worker.start()

    def _finish_pending_sub_edit(self, token):
        pending = getattr(self, "_pending_sub_edit", None)
        if pending is None or pending[0] != token:
            return
        self._pending_sub_edit = None
        self._set_sub_edit_busy(False)
        _tok, kind, ref = pending
        if getattr(self, "_sub_sel_entry", None) != (kind, ref):
            return
        cues_arg, original = self._fast_subtitles_for_edit(kind, ref)
        if cues_arg:
            self._open_subtitle_creator(cues_arg, original)
            return
        # Если ASS извлёкся, но разобрать события не вышло — пробуем запасной
        # путь через SRT в фоне, как раньше делал _extract_srt_for_entry.
        src, sub_idx, codec = self._sub_entry_info(kind, ref)
        if (src and codec in ('ass', 'ssa', 'mov_text')
                and getattr(self, "_sub_use_ass", False)):
            self._start_sub_edit_worker(src, sub_idx, codec, kind, ref, try_ass=False)
            return
        _api.msgbox_warning(
            self, "Субтитры",
            "Не удалось получить текст этой дорожки для "
            "редактирования (возможно, это субтитры-картинки).")

    def _on_sub_edit_loaded(self, token, kind, ref, cues, original):
        if getattr(self, "_sub_edit_worker", None) is self.sender():
            self._sub_edit_worker = None
        self._set_sub_edit_busy(False)
        if token != self._sub_token or getattr(self, "_sub_sel_entry", None) != (kind, ref):
            return
        if not cues:
            _api.msgbox_warning(
                self, "Субтитры",
                "Не удалось получить текст этой дорожки для "
                "редактирования (возможно, это субтитры-картинки).")
            return
        self._open_subtitle_creator(cues, original)

    def create_subtitles(self):
        """«Создать субтитры»: окно с репликами (текст+тайминг), стилем и
        позицией на экране. Если в Монтаже выбрана дорожка субтитров (cmb_subs)
        — окно правит ЕЁ (так же открывает её и «Редактировать субтитры»),
        иначе начинаем с чистого листа. Результат — .ass, добавляется как
        внешняя дорожка и сразу выбирается.

        Дорожка со своими стилями (ASS/SSA/mov_text) правится по событиям:
        время, текст и стиль каждой реплики возвращаются в её событие
        (subtitle_style.rebuild_ass), прочие стили и теги файла остаются."""
        if not self.actual_source_file and not getattr(self, "is_still_image", False):
            _api.msgbox_information(self, "Субтитры", "Сначала откройте видео.")
            return
        # Пока пересобирается прокси (смена качества предпросмотра), self.filepath
        # на мгновение указывает на уже удалённый временный файл (см.
        # _on_pb_quality_changed) — второй плеер диалога открыл бы то, чего нет.
        if self.proxy_thread and self.proxy_thread.isRunning():
            _api.msgbox_information(self, "Субтитры",
                               "Дождитесь подготовки превью и повторите.")
            return
        if getattr(self, "_sub_edit_busy", False):
            return
        idx = self.cmb_subs.currentIndex()
        if 0 < idx <= len(self._sub_entries):
            kind, ref = self._sub_entries[idx - 1]
            if kind != 'more' and self._entry_is_bitmap(kind, ref):
                # PGS/DVD — картинки: текста нет, а попытка выгнать дорожку в SRT
                # прогоняет ffmpeg по всему контейнеру и всё равно ничего не даёт.
                _api.msgbox_information(
                    self, "Субтитры",
                    "Выбранная дорожка — субтитры-картинки (PGS/DVD): в ней нет "
                    "текста, поэтому править её нельзя.\n\nПоложите рядом с видео "
                    "текстовые субтитры (.srt/.ass) — они появятся в списке "
                    "дорожек, и их можно будет редактировать. Или выберите "
                    "«Выкл» и создайте субтитры с нуля.")
                return
            if kind != 'more':
                cues_arg, original = self._fast_subtitles_for_edit(kind, ref)
                if cues_arg:
                    self._open_subtitle_creator(cues_arg, original)
                    return
                src, sub_idx, codec = self._sub_entry_info(kind, ref)
                if not src:
                    _api.msgbox_warning(
                        self, "Субтитры",
                        "Не удалось получить текст этой дорожки для "
                        "редактирования (возможно, это субтитры-картинки).")
                    return
                # Если плеер уже извлекает эту же дорожку в фоне (AssExtractor /
                # SubtitleExtractor) — ждём её результат, а не гоняем второй
                # ffmpeg по всему 4K MKV и не вешаем GUI-поток.
                same_sel = getattr(self, "_sub_sel_entry", None) == (kind, ref)
                styled = codec in ('ass', 'ssa', 'mov_text')
                ass_ex = getattr(self, "_ass_extractor", None)
                sub_ex = getattr(self, "_sub_extractor", None)
                if (same_sel and styled and ass_ex is not None
                        and ass_ex.isRunning()
                        and getattr(ass_ex, "token", None) == self._sub_token):
                    self._pending_sub_edit = (self._sub_token, kind, ref)
                    self._set_sub_edit_busy(True, "Извлекаю субтитры для редактирования…")
                    return
                if (same_sel and not styled and sub_ex is not None
                        and sub_ex.isRunning()
                        and getattr(sub_ex, "token", None) == self._sub_token):
                    self._pending_sub_edit = (self._sub_token, kind, ref)
                    self._set_sub_edit_busy(True, "Извлекаю субтитры для редактирования…")
                    return
                self._start_sub_edit_worker(src, sub_idx, codec, kind, ref)
                return
        self._open_subtitle_creator(None, None)

    def _open_subtitle_creator(self, cues_arg, original):
        editing = cues_arg is not None
        # Диапазон — ровно та обрезка, что выделена в Монтаже (current_in/
        # current_out), а не всё видео целиком: превью/таймлайн диалога
        # показывают только его.
        range_start = self.current_in
        range_end = self.current_out if self.current_out > range_start else None
        start_hint = range_start
        try:
            pos = self._ui_time_s()
            if range_end is not None:
                start_hint = max(range_start, min(pos, range_end))
            else:
                start_hint = max(range_start, pos)
        except Exception:
            pass
        # self.filepath — РЕАЛЬНО проигрываемый файл (== actual_source_file, либо
        # H.264-прокси для AV1/пониженного качества, см. create_proxy_for_preview) —
        # тот же путь, что и в основном плеере Монтажа. Диалог держит СВОЙ, второй
        # независимый QMediaPlayer (см. _SubtitlePreview) — если скормить ему сырой
        # AV1-исходник напрямую, QtMultimedia молча не отдаёт ни одного кадра
        # (ровно то, ради чего в самом Монтаже и строится прокси).
        source_path = (self.filepath or self.actual_source_file
                       or getattr(self, "still_image_path", None))
        partial_proxy = bool(getattr(self, "is_proxy_active", False)
                             and getattr(self, "_proxy_partial", False))
        # Звук превью — та же дорожка, что выбрана в Монтаже (cmb_audio), а не
        # дефолтная первая дорожка файла (была жалоба на именно это).
        audio_track_index, audio_ext_path = None, None
        ext_path = getattr(self, "selected_audio_ext_path", None)
        if ext_path:
            audio_ext_path = ext_path
        else:
            aidx = self.cmb_audio.currentIndex()
            if 0 <= aidx < len(self._audio_entries):
                kind, ref = self._audio_entries[aidx]
                if kind == 'emb':
                    audio_track_index = ref

        def ass_preview(cues, original=original):
            # Превью окна рисует libass тот самый .ass, который сохранится, с
            # теми же настройками, что Монтаж (_new_ass_renderer), — реплики в
            # окне выглядят и стоят так же, как потом в Монтаже и экспорте.
            text = self._edited_ass_text(original, cues)
            r = self._new_ass_renderer('ass', text)
            if not r.load_ass_bytes(text.encode('utf-8')):
                r.close()
                return None
            return r

        dlg = _api.SubtitleCreatorDialog(source_path=source_path, cues=cues_arg,
                                    start_hint=start_hint,
                                    range_start=range_start, range_end=range_end,
                                    ignore_media_duration=partial_proxy,
                                    default_style=getattr(self, '_last_subtitle_style', None),
                                    audio_track_index=audio_track_index,
                                    audio_ext_path=audio_ext_path,
                                    title="Редактировать субтитры" if editing else None,
                                    ass_preview=ass_preview,
                                    fps=self._grid.fps if self._grid.valid else 0.0,
                                    parent=self)
        # Диалог декодирует ТОТ ЖЕ файл вторым, независимым QMediaPlayer — на
        # некоторых GPU аппаратный декодер (d3d11va/dxva2, см. video_hw_decode)
        # держит лимит одновременных сессий на кодек, и второй сеанс тогда
        # молча не получает ни одного видеокадра (аудио/позиция при этом
        # тикают нормально — подтверждено логом watchdog'а: NoError, позиция и
        # BufferedMedia в порядке, а кадра нет). stop() освобождает декодер
        # плеера Монтажа на время диалога, не трогая источник/дорожки —
        # позиция и воспроизведение восстанавливаются простым seek()'ом после.
        was_playing = self.player.playbackState() == _api.QMediaPlayer.PlaybackState.PlayingState
        resume_pos_ms = self.player.position()
        try:
            resume_s = self._ui_time_s()     # начало показанного кадра
        except Exception:
            resume_s = resume_pos_ms / 1000.0
        self.player.stop()
        try:
            result = dlg.exec()
        finally:
            # Плеер остался в StoppedState: раньше ему лишь возвращали позицию,
            # и после окна часы Монтажа стояли на кадре 0 (картинка — на месте,
            # а субтитры, плейхед и шаг считались от начала файла). pause()
            # возвращает его на паузу, seek_to — кадр, пин и часы интерфейса.
            try:
                self.player.setPosition(resume_pos_ms)
                self.player.pause()
                self.seek_to(resume_s)
                if was_playing:
                    self.player.play()
            except Exception:
                pass
        accepted = result == _api.QDialog.DialogCode.Accepted
        last_style = dlg.last_style() if accepted else None
        cues = dlg.cues() if accepted else []
        # Диалог — дочерний вкладке: без удаления каждое открытие оставляло бы
        # скрытое окно с тремя живыми QMediaPlayer. deleteLater, а не удаление
        # из Python: деструктор плеера ждёт поток ffmpeg, которому нужен GIL.
        dlg.deleteLater()
        if not accepted:
            return
        # Запоминаем стиль (шрифт/размер/цвет/…), которым закончил работу
        # пользователь — следующее открытие «Создать субтитры» стартует с него
        # (см. default_style выше и save_settings/load_settings). У правки
        # дорожки со своими стилями это стиль её реплики — не запоминаем.
        if original is None:
            try:
                self._last_subtitle_style = last_style
                self.save_settings()
            except Exception:
                pass
        if not cues:
            return
        ass_text = self._edited_ass_text(original, cues)
        suffix = "_edited" if editing else "_created"
        try:
            import app_paths as _app_paths
            subs_folder = (_app_paths.subs_dir()
                           if _api.CONFIG_DIR == _app_paths.config_dir()
                           else _api.CONFIG_DIR)
            _api.os.makedirs(subs_folder, exist_ok=True)
            base = self.actual_source_file.stem if self.actual_source_file else "subs"
            path = _api.os.path.join(subs_folder, f"{base}{suffix}.ass")
            n = 1
            while _api.os.path.exists(path) and _api.os.path.normpath(path) not in self._sub_ext:
                path = _api.os.path.join(subs_folder, f"{base}{suffix}_{n}.ass"); n += 1
            with open(path, 'w', encoding='utf-8') as f:
                f.write(ass_text)
        except Exception as e:
            _api.msgbox_warning(self, "Субтитры", f"Не удалось сохранить: {e}")
            return
        path = _api.os.path.normpath(path)
        # Файл уже был дорожкой, но спрятан под «Показать другие файлы…» —
        # добавляем заново, иначе выбрать было бы нечего.
        if path in self._sub_ext and ('ext', path) not in self._sub_entries:
            self._sub_ext.remove(path)
        self._add_external_sub(path)

    def _add_external_audio(self, path):
        target = ('ext', path)
        if path not in self._audio_ext:
            self._audio_ext.append(path)
            hidden = getattr(self, "_audio_ext_hidden", None)
            if hidden and path in hidden:
                hidden.remove(path)
            # Список собирается заново (файл встаёт перед «Нет», плейсхолдер
            # «— нет —» уходит, счётчик «ещё» верный); выбор пока прежний.
            sel = getattr(self, "_audio_sel_entry", None)
            self._loading_tracks = True
            try:
                self._fill_audio_combo()
                if sel is not None and sel in self._audio_entries:
                    self.cmb_audio.setCurrentIndex(self._audio_entries.index(sel))
            finally:
                self._loading_tracks = False
        try:
            idx = self._audio_entries.index(target)
        except ValueError:
            return
        if self.cmb_audio.currentIndex() == idx:
            self.on_audio_track_changed(idx)
        else:
            self.cmb_audio.setCurrentIndex(idx)

    def _ensure_overlay(self):
        """Лениво создаёт окно-оверлей субтитров и подписывается на Move/Resize
        верхнеуровневого окна (чтобы оверлей следовал за видео)."""
        if self.sub_overlay is None:
            self.sub_overlay = _api.SubtitleOverlay(self.window())
            win = self.window()
            if win is not None and win is not self._overlay_win:
                try:
                    win.installEventFilter(self)
                    self._overlay_win = win
                except Exception:
                    pass
            # Подписки на состояние приложения/фокус окна — ОДИН раз за жизнь
            # вкладки (оверлей может пересоздаваться при смене метода субтитров).
            if not getattr(self, "_overlay_signals_connected", False):
                self._overlay_signals_connected = True
                # Окно поверх всех → прячем, когда приложение неактивно, чтобы текст
                # субтитров не висел поверх других программ при Alt+Tab.
                try:
                    _api.QApplication.instance().applicationStateChanged.connect(
                        self._on_app_state_changed)
                except Exception:
                    pass
                # …и когда активно другое окно приложения (диалог настроек/консоль
                # и т.п.) — иначе субтитры висят поверх него.
                try:
                    _api.QApplication.instance().focusWindowChanged.connect(
                        self._on_focus_window_changed)
                except Exception:
                    pass
        return self.sub_overlay

    def _on_focus_window_changed(self, *args):
        self._position_overlay()

    def _on_app_state_changed(self, state):
        if self.sub_overlay is None:
            return
        if state == _api.Qt.ApplicationState.ApplicationActive:
            self._position_overlay()
        else:
            self.sub_overlay.hide()

    def _position_overlay(self):
        """Подгоняет окно-оверлей под текущую область видео (в окне или в
        полноэкранном режиме) и показывает/прячет его.
        В frame-режиме окна-оверлея нет — субтитры рисует сам холст; здесь лишь
        перерисовываем кадр ASS при изменении геометрии."""
        if self._subs_in_frame:
            if self._sub_use_ass and self._ass is not None:
                try: self._update_subtitle(self._sub_now_s())
                except Exception: pass
            return
        ov = self.sub_overlay
        if ov is None:
            return
        fs = getattr(self, "_fs_window", None)
        if not self._sub_use_overlay or not self.isVisible():
            ov.hide()
            return
        # Если активно другое окно приложения (диалог настроек/консоль и т.п.) —
        # прячем оверлей, чтобы субтитры не висели поверх него.
        try:
            aw = _api.QApplication.activeWindow()
            allowed = {self.window(), fs}
            if aw is not None and aw not in allowed:
                ov.hide()
                return
        except Exception:
            pass
        target = (fs._video if (fs is not None and getattr(fs, "_video", None) is not None)
                  else self.video_widget)
        # Оверлей субтитров — отдельное окно «поверх всех»; его владельцем должно
        # быть то окно, где сейчас видео. Иначе при показе оверлея в полноэкранном
        # режиме Windows вытягивает вперёд окно-владельца (главное окно) и его GUI
        # оказывается поверх видео. Привязываем владельца к текущему окну видео.
        self._reparent_overlay(target.window())
        ov.place_over(target)
        # ASS: подгоняем разрешение рендера под размер оверлея и перерисовываем.
        if self._sub_use_ass and self._ass is not None:
            try:
                self._ass.set_frame_size(ov.width(), ov.height())
                self._update_subtitle(self._sub_now_s())
            except Exception:
                pass
        if not ov.isVisible():
            ov.show()
        ov.raise_()

    def _reparent_overlay(self, owner):
        ov = self.sub_overlay
        if ov is None or owner is None or ov.parent() is owner:
            return
        try:
            flags = ov.windowFlags()
            vis = ov.isVisible()
            ov.setParent(owner, flags)
            ov.setAttribute(_api.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            ov.setAttribute(_api.Qt.WidgetAttribute.WA_TranslucentBackground, True)
            ov.setAttribute(_api.Qt.WidgetAttribute.WA_NoSystemBackground, True)
            ov.setAttribute(_api.Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            if vis:
                ov.show()
        except Exception:
            pass

    def on_sub_track_changed(self, idx):
        if self._loading_tracks:
            return
        # Пункт «Показать другие файлы…» — не дорожка, а команда: досыпать
        # отфильтрованные файлы в список и остаться на прежнем выборе (см.
        # _expand_external_subs / _populate_track_combos_subs_only). Список при
        # этом закрывается — его закрывает сам QComboBox на любом выборе, — но
        # раскрыли его ради того, чтобы ВЫБРАТЬ файл из досыпанных, поэтому
        # открываем снова: иначе после каждого клика приходилось лезть в список
        # заново. Через singleShot — сперва Qt должен закончить текущий выбор.
        if 0 < idx <= len(self._sub_entries) and self._sub_entries[idx - 1][0] == 'more':
            self._expand_external_subs()
            _api.QTimer.singleShot(0, self._reopen_subs_popup)
            return
        # Запоминаем РЕАЛЬНО выбранную дорожку: по ней список восстанавливает
        # выбор при перестроении (см. _populate_track_combos_subs_only).
        self._sub_sel_entry = (self._sub_entries[idx - 1]
                               if 0 < idx <= len(self._sub_entries) else None)
        remember = getattr(self, "_session_remember_tracks", None)
        if remember is not None:
            remember()                  # выбор этого файла — до следующего запуска
        self._cancel_sub_edit_load()
        self._stop_sub_extractor()
        self._stop_ass()
        self._sub_cues = []
        self._sub_use_overlay = False
        self._hide_sub_display()
        self.selected_sub_ext_path = None
        # Панель о файле куска на деке: дорожки — его, а основной плеер стоит
        # на другом файле, и его субтитры не трогаем.
        on_deck = getattr(self, "_deck_tv", None) is not None

        # Пункт 0 = «Выкл» → субтитры выключены.
        if idx <= 0 or (idx - 1) >= len(self._sub_entries):
            if not on_deck:
                try: self.player.setActiveSubtitleTrack(-1)
                except Exception: pass
            return

        kind, ref = self._sub_entries[idx - 1]
        if kind == 'emb':
            sub_i = ref
            src = self._tracks_file()
            try:
                codec = (self._sub_streams[sub_i].get('codec_name') or '').lower()
            except Exception:
                codec = ''
        else:
            # Внешний файл субтитров: извлекаем/рендерим прямо из него (stream 0).
            self.selected_sub_ext_path = ref
            sub_i = 0
            src = ref
            codec = _api.os.path.splitext(ref)[1].lower().lstrip('.')

        is_bitmap = codec in self._BITMAP_SUB_CODECS
        if is_bitmap or not src:
            # Битмап-дорожка (или нет источника). Плееру Qt её НЕ отдаём: он
            # рисует только текст, а картинку PGS Qt 6.12 читает как текст по
            # нулевому указателю и роняет процесс (ffmpegmediaplugin.dll).
            # PGS рисуем сами — из файла дорожек, так что и на деке; DVD/DVB
            # в превью не видны. Внешних файлов битмап-кодеков нет.
            if not on_deck:
                try: self.player.setActiveSubtitleTrack(-1)
                except Exception: pass
            if src and codec in pgs_subtitles.PGS_CODECS:
                self._start_pgs(src, sub_i)
            return

        # Текстовые субтитры → свой рендер; встроенный (с плашкой) гасим.
        if not on_deck:
            try: self.player.setActiveSubtitleTrack(-1)
            except Exception: pass
        self._sub_use_overlay = True
        self._prepare_sub_display()
        self._sub_token += 1
        tok = self._sub_token
        # Запоминаем источник субтитров (для отката ASS→SRT в _on_ass_extracted
        # и быстрой подгрузки окон вокруг плейхеда, пока читается большой файл).
        self._cur_sub_src = src
        self._cur_sub_index = sub_i
        self._cur_sub_codec = codec
        self._cur_sub_post = None
        self._sub_full_ready = (kind != 'emb')
        self._sub_win_spans = []
        self._sub_win_req = None
        around_s = self._sub_now_s() if kind == 'emb' else None

        own_mov_text = codec == 'mov_text' and not self._sub_prog_style(codec)
        if _api.LIBASS_AVAILABLE and (codec in ('ass', 'ssa') or own_mov_text):
            # ASS/SSA → полный стиль и караоке через libass (рендер в фоне после
            # извлечения дорожки в .ass; при неудаче — откат на текстовый SRT).
            # mov_text «как в оригинале» — так же, ASS-копией с холстом по
            # кадру: ровно то, что вшивает экспорт (mov_text_burn_file).
            post = (_api.partial(subtitle_style.fit_canvas_file, src)
                    if own_mov_text else None)
            self._cur_sub_post = post
            self._sub_extract_mode = 'ass' if kind == 'emb' else None
            ex = _api.AssExtractor(src, sub_i, tok, post=post, around_s=around_s)
            ex.partial.connect(self._on_ass_partial)
            ex.done.connect(self._on_ass_extracted)
            ex.finished.connect(lambda e=ex: self._sub_threads.remove(e)
                                if e in self._sub_threads else None)
            self._sub_threads.append(ex)
            self._ass_extractor = ex
            ex.start()
            return

        # Прочие текстовые дорожки (srt/mov_text/webvtt) → чистый текст-оверлей.
        self._sub_extract_mode = 'srt' if kind == 'emb' else None
        ex = _api.SubtitleExtractor(src, sub_i, tok, around_s=around_s)
        ex.partial.connect(self._on_sub_partial)
        ex.done.connect(self._on_sub_cues)
        ex.finished.connect(lambda e=ex: self._sub_threads.remove(e)
                            if e in self._sub_threads else None)
        self._sub_threads.append(ex)
        self._sub_extractor = ex
        ex.start()

    def _reopen_subs_popup(self):
        """Снова раскрывает список дорожек субтитров после «Показать другие
        файлы…»: пользователь раскрывал его, чтобы выбрать файл, а команда
        досыпала их в тот же список."""
        cmb = getattr(self, "cmb_subs", None)
        if cmb is None or not cmb.isEnabled() or not cmb.isVisible():
            return
        try:
            cmb.showPopup()
        except Exception:
            pass

    def _stop_sub_window(self):
        ex = getattr(self, "_sub_win_worker", None)
        if ex is not None:
            for sig in ("partial", "done"):
                try:
                    getattr(ex, sig).disconnect()
                except Exception:
                    pass
            try:
                ex.stop()
            except Exception:
                pass
            self._sub_win_worker = None
        self._sub_win_req = None

    def _stop_sub_extractor(self):
        self._stop_sub_window()
        self._sub_full_ready = True
        self._sub_win_spans = []
        self._sub_extract_mode = None
        ex = getattr(self, "_sub_extractor", None)
        if ex is not None:
            for sig in ("partial", "done"):
                try:
                    getattr(ex, sig).disconnect()
                except Exception:
                    pass
            try:
                ex.stop()
            except Exception:
                pass
            self._sub_extractor = None

    def _stop_ass(self):
        """Останавливает ASS-рендер: таймер, libass, временный .ass и картинку.
        Заодно и показ PGS (_stop_pgs) — картинку субтитров они делят."""
        self._stop_pgs()
        self._stop_sub_window()
        self._sub_use_ass = False
        ex = getattr(self, "_ass_extractor", None)
        if ex is not None:
            for sig in ("partial", "done"):
                try:
                    getattr(ex, sig).disconnect()
                except Exception:
                    pass
            try:
                ex.stop()
            except Exception:
                pass
            self._ass_extractor = None
        t = getattr(self, "_ass_timer", None)
        if t is not None:
            try: t.stop()
            except Exception: pass
        if getattr(self, "_ass", None) is not None:
            try: self._ass.close()
            except Exception: pass
            self._ass = None
        if getattr(self, "_ass_path", None):
            try: _api.os.remove(self._ass_path)
            except Exception: pass
            self._ass_path = None
        vw = getattr(self, "video_widget", None)
        if isinstance(vw, _api.VideoCanvas):
            vw.set_subtitle_image(None)
        ov = getattr(self, "sub_overlay", None)
        if ov is not None:
            ov.set_image(None)

    def _ensure_ass_timer(self):
        if self._ass_timer is None:
            t = _api.QTimer(self)
            t.setInterval(60)   # ~16 к/с — достаточно для плавного караоке
            t.timeout.connect(self._on_ass_tick)
            self._ass_timer = t
        if not self._ass_timer.isActive():
            self._ass_timer.start()

    def _on_ass_tick(self):
        """Перерисовка libass во время воспроизведения (караоке, анимации).

        Время берём ТОЛЬКО через _ui_time_s. Раньше здесь стояла сырая
        player.position(), и это был единственный кусок интерфейса, который
        обходил защиту _ui_pinned_ms: во время беззвучного разбега прогрева
        плеер формально играет, а позиция бежит с отметки на полсекунды
        РАНЬШЕ плейхеда — libass честно рисовал субтитры из прошлого, и они
        вспыхивали на каждый покадровый шаг, а потом пропадали."""
        if not self._sub_use_ass or self._ass is None:
            return
        try:
            if self.player.playbackState() == _api.QMediaPlayer.PlaybackState.PlayingState:
                self._update_subtitle(self._ui_time_s())
        except Exception:
            pass

    def _install_ass_file(self, path):
        """Устанавливает .ass в libass-рендер, закрывая прошлый (частичный)
        рендер и его временный файл. Возвращает True при успехе."""
        old_ass = getattr(self, "_ass", None)
        old_path = getattr(self, "_ass_path", None)
        new_ass = None
        try:
            codec = getattr(self, "_cur_sub_codec", "")
            with open(path, 'r', encoding='utf-8', errors='replace') as f:
                ass_text = f.read()
            new_ass = self._new_ass_renderer(codec, ass_text)
            if not new_ass.load_ass_file(path):
                raise RuntimeError("load_ass_file failed")
        except Exception:
            if new_ass is not None:
                try:
                    new_ass.close()
                except Exception:
                    pass
            try:
                _api.os.remove(path)
            except Exception:
                pass
            return False
        if old_ass is not None:
            try:
                old_ass.close()
            except Exception:
                pass
        if old_path and old_path != path:
            try:
                _api.os.remove(old_path)
            except Exception:
                pass
        # Новый AssRenderer на пустом моменте вернёт changed=False — сбрасываем
        # прошлую картинку субтитров, чтобы старая реплика не залипла на экране.
        vw = getattr(self, "video_widget", None)
        if isinstance(vw, _api.VideoCanvas):
            vw.set_subtitle_image(None)
        ov = getattr(self, "sub_overlay", None)
        if ov is not None:
            ov.set_image(None)
        self._ass = new_ass
        self._ass_path = path
        self._sub_use_ass = True
        self._prepare_sub_display()
        self._ensure_ass_timer()
        self._update_subtitle(self._sub_now_s())
        return True

    def _on_ass_partial(self, token, path, w0, w1):
        if token != self._sub_token or getattr(self, "_sub_full_ready", True):
            if path:
                try:
                    _api.os.remove(path)
                except Exception:
                    pass
            return
        if self.sender() is getattr(self, "_sub_win_worker", None):
            self._sub_win_worker = None
            self._sub_win_req = None
        self._sub_win_spans = [(w0, w1)]
        if path:
            self._install_ass_file(path)

    def _on_ass_extracted(self, token, path):
        if token != self._sub_token:
            if path:
                try: _api.os.remove(path)
                except Exception: pass
            return
        self._sub_full_ready = True
        self._sub_win_spans = []
        self._stop_sub_window()
        if not path:
            # libass-извлечение не удалось → откат на текстовый SRT-оверлей.
            self._stop_ass()
            src = getattr(self, "_cur_sub_src", None) or self.actual_source_file
            sub_i = getattr(self, "_cur_sub_index", -1)
            if sub_i >= 0 and src:
                self._sub_full_ready = False
                self._sub_extract_mode = 'srt'
                ex = _api.SubtitleExtractor(src, sub_i, token, around_s=self._sub_now_s())
                ex.partial.connect(self._on_sub_partial)
                ex.done.connect(self._on_sub_cues)
                ex.finished.connect(lambda e=ex: self._sub_threads.remove(e)
                                    if e in self._sub_threads else None)
                self._sub_threads.append(ex)
                self._sub_extractor = ex
                ex.start()
            else:
                self._finish_pending_sub_edit(token)
            return
        if not self._install_ass_file(path):
            self._stop_ass()
        self._finish_pending_sub_edit(token)

    def _new_ass_renderer(self, codec, ass_text):
        """libass-рендер дорожки (без загруженного трека) — так, как её рисует
        превью Монтажа и вшивает экспорт. Один на Монтаж и окно правки
        субтитров: иначе окно показывало реплики по-своему.

        «Как в программе» поверх ASS — тот же force_style, что получит ffmpeg
        при вшивании (_subtitles_vf): libass применяет его при чтении дорожки.
        Шрифт караоке — у реплик, созданных в «Создать субтитры» стилем по
        умолчанию, и у стиля программы (системным провайдером libass он не
        виден)."""
        overrides = ()
        if codec in ('ass', 'ssa') and self._sub_prog_style(codec):
            res = subtitle_style.play_res(ass_text)
            overrides = _api.prog_sub_force_style(
                res[1], play_res_x=res[0], keep_layout=True).split(",")
        return _api._libass.AssRenderer(
            fonts=[str(_api._karaoke_style.FONT_FILE)],
            style_overrides=overrides)

    @staticmethod
    def _edited_ass_text(original, cues):
        """Текст .ass, который сохранит окно субтитров: правка по событиям
        исходной дорожки ASS или новый файл из реплик."""
        ass_text = subtitle_style.rebuild_ass(original, cues) if original else None
        return ass_text if ass_text is not None else _api._cues_to_ass(cues)

    def _start_pgs(self, src, sub_i):
        """PGS → своё извлечение (PgsExtractor в фоне) и показ картинок дорожки
        через _update_subtitle — тем же путём, что кадры libass."""
        self._prepare_sub_display()
        self._sub_token += 1
        self._cur_sub_src = src
        self._cur_sub_index = sub_i
        self._cur_sub_codec = 'hdmv_pgs_subtitle'
        self._cur_sub_post = None
        self._sub_full_ready = False
        self._sub_win_spans = []
        self._sub_win_req = None
        self._sub_extract_mode = 'pgs'
        ex = _api.PgsExtractor(src, sub_i, self._sub_token, around_s=self._sub_now_s())
        ex.partial.connect(self._on_pgs_partial)
        ex.done.connect(self._on_pgs_extracted)
        ex.finished.connect(lambda e=ex: self._sub_threads.remove(e)
                            if e in self._sub_threads else None)
        self._sub_threads.append(ex)
        self._pgs_extractor = ex
        ex.start()

    def _stop_pgs(self):
        """Снимает показ PGS; саму картинку с экрана убирает _stop_ass."""
        self._sub_use_pgs = False
        ex = getattr(self, "_pgs_extractor", None)
        if ex is not None:
            for sig in ("partial", "done"):
                try:
                    getattr(ex, sig).disconnect()
                except Exception:
                    pass
            try:
                ex.stop()
            except Exception:
                pass
            self._pgs_extractor = None
        self._pgs = None
        self._pgs_key = None

    def _on_pgs_partial(self, token, track, w0, w1):
        if token != self._sub_token or getattr(self, "_sub_full_ready", True):
            return
        if self.sender() is getattr(self, "_sub_win_worker", None):
            self._sub_win_worker = None
            self._sub_win_req = None
        self._sub_win_spans = [(w0, w1)]
        if track is None:
            return
        self._pgs = track
        self._pgs_key = None
        self._sub_use_pgs = True
        self._prepare_sub_display()
        try:
            self._update_subtitle(self._sub_now_s())
        except Exception:
            pass

    def _on_pgs_extracted(self, token, track):
        if token != self._sub_token:
            return
        self._pgs_extractor = None
        self._sub_full_ready = True
        self._sub_win_spans = []
        self._stop_sub_window()
        if track is None:
            return
        self._pgs = track
        self._pgs_key = None
        self._sub_use_pgs = True
        self._prepare_sub_display()
        try:
            self._update_subtitle(self._sub_now_s())
        except Exception:
            pass

    def _show_pgs(self, tgt, pos_s):
        """Картинка PGS в момент pos_s, вписанная в область кадра цели (холст
        дорожки — кадр видео). Перерисовываем, только когда сменилось событие,
        цель или её размер: на каждом тике sync_ui картинка та же."""
        try:
            w, h = tgt.subtitle_area_size()
        except Exception:
            return
        if w <= 0 or h <= 0:
            return
        ev = self._pgs.event_at(pos_s * 1000.0)
        key = (ev, id(tgt), w, h)
        if key == self._pgs_key:
            return
        self._pgs_key = key
        shown = self._pgs.image(ev)
        if shown is None:
            tgt.clear_subtitle()
            return
        arr, x, y, cw, ch = shown
        s = min(w / cw, h / ch)
        ih, iw = int(arr.shape[0]), int(arr.shape[1])
        qimg = _api.QImage(arr.data, iw, ih, iw * 4,
                           _api.QImage.Format.Format_RGBA8888_Premultiplied).copy()
        sw, sh = max(1, round(iw * s)), max(1, round(ih * s))
        if (sw, sh) != (iw, ih):
            qimg = qimg.scaled(sw, sh, _api.Qt.AspectRatioMode.IgnoreAspectRatio,
                               _api.Qt.TransformationMode.SmoothTransformation)
        tgt.set_subtitle_image(qimg, round((w - cw * s) / 2.0 + x * s),
                               round((h - ch * s) / 2.0 + y * s))

    def _on_sub_partial(self, token, cues, w0, w1):
        if token != self._sub_token or getattr(self, "_sub_full_ready", True):
            return
        if self.sender() is getattr(self, "_sub_win_worker", None):
            self._sub_win_worker = None
            self._sub_win_req = None
        spans = getattr(self, "_sub_win_spans", None)
        if spans is None:
            self._sub_win_spans = [(w0, w1)]
        else:
            spans.append((w0, w1))
        if cues:
            merged = {}
            for s, e, body in (self._sub_cues or ()):
                merged[(round(s, 3), round(e, 3), body)] = (s, e, body)
            for s, e, body in cues:
                merged[(round(s, 3), round(e, 3), body)] = (s, e, body)
            self._sub_cues = sorted(merged.values(), key=lambda c: (c[0], c[1]))
        try:
            self._update_subtitle(self._sub_now_s())
        except Exception:
            pass

    def _on_sub_cues(self, token, cues):
        if token != self._sub_token:
            return   # пришёл результат от уже неактуального выбора — игнорируем
        self._sub_full_ready = True
        self._sub_win_spans = []
        self._stop_sub_window()
        self._sub_cues = cues or []
        try:
            self._update_subtitle(self._sub_now_s())
        except Exception:
            pass
        self._finish_pending_sub_edit(token)

    def _maybe_fetch_sub_window(self, pos_s):
        """Пока большой файл ещё дочитывается целиком в фоне, при перемотке за
        пределы уже загруженного окна подтягиваем быстрое окно вокруг pos_s."""
        if getattr(self, "_sub_full_ready", True):
            return
        mode = getattr(self, "_sub_extract_mode", None)
        spans = getattr(self, "_sub_win_spans", None)
        if not mode or not spans:
            return
        pos_s = max(0.0, float(pos_s))
        for w0, w1 in spans:
            if w0 <= pos_s <= max(w0, w1 - 2.0):
                return
        req = getattr(self, "_sub_win_req", None)
        if req is not None and req[0] <= pos_s <= max(req[0], req[1] - 2.0):
            return
        src = getattr(self, "_cur_sub_src", None)
        sub_i = getattr(self, "_cur_sub_index", -1)
        if not src or sub_i < 0:
            return
        self._stop_sub_window()
        tok = self._sub_token
        self._sub_win_req = (max(0.0, pos_s - 10.0), pos_s + 30.0)
        if mode == 'ass':
            ex = _api.AssExtractor(src, sub_i, tok,
                                   post=getattr(self, "_cur_sub_post", None),
                                   around_s=pos_s, window_only=True)
            ex.partial.connect(self._on_ass_partial)
        elif mode == 'pgs':
            ex = _api.PgsExtractor(src, sub_i, tok,
                                   around_s=pos_s, window_only=True)
            ex.partial.connect(self._on_pgs_partial)
        else:
            ex = _api.SubtitleExtractor(src, sub_i, tok,
                                        around_s=pos_s, window_only=True)
            ex.partial.connect(self._on_sub_partial)
        ex.finished.connect(lambda e=ex: self._sub_threads.remove(e)
                            if e in self._sub_threads else None)
        self._sub_threads.append(ex)
        self._sub_win_worker = ex
        ex.start()

    def _subtitle_at(self, pos_s):
        for start, end, body in self._sub_cues:
            if start <= pos_s <= end:
                return body
            if start > pos_s:
                break
        return ""

    def _update_subtitle(self, pos_s):
        if not getattr(self, "_sub_full_ready", True):
            self._maybe_fetch_sub_window(pos_s)
        # Цель показа: сам холст (frame-режим) или окно-оверлей (overlay-режим).
        tgt = self.video_widget if self._subs_in_frame else self.sub_overlay
        if tgt is None or not hasattr(tgt, "set_subtitle_text"):
            return
        if self._sub_use_pgs and self._pgs is not None:
            self._show_pgs(tgt, pos_s)
            return
        if self._sub_use_ass and self._ass is not None:
            try:
                w, h = tgt.subtitle_area_size()
            except Exception:
                return
            if w <= 0 or h <= 0:
                return
            try:
                self._ass.set_frame_size(w, h)
                arr, ax, ay, changed = self._ass.render(pos_s * 1000.0)
            except Exception:
                arr = None
                changed = True
            # libass говорит, изменилась ли картинка с прошлого рендера — если нет,
            # то, что уже на экране, всё ещё актуально: не гоняем QImage-копию и
            # перерисовку виджета впустую на каждый тик sync_ui (12.5 раз/сек).
            if not changed:
                return
            if arr is None:
                tgt.clear_subtitle()
            else:
                ih, iw = int(arr.shape[0]), int(arr.shape[1])
                qimg = _api.QImage(arr.data, iw, ih, iw * 4,
                              _api.QImage.Format.Format_RGBA8888_Premultiplied).copy()
                tgt.set_subtitle_image(qimg, ax, ay)
            return
        if self._sub_use_overlay:
            tgt.set_subtitle_text(self._subtitle_at(pos_s))

        # Субтитры выключены — ничего не рисуем (очистка уже сделана при смене
        # дорожки через _hide_sub_display), чтобы не дёргать перерисовку.

    def _apply_active_tracks(self, *args):
        """tracksChanged: применяет выбор из комбобоксов, когда плеер обнаружил дорожки."""
        try:
            ai = self.cmb_audio.currentIndex()
            if ai is not None and ai >= 0:
                self.player.setActiveAudioTrack(ai)
        except Exception:
            pass
        # Субтитры плеер Qt не показывает никогда, как в on_sub_track_changed:
        # текстовые рисует свой рендер (включённые и в плеере легли бы вторым
        # слоем), PGS — pgs_subtitles. Картиночную дорожку плееру отдавать
        # нельзя: Qt 6.12 читает её как текст и роняет процесс, а выбор
        # дорожки восстанавливается ещё до загрузки файла (session_state).
        try:
            self.player.setActiveSubtitleTrack(-1)
        except Exception:
            pass

    def _subtitles_vf(self, src, ext_sub=None, burn_idx=-1, streams=None, sub_style_choice=None):
        """Фильтр ffmpeg `subtitles=…` для вшивания выбранной дорожки, или None.
        streams — дорожки субтитров src, если это не открытый файл (кусок
        проекта из другого файла); burn_idx — номер среди них.

        Одно место на оба пути экспорта: собственную перекодировку Монтажа
        (_execute_cut) и «перекодировать настройками «Обработки»» (там тот же
        фильтр уезжает в ProcessWorker, см. _execute_cut_and_process).

        libass рендерит ASS со всеми стилями; для родных ШРИФТОВ извлекаем
        вложенные attachments контейнера и отдаём их через :fontsdir."""
        if ext_sub:
            esc = self._escape_filter_path(ext_sub)
            # Внешний SRT/VTT может быть в cp1251: без charenc ffmpeg читает
            # его как UTF-8 и вшивает «�» вместо кириллицы.
            try:
                charenc = _api.subtitle_text_encoding(ext_sub)
            except Exception:
                charenc = ""
            vf = f"subtitles={esc}" + (f":charenc={charenc}" if charenc else "")
            sub_codec = _api.os.path.splitext(ext_sub)[1].lower().lstrip('.')
        else:
            if burn_idx is None or burn_idx < 0:
                return None
            esc = self._escape_filter_path(src)
            vf = f"subtitles={esc}:si={burn_idx}"
            try:
                sub_codec = ((self._sub_streams if streams is None else streams)[burn_idx]
                             .get('codec_name') or '').lower()
            except Exception:
                sub_codec = ''
        native_styled = sub_codec in ('ass', 'ssa')
        apply_prog_style = self._sub_prog_style(sub_codec, choice=sub_style_choice)
        if not apply_prog_style and not ext_sub and sub_codec == 'mov_text':
            # Оригинальный mov_text: его шрифт задан в пикселях кадра, а ffmpeg
            # сам ставит холст 384×288 — выходили субтитры в полэкрана. Вшиваем
            # ASS-копию с холстом по размеру видео (subtitle_style).
            fixed = subtitle_style.mov_text_burn_file(src, burn_idx)
            if fixed:
                vf = f"subtitles={self._escape_filter_path(fixed)}"
        if apply_prog_style:
            # Караоке-вид — РОВНО как в превью Монтажа (_paint_subtitle считает
            # пиксели по тем же правилам libass). Текстовые субтитры ffmpeg
            # рендерит на холсте 384×288 и масштабирует до кадра, поэтому кегль
            # в долях кадра один на любом разрешении. У ASS холст свой — кегль
            # пересчитывается на его PlayResY, иначе на холсте 1080 текст вышел
            # бы вчетверо мельче. Превью берёт тот же force_style (см.
            # _on_ass_extracted), поэтому вид в плеере и в файле один.
            # Раскладка у ASS/SSA — своя, как в оригинале (keep_layout).
            res = (self._ass_play_res(src, ext_sub, burn_idx)
                   if native_styled else None) or (None, None)
            style = _api.prog_sub_force_style(res[1], play_res_x=res[0],
                                              keep_layout=native_styled)
            vf += f":force_style='{style}'"
        fonts_dir = self._subtitle_fonts_dir(src)
        if fonts_dir:
            fesc = self._escape_filter_path(fonts_dir)
            vf += f":fontsdir={fesc}"
        return vf

    def _sub_prog_style(self, codec, choice=None):
        """Рисовать ли дорожку с кодеком codec стилем программы — одно правило
        на превью и вшивание. Выбор «Стиль вшитых субтитров» (cmb_sub_style):
          0 Авто      — стиль программы для SRT/VTT/mov_text, у ASS/SSA свой;
          1 Программа — стиль программы даже поверх ASS/SSA;
          2 Оригинал  — свой стиль у ASS/SSA/mov_text. У SRT/VTT своего стиля
                        нет вовсе — им стиль программы.
        Стиль программы — как у караоке в генерации паков (prog_sub_force_style)."""
        if choice is None:
            try:
                choice = int(self.cmb_sub_style.currentIndex())
            except Exception:
                choice = 0
        else:
            choice = int(choice)
        codec = (codec or '').lower()
        if choice == 1:
            return True
        if choice == 2:
            return codec not in ('ass', 'ssa', 'mov_text')
        return codec not in ('ass', 'ssa')

    def _on_sub_style_changed(self, _idx):
        """Смена «Стиль вшитых субтитров» — превью перерисовывает дорожку так,
        как её теперь вшьёт экспорт."""
        idx = self.cmb_subs.currentIndex()
        if self._loading_tracks or not (0 < idx <= len(self._sub_entries)):
            return
        self.on_sub_track_changed(idx)

    def _ass_play_res(self, src, ext_sub=None, burn_idx=-1):
        """(PlayResX, PlayResY) дорожки ASS/SSA для вшивания (None — не прочитать)."""
        text = None
        if ext_sub:
            try:
                text = _api.read_subtitle_text(ext_sub)
            except Exception:
                text = None
        elif burn_idx is not None and burn_idx >= 0:
            if (getattr(self, "_sub_use_ass", False)
                    and getattr(self, "_sub_full_ready", True)
                    and getattr(self, "_sub_sel_entry", None) == ('emb', burn_idx)
                    and str(src) == str(self.actual_source_file)
                    and getattr(self, "_ass_path", None)):
                try:
                    text = _api.read_subtitle_text(self._ass_path)
                except Exception:
                    text = None
            if text is None:
                text = subtitle_style.extract_ass(src, burn_idx)
        return subtitle_style.play_res(text) if text else None

    def _subtitle_fonts_dir(self, src):
        """Папка шрифтов для вшивания: вложенные шрифты контейнера (родные
        стили ASS) плюс шрифт караоке — им рисуется стиль программы и он же
        стиль «Создать субтитры» по умолчанию. ffmpeg принимает одну папку,
        поэтому шрифт караоке кладётся к извлечённым."""
        karaoke_font = _api._karaoke_style.FONT_FILE
        fonts_dir = self._extract_subtitle_fonts(src)
        if not fonts_dir:
            return str(karaoke_font.parent)
        target = _api.os.path.join(fonts_dir, karaoke_font.name)
        if not _api.os.path.exists(target):
            try:
                _api.shutil.copyfile(str(karaoke_font), target)
            except Exception:
                pass
        return fonts_dir

    def _burn_subs_spec(self, src, in_s):
        """Описание вшивания субтитров для вкладки «Обработка», или None.

        Возвращает {'vf': <фильтр subtitles=…>, 'src_offset': <секунды>}.

        `src_offset` — это разница между временем ИСХОДНИКА и временем
        фильтрграфа у ProcessWorker. Он режет отрезок быстрым входным
        pre-seek'ом (см. _trim_seek_args), а входной seek обнуляет тайминги в
        своей точке — фильтр же subtitles ищет реплики по времени САМОГО файла
        субтитров. Без поправки текст уехал бы на (in_s − PRESEEK) секунд.
        Саму поправку накладывает ProcessWorker (setpts вокруг фильтра): только
        он знает, какой pre-seek выбрал."""
        vf = self._subtitles_vf(src, self.selected_sub_ext_path,
                                self.cmb_subs.currentIndex() - 1)
        if not vf:
            return None
        return {'vf': vf, 'src_in': float(max(0.0, in_s))}

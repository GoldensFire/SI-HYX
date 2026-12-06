# Анализ портативности SI-HYX и стратегия миграции при обновлении

Дата: 6 декабря 2026. Версия анализа: `0.7.3` (по исходному коду репозитория, без изменения рабочего кода).

---

## 1. Короткий вердикт

**Сделать SI-HYX по-настоящему портативным — реально и архитектурно удобно.** Уже сейчас у программы есть сильный фундамент:
- сборка идёт через `PyInstaller` в режиме **`onedir`** (`SI-HYX.spec`, `exclude_binaries=True`) — при запуске **не** распаковывается `_MEIxxxxx` в `%TEMP%`;
- программа **ничего не пишет в реестр Windows** (`winreg` используется только на чтение списка видеокарт и шрифтов);
- основные бинарники (`bin/`: `ffmpeg`, `ffprobe`, `yt-dlp`, `deno`, `libass`) и базовые ONNX-модели (`models/`: LaMa, RMBG, DyHiT) уже живут рядом с `SI-HYX.exe`;
- встроенный апдейтер (`si_hyx_parts/main/self_updater.py`) зеркалирует только `_internal/`, а корень папки обновляет слиянием — значит папка с данными рядом с `.exe` (например, `data/`) **не будет удалена** при автообновлении.

**Однако сейчас программа НЕ портативна:** пользовательские данные, базы, кэши, модели и временные файлы размазаны минимум по **8 разным местам в системе** (`%APPDATA%`, `%USERPROFILE%`, `%USERPROFILE%\.cache`, `%LOCALAPPDATA%`, `%TEMP%`, Планировщик задач Windows), а часть функций опирается на сторонние системные компоненты и непереносимые пути.

**Честная граница («0 байт в системе» vs «практичная портативность»):**
- **~95% всего следа** (настройки, ключи API, куки, база Shikimori, SiQuester, проекты Монтажа, кэши постеров/медиа/сабов, модели OCR/Караоке/Монтажа, кэши `yt-dlp`/`deno`/`HuggingFace`/`PyTorch`/`QML`, а при желании и временные файлы) **можно полностью замкнуть внутри `<папка_программы>\data\`**.
- **Оставшиеся ~5% — неизбежные ограничения Windows и внешних инструментов:**
  1. **Playwright** (`Alloha` и прямой загрузчик `VK`) запускает системный Edge/Chrome (`channel="msedge"/"chrome"`). На Windows 10/11 Edge есть почти везде, но полная автономность без него потребовала бы тащить свой Chromium (~350 МБ).
  2. **Изолированные Python `venv`** для Chiptune / AI-Караоке / DirectML создаются через системный `uv venv` и содержат **жёсткие абсолютные пути** в `pyvenv.cfg` и `Scripts\*.exe` — при переносе на другой диск/флешку такой `venv` ломается. Для переноса его нужно заменить на relocatable standalone Python.
  3. **Внутренние следы самой Windows**, на которые не влияет ни одна программа: Prefetch/Amcache, история диалогов выбора файла (`ComDlg32` MRU в реестре), кэш шейдеров драйвера видеокарты (Direct3D/Vulkan), кэш иконок панели задач.
  4. **Физические ограничения флешек и облаков:** сама сборка `v0.7.3` весит **1,91 ГБ**, бюджет кэшей генератора — до **10 ГБ**, база и AI-модели — ещё **0,5–5+ ГБ**. На флешке с FAT32 (лимит файла 4 ГБ, медленный I/O, износ флеш-памяти) или в папке `Рабочий стол / Документы` под **OneDrive** бездумный перенос всех кэшей и `tmp` внутрь папки программы создаст серьёзные проблемы.

---

## 2. Полная карта текущего следа в системе

Ниже — все места вне папки программы, куда сейчас пишет SI-HYX или его дочерние процессы.

### 2.1. Основная папка настроек и баз — `%APPDATA%\unified_media_tool\`

Определена в `config.py:393-409` (на не-Windows `~/.unified_media_tool`, при ошибке записи — `%TEMP%\unified_media_tool`). Причём в автономных/headless-модулях логика **продублирована с разными фолбэками** (4 разных пути):
- `config.py:394`, `montage_handoff.py:27`, `photo_handoff.py:21`, `si_hyx_parts/montage_tool/inspection.py:234` → `%APPDATA%\unified_media_tool`
- `animepack.py:104`, `animepack_api.py:63`, `media_cache.py:19` → `~/.unified_media_tool` (если `config` не импортирован)
- `cover_cache.py:50`, `poster_cache.py:32` → `~/.si-hyx` (если `config` не импортирован)
- `sub_search.py:24` → `~` (корень домашней папки!)

Что реально создаётся внутри `CONFIG_DIR`:

| Файл / папка | Где задано в коде | Назначение | Типичный размер / лимит |
|---|---|---|---|
| `settings.json`, `.bak`, `.1`..`.5`, `.<pid>.tmp` | `config.py:409`, `si_hyx_parts/utils/settings_store.py` | Все настройки, ключи API (Gemini, ElevenLabs, SubDL, OpenSubtitles + пароль, SubSource, TSDB, Jimaku, AnimeLIB, TMDB, Pixiv, Cloudflare, Gelbooru), шаблоны генератора | ~50–500 КБ |
| `cookies.txt`, `cookies_{youtube,instagram,tiktok,bilibili}.txt` | `config.py:500-506` | Сессионные cookies пользователя для yt-dlp и VK | десятки КБ |
| `editor_settings.json`, `montage_project.json`, `subtitle_presets.json` | `edit_tab_base.py:103,106,731` | Настройки, сессия, текущий проект и пресеты субтитров «Монтажа» | десятки–сотни КБ |
| `shapes/shape_*.png` | `si_hyx_parts/edit_tab/project_shapes.py:32` | Одноцветные PNG-плашки фигур (их абсолютные пути пишутся в проект!) | несколько КБ |
| `*_edited.ass`, `*_created.ass`, `*_sync.srt/.ass` | `si_hyx_parts/edit_tab/tracks.py:1247`, `subtitle_sync.py:267` | Отредактированные и синхронизированные дорожки субтитров | десятки–сотни КБ |
| `montage_ai_projects.json`, `photo_ai_images.json` | `montage_handoff.py:32`, `photo_handoff.py:26` | Журналы передачи проектов и картинок от агента/MCP во вкладки | несколько КБ |
| `gemini_usage.json`, `skipped_update.txt` | `gemini_usage.py:29`, `si_hyx_parts/main/window_updates.py:360` | Счётчик квот Gemini, пропущенная версия автообновления | несколько КБ |
| `console.log` (+3 ротации по 4 МБ), `crash.log` | `diagnostic_logging.py:71`, `si_hyx_parts/main/unified_window.py:1147` | Журналы работы и падений | до ~20 МБ |
| `animepack_shikimori_db.json` + `.memo.sqlite` (+ `-wal`/`-shm`) | `animepack.py:281`, `si_hyx_parts/animepack/db_memo_sqlite.py:163` | Основная база Shikimori и мемоизация API-запросов | **270–500+ МБ** |
| `db_panel_snapshot/*.jsonl`, `catalog_levels.json` | `si_hyx_parts/animepack_tab/db_snapshot.py:30`, `catalog_levels.py:30` | Снимки таблиц базы и предрасчитанные уровни | десятки МБ |
| `animepack_amq_library.json`, `animepack_anisong.sqlite`, `animepack_frames_used.json`, `animepack_episode_sources.json`, `karaoke_mugen_index.json` | `animepack_api.py:105`, `anisong_cache.py:24`, `animepack.py:271`, `episode_suitability.py:32`, `karaoke_catalog.py:37` | База песен AMQ/AnisongDB, история кадров, память источников отрывков, индекс Karaoke Mugen | десятки МБ |
| `animepack_posters/` | `poster_cache.py:36,42` | Кэш исходных обложек и портретов | **лимит 5120 МБ (5 ГБ)** |
| `animepack_media/` | `media_cache.py:22,25` | Кэш готовых AVIF-постеров | **лимит 5120 МБ (5 ГБ)** |
| `animepack_covers/` | `cover_cache.py:53,62` | Кэш поиска и хромы каверов | **лимит 256 МБ** |
| `shikimori_covers/`, `thumb_cache/` | `shikimori_tab.py:70`, `widgets.py:89` | Кэш миниатюр ShikimoriHYX и ленты последних файлов | десятки–сотни МБ |
| `sub_search/corpus.sqlite` (+ `-wal`/`-shm`) | `sub_search.py:26-27`, `si_hyx_parts/sub_search/corpus.py:67` | SQLite-корпус английских субтитров для «Поиска по сабам» | десятки–сотни МБ |
| `generation_logs/`, `partial_packs/`, `manga_db_refresh/` | `run_log.py:25`, `emergency_package.py:105`, `tools/manga_db_refresh.py:91` | Логи генераций, аварийные `.siq`, служебные дампы | единицы–сотни МБ |

### 2.2. Корень домашней папки пользователя — `%USERPROFILE%\`

Вкладка **SiQuesterHYX** вообще не использует `CONFIG_DIR` и пишет 3 файла прямо в корень `Path.home()`:
- `siquester/persistence.py:5` — `~/.sigame_stats_save.json` (загруженные наборы/паки, включая абсолютные пути `siq_path`)
- `siquester/persistence.py:8` — `~/.sigame_stats_tabs.json` (вкладки SiQuesterHYX)
- `siquester/persistence.py:11` — `~/.sigame_stats_settings.json` (настройки SiQuesterHYX)

### 2.3. Папка `%USERPROFILE%\.cache\` (ML-рантаймы, модели и кэши)

| Путь | Где задано в коде | Что внутри | Размер |
|---|---|---|---|
| `~/.cache/si-hyx-chiptune/` | `music_effects.py:67`, `chiptune/{gate,service,vocal_pitch,worker}.py` | Изолированный `venv` Python 3.11 (PyTorch CPU, Demucs, TorchCREPE, Librosa, ORT), `models/` (`TORCH_HOME`, `rmvpe.onnx`), `audio/`, `model.lock` | **1,5–2,5 ГБ** |
| `~/.cache/si-hyx-karaoke/` | `karaoke/{ai_assets,fallback,http,resolver,separator_health}.py` | `models/` (`mel_band_roformer_kim_T801.onnx` ~900 МБ, `ggml-medium.bin` ~1,5 ГБ, `whisper-cpp-1.8.4.1/`, `kim-disabled.json`), `alignment/`, `sources/`, `verified/` | **1–3 ГБ** |
| `~/.cache/si-hyx-montage/` | `si_hyx_parts/montage_tool/jobs.py:199`, `vulkan_fx.py:53`, `montage_mcp.py:69` | `index/library.sqlite` + миниатюры, `music/`, `voice/`, `rife/`, `anime4k/`, `reverse_preview/`, ONNX-модели (TransNetV2, детекторы, CCIP, WD-ViT/EVA02, IS-Net), `llama/`, `dml-venv/`, `mcp-venv/` *(уже поддерживает `SI_HYX_MONTAGE_CACHE`)* | **0,5–4+ ГБ** |
| `~/.cache/si-hyx-photo/mcp/` | `photo_mcp.py:59` | Временные JSON-файлы MCP-сервера фото | КБ |
| `~/.cache/huggingface/hub/` *(неявно!)* | `karaoke/asr_worker.py:65` (`WhisperModel` без `download_root` / `HF_HOME`) | Веса `faster-whisper` (CTranslate2, `medium` ≈ 1,5 ГБ) | **~1,5 ГБ** |
| `~/.cache/torch/hub/checkpoints/` *(неявно!)* | `karaoke/asr_worker.py:28` (`demucs` без `TORCH_HOME`) | Чекпоинт `htdemucs` (в `chiptune/worker.py:161` `TORCH_HOME` задан, а в `karaoke/asr_worker.py` — забыт) | **~80–320 МБ** |
| `~/.cache/yt-dlp/` или `%APPDATA%\yt-dlp\` *(неявно!)* | `ytdlp_worker.py:570`, `info_worker.py:89` (без `--cache-dir` / `--no-cache-dir`) | Кэш n-sig и экстракторов `yt-dlp.exe` | десятки–сотни КБ |

### 2.4. Папка `%LOCALAPPDATA%\` (явные и неявные кэши)

| Путь | Источник | Что внутри |
|---|---|---|
| `%LOCALAPPDATA%\SI-HYX\rapidocr-3.9.2\` | `si_hyx_parts/animepack/local_visual_ocr.py:38-41`, `si_hyx_parts/montage_tool/vision.py:350-353` | ONNX-модели PP-OCRv6 / PP-OCRv5 для локального OCR (~30–50 МБ) |
| `%LOCALAPPDATA%\SI-HYX\anime-head-detect-v2.0s\model.onnx` | `si_hyx_parts/animepack/local_character_detect.py:40-41` | YOLOv8s детектор голов персонажей (45 МБ) |
| `%LOCALAPPDATA%\deno\` *(неявно!)* | `bin/deno.exe`, запускаемый `yt-dlp` без `DENO_DIR` в `subprocess_env()` | Кэш JS-рантайма Deno для YouTube n-challenge |
| `%LOCALAPPDATA%\uv\cache\` и `%APPDATA%\uv\python\` *(неявно!)* | `chiptune/runtime.py:62`, `karaoke/ai_runtime.py:30` (`uv venv` / `uv pip`) | Скачанный `uv` Python 3.11 и кэш wheel-пакетов (сотни МБ — гигабайты) |
| `%LOCALAPPDATA%\<app>\cache\qmlcache\` *(неявно!)* | `PyQt6.QtQml` / `QtQuick` (`si_hyx_parts/edit_tab_widgets/canvas_scene.py`) | Дисковый кэш скомпилированного QML (без `QML_DISABLE_DISK_CACHE=1`) |
| `%LOCALAPPDATA%\fontconfig\cache\` *(неявно!)* | `bin/libfontconfig-1.dll` + `libass-9.dll` / `ffmpeg.exe` | Индекс шрифтов Fontconfig (если провайдер шрифтов задействует fontconfig) |

### 2.5. Системный `%TEMP%` (более 60 точек записи)

Часть записей в `%TEMP%` — **долговременные/межсессионные кэши**, которые по смыслу вообще не «временные»:
- `%TEMP%\si-hyx-fx-preview\` (`si_hyx_parts/edit_tab_workers/fx_preview.py:46`) — кэш превью-кусков Монтажа по SHA-1 графа;
- `%TEMP%\sihyx_qt_pq_*.cube` (`hdr_tonemap.py:89`) — кэш LUT-таблиц HDR→SDR;
- `%TEMP%\si-hyx-stills\` (`image_formats.py:40`) — PNG-копии GIF/AVIF/HEIC/SVG для ffmpeg;
- `%TEMP%\si_hyx_subs\` (`si_hyx_parts/edit_tab/subtitle_style.py:129`) — временные стили субтитров;
- `%TEMP%\si-hyx-cache\` (`si_hyx_parts/animepack_tab/cache_dialog.py:89`) — копии `.bin` с расширением для «Открыть файл»;
- `%TEMP%\sihyx_update\` (`si_hyx_parts/main/window_updates.py:467,586,690`) — `update.zip`, `extracted\`, `update_job.json`, `update_log.txt`, XML Планировщика.

Остальные ~55 мест — **эфемерные рабочие файлы** (`sihyx_animepack_*`, `si-hyx-rebuild-*`, `sigame_*` в SiQuester, `sihyx_smartcut_*`, `sihyx_vinp_*`, `sihyx_overlay_*`, `sihyx_fonts_*`, `photo_export_*`, `si_hyx_cookies_*.txt`, пробы `metricsample_*`, `inter_*`, `avif_*`, временные профили Playwright `playwright_chromiumdev_profile-*`). После завершения задач они удаляются, а осиротевшие `.sihyx_tmp_*` и `sihyx_graph_*.txt` старше суток дочищает `process_guard.py:141`.

### 2.6. Механизмы ОС: реестр, Планировщик задач, IPC, сеть

| Механизм | Где в коде | Оставляет ли след в системе? |
|---|---|---|
| **Реестр Windows** | `karaoke/hardware.py:10`, `montage_tool/typography.py:72` | **Нет записи** (только `OpenKey` на чтение GPU и шрифтов). |
| **Планировщик задач (`schtasks`)** | `si_hyx_parts/main/self_updater.py:56-100`, `window_updates.py:641` | **Временный след** только в момент автообновления: создаются задачи `SIHYX_SelfUpdate` и `SIHYX_SelfUpdate_Launch` и удаляются в `finally` + при следующем запуске. Если `schtasks` недоступен — уже есть рабочий фолбэк на `Popen` (`window_updates.py:823`). |
| **Single-instance Mutex + IPC** | `set_taskbar_identity.py:128` (`Local\SIHYX_SingleInstance_Mutex`), `unified_window.py:62` (`YasperMoglotIPC`) | Только в RAM текущей сессии Windows, исчезают при выходе. Но глобальное имя не даёт запустить две разные портативные копии одновременно. |
| **Локальный HTTP-сервер** | `window_settings.py:259` (`127.0.0.1:7432`) | Только сокет в памяти, пока включён сервер для браузерного расширения. |
| **Иконка панели задач (`AUMID`)** | `main.py:102`, `set_taskbar_identity.py:73,186` | Свойства окна в памяти (`SHGetPropertyStoreForWindow`); ярлыки в «Пуск» не создаются. |

---

## 3. Архитектура портативного режима: что и как менять

### 3.1. Единая структура папки программы

Вся пользовательская и служебная жизнь приложения собирается в одной подпапке `data/` рядом с `SI-HYX.exe` (разделение на подпапки критично для очистки, бэкапов и исключений):

```text
SI-HYX/
├── SI-HYX.exe
├── _internal/               ← код и PyQt6 (зеркалируется апдейтером)
├── bin/                     ← ffmpeg, ffprobe, yt-dlp, deno, libass (~553 МБ)
├── models/                  ← LaMa, RMBG, DyHiT (~584 МБ)
└── data/                    ← ВСЁ, что создаёт программа (не трогается апдейтером!)
    ├── config/              ← settings.json (+ .bak, .1..5), cookies*.txt, editor_settings.json,
    │                          montage_project.json, subtitle_presets.json, shapes/, subs/,
    │                          siquester/*.json, handoff journals, gemini_usage.json, skipped_update.txt
    ├── db/                  ← animepack_shikimori_db.json, .memo.sqlite, db_panel_snapshot/,
    │                          catalog_levels.json, anisong.sqlite, amq_library, episode_sources,
    │                          karaoke_mugen_index, frames_used
    ├── cache/               ← очищаемое и пересоздаваемое (posters/, media/, covers/,
    │                          shikimori_covers/, thumb_cache/, sub_search/, fx_preview/, lut/,
    │                          models_dl/{rapidocr,head_detect,karaoke,chiptune,montage,hf,torch},
    │                          tools/{yt-dlp,deno,uv,fontconfig})
    ├── runtime/             ← опциональный переносимый Python 3.11 для Chiptune / Karaoke / DML
    ├── logs/                ← console.log (+ ротации), crash.log, generation_logs/, update_log.txt
    └── tmp/                 ← рабочие временные файлы (включается политикой tmp — см. 3.3)
```

> **Почему именно `data/` рядом с `.exe`, а не «всё в корень»:**
> 1. Легко сделать бэкап или перенести только пользовательские данные при ручной смене сборки (`скопируй data/`).
> 2. В `self_updater.py:427` корень обновляется через `_copy_tree_merge` — папка `data/` гарантированно сохраняется при любых автообновлениях.
> 3. Проще добавить `data/` в `.gitignore` для разработки и подменять одной переменной окружения (`SI_HYX_DATA_DIR`) в автотестах.

### 3.2. Новый единый модуль `app_paths.py` (строго без PyQt6)

Сейчас `CONFIG_DIR` вычисляется в 10 местах вразнобой именно потому, что `config.py` сразу импортирует `PyQt6`, а headless-модули (`animepack.py`, `montage_tool`, `media_cache.py`, `montage_handoff.py`, `photo_handoff.py`, `sub_search.py`, `karaoke/*`, `chiptune/*`) избегают импорта `PyQt6`.

Решение: выделить лёгкий модуль `app_paths.py` в корне (только stdlib: `os`, `sys`, `pathlib`, `tempfile`), который:
1. Определяет `APP_DIR`:
   - при `getattr(sys, "frozen", False)` → `os.path.dirname(os.path.abspath(sys.executable))`;
   - в dev-режиме → корень репозитория (`os.path.dirname(os.path.abspath(__file__))`).
2. Выбирает режим хранения (`DATA_DIR` и `IS_PORTABLE`):
   - **Переопределение через env:** `SI_HYX_DATA_DIR` (для тестов, CLI, нестандартного расположения кэша).
   - **Портативный режим (по умолчанию в `.exe`):** `<APP_DIR>\data`, если папка доступна на запись и нет явного маркера системного режима (`.use_system_data`).
   - **Авто-фолбэк:** если `<APP_DIR>` защищён от записи (`C:\Program Files\...`, сетевой диск RO, оптический носитель) → откат в `%APPDATA%\unified_media_tool` с флагом `PORTABLE_FALLBACK_REASON`, чтобы интерфейс показал понятное предупреждение, а программа не упала.
   - **В dev-режиме (`python main.py`):** по умолчанию можно оставить системный режим (или требовать `SI_HYX_PORTABLE=1` / наличие папки `data/`), чтобы разработка не засоряла рабочий репозиторий гигабайтами кэшей.
3. Экспортирует единые функции/константы: `config_dir()`, `db_dir()`, `cache_dir(*parts)`, `log_dir()`, `runtime_dir()`, `temp_dir()`, `is_portable()`.
4. В `config.py`, `ffmpeg_env.py`, всех 9 дублях `CONFIG_DIR`, `siquester/persistence.py`, `local_visual_ocr.py`, `local_character_detect.py`, `karaoke/*`, `chiptune/*`, `montage_tool/*` все пути берутся только из `app_paths.py`.

### 3.3. Три уровня изоляции (какой выбрать)

| Уровень | Что переносится в `<APP_DIR>\data` | Что остаётся в системе | Плюсы / минусы |
|---|---|---|---|
| **Уровень A — «Практичная портативность»** *(рекомендуемый дефолт)* | Все конфиги, ключи, куки, SiQuester, БД Shikimori/Anisong/SubSearch, кэши постеров/медиа/обложек, скачанные ML-модели, логи, долговременные кэши (`fx-preview`, LUT, `stills`, `subs`), кэши `yt-dlp`/`deno`/`HF`/`Torch`/`QML`. | Только **эфемерные** рабочие файлы в `%TEMP%` (удаляются сразу после задачи + уборка `process_guard.py`) и системный Edge/Chrome для Playwright. | **Оптимально для дисков и флешек:** на чужом ПК не остаётся никаких настроек/баз/кэшей, а видеомонтаж и генерация пака не тормозят и не убивают флешку записью гигабайт временного видео. |
| **Уровень B — «Строгий Zero-Footprint»** *(опция или флаг `portable_strict` / `portable.ini`)* | Всё из уровня A **плюс**: `TEMP`/`TMP`/`tempfile.tempdir` перенаправляются в `data/tmp/` (для самого процесса и всех дочерних процессов, включая ffmpeg и временный профиль Playwright), обновление идёт через `data/tmp/update` и прямой `Popen` (без `schtasks`). | Только системный Edge/Chrome (чтение бинарника) и неустранимые следы самой Windows (Prefetch, ComDlg32 MRU, GPU shader cache). | Реально **0 созданных файлов программы** вне её папки. Минус: медленнее на USB-флешке, нужен запас 2–5 ГБ свободного места прямо на носителе с программой, антивирусу может не понравиться запуск апдейтера без Планировщика. |
| **Уровень C — «Максимально автономный»** *(включая ML-рантайм)* | Всё из уровня B **плюс**: переносимый `python-build-standalone` в `data/runtime/` вместо `uv venv` и `bin/uv.exe`. | То же, что в B (кроме `uv` и системного Python). | Даже Chiptune, AI-Караоке и DirectML-индексация Монтажа работают после переноса папки на другой ПК. Цена: +1,5–3 ГБ внутри папки программы (при включении этих функций). |

**Рекомендация:** реализовать **Уровень A по умолчанию**, а переключение `tmp` в `data/tmp` (**Уровень B**) сделать галочкой в «Настройках → Портативность» (например: *«Хранить временные файлы в папке программы (не использовать системный TEMP)»*, с подсказкой про скорость флешек).

### 3.4. Изоляция сторонних инструментов через переменные окружения

На самом старте `main.py` (до импорта `PyQt6`!) и внутри `config.subprocess_env()` (и `chiptune/launcher.py`, `karaoke/asr_worker.py`) выставляются переменные для дочерних процессов:

| Инструмент / библиотека | Что нужно задать | Зачем |
|---|---|---|
| **yt-dlp** (`ytdlp_worker.py`, `info_worker.py`, `cover_service.py`) | Флаг `--cache-dir <data>/cache/yt-dlp` (или `--no-cache-dir`) | Убирает создание `%USERPROFILE%\.cache\yt-dlp` / `%APPDATA%\yt-dlp` |
| **Deno** (`subprocess_env()`) | `DENO_DIR=<data>/cache/deno` | Убирает создание `%LOCALAPPDATA%\deno` |
| **HuggingFace / faster-whisper** (`karaoke/asr_worker.py`, `subprocess_env()`) | `HF_HOME=<data>/cache/hf` + `download_root=...` в `WhisperModel(...)` | Убирает ~1,5 ГБ из `%USERPROFILE%\.cache\huggingface` |
| **PyTorch / Demucs** (`karaoke/asr_worker.py`, `chiptune/worker.py`) | `TORCH_HOME=<data>/cache/torch` | Убирает ~80–320 МБ из `%USERPROFILE%\.cache\torch` |
| **uv** (`chiptune/runtime.py`, `karaoke/ai_runtime.py`) | `UV_CACHE_DIR=<data>/cache/uv`, `UV_PYTHON_INSTALL_DIR=<data>/runtime/uv-python` | Убирает сотни МБ из `%LOCALAPPDATA%\uv` и `%APPDATA%\uv` |
| **Qt Quick / QML** (до `QApplication`) | `QML_DISABLE_DISK_CACHE=1` | Убирает кэш в `%LOCALAPPDATA%\...\qmlcache` (сцена холста крошечная — ~30 строк QML, кэш ей не нужен) |
| **Fontconfig / libass** (`subprocess_env()` + при старте) | Проверить провайдер `libass` (DirectWrite vs Fontconfig); при использовании Fontconfig — `XDG_CACHE_HOME=<data>/cache` | Убирает `%LOCALAPPDATA%\fontconfig` |
| **Playwright / ffmpeg / всё остальное** (в строгом режиме B) | `TEMP`, `TMP`, `TMPDIR` → `<data>/tmp` + `tempfile.tempdir = ...` | Заворачивает даже временный профиль Chromium/Edge (`playwright_chromiumdev_profile-*`) внутрь `data/tmp/` |

---

## 4. Скрытые проблемы при переносе на другой диск / флешку / ПК

Просто поменять `CONFIG_DIR` недостаточно — при переносе папки с `C:\SI-HYX` на `E:\SI-HYX` или на другой компьютер сломаются следующие вещи:

### 4.1. Абсолютные пути внутри сохранённых файлов

1. **Фигуры и плашки «Монтажа» (`si_hyx_parts/edit_tab/project_shapes.py:32-61`) — КРИТИЧНО:**
   - В `montage_project.json` в `Clip.src` пишется полный абсолютный путь `...\CONFIG_DIR\shapes\shape_ffffff.png`.
   - `_is_shape_png(path)` сравнивает `os.path.dirname(p)` с текущим `CONFIG_DIR/shapes`.
   - При переезде папки на другой диск (или при миграции из `%APPDATA%`) **все фигуры и плашки в проектах перестанут открываться и распознаваться**.
   - **Фикс:** при загрузке проекта распознавать `shapes/shape_<hex>.png` и перепривязывать к текущему `data/config/shapes/` (а если файла нет — автоматически перегенерировать 64×64 PNG нужного цвета!).
2. **Созданные/синхронизированные субтитры (`tracks.py:1247`, `subtitle_sync.py:267`):**
   - Кладутся в `CONFIG_DIR`, а их абсолютные пути записываются в `editor_settings.json` (`session.files`) и `montage_project.json`.
   - **Фикс:** хранить пути внутри `DATA_DIR` в относительном виде (например, `@data/config/subs/...`) или перепривязывать при загрузке.
3. **Пути в `settings.json` (`window_settings.py`, `pack_settings.py`):**
   - `ytdlp.outdir`, `media.export_dir`, `ytdlp.cookie_path`, `prompt_file`, `animepack.out_dir`, `animepack.exclude_siq`, `animepack.frame_dvd_folder`, `animepack.chiptune_python`, `animepack.karaoke_python`, `shikimori.exclude_siq`, `subsearch.exclude_siq`, `animepack_upgrade.out_dir`.
   - На чужом ПК диска `D:\` или пути `C:\Users\OldName\Downloads` не существует. Для `ytdlp.outdir` проверка `os.path.isdir()` уже есть (`unified_window.py:803`), но для остальных полей нужно добавить аккуратный фолбэк (не падать и не пытаться писать на несуществующий диск, а для путей внутри `<APP_DIR>` сохранять их относительно `<APP_DIR>`).
4. **SiQuesterHYX (`siquester/persistence.py:57`) и индекс Монтажа (`library.sqlite`):**
   - `.sigame_stats_save.json` хранит абсолютные `siq_path`. Если `.siq`-паки не перенесены вместе с флешкой, SiQuester должен спокойно переживать отсутствующий файл (он уже хранит распарсенную статистику внутри JSON).
   - `montage_tool/library.sqlite` хранит абсолютные пути к видео, но уже умеет узнавать перенесённые файлы по хешу (`library.py:92`).

### 4.2. Непереносимость Python `venv` (Chiptune / AI-Караоке / DirectML)

В Windows `uv venv` создаёт:
- `pyvenv.cfg` с жёстким абсолютным путём `home = C:\Users\<имя>\AppData\Roaming\uv\python\...`;
- бинарные лаунчеры `Scripts\*.exe` с вшитым абсолютным путём к `python.exe`.

Если перенести `venv` на флешку или другой диск, запуск `python.exe` упадёт с ошибкой поиска базового Python.

**Решение (если нужна портативность и для этих функций):**
- Не создавать `venv` поверх внешнего Python, а распаковывать **самодостаточный relocatable Python 3.11** (сборка `python-build-standalone`, та же, что использует `uv`, только без `venv`-обёртки) прямо в `<APP_DIR>\data\runtime\python311\` и ставить пакеты в его собственный `Lib\site-packages` (через `uv pip install --python <path>`).
- Запускать все воркеры строго через `python.exe -I -m ...` (что `chiptune/worker.py` и `karaoke/asr_worker.py` уже делают). Такой рантайм **полностью переносим** между дисками и ПК.
- Дополнительно: чтобы не требовать системно установленного `uv`, можно положить `uv.exe` (~35 МБ) в `bin/` или скачивать его по требованию в `data/runtime/uv.exe`.

### 4.3. Размер папки, флешки (FAT32), скорость и OneDrive

| Фактор | Реальные цифры / риск | Как защититься |
|---|---|---|
| **Объём на флешке** | Голая `v0.7.3` = **1,91 ГБ** (`_internal` 754 МБ + `bin` 553 МБ + `models` 584 МБ). С базой Shikimori (+0,3–0,5 ГБ) и кэшами постеров/медиа (лимиты **5 ГБ + 5 ГБ** в `poster_cache.py:42` и `media_cache.py:25`) папка легко вырастет до **12+ ГБ**, а с AI-моделями — до **15–20 ГБ**. | 1) Добавить в «Настройки → Хранилище» ручной лимит кэша (по умолчанию для съёмных дисков `GetDriveTypeW == DRIVE_REMOVABLE` можно автоматически снижать бюджет кэша, например до 1 ГБ вместо 10 ГБ). 2) Показывать в Настройках разбивку размера `data/` и кнопку «Очистить кэши». |
| **FAT32 на флешке** | Лимит одного файла **4 ГБ** (длинный экспорт видео или большой временный файл упадёт с ошибкой). Тысячи мелких картинок в `animepack_posters/` на FAT32 очень медленные. | Рекомендовать NTFS/exFAT; проверять свободное место через `storage_guard.py` перед тяжёлыми задачами. |
| **Скорость и износ флешки** | Временные файлы `ffmpeg`, прокси «Монтажа», `Smart Cut`, распаковка `.siq` и SQLite WAL создают гигабайты перезаписей. На USB-флешке это тормозит в 5–20 раз и изнашивает флеш-память. | **Не включать `data/tmp` на съёмном диске по умолчанию** — оставить эфемерный `tmp` в системном `%TEMP%` (уровень A), а «строгий режим без `%TEMP%`» включать осознанной галочкой. |
| **OneDrive (Рабочий стол / Документы)** | Многие пользователи распаковывают zip прямо на `Рабочий стол` или в `Документы`. В Windows 10/11 они часто синхронизируются с **OneDrive** (бесплатный лимит 5 ГБ!). Запись туда 270 МБ JSON + SQLite WAL + гигабайт кэшей **забьёт OneDrive и вызовет блокировки/конфликты файлов**. | Проверять на старте/миграции, не находится ли `<APP_DIR>` внутри путей `os.environ["OneDrive"]` / `OneDriveCommercial` / `OneDriveConsumer`. Если да — явно предупредить пользователя и предложить перенести папку (например, в `C:\SI-HYX`) или оставить данные в `%APPDATA%`. |
| **Папки без прав записи** | Например, `C:\Program Files\SI-HYX` или read-only носитель. | Тест создания временного файла в `<APP_DIR>` на старте. Нет прав → фолбэк в `%APPDATA%` + понятная надпись в Настройках. |
| **Секреты на флешке** | В `settings.json` открытым текстом лежат ключи Gemini, Pixiv, ElevenLabs, AnimeLIB, логин/пароль OpenSubtitles; в `cookies*.txt` — живые сессии YouTube/VK/TikTok. | Явно предупредить пользователя в интерфейсе/документации: при переносе папки или передаче её другому человеку **не отдавать папку `data/`** (или очистить `data/config/`). |
| **Длина пути (`MAX_PATH` = 260)** | Длинный путь `C:\Users\...\Desktop\...\SI-HYX\data\cache\...` может превысить 260 символов в некоторых WinAPI/ffmpeg-вызовах. | Держать вложенность в `data/` плоской и короткой; при сборке добавить `longPathAware` в Windows-манифест `.exe`. |
| **Две копии одновременно** | Глобальные `Local\SIHYX_SingleInstance_Mutex` (`set_taskbar_identity.py:128`) и `YasperMoglotIPC` (`unified_window.py:62`) не дадут запустить одновременно копию с ПК и копию с флешки. | Осознанный выбор: либо оставить глобально (привычнее для пользователя и расширения на порту `7432`), либо привязать имя мьютекса/IPC к хешу `APP_DIR` (тогда две независимые портативные копии не мешают друг другу, кроме порта `7432`). |
| **Автообновление и `yt-dlp --update-to`** | `yt-dlp.exe --update-to nightly` (`window_updates.py:35`) заменяет сам `bin/yt-dlp.exe` (создавая `yt-dlp.exe.old`) — на доступной на запись папке работает отлично и портативно! `self_updater.py` для `data/` безопасен (`_copy_tree_merge`), но staging сейчас в `%TEMP%\sihyx_update` + временная задача `schtasks`. | В строгом режиме B перенести staging в `data/tmp/update` и запускать апдейтер через detached `Popen` без `schtasks` (учесть, что при отказе антивируса на `Popen` можно оставить `schtasks` как резервный вариант). |

---

## 5. Что будет с теми, кто обновится до новой версии

Это самый критичный риск внедрения. Если просто переключить `CONFIG_DIR` на `<APP_DIR>\data` без миграции, **у всех обновившихся пользователей визуально «пропадут» все настройки, ключи API, куки, 270 МБ база Shikimori, все кэши, вкладки SiQuesterHYX и текущий проект Монтажа** (на самом деле они останутся лежать бесхозными в `%APPDATA%` и `%USERPROFILE%`).

Ниже — разбор всех реальных сценариев пользователей.

### 5.1. Сценарий 1: Автообновление внутри программы (`v0.7.3` → новая версия)

Самый массовый сценарий (пользователь нажал «Обновить» на плашке):
1. Старый `v0.7.3` качает `UpdateHYX-v0.8.0.zip` (или `full.zip`) в `%TEMP%\sihyx_update`, распаковывает и запускает `extracted\SI-HYX.exe --apply-update ...` (это уже код новой версии).
2. `self_updater.py` обновляет `_internal/` и `SI-HYX.exe` прямо в текущей папке пользователя (например, `D:\Tools\SI-HYX v0.7.3\`), затем запускает обновлённый `SI-HYX.exe`.
3. **Первый запуск новой версии:**
   - Папки `<APP_DIR>\data\` ещё нет, а в системе есть `%APPDATA%\unified_media_tool\settings.json` (и/или `~/.sigame_stats_*.json`, `%LOCALAPPDATA%\SI-HYX`, `~/.cache/si-hyx-*`).
   - Программа **обнаруживает старые системные данные** и запускает **Мастер переноса данных** (см. 5.5).
   - **Важно:** `_check_previous_update_failure()` в новой версии обязан по-прежнему зачистить старый `%TEMP%\sihyx_update\` и задачи `SIHYX_SelfUpdate*`, оставшиеся от старого апдейтера `v0.7.3`.

### 5.2. Сценарий 2: Ручное скачивание архива с GitHub Releases

Здесь есть **два разных под-сценария**, и второй часто упускают!

- **Переход со старой не-портативной версии (`v0.7.3` → `v0.8.0`):**
  Пользователь скачал `SI-HYX-v0.8.0-full.zip` и распаковал в новую папку `D:\SI-HYX v0.8.0\`. Так как старые данные всё ещё лежат в `%APPDATA%`, на том же ПК сработает тот же Мастер переноса — пользователь ничего не потеряет.
- **Будущие ручные обновления (`v0.8.0` → `v0.8.1`):**
  **ВНИМАНИЕ!** Сейчас `build.bat:33,107` называет корневую папку внутри `full.zip` с версией: `SI-HYX v0.7.3\`.
  - Раньше (пока данные лежали в `%APPDATA%`) человек спокойно скачивал `SI-HYX-v0.7.4-full.zip`, распаковывал в соседнюю папку `SI-HYX v0.7.4\`, удалял `SI-HYX v0.7.3\` — и все настройки чудесным образом подхватывались сами.
  - **В портативном режиме так больше НЕ сработает!** Если он удалит старую папку `SI-HYX v0.8.0\`, он **удалит и свою папку `data/` со всеми настройками, ключами API и базой!**
  - **Как это предотвратить:**
    1. Убрать номер версии из имени папки внутри `full.zip` (`SI-HYX\` вместо `SI-HYX v0.8.0\`), чтобы распаковка поверх существующей папки `SI-HYX\` естественно обновляла код, не трогая `data/`.
    2. Добавить в `⚙ Настройки → Хранилище` кнопку **«Импортировать данные из другой папки SI-HYX…»** (пользователь указывает старую папку `SI-HYX v0.8.0` или её `data/`, программа безопасно переносит всё к себе).
    3. В ченжлоге релиза и README крупно предупредить: *«Теперь все настройки и база хранятся в папке `data/` внутри папки программы — обновляйтесь через встроенное автообновление или сохраняйте `data/` при переустановке»*.

### 5.3. Сценарий 3: Откат обновления или несколько версий на ПК

- В `self_updater.py:385-472` есть механизм отката (`.sihyx_update_backup`). Кроме того, часть пользователей держит старую версию «про запас».
- **Поэтому автоматическая миграция НЕ должна сразу удалять старые файлы из `%APPDATA%` / `%USERPROFILE%`!**
- Сначала — **копирование** (Copy-First) + запись маркера `data/.migrated.json`.
- Удаление старых системных копий — **только по явному согласию пользователя** (отдельная галочка в мастере или кнопка «Очистить старые данные из системы (освободить X ГБ)» в Настройках после того, как пользователь проверил, что всё открылось и работает).

### 5.4. Сценарий 4: Новый пользователь (чистая установка)

- Пользователь впервые скачал `SI-HYX-v0.8.0-full.zip` на компьютер, где SI-HYX никогда не запускался.
- В `%APPDATA%\unified_media_tool` и `%USERPROFILE%\.sigame_stats*` ничего нет.
- Никакие мастера миграции **не показываются** — программа тихо создаёт `<APP_DIR>\data\` и с первой секунды работает полностью портативно.

### 5.5. Рекомендуемый алгоритм миграции при первом запуске новой версии

Порядок на старте (до создания вкладок, до открытия БД и до `start_file` лога):

1. **Проверить, не настроен ли уже режим:**
   - Есть `<APP_DIR>\data\config\settings.json` или `<APP_DIR>\data\.mode` → ничего не спрашиваем, работаем в выбранном режиме.
   - Есть `<APP_DIR>\.use_system_data` → работаем в старом системном режиме.
2. **Проверить окружение папки `<APP_DIR>`:**
   - Нет прав записи (`Program Files` и т.п.) → тихо остаёмся в системном режиме + пишем причину в лог и Настройки.
   - Путь внутри **OneDrive** → фиксируем флаг предупреждения `in_onedrive = True`.
3. **Просканировать старые системные папки:**
   - `%APPDATA%\unified_media_tool`
   - `%USERPROFILE%\.sigame_stats_{save,tabs,settings}.json`
   - `%LOCALAPPDATA%\SI-HYX`
   - `%USERPROFILE%\.cache\si-hyx-{karaoke,chiptune,montage,photo}`
   - Если ничего не найдено → создаём `<APP_DIR>\data\` (новый пользователь, портативный режим сразу!).
4. **Если старые данные найдены — показать диалог миграции** с посчитанным объёмом и свободным местом на диске `<APP_DIR>`:
   - Показать разбивку по группам (с галочками):
     - `[x]` **Настройки, ключи API, куки, SiQuester, проекты Монтажа** (~1–5 МБ — обязательно при переносе)
     - `[x]` **База Shikimori / Anisong / Поиск по сабам** (~300–500 МБ)
     - `[x]` **Кэш обложек, постеров и медиа** (может быть до 10 ГБ — можно снять галочку, если переезжаешь на маленькую флешку!)
     - `[x]` **Скачанные модели OCR / Детектора / Караоке / Монтажа** (кроме непереносимых `venv`!)
   - Если `in_onedrive == True` — красное предупреждение: *«Папка программы находится в OneDrive — перенос кэшей сюда забьёт облако. Лучше переместить папку SI-HYX, например, в `C:\SI-HYX`, или оставить системный режим»*.
   - Если свободного места на диске `<APP_DIR>` меньше `размер_выбранного + 512 МБ` — предупредить и предложить снять галочку с тяжёлых кэшей или остаться в системном режиме.
   - Три понятные кнопки:
     1. **«Перенести в папку программы (портативно)»** — копирует с прогресс-баром, переписывает внутренние пути (`shapes/`, `subs/`, `cookie_path`), безопасно копирует SQLite через `sqlite3.Connection.backup()` (не теряя WAL!).
     2. **«Оставить данные в системе (как раньше)»** — создаёт маркер `.use_system_data` (всегда можно мигрировать позже через Настройки).
     3. **«Начать с чистого листа в папке программы»** — не копирует старое, сразу создаёт пустую `data/`.
5. **После успешного копирования:**
   - Записать `data/.migrated.json` (список перенесённых источников, дата, версия).
   - Если были найдены непереносимые `venv` (`~/.cache/si-hyx-chiptune/venv`, `dml-venv`) — сообщить в логе/итоге, что Python-окружения для Chiptune/Караоке нужно будет переустановить (или они временно останутся по старому пути, пока не переведены на relocatable Python).
   - В окне «Настройки → Хранилище и портативность» показать баннер: *«В системе остались старые копии данных (X ГБ) от прошлой версии»* с кнопкой **«Удалить старые данные из системы»** (после подтверждения чистит `%APPDATA%\unified_media_tool`, `~/.sigame_stats*`, `%LOCALAPPDATA%\SI-HYX`, `~/.cache/si-hyx-*`).

---

## 6. Поэтапный план внедрения (Roadmap)

Чтобы не ломать всё приложение одной гигантской правкой, внедрение разумно разбить на 5 независимых этапов:

| Статус | Этап | Суть изменений | Ключевые файлы | Эффект |
|---|---|---|---|---|
| ✅ **Выполнен** | **Этап 1. Единый корень путей (`app_paths.py`)** | Вынести определение путей в лёгкий модуль без PyQt6. Перевести все 10 определений `CONFIG_DIR`, `siquester/persistence.py`, `%LOCALAPPDATA%\SI-HYX` и `~/.cache/si-hyx-*` на `app_paths`. | новый `app_paths.py`, `config.py`, `ffmpeg_env.py`, `animepack.py`, `animepack_api.py`, `media_cache.py`, `cover_cache.py`, `poster_cache.py`, `sub_search.py`, `shikimori_tab.py`, `widgets.py`, `montage_handoff.py`, `photo_handoff.py`, `siquester/persistence.py`, `local_visual_ocr.py`, `local_character_detect.py`, `karaoke/*`, `chiptune/*`, `music_effects.py`, `montage_tool/{jobs,vision,inspection}.py`, `montage_project/vulkan_fx.py`, `montage_mcp.py`, `photo_mcp.py`, `run_log.py`, `set_taskbar_identity.py`, `unified_window.py` | **~85% портативности.** Все явные данные программы сходятся в одну папку `data/`. |
| ✅ **Выполнен** | **Этап 2. Переносимость путей и скрытые кэши** | Относительные/перепривязываемые пути для `shapes/`, `*_edited.ass`, `*_sync.srt`, `cookie_path`; безопасные фолбэки при отсутствующих дисках в `settings.json`. Перенос долговременных кэшей из `%TEMP%` (`fx-preview`, `sihyx_qt_pq_*.cube`, `stills`, `subs`, `si-hyx-cache`) в `data/cache/`. Проброс `DENO_DIR`, `HF_HOME`, `TORCH_HOME`, `UV_*`, `XDG_CACHE_HOME`, `QML_DISABLE_DISK_CACHE=1` и `--cache-dir` для `yt-dlp`. | `project_shapes.py`, `montage_project.py`, `tracks.py`, `subtitle_sync.py`, `session_state.py`, `unified_window.py`, `window_settings.py`, `prompt_tab.py`, `pack_settings.py`, `upgrade_settings.py`, `upgrade_page.py`, `pack_upgrader.py`, `generator_selection.py`, `anime_pack_generator.py`, `emergency_package.py`, `shikimori_tab.py`, `sub_search_tab.py`, `fx_preview.py`, `hdr_tonemap.py`, `image_formats.py`, `subtitle_style.py`, `cache_dialog.py`, `config.py` (`subprocess_env`), `ytdlp_worker.py`, `info_worker.py`, `cover_service.py`, `karaoke/asr_worker.py`, `karaoke/ai_runtime.py`, `chiptune/{runtime,service}.py`, `main.py` | **~95% портативности.** Папку можно переносить между дисками и ПК без поломки проектов и без скрытых кэшей библиотек. |
| ✅ **Выполнен** | **Этап 3. Мастер миграции и UI в Настройках** | Детект старых данных, проверка прав записи / OneDrive / свободного места, копирование с `sqlite3.backup()`, переписывание внутренних путей, маркер `.migrated.json`, раздел «Хранилище и портативность» в Настройках (режим, размеры, лимит кэша, импорт из другой папки, очистка старых системных файлов). | новый `si_hyx_parts/main/portability_migration.py`, `app_paths.py`, `set_taskbar_identity.py`, `unified_window.py`, `window_settings.py`, `poster_cache.py`, `media_cache.py` | **Безопасное обновление** для всех текущих пользователей без потери данных. |
| ✅ **Выполнен** | **Этап 4. Строгий режим `tmp` + Апдейтер + Сборка** | Опция «Временные файлы в `data/tmp`» (переопределение `TEMP`/`TMP` + `process_guard.py` + `storage_guard.py`). Перенос `sihyx_update` в `data/tmp/update` (с дочисткой старого `%TEMP%\sihyx_update`). Опциональный отказ от `schtasks` в строгом режиме. В `build.bat` — имя корневой папки `SI-HYX\` в full-архиве (без версии) + `longPathAware` в манифесте exe. | `app_paths.py`, `process_guard.py`, `storage_guard.py`, `window_updates.py`, `self_updater.py`, `tools/make_release_zip.py`, `build.bat`, `SI-HYX.manifest`, `SI-HYX.spec`, `.gitignore` | **Zero-footprint режим** для флешек и чужих ПК; безопасные ручные обновления. |
| ⬜ Ожидает | **Этап 5. Переносимый ML-рантайм** *(опционально)* | Замена `uv venv` на relocatable standalone Python 3.11 в `data/runtime/` (+ опциональный `uv.exe` по требованию). | `chiptune/runtime.py`, `karaoke/ai_runtime.py`, `music_effects.py`, `montage_tool/vision.py` | Переносимость даже для экспериментальных ML-функций (Chiptune, AI-Караоке, DirectML). |

### Журнал выполнения

#### Этап 1 — выполнен (6 декабря 2026)
- [x] Создан единый stdlib-модуль `app_paths.py` (строго без `PyQt6`): определение `APP_DIR`, `DATA_DIR`, `IS_PORTABLE`, `PORTABLE_FALLBACK_REASON`, поддержка `SI_HYX_DATA_DIR`, `SI_HYX_PORTABLE`, маркера `.use_system_data`, проверка прав записи в `<APP_DIR>` и автоматический откат в системный режим.
- [x] Переведены все дубли `CONFIG_DIR` и хранилища настроек/БД/логов/кэшей на `app_paths`: `config.py`, `ffmpeg_env.py`, `animepack.py`, `animepack_api.py`, `media_cache.py`, `cover_cache.py`, `poster_cache.py`, `sub_search.py`, `shikimori_tab.py`, `widgets.py`, `montage_handoff.py`, `photo_handoff.py`, `si_hyx_parts/montage_tool/inspection.py`, `si_hyx_parts/animepack/run_log.py`, `si_hyx_parts/animepack/emergency_package.py`, `si_hyx_parts/main/set_taskbar_identity.py`, `si_hyx_parts/main/unified_window.py`.
- [x] Переведён `siquester/persistence.py` на `app_paths.siquester_paths()` (в портативном режиме — `data/config/siquester/{save,tabs,settings}.json`, с автоматическим созданием каталога при записи).
- [x] Переведены пути ML-моделей и кэшей из `%LOCALAPPDATA%\SI-HYX` и `~/.cache/si-hyx-*` на `app_paths`: `local_visual_ocr.py`, `local_character_detect.py`, `karaoke/{ai_assets,fallback,http,resolver,separator_health}.py`, `chiptune/{gate,service,vocal_pitch,worker}.py`, `music_effects.py`, `montage_tool/{jobs,vision}.py`, `montage_project/vulkan_fx.py`, `montage_mcp.py`, `photo_mcp.py`, `si_hyx_parts/animepack_tab/music_preview.py`.

#### Этап 2 — выполнен (6 декабря 2026)
- [x] Переносимость фигур «Монтажа» (`shapes/shape_<rrggbb>.png`): генерация PNG без зависимости от Qt (`app_paths.ensure_shape_png`), распознавание перенесённых фигур в `project_shapes.py` и автоматическая перепривязка + перегенерация PNG при загрузке проектов в `montage_project.Project.from_dict`.
- [x] Переносимость созданных/отредактированных/синхронизированных субтитров (`tracks.py`, `subtitle_sync.py`, `session_state.py`): сохранение в `app_paths.subs_dir()` (`data/config/subs/` в портативном режиме), кодирование путей внутри `CONFIG_DIR`/`DATA_DIR`/`APP_DIR` в `@config/...`/`@data/...`/`@app/...` (с защитой от path traversal) и авто-перепривязка при загрузке сессии.
- [x] Переносимость путей и безопасные фолбэки при отсутствующих дисках/папках в `settings.json`: `unified_window.py`, `window_settings.py`, `prompt_tab.py`, `cover_service.py`, `pack_settings.py`, `generator_selection.py`, `anime_pack_generator.py`, `emergency_package.py`, `upgrade_settings.py`, `upgrade_page.py`, `pack_upgrader.py`, `shikimori_tab.py`, `sub_search_tab.py`, `chiptune/service.py`, `karaoke/ai_runtime.py`.
- [x] Перенесены долговременные кэши из `%TEMP%` в `app_paths.cache_dir(...)`: `fx_preview.py` (`fx_preview`), `hdr_tonemap.py` (`lut`), `image_formats.py` (`stills`), `subtitle_style.py` (`subs`), `cache_dialog.py` (`cache_preview`).
- [x] Изолированы скрытые кэши сторонних библиотек и инструментов: `QML_DISABLE_DISK_CACHE=1` и переменные среды в `main.py` до импорта `PyQt6`, проброс `DENO_DIR`/`XDG_CACHE_HOME`/`HF_HOME`/`TORCH_HOME`/`UV_CACHE_DIR`/`UV_PYTHON_INSTALL_DIR` в `config.subprocess_env()`, `chiptune/runtime.py` и `cover_service.py`, передача `TORCH_HOME` и `HF_HOME`/`download_root` в `karaoke/asr_worker.py`, флаг `--cache-dir` для `yt-dlp` в `ytdlp_worker.py`, `info_worker.py` и `cover_service.py`.

#### Этап 3 — выполнен (6 декабря 2026)
- [x] Расширен `app_paths.py`: детект OneDrive (`is_in_onedrive`), съёмных носителей (`is_removable_drive`), несоздающие пути старых системных хранилищ (`legacy_config_dir`, `legacy_siquester_paths`, `legacy_local_app_dir`, `legacy_cache_dirs`), маркеры `.mode` / `.migrated.json` / `.use_system_data` и авто-бюджет кэша `default_bulk_cache_mb()` (10 ГБ на обычном диске / 1 ГБ на съёмном носителе).
- [x] Создан модуль `si_hyx_parts/main/portability_migration.py`: сканирование старых данных по 4 группам (`config`, `db`, `caches`, `models`, с пропуском непереносимых `venv`), проверка свободного места и OneDrive, Copy-First копирование с `sqlite3.Connection.backup()` (сохраняет WAL), перепривязка путей (`settings.json`, `montage_project.json`, `editor_settings.json`, `shapes/`, `subs/`), запись `data/.migrated.json` и `data/.mode`, GUI-мастер переноса и диалог импорта из другой папки SI-HYX.
- [x] Встроен запуск мастера миграции в `si_hyx_parts/main/set_taskbar_identity.py` до открытия лога и `UnifiedWindow` (чистая установка тихо создаёт `data/.mode`; при выборе системного режима записывается `.use_system_data` и выполняется чистый перезапуск).
- [x] Добавлены настраиваемые лимиты кэша в `poster_cache.py` и `media_cache.py` (`set_limit_mb`, автоснижение на съёмном диске) и раздел «Хранилище» в `si_hyx_parts/main/window_settings.py` + загрузка/сохранение `storage` в `si_hyx_parts/main/unified_window.py`: текущий режим, предупреждения OneDrive/RO/флешки, переключение режима, импорт из другой папки, асинхронный подсчёт размеров `data/`, лимит кэша, «Очистить кэши» и баннер удаления старых системных данных с подтверждением.

#### Этап 4 — выполнен (6 декабря 2026)
- [x] Реализован строгий режим временных файлов (`data/.strict_tmp` + `SI_HYX_STRICT_TMP`, галочка в «Настройки → Хранилище»): перенаправление `TEMP`/`TMP`/`TMPDIR` и `tempfile.tempdir` в `data/tmp` на старте и в `apply_subprocess_env()`, дочистка осиротевших файлов и старых рабочих подпапок в `process_guard.py` (не трогая `data/tmp/update`), подсказка про `data/tmp` и `require_temp_space` в `storage_guard.py`.
- [x] Обновлён апдейтер (`si_hyx_parts/main/window_updates.py`, `si_hyx_parts/main/self_updater.py`): перенос staging в `data/tmp/update` в портативном режиме с дочисткой прежнего `%TEMP%\sihyx_update` и маркеров ошибок, явное исключение `data` в `_copy_tree_merge`, приоритетный запуск и перезапуск через detached `Popen` без `schtasks` в строгом режиме (с резервным откатом на Планировщик задач).
- [x] Обновлена сборка и упаковка: параметр `--root-name` в `tools/make_release_zip.py` и фиксированная корневая папка `SI-HYX\` в `UpdateHYX`/`full.zip` в `build.bat` (для безопасной распаковки поверх без потери `data/`), добавлен манифест `SI-HYX.manifest` с `longPathAware=true` и подключён в `SI-HYX.spec`, добавлены `/data/`, `/.use_system_data`, `/.strict_tmp` в `.gitignore`.

---

## 7. Итоговые рекомендации перед стартом работ

1. **Не гнаться за «100% на флешке любой ценой» по умолчанию:** лучший пользовательский опыт даст **Уровень A** (все настройки, базы, куки, кэши, модели и логи — в `data/`; эфемерные временные файлы `ffmpeg`/обработки — в системном `%TEMP%` с автоочисткой, плюс тумблер в Настройках для строгого режима `data/tmp`).
2. **Обязательно делать Copy-First миграцию с мастером** при первом запуске обновлённой версии, с детектом **OneDrive**, проверкой **прав записи** и **свободного места**, и кнопкой добровольной очистки старых системных папок уже после проверки работы.
3. **Починить переносимость внутренних путей** (`shapes/shape_*.png`, субтитры в `CONFIG_DIR`, `settings.json`) в той же версии, что и переезд в `data/`, иначе у пользователей сломаются существующие проекты Монтажа.
4. **Пересмотреть имя корневой папки в `full.zip`** (`SI-HYX` вместо `SI-HYX vX.Y.Z`) и предусмотреть кнопку импорта `data/` из старой папки, чтобы ручные обновления через GitHub Releases не «теряли» настройки.

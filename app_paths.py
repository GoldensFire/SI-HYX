# -*- coding: utf-8 -*-
#
# SI-HYX — медиа-загрузчик и перекодировщик.
# Copyright (C) 2026 GoldensFire
#
# Свободное ПО: GNU GPL v3 (или новее). БЕЗ ВСЯКИХ ГАРАНТИЙ. См. LICENSE.
"""Единый корень путей SI-HYX (строго без PyQt6).

Модуль используется и основным GUI-приложением, и headless-инструментами
(animepack, montage_tool, photo_tool, sub_search, karaoke, chiptune, MCP).

Порядок выбора режима хранения:
1. Переменная окружения ``SI_HYX_DATA_DIR`` — принудительный портативный
   корень (удобно для тестов, CLI и нестандартного расположения данных).
2. ``SI_HYX_PORTABLE=0`` или файл-маркер ``<APP_DIR>/.use_system_data`` —
   системный режим (старые пути в ``%APPDATA%``, ``%LOCALAPPDATA%``,
   ``~/.cache``, ``~``).
3. ``SI_HYX_PORTABLE=1``, собранный ``.exe`` (``sys.frozen``) или уже
   существующая папка ``<APP_DIR>/data`` — портативный режим в
   ``<APP_DIR>/data`` (при отсутствии прав записи — безопасный откат в
   системный режим с записью причины в ``PORTABLE_FALLBACK_REASON``).
4. Обычный dev-запуск из репозитория без ``data/`` — системный режим,
   чтобы разработка не засоряла рабочий репозиторий гигабайтами кэшей.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import struct
import sys
import tempfile
import zlib

IS_WIN = sys.platform.startswith("win")

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off"})

_SHAPE_NAME_RX = re.compile(r"^shape_([0-9a-fA-F]{6})\.png$")
_COLOR_RX = re.compile(r"^#[0-9a-fA-F]{6}$")
_SHAPE_PX = 64

APP_DIR: str = ""
DATA_DIR: str = ""
IS_PORTABLE: bool = False
PORTABLE_FALLBACK_REASON: str = ""
EXPLICIT_DATA_DIR: bool = False
_APPLIED_ENV_DATA_DIR: str = ""
_APPLIED_ENV_KEYS: set[str] = set()
_ORIG_TEMP: str = tempfile.gettempdir()


def _detect_app_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def _is_writable_dir(path: str) -> tuple[bool, str]:
    """Проверяет, можно ли создавать файлы в *path* (создаёт *path* при необходимости)."""
    created_dir = False
    try:
        if not os.path.isdir(path):
            os.makedirs(path, exist_ok=True)
            created_dir = True
        fd, probe = tempfile.mkstemp(prefix=".sihyx_write_probe_", dir=path)
        os.close(fd)
        try:
            os.remove(probe)
        except OSError:
            pass
        return True, ""
    except OSError as exc:
        if created_dir:
            try:
                os.rmdir(path)
            except OSError:
                pass
        return False, str(exc)


def _probe_portable_target(target: str) -> tuple[bool, str]:
    """Проверяет возможность записи в целевую папку data без её преждевременного
    создания, если родительская папка защищена от записи."""
    if os.path.isdir(target):
        return _is_writable_dir(target)
    parent = os.path.dirname(os.path.abspath(target))
    if not parent or not os.path.isdir(parent):
        return _is_writable_dir(target)
    ok, err = _is_writable_dir(parent)
    return ok, err


def resolve_layout() -> tuple[str, str, bool, str]:
    """Пересчитывает режим хранения и обновляет модульные переменные."""
    global APP_DIR, DATA_DIR, IS_PORTABLE, PORTABLE_FALLBACK_REASON, EXPLICIT_DATA_DIR

    app_root = _detect_app_dir()
    env_data = os.environ.get("SI_HYX_DATA_DIR", "").strip()
    is_auto_env = bool(
        _APPLIED_ENV_DATA_DIR
        and env_data == _APPLIED_ENV_DATA_DIR
        and not EXPLICIT_DATA_DIR
    )
    if env_data and not is_auto_env:
        EXPLICIT_DATA_DIR = True
        target = os.path.abspath(os.path.expanduser(env_data))
        ok, err = _probe_portable_target(target)
        if ok:
            APP_DIR, DATA_DIR, IS_PORTABLE, PORTABLE_FALLBACK_REASON = (
                app_root, target, True, "",
            )
            return APP_DIR, DATA_DIR, IS_PORTABLE, PORTABLE_FALLBACK_REASON
        APP_DIR, DATA_DIR, IS_PORTABLE, PORTABLE_FALLBACK_REASON = (
            app_root, "", False, f"Нет прав записи в {target}: {err}",
        )
        return APP_DIR, DATA_DIR, IS_PORTABLE, PORTABLE_FALLBACK_REASON

    EXPLICIT_DATA_DIR = False
    env_flag = os.environ.get("SI_HYX_PORTABLE", "").strip().lower()
    use_system_marker = os.path.isfile(os.path.join(app_root, ".use_system_data"))
    if env_flag in _FALSY or (use_system_marker and env_flag not in _TRUTHY):
        APP_DIR, DATA_DIR, IS_PORTABLE, PORTABLE_FALLBACK_REASON = (
            app_root, "", False, "",
        )
        return APP_DIR, DATA_DIR, IS_PORTABLE, PORTABLE_FALLBACK_REASON

    candidate = os.path.join(app_root, "data")
    want_portable = (
        env_flag in _TRUTHY
        or bool(getattr(sys, "frozen", False))
        or os.path.isdir(candidate)
    )
    if want_portable:
        ok, err = _probe_portable_target(candidate)
        if ok:
            APP_DIR, DATA_DIR, IS_PORTABLE, PORTABLE_FALLBACK_REASON = (
                app_root, candidate, True, "",
            )
            return APP_DIR, DATA_DIR, IS_PORTABLE, PORTABLE_FALLBACK_REASON
        APP_DIR, DATA_DIR, IS_PORTABLE, PORTABLE_FALLBACK_REASON = (
            app_root, "", False, f"Нет прав записи в {app_root}: {err}",
        )
        return APP_DIR, DATA_DIR, IS_PORTABLE, PORTABLE_FALLBACK_REASON

    APP_DIR, DATA_DIR, IS_PORTABLE, PORTABLE_FALLBACK_REASON = (
        app_root, "", False, "",
    )
    return APP_DIR, DATA_DIR, IS_PORTABLE, PORTABLE_FALLBACK_REASON


resolve_layout()


def is_explicit_data_dir() -> bool:
    """True, если ``SI_HYX_DATA_DIR`` задана извне (пользователем, CLI или
    тестом), а не проставлена автоматически вызовом ``apply_process_env()``."""
    val = os.environ.get("SI_HYX_DATA_DIR", "").strip()
    if not val:
        return False
    if _APPLIED_ENV_DATA_DIR and val == _APPLIED_ENV_DATA_DIR and not EXPLICIT_DATA_DIR:
        return False
    return True


def is_portable() -> bool:
    return IS_PORTABLE


def app_dir() -> str:
    return APP_DIR


def _system_config_dir_path() -> str:
    """Путь к системной папке настроек без создания каталога на диске."""
    if IS_WIN:
        return os.path.join(os.getenv("APPDATA") or str(Path.home()), "unified_media_tool")
    return os.path.join(str(Path.home()), ".unified_media_tool")


def _system_config_dir() -> str:
    base = _system_config_dir_path()
    try:
        os.makedirs(base, exist_ok=True)
        return base
    except OSError:
        fallback = os.path.join(tempfile.gettempdir(), "unified_media_tool")
        try:
            os.makedirs(fallback, exist_ok=True)
        except OSError:
            pass
        return fallback


def _system_local_cache_base() -> str:
    if IS_WIN:
        return os.path.join(os.environ.get("LOCALAPPDATA") or str(Path.home() / ".cache"), "SI-HYX")
    return os.path.join(str(Path.home()), ".cache", "si-hyx")


def orig_temp_dir() -> str:
    """Исходный системный %TEMP%, зафиксированный до переключения strict_tmp."""
    return _ORIG_TEMP


def legacy_config_dir() -> str:
    """Путь к старой системной папке настроек (без создания каталога)."""
    return _system_config_dir_path()


def legacy_local_app_dir() -> str:
    """Путь к старой папке %LOCALAPPDATA%\\SI-HYX (без создания каталога)."""
    return _system_local_cache_base()


def legacy_siquester_paths() -> tuple[Path, Path, Path]:
    """Старые файлы SiQuesterHYX в корне домашней папки."""
    home = Path.home()
    return (
        home / ".sigame_stats_save.json",
        home / ".sigame_stats_tabs.json",
        home / ".sigame_stats_settings.json",
    )


def legacy_cache_dirs() -> dict[str, Path]:
    """Старые папки ML-кэшей в ~/.cache/si-hyx-*."""
    base = Path.home() / ".cache"
    return {
        "karaoke": base / "si-hyx-karaoke",
        "chiptune": base / "si-hyx-chiptune",
        "montage": base / "si-hyx-montage",
        "photo": base / "si-hyx-photo",
    }


def probe_dir_writable(path: str) -> tuple[bool, str]:
    """Проверяет возможность записи в каталог (не создавая целевую подпапку заранее)."""
    return _probe_portable_target(path)


def is_in_onedrive(path: str | None = None) -> bool:
    """True, если *path* (по умолчанию APP_DIR) находится внутри папки OneDrive."""
    target = os.path.abspath(path or APP_DIR or ".")
    if not target:
        return False
    norm_target = os.path.normcase(target)
    for var in ("OneDrive", "OneDriveCommercial", "OneDriveConsumer"):
        root = os.environ.get(var, "").strip()
        if not root:
            continue
        try:
            norm_root = os.path.normcase(os.path.abspath(root))
            if os.path.commonpath([norm_target, norm_root]) == norm_root:
                return True
        except ValueError:
            continue
    return False


def is_removable_drive(path: str | None = None) -> bool:
    """True на Windows, если *path* лежит на съёмном диске (USB-флешка / SD)."""
    if not IS_WIN:
        return False
    target = os.path.abspath(path or DATA_DIR or APP_DIR or ".")
    drive, _tail = os.path.splitdrive(target)
    if not drive:
        return False
    root = drive + ("\\" if not drive.endswith("\\") else "")
    try:
        import ctypes
        DRIVE_REMOVABLE = 2
        return int(ctypes.windll.kernel32.GetDriveTypeW(root)) == DRIVE_REMOVABLE
    except Exception:
        return False


def system_mode_marker_path() -> str:
    """Файл-маркер системного режима ``<APP_DIR>/.use_system_data``."""
    return os.path.join(APP_DIR, ".use_system_data")


def mode_marker_path(target_data: str | None = None) -> str:
    """Файл-маркер инициализированного портативного режима ``<data>/.mode``."""
    root = target_data or DATA_DIR or os.path.join(APP_DIR, "data")
    return os.path.join(root, ".mode")


def migrated_marker_path(target_data: str | None = None) -> str:
    """Журнал выполненной миграции ``<data>/.migrated.json``."""
    root = target_data or DATA_DIR or os.path.join(APP_DIR, "data")
    return os.path.join(root, ".migrated.json")


def strict_tmp_marker_path(target_data: str | None = None) -> str:
    """Маркер строгого режима временных файлов ``<data>/.strict_tmp``."""
    root = target_data or DATA_DIR
    return os.path.join(root, ".strict_tmp") if root else ""


def is_strict_tmp() -> bool:
    """True, если включён строгий режим хранения временных файлов в ``data/tmp``."""
    env_flag = os.environ.get("SI_HYX_STRICT_TMP", "").strip().lower()
    if env_flag in _TRUTHY:
        return bool(IS_PORTABLE and DATA_DIR)
    if env_flag in _FALSY:
        return False
    if not (IS_PORTABLE and DATA_DIR):
        return False
    return os.path.isfile(strict_tmp_marker_path())


def apply_strict_tmp(enabled: bool) -> str:
    """Перенаправляет TEMP/TMP/TMPDIR и tempfile.tempdir в ``data/tmp`` (или
    возвращает системный %TEMP%). Возвращает активный каталог временных файлов."""
    if enabled and IS_PORTABLE and DATA_DIR:
        tmp = temp_dir()
        try:
            os.makedirs(tmp, exist_ok=True)
            os.environ["TEMP"] = tmp
            os.environ["TMP"] = tmp
            os.environ["TMPDIR"] = tmp
            tempfile.tempdir = tmp
            return tmp
        except OSError:
            pass
    os.environ["TEMP"] = _ORIG_TEMP
    os.environ["TMP"] = _ORIG_TEMP
    os.environ["TMPDIR"] = _ORIG_TEMP
    tempfile.tempdir = None
    return _ORIG_TEMP


def set_strict_tmp(enabled: bool) -> bool:
    """Включает или выключает маркер ``data/.strict_tmp`` и применяет TEMP в процессе."""
    if not (IS_PORTABLE and DATA_DIR):
        apply_strict_tmp(False)
        return False
    marker = strict_tmp_marker_path()
    try:
        if enabled:
            os.makedirs(DATA_DIR, exist_ok=True)
            os.makedirs(temp_dir(), exist_ok=True)
            with open(marker, "w", encoding="utf-8") as f:
                f.write("1\n")
        elif os.path.exists(marker):
            os.remove(marker)
    except OSError:
        return is_strict_tmp()
    apply_strict_tmp(bool(enabled))
    return is_strict_tmp()


def update_staging_dir() -> str:
    """Папка загрузки/распаковки обновления: ``data/tmp/update`` в портативном
    режиме, иначе ``%TEMP%/sihyx_update``."""
    if IS_PORTABLE and DATA_DIR:
        return os.path.join(DATA_DIR, "tmp", "update")
    return os.path.join(tempfile.gettempdir(), "sihyx_update")


def legacy_update_staging_dir() -> str:
    """Прежняя системная папка обновлений ``%TEMP%/sihyx_update`` (для дочистки)."""
    return os.path.join(_ORIG_TEMP, "sihyx_update")


def default_bulk_cache_mb() -> int:
    """Общий бюджет кэша постеров + медиа по умолчанию (МБ).
    На съёмном диске в портативном режиме автоматически снижается до 1 ГБ."""
    if IS_PORTABLE and DATA_DIR and is_removable_drive(DATA_DIR):
        return 1024
    return 10240


def data_dir() -> str:
    """Корень пользовательских данных: ``<APP_DIR>/data`` (портативный) или системный ``CONFIG_DIR``."""
    if IS_PORTABLE and DATA_DIR:
        return DATA_DIR
    return _system_config_dir()


def config_dir() -> str:
    """Папка настроек, кук, проектов и состояния интерфейса."""
    if IS_PORTABLE and DATA_DIR:
        path = os.path.join(DATA_DIR, "config")
        try:
            os.makedirs(path, exist_ok=True)
        except OSError:
            pass
        return path
    return _system_config_dir()


def db_dir() -> str:
    """Папка баз данных Shikimori / Anisong / AMQ / истории кадров."""
    if IS_PORTABLE and DATA_DIR:
        path = os.path.join(DATA_DIR, "db")
        try:
            os.makedirs(path, exist_ok=True)
        except OSError:
            pass
        return path
    return config_dir()


def log_dir() -> str:
    """Папка журналов (console.log, crash.log, generation_logs)."""
    if IS_PORTABLE and DATA_DIR:
        path = os.path.join(DATA_DIR, "logs")
        try:
            os.makedirs(path, exist_ok=True)
        except OSError:
            pass
        return path
    return config_dir()


def cache_dir(*parts: str) -> str:
    """Папка очищаемых кэшей (в портативном режиме — ``data/cache/...``)."""
    if IS_PORTABLE and DATA_DIR:
        base = os.path.join(DATA_DIR, "cache")
    else:
        base = os.path.join(_system_local_cache_base(), "cache")
    return os.path.join(base, *parts) if parts else base


def app_cache_dir(portable_name: str, legacy_config_name: str | None = None) -> str:
    """Кэш приложения: ``data/cache/<portable_name>`` в портативном режиме,
    иначе ``<CONFIG_DIR>/<legacy_config_name>`` (для обратной совместимости)."""
    if IS_PORTABLE and DATA_DIR:
        return os.path.join(DATA_DIR, "cache", portable_name)
    if legacy_config_name:
        return os.path.join(config_dir(), legacy_config_name)
    return cache_dir(portable_name)


def runtime_dir(*parts: str) -> str:
    """Папка изолированных ML-рантаймов (в портативном режиме — ``data/runtime/...``)."""
    if IS_PORTABLE and DATA_DIR:
        base = os.path.join(DATA_DIR, "runtime")
    else:
        base = os.path.join(_system_local_cache_base(), "runtime")
    return os.path.join(base, *parts) if parts else base


def temp_dir(*parts: str) -> str:
    """Папка временных файлов (в портативном режиме — ``data/tmp/...``)."""
    if IS_PORTABLE and DATA_DIR:
        base = os.path.join(DATA_DIR, "tmp")
    else:
        base = tempfile.gettempdir()
    return os.path.join(base, *parts) if parts else base


# ── Специализированные пути компонентов ───────────────────────────────────────

def shapes_dir() -> str:
    return os.path.join(config_dir(), "shapes")


def subs_dir() -> str:
    """Папка отредактированных / созданных / синхронизированных субтитров."""
    if IS_PORTABLE and DATA_DIR:
        return os.path.join(config_dir(), "subs")
    return config_dir()


def siquester_paths() -> tuple[Path, Path, Path]:
    """(SAVE_FILE, TABS_FILE, SETTINGS_FILE) для SiQuesterHYX."""
    if IS_PORTABLE and DATA_DIR:
        root = Path(config_dir()) / "siquester"
        return root / "save.json", root / "tabs.json", root / "settings.json"
    home = Path.home()
    return (
        home / ".sigame_stats_save.json",
        home / ".sigame_stats_tabs.json",
        home / ".sigame_stats_settings.json",
    )


def rapidocr_dir() -> Path:
    if IS_PORTABLE and DATA_DIR:
        return Path(cache_dir("models_dl", "rapidocr-3.9.2"))
    root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".cache")
    return root / "SI-HYX" / "rapidocr-3.9.2"


def head_detect_model() -> Path:
    if IS_PORTABLE and DATA_DIR:
        return Path(cache_dir("models_dl", "anime-head-detect-v2.0s")) / "model.onnx"
    root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".cache")
    return root / "SI-HYX" / "anime-head-detect-v2.0s" / "model.onnx"


def karaoke_cache_dir(*parts: str) -> Path:
    env_root = os.environ.get("SI_HYX_KARAOKE_CACHE", "").strip()
    if env_root:
        base = Path(os.path.expanduser(env_root))
    elif IS_PORTABLE and DATA_DIR:
        base = Path(cache_dir("models_dl", "karaoke"))
    else:
        base = Path.home() / ".cache" / "si-hyx-karaoke"
    return base.joinpath(*parts) if parts else base


def chiptune_cache_dir(*parts: str) -> Path:
    env_root = os.environ.get("SI_HYX_CHIPTUNE_CACHE", "").strip()
    if env_root:
        base = Path(os.path.expanduser(env_root))
    elif IS_PORTABLE and DATA_DIR:
        base = Path(cache_dir("models_dl", "chiptune"))
    else:
        base = Path.home() / ".cache" / "si-hyx-chiptune"
    return base.joinpath(*parts) if parts else base


def montage_cache_dir(*parts: str) -> Path:
    env_root = os.environ.get("SI_HYX_MONTAGE_CACHE", "").strip()
    if env_root:
        base = Path(os.path.expanduser(env_root))
    elif IS_PORTABLE and DATA_DIR:
        base = Path(cache_dir("models_dl", "montage"))
    else:
        base = Path.home() / ".cache" / "si-hyx-montage"
    return base.joinpath(*parts) if parts else base


def photo_mcp_cache_dir(*parts: str) -> Path:
    if IS_PORTABLE and DATA_DIR:
        base = Path(cache_dir("models_dl", "photo"))
    else:
        base = Path.home() / ".cache" / "si-hyx-photo"
    return base.joinpath(*parts) if parts else base


# ── Кэши и переменные окружения сторонних инструментов ────────────────────────

def ytdlp_cache_dir() -> str:
    return cache_dir("tools", "yt-dlp")


def ytdlp_cache_args() -> list[str]:
    """Аргументы ``--cache-dir`` для yt-dlp, убирающие след в ``~/.cache/yt-dlp``."""
    d = ytdlp_cache_dir()
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:
        return ["--no-cache-dir"]
    return ["--cache-dir", d]


def deno_cache_dir() -> str:
    return cache_dir("tools", "deno")


def xdg_cache_dir() -> str:
    return cache_dir("tools", "xdg")


def uv_cache_dir() -> str:
    return cache_dir("tools", "uv")


def uv_python_dir() -> str:
    return runtime_dir("uv-python")


def hf_cache_dir() -> Path:
    if IS_PORTABLE and DATA_DIR:
        return Path(cache_dir("models_dl", "hf"))
    env_hf = os.environ.get("HF_HOME", "").strip()
    if env_hf:
        return Path(os.path.expanduser(env_hf))
    return karaoke_cache_dir("hf")


def torch_cache_dir() -> Path:
    if IS_PORTABLE and DATA_DIR:
        return Path(cache_dir("models_dl", "torch"))
    env_torch = os.environ.get("TORCH_HOME", "").strip()
    if env_torch:
        return Path(os.path.expanduser(env_torch))
    return karaoke_cache_dir("torch")


def apply_process_env() -> None:
    """Выставляет переменные окружения процесса на старте (до импорта PyQt6)."""
    global _APPLIED_ENV_DATA_DIR

    def _set_default(key: str, value: str) -> None:
        if key not in os.environ:
            os.environ[key] = value
            _APPLIED_ENV_KEYS.add(key)

    # Сцена холста крошечная (~30 строк QML) — дисковый кэш в %LOCALAPPDATA% не нужен.
    _set_default("QML_DISABLE_DISK_CACHE", "1")
    _set_default("DENO_DIR", deno_cache_dir())
    _set_default("XDG_CACHE_HOME", xdg_cache_dir())
    if IS_PORTABLE and DATA_DIR:
        if not is_explicit_data_dir():
            os.environ["SI_HYX_DATA_DIR"] = DATA_DIR
            _APPLIED_ENV_DATA_DIR = DATA_DIR
            _APPLIED_ENV_KEYS.add("SI_HYX_DATA_DIR")
        _set_default("HF_HOME", str(hf_cache_dir()))
        _set_default("TORCH_HOME", str(torch_cache_dir()))
        _set_default("UV_CACHE_DIR", uv_cache_dir())
        _set_default("UV_PYTHON_INSTALL_DIR", uv_python_dir())
        _set_default("SI_HYX_CHIPTUNE_MODELS", str(chiptune_cache_dir("models")))
        _set_default("SI_HYX_KARAOKE_CACHE", str(karaoke_cache_dir()))
        if is_strict_tmp():
            apply_strict_tmp(True)


def clean_relaunch_env(env: dict[str, str] | None = None,
                       *, strip_data_dir: str | None = None) -> dict[str, str]:
    """Очищает окружение перед перезапуском самого SI-HYX от авто-выставленных
    переменных ``apply_process_env()`` (прежде всего ``SI_HYX_DATA_DIR`` и кэшей
    внутри ``DATA_DIR``), чтобы новый процесс заново определил режим хранения."""
    out = os.environ.copy() if env is None else dict(env)
    for key in tuple(_APPLIED_ENV_KEYS):
        out.pop(key, None)
    if not is_explicit_data_dir():
        out.pop("SI_HYX_DATA_DIR", None)

    check_roots = [r for r in (DATA_DIR, strip_data_dir) if r]
    if check_roots:
        norm_roots = [os.path.normcase(os.path.abspath(r)) for r in check_roots]
        env_data = out.get("SI_HYX_DATA_DIR", "").strip()
        if env_data:
            try:
                norm_env = os.path.normcase(os.path.abspath(env_data))
                if any(norm_env == nr for nr in norm_roots):
                    out.pop("SI_HYX_DATA_DIR", None)
            except OSError:
                pass
        for key in ("DENO_DIR", "XDG_CACHE_HOME", "HF_HOME", "TORCH_HOME",
                    "UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR",
                    "SI_HYX_CHIPTUNE_MODELS", "SI_HYX_KARAOKE_CACHE",
                    "TEMP", "TMP", "TMPDIR"):
            val = out.get(key, "")
            if not val:
                continue
            try:
                norm_val = os.path.normcase(os.path.abspath(val))
                if any(os.path.commonpath([norm_val, nr]) == nr for nr in norm_roots):
                    if key in ("TEMP", "TMP", "TMPDIR"):
                        out[key] = _ORIG_TEMP
                    else:
                        out.pop(key, None)
            except ValueError:
                continue
    return out


def apply_subprocess_env(env: dict[str, str] | None = None) -> dict[str, str]:
    """Добавляет пути кэшей сторонних инструментов в словарь окружения дочернего процесса."""
    out = os.environ.copy() if env is None else env
    out.setdefault("DENO_DIR", deno_cache_dir())
    out.setdefault("XDG_CACHE_HOME", xdg_cache_dir())
    out.setdefault("SI_HYX_CHIPTUNE_MODELS", str(chiptune_cache_dir("models")))
    if IS_PORTABLE and DATA_DIR:
        out["SI_HYX_DATA_DIR"] = DATA_DIR
        out["DENO_DIR"] = deno_cache_dir()
        out["XDG_CACHE_HOME"] = xdg_cache_dir()
        out["HF_HOME"] = str(hf_cache_dir())
        out["TORCH_HOME"] = str(torch_cache_dir())
        out["UV_CACHE_DIR"] = uv_cache_dir()
        out["UV_PYTHON_INSTALL_DIR"] = uv_python_dir()
        out["SI_HYX_CHIPTUNE_MODELS"] = str(chiptune_cache_dir("models"))
        out["SI_HYX_KARAOKE_CACHE"] = str(karaoke_cache_dir())
        if is_strict_tmp():
            tmp = temp_dir()
            try:
                os.makedirs(tmp, exist_ok=True)
            except OSError:
                pass
            out["TEMP"] = tmp
            out["TMP"] = tmp
            out["TMPDIR"] = tmp
    else:
        out.setdefault("HF_HOME", str(hf_cache_dir()))
        out.setdefault("TORCH_HOME", str(torch_cache_dir()))
    return out


# ── Переносимые пути и безопасные фолбэки (Этап 2) ────────────────────────────

def _rel_under(path: str, root: str) -> str | None:
    if not path or not root:
        return None
    try:
        p_abs = os.path.abspath(path)
        r_abs = os.path.abspath(root)
        if os.path.commonpath([os.path.normcase(p_abs), os.path.normcase(r_abs)]) != os.path.normcase(r_abs):
            return None
        rel = os.path.relpath(p_abs, r_abs)
        if rel in (".", "") or rel.startswith(".."):
            return None
        return rel.replace("\\", "/")
    except ValueError:
        return None


def _join_safe(root: str, rel: str) -> str:
    if not root or not rel:
        return ""
    parts = [seg for seg in rel.replace("\\", "/").split("/") if seg and seg != "."]
    if not parts or any(seg == ".." for seg in parts):
        return ""
    base = os.path.abspath(root)
    full = os.path.abspath(os.path.join(base, *parts))
    try:
        if os.path.commonpath([os.path.normcase(base), os.path.normcase(full)]) != os.path.normcase(base):
            return ""
    except ValueError:
        return ""
    return full


def encode_portable_path(path: str) -> str:
    """Кодирует путь внутри ``CONFIG_DIR`` / ``DATA_DIR`` / ``APP_DIR`` в
    переносимый вид (``@config/...``, ``@data/...``, ``@app/...``).
    Внешние пути возвращаются без изменений."""
    raw = str(path or "").strip()
    if not raw or raw.startswith(("@config/", "@data/", "@app/")):
        return raw
    rel = _rel_under(raw, config_dir())
    if rel is not None:
        return f"@config/{rel}"
    if IS_PORTABLE and DATA_DIR:
        rel = _rel_under(raw, DATA_DIR)
        if rel is not None:
            return f"@data/{rel}"
    rel = _rel_under(raw, APP_DIR)
    if rel is not None:
        return f"@app/{rel}"
    return raw


def decode_portable_path(path: str) -> str:
    """Разворачивает переносимый путь ``@config/...``, ``@data/...``, ``@app/...``
    в абсолютный путь текущей установки."""
    raw = str(path or "").strip()
    if not raw:
        return ""
    if raw.startswith("@config/"):
        return _join_safe(config_dir(), raw[len("@config/"):])
    if raw.startswith("@data/"):
        return _join_safe(data_dir(), raw[len("@data/"):])
    if raw.startswith("@app/"):
        return _join_safe(APP_DIR, raw[len("@app/"):])
    return raw


def path_drive_exists(path: str) -> bool:
    """True, если корень/диск пути существует в системе (защита от чужих букв дисков)."""
    raw = str(path or "").strip()
    if not raw:
        return False
    if IS_WIN:
        drive, _tail = os.path.splitdrive(raw)
        if drive:
            root = drive + ("\\" if not drive.endswith("\\") else "")
            return os.path.exists(root)
    return True


def sanitize_existing_dir(path: str) -> str:
    """Декодирует путь и возвращает его, только если каталог существует (иначе '')."""
    decoded = decode_portable_path(path)
    if not decoded or not path_drive_exists(decoded):
        return ""
    return decoded if os.path.isdir(decoded) else ""


def sanitize_existing_file(path: str) -> str:
    """Декодирует путь и возвращает его, только если файл существует (иначе '')."""
    decoded = decode_portable_path(path)
    if not decoded or not path_drive_exists(decoded):
        return ""
    return decoded if os.path.isfile(decoded) else ""


def _looks_like_legacy_config_path(path: str) -> bool:
    norm = str(path or "").replace("\\", "/").lower()
    return (
        "/unified_media_tool/" in norm
        or "/.unified_media_tool/" in norm
        or "/data/config/" in norm
    )


def rebind_config_file(path: str, *, extra_dirs: tuple[str, ...] = ()) -> str:
    """Восстанавливает путь к файлу настроек/кук/субтитров после переезда папки.

    Если путь задан через ``@config/...`` / ``@data/...`` / ``@app/...`` —
    разворачивает его. Если абсолютный файл не найден и путь указывал внутрь
    старого ``CONFIG_DIR``, ищет файл с тем же именем в текущем ``subs_dir()``,
    ``config_dir()`` и *extra_dirs*."""
    raw = str(path or "").strip()
    if not raw:
        return ""
    decoded = decode_portable_path(raw)
    if decoded and os.path.isfile(decoded):
        return decoded
    if not decoded:
        return ""
    base = os.path.basename(decoded)
    if not base:
        return decoded
    search_dirs = [subs_dir(), config_dir(), *extra_dirs]
    seen: set[str] = set()
    if raw.startswith(("@config/", "@data/")) or _looks_like_legacy_config_path(decoded):
        for folder in search_dirs:
            if not folder:
                continue
            key = os.path.normcase(os.path.abspath(folder))
            if key in seen:
                continue
            seen.add(key)
            cand = os.path.join(folder, base)
            if os.path.isfile(cand):
                return os.path.normpath(cand)
    return decoded


# ── Фигуры «Монтажа» (shapes/shape_<rrggbb>.png) ──────────────────────────────

def extract_shape_color(path: str) -> str | None:
    """Если *path* указывает на одноцветную PNG-плашку ``shapes/shape_<rrggbb>.png``,
    возвращает ``'#rrggbb'``, иначе ``None``."""
    raw = str(path or "").strip()
    if not raw:
        return None
    norm = raw.replace("\\", "/")
    parts = [p for p in norm.split("/") if p]
    if len(parts) < 2:
        return None
    if parts[-2].lower() != "shapes":
        return None
    m = _SHAPE_NAME_RX.match(parts[-1])
    if not m:
        return None
    return "#" + m.group(1).lower()


def _solid_rgb_png_bytes(width: int, height: int, r: int, g: int, b: int) -> bytes:
    """Минимальный валидный 24-bit RGB PNG одного цвета без Qt/Pillow."""
    def _chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    row = b"\x00" + bytes((r, g, b)) * width
    raw = row * height
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(raw, 6))
        + _chunk(b"IEND", b"")
    )


def ensure_shape_png(color: str, folder: str | None = None) -> str:
    """Гарантирует существование 64×64 PNG-плашки цвета *color* в *folder*
    (по умолчанию ``shapes_dir()``) и возвращает абсолютный путь."""
    col = str(color or "#ffffff").strip().lower()
    if not _COLOR_RX.fullmatch(col):
        col = "#ffffff"
    target_dir = folder or shapes_dir()
    os.makedirs(target_dir, exist_ok=True)
    path = os.path.join(target_dir, f"shape_{col[1:]}.png")
    if os.path.isfile(path):
        return path
    r = int(col[1:3], 16)
    g = int(col[3:5], 16)
    b = int(col[5:7], 16)
    payload = _solid_rgb_png_bytes(_SHAPE_PX, _SHAPE_PX, r, g, b)
    tmp = f"{path}.{os.getpid()}.tmp.png"
    with open(tmp, "wb") as f:
        f.write(payload)
    try:
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
    return path


def rebind_shape_path(path: str, folder: str | None = None) -> str:
    """Перепривязывает путь к фигуре ``shapes/shape_<hex>.png`` к текущему
    каталогу фигур (и при необходимости перегенерирует PNG).

    Если *path* — не фигура, возвращает его без изменений."""
    raw = str(path or "").strip()
    if not raw:
        return raw
    color = extract_shape_color(raw)
    if color is None:
        return raw
    target_dir = folder or shapes_dir()
    decoded = decode_portable_path(raw)
    is_encoded = raw.startswith(("@config/", "@data/", "@app/"))
    if is_encoded or _looks_like_legacy_config_path(decoded) or not os.path.isfile(decoded):
        try:
            return ensure_shape_png(color, target_dir)
        except OSError:
            return decoded or raw
    # Если файл уже лежит в текущем каталоге фигур — оставляем как есть.
    try:
        cur = os.path.normcase(os.path.abspath(target_dir))
        parent = os.path.normcase(os.path.dirname(os.path.abspath(decoded)))
        if parent == cur:
            return decoded
    except OSError:
        pass
    return decoded

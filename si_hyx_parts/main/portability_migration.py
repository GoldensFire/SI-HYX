# -*- coding: utf-8 -*-
# SI-HYX — Copyright (C) 2026 GoldensFire; GNU GPL v3 or later.
# See LICENSE and the public module for attribution and API.
"""Миграция данных в портативный режим, импорт папки data/ и учёт хранилища.

Не-Qt часть модуля (сканирование, копирование с sqlite3.backup, перепривязка
путей, импорт, подсчёт размеров и очистка кэшей) работает на чистом stdlib и
может вызываться из тестов и CLI без запуска QApplication.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import threading
import time
from typing import Callable

import app_paths as _app_paths

_SPACE_MARGIN_BYTES = 512 * 1024 * 1024  # 512 МиБ запаса при миграции
_SKIP_DIR_NAMES = frozenset({"venv", "dml-venv", "mcp-venv", ".venv", "__pycache__"})
_SQLITE_SIDE_SUFFIXES = ("-wal", "-shm", "-journal")
_SUB_FILE_RX = re.compile(
    r"(?:_edited\.ass|_created\.ass|_sync\.(?:srt|ass|vtt))$",
    re.IGNORECASE,
)
_CONFIG_TOP_FILES = (
    "settings.json",
    "settings.json.bak",
    "settings.json.1",
    "settings.json.2",
    "settings.json.3",
    "settings.json.4",
    "settings.json.5",
    "cookies.txt",
    "editor_settings.json",
    "montage_project.json",
    "subtitle_presets.json",
    "montage_ai_projects.json",
    "photo_ai_images.json",
    "gemini_usage.json",
    "skipped_update.txt",
)
_DB_TOP_FILES = (
    "animepack_shikimori_db.json",
    "animepack_shikimori_db.json.memo.sqlite",
    "catalog_levels.json",
    "animepack_amq_library.json",
    "animepack_anisong.sqlite",
    "animepack_frames_used.json",
    "animepack_episode_sources.json",
    "karaoke_mugen_index.json",
)


@dataclass
class MigrationItem:
    src: str
    dst: str
    kind: str  # "file" | "dir" | "sqlite"
    group: str
    size: int = 0
    file_count: int = 1
    label: str = ""


@dataclass
class LegacyScan:
    groups: dict[str, dict] = field(default_factory=dict)
    total_bytes: int = 0
    skipped_venvs: list[str] = field(default_factory=list)
    legacy_roots: list[str] = field(default_factory=list)
    legacy_config_dir: str = ""
    has_data: bool = False


def format_bytes(size: int) -> str:
    """Форматирует размер в байтах в человекочитаемую строку (Б/КБ/МБ/ГБ)."""
    val = max(0, int(size or 0))
    if val < 1024:
        return f"{val} Б"
    if val < 1024 * 1024:
        return f"{val / 1024:.1f} КБ"
    if val < 1024 * 1024 * 1024:
        return f"{val / (1024 * 1024):.1f} МБ"
    return f"{val / (1024 * 1024 * 1024):.2f} ГБ"


def free_disk_bytes(path: str) -> int:
    """Свободное место на диске для *path* (идёт вверх до существующего каталога)."""
    try:
        loc = Path(os.path.abspath(path or "."))
        while not loc.exists() and loc != loc.parent:
            loc = loc.parent
        return int(shutil.disk_usage(loc).free)
    except OSError:
        return 0


def _is_venv_dir_name(name: str) -> bool:
    low = (name or "").lower()
    return low in _SKIP_DIR_NAMES or low.endswith("-venv")


def _is_sqlite_file(name: str) -> bool:
    low = (name or "").lower()
    return low.endswith(".sqlite") or low.endswith(".db")


def _is_sqlite_sidecar(name: str) -> bool:
    low = (name or "").lower()
    return any(low.endswith(sfx) for sfx in _SQLITE_SIDE_SUFFIXES)


def _dir_stats(root: str, *, skip_venvs: bool = False,
               skipped_venvs: list[str] | None = None) -> tuple[int, int]:
    """Возвращает (bytes, file_count) каталога *root* без следования по симлинкам."""
    total_bytes = 0
    file_count = 0
    if not root or not os.path.isdir(root):
        return 0, 0
    for dirpath, dirnames, filenames in os.walk(root):
        if skip_venvs:
            kept = []
            for d in dirnames:
                if _is_venv_dir_name(d):
                    if skipped_venvs is not None:
                        skipped_venvs.append(os.path.join(dirpath, d))
                else:
                    kept.append(d)
            dirnames[:] = kept
        for fname in filenames:
            if _is_sqlite_sidecar(fname):
                continue
            fpath = os.path.join(dirpath, fname)
            try:
                if os.path.islink(fpath):
                    continue
                total_bytes += os.path.getsize(fpath)
                file_count += 1
            except OSError:
                continue
    return total_bytes, file_count


def _same_path(a: str, b: str) -> bool:
    if not a or not b:
        return False
    try:
        return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))
    except OSError:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _is_subpath(child: str, parent: str) -> bool:
    if not child or not parent:
        return False
    try:
        c = os.path.normcase(os.path.realpath(child))
        p = os.path.normcase(os.path.realpath(parent))
        return os.path.commonpath([c, p]) == p
    except (OSError, ValueError):
        return False


def _app_version() -> str:
    try:
        import config
        return str(getattr(config, "APP_VERSION", "") or "")
    except Exception:
        return ""


# ── Маркеры режима ───────────────────────────────────────────────────────────

def should_prompt_startup_migration() -> bool:
    """True, если портативный режим ещё не инициализирован (нет ``.mode`` и
    ``.migrated.json``). Учитывает и пользователей v0.8.0, у которых из-за
    авто-выставления ``SI_HYX_DATA_DIR`` создался пустой ``data/config/settings.json``
    без маркера ``.mode``."""
    if not (_app_paths.IS_PORTABLE and _app_paths.DATA_DIR):
        return False
    if _app_paths.is_explicit_data_dir():
        return False
    if os.path.isfile(_app_paths.system_mode_marker_path()):
        return False
    if os.path.isfile(_app_paths.mode_marker_path()):
        return False
    if os.path.isfile(_app_paths.migrated_marker_path()):
        return False
    return True


def write_mode_marker(target_data_dir: str | None = None,
                      mode: str = "portable", *, fresh: bool = False) -> bool:
    root = target_data_dir or _app_paths.DATA_DIR
    if not root:
        return False
    marker = _app_paths.mode_marker_path(root)
    payload = {
        "mode": mode,
        "fresh": bool(fresh),
        "version": _app_version(),
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    try:
        os.makedirs(root, exist_ok=True)
        tmp = f"{marker}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp, marker)
        return True
    except OSError:
        return False


def write_system_mode_marker(clean_empty_data: bool = True) -> bool:
    """Создаёт ``<APP_DIR>/.use_system_data`` и при желании убирает пустую ``data/``."""
    marker = _app_paths.system_mode_marker_path()
    try:
        with open(marker, "w", encoding="utf-8") as f:
            f.write("1\n")
    except OSError:
        return False
    if clean_empty_data and _app_paths.DATA_DIR and os.path.isdir(_app_paths.DATA_DIR):
        _remove_empty_dirs(_app_paths.DATA_DIR)
    return True


def remove_system_mode_marker() -> bool:
    marker = _app_paths.system_mode_marker_path()
    try:
        if os.path.exists(marker):
            os.remove(marker)
        return True
    except OSError:
        return False


def _remove_empty_dirs(root: str) -> None:
    """Удаляет пустые подпапки и сам *root*, если в нём нет ни одного файла."""
    try:
        for dirpath, _dirnames, filenames in os.walk(root):
            if filenames:
                return
        for dirpath, _dirnames, _filenames in os.walk(root, topdown=False):
            try:
                os.rmdir(dirpath)
            except OSError:
                return
    except OSError:
        pass


# ── Сканирование старых системных данных ──────────────────────────────────────

def scan_legacy_data(
    target_data_dir: str | None = None,
    *,
    legacy_config_override: str | None = None,
    include_system_extras: bool = True,
) -> LegacyScan:
    """Сканирует старые системные папки SI-HYX и строит план переноса в *target_data_dir*."""
    target = os.path.abspath(
        target_data_dir or _app_paths.DATA_DIR or os.path.join(_app_paths.APP_DIR, "data")
    )
    cfg_dst = os.path.join(target, "config")
    db_dst = os.path.join(target, "db")
    cache_dst = os.path.join(target, "cache")
    models_dst = os.path.join(cache_dst, "models_dl")

    groups: dict[str, dict] = {
        "config": {
            "title": "Настройки, ключи API, куки, SiQuester, проекты Монтажа",
            "description": "settings.json, cookies, проекты и фигуры Монтажа, вкладки SiQuesterHYX",
            "required": True,
            "bytes": 0,
            "file_count": 0,
            "items": [],
        },
        "db": {
            "title": "База Shikimori / Anisong / Поиск по сабам",
            "description": "Локальная база аниме/манги, мемоизация API, AnisongDB и корпус субтитров",
            "required": False,
            "bytes": 0,
            "file_count": 0,
            "items": [],
        },
        "caches": {
            "title": "Кэш обложек, постеров и медиа",
            "description": "Может занимать до 10 ГБ — можно снять галочку для экономии места",
            "required": False,
            "bytes": 0,
            "file_count": 0,
            "items": [],
        },
        "models": {
            "title": "Скачанные модели OCR / Детектора / Караоке / Монтажа",
            "description": "ONNX-модели и веса (непереносимые Python venv пропускаются)",
            "required": False,
            "bytes": 0,
            "file_count": 0,
            "items": [],
        },
    }

    skipped_venvs: list[str] = []
    legacy_roots: list[str] = []

    def _add_file(group: str, src: str, dst: str, label: str = "") -> None:
        if not src or not os.path.isfile(src) or _same_path(src, dst):
            return
        try:
            sz = os.path.getsize(src)
        except OSError:
            return
        kind = "sqlite" if _is_sqlite_file(src) else "file"
        item = MigrationItem(src=src, dst=dst, kind=kind, group=group,
                             size=sz, file_count=1, label=label or os.path.basename(src))
        g = groups[group]
        g["items"].append(item)
        g["bytes"] += sz
        g["file_count"] += 1

    def _add_dir(group: str, src: str, dst: str, label: str = "", *,
                 skip_venvs: bool = False) -> None:
        if not src or not os.path.isdir(src) or _same_path(src, dst):
            return
        sz, cnt = _dir_stats(src, skip_venvs=skip_venvs,
                             skipped_venvs=skipped_venvs if skip_venvs else None)
        if cnt <= 0:
            return
        item = MigrationItem(src=src, dst=dst, kind="dir", group=group,
                             size=sz, file_count=cnt, label=label or os.path.basename(src))
        g = groups[group]
        g["items"].append(item)
        g["bytes"] += sz
        g["file_count"] += cnt

    old_cfg = os.path.abspath(legacy_config_override) if legacy_config_override else _app_paths.legacy_config_dir()
    if os.path.isdir(old_cfg) and not _same_path(old_cfg, cfg_dst) and not _is_subpath(old_cfg, target):
        legacy_roots.append(old_cfg)
        # 1) config files
        for name in _CONFIG_TOP_FILES:
            _add_file("config", os.path.join(old_cfg, name), os.path.join(cfg_dst, name))
        try:
            with os.scandir(old_cfg) as it:
                for entry in it:
                    if not entry.is_file():
                        continue
                    low = entry.name.lower()
                    if low.startswith("cookies_") and low.endswith(".txt"):
                        _add_file("config", entry.path, os.path.join(cfg_dst, entry.name))
                    elif _SUB_FILE_RX.search(entry.name):
                        _add_file("config", entry.path, os.path.join(cfg_dst, "subs", entry.name))
        except OSError:
            pass
        _add_dir("config", os.path.join(old_cfg, "shapes"), os.path.join(cfg_dst, "shapes"), "shapes")
        _add_dir("config", os.path.join(old_cfg, "subs"), os.path.join(cfg_dst, "subs"), "subs")
        _add_dir("config", os.path.join(old_cfg, "partial_packs"), os.path.join(cfg_dst, "partial_packs"), "partial_packs")

        # 2) DB files
        for name in _DB_TOP_FILES:
            _add_file("db", os.path.join(old_cfg, name), os.path.join(db_dst, name))
        _add_dir("db", os.path.join(old_cfg, "db_panel_snapshot"),
                 os.path.join(db_dst, "db_panel_snapshot"), "db_panel_snapshot")
        _add_dir("db", os.path.join(old_cfg, "sub_search"),
                 os.path.join(cache_dst, "sub_search"), "sub_search")

        # 3) Bulk caches
        for old_name, new_name in (
            ("animepack_posters", "posters"),
            ("animepack_media", "media"),
            ("animepack_covers", "covers"),
            ("shikimori_covers", "shikimori_covers"),
            ("thumb_cache", "thumb_cache"),
        ):
            _add_dir("caches", os.path.join(old_cfg, old_name),
                     os.path.join(cache_dst, new_name), new_name)

    if include_system_extras:
        # SiQuesterHYX in home root
        siq_old = _app_paths.legacy_siquester_paths()
        siq_names = ("save.json", "tabs.json", "settings.json")
        for src_p, dst_name in zip(siq_old, siq_names):
            src_str = str(src_p)
            if os.path.isfile(src_str):
                legacy_roots.append(src_str)
                _add_file("config", src_str, os.path.join(cfg_dst, "siquester", dst_name),
                          f"SiQuester/{dst_name}")

        # 4) LocalAppData models
        old_local = _app_paths.legacy_local_app_dir()
        if os.path.isdir(old_local) and not _is_subpath(old_local, target):
            added_local = False
            for sub in ("rapidocr-3.9.2", "anime-head-detect-v2.0s"):
                src_sub = os.path.join(old_local, sub)
                if os.path.isdir(src_sub):
                    added_local = True
                    _add_dir("models", src_sub, os.path.join(models_dst, sub), sub)
            if added_local or os.path.isdir(os.path.join(old_local, "cache")):
                legacy_roots.append(old_local)

        # ~/.cache/si-hyx-*
        for key, path_obj in _app_paths.legacy_cache_dirs().items():
            src_str = str(path_obj)
            if os.path.isdir(src_str) and not _is_subpath(src_str, target):
                legacy_roots.append(src_str)
                _add_dir("models", src_str, os.path.join(models_dst, key),
                         f"si-hyx-{key}", skip_venvs=True)

    total_bytes = sum(g["bytes"] for g in groups.values())
    has_data = any(g["file_count"] > 0 for g in groups.values())
    return LegacyScan(
        groups=groups,
        total_bytes=total_bytes,
        skipped_venvs=skipped_venvs,
        legacy_roots=legacy_roots,
        legacy_config_dir=old_cfg,
        has_data=has_data,
    )


# ── Безопасное копирование файлов и SQLite ───────────────────────────────────

def copy_sqlite_safe(src: str, dst: str) -> None:
    """Копирует SQLite-базу через ``sqlite3.Connection.backup()`` (сохраняя WAL)
    во временный файл и атомарно заменяет *dst*. При не-SQLite падает на copy2."""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = f"{dst}.{os.getpid()}.migtmp"
    try:
        if os.path.exists(tmp):
            os.remove(tmp)
    except OSError:
        pass
    try:
        src_conn = sqlite3.connect(src, timeout=10.0)
        try:
            dst_conn = sqlite3.connect(tmp, timeout=10.0)
            try:
                src_conn.backup(dst_conn)
                dst_conn.commit()
            finally:
                dst_conn.close()
        finally:
            src_conn.close()
        os.replace(tmp, dst)
        return
    except (sqlite3.Error, OSError):
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
    shutil.copy2(src, dst)


def _copy_file_atomic(src: str, dst: str) -> None:
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = f"{dst}.{os.getpid()}.migtmp"
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    except OSError:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        shutil.copy2(src, dst)


# ── Перепривязка внутренних путей после миграции / импорта ────────────────────

def _rel_inside(path: str, old_root: str) -> str | None:
    if not path or not old_root:
        return None
    try:
        p_abs = os.path.abspath(str(path))
        r_abs = os.path.abspath(str(old_root))
        if os.path.commonpath([os.path.normcase(p_abs), os.path.normcase(r_abs)]) != os.path.normcase(r_abs):
            return None
        rel = os.path.relpath(p_abs, r_abs)
        if rel in (".", "") or rel.startswith(".."):
            return None
        return rel.replace("\\", "/")
    except ValueError:
        return None


def _rebind_migrated_file_str(raw: str, old_cfg: str, new_cfg: str, *,
                              encode_tag: bool = True) -> str:
    val = str(raw or "").strip()
    if not val:
        return val
    color = _app_paths.extract_shape_color(val)
    if color is not None:
        try:
            shape_path = _app_paths.ensure_shape_png(color, os.path.join(new_cfg, "shapes"))
            return f"@config/shapes/{os.path.basename(shape_path)}" if encode_tag else shape_path
        except OSError:
            return val
    if val.startswith(("@config/", "@data/", "@app/")):
        return val
    rel = _rel_inside(val, old_cfg)
    if rel is None:
        return val
    base = os.path.basename(val)
    # Отредактированные/синхронизированные сабы переезжают из корня старого CONFIG_DIR в config/subs/
    if "/" not in rel and _SUB_FILE_RX.search(base):
        cand_sub = os.path.join(new_cfg, "subs", base)
        if os.path.isfile(cand_sub):
            return f"@config/subs/{base}" if encode_tag else cand_sub
    cand_direct = os.path.join(new_cfg, *rel.split("/"))
    if os.path.exists(cand_direct):
        return f"@config/{rel}" if encode_tag else cand_direct
    return val


def _save_json_file(path: str, data) -> bool:
    tmp = f"{path}.{os.getpid()}.migtmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return True
    except OSError:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return False


def rewrite_migrated_paths(target_data_dir: str, old_config_dir: str) -> list[str]:
    """Переписывает внутренние абсолютные пути (shapes/, subs/, cookies, prompt)
    в перенесённых JSON-файлах внутри ``target_data_dir/config``."""
    rewritten: list[str] = []
    if not target_data_dir or not old_config_dir:
        return rewritten
    new_cfg = os.path.join(target_data_dir, "config")
    if not os.path.isdir(new_cfg):
        return rewritten

    # 1) settings.json
    settings_path = os.path.join(new_cfg, "settings.json")
    if os.path.isfile(settings_path):
        try:
            with open(settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                changed = False
                yt = data.get("ytdlp")
                if isinstance(yt, dict) and yt.get("cookie_path"):
                    upd = _rebind_migrated_file_str(yt["cookie_path"], old_config_dir, new_cfg, encode_tag=True)
                    if upd != yt["cookie_path"]:
                        yt["cookie_path"] = upd
                        changed = True
                if data.get("prompt_file"):
                    upd = _rebind_migrated_file_str(data["prompt_file"], old_config_dir, new_cfg, encode_tag=True)
                    if upd != data["prompt_file"]:
                        data["prompt_file"] = upd
                        changed = True
                if changed and _save_json_file(settings_path, data):
                    rewritten.append("settings.json")
        except (OSError, ValueError):
            pass

    # 2) montage_project.json
    proj_path = os.path.join(new_cfg, "montage_project.json")
    if os.path.isfile(proj_path):
        try:
            with open(proj_path, "r", encoding="utf-8") as f:
                proj = json.load(f)
            if isinstance(proj, dict):
                changed = False

                def _walk_project(node):
                    nonlocal changed
                    if isinstance(node, dict):
                        for k in ("src", "audio_path", "sub_path", "ext_sub_path"):
                            if isinstance(node.get(k), str) and node[k]:
                                upd = _rebind_migrated_file_str(
                                    node[k], old_config_dir, new_cfg, encode_tag=False,
                                )
                                if upd != node[k]:
                                    node[k] = upd
                                    changed = True
                        for v in node.values():
                            _walk_project(v)
                    elif isinstance(node, list):
                        for v in node:
                            _walk_project(v)

                _walk_project(proj)
                if changed and _save_json_file(proj_path, proj):
                    rewritten.append("montage_project.json")
        except (OSError, ValueError):
            pass

    # 3) editor_settings.json
    ed_path = os.path.join(new_cfg, "editor_settings.json")
    if os.path.isfile(ed_path):
        try:
            with open(ed_path, "r", encoding="utf-8") as f:
                ed = json.load(f)
            if isinstance(ed, dict):
                changed = False

                def _walk_ed(node):
                    nonlocal changed
                    if isinstance(node, dict):
                        for k in ("ext_sub_path", "sub_path", "path", "src"):
                            if isinstance(node.get(k), str) and node[k]:
                                upd = _rebind_migrated_file_str(
                                    node[k], old_config_dir, new_cfg, encode_tag=True,
                                )
                                if upd != node[k]:
                                    node[k] = upd
                                    changed = True
                        for v in node.values():
                            _walk_ed(v)
                    elif isinstance(node, list):
                        for v in node:
                            _walk_ed(v)

                _walk_ed(ed)
                if changed and _save_json_file(ed_path, ed):
                    rewritten.append("editor_settings.json")
        except (OSError, ValueError):
            pass

    return rewritten


# ── Выполнение миграции (Copy-First) ─────────────────────────────────────────

def _backup_and_capture_api_keys(settings_path: str, bak_suffix: str) -> dict[str, str]:
    """Перед заменой существующего ``settings.json`` сохраняет его резервную
    копию и извлекает непустые ``api_keys`` (чтобы не потерять ключи, которые
    пользователь успел ввести заново в v0.8.0)."""
    if not settings_path or not os.path.isfile(settings_path):
        return {}
    bak_path = settings_path + bak_suffix
    try:
        if not os.path.exists(bak_path):
            shutil.copy2(settings_path, bak_path)
    except OSError:
        pass
    try:
        with open(settings_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("api_keys"), dict):
            return {
                str(k): str(v).strip()
                for k, v in data["api_keys"].items()
                if str(v or "").strip()
            }
    except (OSError, ValueError):
        pass
    return {}


def _merge_missing_api_keys(settings_path: str, extra_keys: dict[str, str]) -> bool:
    """Дополняет перенесённый ``settings.json`` непустыми ключами API из
    *extra_keys*, если в перенесённом файле соответствующий ключ отсутствует
    или пуст."""
    if not extra_keys or not settings_path or not os.path.isfile(settings_path):
        return False
    try:
        with open(settings_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return False
        cur = data.get("api_keys")
        if not isinstance(cur, dict):
            cur = {}
            data["api_keys"] = cur
        changed = False
        for k, v in extra_keys.items():
            if v and not str(cur.get(k, "") or "").strip():
                cur[k] = v
                changed = True
        if changed:
            return _save_json_file(settings_path, data)
    except (OSError, ValueError):
        pass
    return False


def execute_migration(
    scan: LegacyScan,
    selected_groups: set[str],
    target_data_dir: str | None = None,
    *,
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict:
    """Копирует выбранные группы старых данных в *target_data_dir* (Copy-First),
    переписывает внутренние пути и записывает ``data/.migrated.json``."""
    target = os.path.abspath(target_data_dir or _app_paths.DATA_DIR)
    os.makedirs(target, exist_ok=True)

    dst_settings_path = os.path.join(target, "config", "settings.json")
    preserved_api_keys: dict[str, str] = {}
    if "config" in selected_groups and os.path.isfile(dst_settings_path):
        preserved_api_keys = _backup_and_capture_api_keys(
            dst_settings_path, ".pre_migration.bak",
        )

    groups_to_run = [g for g in ("config", "db", "caches", "models") if g in selected_groups]
    items: list[MigrationItem] = []
    for gname in groups_to_run:
        items.extend(scan.groups.get(gname, {}).get("items", []))

    total_bytes = sum(it.size for it in items)
    done_bytes = 0
    files_copied = 0
    errors: list[str] = []
    sources_done: list[str] = []
    cancelled = False

    def _emit(label: str) -> None:
        if progress_cb is not None:
            try:
                progress_cb(done_bytes, max(1, total_bytes), label)
            except Exception:
                pass

    for item in items:
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            break
        if item.kind == "sqlite":
            _emit(item.label)
            try:
                copy_sqlite_safe(item.src, item.dst)
                files_copied += 1
                sources_done.append(item.src)
            except Exception as exc:
                errors.append(f"{item.label}: {exc}")
            done_bytes += item.size
            _emit(item.label)
        elif item.kind == "file":
            _emit(item.label)
            try:
                _copy_file_atomic(item.src, item.dst)
                files_copied += 1
                sources_done.append(item.src)
            except Exception as exc:
                errors.append(f"{item.label}: {exc}")
            done_bytes += item.size
            _emit(item.label)
        elif item.kind == "dir":
            skip_venvs = (item.group == "models")
            sources_done.append(item.src)
            for dirpath, dirnames, filenames in os.walk(item.src):
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    break
                if skip_venvs:
                    dirnames[:] = [d for d in dirnames if not _is_venv_dir_name(d)]
                rel_dir = os.path.relpath(dirpath, item.src)
                dst_dir = item.dst if rel_dir == "." else os.path.join(item.dst, rel_dir)
                try:
                    os.makedirs(dst_dir, exist_ok=True)
                except OSError as exc:
                    errors.append(f"{dst_dir}: {exc}")
                    continue
                for fname in filenames:
                    if cancel_event is not None and cancel_event.is_set():
                        cancelled = True
                        break
                    if _is_sqlite_sidecar(fname):
                        continue
                    src_f = os.path.join(dirpath, fname)
                    if os.path.islink(src_f):
                        continue
                    dst_f = os.path.join(dst_dir, fname)
                    try:
                        fsize = os.path.getsize(src_f)
                    except OSError:
                        fsize = 0
                    try:
                        if _is_sqlite_file(fname):
                            copy_sqlite_safe(src_f, dst_f)
                        else:
                            _copy_file_atomic(src_f, dst_f)
                        files_copied += 1
                    except Exception as exc:
                        errors.append(f"{fname}: {exc}")
                    done_bytes += fsize
                    _emit(f"{item.label}/{fname}")

    rewritten: list[str] = []
    if not cancelled:
        if preserved_api_keys:
            _merge_missing_api_keys(dst_settings_path, preserved_api_keys)
        rewritten = rewrite_migrated_paths(target, scan.legacy_config_dir)
        marker_path = _app_paths.migrated_marker_path(target)
        marker_data = {
            "version": _app_version(),
            "migrated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "groups": groups_to_run,
            "sources": sources_done,
            "skipped_venvs": list(scan.skipped_venvs),
            "files_copied": files_copied,
            "bytes_copied": done_bytes,
            "rewritten": rewritten,
            "errors": errors[:50],
        }
        _save_json_file(marker_path, marker_data)
        write_mode_marker(target, mode="portable", fresh=False)

    return {
        "files_copied": files_copied,
        "bytes_copied": done_bytes,
        "errors": errors,
        "skipped_venvs": list(scan.skipped_venvs),
        "rewritten": rewritten,
        "cancelled": cancelled,
    }


# ── Импорт данных из другой папки SI-HYX ─────────────────────────────────────

_LEGACY_FLAT_MARKERS = (
    "settings.json",
    "editor_settings.json",
    "animepack_shikimori_db.json",
)


def is_legacy_flat_folder(folder: str) -> bool:
    """True, если *folder* — плоская папка настроек старого формата
    (например, ``%APPDATA%\\unified_media_tool``), без подпапок ``config/db/cache``."""
    raw = str(folder or "").strip()
    if not raw or not os.path.isdir(raw):
        return False
    abs_dir = os.path.abspath(raw)
    if any(os.path.isdir(os.path.join(abs_dir, m)) for m in ("config", "db", "cache")):
        return False
    return any(os.path.isfile(os.path.join(abs_dir, m)) for m in _LEGACY_FLAT_MARKERS)


def resolve_import_source(folder: str) -> str:
    """Находит папку ``data/`` внутри выбранной папки SI-HYX, саму ``data/``
    или старую системную папку ``unified_media_tool`` (плоский формат).
    Возвращает найденный путь либо пустую строку."""
    raw = str(folder or "").strip()
    if not raw or not os.path.isdir(raw):
        return ""
    abs_dir = os.path.abspath(raw)
    markers = ("config", "db", "cache")
    if any(os.path.isdir(os.path.join(abs_dir, m)) for m in markers):
        return abs_dir
    sub = os.path.join(abs_dir, "data")
    if os.path.isdir(sub) and any(os.path.isdir(os.path.join(sub, m)) for m in markers):
        return sub
    if is_legacy_flat_folder(abs_dir):
        return abs_dir
    return ""


def import_from_folder(
    source_folder: str,
    target_data_dir: str | None = None,
    *,
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict:
    """Копирует ``config/``, ``db/``, ``cache/`` из другой установки SI-HYX
    (или старой плоской папки ``unified_media_tool``) в *target_data_dir*."""
    src_data = resolve_import_source(source_folder)
    if not src_data:
        return {
            "ok": False,
            "error": (
                "В выбранной папке не найдены данные SI-HYX "
                "(подпапки data/config, data/db, data/cache или файл settings.json)."
            ),
        }
    target = os.path.abspath(target_data_dir or _app_paths.data_dir())
    if _same_path(src_data, target) or _is_subpath(target, src_data) or _is_subpath(src_data, target):
        return {"ok": False, "error": "Нельзя импортировать данные из текущей активной папки данных."}

    # Поддержка плоской папки старых версий (например %APPDATA%\unified_media_tool).
    if is_legacy_flat_folder(src_data):
        scan = scan_legacy_data(
            target, legacy_config_override=src_data, include_system_extras=False,
        )
        if not scan.has_data:
            return {"ok": False, "error": "В выбранной папке не найдено файлов данных SI-HYX."}
        summary = execute_migration(
            scan, {"config", "db", "caches"}, target,
            progress_cb=progress_cb, cancel_event=cancel_event,
        )
        return {
            "ok": not summary.get("cancelled"),
            "cancelled": bool(summary.get("cancelled")),
            "files_copied": int(summary.get("files_copied", 0)),
            "bytes_copied": int(summary.get("bytes_copied", 0)),
            "errors": list(summary.get("errors") or []),
            "skipped_venvs": list(summary.get("skipped_venvs") or []),
            "rewritten": list(summary.get("rewritten") or []),
        }

    dst_settings_path = os.path.join(target, "config", "settings.json")
    preserved_api_keys = _backup_and_capture_api_keys(
        dst_settings_path, ".pre_import.bak",
    )

    subdirs = [d for d in ("config", "db", "cache") if os.path.isdir(os.path.join(src_data, d))]
    total_bytes = 0
    skipped_venvs: list[str] = []
    for sub in subdirs:
        sz, _cnt = _dir_stats(os.path.join(src_data, sub), skip_venvs=True,
                              skipped_venvs=skipped_venvs)
        total_bytes += sz

    done_bytes = 0
    files_copied = 0
    errors: list[str] = []
    cancelled = False

    def _emit(label: str) -> None:
        if progress_cb is not None:
            try:
                progress_cb(done_bytes, max(1, total_bytes), label)
            except Exception:
                pass

    os.makedirs(target, exist_ok=True)
    for sub in subdirs:
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            break
        src_root = os.path.join(src_data, sub)
        dst_root = os.path.join(target, sub)
        for dirpath, dirnames, filenames in os.walk(src_root):
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break
            dirnames[:] = [d for d in dirnames if not _is_venv_dir_name(d)]
            rel_dir = os.path.relpath(dirpath, src_root)
            dst_dir = dst_root if rel_dir == "." else os.path.join(dst_root, rel_dir)
            try:
                os.makedirs(dst_dir, exist_ok=True)
            except OSError as exc:
                errors.append(f"{dst_dir}: {exc}")
                continue
            for fname in filenames:
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    break
                if _is_sqlite_sidecar(fname):
                    continue
                src_f = os.path.join(dirpath, fname)
                if os.path.islink(src_f):
                    continue
                dst_f = os.path.join(dst_dir, fname)
                try:
                    fsize = os.path.getsize(src_f)
                except OSError:
                    fsize = 0
                try:
                    if _is_sqlite_file(fname):
                        copy_sqlite_safe(src_f, dst_f)
                    else:
                        _copy_file_atomic(src_f, dst_f)
                    files_copied += 1
                except Exception as exc:
                    errors.append(f"{fname}: {exc}")
                done_bytes += fsize
                _emit(f"{sub}/{fname}")

    rewritten: list[str] = []
    if not cancelled:
        if preserved_api_keys:
            _merge_missing_api_keys(dst_settings_path, preserved_api_keys)
        rewritten = rewrite_migrated_paths(target, os.path.join(src_data, "config"))
        # Переносим флаг strict_tmp, если он был включён в источнике
        if os.path.isfile(_app_paths.strict_tmp_marker_path(src_data)):
            try:
                with open(_app_paths.strict_tmp_marker_path(target), "w", encoding="utf-8") as f:
                    f.write("1\n")
            except OSError:
                pass
        if _app_paths.IS_PORTABLE:
            write_mode_marker(target, mode="portable", fresh=False)

    return {
        "ok": not cancelled,
        "cancelled": cancelled,
        "files_copied": files_copied,
        "bytes_copied": done_bytes,
        "errors": errors,
        "skipped_venvs": skipped_venvs,
        "rewritten": rewritten,
    }


# ── Подсчёт размеров, очистка кэшей и удаление старых системных копий ────────

def measure_storage_breakdown(data_root: str | None = None) -> dict:
    """Считает размеры категорий хранилища и остаток старых системных данных."""
    is_port = bool(_app_paths.IS_PORTABLE and _app_paths.DATA_DIR)
    root = os.path.abspath(data_root or _app_paths.data_dir())

    if is_port and not data_root:
        cfg_b, _ = _dir_stats(os.path.join(root, "config"))
        db_b, _ = _dir_stats(os.path.join(root, "db"))
        models_dir = os.path.join(root, "cache", "models_dl")
        models_b, _ = _dir_stats(models_dir)
        runtime_b, _ = _dir_stats(os.path.join(root, "runtime"))
        all_cache_b, _ = _dir_stats(os.path.join(root, "cache"))
        caches_b = max(0, all_cache_b - models_b)
        logs_b, _ = _dir_stats(os.path.join(root, "logs"))
        tmp_b, _ = _dir_stats(os.path.join(root, "tmp"))
        models_total = models_b + runtime_b
    else:
        cfg_dir = _app_paths.config_dir()
        caches_b = 0
        for sub in ("animepack_posters", "animepack_media", "animepack_covers",
                    "shikimori_covers", "thumb_cache"):
            sz, _ = _dir_stats(os.path.join(cfg_dir, sub))
            caches_b += sz
        extra_cache, _ = _dir_stats(_app_paths.cache_dir())
        caches_b += extra_cache
        db_b = 0
        for name in _DB_TOP_FILES:
            p = os.path.join(cfg_dir, name)
            if os.path.isfile(p):
                try:
                    db_b += os.path.getsize(p)
                except OSError:
                    pass
        for sub in ("db_panel_snapshot", "sub_search"):
            sz, _ = _dir_stats(os.path.join(cfg_dir, sub))
            db_b += sz
        logs_b = 0
        for fname in ("console.log", "crash.log"):
            p = os.path.join(cfg_dir, fname)
            if os.path.isfile(p):
                try:
                    logs_b += os.path.getsize(p)
                except OSError:
                    pass
        gen_logs_b, _ = _dir_stats(os.path.join(cfg_dir, "generation_logs"))
        logs_b += gen_logs_b
        all_cfg_b, _ = _dir_stats(cfg_dir)
        cfg_b = max(0, all_cfg_b - db_b - logs_b - sum(
            _dir_stats(os.path.join(cfg_dir, s))[0]
            for s in ("animepack_posters", "animepack_media", "animepack_covers",
                      "shikimori_covers", "thumb_cache")
        ))
        models_total = 0
        for p in (_app_paths.rapidocr_dir(), _app_paths.head_detect_model().parent,
                  _app_paths.karaoke_cache_dir(), _app_paths.chiptune_cache_dir(),
                  _app_paths.montage_cache_dir(), _app_paths.photo_mcp_cache_dir()):
            sz, _ = _dir_stats(str(p))
            models_total += sz
        tmp_b = 0

    legacy_bytes = 0
    legacy_roots: list[str] = []
    if is_port:
        scan = scan_legacy_data(root)
        legacy_bytes = scan.total_bytes
        # Также учтём пропущенные venv внутри ~/.cache/si-hyx-*
        for vp in scan.skipped_venvs:
            sz, _ = _dir_stats(vp)
            legacy_bytes += sz
        legacy_roots = scan.legacy_roots

    total = cfg_b + db_b + caches_b + models_total + logs_b + tmp_b
    return {
        "root": root,
        "portable": is_port,
        "config": cfg_b,
        "db": db_b,
        "caches": caches_b,
        "models": models_total,
        "logs": logs_b,
        "tmp": tmp_b,
        "total": total,
        "free_disk": free_disk_bytes(root),
        "legacy_bytes": legacy_bytes,
        "legacy_roots": legacy_roots,
    }


def clear_app_caches() -> tuple[int, int]:
    """Очищает очищаемые кэши (постеры, медиа, каверы, миниатюры, fx_preview,
    LUT, stills, cache_preview, tools), НЕ трогая настройки, БД и ML-модели."""
    removed = 0
    freed = 0

    for mod_name in ("poster_cache", "media_cache", "cover_cache"):
        try:
            mod = __import__(mod_name)
            _cnt, sz = mod.stats()
            gone = int(mod.clear() or 0)
            removed += gone
            freed += sz
        except Exception:
            pass

    extra_dirs = [
        _app_paths.app_cache_dir("shikimori_covers", "shikimori_covers"),
        _app_paths.app_cache_dir("thumb_cache", "thumb_cache"),
        _app_paths.cache_dir("fx_preview"),
        _app_paths.cache_dir("lut"),
        _app_paths.cache_dir("stills"),
        _app_paths.cache_dir("cache_preview"),
        _app_paths.cache_dir("tools"),
    ]
    for folder in extra_dirs:
        if not folder or not os.path.isdir(folder):
            continue
        sz, cnt = _dir_stats(folder)
        try:
            shutil.rmtree(folder, ignore_errors=True)
            removed += cnt
            freed += sz
        except OSError:
            pass

    return removed, freed


def delete_legacy_system_data(
    progress_cb: Callable[[str], None] | None = None,
) -> tuple[int, int, list[str]]:
    """Удаляет старые системные копии данных после переезда в портативный режим.

    Защита: работает ТОЛЬКО при ``IS_PORTABLE=True`` и проверяет, что ни один
    удаляемый путь не совпадает с активным ``DATA_DIR`` и не содержит его."""
    if not (_app_paths.IS_PORTABLE and _app_paths.DATA_DIR):
        return 0, 0, ["Удаление старых системных данных доступно только в портативном режиме."]

    active_root = os.path.abspath(_app_paths.DATA_DIR)
    candidates: list[str] = [
        _app_paths.legacy_config_dir(),
        *[str(p) for p in _app_paths.legacy_siquester_paths()],
        _app_paths.legacy_local_app_dir(),
        *[str(p) for p in _app_paths.legacy_cache_dirs().values()],
    ]

    removed = 0
    freed = 0
    errors: list[str] = []
    for path in candidates:
        if not path or not os.path.exists(path):
            continue
        if _same_path(path, active_root) or _is_subpath(active_root, path) or _is_subpath(path, active_root):
            errors.append(f"Пропущено (совпадает с активной папкой данных): {path}")
            continue
        if progress_cb is not None:
            try:
                progress_cb(path)
            except Exception:
                pass
        try:
            if os.path.isdir(path):
                sz, _cnt = _dir_stats(path)
                shutil.rmtree(path)
                freed += sz
                removed += 1
            elif os.path.isfile(path):
                sz = os.path.getsize(path)
                os.remove(path)
                freed += sz
                removed += 1
        except OSError as exc:
            errors.append(f"{path}: {exc}")

    return removed, freed, errors


# ── GUI: Мастер миграции и диалог импорта (Qt загружается лениво) ────────────

def show_migration_wizard(
    parent=None,
    *,
    startup: bool = True,
    target_data_dir: str | None = None,
    scan: LegacyScan | None = None,
) -> str:
    """Показывает мастер переноса старых данных в ``<APP_DIR>/data``.

    Возвращает: ``'migrated'``, ``'fresh'``, ``'system'`` или ``'cancel'``."""
    from PyQt6.QtCore import Qt, QTimer
    from PyQt6.QtWidgets import (
        QCheckBox, QDialog, QGroupBox, QHBoxLayout, QLabel,
        QProgressBar, QPushButton, QVBoxLayout,
    )
    from msgbox import msgbox_warning

    target = os.path.abspath(
        target_data_dir or _app_paths.DATA_DIR or os.path.join(_app_paths.APP_DIR, "data")
    )
    scan_res = scan if scan is not None else scan_legacy_data(target)
    in_onedrive = _app_paths.is_in_onedrive(_app_paths.APP_DIR)
    free_bytes = free_disk_bytes(target)

    dlg = QDialog(parent)
    dlg.setWindowTitle("Перенос данных — SI-HYX")
    dlg.setMinimumWidth(560)
    dlg.setModal(True)

    root_l = QVBoxLayout(dlg)
    root_l.setContentsMargins(16, 14, 16, 14)
    root_l.setSpacing(10)

    has_existing_portable = os.path.isfile(os.path.join(target, "config", "settings.json"))

    title = QLabel("Обнаружены данные предыдущей версии SI-HYX")
    title.setStyleSheet("font-size:15px; font-weight:bold; color:#89b4fa;")
    root_l.addWidget(title)

    extra_note = ""
    if startup and has_existing_portable:
        extra_note = (
            "\n\nВаши прежние настройки и ключи API в профиле Windows целы — "
            "нажмите «Перенести в папку программы», чтобы восстановить их (новые "
            "ключи API, если вы уже успели их ввести, тоже сохранятся)."
        )

    intro = QLabel(
        f"Теперь SI-HYX хранит настройки, базу и кэши портативно в папке программы:\n"
        f"{target}\n\n"
        f"Исходные файлы в системе не удаляются автоматически — после переноса вы "
        f"сможете проверить работу программы и удалить старые копии в Настройках."
        f"{extra_note}"
    )
    intro.setWordWrap(True)
    intro.setStyleSheet("color:#cdd6f4; font-size:12px;")
    root_l.addWidget(intro)

    if in_onedrive:
        warn_od = QLabel(
            "⚠ Папка программы находится внутри OneDrive — перенос базы и кэшей сюда "
            "быстро забьёт облако и может вызвать блокировки файлов. Лучше перенести "
            "папку SI-HYX, например, в C:\\SI-HYX, или оставить системный режим."
        )
        warn_od.setWordWrap(True)
        warn_od.setStyleSheet(
            "background:#3b1e28; border:1px solid #f38ba8; border-radius:6px; "
            "padding:8px; color:#f38ba8; font-size:12px;"
        )
        root_l.addWidget(warn_od)

    grp = QGroupBox("Что перенести")
    gl = QVBoxLayout(grp)
    gl.setSpacing(6)

    checks: dict[str, QCheckBox] = {}
    for gkey in ("config", "db", "caches", "models"):
        g = scan_res.groups[gkey]
        if g["file_count"] <= 0 and not g["required"]:
            continue
        sz_str = format_bytes(g["bytes"]) if g["bytes"] > 0 else "пусто"
        cb = QCheckBox(f"{g['title']} ({sz_str})")
        cb.setChecked(True)
        if g["required"]:
            cb.setEnabled(False)
        gl.addWidget(cb)
        sub_lbl = QLabel(g["description"])
        sub_lbl.setWordWrap(True)
        sub_lbl.setStyleSheet("color:#a6adc8; font-size:11px; margin-left:22px;")
        gl.addWidget(sub_lbl)
        checks[gkey] = cb

    # Если места на диске впритык — заранее снимаем галочку с тяжёлых кэшей
    # (и моделей), чтобы перенос настроек, ключей API и базы прошёл в один клик.
    auto_unchecked: list[str] = []
    if free_bytes > 0:
        for drop_key in ("caches", "models"):
            sel_now = {k for k, cb in checks.items() if cb.isChecked()}
            need_now = sum(scan_res.groups[k]["bytes"] for k in sel_now)
            if free_bytes >= (need_now + _SPACE_MARGIN_BYTES):
                break
            if drop_key in checks and checks[drop_key].isChecked():
                checks[drop_key].setChecked(False)
                auto_unchecked.append(drop_key)

    if auto_unchecked:
        names = {"caches": "кэши", "models": "скачанные модели"}
        dropped_txt = " и ".join(names[k] for k in auto_unchecked if k in names)
        auto_lbl = QLabel(
            f"Примечание: на диске мало места, поэтому {dropped_txt} сняты по умолчанию "
            "(настройки, ключи API и база перенесутся сразу)."
        )
        auto_lbl.setWordWrap(True)
        auto_lbl.setStyleSheet("color:#f9e2af; font-size:11px; padding-top:4px;")
        gl.addWidget(auto_lbl)

    if scan_res.skipped_venvs:
        venv_lbl = QLabel(
            f"Примечание: найдены Python venv ({len(scan_res.skipped_venvs)} шт.) — "
            "они привязаны к абсолютным путям Windows и не переносятся; при "
            "необходимости Chiptune/Караоке пересоздадут их автоматически."
        )
        venv_lbl.setWordWrap(True)
        venv_lbl.setStyleSheet("color:#f9e2af; font-size:11px; padding-top:4px;")
        gl.addWidget(venv_lbl)

    root_l.addWidget(grp)

    space_lbl = QLabel("")
    space_lbl.setWordWrap(True)
    root_l.addWidget(space_lbl)

    progress_bar = QProgressBar()
    progress_bar.setRange(0, 100)
    progress_bar.setValue(0)
    progress_bar.setVisible(False)
    root_l.addWidget(progress_bar)

    status_lbl = QLabel("")
    status_lbl.setStyleSheet("color:#a6adc8; font-size:11px;")
    status_lbl.setVisible(False)
    root_l.addWidget(status_lbl)

    btn_row = QHBoxLayout()
    btn_migrate = QPushButton("Перенести в папку программы (портативно)")
    btn_migrate.setObjectName("b_run")
    btn_migrate.setDefault(True)
    btn_row.addWidget(btn_migrate)

    if startup:
        btn_system = QPushButton("Оставить данные в системе (как раньше)")
        btn_fresh = QPushButton(
            "Оставить текущие настройки" if has_existing_portable else "Начать с чистого листа"
        )
        btn_row.addWidget(btn_system)
        btn_row.addWidget(btn_fresh)
    else:
        btn_system = None
        btn_fresh = None
        btn_cancel = QPushButton("Отмена")
        btn_row.addWidget(btn_cancel)
    root_l.addLayout(btn_row)

    def _selected_groups() -> set[str]:
        return {k for k, cb in checks.items() if cb.isChecked()}

    def _update_space() -> None:
        sel = _selected_groups()
        need = sum(scan_res.groups[k]["bytes"] for k in sel)
        low_space = free_bytes > 0 and free_bytes < (need + _SPACE_MARGIN_BYTES)
        txt = (
            f"Выбрано: {format_bytes(need)}  ·  Свободно на диске: {format_bytes(free_bytes)}"
        )
        if low_space:
            txt += (
                "\n⚠ На диске мало свободного места (рекомендуется запас не менее 512 МБ). "
                "Снимите галочку с тяжёлых кэшей или оставьте системный режим."
            )
            space_lbl.setStyleSheet("color:#f38ba8; font-size:12px; font-weight:bold;")
        else:
            space_lbl.setStyleSheet("color:#a6adc8; font-size:12px;")
        space_lbl.setText(txt)

    for cb in checks.values():
        cb.toggled.connect(lambda _v: _update_space())
    _update_space()

    result = {"choice": "cancel"}
    running = {"active": False}
    cancel_ev = threading.Event()
    state = {"done": 0, "total": 1, "label": "", "finished": False, "summary": None}
    state_lock = threading.Lock()
    poll_timer = QTimer(dlg)

    def _set_controls_enabled(enabled: bool) -> None:
        for k, cb in checks.items():
            cb.setEnabled(enabled and not scan_res.groups[k]["required"])
        btn_migrate.setEnabled(enabled)
        if btn_system is not None:
            btn_system.setEnabled(enabled)
        if btn_fresh is not None:
            btn_fresh.setEnabled(enabled)

    def _on_migrate():
        if running["active"]:
            return
        sel = _selected_groups()
        need = sum(scan_res.groups[k]["bytes"] for k in sel)
        if free_bytes > 0 and free_bytes < need:
            msgbox_warning(
                dlg,
                "Недостаточно места",
                f"Для переноса выбрано {format_bytes(need)}, но на диске свободно "
                f"только {format_bytes(free_bytes)}.\n\n"
                "Снимите галочку с кэшей/моделей или оставьте системный режим.",
            )
            return
        running["active"] = True
        cancel_ev.clear()
        _set_controls_enabled(False)
        progress_bar.setVisible(True)
        progress_bar.setValue(0)
        status_lbl.setVisible(True)
        status_lbl.setText("Копирование данных…")

        def _prog(done_b: int, total_b: int, label: str) -> None:
            with state_lock:
                state["done"] = done_b
                state["total"] = max(1, total_b)
                state["label"] = label

        def _worker() -> None:
            summary = execute_migration(
                scan_res, sel, target,
                progress_cb=_prog, cancel_event=cancel_ev,
            )
            with state_lock:
                state["summary"] = summary
                state["finished"] = True

        threading.Thread(target=_worker, name="sihyx-migration", daemon=True).start()
        poll_timer.start(80)

    def _poll():
        with state_lock:
            done_b = state["done"]
            total_b = state["total"]
            label = state["label"]
            finished = state["finished"]
            summary = state["summary"]
        pct = min(100, int(done_b * 100 / max(1, total_b)))
        progress_bar.setValue(pct)
        if label:
            status_lbl.setText(f"Копирование ({pct}%): {label}")
        if finished:
            poll_timer.stop()
            running["active"] = False
            if summary and not summary.get("cancelled"):
                errs = summary.get("errors") or []
                if errs:
                    msgbox_warning(
                        dlg,
                        "Перенос завершён с предупреждениями",
                        f"Скопировано файлов: {summary.get('files_copied', 0)} "
                        f"({format_bytes(summary.get('bytes_copied', 0))}).\n"
                        f"Ошибок: {len(errs)} (первые: {'; '.join(errs[:3])}).",
                    )
                result["choice"] = "migrated"
                dlg.accept()
            else:
                _set_controls_enabled(True)
                status_lbl.setText("Перенос отменён.")

    poll_timer.timeout.connect(_poll)
    btn_migrate.clicked.connect(_on_migrate)

    if startup:
        def _on_system():
            result["choice"] = "system"
            dlg.accept()

        def _on_fresh():
            write_mode_marker(target, mode="portable", fresh=True)
            result["choice"] = "fresh"
            dlg.accept()

        btn_system.clicked.connect(_on_system)
        btn_fresh.clicked.connect(_on_fresh)
    else:
        btn_cancel.clicked.connect(dlg.reject)

    orig_close = dlg.closeEvent

    def _on_close(ev):
        if running["active"]:
            cancel_ev.set()
        orig_close(ev)

    dlg.closeEvent = _on_close
    dlg.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
    dlg.exec()
    return result["choice"]


def run_startup_migration_if_needed() -> str:
    """Точка входа на старте приложения (вызывается после создания QApplication,
    до открытия лога и UnifiedWindow).

    Возвращает:
      - ``'continue'`` — можно продолжать обычный запуск;
      - ``'restart_system'`` — пользователь выбрал системный режим (маркер записан,
        процесс нужно перезапустить для чистой инициализации путей);
      - ``'cancel'`` — пользователь закрыл мастер, завершаем запуск без создания данных.
    """
    if not should_prompt_startup_migration():
        return "continue"

    scan = scan_legacy_data(_app_paths.DATA_DIR)
    if not scan.has_data:
        # Новый пользователь (чистая установка): молча инициализируем data/.mode
        write_mode_marker(_app_paths.DATA_DIR, mode="portable", fresh=True)
        return "continue"

    choice = show_migration_wizard(parent=None, startup=True,
                                   target_data_dir=_app_paths.DATA_DIR, scan=scan)
    if choice in ("migrated", "fresh"):
        return "continue"
    if choice == "system":
        write_system_mode_marker(clean_empty_data=True)
        return "restart_system"
    return "cancel"


def run_import_dialog(parent) -> bool:
    """Диалог выбора другой папки SI-HYX и переноса её ``data/`` с прогресс-баром."""
    from PyQt6.QtCore import Qt, QTimer
    from PyQt6.QtWidgets import (
        QDialog, QFileDialog, QLabel, QProgressBar, QPushButton, QVBoxLayout,
    )
    from msgbox import msgbox_information, msgbox_question, msgbox_warning

    picked = QFileDialog.getExistingDirectory(
        parent,
        "Выберите папку другой установки SI-HYX, data/ или unified_media_tool",
        _app_paths.APP_DIR,
    )
    if not picked:
        return False

    src_data = resolve_import_source(picked)
    if not src_data:
        msgbox_warning(
            parent,
            "Данные не найдены",
            f"В папке\n{picked}\nне найдена структура данных SI-HYX "
            "(подпапки config, db, cache или файл settings.json).",
        )
        return False

    target = _app_paths.data_dir()
    if _same_path(src_data, target) or _is_subpath(target, src_data) or _is_subpath(src_data, target):
        msgbox_warning(
            parent,
            "Импорт невозможен",
            "Выбрана текущая активная папка данных — импортировать саму в себя нельзя.",
        )
        return False

    from PyQt6.QtWidgets import QMessageBox
    ans = msgbox_question(
        parent,
        "Импорт данных SI-HYX",
        f"Скопировать настройки, базу и кэши из:\n{src_data}\n\n"
        f"в текущую папку данных:\n{target}?\n\n"
        "Существующие файлы с такими же именами будут заменены. "
        "Исходная папка не удаляется.",
    )
    if ans != QMessageBox.StandardButton.Yes:
        return False

    dlg = QDialog(parent)
    dlg.setWindowTitle("Импорт данных SI-HYX")
    dlg.setFixedWidth(460)
    dlg.setModal(True)
    dlg.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
    lay = QVBoxLayout(dlg)
    lay.setContentsMargins(16, 14, 16, 14)
    lay.setSpacing(10)
    lbl = QLabel("Подготовка импорта…")
    lbl.setWordWrap(True)
    bar = QProgressBar()
    bar.setRange(0, 100)
    btn_cancel = QPushButton("Отмена")
    lay.addWidget(lbl)
    lay.addWidget(bar)
    lay.addWidget(btn_cancel)

    cancel_ev = threading.Event()
    state = {"done": 0, "total": 1, "label": "", "finished": False, "res": None}
    lock = threading.Lock()
    btn_cancel.clicked.connect(cancel_ev.set)

    def _prog(done_b: int, total_b: int, name: str) -> None:
        with lock:
            state["done"] = done_b
            state["total"] = max(1, total_b)
            state["label"] = name

    def _worker() -> None:
        res = import_from_folder(src_data, target, progress_cb=_prog, cancel_event=cancel_ev)
        with lock:
            state["res"] = res
            state["finished"] = True

    threading.Thread(target=_worker, name="sihyx-import", daemon=True).start()

    timer = QTimer(dlg)

    def _poll() -> None:
        with lock:
            done_b = state["done"]
            total_b = state["total"]
            name = state["label"]
            finished = state["finished"]
            res = state["res"]
        pct = min(100, int(done_b * 100 / max(1, total_b)))
        bar.setValue(pct)
        if name:
            lbl.setText(f"Копирование ({pct}%): {name}")
        if finished:
            timer.stop()
            dlg.accept()
            if res and res.get("ok"):
                extra = ""
                if res.get("errors"):
                    extra = f"\nПредупреждений при копировании: {len(res['errors'])}."
                msgbox_information(
                    parent,
                    "Импорт завершён",
                    f"Скопировано файлов: {res.get('files_copied', 0)} "
                    f"({format_bytes(res.get('bytes_copied', 0))}).{extra}\n\n"
                    "Настройки и база перенесены; текущие изменения в этом окне "
                    "заблокированы от перезаписи до перезапуска программы.",
                )
            elif res and not res.get("cancelled"):
                msgbox_warning(
                    parent,
                    "Ошибка импорта",
                    str(res.get("error") or "Не удалось завершить импорт."),
                )

    timer.timeout.connect(_poll)
    timer.start(80)
    dlg.exec()
    with lock:
        res = state["res"]
    return bool(res and res.get("ok"))

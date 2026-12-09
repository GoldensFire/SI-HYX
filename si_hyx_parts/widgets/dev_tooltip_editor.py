# -*- coding: utf-8 -*-
# SI-HYX — Copyright (C) 2026 GoldensFire; GNU GPL v3 or later.
"""Dev-only редактор подсказок и текстов интерфейса прямо из UI с записью в код.

Не попадает в релизную сборку (исключён в SI-HYX.spec и отключён при
sys.frozen или отсутствии исходников репозитория).
"""
from __future__ import annotations

import ast
import ctypes
import inspect
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from PyQt6 import sip
from PyQt6.QtCore import QObject, Qt, QTimer
from PyQt6.QtGui import QCursor, QKeySequence, QShortcut, QTextCursor
from PyQt6.QtWidgets import (
    QAbstractButton, QAbstractItemView, QAbstractSpinBox, QApplication,
    QComboBox, QDialog, QGroupBox, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMenu, QMessageBox, QPlainTextEdit, QPushButton, QTabBar,
    QTextEdit, QVBoxLayout, QWidget,
)

_SKIP_DIRS = frozenset({
    ".git", "__pycache__", "build", "dist", "tests", "artifacts",
    ".venv", "venv", "env", "node_modules", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", "bin", "models",
})

_TIP_CALL_NAMES = frozenset({
    "setToolTip", "info_badge", "label_with_info", "row_with_info",
    "setTabToolTip", "setProperty", "setData", "_InfoBadge",
    "_tool_btn", "_tool_row",
})

_TEXT_CALL_NAMES = frozenset({
    "QLabel", "QPushButton", "QCheckBox", "QRadioButton", "QToolButton",
    "QGroupBox", "QAction", "QMenu", "setText", "setTitle", "setWindowTitle",
    "setPlaceholderText", "setTabText", "setSuffix", "setPrefix",
    "setSpecialValueText", "setHorizontalHeaderLabels", "setHeaderLabels",
    "addTab", "insertTab", "addItem", "addItems", "addAction", "addMenu",
    "label_with_info", "row_with_info", "_lab", "_hint", "_tool_btn", "_tool_row",
    "QTableWidgetItem", "QTreeWidgetItem", "QListWidgetItem",
})

_NON_TIP_CALL_NAMES = frozenset({
    "log", "print", "debug", "info", "warning", "error", "exception", "critical",
})

_REPO_ROOT = Path(__file__).resolve().parents[2]
_FILE_CACHE: dict[Path, tuple[int, int, str, list["_ConstEntry"], list["_FStrEntry"]]] = {}


def is_dev_tooltip_editor_enabled() -> bool:
    """True только в dev-окружении с живыми исходниками (никогда в релизе)."""
    if getattr(sys, "frozen", False):
        return False
    if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("SI_HYX_DEV_TIP_EDITOR"):
        return False
    return (_REPO_ROOT / "main.py").is_file() and (_REPO_ROOT / ".git").exists()


@dataclass(frozen=True)
class _ConstEntry:
    value: str
    lineno: int
    col_offset: int
    end_lineno: int
    end_col_offset: int
    call_name: str


@dataclass(frozen=True)
class _FStrEntry:
    parts: tuple[str, ...]
    template: str
    lineno: int
    col_offset: int
    end_lineno: int
    end_col_offset: int
    call_name: str


@dataclass(frozen=True)
class TooltipMatch:
    path: Path
    rel_path: str
    lineno: int
    col_offset: int
    end_lineno: int
    end_col_offset: int
    call_name: str
    context_line: str
    score: int
    is_dynamic: bool = False
    is_partial: bool = False
    template: str = ""


@dataclass
class TextTarget:
    kind: str
    label: str
    text: str
    widget: object
    extra: object = None
    mode: str = "text"


def _iter_source_files(root: Path = _REPO_ROOT):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d for d in dirnames
            if not d.startswith(".") and d not in _SKIP_DIRS
        ]
        for fname in filenames:
            if fname.endswith(".py"):
                yield Path(dirpath) / fname


def _parse_file_strings(path: Path):
    try:
        st = path.stat()
    except OSError:
        return None
    cached = _FILE_CACHE.get(path)
    if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached
    try:
        with open(path, "r", encoding="utf-8", newline="") as f:
            source = f.read()
    except (OSError, UnicodeDecodeError):
        return None
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError:
        return None

    parent_call: dict[int, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            cname = ""
            if isinstance(fn, ast.Attribute):
                cname = fn.attr
            elif isinstance(fn, ast.Name):
                cname = fn.id
            if cname:
                for arg in list(node.args) + [kw.value for kw in node.keywords]:
                    parent_call[id(arg)] = cname

    consts: list[_ConstEntry] = []
    fstrs: list[_FStrEntry] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if (node.lineno is not None and node.end_lineno is not None
                    and node.col_offset is not None and node.end_col_offset is not None):
                consts.append(_ConstEntry(
                    value=node.value,
                    lineno=node.lineno,
                    col_offset=node.col_offset,
                    end_lineno=node.end_lineno,
                    end_col_offset=node.end_col_offset,
                    call_name=parent_call.get(id(node), ""),
                ))
        elif isinstance(node, ast.JoinedStr):
            parts = tuple(
                v.value for v in node.values
                if isinstance(v, ast.Constant) and isinstance(v.value, str) and v.value
            )
            if (parts and node.lineno is not None and node.end_lineno is not None
                    and node.col_offset is not None and node.end_col_offset is not None):
                tpl_chunks: list[str] = []
                ok_tpl = True
                for v in node.values:
                    if isinstance(v, ast.Constant) and isinstance(v.value, str):
                        tpl_chunks.append(v.value.replace("{", "{{").replace("}", "}}"))
                    elif isinstance(v, ast.FormattedValue):
                        seg = ast.get_source_segment(source, v.value)
                        if not seg:
                            ok_tpl = False
                            break
                        conv = ""
                        if v.conversion == 115:
                            conv = "!s"
                        elif v.conversion == 114:
                            conv = "!r"
                        elif v.conversion == 97:
                            conv = "!a"
                        spec = ""
                        if isinstance(v.format_spec, ast.JoinedStr):
                            spec_parts = [
                                sp.value for sp in v.format_spec.values
                                if isinstance(sp, ast.Constant) and isinstance(sp.value, str)
                            ]
                            if len(spec_parts) == len(v.format_spec.values):
                                spec = ":" + "".join(spec_parts)
                        tpl_chunks.append("{" + seg + conv + spec + "}")
                    else:
                        ok_tpl = False
                        break
                fstrs.append(_FStrEntry(
                    parts=parts,
                    template="".join(tpl_chunks) if ok_tpl else "",
                    lineno=node.lineno,
                    col_offset=node.col_offset,
                    end_lineno=node.end_lineno,
                    end_col_offset=node.end_col_offset,
                    call_name=parent_call.get(id(node), ""),
                ))

    entry = (st.st_mtime_ns, st.st_size, source, consts, fstrs)
    _FILE_CACHE[path] = entry
    return entry


def _extract_probe(text: str) -> str:
    """Самый длинный безопасный кусок текста без кавычек/переносов для быстрого отбора файлов."""
    chunks = re.split(r'[\r\n\t"\'\\]+', text)
    best = max(chunks, key=len, default="")
    return best[:24]


def _collect_anchor_hints(anchor) -> tuple[set[Path], set[Path]]:
    hint_files: set[Path] = set()
    hint_dirs: set[Path] = set()
    cur = anchor
    seen = set()
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        for cls in type(cur).__mro__:
            mod_name = getattr(cls, "__module__", "")
            if mod_name.startswith("PyQt") or mod_name == "builtins":
                continue
            try:
                sf = inspect.getsourcefile(cls)
                if sf:
                    p = Path(sf).resolve()
                    hint_files.add(p)
                    hint_dirs.add(p.parent)
            except (TypeError, OSError):
                pass
        try:
            cur = cur.parentWidget()
        except Exception:
            break
    return hint_files, hint_dirs


def _score_match(
    path: Path, call_name: str, hint_files: set[Path], hint_dirs: set[Path],
    mode: str = "tooltip",
) -> int:
    score = 0
    rp = path.resolve()
    if rp in hint_files:
        score += 100
    elif rp.parent in hint_dirs:
        score += 40
    if mode == "tooltip":
        if call_name in _TIP_CALL_NAMES:
            score += 30
        elif call_name:
            score += 10
    else:
        if call_name in _TEXT_CALL_NAMES:
            score += 30
        elif call_name in _TIP_CALL_NAMES:
            score += 5
        elif call_name:
            score += 10
    return score


def _fstr_matches_text(
    parts: tuple[str, ...], text: str, call_name: str = "", mode: str = "tooltip",
) -> bool:
    if call_name in _NON_TIP_CALL_NAMES:
        return False
    preferred = _TIP_CALL_NAMES if mode == "tooltip" else _TEXT_CALL_NAMES
    parts_len = sum(len(p) for p in parts)
    min_parts = 4 if (mode == "text" and call_name in preferred) else 8
    if parts_len < min_parts:
        return False
    # Без явного вызова подсказки/текста короткая f-строка вроде f"{nick}: {n} аниме"
    # легко ложно совпадает с длинной составной подсказкой (STUDIO_TIP + AVG_TIP).
    if call_name not in preferred and parts_len < max(12, len(text) // 4):
        return False
    pos = 0
    for part in parts:
        idx = text.find(part, pos)
        if idx < 0:
            return False
        pos = idx + len(part)
    return True


def find_text_occurrences(
    text: str, anchor=None, root: Path = _REPO_ROOT, mode: str = "text",
) -> list[TooltipMatch]:
    """Ищет строковые литералы (или f-строки) текста/подсказки в исходниках репозитория."""
    if not text:
        return []
    hint_files, hint_dirs = _collect_anchor_hints(anchor)
    probe = _extract_probe(text)
    all_files = list(_iter_source_files(root))

    def _scan(files) -> list[TooltipMatch]:
        found: list[TooltipMatch] = []
        for path in files:
            parsed = _parse_file_strings(path)
            if parsed is None:
                continue
            _mt, _sz, source, consts, _fstrs = parsed
            lines = None
            for c in consts:
                if c.value == text:
                    if lines is None:
                        lines = source.splitlines()
                    ctx = lines[c.lineno - 1].strip() if 0 < c.lineno <= len(lines) else ""
                    try:
                        rel = str(path.relative_to(root)).replace("\\", "/")
                    except ValueError:
                        rel = str(path)
                    found.append(TooltipMatch(
                        path=path,
                        rel_path=rel,
                        lineno=c.lineno,
                        col_offset=c.col_offset,
                        end_lineno=c.end_lineno,
                        end_col_offset=c.end_col_offset,
                        call_name=c.call_name,
                        context_line=ctx,
                        score=_score_match(path, c.call_name, hint_files, hint_dirs, mode=mode),
                    ))
        return found

    matches: list[TooltipMatch] = []
    if len(probe) >= 4:
        fast_files = []
        for path in all_files:
            try:
                with open(path, "r", encoding="utf-8", errors="ignore") as f:
                    if probe in f.read():
                        fast_files.append(path)
            except OSError:
                continue
        matches = _scan(fast_files)

    if not matches:
        matches = _scan(all_files)

    if matches:
        matches.sort(key=lambda m: (-m.score, m.rel_path, m.lineno))
        return matches

    # Фолбэк 1 + 2: динамические f-строки и составные строки (конкатенация
    # констант, напр. STUDIO_TIP + "\n" + AVG_TIP). Собираем оба вида и
    # ранжируем вместе, чтобы случайная короткая f-строка не перекрывала
    # реальные строковые литералы в том же модуле.
    fallback: list[TooltipMatch] = []
    min_len = min(12, max(6, len(text) // 2))
    for path in all_files:
        parsed = _parse_file_strings(path)
        if parsed is None:
            continue
        _mt, _sz, source, consts, fstrs = parsed
        lines = None
        for fs in fstrs:
            if _fstr_matches_text(fs.parts, text, fs.call_name, mode=mode):
                if lines is None:
                    lines = source.splitlines()
                ctx = lines[fs.lineno - 1].strip() if 0 < fs.lineno <= len(lines) else ""
                try:
                    rel = str(path.relative_to(root)).replace("\\", "/")
                except ValueError:
                    rel = str(path)
                sc = _score_match(path, fs.call_name, hint_files, hint_dirs, mode=mode) + min(
                    sum(len(p) for p in fs.parts), 60
                )
                fallback.append(TooltipMatch(
                    path=path,
                    rel_path=rel,
                    lineno=fs.lineno,
                    col_offset=fs.col_offset,
                    end_lineno=fs.end_lineno,
                    end_col_offset=fs.end_col_offset,
                    call_name=fs.call_name,
                    context_line=ctx,
                    score=sc,
                    is_dynamic=True,
                    template=fs.template,
                ))
        for c in consts:
            if c.call_name in _NON_TIP_CALL_NAMES:
                continue
            if len(c.value) >= min_len and c.value in text:
                if lines is None:
                    lines = source.splitlines()
                ctx = lines[c.lineno - 1].strip() if 0 < c.lineno <= len(lines) else ""
                try:
                    rel = str(path.relative_to(root)).replace("\\", "/")
                except ValueError:
                    rel = str(path)
                sc = _score_match(path, c.call_name, hint_files, hint_dirs, mode=mode) + min(
                    len(c.value), 60
                )
                fallback.append(TooltipMatch(
                    path=path,
                    rel_path=rel,
                    lineno=c.lineno,
                    col_offset=c.col_offset,
                    end_lineno=c.end_lineno,
                    end_col_offset=c.end_col_offset,
                    call_name=c.call_name,
                    context_line=ctx,
                    score=sc,
                    is_partial=True,
                    template=c.value,
                ))
    fallback.sort(key=lambda m: (-m.score, m.rel_path, m.lineno))
    return fallback[:8]


def find_tooltip_occurrences(text: str, anchor=None, root: Path = _REPO_ROOT) -> list[TooltipMatch]:
    """Ищет точные строковые литералы подсказки в исходниках репозитория."""
    return find_text_occurrences(text, anchor=anchor, root=root, mode="tooltip")


def _byte_offset_to_char_offset(line: str, byte_offset: int) -> int:
    return len(line.encode("utf-8")[:byte_offset].decode("utf-8"))


def _py_double_quoted(s: str, prefix: str = "") -> str:
    escaped = (
        s.replace("\\", "\\\\")
         .replace('"', '\\"')
         .replace("\r", "\\r")
         .replace("\n", "\\n")
         .replace("\t", "\\t")
    )
    return f'{prefix}"{escaped}"'


def _wrap_line(line: str, max_len: int = 72) -> list[str]:
    if len(line) <= max_len:
        return [line]
    out: list[str] = []
    rem = line
    while len(rem) > max_len:
        cut = rem.rfind(" ", 20, max_len + 1)
        if cut < 0:
            out.append(rem[:max_len])
            rem = rem[max_len:]
        else:
            out.append(rem[:cut + 1])
            rem = rem[cut + 1:]
    if rem:
        out.append(rem)
    return out


def _format_string_literal(
    text: str, indent: str, newline: str, wrap_parens: bool = False, is_fstring: bool = False,
) -> str:
    if is_fstring:
        # Для f-строки не разрываем произвольно внутри {выражений}: режем только по \n.
        raw_lines = text.split("\n")
        if len(raw_lines) == 1:
            return _py_double_quoted(text, prefix="f")
        segments = [
            part + ("\n" if idx < len(raw_lines) - 1 else "")
            for idx, part in enumerate(raw_lines)
        ]
        if wrap_parens:
            inner_indent = indent + "    "
            body = f"{newline}{inner_indent}".join(_py_double_quoted(seg, prefix="f") for seg in segments)
            return f"({newline}{inner_indent}{body}{newline}{indent})"
        return f"{newline}{indent}".join(_py_double_quoted(seg, prefix="f") for seg in segments)
    if "\n" not in text and len(text) <= 72:
        return _py_double_quoted(text)
    segments: list[str] = []
    raw_lines = text.split("\n")
    for idx, part in enumerate(raw_lines):
        suffix = "\n" if idx < len(raw_lines) - 1 else ""
        wrapped = _wrap_line(part)
        if not wrapped:
            segments.append(suffix)
        else:
            for w_idx, chunk in enumerate(wrapped):
                segments.append(chunk + (suffix if w_idx == len(wrapped) - 1 else ""))
    if wrap_parens:
        inner_indent = indent + "    "
        body = f"{newline}{inner_indent}".join(_py_double_quoted(seg) for seg in segments)
        return f"({newline}{inner_indent}{body}{newline}{indent})"
    return f"{newline}{indent}".join(_py_double_quoted(seg) for seg in segments)


def _detect_newline(source: str) -> str:
    return "\r\n" if "\r\n" in source else "\n"


def apply_tooltip_edit(match: TooltipMatch, new_text: str) -> None:
    """Подменяет строковый литерал (или f-строку) в исходном .py файле с проверкой AST."""
    if match.is_dynamic and not match.template:
        raise ValueError("Эту динамическую f-строку нельзя безопасно переписать автоматически.")
    with open(match.path, "r", encoding="utf-8", newline="") as f:
        source = f.read()
    newline = _detect_newline(source)
    lines = source.splitlines(keepends=True)

    # Повторно сверяем смещения по актуальному файлу (если файл уже правился).
    start_line_idx = match.lineno - 1
    end_line_idx = match.end_lineno - 1
    if start_line_idx < 0 or end_line_idx >= len(lines):
        raise ValueError("Файл изменился — не удалось найти исходную строку.")

    start_char = _byte_offset_to_char_offset(lines[start_line_idx], match.col_offset)
    end_char = _byte_offset_to_char_offset(lines[end_line_idx], match.end_col_offset)

    # Определяем отступ для многострочного литерала.
    if end_line_idx > start_line_idx:
        second_line = lines[start_line_idx + 1]
        indent = second_line[:len(second_line) - len(second_line.lstrip(" "))]
    else:
        indent = " " * start_char

    prefix = "".join(lines[:start_line_idx]) + lines[start_line_idx][:start_char]
    suffix = lines[end_line_idx][end_char:] + "".join(lines[end_line_idx + 1:])
    use_fstring = bool(match.is_dynamic and "{" in new_text and "}" in new_text)

    def _try_build(wrap_parens: bool) -> Optional[str]:
        lit = _format_string_literal(
            new_text, indent, newline, wrap_parens=wrap_parens, is_fstring=use_fstring,
        )
        candidate = prefix + lit + suffix
        try:
            ast.parse(candidate, filename=str(match.path))
        except SyntaxError:
            return None
        return candidate

    updated = _try_build(wrap_parens=False)
    if updated is None:
        base_line = lines[start_line_idx]
        base_indent = base_line[:len(base_line) - len(base_line.lstrip(" "))]
        indent = base_indent
        updated = _try_build(wrap_parens=True)
    if updated is None:
        raise ValueError("Не удалось собрать корректный Python-код после замены.")

    with open(match.path, "w", encoding="utf-8", newline="") as f:
        f.write(updated)
    _FILE_CACHE.pop(match.path, None)


def _short_preview(text: str, max_len: int = 48) -> str:
    one = " ".join(text.split())
    if len(one) > max_len:
        return one[:max_len - 1] + "…"
    return one


def extract_text_targets(widget: Optional[QWidget], global_pos) -> list[TextTarget]:
    """Собирает все редактируемые тексты виджета под курсором (и его контекста)."""
    if widget is None:
        return []
    targets: list[TextTarget] = []
    seen: set[tuple[str, str, int, object]] = set()

    def _add(kind: str, title: str, text: str, obj, extra=None, mode: str = "text"):
        if not text:
            return
        key_extra = extra if isinstance(extra, (int, str, type(None))) else id(extra)
        key = (kind, text, id(obj), key_extra)
        if key in seen:
            return
        seen.add(key)
        targets.append(TextTarget(
            kind=kind,
            label=f"{title}: «{_short_preview(text)}»",
            text=text,
            widget=obj,
            extra=extra,
            mode=mode,
        ))

    def _collect_from(w: QWidget, is_direct: bool):
        if isinstance(w, QMenu):
            act = w.actionAt(w.mapFromGlobal(global_pos))
            if act is not None and act.text():
                _add("menu_action", "Пункт меню", act.text(), act)
            return

        if isinstance(w, QTabBar):
            idx = w.tabAt(w.mapFromGlobal(global_pos))
            if idx >= 0:
                _add("tab", "Вкладка", w.tabText(idx), w, extra=idx)
                _add("tab_tooltip", "Подсказка вкладки", w.tabToolTip(idx), w,
                     extra=idx, mode="tooltip")
            return

        if isinstance(w, QHeaderView):
            sec = w.logicalIndexAt(w.mapFromGlobal(global_pos))
            model = w.model()
            if sec >= 0 and model is not None:
                disp = model.headerData(sec, w.orientation(), Qt.ItemDataRole.DisplayRole)
                if disp:
                    _add("header", "Заголовок колонки", str(disp), w, extra=sec)
                tip = model.headerData(sec, w.orientation(), Qt.ItemDataRole.ToolTipRole)
                if tip:
                    _add("header_tooltip", "Подсказка колонки", str(tip), w,
                         extra=sec, mode="tooltip")
            return

        if isinstance(w, QAbstractItemView):
            vp = w.viewport()
            pos = vp.mapFromGlobal(global_pos) if vp is not None else w.mapFromGlobal(global_pos)
            idx = w.indexAt(pos)
            if idx.isValid():
                disp = idx.data(Qt.ItemDataRole.DisplayRole)
                if disp:
                    _add("item", "Элемент списка", str(disp), w, extra=idx)
                tip = idx.data(Qt.ItemDataRole.ToolTipRole)
                if tip:
                    _add("item_tooltip", "Подсказка элемента", str(tip), w,
                         extra=idx, mode="tooltip")
            return

        if isinstance(w, QLabel):
            if is_direct or not targets:
                _add("label", "Текст", w.text(), w)
        elif isinstance(w, QAbstractButton):
            _add("button", "Кнопка", w.text(), w)
        elif isinstance(w, QGroupBox):
            _add("groupbox", "Группа", w.title(), w)
        elif isinstance(w, QComboBox):
            cur_idx = w.currentIndex()
            if cur_idx >= 0 and w.itemText(cur_idx):
                _add("combo_item", "Список (текущий)", w.itemText(cur_idx), w, extra=cur_idx)
            if w.placeholderText():
                _add("placeholder", "Подсказка поля", w.placeholderText(), w)
            for i in range(min(w.count(), 25)):
                if i != cur_idx and w.itemText(i):
                    _add("combo_item", f"Пункт списка #{i + 1}", w.itemText(i), w, extra=i)
        elif isinstance(w, QLineEdit):
            if not isinstance(w.parentWidget(), QAbstractSpinBox):
                if w.placeholderText():
                    _add("placeholder", "Подсказка поля", w.placeholderText(), w)
                if w.text():
                    _add("line_text", "Поле ввода", w.text(), w)
        elif isinstance(w, (QPlainTextEdit, QTextEdit)):
            if w.placeholderText():
                _add("placeholder", "Подсказка поля", w.placeholderText(), w)
            txt = w.toPlainText()
            if txt and len(txt) <= 2000:
                _add("text_edit", "Текст поля", txt, w)
        elif isinstance(w, QAbstractSpinBox):
            if w.suffix():
                _add("spin_suffix", "Суффикс поля", w.suffix(), w)
            if w.prefix():
                _add("spin_prefix", "Префикс поля", w.prefix(), w)
            if w.specialValueText():
                _add("spin_special", "Особое значение", w.specialValueText(), w)

        badge_tip = w.property("infoTipText")
        tip_text = str(badge_tip) if badge_tip else w.toolTip()
        if tip_text:
            _add("tooltip", "Подсказка", tip_text, w, mode="tooltip")

    # Если кликнули по viewport таблицы/списка/заголовка — сразу переходим к view.
    parent = widget.parentWidget()
    if (isinstance(parent, QAbstractItemView) and parent.viewport() is widget):
        _collect_from(parent, True)
        cur = parent.parentWidget()
    else:
        _collect_from(widget, True)
        cur = parent

    # Поднимаемся по родителям: полезно для внутренних виджетов (spinbox lineEdit,
    # значок ⓘ на вкладке, клик внутри QGroupBox без собственного текста и т.п.).
    depth = 0
    while cur is not None and depth < 6:
        if isinstance(cur, (QAbstractSpinBox, QTabBar, QComboBox, QAbstractButton)):
            _collect_from(cur, False)
        elif isinstance(cur, QGroupBox) and not targets:
            _collect_from(cur, False)
        elif not targets:
            badge_tip = cur.property("infoTipText")
            tip_text = str(badge_tip) if badge_tip else cur.toolTip()
            if tip_text:
                _add("tooltip", "Подсказка", tip_text, cur, mode="tooltip")
        cur = cur.parentWidget()
        depth += 1

    win = widget.window()
    if win is not None and win.windowTitle():
        _add("window_title", "Заголовок окна", win.windowTitle(), win)

    return targets


def _update_live_widget(anchor, old_text: str, new_text: str) -> None:
    if anchor is None:
        return
    try:
        if anchor.property("infoTipText") == old_text:
            anchor.setProperty("infoTipText", new_text)
        elif anchor.toolTip() == old_text:
            anchor.setToolTip(new_text)
        if isinstance(anchor, QTabBar):
            for i in range(anchor.count()):
                if anchor.tabToolTip(i) == old_text:
                    anchor.setTabToolTip(i, new_text)
        # Значок ⓘ на вкладке главного окна берёт текст из win._tab_info.
        if anchor.property("tabTipManaged"):
            win = anchor.window()
            tab_info = getattr(win, "_tab_info", None)
            if isinstance(tab_info, dict):
                for key, val in list(tab_info.items()):
                    if isinstance(val, tuple) and len(val) >= 3 and val[2] == old_text:
                        tab_info[key] = (val[0], val[1], new_text) + val[3:]
    except RuntimeError:
        pass


def _update_live_target(
    target: Optional[TextTarget], old_text: str, new_text: str, anchor=None,
) -> None:
    if target is None:
        _update_live_widget(anchor, old_text, new_text)
        return
    w = target.widget
    if w is None:
        return
    try:
        kind = target.kind
        if kind == "tooltip":
            _update_live_widget(w, old_text, new_text)
        elif kind == "tab_tooltip" and isinstance(w, QTabBar) and isinstance(target.extra, int):
            w.setTabToolTip(target.extra, new_text)
        elif kind == "tab" and isinstance(w, QTabBar) and isinstance(target.extra, int):
            w.setTabText(target.extra, new_text)
        elif kind in ("label", "button", "line_text", "menu_action"):
            w.setText(new_text)
        elif kind == "groupbox":
            w.setTitle(new_text)
        elif kind == "combo_item" and isinstance(w, QComboBox) and isinstance(target.extra, int):
            w.setItemText(target.extra, new_text)
        elif kind == "placeholder":
            w.setPlaceholderText(new_text)
        elif kind == "text_edit":
            w.setPlainText(new_text)
        elif kind == "spin_suffix":
            w.setSuffix(new_text)
        elif kind == "spin_prefix":
            w.setPrefix(new_text)
        elif kind == "spin_special":
            w.setSpecialValueText(new_text)
        elif kind == "header" and isinstance(w, QHeaderView) and isinstance(target.extra, int):
            model = w.model()
            if model is not None:
                model.setHeaderData(
                    target.extra, w.orientation(), new_text, Qt.ItemDataRole.DisplayRole,
                )
        elif kind == "header_tooltip" and isinstance(w, QHeaderView) and isinstance(target.extra, int):
            model = w.model()
            if model is not None:
                model.setHeaderData(
                    target.extra, w.orientation(), new_text, Qt.ItemDataRole.ToolTipRole,
                )
        elif kind == "item" and isinstance(w, QAbstractItemView) and target.extra is not None:
            model = w.model()
            if model is not None and target.extra.isValid():
                model.setData(target.extra, new_text, Qt.ItemDataRole.DisplayRole)
        elif kind == "item_tooltip" and isinstance(w, QAbstractItemView) and target.extra is not None:
            model = w.model()
            if model is not None and target.extra.isValid():
                model.setData(target.extra, new_text, Qt.ItemDataRole.ToolTipRole)
        elif kind == "window_title":
            w.setWindowTitle(new_text)
    except (RuntimeError, AttributeError):
        pass


class _MessengerPlainTextEdit(QPlainTextEdit):
    """Редактор с навигацией стрелками как в мессенджерах:
    ↓ на последней строке перемещает курсор в конец, ↑ на первой — в начало."""

    def keyPressEvent(self, event):
        key = event.key()
        mods = event.modifiers()
        if key in (Qt.Key.Key_Down, Qt.Key.Key_Up) and mods in (
            Qt.KeyboardModifier.NoModifier,
            Qt.KeyboardModifier.ShiftModifier,
        ):
            pos_before = self.textCursor().position()
            super().keyPressEvent(event)
            cur = self.textCursor()
            if cur.position() == pos_before:
                op = (
                    QTextCursor.MoveOperation.End
                    if key == Qt.Key.Key_Down
                    else QTextCursor.MoveOperation.Start
                )
                mode = (
                    QTextCursor.MoveMode.KeepAnchor
                    if mods & Qt.KeyboardModifier.ShiftModifier
                    else QTextCursor.MoveMode.MoveAnchor
                )
                cur.movePosition(op, mode)
                self.setTextCursor(cur)
            return
        super().keyPressEvent(event)


class _DevTooltipEditDialog(QDialog):
    """Окно правки текста подсказки или элемента UI с записью прямо в .py файл."""

    def __init__(
        self,
        old_text: str,
        matches: list[TooltipMatch],
        anchor=None,
        parent=None,
        targets: Optional[list[TextTarget]] = None,
    ):
        super().__init__(parent)
        self._targets: list[TextTarget] = list(targets) if targets else []
        self._current_target: Optional[TextTarget] = self._targets[0] if self._targets else None
        self._old_text = old_text
        self._matches = matches
        self._anchor = anchor
        self.saved_text: Optional[str] = None
        self.saved_location: str = ""

        is_tip_only = (
            not self._targets
            or (len(self._targets) == 1 and self._targets[0].mode == "tooltip")
        )
        self.setWindowTitle(
            "Dev: Редактировать подсказку" if is_tip_only else "Dev: Редактировать текст"
        )
        self.setMinimumSize(540, 320)
        self.setStyleSheet(
            "QDialog{background:#1e1e2e;color:#cdd6f4;}"
            "QLabel{color:#cdd6f4;font-size:12px;}"
            "QComboBox{background:#313244;color:#cdd6f4;border:1px solid #45475a;"
            "border-radius:4px;padding:4px 8px;font-size:12px;}"
            "QPlainTextEdit{background:#181825;color:#cdd6f4;border:1px solid #45475a;"
            "border-radius:6px;padding:8px;font-size:13px;}"
            "QPushButton{background:#313244;color:#cdd6f4;border:1px solid #45475a;"
            "border-radius:5px;padding:6px 14px;font-size:12px;}"
            "QPushButton:hover{background:#45475a;}"
            "QPushButton#saveBtn{background:#89b4fa;color:#11111b;border:none;font-weight:bold;}"
            "QPushButton#saveBtn:hover{background:#b4befe;}"
            "QPushButton#saveBtn:disabled{background:#45475a;color:#6c7086;}"
        )

        lay = QVBoxLayout(self)
        lay.setSpacing(8)

        self._cmb_target: Optional[QComboBox] = None
        if len(self._targets) > 1:
            tgt_row = QHBoxLayout()
            tgt_row.addWidget(QLabel("Элемент:"))
            self._cmb_target = QComboBox()
            for t in self._targets:
                self._cmb_target.addItem(t.label, t)
            self._cmb_target.currentIndexChanged.connect(self._on_target_changed)
            tgt_row.addWidget(self._cmb_target, 1)
            lay.addLayout(tgt_row)

        loc_row = QHBoxLayout()
        loc_lbl = QLabel("В коде:")
        loc_row.addWidget(loc_lbl)
        self._cmb_loc = QComboBox()
        self._populate_locations(matches)
        self._cmb_loc.currentIndexChanged.connect(self._update_context)
        loc_row.addWidget(self._cmb_loc, 1)
        lay.addLayout(loc_row)

        self._lbl_ctx = QLabel()
        self._lbl_ctx.setStyleSheet("color:#a6adc8;font-family:Consolas,monospace;font-size:11px;")
        self._lbl_ctx.setWordWrap(True)
        lay.addWidget(self._lbl_ctx)

        self._editor = _MessengerPlainTextEdit()
        self._editor.setPlainText(old_text)
        self._editor.setFocus()
        lay.addWidget(self._editor, 1)

        btn_row = QHBoxLayout()
        self._lbl_stats = QLabel()
        self._lbl_stats.setStyleSheet("color:#a6adc8;font-size:11px;")
        btn_row.addWidget(self._lbl_stats)
        btn_row.addStretch(1)

        btn_cancel = QPushButton("Отмена")
        btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(btn_cancel)

        self._btn_save = QPushButton("Сохранить в код (Ctrl+Enter)")
        self._btn_save.setObjectName("saveBtn")
        self._btn_save.clicked.connect(self._on_save)
        btn_row.addWidget(self._btn_save)
        lay.addLayout(btn_row)

        self._editor.textChanged.connect(self._update_stats)
        QShortcut(QKeySequence("Ctrl+Return"), self, activated=self._on_save)
        QShortcut(QKeySequence("Ctrl+Enter"), self, activated=self._on_save)

        self._update_context()
        self._update_stats()

    def _populate_locations(self, matches: list[TooltipMatch]) -> None:
        self._cmb_loc.blockSignals(True)
        self._cmb_loc.clear()
        editable_matches = [m for m in matches if not m.is_dynamic and not m.is_partial]
        if editable_matches:
            for m in editable_matches:
                tag = f" ({m.call_name})" if m.call_name else ""
                self._cmb_loc.addItem(f"{m.rel_path}:{m.lineno}{tag}", m)
        elif matches:
            for m in matches:
                prefix = "[f-строка] " if m.is_dynamic else ("[фрагмент] " if m.is_partial else "")
                tag = f" ({m.call_name})" if m.call_name else ""
                self._cmb_loc.addItem(f"{prefix}{m.rel_path}:{m.lineno}{tag}", m)
        else:
            self._cmb_loc.addItem("Не найдена как строка в коде (динамический текст)", None)
        self._cmb_loc.blockSignals(False)

    def _on_target_changed(self) -> None:
        if self._cmb_target is None:
            return
        t = self._cmb_target.currentData()
        if t is None:
            return
        self._current_target = t
        self._old_text = t.text
        self._anchor = t.widget if isinstance(t.widget, QWidget) else self._anchor
        matches = find_text_occurrences(t.text, anchor=self._anchor, mode=t.mode)
        self._matches = matches
        self._populate_locations(matches)
        self._editor.setPlainText(t.text)
        self._editor.document().setModified(False)
        self._update_context()
        self._update_stats()

    def _update_context(self):
        m = self._cmb_loc.currentData()
        if m is None:
            self._lbl_ctx.setText("Текст формируется динамически — автосохранение в код недоступно.")
            self._btn_save.setEnabled(False)
        elif m.is_dynamic:
            if m.template:
                self._lbl_ctx.setText(
                    f"f-строка ({m.context_line}) — можно править текст и оставлять/убирать {{выражения}}")
                self._editor.setPlainText(m.template)
                self._btn_save.setEnabled(True)
            else:
                self._lbl_ctx.setText(f"Найдена f-строка: {m.context_line}")
                self._btn_save.setEnabled(False)
        elif m.is_partial:
            self._lbl_ctx.setText(f"Фрагмент составного текста: {m.context_line}")
            self._editor.setPlainText(m.template or self._old_text)
            self._btn_save.setEnabled(True)
        else:
            self._lbl_ctx.setText(m.context_line)
            if self._editor.toPlainText() != self._old_text and not self._editor.document().isModified():
                self._editor.setPlainText(self._old_text)
            self._btn_save.setEnabled(True)

    def _update_stats(self):
        t = self._editor.toPlainText()
        lines = t.count("\n") + 1 if t else 0
        self._lbl_stats.setText(f"Символов: {len(t)} · Строк: {lines}")

    def _on_save(self):
        m = self._cmb_loc.currentData()
        if m is None or (m.is_dynamic and not m.template):
            return
        new_text = self._editor.toPlainText()
        try:
            apply_tooltip_edit(m, new_text)
        except Exception as exc:
            QMessageBox.warning(self, "Ошибка сохранения текста", str(exc))
            return
        if not m.is_dynamic and not m.is_partial:
            _update_live_target(self._current_target, self._old_text, new_text, anchor=self._anchor)
        elif m.is_partial and m.template and m.template in self._old_text:
            _update_live_target(
                self._current_target,
                self._old_text,
                self._old_text.replace(m.template, new_text, 1),
                anchor=self._anchor,
            )
        self.saved_text = new_text
        self.saved_location = f"{m.rel_path}:{m.lineno}"
        self.accept()


class _DevTipEditButton(QPushButton):
    """Крошечная кнопка «✎ Ред.» на подсказке (dev-режим, при зажатом Alt)."""

    def __init__(self):
        super().__init__("✎ Ред.", None)
        self.setWindowFlags(
            Qt.WindowType.ToolTip
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setObjectName("devTipEditBtn")
        self.setStyleSheet(
            "#devTipEditBtn{"
            "background:#313244;color:#89b4fa;border:1px solid #585b70;"
            "border-radius:4px;padding:1px 6px;font-size:11px;font-weight:bold;}"
            "#devTipEditBtn:hover{background:#89b4fa;color:#11111b;border-color:#89b4fa;}"
        )
        self.adjustSize()


class _DevTooltipController(QObject):
    """Управляет кнопкой редактирования на _InfoTipPopup и коридором наведения."""

    GRACE_MS = 350
    WATCH_MS = 120

    def __init__(self):
        super().__init__(None)
        self._btn: Optional[_DevTipEditButton] = None
        self._ensure_button()
        self._popup = None
        self._dialog_open = False
        self._suppress_rclick_until = 0.0
        self._grace_timer = QTimer(self)
        self._grace_timer.setSingleShot(True)
        self._grace_timer.timeout.connect(self._on_grace_timeout)
        self._watch_timer = QTimer(self)
        self._watch_timer.setInterval(self.WATCH_MS)
        self._watch_timer.timeout.connect(self._on_watch_tick)

    def _btn_alive(self) -> bool:
        return self._btn is not None and not sip.isdeleted(self._btn)

    @staticmethod
    def _has_valid_native_window(btn: _DevTipEditButton) -> bool:
        if (sys.platform != "win32"
                or not btn.testAttribute(Qt.WidgetAttribute.WA_WState_Created)):
            return True
        try:
            hwnd = int(btn.winId())
            return bool(hwnd and ctypes.windll.user32.IsWindow(hwnd))
        except Exception:
            return False

    def _ensure_button(self) -> _DevTipEditButton:
        if not self._btn_alive():
            self._btn = _DevTipEditButton()
            self._btn.clicked.connect(self._schedule_open_editor)
            return self._btn
        # После External WM_DESTROY на Windows Qt всё ещё считает виджет
        # созданным (WA_WState_Created=True), но HWND уже не существует и
        # последующие show() ничего не рисуют. Сбрасываем нативное окно через
        # destroy(), чтобы show() создал свежий валидный HWND.
        if not self._has_valid_native_window(self._btn):
            self._btn.hide()
            self._btn.destroy()
        return self._btn

    def _reparent_btn(self, parent) -> None:
        if not self._btn_alive():
            return
        if self._btn.parentWidget() is parent:
            return
        flags = self._btn.windowFlags()
        self._btn.hide()
        if self._btn.testAttribute(Qt.WidgetAttribute.WA_WState_Created):
            self._btn.destroy()
        self._btn.setParent(parent, flags)
        self._btn.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

    def is_edit_widget(self, obj) -> bool:
        if obj is None or not self._btn_alive():
            return False
        if obj is self._btn:
            return True
        try:
            wh = self._btn.windowHandle()
            if wh is not None and obj is wh:
                return True
        except RuntimeError:
            pass
        return False

    def is_pointer_on_edit_button(self) -> bool:
        if not self._btn_alive():
            return False
        try:
            if not self._btn.isVisible() or not self._has_valid_native_window(self._btn):
                return False
            pos = QCursor.pos()
            return self._btn.frameGeometry().adjusted(-4, -4, 4, 4).contains(pos)
        except RuntimeError:
            return False

    def _btn_shown(self) -> bool:
        try:
            return self._btn_alive() and self._btn.isVisible()
        except RuntimeError:
            return False

    def is_pointer_in_tip_zone(self, popup) -> bool:
        # Без кнопки «✎ Ред.» подсказка ведёт себя как обычная: не держится
        # под курсором и не закрывает соседние виджеты.
        if popup is None or not popup.isVisible() or not self._btn_shown():
            return False
        if self.is_pointer_on_edit_button():
            return True
        pos = QCursor.pos()
        if popup.frameGeometry().adjusted(-6, -6, 6, 6).contains(pos):
            return True
        return False

    def on_popup_shown(self, popup) -> None:
        self._popup = popup
        self._grace_timer.stop()
        self._watch_timer.stop()
        # «✎ Ред.» висит над соседними кнопками и перекрывает их, поэтому
        # появляется только при зажатом Alt (иначе — Alt + ПКМ по виджету).
        if not (QApplication.keyboardModifiers() & Qt.KeyboardModifier.AltModifier):
            if self._btn_shown():
                self._btn.hide()
            return
        btn = self._ensure_button()
        self._sync_modal_parent()
        self._position_button(popup)
        btn.show()
        btn.raise_()

    def on_popup_hidden(self, popup) -> None:
        self._grace_timer.stop()
        self._watch_timer.stop()
        if not self._btn_alive():
            self._btn = None
            return
        try:
            if self._btn.isVisible():
                self._btn.hide()
            if self._btn.parentWidget() is not None:
                self._reparent_btn(None)
        except RuntimeError:
            self._btn = None

    def _sync_modal_parent(self) -> None:
        """Внутри модального QDialog Qt блокирует клики по окнам без этого родителя."""
        modal = QApplication.activeModalWidget()
        self._reparent_btn(modal)

    def _position_button(self, popup) -> None:
        """Ставит «✎ Ред.» на ближайшем к якорному виджету краю подсказки.

        Так до кнопки всегда 0–10 px прямо от виджета (даже от мелкого ⓘ или
        квадратной кнопки и даже когда попап перевернулся НАД виджетом у нижнего
        края экрана), не приходится ехать через пустоту или соседние кнопки."""
        self._btn.adjustSize()
        bw, bh = self._btn.width(), self._btn.height()
        anchor_rect = None
        anchor = getattr(popup, "_anchor_obj", None)
        if anchor is not None:
            try:
                tl = anchor.mapToGlobal(anchor.rect().topLeft())
                anchor_rect = anchor.rect().translated(tl)
            except Exception:
                anchor_rect = None

        flipped_above = (
            anchor_rect is not None
            and popup.y() + popup.height() <= anchor_rect.top() + 4
        )
        y = (popup.y() + popup.height() - 2) if flipped_above else (popup.y() - bh + 2)

        min_x = popup.x()
        max_x = max(min_x, popup.x() + popup.width() - bw)
        if anchor_rect is not None:
            if anchor_rect.width() >= bw + 40:
                x = anchor_rect.right() - bw
            else:
                x = anchor_rect.left()
        else:
            src_pt = getattr(popup, "_source_point", None)
            x = src_pt.x() if src_pt is not None else max_x
        x = max(min_x, min(x, max_x))

        try:
            scr = QApplication.screenAt(popup.pos())
            sg = scr.availableGeometry() if scr else None
        except Exception:
            sg = None
        if sg is not None:
            if y < sg.top():
                y = popup.y() + popup.height() - 2
            elif y + bh > sg.bottom():
                y = popup.y() - bh + 2
            x = max(sg.left() + 2, min(x, sg.right() - bw - 2))
        self._btn.move(x, y)

    def defer_hide(self, popup) -> bool:
        """Откладывает скрытие подсказки, чтобы курсор успел доехать до «✎ Ред.»."""
        if popup is None or not popup.isVisible() or not self._btn_shown():
            return False
        self._popup = popup
        if self.is_pointer_in_tip_zone(popup):
            self._grace_timer.stop()
            if not self._watch_timer.isActive():
                self._watch_timer.start()
            return True
        if not self._grace_timer.isActive():
            self._grace_timer.start(self.GRACE_MS)
        return True

    def cancel_defer(self) -> None:
        self._grace_timer.stop()
        self._watch_timer.stop()

    def _on_grace_timeout(self) -> None:
        popup = self._popup
        if popup is None or not popup.isVisible():
            return
        if self.is_pointer_in_tip_zone(popup):
            if not self._watch_timer.isActive():
                self._watch_timer.start()
            return
        popup.hide()

    def _on_watch_tick(self) -> None:
        popup = self._popup
        if popup is None or not popup.isVisible():
            self._watch_timer.stop()
            return
        if self.is_pointer_on_edit_button():
            return
        if not self.is_pointer_in_tip_zone(popup):
            self._watch_timer.stop()
            popup.hide()
            return
        # Если курсор внутри попапа, но под ним уже ДРУГОЙ виджет со своей
        # подсказкой — не держим старую подсказку.
        try:
            import widgets as _w
            owner, text, _ = _w.HoverTipManager._tip_at(QCursor.pos())
            if owner is not None and (popup._anchor != id(owner) or popup.text() != text):
                self._watch_timer.stop()
                popup.hide()
        except Exception:
            pass

    def handle_mouse_press(self, obj, ev) -> bool:
        """Alt + ПКМ по любому виджету открывает dev-редактор его текста."""
        if self._dialog_open:
            return False
        if not hasattr(ev, "button") or ev.button() != Qt.MouseButton.RightButton:
            return False
        mods = ev.modifiers() if hasattr(ev, "modifiers") else Qt.KeyboardModifier.NoModifier
        if not (mods & Qt.KeyboardModifier.AltModifier):
            return False
        if self.is_edit_widget(obj):
            return False
        global_pos = (
            ev.globalPosition().toPoint()
            if hasattr(ev, "globalPosition")
            else QCursor.pos()
        )
        target_widget = QApplication.widgetAt(global_pos)
        if target_widget is None and isinstance(obj, QWidget):
            target_widget = obj
        if target_widget is None:
            return False
        if isinstance(target_widget.window(), _DevTooltipEditDialog):
            return False
        targets = extract_text_targets(target_widget, global_pos)
        if not targets:
            return False
        self._suppress_rclick_until = time.monotonic() + 0.5
        self.cancel_defer()
        if self._popup is not None and self._popup.isVisible():
            self._popup.hide()
        active_popup = QApplication.activePopupWidget()
        if active_popup is not None:
            active_popup.close()
        self._dialog_open = True
        QTimer.singleShot(0, lambda: self._open_text_editor(targets))
        return True

    def should_suppress_context_menu(self) -> bool:
        """Подавляет системное контекстное меню сразу после Alt + ПКМ."""
        return time.monotonic() < self._suppress_rclick_until

    def _open_text_editor(self, targets: list[TextTarget]) -> None:
        try:
            first = targets[0]
            anchor = first.widget if isinstance(first.widget, QWidget) else None
            matches = find_text_occurrences(first.text, anchor=anchor, mode=first.mode)
            parent = QApplication.activeModalWidget() or QApplication.activeWindow()
            dlg = _DevTooltipEditDialog(
                first.text, matches, anchor=anchor, parent=parent, targets=targets,
            )
            if dlg.exec() == QDialog.DialogCode.Accepted and dlg.saved_location:
                if parent is not None and hasattr(parent, "log"):
                    try:
                        parent.log(f"[Dev] Текст обновлён в {dlg.saved_location}")
                    except Exception:
                        pass
        finally:
            self._dialog_open = False

    def _schedule_open_editor(self) -> None:
        """Откладывает открытие редактора на следующий тик цикла событий, чтобы
        обработка клика по _btn завершилась до hide()/destroy()/setParent()."""
        if self._dialog_open or self._popup is None:
            return
        popup = self._popup
        old_text = popup.text()
        anchor = getattr(popup, "_anchor_obj", None)
        self.cancel_defer()
        if not old_text:
            popup.hide()
            return
        self._dialog_open = True
        QTimer.singleShot(0, lambda: self._open_editor(popup, old_text, anchor))

    def _open_editor(self, popup, old_text: str, anchor) -> None:
        try:
            popup.hide()
            matches = find_tooltip_occurrences(old_text, anchor=anchor)
            parent = QApplication.activeModalWidget() or QApplication.activeWindow()
            dlg = _DevTooltipEditDialog(old_text, matches, anchor=anchor, parent=parent)
            if dlg.exec() == QDialog.DialogCode.Accepted and dlg.saved_location:
                if parent is not None and hasattr(parent, "log"):
                    try:
                        parent.log(f"[Dev] Подсказка обновлена в {dlg.saved_location}")
                    except Exception:
                        pass
        finally:
            self._dialog_open = False


_CONTROLLER: Optional[_DevTooltipController] = None


def get_dev_tooltip_editor() -> Optional[_DevTooltipController]:
    """Возвращает синглтон dev-редактора подсказок или None в релизе/тестах."""
    global _CONTROLLER
    if not is_dev_tooltip_editor_enabled():
        return None
    if _CONTROLLER is None:
        _CONTROLLER = _DevTooltipController()
    return _CONTROLLER

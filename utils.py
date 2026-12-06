# -*- coding: utf-8 -*-
#
# SI-HYX — медиа-загрузчик и перекодировщик.
# Copyright (C) 2026 GoldensFire
#
# Свободное ПО: распространяется/изменяется на условиях GNU General Public
# License v3 (или новее) от Free Software Foundation. БЕЗ ВСЯКИХ ГАРАНТИЙ.
# Полный текст — в файле LICENSE (https://www.gnu.org/licenses/gpl-3.0.txt).
# utils.py — вспомогательные функции (ffmpeg/ffprobe, cookies, deno, и т.п.)
# Resolve deferred class annotations through the public namespace.
import sys as _sys
_api = _sys.modules[__name__]

import base64
import functools
import html as _html
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from config import (
    COOKIE_PATHS, CREATE_NO_WINDOW, FFMPEG, FFPROBE, IS_WIN, Image,
    ImageOps, QByteArray, QIcon, QPainter, QPixmap, QtGuiImage,
    SETTINGS_FILE, TEMP_DIR, USER_AGENT, _requests, http_get
)


def __getattr__(name):
    # requests подключается лениво (см. config._requests): на старте он никому не
    # нужен, а стоил ~240 мс до появления окна. Хук оставляет привычным
    # `utils.requests` — им пользуются тесты, подменяя requests.Session.
    # Внутри самого utils зовите _requests(), а не глобальное имя.
    if name == "requests":
        return _requests()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# ── Маскировка JS в HTML под VK ──────────────────────────────────────────────
# VK отклоняет .siq с читаемым JS: ловит тег <script> и литерал function/Function.
# Но JS в атрибуте-обработчике (onload=...) пропускает, ЕСЛИ в нём нет слова
# function — проверенный рабочий приём (файл oden.html) прячет «Function» через
# склейку 'Fun'+'ction' и не содержит ни <script>, ни function.
#
# Стратегия (прирост веса ≈ +33%, одинарный base64):
#   • видимая часть = точный паттерн oden: onload="const launch='Fun'+'ction';
#     window[launch](atob('<LOADER>'))();" — VK видит только это;
#   • <LOADER> (base64) — крошечный фиксированный загрузчик: читает payload из
#     data-si и пересоздаёт <script> (createElement, function, 'script' — внутри
#     base64, VK их не читает). Двойное кодирование тут дёшево: загрузчик мал;
#   • сам код игры лежит в data-si одинарным base64 ("b:<base64>"|"s:<url>",
#     разделитель '|'). Для VK это безопасная base64-каша, БОЛЬШОЙ код повторно
#     НЕ кодируется → нет раздувания вдвое.
# Пересозданные <script> исполняются в ГЛОБАЛЬНОЙ области, поэтому существующие
# инлайн onclick=... работают. Внешние <script src> грузятся по цепочке (onload)
# перед инлайн-кодом — порядок сохраняется.
# Закрывающий тег матчим как </script…> с любыми пробелами/мусором до '>'
# (браузеры принимают </script >, </script foo="bar"> и т.п.) — иначе
# часть скриптов осталась бы незакодированной (CodeQL py/bad-tag-filter).
_B64_SCRIPT_RX = re.compile(r'(?is)<script\b([^>]*)>(.*?)</script\b[^>]*>')
_B64_SRC_RX    = re.compile(r'(?i)src\s*=\s*[\'"]([^\'"]+)[\'"]')
# Атрибуты тега <script>: имя и опциональное значение в "..." / '...' / без кавычек.
# Ветки не пересекаются — без риска ReDoS.
_B64_ATTR_RX = re.compile(
    r'([A-Za-z_:][\w:.-]*)(?:\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s"\'=<>`]+)))?'
)
# Значения type=, которые браузер исполняет как JavaScript (WHATWG HTML).
# Любой иной type (text/plain, application/json, x-shader/… и т. п.) — блок данных.
_B64_JS_TYPES = frozenset({
    "",
    "module",
    "text/javascript",
    "application/javascript",
    "text/ecmascript",
    "application/ecmascript",
    "text/javascript1.0",
    "text/javascript1.1",
    "text/javascript1.2",
    "text/javascript1.3",
    "text/javascript1.4",
    "text/javascript1.5",
    "text/jscript",
    "text/livescript",
    "text/x-ecmascript",
    "text/x-javascript",
    "application/x-ecmascript",
    "application/x-javascript",
})
# 1×1 прозрачный gif — носитель onload-триггера
_B64_GIF = 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7'
# Максимум символов в одном непрерывном куске base64. VK режет файл, если
# встречает длинную НЕПРЕРЫВНУЮ base64-строку (порог опытно между 184 и 612).
# 120 — с запасом ниже 184. Дробится и payload (data-si), и сам загрузчик (onload).
_B64_CHUNK = 120

# Загрузчик полного режима:
#   m:<b64>             — document.body.innerHTML (DOM/svg/canvas/onclick)
#   s:<url>             — внешний <script src> без доп. атрибутов
#   e:<attrs_b64>:<url> — внешний <script src> с атрибутами (type="module", crossorigin…)
#   a:<attrs_b64>:<b64> — инлайн <script> или блок данных с атрибутами (id, type, data-*)
#   b:<b64>             — инлайн <script> без атрибутов
_FULL_LOADER = (
    r"var im=document.querySelector('img[data-si]');"
    r"var q=im.getAttribute('data-si').split('|');"
    r"var td=new TextDecoder();"
    r"function D(v){return td.decode(Uint8Array.from("
    r"atob(v.replace(/[^A-Za-z0-9+\/=]/g,'')),"
    r"function(c){return c.charCodeAt(0);}));}"
    r"function A(s,u){var a=JSON.parse(D(u));"
    r"for(var j=0;j<a.length;j++)s.setAttribute(a[j][0],a[j][1]);}"
    r"var i=0;function n(){if(i>=q.length)return;"
    r"var it=q[i++],k=it.charAt(0),v=it.slice(2);"
    r"if(k=='m'){document.body.innerHTML=D(v);n();}"
    r"else if(k=='s'){var s=document.createElement('script');"
    r"s.onload=s.onerror=n;s.src=v;document.body.appendChild(s);}"
    r"else if(k=='e'){var p=v.indexOf(':'),s=document.createElement('script');"
    r"A(s,v.slice(0,p));s.onload=s.onerror=n;s.src=v.slice(p+1);document.body.appendChild(s);}"
    r"else if(k=='a'){var p=v.indexOf(':'),s=document.createElement('script');"
    r"A(s,v.slice(0,p));s.textContent=D(v.slice(p+1));document.body.appendChild(s);n();}"
    r"else{var s=document.createElement('script');"
    r"s.textContent=D(v);document.body.appendChild(s);n();}}n();"
)

from si_hyx_parts.utils.html_mask import (
    _parse_script_attrs,
    _is_js_script_type,
    mask_html_js,
)


# ── Лёгкая маскировка (доп-режим) ────────────────────────────────────────────
# ЧТО РЕЖЕТ VK (установлено эмпирически): фильтр «исполняемый файл» ловит
# ЛИТЕРАЛЬНЫЕ <script>, eval, function/Function в открытой части документа.
# Заведомо проходящий вывод = оболочка mask_html_js: в открытом HTML НЕТ ни
# одного <script>/eval/function — всё тело и скрипты лежат в data-si, а запуск
# идёт через `window['Fun'+'ction'](atob(<loader>))()` в onload скрытой картинки.
#
# Оптимизация размера в лёгком режиме:
#   1) крупные base64/data:-литералы внутри инлайн-JS выносятся в элементы
#      `r:<idx>:<сырой base64>` (без повторного base64) → window.__SI_Ak;
#   2) скрипты-данные (например <script id="data" type="text/plain">), чьё
#      содержимое само является чистым base64, кладутся сырыми в
#      `d:<attrs_b64>:<сырой base64>` (без двойного base64) и восстанавливаются
#      в DOM с исходными атрибутами до запуска JS.
#
# Сканер JS для выноса ассетов: различает комментарии, строки, шаблонные строки
# и regexp-литералы `/…/`, чтобы кавычка внутри регулярки вроде `/"/g` не
# сбивала парсинг. Все ветки под `*`/`+` строго непересекающиеся (без ReDoS).
_LITE_SCAN_RX = re.compile(
    r'//[^\n]*'                           # строчный комментарий
    r'|/\*[\s\S]*?\*/'                    # блочный комментарий
    r'|"(?:[^"\\]|\\[\s\S])*"'            # "строка"
    r"|'(?:[^'\\]|\\[\s\S])*'"            # 'строка'
    r'|`|/'                               # шаблон или слэш (деление / regexp)
)
_LITE_REGEX_RX = re.compile(
    r'/(?:\\[^\n]|\[(?:\\[^\n]|[^\]\\\n])*\]|[^/\\\n\[])+/[A-Za-z]*'
)
_LITE_TPL_CHUNK_RX = re.compile(r'(?:[^`\\$]|\\[\s\S]|\$(?!\{))*')
_LITE_REGEX_PREV_KW = frozenset({
    "return", "case", "throw", "in", "of", "typeof", "void",
    "delete", "new", "yield", "await", "else", "do", "instanceof",
})
# Крупный ассет: строковый литерал из ЧИСТОГО base64 (опц. с data:-префиксом)
# длиной ≥ порога. Внутри такого литерала нет кавычек/скобок — выносится как есть.
_LITE_HOIST_MIN = 512
_LITE_ASSET_INNER_RX = re.compile(
    r'(?:data:[\w.+/;=-]*?base64,)?[A-Za-z0-9+/=]+')
_LITE_PURE_B64_RX = re.compile(r'[A-Za-z0-9+/=\s]+')
_LITE_WS_RX = re.compile(r'\s+')

from si_hyx_parts.utils.html_mask import _lite_hoist_assets


# Loader lite: всё то же, что _FULL_LOADER, плюс:
#   r:<idx>:<raw>        — сырой ассет → window.__SI_A<idx> (без декодирования)
#   d:<attrs_b64>:<raw>  — сырой base64 data-скрипт с исходными атрибутами
_LITE_LOADER = (
    r"var im=document.querySelector('img[data-si]');"
    r"var q=im.getAttribute('data-si').split('|');"
    r"var td=new TextDecoder();"
    r"function D(v){return td.decode(Uint8Array.from("
    r"atob(v.replace(/[^A-Za-z0-9+\/=]/g,'')),"
    r"function(c){return c.charCodeAt(0);}));}"
    r"function R(v){return v.replace(/\s/g,'');}"
    r"function A(s,u){var a=JSON.parse(D(u));"
    r"for(var j=0;j<a.length;j++)s.setAttribute(a[j][0],a[j][1]);}"
    r"var i=0;function n(){if(i>=q.length)return;"
    r"var it=q[i++],k=it.charAt(0),v=it.slice(2);"
    r"if(k=='m'){document.body.innerHTML=D(v);n();}"
    r"else if(k=='r'){var p=v.indexOf(':');"
    r"window['__SI_A'+v.slice(0,p)]=R(v.slice(p+1));n();}"
    r"else if(k=='d'){var p=v.indexOf(':'),s=document.createElement('script');"
    r"A(s,v.slice(0,p));s.textContent=R(v.slice(p+1));document.body.appendChild(s);n();}"
    r"else if(k=='s'){var s=document.createElement('script');"
    r"s.onload=s.onerror=n;s.src=v;document.body.appendChild(s);}"
    r"else if(k=='e'){var p=v.indexOf(':'),s=document.createElement('script');"
    r"A(s,v.slice(0,p));s.onload=s.onerror=n;s.src=v.slice(p+1);document.body.appendChild(s);}"
    r"else if(k=='a'){var p=v.indexOf(':'),s=document.createElement('script');"
    r"A(s,v.slice(0,p));s.textContent=D(v.slice(p+1));document.body.appendChild(s);n();}"
    r"else{var s=document.createElement('script');"
    r"s.textContent=D(v);document.body.appendChild(s);n();}}n();"
)

from si_hyx_parts.utils.html_mask import mask_html_js_lite, ensure_deno_on_path


# Включаем Deno в PATH при старте — нужно для скачивания с YouTube
ensure_deno_on_path()


# Helpers
# Предкомпилированные регулярные выражения — не пересоздаются при каждом вызове
_RE_ANSI    = re.compile(r'\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])')


_RE_LUFS    = re.compile(r'\{[\s\S]*?\}')  # нежадный — не захватывает лишние блоки


_RE_DIGITS  = re.compile(r'(\d+)')


def clean_ansi(text: str) -> str:
    return _RE_ANSI.sub('', text)


# ── Настройки: чтение и запись, переживающие любой сбой ──────────────────────
# История потерь (см. также main.py::_load_settings): «все настройки слетели»
# случалось, когда load_settings() отдавал {} при ЖИВОМ файле на диске, а первое
# же авто-сохранение писало поверх дефолты — вместе с .bak, то есть насовсем.
# Поэтому здесь три независимых рубежа:
#   1) чтение НЕ считает «пусто» ответом: занятый файл (антивирус, второй
#      экземпляр программы, индексатор) перечитывается, а не признаётся утраченным;
#   2) в .bak уходит только ФАКТИЧЕСКИ ВАЛИДНЫЙ прежний файл — битый/обрезанный
#      settings.json больше не может вытеснить последнюю рабочую копию;
#   3) сверх .bak ведётся история из нескольких снимков (settings.json.1…5),
#      так что даже две подряд неудачные записи не уничтожают настройки.
_SETTINGS_HISTORY = 5            # сколько снимков храним сверх .bak
_SETTINGS_SNAPSHOT_INTERVAL = 600.0   # не чаще одного снимка в 10 минут

from si_hyx_parts.utils.settings_store import (
    _settings_history_paths,
    _settings_candidates,
    _read_settings_file,
    load_settings_ex,
    load_settings,
    settings_files_exist,
    _replace_with_retry,
    _snapshot_settings_history,
    save_settings,
    save_settings_async,
    flush_settings_saves,
    save_json_atomic,
)
from si_hyx_parts.utils.media_info import human_size
from si_hyx_parts.utils.web import (
    url_host,
    host_matches,
    parse_youtube_start_seconds,
    get_cookies_path,
)

from si_hyx_parts.utils.web import _cookie_matches_domain, is_direct_cdn_video, download_cdn_direct


# ──────────────────────────────────────────────────────────────────────────
#  Kodik resolver — извлечение прямого m3u8 из встроенного плеера Kodik.
#  Работает для animego.online и других сайтов, использующих Kodik
#  (yt-dlp его не поддерживает напрямую).
# ──────────────────────────────────────────────────────────────────────────

# Сайты, которые yt-dlp и так качает напрямую — для них Kodik-резолвер не нужен.
KNOWN_DIRECT_SITES = (
    "youtube.com", "youtu.be", "tiktok.com", "instagram.com", "vk.com", "vk.ru",
    "vkvideo.ru", "vimeo.com", "twitch.tv", "twitter.com", "x.com", "dailymotion.com",
    "reddit.com", "redd.it", "soundcloud.com", "facebook.com", "fb.watch", "ok.ru",
    "rutube.ru", "bilibili.com", "bilibili.tv", "b23.tv", "coub.com", "yandex.ru",
    "dzen.ru", "pinterest.", "streamable.com", "kick.com", "rumble.com",
    "nicovideo.jp", "nico.ms", "bandcamp.com", "mixcloud.com", "odysee.com",
    "medal.tv", "bitchute.com", "ted.com", "loom.com", "wistia.com", "imgur.com",
    "9gag.com", "tumblr.com", "threads.net", "bsky.app", "t.me", "telegram.org",
    "discord.com", "discordapp.com",
)

# Домены плеера Kodik (меняются со временем — список основных)
_KODIK_HOST_RE = re.compile(
    r'(?:https?:)?//[\w.-]*(?:kodik|aniqit|anivod|kodikplayer)[\w.-]*'
    r'/(?:seria|serial|video|episode)/[^\s"\'<>\\]+', re.I)

from si_hyx_parts.utils.kodik import (
    _kodik_decode,
    is_embed_candidate,
    _find_kodik_iframe,
    _attr,
    _parse_kodik_selects,
    _selected_option,
    _is_animego,
    is_animego_site,
    _animego_base,
    _animego_anime_id,
    _animego_player_content,
    _animego_parse,
    _animego_kodik_players,
    animego_get_info,
    _animego_resolve_kodik_url,
    kodik_get_info,
)

from si_hyx_parts.utils.dreamerscast import (
    is_dreamerscast_site,
    resolve_dreamerscast,
)
from si_hyx_parts.utils.kodik import resolve_kodik
from si_hyx_parts.utils.ffmpeg_tools import (
    parse_version, check_ffmpeg, ffmpeg_problem, bin_tools_problem,
)
from si_hyx_parts.utils.web import default_download_dir, clean_url
from si_hyx_parts.utils.media_info import pretty_audio_codec, fmt_bitrate_with_codec

from si_hyx_parts.utils.media_info import (
    probe_media,
    get_media_info,
    audio_stream_count,
    csv_fields,
    csv_first,
    get_fps_float,
    get_video_codec,
)


_CODEC_LABELS = {
    'h264': 'H.264', 'avc': 'H.264', 'avc1': 'H.264',
    'hevc': 'H.265', 'h265': 'H.265',
    'av1': 'AV1', 'av01': 'AV1',
    'vp9': 'VP9', 'vp8': 'VP8',
    'mpeg4': 'MPEG-4', 'mpeg2video': 'MPEG-2',
}

from si_hyx_parts.utils.media_info import codec_label, get_video_codec_label, get_pix_fmt
from si_hyx_parts.utils.ffmpeg_tools import (
    overlay_chroma_format,
    escape_filter_path,
    overlay_filter_graph,
    measure_loudness,
    loudnorm_stats,
    loudnorm_linear_opts,
)
from si_hyx_parts.utils.desktop import (
    play_done_sound,
    rasterize_svg,
    open_image_any,
    load_pixmap_any,
)

from si_hyx_parts.utils.desktop import pil_to_qimage, pil_to_qicon, reveal_in_explorer, move_to_trash
from si_hyx_parts.utils.ffmpeg_tools import detect_ffmpeg_encoders, require_svt

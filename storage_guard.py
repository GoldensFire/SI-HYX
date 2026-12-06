"""Stop generation before a full volume destroys temporary media or a pack."""
import errno
import os
from pathlib import Path
import shutil
import tempfile

import app_paths as _app_paths

MIB = 1024 * 1024
WORK_RESERVE = 256 * MIB
START_RESERVE = 1024 * MIB


def _strict_tmp_hint(path) -> str:
    try:
        if not _app_paths.is_strict_tmp():
            return ""
        ptmp = os.path.normcase(os.path.abspath(_app_paths.temp_dir()))
        loc = os.path.normcase(os.path.abspath(str(path)))
        if os.path.commonpath([loc, ptmp]) == ptmp:
            return (
                " Включён строгий режим временных файлов в data/tmp — его можно "
                "отключить в Настройках → «Хранилище»."
            )
    except (OSError, ValueError):
        pass
    return ""


class StorageError(OSError):
    def __init__(self, path, required, available):
        super().__init__(errno.ENOSPC,
                         f"Недостаточно места на диске для {path}: свободно {available / MIB:.0f} МиБ, "
                         f"нужно не менее {required / MIB:.0f} МиБ. Освободите место; готовые вопросы сохраняются."
                         f"{_strict_tmp_hint(path)}",
                         str(path))


def free_space_bytes(path) -> int:
    location = Path(path).absolute()
    while not location.exists() and location != location.parent:
        location = location.parent
    return int(shutil.disk_usage(location).free)


def require_space(path, required=WORK_RESERVE):
    location = Path(path).absolute()
    while not location.exists() and location != location.parent:
        location = location.parent
    available = shutil.disk_usage(location).free
    if available < required:
        raise StorageError(location, required, available)


def require_temp_space(required=WORK_RESERVE):
    """Проверяет свободное место в активном TEMP (системном или data/tmp)."""
    require_space(tempfile.gettempdir(), required)


def raise_if_full(error, path):
    if isinstance(error, StorageError):
        raise error
    text = str(error).casefold()
    if (getattr(error, "errno", None) == errno.ENOSPC
            or any(word in text for word in ("no space left", "disk full", "not enough space", "недостаточно места"))):
        raise StorageError(path, WORK_RESERVE, 0) from (error if isinstance(error, BaseException) else None)

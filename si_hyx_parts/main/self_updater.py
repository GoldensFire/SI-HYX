# -*- coding: utf-8 -*-
# SI-HYX — Copyright (C) 2026 GoldensFire; GNU GPL v3 or later.
# See LICENSE and the public module for attribution and API.
"""Нативный Python-апдейтер (`SI-HYX.exe --apply-update <job.json>`).

Заменяет прежнюю цепочку wscript → PowerShell -ExecutionPolicy Bypass → .ps1/.js/.cmd
в %TEMP%, которую режут эвристики антивирусов и AppLocker/WDAC.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from xml.sax.saxutils import escape as xml_escape


def build_task_xml(command: str, arguments: str = "", working_dir: str = "") -> str:
    """Формирует UTF-16 XML определения задачи Планировщика задач Windows
    (без триггеров, LeastPrivilege, запускается через `schtasks /Run`)."""
    esc_cmd = xml_escape(command or "")
    esc_args = xml_escape(arguments or "")
    esc_dir = xml_escape(working_dir or "")
    args_xml = f"<Arguments>{esc_args}</Arguments>" if arguments else ""
    dir_xml = f"<WorkingDirectory>{esc_dir}</WorkingDirectory>" if working_dir else ""
    return (
        '<?xml version="1.0" encoding="UTF-16"?>\r\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\r\n'
        '  <Triggers />\r\n'
        '  <Principals>\r\n'
        '    <Principal id="Author">\r\n'
        '      <LogonType>InteractiveToken</LogonType>\r\n'
        '      <RunLevel>LeastPrivilege</RunLevel>\r\n'
        '    </Principal>\r\n'
        '  </Principals>\r\n'
        '  <Settings>\r\n'
        '    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\r\n'
        '    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>\r\n'
        '    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\r\n'
        '    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>\r\n'
        '    <Enabled>true</Enabled>\r\n'
        '  </Settings>\r\n'
        '  <Actions Context="Author">\r\n'
        '    <Exec>\r\n'
        f'      <Command>{esc_cmd}</Command>\r\n'
        f'      {args_xml}\r\n'
        f'      {dir_xml}\r\n'
        '    </Exec>\r\n'
        '  </Actions>\r\n'
        '</Task>\r\n'
    )


def register_and_run_task(task_name: str, xml_path: str, command: str,
                          arguments: str = "", working_dir: str = "") -> bool:
    """Создаёт и немедленно запускает задачу Планировщика через UTF-16 XML."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    xml_text = build_task_xml(command, arguments=arguments, working_dir=working_dir)
    with open(xml_path, "wb") as f:
        f.write(xml_text.encode("utf-16"))
    cr = subprocess.run(
        ["schtasks", "/Create", "/F", "/TN", task_name, "/XML", xml_path],
        creationflags=flags,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=25,
    )
    if cr.returncode != 0:
        return False
    rn = subprocess.run(
        ["schtasks", "/Run", "/TN", task_name],
        creationflags=flags,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )
    return rn.returncode == 0


def _delete_task_silent(task_name: str):
    if not task_name or not sys.platform.startswith("win"):
        return
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.run(
            ["schtasks", "/Delete", "/TN", task_name, "/F"],
            creationflags=flags,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
    except Exception:
        pass


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _wait_pid_exit(pid: int, timeout_s: float = 30.0) -> bool:
    """Ждёт завершения процесса с указанным PID."""
    if not pid or pid <= 0:
        return True
    if sys.platform.startswith("win"):
        try:
            import ctypes
            from ctypes import wintypes
            SYNCHRONIZE = 0x00100000
            WAIT_OBJECT_0 = 0x00000000
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            k32.WaitForSingleObject.restype = wintypes.DWORD
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL
            h = k32.OpenProcess(SYNCHRONIZE, False, int(pid))
            if not h:
                return True
            try:
                res = k32.WaitForSingleObject(h, int(max(1.0, timeout_s) * 1000))
                return res == WAIT_OBJECT_0
            finally:
                k32.CloseHandle(h)
        except Exception:
            pass
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except OSError:
            return True
        time.sleep(0.25)
    return False


def _wait_file_unlocked(path: str, timeout_s: float = 30.0) -> bool:
    """Ждёт, пока файл перестанет быть заблокирован (можно открыть на запись)."""
    if not path or not os.path.exists(path):
        return True
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if not os.path.exists(path):
            return True
        try:
            with open(path, "r+b"):
                return True
        except OSError:
            time.sleep(0.4)
    return False


def _copy_file_retry(src: str, dst: str, retries: int = 3) -> None:
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    last_err = None
    for attempt in range(max(1, retries)):
        try:
            shutil.copy2(src, dst)
            return
        except OSError as e:
            last_err = e
            time.sleep(0.3 * (attempt + 1))
    if last_err is not None:
        raise last_err


def _sync_tree_mirror(src_dir: str, dst_dir: str) -> None:
    """Копирует все файлы из src_dir в dst_dir, а затем удаляет в dst_dir
    устаревшие файлы/папки, которых нет в src_dir.
    В отличие от robocopy /MIR, удаление происходит только после успешного
    копирования всех новых файлов."""
    os.makedirs(dst_dir, exist_ok=True)
    src_rel_files = set()
    src_rel_dirs = set()
    for root, dirs, files in os.walk(src_dir):
        rel_root = os.path.relpath(root, src_dir)
        if rel_root == ".":
            rel_root = ""
        for d in dirs:
            r = os.path.join(rel_root, d) if rel_root else d
            src_rel_dirs.add(os.path.normcase(r))
            os.makedirs(os.path.join(dst_dir, r), exist_ok=True)
        for name in files:
            r = os.path.join(rel_root, name) if rel_root else name
            src_rel_files.add(os.path.normcase(r))
            _copy_file_retry(os.path.join(root, name), os.path.join(dst_dir, r))

    # Удаляем устаревшие файлы и пустые директории, оставшиеся от прошлой версии.
    for root, dirs, files in os.walk(dst_dir, topdown=False):
        rel_root = os.path.relpath(root, dst_dir)
        if rel_root == ".":
            rel_root = ""
        for name in files:
            r = os.path.join(rel_root, name) if rel_root else name
            if os.path.normcase(r) not in src_rel_files:
                try:
                    os.remove(os.path.join(root, name))
                except OSError:
                    pass
        for d in dirs:
            r = os.path.join(rel_root, d) if rel_root else d
            if os.path.normcase(r) not in src_rel_dirs:
                try:
                    shutil.rmtree(os.path.join(root, d), ignore_errors=True)
                except OSError:
                    pass


def _copy_tree_merge(src_dir: str, dst_dir: str, exclude_top: set = None) -> None:
    """Копирует src_dir поверх dst_dir без удаления посторонних файлов в dst_dir."""
    exclude_norm = {os.path.normcase(x) for x in (exclude_top or ())}
    os.makedirs(dst_dir, exist_ok=True)
    for entry in os.listdir(src_dir):
        if os.path.normcase(entry) in exclude_norm:
            continue
        s_path = os.path.join(src_dir, entry)
        d_path = os.path.join(dst_dir, entry)
        if os.path.isdir(s_path):
            for root, _dirs, files in os.walk(s_path):
                rel = os.path.relpath(root, s_path)
                target_root = d_path if rel == "." else os.path.join(d_path, rel)
                os.makedirs(target_root, exist_ok=True)
                for name in files:
                    _copy_file_retry(os.path.join(root, name),
                                     os.path.join(target_root, name))
        elif os.path.isfile(s_path):
            _copy_file_retry(s_path, d_path)


def _verify_copied_full(src_root: str, dst_dir: str, leaf: str) -> str:
    """Проверяет целостность скопированного обновления:
    • SHA256 exe совпадает с источником;
    • все файлы из _internal скопированы и совпадают по размеру.
    Возвращает "" при успехе или описание проблемы."""
    src_exe = os.path.join(src_root, leaf)
    dst_exe = os.path.join(dst_dir, leaf)
    if not os.path.isfile(dst_exe):
        return f"После копирования отсутствует {leaf} (вероятно, удалён антивирусом)."
    try:
        if _sha256_file(dst_exe) != _sha256_file(src_exe):
            return f"Контрольная сумма SHA256 {leaf} не совпала с источником."
    except OSError as e:
        return f"Не удалось проверить {leaf}: {e}"

    src_int = os.path.join(src_root, "_internal")
    dst_int = os.path.join(dst_dir, "_internal")
    if os.path.isdir(src_int):
        missing = []
        for root, _dirs, files in os.walk(src_int):
            rel = os.path.relpath(root, src_int)
            for name in files:
                sp = os.path.join(root, name)
                dp = os.path.join(dst_int, name) if rel == "." else os.path.join(dst_int, rel, name)
                rel_show = name if rel == "." else os.path.join(rel, name)
                if not os.path.isfile(dp):
                    missing.append(rel_show)
                    continue
                try:
                    if os.path.getsize(dp) != os.path.getsize(sp):
                        missing.append(rel_show)
                except OSError:
                    missing.append(rel_show)
        if missing:
            shown = ", ".join(missing[:6])
            more = f" и ещё {len(missing) - 6}" if len(missing) > 6 else ""
            return (
                f"После копирования пропали или повреждены файлы _internal ({len(missing)}): "
                f"{shown}{more} (вероятно, удалены антивирусом)."
            )
    return ""


def _verify_copied_bin(src_bin: str, dst_bin: str) -> str:
    """Проверяет, что все файлы из src_bin легли в dst_bin с нужным размером."""
    missing = []
    for root, _dirs, files in os.walk(src_bin):
        rel = os.path.relpath(root, src_bin)
        for name in files:
            sp = os.path.join(root, name)
            dp = os.path.join(dst_bin, name) if rel == "." else os.path.join(dst_bin, rel, name)
            if not os.path.isfile(dp):
                missing.append(name)
                continue
            try:
                if os.path.getsize(dp) != os.path.getsize(sp):
                    missing.append(name)
            except OSError:
                missing.append(name)
    if missing:
        shown = ", ".join(missing[:6])
        more = f" и ещё {len(missing) - 6}" if len(missing) > 6 else ""
        return (f"После копирования пропали или повреждены файлы bin ({len(missing)}): "
                f"{shown}{more} (вероятно, удалены антивирусом).")
    return ""


def _relaunch_app(app_exe: str, dst_dir: str, launch_task: str,
                  launch_xml: str, log_fn, skip_schtasks: bool = False) -> bool:
    """Перезапускает установленный app_exe. Возвращает True, если использовался schtasks."""
    if not os.path.isfile(app_exe):
        log_fn(f"Relaunch skipped: target exe missing: {app_exe}")
        return False

    def _try_popen() -> bool:
        try:
            DETACHED = getattr(subprocess, "DETACHED_PROCESS", 0)
            NEWGRP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            env = None
            try:
                import app_paths as _app_paths
                env = _app_paths.clean_relaunch_env(
                    strip_data_dir=os.path.join(dst_dir, "data"),
                )
            except Exception:
                env = None
            subprocess.Popen([app_exe], cwd=dst_dir, env=env,
                             creationflags=DETACHED | NEWGRP, close_fds=True)
            log_fn("Relaunch started via detached Popen.")
            return True
        except Exception as e:
            log_fn(f"Relaunch Popen failed: {e}")
            return False

    def _try_task() -> bool:
        if not (sys.platform.startswith("win") and launch_task and launch_xml):
            return False
        try:
            if register_and_run_task(launch_task, launch_xml, app_exe, working_dir=dst_dir):
                log_fn("Relaunch task triggered.")
                time.sleep(2.0)
                _delete_task_silent(launch_task)
                return True
        except Exception as e:
            log_fn(f"Relaunch XML task failed: {e}")
        return False

    if skip_schtasks:
        if _try_popen():
            return False
        return _try_task()

    if _try_task():
        return True
    _try_popen()
    return False


def execute_update_job(job: dict, status_cb=None) -> int:
    """Выполняет установку обновления по описанию из job.json."""
    log_path = job.get("log_path", "")
    lock_path = job.get("lock_path", "")
    fail_marker = job.get("fail_marker", "")
    src_root = job.get("src_root", "")
    dst_dir = job.get("dst_dir", "")
    app_exe = job.get("app_exe", "")
    backup_dir = job.get("backup_dir", "")
    task_name = job.get("task_name", "SIHYX_SelfUpdate")
    launch_task = job.get("launch_task", "SIHYX_SelfUpdate_Launch")
    launch_xml = job.get("launch_xml", "")
    app_pid = int(job.get("app_pid", 0) or 0)
    mode = str(job.get("mode", "full") or "full")
    skip_schtasks = bool(job.get("skip_schtasks", False))
    used_schtasks = not skip_schtasks
    leaf = os.path.basename(app_exe) if app_exe else "SI-HYX.exe"

    def log_fn(msg: str):
        if log_path:
            try:
                os.makedirs(os.path.dirname(log_path), exist_ok=True)
                stamp = time.strftime("%H:%M:%S")
                with open(log_path, "a", encoding="utf-8") as f:
                    f.write(f"{stamp} {msg}\n")
            except Exception:
                pass

    def set_status(text: str):
        if status_cb:
            try:
                status_cb(text)
            except Exception:
                pass

    # Атомарная защита от двойного запуска.
    if lock_path:
        try:
            os.makedirs(os.path.dirname(lock_path), exist_ok=True)
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
        except FileExistsError:
            return 0
        except OSError:
            pass

    try:
        log_fn("Updater started.")
        log_fn(f"Mode={mode} AppPid={app_pid}")
        log_fn(f"Src={src_root}")
        log_fn(f"Dst={dst_dir}")
        log_fn(f"Exe={app_exe}")

        set_status("Ожидание закрытия программы…")
        _wait_pid_exit(app_pid, timeout_s=30.0)
        if mode == "full":
            free = _wait_file_unlocked(app_exe, timeout_s=30.0)
            log_fn(f"Exe free={free}")
        time.sleep(0.5)

        # Резервная копия текущей версии (храним до первого успешного старта новой версии).
        set_status("Создание резервной копии…")
        has_backup = False
        try:
            if backup_dir:
                if os.path.exists(backup_dir):
                    shutil.rmtree(backup_dir, ignore_errors=True)
                os.makedirs(backup_dir, exist_ok=True)
                if mode == "bin_only":
                    dst_bin = os.path.join(dst_dir, "bin")
                    if os.path.isdir(dst_bin):
                        _copy_tree_merge(dst_bin, os.path.join(backup_dir, "bin"))
                    has_backup = True
                else:
                    if os.path.isfile(app_exe):
                        _copy_file_retry(app_exe, os.path.join(backup_dir, leaf))
                    dst_int = os.path.join(dst_dir, "_internal")
                    if os.path.isdir(dst_int):
                        _copy_tree_merge(dst_int, os.path.join(backup_dir, "_internal"))
                    has_backup = True
            log_fn(f"Backup ready={has_backup}")
        except Exception as e:
            log_fn(f"Backup error: {e}")

        # Копирование новой версии: сначала _internal, потом остальное, последним — exe!
        set_status("Копирование файлов обновления…")
        copy_err = ""
        for attempt in range(1, 11):
            try:
                if mode == "bin_only":
                    src_bin = os.path.join(src_root, "bin")
                    if not os.path.isdir(src_bin):
                        src_bin = src_root
                    dst_bin = os.path.join(dst_dir, "bin")
                    _copy_tree_merge(src_bin, dst_bin)
                    copy_err = _verify_copied_bin(src_bin, dst_bin)
                else:
                    src_int = os.path.join(src_root, "_internal")
                    dst_int = os.path.join(dst_dir, "_internal")
                    # 1) _internal первым
                    if os.path.isdir(src_int):
                        _sync_tree_mirror(src_int, dst_int)
                    # 2) Остальные файлы и папки корня (кроме _internal, backup, data и самого exe)
                    _copy_tree_merge(
                        src_root,
                        dst_dir,
                        exclude_top={"_internal", ".sihyx_update_backup", "data", leaf},
                    )
                    # 3) exe — последним
                    src_exe = os.path.join(src_root, leaf)
                    _copy_file_retry(src_exe, app_exe)
                    copy_err = _verify_copied_full(src_root, dst_dir, leaf)
                if not copy_err:
                    log_fn(f"Copy and verify OK on try {attempt}.")
                    break
                log_fn(f"Verify failed on try {attempt}: {copy_err}")
            except Exception as e:
                copy_err = str(e)
                log_fn(f"Copy try {attempt} error: {copy_err}")
            time.sleep(2.0)

        if not copy_err:
            # Успех: backup_dir НЕ удаляем — его удалит новая версия при первом успешном старте.
            if fail_marker and os.path.exists(fail_marker):
                try:
                    os.remove(fail_marker)
                except OSError:
                    pass
            set_status("Запуск обновлённой версии…")
        else:
            log_fn(f"Copy FAILED: {copy_err}. Rolling back...")
            set_status("Ошибка обновления — откат к предыдущей версии…")
            if has_backup and backup_dir and os.path.isdir(backup_dir):
                try:
                    if mode == "bin_only":
                        bak_bin = os.path.join(backup_dir, "bin")
                        if os.path.isdir(bak_bin):
                            _copy_tree_merge(bak_bin, os.path.join(dst_dir, "bin"))
                    else:
                        bak_int = os.path.join(backup_dir, "_internal")
                        if os.path.isdir(bak_int):
                            _sync_tree_mirror(bak_int, os.path.join(dst_dir, "_internal"))
                        bak_exe = os.path.join(backup_dir, leaf)
                        if os.path.isfile(bak_exe):
                            _copy_file_retry(bak_exe, app_exe)
                    log_fn("Rollback finished.")
                except Exception as e:
                    log_fn(f"Rollback error: {e}")
                shutil.rmtree(backup_dir, ignore_errors=True)
            if fail_marker:
                try:
                    with open(fail_marker, "w", encoding="utf-8") as f:
                        f.write(f"{copy_err}\nЛог: {log_path}")
                except OSError:
                    pass

        # Перезапуск строго установленного app_exe (НЕ из staging/TEMP).
        if os.path.isfile(app_exe):
            if _relaunch_app(app_exe, dst_dir, launch_task, launch_xml, log_fn,
                             skip_schtasks=skip_schtasks):
                used_schtasks = True
        else:
            msg = (
                f"После обновления отсутствует {app_exe} (вероятно, удалён антивирусом). "
                f"Скопируйте файлы вручную из {src_root} и добавьте папку программы в исключения."
            )
            log_fn(msg)
            if fail_marker:
                try:
                    with open(fail_marker, "w", encoding="utf-8") as f:
                        f.write(msg)
                except OSError:
                    pass

        log_fn("Done.")
        return 0 if not copy_err else 1
    finally:
        for p in (lock_path, launch_xml):
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
        if used_schtasks:
            _delete_task_silent(launch_task)
            _delete_task_silent(task_name)


def run_apply_update_cli(job_path: str) -> int:
    """Точка входа для `SI-HYX.exe --apply-update <job.json>`.
    Показывает компактное окно «Идёт обновление…», пока фоновый поток
    выполняет обновление."""
    try:
        with open(job_path, "r", encoding="utf-8") as f:
            job = json.load(f)
    except Exception:
        return 1

    try:
        from PyQt6.QtCore import Qt, QTimer
        from PyQt6.QtWidgets import QApplication, QLabel, QProgressBar, QVBoxLayout, QWidget

        app = QApplication(sys.argv[:1])
        app.setStyle("Fusion")
        win = QWidget()
        win.setWindowTitle("Обновление SI-HYX")
        win.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.CustomizeWindowHint
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        win.setFixedSize(360, 96)
        win.setStyleSheet(
            "QWidget{background:#1e1e2e; color:#cdd6f4; font-size:13px;}"
            "QProgressBar{border:1px solid #45475a; border-radius:4px; background:#313244; height:14px;}"
            "QProgressBar::chunk{background:#89b4fa; border-radius:3px;}"
        )
        lay = QVBoxLayout(win)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)
        lbl = QLabel("Идёт обновление SI-HYX…", win)
        bar = QProgressBar(win)
        bar.setRange(0, 0)
        bar.setTextVisible(False)
        lay.addWidget(lbl)
        lay.addWidget(bar)

        state = {"text": "Идёт обновление SI-HYX…", "done": False, "rc": 0}
        lock = threading.Lock()

        def _status(t: str):
            with lock:
                state["text"] = t

        def _worker():
            rc = execute_update_job(job, status_cb=_status)
            with lock:
                state["rc"] = rc
                state["done"] = True

        threading.Thread(target=_worker, daemon=True).start()

        timer = QTimer(win)
        def _poll():
            with lock:
                lbl.setText(state["text"])
                done = state["done"]
            if done:
                timer.stop()
                win.close()
                app.quit()

        timer.timeout.connect(_poll)
        timer.start(100)
        win.show()
        app.exec()
        return int(state["rc"])
    except Exception:
        return execute_update_job(job)

# -*- coding: utf-8 -*-
# SI-HYX — Copyright (C) 2026 GoldensFire; GNU GPL v3 or later.
# See LICENSE and the public module for attribution and API.
"""Главное окно: обновление yt-dlp и самого приложения."""
import main as _api


class UnifiedWindowUpdatesMixin:
    """Главное окно: обновление yt-dlp и самого приложения."""

    def _update_ytdlp(self):
        """Обновляет yt-dlp.exe до последнего NIGHTLY (работает только для
        standalone-exe). Именно nightly первым получает исправления экстракторов,
        когда TikTok/YouTube ломают разметку (стабильный канал отстаёт на недели).
        `--update-to nightly` и переключает канал, и обновляет за один шаг —
        повторные нажатия тянут свежий nightly.

        ПРИМЕЧАНИЕ: ошибка TikTok «universal data for rehydration» — НЕ про версию.
        Это флапающий JS-challenge (~60% запусков отдают пустую страницу,
        НЕЗАВИСИМО от версии/UA/cookies). Лечится ПОВТОРАМИ процесса в workers.py
        (InfoWorker и YtdlpWorker), а не обновлением — см. там."""
        base = _api.ytdlp_base_cmd()
        if not base:
            self.log("yt-dlp не найден — положите yt-dlp.exe в папку bin рядом с программой.")
            return
        if len(base) != 1:
            self.log("Обновление доступно только для bin/yt-dlp.exe "
                     "(в dev-режиме используется pip-версия: обновляйте через `pip install -U yt-dlp`).")
            return
        exe = base[0]
        self.log("Обновляю yt-dlp (nightly)…")

        def _run():
            try:
                p = _api.subprocess.run([exe, "--update-to", "nightly"],
                                   stdout=_api.subprocess.PIPE, stderr=_api.subprocess.STDOUT,
                                   text=True, encoding="utf-8", errors="replace",
                                   creationflags=_api.CREATE_NO_WINDOW, timeout=180)
                for ln in (p.stdout or "").splitlines():
                    if ln.strip():
                        self.log_signal.emit(ln.strip())
                if p.returncode == 0:
                    self.log_signal.emit("Готово (обновление yt-dlp).")
                else:
                    self.log_signal.emit(f"Ошибка обновления yt-dlp (код {p.returncode}).")
            except Exception as e:
                self.log_signal.emit(f"Ошибка обновления yt-dlp: {e}")

        _api.threading.Thread(target=_run, daemon=True).start()

    @staticmethod
    def _ssl_hint(exc) -> str:
        """Подсказка пользователю при ошибке проверки SSL-сертификата."""
        try:
            if _api.is_ssl_cert_error(exc):
                return (
                    " (Ошибка проверки SSL-сертификата. Если у вас антивирус с "
                    "проверкой HTTPS — Kaspersky, ESET, Avast/AVG, Bitdefender — "
                    "отключите сканирование защищённых соединений для github.com "
                    "и api.github.com.)"
                )
        except Exception:
            pass
        return ""

    # ------------------------------------------------------------------
    # Автообновление через GitHub Releases
    # ------------------------------------------------------------------
    def _check_updates(self, silent: bool = True):
        """Опрашивает GitHub API о последнем релизе. Если он новее текущей
        версии — эмитит update_available_sig (показ диалога на GUI-потоке)."""
        def _run():
            try:
                best_tag, best_ver, best_rel = self._fetch_latest_release()

                if best_rel is not None and best_ver > _api.parse_version(_api.APP_VERSION):
                    # Выбираем ассет умно: только код (update-архив), если bin не
                    # менялся, иначе полный zip (см. _pick_update_asset). Третьим
                    # элементом — ожидаемый sha256, четвёртым — флаг «необязательное
                    # обновление» (manifest["silent"]): такой релиз остаётся обычным
                    # (не pre-release, не draft) — новые пользователи с GitHub качают
                    # именно его, — но тихая (авто) проверка при запуске программы
                    # НЕ показывает плашку; узнать о нём можно только вручную, кнопкой
                    # «Проверить обновления».
                    best_url, best_size, best_sha, best_silent = self._pick_update_asset(best_rel)
                    if best_url:
                        if silent and best_silent:
                            return
                        # запоминаем, тихая ли это проверка — слот решает, уважать ли «пропуск»
                        self._check_was_silent = silent
                        changelog = str(best_rel.get("body") or "").strip()
                        self.update_available_sig.emit(
                            best_tag, best_url, best_size, best_sha, changelog)
                    elif not silent:
                        self.log_signal.emit("Обновление найдено, но подходящий ассет не найден.")
                elif not silent:
                    self.log_signal.emit(
                        f"Обновлений нет. Текущая версия: {_api.APP_VERSION}"
                        f" (последняя: {best_tag or '—'}).")
            except Exception as e:
                hint = self._ssl_hint(e)
                if silent:
                    import logging as _logging
                    _logging.getLogger("si_hyx.updates").warning(
                        "Тихая проверка обновлений не удалась: %s%s", e, hint
                    )
                else:
                    self.log_signal.emit(f"Не удалось проверить обновления: {e}{hint}")

        _api.threading.Thread(target=_run, daemon=True).start()

    @staticmethod
    def _fetch_latest_release():
        """(tag, version_tuple, release) самого свежего релиза с zip-ассетом.
        Берём СПИСОК релизов (а не /latest), чтобы учитывать и pre-release
        (beta), которые /latest пропускает. Ошибки сети пробрасываются."""
        api = (f"https://api.github.com/repos/{_api.GITHUB_OWNER}/{_api.GITHUB_REPO}"
               f"/releases?per_page=10")
        with _api.http_get(api, headers={
            "User-Agent": _api.APP_NAME,
            "Accept": "application/vnd.github+json",
        }, timeout=15, allow_insecure=False) as r:
            releases = _api.json.loads(r.read().decode("utf-8", "replace"))
        if not isinstance(releases, list):
            releases = []
        best_tag, best_ver, best_rel = "", (0,), None
        for rel in releases:
            if not isinstance(rel, dict) or rel.get("draft"):
                continue
            tag = rel.get("tag_name") or rel.get("name") or ""
            ver = _api.parse_version(tag)
            has_zip = any(str(a.get("name", "")).lower().endswith(".zip")
                          for a in rel.get("assets", []))
            if has_zip and ver > best_ver:
                best_ver, best_tag, best_rel = ver, tag, rel
        return best_tag, best_ver, best_rel

    @staticmethod
    def _local_bin_sha() -> str:
        """Хеш текущего набора bin — читаем из bin/.binver рядом с программой.
        Пусто, если файла нет (старая установка без манифеста) → значит «bin
        неизвестен», и обновление возьмёт полный zip. Пусто и тогда, когда
        .binver есть, а какого-либо из ключевых инструментов bin нет
        (антивирус удалил ffmpeg, ffprobe, yt-dlp или deno): иначе update-архив
        без bin так и оставил бы программу с неполным bin."""
        try:
            if getattr(_api.sys, "frozen", False):
                app_dir = _api.os.path.dirname(_api.os.path.abspath(_api.sys.executable))
            else:
                app_dir = _api.os.path.dirname(_api.os.path.abspath(_api.__file__))
            bin_dir = _api.os.path.join(app_dir, "bin")
            for tool in ("ffmpeg", "ffprobe", "yt-dlp", "deno"):
                exe = tool + (".exe" if _api.IS_WIN else "")
                if not _api.os.path.isfile(_api.os.path.join(bin_dir, exe)):
                    return ""
            with open(_api.os.path.join(bin_dir, ".binver"), encoding="ascii") as f:
                return f.read().strip()
        except Exception:
            return ""

    @staticmethod
    def _is_valid_sha256(value: str) -> bool:
        s = (value or "").strip().lower()
        return len(s) == 64 and all(c in "0123456789abcdef" for c in s)

    @staticmethod
    def _verify_manifest_signature(manifest: dict, public_key_hex: str):
        """Проверяет Ed25519-подпись manifest.json.
        Возвращает (ok: bool, err: str), различая отсутствие модуля cryptography
        и неверную подпись."""
        sig_hex = str(manifest.get("signature", "") or "").strip()
        if not sig_hex or not public_key_hex:
            return False, "Подпись manifest.json отсутствует."
        try:
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        except ImportError:
            return False, (
                "Не удалось проверить подпись manifest.json: в сборке отсутствует "
                "модуль cryptography."
            )
        try:
            payload = {k: v for k, v in manifest.items() if k != "signature"}
            raw = _api.json.dumps(
                payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ).encode("utf-8")
            pub = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex.strip()))
            pub.verify(bytes.fromhex(sig_hex), raw)
            return True, ""
        except Exception:
            return False, "Подпись manifest.json не прошла проверку (Ed25519)."

    @classmethod
    def _fetch_verified_manifest(cls, assets, expected_tag: str = ""):
        """Скачивает и проверяет manifest.json из релиза (allow_insecure=False).
        Если задан UPDATE_MANIFEST_PUBLIC_KEY — требует валидную подпись Ed25519.
        Если задан expected_tag — сверяет manifest['version'] с тегом релиза
        (защита от отката валидно подписанным старым манифестом).
        Возвращает (dict, "") или (None, текст_ошибки)."""
        man = next(
            (a for a in (assets or [])
             if str(a.get("name", "")).lower() == "manifest.json"),
            None,
        )
        if man is None:
            return None, "В релизе отсутствует manifest.json."
        url = man.get("browser_download_url", "")
        if not url:
            return None, "В manifest.json отсутствует ссылка для загрузки."
        try:
            with _api.http_get(url, headers={"User-Agent": _api.APP_NAME},
                               timeout=15, allow_insecure=False) as r:
                data = _api.json.loads(r.read().decode("utf-8", "replace"))
        except Exception as e:
            return None, f"Не удалось скачать manifest.json: {e}{cls._ssl_hint(e)}"
        if not isinstance(data, dict):
            return None, "Некорректный формат manifest.json."
        pub_key = (getattr(_api, "UPDATE_MANIFEST_PUBLIC_KEY", "") or "").strip()
        if pub_key:
            sig_ok, sig_err = cls._verify_manifest_signature(data, pub_key)
            if not sig_ok:
                return None, sig_err
        if expected_tag:
            man_ver = str(data.get("version", "") or "").strip()
            if not man_ver or _api.parse_version(man_ver) != _api.parse_version(expected_tag):
                return None, (
                    f"Версия в manifest.json ({man_ver or '—'}) не совпадает с "
                    f"тегом релиза ({expected_tag})."
                )
        return data, ""

    def _repair_bundled_tools(self):
        """Восстанавливает инструменты папки bin (ffmpeg, ffprobe, yt-dlp, deno).
        Сначала ищет компактный bin-архив (BinHYX-v….zip) с bin_zip_sha в manifest;
        если в релизе его нет — ставит full-архив последнего релиза."""
        if getattr(self, "_updating", False):
            self.log("Обновление уже идёт — дождитесь его окончания.")
            return
        if not getattr(_api.sys, "frozen", False):
            self.log("Починка доступна только в собранной программе (.exe). "
                     "Положите ffmpeg.exe, ffprobe.exe, yt-dlp.exe и deno.exe в папку bin.")
            return
        self.log("Ищу архив инструментов bin в последнем релизе…")

        def _run():
            try:
                tag, _ver, rel = self._fetch_latest_release()
                if rel is None:
                    self.log_signal.emit("Не нашёл на GitHub релиз с архивом программы.")
                    return
                assets = rel.get("assets", [])
                data, err = self._fetch_verified_manifest(assets, expected_tag=tag)
                if data is None:
                    self.log_signal.emit(
                        f"Починка отменена: {err} Установка без проверки контрольной суммы запрещена.")
                    return
                bin_asset = next(
                    (a for a in assets
                     if str(a.get("name", "")).lower().startswith("binhyx")
                     or str(a.get("name", "")).lower().endswith("-bin.zip")),
                    None,
                )
                bin_sha = str(data.get("bin_zip_sha", "") or "").strip().lower()
                if bin_asset is not None and self._is_valid_sha256(bin_sha):
                    size = int(bin_asset.get("size", 0) or 0)
                    if size:
                        self.log_signal.emit(
                            f"Архив bin {tag}: ~{size / 1024 / 1024:.0f} МБ (без моделей и кода).")
                    self.repair_download_sig.emit(
                        tag, bin_asset.get("browser_download_url", ""), bin_sha, "bin_only"
                    )
                    return

                full = next((a for a in assets
                             if str(a.get("name", "")).lower().endswith("-full.zip")), None)
                if full is None:
                    self.log_signal.emit(f"В релизе {tag} нет полного архива (…-full.zip).")
                    return
                sha = str(data.get("full_sha", "") or "").strip().lower()
                if not self._is_valid_sha256(sha):
                    self.log_signal.emit(
                        "Починка отменена: в manifest.json отсутствует корректный full_sha.")
                    return
                size = int(full.get("size", 0) or 0)
                if size:
                    self.log_signal.emit(f"Полная версия {tag}: ~{size / 1024 / 1024:.0f} МБ.")
                self.repair_download_sig.emit(
                    tag, full.get("browser_download_url", ""), sha, "full"
                )
            except Exception as e:
                self.log_signal.emit(
                    f"Не удалось найти архив для починки: {e}{self._ssl_hint(e)}"
                )

        _api.threading.Thread(target=_run, daemon=True).start()

    def _on_repair_download_ready(self, version: str, url: str, sha: str, mode: str = "full"):
        """GUI-поток: найденный bin/full-архив качаем обычным путём обновления."""
        if not url or getattr(self, "_updating", False):
            return
        self._pending_update_url = url
        self._pending_update_version = version
        self._pending_update_sha = sha or ""
        self._pending_update_mode = mode or "full"
        self._start_update_download(url)

    def _pick_update_asset(self, rel):
        """Решает, что качать из релиза, экономя трафик:
        • update-архив (только код, ~десятки МБ) — если bin не изменился
          (manifest.bin_sha == локальный bin/.binver);
        • full-архив (код + bin, ~сотни МБ) — если bin изменился.
        Требует валидный manifest.json (и Ed25519-подпись, если задан
        UPDATE_MANIFEST_PUBLIC_KEY) и непустой SHA256 выбранного архива;
        без них обновление отменяется.
        Возвращает (url, size_bytes, sha256, silent)."""
        assets = rel.get("assets", [])
        rel_tag = str(rel.get("tag_name") or rel.get("name") or "").strip()

        def by(pred):
            return next((a for a in assets if pred(str(a.get("name", "")).lower())), None)

        # update-архив: префикс "updatehyx" (новое имя UpdateHYX-vX.Y.Z.zip) +
        # легаси-префикс "hyxupdate" (старое имя) и суффиксы
        # "-update.zip"/"-app.zip"/"app.zip".
        def is_update(n):
            return (n.startswith("updatehyx") or n.startswith("hyxupdate")
                    or n.endswith("-update.zip")
                    or n.endswith("-app.zip") or n == "app.zip")

        def is_bin_only(n):
            return n.startswith("binhyx") or n.endswith("-bin.zip")

        update_asset = by(is_update)
        full_asset   = by(lambda n: n.endswith(".zip") and not is_update(n) and not is_bin_only(n))

        man, err = self._fetch_verified_manifest(assets, expected_tag=rel_tag)
        if man is None:
            self.log_signal.emit(
                f"Обновление отменено: {err} Установка без проверки контрольной суммы запрещена.")
            return ("", 0, "", False)

        remote_bin_sha = man.get("bin_sha", "") or ""
        is_silent = bool(man.get("silent", False))

        bin_unchanged = bool(remote_bin_sha) and remote_bin_sha == self._local_bin_sha()
        if bin_unchanged and update_asset:
            self.log_signal.emit("Обновление: bin не изменился — качаем только update-часть (меньше трафика).")
            chosen, sha = update_asset, (man.get("update_sha", "") or "")
        else:
            chosen = full_asset or update_asset
            sha = (man.get("full_sha", "") or "") if chosen is full_asset else (man.get("update_sha", "") or "")

        sha = str(sha).strip().lower()
        if not chosen or not self._is_valid_sha256(sha):
            self.log_signal.emit(
                "Обновление отменено: в manifest.json отсутствует корректная контрольная сумма архива.")
            return ("", 0, "", False)
        return (chosen.get("browser_download_url", ""), int(chosen.get("size", 0) or 0), sha, is_silent)

    def _skip_file(self):
        return _api.os.path.join(_api.CONFIG_DIR, "skipped_update.txt")

    def _load_skipped_version(self):
        try:
            with open(self._skip_file(), encoding="utf-8") as f:
                return f.read().strip()
        except Exception:
            return ""

    def _save_skipped_version(self, version: str):
        try:
            _api.os.makedirs(_api.CONFIG_DIR, exist_ok=True)
            with open(self._skip_file(), "w", encoding="utf-8") as f:
                f.write(version or "")
        except Exception:
            pass

    def _on_banner_skip(self):
        """«Пропустить версию»: запоминаем версию — авто-проверка её больше не
        предлагает (ручная «Проверить обновления» всё равно покажет)."""
        ver = self._pending_update_version
        self._skipped_update_version = ver
        self._save_skipped_version(ver)
        self.update_banner.setVisible(False)
        if ver:
            self.log(f"Версия {ver} пропущена. Предложу обновиться при следующем релизе "
                     f"(или нажмите «Проверить обновления» вручную).")

    def _on_update_available(self, version: str, url: str, size: int,
                             sha: str = "", changelog: str = ""):
        if getattr(self, "_updating", False):
            return
        # Пропущенную версию не показываем при ТИХОЙ (авто) проверке; ручная
        # проверка («Проверить обновления») показывает баннер всегда.
        if (version and version == self._skipped_update_version
                and getattr(self, "_check_was_silent", True)):
            return
        if not getattr(_api.sys, "frozen", False):
            self.log(f"Доступна новая версия {version}, но автоустановка работает "
                     f"только в собранной программе (.exe). Скачайте вручную.")
            return
        sz = f"~{size/1024/1024:.0f} МБ" if size else "размер неизвестен"
        self._pending_update_url = url
        self._pending_update_version = version
        self._pending_update_sha = sha or ""
        self._pending_update_mode = "full"
        self._ready_update_src = ""
        self._pending_update_changelog = changelog or ""
        self.update_banner_lbl.setText(
            f"Доступна новая версия {version} ({sz}). "
            f"Программа обновится и перезапустится.")
        self.btn_changelog.setVisible(bool(self._pending_update_changelog))
        self.update_banner.setVisible(True)

    def _on_banner_update(self):
        self.update_banner.setVisible(False)
        ready_src = getattr(self, "_ready_update_src", "") or ""
        if ready_src and _api.os.path.isdir(ready_src):
            self._ready_update_src = ""
            self._updating = True
            self._apply_update(ready_src)
            return
        if self._pending_update_url:
            self._start_update_download(self._pending_update_url)

    def _show_changelog(self):
        """Окно со списком изменений релиза (тело релиза с GitHub releases,
        обычно Markdown — рендерим как Markdown)."""
        text = (self._pending_update_changelog or "").strip()
        if not text:
            return
        ver = self._pending_update_version or ""
        dlg = _api.QDialog(self)
        dlg.setWindowTitle(f"Что нового — {ver}" if ver else "Что нового")
        dlg.setWindowFlag(_api.Qt.WindowType.WindowMaximizeButtonHint, True)
        v = _api.QVBoxLayout(dlg); v.setContentsMargins(12, 12, 12, 12); v.setSpacing(8)
        view = _api.QTextEdit(dlg); view.setReadOnly(True)
        try:
            view.setMarkdown(text)        # GitHub-тело релиза — Markdown
        except Exception:
            view.setPlainText(text)       # на всякий случай — как есть
        v.addWidget(view)
        row = _api.QHBoxLayout(); row.addStretch(1)
        btn_close = _api.QPushButton("Закрыть", dlg)
        btn_close.clicked.connect(dlg.close)
        row.addWidget(btn_close)
        v.addLayout(row)
        g = self.geometry()
        dlg.resize(max(560, int(g.width() * 0.6)), max(420, int(g.height() * 0.7)))
        dlg.move(g.x() + (g.width() - dlg.width()) // 2,
                 g.y() + (g.height() - dlg.height()) // 2)
        dlg.exec()

    @staticmethod
    def _update_staging_dir() -> str:
        """Рабочая папка обновления: ``data/tmp/update`` в портативном режиме,
        иначе ``%TEMP%/sihyx_update``."""
        import app_paths as _app_paths
        return _app_paths.update_staging_dir()

    def _start_update_download(self, url: str):
        if getattr(self, "_updating", False):
            return
        expected_sha = (getattr(self, "_pending_update_sha", "") or "").strip().lower()
        if not self._is_valid_sha256(expected_sha):
            self.log(
                "Ошибка обновления: отсутствует корректная контрольная сумма архива "
                "(manifest.json). Установка отменена.")
            return
        self._updating = True
        self.log("Скачивание обновления…")

        def _run():
            try:
                tmp = self._update_staging_dir()
                _api.shutil.rmtree(tmp, ignore_errors=True)
                _api.os.makedirs(tmp, exist_ok=True)
                zip_path = _api.os.path.join(tmp, "update.zip")

                with _api.http_get(url, headers={"User-Agent": _api.APP_NAME}, timeout=60,
                              allow_insecure=False) as r:
                    total = int(r.headers.get("Content-Length", 0) or 0)
                    done = 0
                    last_pct = -1
                    with open(zip_path, "wb") as f:
                        while True:
                            chunk = r.read(262144)
                            if not chunk:
                                break
                            f.write(chunk)
                            done += len(chunk)
                            if total:
                                pct = done * 100 // total
                                if pct != last_pct and pct % 5 == 0:
                                    last_pct = pct
                                    self.log_signal.emit(f"Загрузка обновления: {pct}%")

                # Обязательная проверка целостности: сверяем sha256 загруженного
                # архива с ожидаемым из manifest. Битый/подменённый zip не распаковываем.
                h = _api.hashlib.sha256()
                with open(zip_path, "rb") as f:
                    for chunk in iter(lambda: f.read(1024 * 1024), b""):
                        h.update(chunk)
                actual_sha = h.hexdigest()
                if actual_sha != expected_sha:
                    self.log_signal.emit(
                        "Ошибка обновления: контрольная сумма архива не совпала "
                        "(файл повреждён или подменён). Установка отменена.")
                    self._updating = False
                    return
                self.log_signal.emit("Контрольная сумма архива подтверждена.")

                self.log_signal.emit("Распаковка обновления…")
                extract_dir = _api.os.path.join(tmp, "extracted")
                _api.os.makedirs(extract_dir, exist_ok=True)
                extract_real = _api.os.path.realpath(extract_dir)
                import zipfile
                expected_files = []
                with zipfile.ZipFile(zip_path) as z:
                    for member in z.infolist():
                        target = _api.os.path.realpath(
                            _api.os.path.join(extract_real, member.filename)
                        )
                        if target != extract_real and not target.startswith(
                            extract_real + _api.os.sep
                        ):
                            raise ValueError(
                                f"Недопустимый путь в архиве обновления: {member.filename}"
                            )
                        if not member.is_dir():
                            expected_files.append((member.filename, target, member.file_size))
                    z.extractall(extract_dir)

                # Проверка целостности после распаковки: если антивирус отправил
                # файлы (exe, pyd, dll, ffmpeg.exe и т.д.) в карантин — обнаружим
                # это ДО копирования и не повредим рабочую установку.
                missing_or_corrupt = []
                for rel_name, target_path, exp_size in expected_files:
                    if not _api.os.path.isfile(target_path):
                        missing_or_corrupt.append(rel_name)
                        continue
                    try:
                        if _api.os.path.getsize(target_path) != exp_size:
                            missing_or_corrupt.append(rel_name)
                    except OSError:
                        missing_or_corrupt.append(rel_name)
                if missing_or_corrupt:
                    shown = ", ".join(missing_or_corrupt[:6])
                    more = (f" и ещё {len(missing_or_corrupt) - 6}"
                            if len(missing_or_corrupt) > 6 else "")
                    self.log_signal.emit(
                        f"Ошибка обновления: антивирус удалил или повредил "
                        f"{len(missing_or_corrupt)} файлов после распаковки: "
                        f"{shown}{more}. Добавьте папку программы и {tmp} "
                        f"в исключения антивируса и повторите обновление."
                    )
                    self._updating = False
                    return

                mode = getattr(self, "_pending_update_mode", "full") or "full"
                if mode == "bin_only":
                    bin_sub = _api.os.path.join(extract_dir, "bin")
                    src_root = extract_dir if _api.os.path.isdir(bin_sub) else extract_dir
                else:
                    src_root = self._find_exe_root(extract_dir)
                    if not src_root:
                        self.log_signal.emit(
                            f"Ошибка обновления: после распаковки отсутствует "
                            f"{_api.APP_NAME}.exe (вероятно, удалён антивирусом)."
                        )
                        self._updating = False
                        return
                self.update_ready_sig.emit(src_root)
            except Exception as e:
                self.log_signal.emit(f"Ошибка обновления: {e}{self._ssl_hint(e)}")
                self._updating = False

        _api.threading.Thread(target=_run, daemon=True).start()

    @staticmethod
    def _find_exe_root(root: str):
        """Ищет каталог, в котором лежит SI-HYX.exe, внутри распакованного архива."""
        target = _api.APP_NAME + ".exe"
        for dirpath, _dirs, files in _api.os.walk(root):
            if target in files:
                return dirpath
        return None

    def _check_previous_update_failure(self):
        """Проверяет маркер провала прошлого обновления. При успешном старте
        новой версии (маркера нет) в фоне удаляет .sihyx_update_backup и
        временные файлы обновлений (как в data/tmp/update, так и в прежнем
        %TEMP%\\sihyx_update), а также старые задачи SIHYX_SelfUpdate*."""
        import app_paths as _app_paths
        staging_dirs = []
        seen_norm = set()
        for cand in (self._update_staging_dir(), _app_paths.legacy_update_staging_dir()):
            if not cand:
                continue
            norm = _api.os.path.normcase(_api.os.path.abspath(cand))
            if norm not in seen_norm:
                seen_norm.add(norm)
                staging_dirs.append(cand)

        had_failure = False
        for upd_dir in staging_dirs:
            fail_marker = _api.os.path.join(upd_dir, "update_failed.txt")
            if not _api.os.path.isfile(fail_marker):
                continue
            had_failure = True
            try:
                with open(fail_marker, "r", encoding="utf-8", errors="replace") as f:
                    msg = f.read().strip()
            except Exception:
                msg = ""
            try:
                _api.os.remove(fail_marker)
            except Exception:
                pass
            if msg:
                self.log(f"Предыдущее обновление не удалось: {msg}")
                try:
                    from msgbox import msgbox_warning
                    msgbox_warning(
                        self,
                        "Ошибка обновления",
                        "Не удалось установить обновление — выполнен откат к "
                        "предыдущей версии.\n\n" + msg,
                    )
                except Exception:
                    pass

        def _cleanup_post_update():
            if not had_failure and not getattr(self, "_updating", False):
                # Удаляем резервную копию прошлой версии после первого успешного старта.
                if getattr(_api.sys, "frozen", False):
                    app_dir = _api.os.path.dirname(_api.os.path.abspath(_api.sys.executable))
                    backup_dir = _api.os.path.join(app_dir, ".sihyx_update_backup")
                    if _api.os.path.isdir(backup_dir):
                        _api.shutil.rmtree(backup_dir, ignore_errors=True)
                # Удаляем тяжёлый мусор обновления из staging-папок (data/tmp/update
                # и прежнего %TEMP%\sihyx_update), чтобы не держать неподписанные копии exe/DLL.
                for upd_dir in staging_dirs:
                    if not _api.os.path.isdir(upd_dir):
                        continue
                    for name in (
                        "update.zip", "extracted", "update_job.json",
                        "updater.xml", "relaunch.xml", "updater.lock",
                        "apply_update.ps1", "run_updater.js", "run_updater.cmd",
                        "register.cmd", "register_console.cmd",
                    ):
                        p = _api.os.path.join(upd_dir, name)
                        try:
                            if _api.os.path.isdir(p):
                                _api.shutil.rmtree(p, ignore_errors=True)
                            elif _api.os.path.exists(p):
                                _api.os.remove(p)
                        except Exception:
                            pass
                    # Если это старый %TEMP%\sihyx_update и он опустел — убираем саму папку.
                    try:
                        if (upd_dir == _app_paths.legacy_update_staging_dir()
                                and upd_dir != self._update_staging_dir()
                                and not _api.os.listdir(upd_dir)):
                            _api.os.rmdir(upd_dir)
                    except OSError:
                        pass
            if _api.IS_WIN:
                try:
                    flags = getattr(_api.subprocess, "CREATE_NO_WINDOW", 0)
                    for tn in ("SIHYX_SelfUpdate_Launch", "SIHYX_SelfUpdate"):
                        _api.subprocess.run(
                            ["schtasks", "/Delete", "/TN", tn, "/F"],
                            creationflags=flags,
                            stdout=_api.subprocess.DEVNULL,
                            stderr=_api.subprocess.DEVNULL,
                            timeout=10,
                        )
                except Exception:
                    pass

        _api.threading.Thread(
            target=_cleanup_post_update, name="sihyx-update-cleanup", daemon=True
        ).start()

    def _apply_update(self, src_root: str):
        """Проверяет активные задачи, готовит update_job.json и в фоновом
        потоке запускает нативный апдейтер (`SI-HYX.exe --apply-update`)
        вне job-объекта программы через Планировщик задач (UTF-16 XML) с
        фолбэком на прямой detached-запуск."""
        try:
            # Перед закрытием программы спрашиваем, если идут активные задачи.
            active = self._active_task_labels()
            if active:
                choice = _api.msgbox_actions(
                    self,
                    "Активные задачи",
                    f"Обновление готово к установке, но сейчас выполняются задачи: "
                    f"{', '.join(active)}.\n\n"
                    "Прервать их и установить обновление сейчас?",
                    ["Установить сейчас", "Отложить"],
                )
                if choice != "Установить сейчас":
                    self._updating = False
                    self._ready_update_src = src_root
                    self.log("Установка обновления отложена из-за активных задач. "
                             "Нажмите «Обновить» на плашке, когда задачи завершатся.")
                    try:
                        self.update_banner_lbl.setText(
                            "Обновление скачано и готово к установке. Нажмите «Обновить», "
                            "когда активные задачи завершатся."
                        )
                        self.update_banner.setVisible(True)
                    except Exception:
                        pass
                    return

            import app_paths as _app_paths
            app_dir = _api.os.path.dirname(_api.os.path.abspath(_api.sys.executable))
            exe_path = _api.os.path.abspath(_api.sys.executable)
            upd_dir = self._update_staging_dir()
            _api.os.makedirs(upd_dir, exist_ok=True)
            log_path = _api.os.path.join(upd_dir, "update_log.txt")
            lock_path = _api.os.path.join(upd_dir, "updater.lock")
            fail_marker = _api.os.path.join(upd_dir, "update_failed.txt")
            launch_xml = _api.os.path.join(upd_dir, "relaunch.xml")
            updater_xml = _api.os.path.join(upd_dir, "updater.xml")
            job_path = _api.os.path.join(upd_dir, "update_job.json")
            backup_dir = _api.os.path.join(app_dir, ".sihyx_update_backup")
            for _p in (log_path, lock_path, fail_marker, launch_xml, updater_xml):
                try:
                    if _api.os.path.exists(_p):
                        _api.os.remove(_p)
                except Exception:
                    pass

            task_name = "SIHYX_SelfUpdate"
            launch_task = task_name + "_Launch"
            leaf = _api.os.path.basename(exe_path)
            mode = getattr(self, "_pending_update_mode", "full") or "full"
            skip_schtasks = bool(_app_paths.is_strict_tmp())
            runner_exe = exe_path if mode == "bin_only" else _api.os.path.join(src_root, leaf)
            if not _api.os.path.isfile(runner_exe):
                self._updating = False
                self.log(
                    f"Не удалось запустить апдейтер: отсутствует {runner_exe}. "
                    f"Скопируйте файлы вручную из папки: {src_root}"
                )
                return

            job = {
                "app_pid": int(_api.os.getpid()),
                "src_root": src_root,
                "dst_dir": app_dir,
                "app_exe": exe_path,
                "backup_dir": backup_dir,
                "log_path": log_path,
                "lock_path": lock_path,
                "fail_marker": fail_marker,
                "task_name": task_name,
                "launch_task": launch_task,
                "launch_xml": launch_xml,
                "mode": mode,
                "skip_schtasks": skip_schtasks,
            }
            with open(job_path, "w", encoding="utf-8") as f:
                _api.json.dump(job, f, ensure_ascii=False, indent=2)

            self.log("Запускаю апдейтер…")

            def _spawn_thread():
                ok = self._spawn_updater(
                    task_name, updater_xml, runner_exe, job_path, log_path,
                    skip_schtasks=skip_schtasks,
                )
                try:
                    self.update_spawn_done_sig.emit(bool(ok), log_path, src_root)
                except Exception:
                    pass

            _api.threading.Thread(
                target=_spawn_thread, name="sihyx-updater-spawn", daemon=True
            ).start()
        except Exception as e:
            self._updating = False
            self.log(f"Ошибка применения обновления: {e}")

    def _on_updater_spawned(self, ok: bool, log_path: str, src_root: str):
        """GUI-поток: завершает программу ТОЛЬКО если апдейтер подтвердил старт."""
        if not ok:
            self._updating = False
            msg = (
                "Не удалось подтвердить запуск апдейтера — программа НЕ закрыта.\n\n"
                f"Вы можете скопировать файлы обновления вручную из папки:\n{src_root}\n\n"
                f"Если проблема повторяется, добавьте папку программы и {self._update_staging_dir()} "
                "в исключения антивируса."
            )
            self.log(msg.replace("\n\n", " ").replace("\n", " "))
            try:
                from msgbox import msgbox_warning
                msgbox_warning(self, "Не удалось запустить апдейтер", msg)
            except Exception:
                pass
            return

        self.log(f"Обновление готово. Перезапуск… (лог: {log_path})")
        try:
            self._shutdown_components()
        except Exception:
            pass
        _api.QTimer.singleShot(500, lambda: _api.os._exit(0))

    def _spawn_updater(self, task_name, updater_xml, runner_exe, job_path, log_path,
                       skip_schtasks: bool = False):
        """Запускает оконный нативный апдейтер (`runner_exe --apply-update job_path`)
        ВНЕ job-объекта программы (вызывается из фонового потока).
        В обычном режиме: сначала Планировщик задач (UTF-16 XML), при неудаче — detached Popen.
        В строгом режиме (``skip_schtasks=True``): сначала прямой detached Popen (без следа
        в Планировщике), и только при неудаче — резервный Планировщик задач.
        Возвращает True ТОЛЬКО если апдейтер реально создал log_path."""
        from si_hyx_parts.main.self_updater import register_and_run_task

        def updater_started(wait_s: float) -> bool:
            deadline = _api.time.monotonic() + wait_s
            while _api.time.monotonic() < deadline:
                if _api.os.path.exists(log_path):
                    return True
                _api.time.sleep(0.15)
            return _api.os.path.exists(log_path)

        def _try_schtasks() -> bool:
            if not _api.IS_WIN:
                return False
            try:
                args_str = f'--apply-update "{job_path}"'
                work_dir = _api.os.path.dirname(runner_exe)
                if register_and_run_task(
                    task_name, updater_xml, runner_exe,
                    arguments=args_str, working_dir=work_dir,
                ):
                    if updater_started(6.0):
                        self.log_signal.emit(
                            "Апдейтер запущен через Планировщик задач (вне job-объекта)."
                        )
                        return True
                    self.log_signal.emit(
                        "Апдейтер через Планировщик не создал лог за 6 с."
                    )
                else:
                    self.log_signal.emit(
                        "Планировщик: задача не зарегистрирована."
                    )
            except Exception as e:
                self.log_signal.emit(f"Планировщик задач недоступен ({e}).")
            return False

        def _try_popen() -> bool:
            try:
                DETACHED = getattr(_api.subprocess, "DETACHED_PROCESS", 0)
                NEWGRP = getattr(_api.subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                BREAKAWAY = getattr(_api.subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
                args = [runner_exe, "--apply-update", job_path]
                work_dir = _api.os.path.dirname(runner_exe)
                try:
                    _api.subprocess.Popen(
                        args, cwd=work_dir,
                        creationflags=DETACHED | NEWGRP | BREAKAWAY, close_fds=True,
                    )
                except OSError:
                    _api.subprocess.Popen(
                        args, cwd=work_dir,
                        creationflags=DETACHED | NEWGRP, close_fds=True,
                    )
                if updater_started(6.0):
                    self.log_signal.emit("Апдейтер запущен напрямую (detached).")
                    return True
                self.log_signal.emit(
                    "Прямой запуск апдейтера не подтвердился (лог не появился за 6 с)."
                )
            except Exception as e:
                self.log_signal.emit(f"Не удалось запустить апдейтер напрямую: {e}")
            return False

        if skip_schtasks:
            if _try_popen():
                return True
            self.log_signal.emit("Прямой запуск не сработал — пробую резервный Планировщик задач.")
            return _try_schtasks()

        if _try_schtasks():
            return True
        self.log_signal.emit("Пробую прямой запуск апдейтера.")
        return _try_popen()

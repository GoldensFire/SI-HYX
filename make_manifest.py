"""Генератор bin/.binver и manifest.json для дельта-обновлений с проверкой
целостности.

Две команды (вызываются из build.bat):

  1) python make_manifest.py binver "dist\\SI-HYX vX.Y.Z"
     • считает SHA256 по всем внешним ассетам <app>/bin + <app>/models
       (детерминированно: файлы в отсортированном порядке, в хеш идут
       '<папка>/<относит.путь>' + содержимое);
     • пишет этот хеш в <app>/bin/.binver — программа читает его, чтобы понять,
       какой набор внешних ассетов у неё сейчас стоит.
     Делается ДО упаковки full-архива (и ПОСЛЕ копирования bin+models), чтобы
     .binver попал внутрь него.

  2) python make_manifest.py manifest "dist\\SI-HYX vX.Y.Z" "dist" ^
            "dist\\...-update.zip" "dist\\...-full.zip"
     • пишет <dist>/manifest.json:
         {"version", "bin_sha", "update_sha", "full_sha", "silent"}
       где update_sha/full_sha — SHA256 готовых архивов. Апдейтер качает
       manifest первым, выбирает архив и СВЕРЯЕТ его хеш после загрузки —
       битый или подменённый zip не распаковывается. silent берётся из
       config.SILENT_UPDATE — «необязательное» обновление: релиз обычный
       (не draft/pre-release, новые скачивания получают его), но тихая
       (авто) проверка при запуске программы не показывает плашку — см.
       _check_updates в main.py.
     Делается ПОСЛЕ упаковки обоих архивов.

Файл .binver в хеш НЕ включается (иначе хеш зависел бы сам от себя).
"""
import hashlib
import json
import os
import sys

BINVER_NAME = ".binver"


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


# Внешние ассеты приложения, по которым считается хеш «версии бинарников»:
#   • bin\    — ffmpeg/yt-dlp и пр.;
#   • models\ — lama_fp32.onnx / model_uint8.onnx (подвкладки «Фото»). Тоже внешний
#               ассет рядом с .exe (НЕ внутри сборки) — чтобы не попадать в дельта-
#               апдейт. Включаем в хеш: если модель сменилась, апдейтер выберет
#               полный архив (а не код-онли) — пользователь получит новую модель.
# Папки нет → она пропускается (хеш считается по тому, что есть).
ASSET_DIRS = ("bin", "models")


def compute_bin_sha(app_dir: str) -> str:
    """SHA256 по всем внешним ассетам (ASSET_DIRS) приложения. Детерминированно:
    в хеш идут '<папка>/<относит.путь>' + содержимое в отсортированном порядке.
    .binver исключается (иначе хеш зависел бы сам от себя)."""
    h = hashlib.sha256()
    entries = []
    for sub in ASSET_DIRS:
        root_dir = os.path.join(app_dir, sub)
        if not os.path.isdir(root_dir):
            continue
        for root, _dirs, files in os.walk(root_dir):
            for name in files:
                if name == BINVER_NAME:
                    continue
                path = os.path.join(root, name)
                rel = (sub + "/" + os.path.relpath(path, root_dir)).replace("\\", "/")
                entries.append((rel, path))
    for rel, path in sorted(entries):
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
    return h.hexdigest()


def cmd_binver(app_dir: str):
    bin_dir = os.path.join(app_dir, "bin")
    if not os.path.isdir(bin_dir):
        print(f"[ERROR] bin not found: {bin_dir}")
        sys.exit(1)
    # Хеш по bin + models; пишем его в bin/.binver (его читает сама программа).
    sha = compute_bin_sha(app_dir)
    with open(os.path.join(bin_dir, BINVER_NAME), "w", encoding="ascii") as f:
        f.write(sha)
    print(f"bin_sha = {sha}")
    print(f"wrote   {os.path.join(bin_dir, BINVER_NAME)}")


def _reused_binver(app_dir: str):
    """Готовый bin_sha из <app>/bin/.binver, если он есть и валиден.

    build.bat вызывает `binver` перед `manifest`, поэтому в конвейере хеш уже
    посчитан по всем файлам bin+models. Повторно читать полтора гигабайта
    незачем. Для ручного запуска без этого флага cmd_manifest, как и раньше,
    пересчитывает хеш сам.
    """
    path = os.path.join(app_dir, "bin", BINVER_NAME)
    try:
        with open(path, encoding="ascii") as f:
            value = f.read().strip()
    except OSError:
        return ""
    return value if len(value) == 64 and all(c in "0123456789abcdef" for c in value) else ""


def manifest_signing_payload(manifest: dict) -> bytes:
    """Канонический JSON манифеста без поля signature — то, что подписывается Ed25519."""
    payload = {k: v for k, v in manifest.items() if k != "signature"}
    return json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def _load_ed25519_private_key(key_source: str):
    """Загружает приватный ключ Ed25519 из файла PEM или 64-hex строки."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization
    src = (key_source or "").strip()
    if os.path.isfile(src):
        with open(src, "rb") as f:
            raw = f.read()
        if b"-----BEGIN" in raw:
            return serialization.load_pem_private_key(raw, password=None)
        src = raw.decode("ascii").strip()
    return Ed25519PrivateKey.from_private_bytes(bytes.fromhex(src))


def sign_manifest(manifest: dict, key_source: str) -> str:
    """Подписывает manifest (без поля signature) ключом Ed25519; возвращает hex-подпись."""
    priv = _load_ed25519_private_key(key_source)
    return priv.sign(manifest_signing_payload(manifest)).hex()


def verify_manifest_signature(manifest: dict, public_key_hex: str) -> bool:
    """Проверяет Ed25519-подпись manifest['signature'] по публичному ключу (64 hex)."""
    sig_hex = str(manifest.get("signature", "") or "").strip()
    if not sig_hex or not public_key_hex:
        return False
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        pub = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex.strip()))
        pub.verify(bytes.fromhex(sig_hex), manifest_signing_payload(manifest))
        return True
    except Exception:
        return False


def cmd_keygen(out_path: str):
    """Генерирует пару ключей Ed25519: приватный PEM в out_path, публичный hex в stdout."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization
    priv = Ed25519PrivateKey.generate()
    pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    with open(out_path, "wb") as f:
        f.write(pem)
    pub_hex = priv.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    ).hex()
    print(f"wrote private key: {out_path}")
    print(f"UPDATE_MANIFEST_PUBLIC_KEY = \"{pub_hex}\"")


def cmd_manifest(app_dir: str, dist_dir: str, update_zip: str, full_zip: str,
                 reuse_binver: bool = False, bin_zip: str = ""):
    # APP_VERSION берём из config.py (скрипт лежит рядом с ним)
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import config

    bin_dir = os.path.join(app_dir, "bin")
    if not os.path.isdir(bin_dir):
        print(f"[ERROR] bin not found: {bin_dir}")
        sys.exit(1)
    for z in (update_zip, full_zip):
        if not os.path.isfile(z):
            print(f"[ERROR] archive not found: {z}")
            sys.exit(1)

    bin_sha = _reused_binver(app_dir) if reuse_binver else ""
    if bin_sha:
        print(f"bin_sha = {bin_sha} (reused from bin/.binver)")
    else:
        bin_sha = compute_bin_sha(app_dir)

    manifest = {
        "version": config.APP_VERSION,
        "bin_sha": bin_sha,
        "update_sha": _sha256_file(update_zip),
        "full_sha": _sha256_file(full_zip),
        "silent": bool(getattr(config, "SILENT_UPDATE", False)),
    }
    if bin_zip:
        if not os.path.isfile(bin_zip):
            print(f"[ERROR] bin archive not found: {bin_zip}")
            sys.exit(1)
        manifest["bin_zip_sha"] = _sha256_file(bin_zip)
    signing_key = os.environ.get("SIHYX_MANIFEST_SIGNING_KEY", "").strip()
    if signing_key:
        manifest["signature"] = sign_manifest(manifest, signing_key)
    out = os.path.join(dist_dir, "manifest.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)

    print(f"wrote   {out}")
    for k, v in manifest.items():
        print(f"  {k} = {v}")


def main():
    args = sys.argv[1:]
    if len(args) >= 2 and args[0] == "binver":
        cmd_binver(args[1])
        return
    if len(args) >= 2 and args[0] == "keygen":
        cmd_keygen(args[1])
        return
    if len(args) >= 5 and args[0] == "manifest":
        extra = args[5:]
        reuse_binver = False
        bin_zip = ""
        i = 0
        while i < len(extra):
            if extra[i] == "reuse-binver":
                reuse_binver = True
                i += 1
            elif extra[i] == "--bin-zip" and i + 1 < len(extra):
                bin_zip = extra[i + 1]
                i += 2
            else:
                i += 1
        cmd_manifest(args[1], args[2], args[3], args[4],
                     reuse_binver=reuse_binver, bin_zip=bin_zip)
        return
    print("usage:")
    print("  make_manifest.py binver   <app_dir>")
    print("  make_manifest.py keygen   <private_key.pem>")
    print("  make_manifest.py manifest <app_dir> <dist_dir> <update_zip> <full_zip> [reuse-binver] [--bin-zip <bin_zip>]")
    sys.exit(2)


if __name__ == "__main__":
    main()

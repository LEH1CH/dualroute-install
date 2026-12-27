"""Проверить файлы релиза перед переводом в стабильный канал (OpenSSL 3 или совместимый)."""

import base64
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SUMS = "SHA256SUMS.txt"
SIGNATURE = f"{SUMS}.sig"
KEYS = Path(__file__).resolve().parents[2] / "net" / "dualroute" / "files" / "keys"
ED25519_SPKI = bytes.fromhex("302a300506032b6570032100")


def usign_payload(path, size):
    lines = path.read_text(encoding="utf-8").splitlines()
    if len(lines) < 2:
        raise ValueError(f"{path.name}: файл usign повреждён")
    raw = base64.b64decode(lines[1], validate=True)
    if len(raw) != size or raw[:2] != b"Ed":
        raise ValueError(f"{path.name}: ожидался формат usign Ed25519")
    return raw


def verify_with_dll(library, public, signature, message):
    # В переносимом Python для Windows уже есть OpenSSL 3, без отдельной программы openssl.exe.
    from ctypes import CDLL, c_char_p, c_int, c_size_t, c_void_p

    crypto = CDLL(str(library))
    crypto.EVP_PKEY_new_raw_public_key_ex.argtypes = (c_void_p, c_char_p, c_char_p, c_char_p, c_size_t)
    crypto.EVP_PKEY_new_raw_public_key_ex.restype = c_void_p
    crypto.EVP_MD_CTX_new.argtypes = ()
    crypto.EVP_MD_CTX_new.restype = c_void_p
    crypto.EVP_DigestVerifyInit.argtypes = (c_void_p, c_void_p, c_void_p, c_void_p, c_void_p)
    crypto.EVP_DigestVerifyInit.restype = c_int
    crypto.EVP_DigestVerify.argtypes = (c_void_p, c_char_p, c_size_t, c_char_p, c_size_t)
    crypto.EVP_DigestVerify.restype = c_int
    crypto.EVP_PKEY_free.argtypes = (c_void_p,)
    crypto.EVP_PKEY_free.restype = None
    crypto.EVP_MD_CTX_free.argtypes = (c_void_p,)
    crypto.EVP_MD_CTX_free.restype = None

    key = crypto.EVP_PKEY_new_raw_public_key_ex(None, b"ED25519", None, public, len(public))
    context = crypto.EVP_MD_CTX_new()
    try:
        if not key or not context or crypto.EVP_DigestVerifyInit(context, None, None, None, key) != 1:
            raise ValueError("OpenSSL не смог подготовить проверку подписи Ed25519")
        return crypto.EVP_DigestVerify(context, signature, len(signature), message, len(message)) == 1
    finally:
        crypto.EVP_MD_CTX_free(context)
        crypto.EVP_PKEY_free(key)


def verify_signature(directory):
    raw = usign_payload(directory / SIGNATURE, 74)
    fingerprint = raw[2:10]
    public = usign_payload(KEYS / fingerprint.hex(), 42)
    if public[2:10] != fingerprint:
        raise ValueError("отпечаток открытого ключа не совпадает")

    if sys.platform == "win32":
        for name in ("libcrypto-3.dll", "libcrypto-3-arm64.dll"):
            library = Path(sys.executable).with_name(name)
            if library.is_file():
                if not verify_with_dll(library, public[10:], raw[10:], (directory / SUMS).read_bytes()):
                    raise ValueError(f"{directory.name}: OpenSSL не подтвердил подпись {SUMS}")
                return

    with tempfile.TemporaryDirectory() as tmp:
        key_path, signature_path = Path(tmp) / "key.der", Path(tmp) / "sig.bin"
        key_path.write_bytes(ED25519_SPKI + public[10:])
        signature_path.write_bytes(raw[10:])
        openssl = shutil.which("openssl")
        if not openssl and sys.platform == "win32":
            openssl = "C:/Program Files/Git/usr/bin/openssl.exe"
        result = subprocess.run(
            [openssl or "openssl", "pkeyutl", "-verify", "-pubin", "-inkey", key_path, "-keyform", "DER",
             "-rawin", "-in", directory / SUMS, "-sigfile", signature_path],
            capture_output=True,
        )
    if result.returncode:
        raise ValueError(f"{directory.name}: OpenSSL не подтвердил подпись {SUMS}")


def file_hashes(directory):
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in directory.iterdir() if path.is_file()}


def verify(version, source, packages):
    hashes = file_hashes(source)
    other = file_hashes(packages)
    differences = sorted(name for name in hashes.keys() | other.keys() if hashes.get(name) != other.get(name))
    if differences:
        raise ValueError(f"файлы в двух репозиториях различаются: {', '.join(differences)}")
    verify_assets(source, version)


def verify_assets(source, version=None):
    hashes = file_hashes(source)
    verify_signature(source)

    expected = {}
    for line in (source / SUMS).read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"([a-f0-9]{64})  ([\w.-]+)", line, re.ASCII)
        if not match or match[2] in expected:
            raise ValueError(f"некорректная строка в {SUMS}")
        expected[match[2]] = match[1]
    for name in (SUMS, SIGNATURE):
        del hashes[name]
    if expected != hashes:
        raise ValueError(f"файлы релиза не совпадают с подписанным {SUMS}")

    manifest = json.loads((source / "release.json").read_bytes())
    if not manifest.get("version") or (version and manifest["version"] != version):
        raise ValueError(f"release.json: ожидалась версия {version}")
    if "update.uc" not in hashes or any(p["file"] not in hashes for p in manifest["packages"]):
        raise ValueError("в релизе отсутствует программа обновления или пакет из release.json")
    if not {"dualroute", "luci-app-dualroute"} <= {p["name"] for p in manifest["packages"]}:
        raise ValueError("в release.json отсутствуют основные пакеты")


if __name__ == "__main__":
    try:
        verify(sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3]))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        sys.exit(f"ОШИБКА: {exc}")
    print(f"v{sys.argv[1]}: подпись, контрольные суммы и файлы в обоих репозиториях совпадают")

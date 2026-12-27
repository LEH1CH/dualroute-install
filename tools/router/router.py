"""Обновление OpenWrt до 25.12 с сохранением настроек и установка dualroute — с компьютера, по шагам.

    python tools/router/router.py install   — роутер уже на OpenWrt 25.12: поставить dualroute одной командой
    python tools/router/router.py prepare   — пока есть интернет: комплект для этого роутера
    python tools/router/router.py upgrade   — интернет не нужен: прошивка и установка dualroute
    python tools/router/router.py setup     — установка из публичного установщика с токеном пакетов
    python tools/router/router.py status    — что с dualroute на роутере

Общие параметры: --router 192.168.1.1 (адрес роутера; install без него спросит), --kit DIR (папка комплекта, по
умолчанию ~/dualroute-router-kit). Подробно — docs/install.md.

install: узнаёт у роутера версию OpenWrt и архитектуру пакетов (/etc/apk/arch); скачивает пакеты dualroute под неё
из релиза на GitHub (нужен gh с входом); останавливает podkop, если он есть (до перезагрузки); ставит пакеты
(apk add, недостающие зависимости — из репозитория OpenWrt, нужен интернет на роутере). Настройки podkop не
переносит — это кнопка «Перенести» на странице «Обзор». Параметры: --release, --xray — как у prepare.

prepare: читает с роутера модель, версию OpenWrt и пакеты, поставленные вручную, делает резервную копию настроек;
заказывает у сервера сборки OpenWrt (sysupgrade.openwrt.org — то же, что firmware-selector) прошивку 25.12 со всем,
что нужно dualroute (sing-box, модули ядра, curl, openvpn, LuCI) и с вашими пакетами, которые есть в 25.12;
скачивает пакеты dualroute из релиза на GitHub (нужен gh с входом) и прошивку текущей версии — для отката.
Параметры: --version 25.12.6 (по умолчанию — последняя 25.12), --xray (добавить Xray — около 30 МБ),
--release vX.Y.Z (по умолчанию — последний релиз dualroute).

upgrade: свежая резервная копия; комплект — на роутер; проверка прошивки (sysupgrade -T); прошивка с сохранением
настроек; после загрузки роутер сам ставит dualroute и переносит настройки podkop (--no-migrate — не переносить).
Если роутер уже на 25.12 — без прошивки, только установка.

В резервной копии — все настройки роутера, включая пароли и ключи VPN: храните папку комплекта у себя.
"""

import argparse
import datetime
import getpass
import hashlib
import io
import json
import re
import runpy
import shutil
import socket
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
import warnings
from pathlib import Path

REPO = "LEH1CH/dualroute-openwrt"
PACKAGE_API = "https://api.github.com/repos/LEH1CH/dualroute-packages"
SETUP_OPENWRT = "25.12.6"
RELEASE_ASSET = re.compile(r"(?:SHA256SUMS\.txt(?:\.sig)?|release\.json|update\.uc|"
                           r"(?:dualroute|luci-app-dualroute)-[\w.-]+\.apk)", re.ASCII)
# Токен «только чтение» закрытого репозитория пакетов LEH1CH/dualroute-packages (fine-grained, Contents: Read):
# установка кладёт его на роутер — обновления идут без своего токена GitHub. Хранится только на этом ПК
ACCESS_TOKEN = Path.home() / ".dualroute" / "packages.token"
DOWNLOADS = "https://downloads.openwrt.org"
ASU = "https://sysupgrade.openwrt.org"
HERE = Path(__file__).resolve().parent

# Зависимости пакетов dualroute (net/*/Makefile DEPENDS) — в прошивку, чтобы после неё ничего не скачивать
DEPS = ["luci", "sing-box", "ucode", "ucode-mod-uci", "ucode-mod-fs", "ucode-mod-ubus", "rpcd-mod-ucode",
        "kmod-nft-tproxy", "kmod-nft-socket", "ucode-mod-socket", "ucode-mod-uloop", "curl", "kmod-nft-queue",
        "qrencode", "kmod-tun", "openvpn-mbedtls"]
# Пакеты dualroute из релиза; движки обхода — под архитектуру роутера
OURS = ["dualroute", "luci-app-dualroute", "dualroute-zapret1", "dualroute-zapret2", "dualroute-corp"]
# podkop и всё его — после переноса не нужно; opkg и его LuCI в 25.12 заменены apk
DROP = re.compile(r"^(podkop|luci-app-podkop|luci-i18n-podkop-.*|opkg|libopkg.*|luci-app-opkg|luci-i18n-opkg-.*)$")
FEEDS = ["base", "packages", "luci", "routing", "telephony", "video"]
# Взаимозаменяемые пакеты: стоит свой вариант (dnsmasq-full, wpad-mbedtls…) — стандартный из прошивки убрать
FAMILIES = ("dnsmasq", "wpad", "odhcpd")

# Что собрать с роутера: модель и версия, пакеты (вручную поставленные), место, что сохранится при прошивке,
# свои файлы, резервная копия настроек. Всё — одним tar в stdout: один вход по ssh (пароль — один раз).
INFO_SH = r"""
d=/tmp/drk-info; rm -rf $d; mkdir -p $d || exit 1
ubus call system board > $d/board.json
if [ -f /usr/lib/opkg/status ]; then
	awk '/^Package:/ { p = $2 } /^Status:.* user installed/ { print p }' /usr/lib/opkg/status > $d/user.txt
	cat /usr/lib/opkg/info/*.list 2>/dev/null > $d/owned.txt
else
	sed 's/[<>=~].*//' /etc/apk/world > $d/user.txt
	awk -F: '/^F:/ { dir = $2 } /^R:/ { print "/" dir "/" $2 }' /lib/apk/db/installed > $d/owned.txt
fi
df -k /overlay /tmp 2>/dev/null > $d/df.txt
sysupgrade -l > $d/keep.txt 2>/dev/null
[ -d /overlay/upper ] && (cd /overlay/upper && find . -type f | sed 's/^\.//') > $d/overlay.txt
[ -f /etc/config/podkop ] && echo 1 > $d/podkop
[ -f /etc/config/dualroute ] && uci -q show dualroute | grep -c '=profile$' > $d/profiles
sysupgrade -b $d/backup.tar.gz >/dev/null 2>&1 || rm -f $d/backup.tar.gz
tar -C $d -cf - . ; rm -rf $d
"""


def say(*a):
    print(*a, flush=True)


def die(msg):
    say(f"\nОШИБКА: {msg}")
    sys.exit(1)


def ssh_args(args, cmd):
    # Ключ роутера — в своём known_hosts комплекта: старая запись для того же адреса (другая прошивка, другой
    # роутер) в общем known_hosts не помешает
    kh = Path(args.kit) / "known_hosts"
    kh.parent.mkdir(parents=True, exist_ok=True)
    return ["ssh", "-o", "ConnectTimeout=15", "-o", "StrictHostKeyChecking=accept-new", "-o",
            f"UserKnownHostsFile={kh}", *args.ssh_opt, f"root@{args.router}", cmd]


def ssh(args, cmd, data=None, capture=True):
    """Одна команда на роутере. Пароль root (если задан) ssh спросит сам."""
    try:
        r = subprocess.run(ssh_args(args, cmd), input=data, stdout=subprocess.PIPE if capture else None)
    except FileNotFoundError:
        die("нет программы ssh: Параметры Windows → Система → Дополнительные компоненты → «Клиент OpenSSH»")
    return r.returncode, r.stdout


def fetch(url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": "dualroute-router/1"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def fetch_json(url):
    return json.loads(fetch(url))


class HttpsRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise urllib.error.URLError("GitHub перенаправил загрузку на адрес без HTTPS")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download_package_release(directory, token, tag):
    opener = urllib.request.build_opener(HttpsRedirect())

    def get(path, accept):
        req = urllib.request.Request(PACKAGE_API + path, headers={
            "User-Agent": "dualroute-router/1", "Accept": accept, "X-GitHub-Api-Version": "2022-11-28",
        })
        req.add_unredirected_header("Authorization", f"Bearer {token}")
        return opener.open(req, timeout=120)

    if tag and not re.fullmatch(r"v\d+\.\d+\.\d+", tag):
        raise ValueError("ожидалась метка релиза vX.Y.Z")
    path = f"/releases/tags/{tag}" if tag else "/releases/latest"
    with get(path, "application/vnd.github+json") as response:
        release = json.load(response)
    version = release["tag_name"]
    if not re.fullmatch(r"v\d+\.\d+\.\d+", version) or release["draft"] or (not tag and release["prerelease"]):
        raise ValueError("GitHub не вернул готовый релиз DualRoute")
    if tag and version != tag:
        raise ValueError("GitHub вернул другую метку релиза")
    for asset in release["assets"]:
        name, asset_id = asset["name"], asset["id"]
        if not RELEASE_ASSET.fullmatch(name) or type(asset_id) is not int:
            raise ValueError("недопустимое имя или идентификатор файла релиза")
        with get(f"/releases/assets/{asset_id}", "application/octet-stream") as response, \
             (directory / name).open("xb") as output:
            shutil.copyfileobj(response, output)
    return version.removeprefix("v")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url, path, want=None):
    say(f"  скачиваю {path.name}")
    path.write_bytes(fetch(url, timeout=600))
    if want and sha256(path) != want:
        path.unlink()
        die(f"{path.name}: контрольная сумма не сходится — скачайте ещё раз")


def stamp():
    return datetime.datetime.now().strftime("%Y%m%d-%H%M%S")


def router_info(args, kit):
    """Сведения с роутера и резервная копия настроек → kit/backup-*.tar.gz"""
    say(f"Подключаюсь к роутеру {args.router} (если спросит — пароль root)…")
    rc, out = ssh(args, "sh -s", data=INFO_SH.encode())
    if rc != 0 or not out:
        die(f"не подключиться к роутеру {args.router} по ssh (адрес? пароль? кабель/Wi-Fi?)")
    info = {}
    with tarfile.open(fileobj=io.BytesIO(out)) as t:
        for m in t.getmembers():
            if m.isfile():
                info[Path(m.name).name] = t.extractfile(m).read()
    if "board.json" not in info:
        die("роутер не ответил сведениями о себе")
    board = json.loads(info["board.json"])
    if "backup.tar.gz" in info:
        b = kit / f"backup-{stamp()}.tar.gz"
        b.write_bytes(info["backup.tar.gz"])
        say(f"Резервная копия настроек: {b}")
    else:
        die("роутер не сделал резервную копию настроек (sysupgrade -b) — без неё не продолжаю")
    text = lambda k: info.get(k, b"").decode("utf-8", "replace")
    return {
        "board": board["board_name"],
        "model": board.get("model", ""),
        "version": board["release"]["version"],
        "target": board["release"]["target"],
        "user": sorted({x.strip() for x in text("user.txt").split() if x.strip()}),
        "owned": set(text("owned.txt").splitlines()),
        "keep": text("keep.txt").splitlines(),
        "overlay": text("overlay.txt").splitlines(),
        "df": text("df.txt"),
        "podkop": "podkop" in info,
        "profiles": int(text("profiles") or 0),
    }


def series(v):
    return ".".join(v.split(".")[:2])


def lost_files(info):
    """Свои файлы, которые прошивка не сохранит: изменены после установки, не настройки и не из пакетов"""
    keep = set(info["keep"])
    skip = ("/usr/lib/opkg/", "/lib/apk/", "/etc/apk/", "/etc/uci-defaults/", "/etc/rc.d/", "/etc/luci-uploads/",
            "/.extroot", "/etc/board.json", "/etc/opkg/", "/etc/dropbear/",
            "/etc/dualroute/")   # сохраняет пакет (keep.d), до 1.1.5 — строка от kit-flash.sh
    out = []
    for f in info["overlay"]:
        if not f or f in keep or f in info["owned"] or f.startswith(skip) or any(f.startswith(k.rstrip("/") + "/")
                                                                                  for k in keep if k.endswith("/")):
            continue
        out.append(f)
    return out


def find_profile(prof, board):
    for pid, p in prof["profiles"].items():
        if board in p.get("supported_devices", []):
            return pid, p
    if "generic" in prof["profiles"]:   # x86 и подобные: одна прошивка на все
        return "generic", prof["profiles"]["generic"]
    die(f"в OpenWrt {prof['version_number']} нет прошивки для «{board}»")


def sysupgrade_image(p):
    imgs = [i for i in p["images"] if i["type"] in ("sysupgrade", "combined-efi")]
    imgs.sort(key=lambda i: (i["type"] != "sysupgrade", i.get("filesystem") != "squashfs"))
    if not imgs:
        die("у этой модели нет образа sysupgrade")
    return imgs[0]


def available(version, target, arch):
    """Имена пакетов, которые есть в OpenWrt version (все фиды и модули ядра этой платформы)"""
    names = set()
    base = f"{DOWNLOADS}/releases/{version}"
    for feed in FEEDS:
        try:
            names |= set(fetch_json(f"{base}/packages/{arch}/{feed}/index.json")["packages"])
        except (urllib.error.URLError, KeyError, ValueError):
            pass
    try:
        names |= set(fetch_json(f"{base}/targets/{target}/packages/index.json")["packages"])
        html = fetch(f"{base}/targets/{target}/kmods/").decode()
        for d in sorted(set(re.findall(r'href="([^"/?]+)/"', html))):
            names |= set(fetch_json(f"{base}/targets/{target}/kmods/{d}/index.json")["packages"])
    except (urllib.error.URLError, KeyError, ValueError):
        pass
    if not names:
        die("не скачать список пакетов OpenWrt — есть интернет?")
    return names


def map_user_packages(info, version, target, arch, prof):
    """Пакеты, поставленные вручную → имена в новой версии; чего там нет — в список «не перенесётся»"""
    changes = {}
    try:
        ov = fetch_json(f"{ASU}/json/v1/overview.json")
        for c in ov["branches"].get(series(version), {}).get("package_changes", []):
            changes[c["source"]] = c.get("target")
    except (urllib.error.URLError, KeyError, ValueError):
        pass
    names = available(version, target, arch)
    defaults = set(prof.get("default_packages", [])) | set(prof["profiles"].get(info["profile"], {}).get(
        "device_packages", []))
    std = defaults | set(DEPS)
    keep, lost = [], []
    for p in info["user"]:
        if DROP.match(p) or p in std or p.startswith(("lib", "kernel")):
            continue
        q = changes.get(p, p)
        if not q or DROP.match(q):
            continue
        (keep if q in names else lost).append(q if q in names else p)
    family = lambda x: next((f for f in FAMILIES if x == f or x.startswith(f + "-")), None)
    remove = [f"-{d}" for d in sorted(defaults) if family(d) and d not in keep and
              any(family(k) == family(d) for k in keep)]
    return sorted(set(keep)), lost, remove


def asu_build(target, profile, version, packages):
    """Сборка прошивки с пакетами на sysupgrade.openwrt.org. Возвращает ответ сервера или None."""
    body = json.dumps({"target": target, "profile": profile, "version": version, "packages": packages,
                       "client": "dualroute-router/1"}).encode()
    say("Заказываю прошивку на sysupgrade.openwrt.org (обычно 1–5 минут)…")
    req = urllib.request.Request(f"{ASU}/api/v1/build", data=body, method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "dualroute-router/1"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            res = json.loads(r.read())
    except urllib.error.HTTPError as e:
        res = json.loads(e.read() or b"{}")
    except urllib.error.URLError as e:
        say(f"  сервер сборки недоступен: {e}")
        return None
    deadline = time.time() + 900
    while res.get("status") == 202 or res.get("detail") in ("queued", "started"):
        if time.time() > deadline:
            say("  сервер сборки не успел за 15 минут")
            return None
        time.sleep(10)
        try:
            res = fetch_json(f"{ASU}/api/v1/build/{res['request_hash']}")
        except urllib.error.HTTPError as e:
            res = json.loads(e.read() or b"{}")
        except urllib.error.URLError:
            pass
    if res.get("status") != 200 or not res.get("images"):
        say(f"  сборка не удалась: {res.get('detail', '')}")
        err = (res.get("stderr") or "").strip().splitlines()
        for line in err[-8:]:
            say(f"    {line}")
        return None
    return res


def release_packages(args, kit, arch):
    """Пакеты dualroute из релиза GitHub → kit/apk"""
    dl = kit / "release"
    shutil.rmtree(dl, ignore_errors=True)
    dl.mkdir()
    expected_version = args.release.removeprefix("v") if args.release else None
    token = getattr(args, "packages_token", None)
    if token:
        say("Скачиваю релиз DualRoute из репозитория пакетов…")
        try:
            expected_version = download_package_release(dl, token, args.release)
        except urllib.error.HTTPError as exc:
            die(f"GitHub ответил кодом {exc.code}. Проверьте токен доступа к репозиторию пакетов и повторите команду.")
        except (OSError, KeyError, TypeError, ValueError):
            die("не удалось скачать файлы релиза из репозитория пакетов. Проверьте интернет и повторите команду.")
    else:
        say("Скачиваю релиз dualroute с GitHub (gh)…")
        cmd = ["gh", "release", "download", *([args.release] if args.release else []), "-R", REPO, "-p", "*",
               "-D", str(dl)]
        try:
            r = subprocess.run(cmd)
        except FileNotFoundError:
            die("нет программы gh (GitHub CLI): https://cli.github.com, потом gh auth login")
        if r.returncode != 0:
            die("релиз dualroute не скачался (gh auth login? есть интернет?)")
    verify_assets = runpy.run_path(str(HERE.parent / "release" / "verify.py"))["verify_assets"]
    try:
        verify_assets(dl, expected_version)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        die(f"Проверка релиза не прошла (нужен OpenSSL 3): {exc}")
    rel = json.loads((dl / "release.json").read_text(encoding="utf-8"))
    want = OURS + (["dualroute-xray"] if args.xray else [])
    apk = kit / "apk"
    shutil.rmtree(apk, ignore_errors=True)
    apk.mkdir()
    chosen, missing = [], []
    for name in want:
        p = [x for x in rel["packages"] if x["name"] == name and x["arch"] in ("all", arch)]
        if not p:
            missing.append(name)
            continue
        shutil.copyfile(dl / p[0]["file"], apk / p[0]["file"])
        chosen.append(p[0]["file"])
    for name in missing:
        if name.startswith("dualroute-zapret"):
            say(f"  {name}: в релизе нет сборки под {arch} — обход DPI ставить нечего")
        else:
            die(f"в релизе {rel['version']} нет пакета {name}")
    return rel["version"], chosen


def cmd_prepare(args, info=None):
    kit = Path(args.kit)
    kit.mkdir(parents=True, exist_ok=True)
    if info is None:
        info = router_info(args, kit)
    cur = info["version"]
    say(f"Роутер: {info['model']} ({info['board']}), OpenWrt {cur}, {info['target']}")
    if series(cur) < "24.10":
        die(f"с OpenWrt {cur} на 25.12 напрямую нельзя: сначала обновите до 24.10")

    version = args.version or fetch_json(f"{DOWNLOADS}/.versions.json")["stable_version"]
    if series(version) < "25.12":
        die(f"dualroute нужна OpenWrt 25.12 или новее, а не {version}")
    flash = series(cur) < series(version) or args.force_flash
    target = info["target"]
    prof = fetch_json(f"{DOWNLOADS}/releases/{version}/targets/{target}/profiles.json")
    arch = prof["arch_packages"]
    profile, p = find_profile(prof, info["board"])
    info["profile"] = profile

    conf = {"BOARD": info["board"], "MIGRATE": "1"}
    meta = {"created": stamp(), "router": args.router, "board": info["board"], "model": info["model"],
            "from_version": cur, "version": version, "target": target, "profile": profile, "arch": arch,
            "flash": flash, "podkop": info["podkop"]}

    keep, lost, reinstall = [], [], []
    if flash:
        keep, lost, remove = map_user_packages(info, version, target, arch, prof)
        base = DEPS + (["xray-core"] if args.xray else [])
        fw_dir = kit / "firmware"
        shutil.rmtree(fw_dir, ignore_errors=True)
        fw_dir.mkdir()
        res = None if args.no_asu else asu_build(target, profile, version, base + keep + remove)
        if not res and keep and not args.no_asu:
            say("Повторяю без ваших пакетов — их роутер поставит сам после прошивки (нужен будет интернет на роутере)")
            res = asu_build(target, profile, version, base)
            reinstall = keep
        if res:
            img = sysupgrade_image(res)
            download(f"{ASU}/store/{res['bin_dir']}/{img['name']}", fw_dir / img["name"], img["sha256"])
            meta["deps_in_image"] = True
        else:
            say("Беру обычную прошивку: после неё роутер скачает зависимости dualroute и ваши пакеты сам — нужен "
                "будет интернет на роутере")
            img = sysupgrade_image(p)
            download(f"{DOWNLOADS}/releases/{version}/targets/{target}/{img['name']}", fw_dir / img["name"],
                     img["sha256"])
            meta["deps_in_image"] = False
            reinstall = keep + (["xray-core"] if args.xray else [])
        if reinstall:
            conf["REINSTALL"] = " ".join(reinstall)
        meta["firmware"] = img["name"]
        meta["sha256"] = img["sha256"]
        # Откат: прошивка, что стоит сейчас (без своих пакетов) + резервная копия настроек
        try:
            old = fetch_json(f"{DOWNLOADS}/releases/{cur}/targets/{target}/profiles.json")
            _, op = find_profile(old, info["board"])
            oi = sysupgrade_image(op)
            rb = kit / "rollback"
            shutil.rmtree(rb, ignore_errors=True)
            rb.mkdir()
            download(f"{DOWNLOADS}/releases/{cur}/targets/{target}/{oi['name']}", rb / oi["name"], oi["sha256"])
            meta["rollback"] = oi["name"]
        except (urllib.error.URLError, KeyError, ValueError, SystemExit):
            say(f"  прошивку {cur} для отката скачать не вышло — откат только с firmware-selector.openwrt.org")

    rel, apks = release_packages(args, kit, arch)
    meta["dualroute"] = rel
    meta["apks"] = {a: sha256(kit / "apk" / a) for a in apks}
    meta["conf"] = conf
    (kit / "kit.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")

    say("\nКомплект готов: " + str(kit))
    if flash:
        say(f"  прошивка: OpenWrt {version} ({profile})" +
            (" — зависимости dualroute и ваши пакеты уже внутри" if meta["deps_in_image"] else ""))
        if meta.get("rollback"):
            say(f"  для отката: OpenWrt {cur} — rollback/{meta['rollback']}")
    else:
        say(f"  OpenWrt {cur} уже 25.12 — прошивка не меняется, только установка dualroute")
    say(f"  dualroute {rel}: " + ", ".join(apks))
    if keep and not reinstall:
        say("  ваши пакеты, которые будут и после обновления: " + ", ".join(keep))
    if reinstall:
        say("  пакеты, которые роутер скачает сам после прошивки: " + ", ".join(reinstall))
    if lost:
        say("  НЕ ПЕРЕНЕСУТСЯ (нет в OpenWrt " + version + "): " + ", ".join(lost))
    lf = lost_files(info) if flash else []
    if lf:
        say("  свои файлы, которые прошивка НЕ сохранит (нужны — допишите в /etc/sysupgrade.conf на роутере и "
            "повторите prepare):")
        for f in lf[:40]:
            say(f"    {f}")
        if len(lf) > 40:
            say(f"    … и ещё {len(lf) - 40}")
    if info["podkop"]:
        say("  podkop: после обновления его настройки перенесутся в dualroute")
    if not getattr(args, "packages_token", None):
        say("\nДальше: python tools/router/router.py upgrade" + (f" --router {args.router}" if args.router != "192.168.1.1" else ""))


def port_open(host, port=22, timeout=2):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def kit_tar(kit, meta, with_firmware, migrate):
    buf = io.BytesIO()
    conf = dict(meta["conf"], MIGRATE="1" if migrate else "0", MODE="flash" if with_firmware else "install")
    if with_firmware:
        conf.update(FIRMWARE=meta["firmware"], SHA256=meta["sha256"])
    text = "".join(f"{k}='{v}'\n" for k, v in conf.items()).encode()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.GNU_FORMAT) as t:
        def add_bytes(name, data, mode=0o644):
            ti = tarfile.TarInfo(name)
            ti.size, ti.mode, ti.mtime = len(data), mode, int(time.time())
            t.addfile(ti, io.BytesIO(data))
        add_bytes("kit.conf", text)
        for s in ("kit-flash.sh", "kit-install.sh"):
            add_bytes(f"router/{s}", (HERE / s).read_bytes().replace(b"\r\n", b"\n"), 0o755)
        for a in meta["apks"]:
            add_bytes(f"apk/{a}", (kit / "apk" / a).read_bytes())
        if with_firmware:
            add_bytes(meta["firmware"], (kit / "firmware" / meta["firmware"]).read_bytes())
    return buf.getvalue()


def load_kit(args):
    kit = Path(args.kit)
    try:
        meta = json.loads((kit / "kit.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        die(f"нет комплекта в {kit} — сначала python tools/router/router.py prepare")
    for a, h in meta["apks"].items():
        if sha256(kit / "apk" / a) != h:
            die(f"{a} в комплекте повреждён — повторите prepare")
    if meta["flash"] and sha256(kit / "firmware" / meta["firmware"]) != meta["sha256"]:
        die("прошивка в комплекте повреждена — повторите prepare")
    return kit, meta


def check_tmp(df, data):
    """Комплект распаковывается в /tmp (память): нужно его место и запас"""
    m = re.search(r"\s(\d+)\s+\d+%\s+/tmp$", df, re.M)
    if m and int(m.group(1)) * 1024 < len(data) + 16 * 2**20:
        die(f"в памяти роутера (/tmp) свободно {int(m.group(1)) // 1024} МБ, а комплекту нужно "
            f"{len(data) // 2**20 + 16} МБ — перезагрузите роутер и повторите")


def wait_done(args, minutes=12):
    """Ждать итога установки на роутере и показать журнал"""
    cmd = (f"n=0; while [ ! -f /etc/dualroute/kit-install.done ] && [ $n -lt {minutes * 6} ]; do sleep 10; "
           "n=$((n+1)); done; cat /etc/dualroute/kit-install.log 2>/dev/null | tail -n 30; "
           "echo; echo \"ИТОГ: $(cat /etc/dualroute/kit-install.done 2>/dev/null || echo 'ещё не закончилась')\"")
    rc, out = ssh(args, cmd)
    text = (out or b"").decode("utf-8", "replace")
    say(text)
    return "ИТОГ: ok" in text


def cmd_upgrade(args):
    kit, meta = load_kit(args)
    say(f"Комплект: OpenWrt {meta['version']} для {meta['model']} ({meta['board']}), dualroute {meta['dualroute']}")
    info = router_info(args, kit)   # свежая резервная копия — на случай изменений после prepare
    if info["board"] != meta["board"]:
        die(f"комплект для «{meta['board']}», а роутер — «{info['board']}»")
    flash = meta["flash"] and info["version"] != meta["version"]
    if meta["flash"] and not flash:
        say(f"Роутер уже на OpenWrt {info['version']} — прошивка не нужна, только установка dualroute")
    migrate = not args.no_migrate
    data = kit_tar(kit, meta, flash, migrate)
    check_tmp(info["df"], data)
    say(f"Отправляю комплект на роутер ({len(data) // 1024} КБ, если спросит — пароль root)…")
    # Вывод роутера — через Python: консоль Windows иначе портит русские буквы
    rc, out = ssh(args, "rm -rf /tmp/drk && mkdir -p /tmp/drk && tar -C /tmp/drk -xf - && "
                        "sh /tmp/drk/router/kit-flash.sh 2>&1", data=data)
    say((out or b"").decode("utf-8", "replace"))
    if rc != 0:
        die("на роутере что-то не так (сообщение выше) — ничего не прошито" if flash else "установка не прошла")
    if not flash:
        say("\nГотово. LuCI: http://" + args.router + " → Службы → dualroute")
        if getattr(args, "packages_token", None):
            put_access_token(args)
        return

    say("\nЖду, пока роутер перезагрузится в новую прошивку (3–5 минут)…")
    t0 = time.time()
    while port_open(args.router) and time.time() - t0 < 240:
        time.sleep(3)
    if port_open(args.router):
        die("роутер не начал прошивку за 4 минуты — посмотрите Система → Системный журнал в LuCI")
    say("  роутер прошивается…")
    while not port_open(args.router):
        if time.time() - t0 > 900:
            say("\nРоутер не отвечает 15 минут. Не выключайте его ещё 10 минут. Потом:\n"
                "  - компьютер — кабелем в порт LAN, открыть http://" + args.router + "\n"
                "  - dualroute ставится сам после загрузки (итог — /etc/dualroute/kit-install.done)\n"
                "  - проверить: python tools/router/router.py status")
            sys.exit(1)
        time.sleep(5)
    say(f"  роутер загрузился ({int(time.time() - t0) // 60} мин). Ставлю dualroute — роутер делает это сам, жду итога "
        "(если спросит — пароль root)…")
    time.sleep(20)
    ok = wait_done(args)
    say("Готово: OpenWrt обновлена, dualroute стоит. LuCI: http://" + args.router + " → Службы → dualroute"
        if ok else "Установка не закончилась или с ошибкой — журнал выше; повтор: python tools/router/router.py status")
    if ok:
        put_access_token(args)
    elif getattr(args, "packages_token", None):
        sys.exit(1)


# Для install: архитектура пакетов, podkop, что уже стоит, место в /tmp; в конце — сведения о роутере (JSON)
INSTALL_INFO_SH = r"""
echo "arch=$(head -n 1 /etc/apk/arch 2>/dev/null)"
[ -x /etc/init.d/podkop ] && echo podkop=1
[ -f /etc/config/podkop ] && echo podkop_conf=1
echo "dualroute=$(apk info -v 2>/dev/null | sed -n 's/^dualroute-\([0-9].*\)-r[0-9]*$/\1/p')"
echo "profiles=$(uci -q show dualroute | grep -c '=profile$')"
df -k /tmp
echo ---
ubus call system board
"""


def cmd_install(args):
    """Роутер уже на 25.12: пакеты из релиза под его архитектуру → apk add, без прошивки"""
    kit = Path(args.kit)
    kit.mkdir(parents=True, exist_ok=True)
    say(f"Подключаюсь к роутеру {args.router} (если спросит — пароль root)…")
    rc, out = ssh(args, "sh -s", data=INSTALL_INFO_SH.encode())
    text, _, board = (out or b"").decode("utf-8", "replace").partition("\n---\n")
    if rc != 0 or not board.strip():
        die(f"не подключиться к роутеру {args.router} по ssh (адрес? пароль? кабель/Wi-Fi?)")
    board = json.loads(board)
    info = dict(re.findall(r"^(\w+)=(.*)$", text, re.M))
    version = board["release"]["version"]
    say(f"Роутер: {board.get('model', '')} ({board['board_name']}), OpenWrt {version}, пакеты {info['arch'] or '?'}")
    if not info["arch"]:
        die(f"на роутере OpenWrt {version} без apk — dualroute нужна 25.12 или новее. Обновить с сохранением "
            "настроек: python tools/router/router.py prepare, потом upgrade (docs/install.md, способ 1)")
    if info["dualroute"]:
        say(f"  dualroute {info['dualroute']} уже стоит — поставлю версию из релиза, настройки останутся")

    rel, apks = release_packages(args, kit, info["arch"])
    meta = {"conf": {"BOARD": board["board_name"]}, "apks": {a: sha256(kit / "apk" / a) for a in apks}}
    data = kit_tar(kit, meta, with_firmware=False, migrate=False)
    check_tmp(text, data)

    # podkop и dualroute вместе не работают (оба перехватывают трафик и DNS); stop возвращает dnsmasq как было.
    # Не disable: до переноса перезагрузка вернёт podkop, перенос («Обзор» → «Перенести») выключит его совсем
    stop = ("[ -x /etc/init.d/podkop ] && /etc/init.d/podkop stop >/dev/null 2>&1 && "
            "echo 'podkop остановлен (до перезагрузки)'; ")
    say(f"Ставлю dualroute {rel} ({len(data) // 1024} КБ, если спросит — пароль root; без зависимостей в прошивке "
        "роутер докачает их из интернета — до нескольких минут)…")
    rc, out = ssh(args, stop + "rm -rf /tmp/drk && mkdir -p /tmp/drk && tar -C /tmp/drk -xf - && "
                        "sh /tmp/drk/router/kit-flash.sh 2>&1; rc=$?; rm -rf /tmp/drk; echo; "
                        "apk info -v 2>/dev/null | grep -E '^(luci-app-)?dualroute'; exit $rc", data=data)
    say((out or b"").decode("utf-8", "replace"))
    if rc != 0:
        die("установка не прошла (подробности выше). Повторить: та же команда; журнал на роутере — "
            "/etc/dualroute/kit-install.log")

    say(f"\nГотово: dualroute {rel} стоит. LuCI: http://{args.router} → Службы → dualroute")
    profiles = int(info.get("profiles") or 0)
    if info.get("podkop_conf") and not profiles:
        say("\npodkop: остановлен до перезагрузки — пока настройки не перенесены, VPN не работает (интернет идёт "
            "напрямую). Перенести профили, сервисы и свои списки: в LuCI откроется мастер первой настройки → «Перенести "
            "из podkop» (podkop выключится совсем, dualroute включится). Не переносить — перезагрузка вернёт podkop.")
    elif not profiles:
        say("\nДальше: в LuCI откроется мастер первой настройки — ссылка подписки или профилей, что пускать через "
            "VPN, проверка.")
    put_access_token(args)


def put_access_token(args):
    """Токен доступа к пакетам → роутер (update.uc pkg-token читает его со стандартного ввода). True — положен."""
    token = getattr(args, "packages_token", None)
    if not token and not ACCESS_TOKEN.is_file():
        say(f"\nТокена доступа к пакетам нет ({ACCESS_TOKEN}) — обновления на роутере попросят свой токен GitHub "
            "на странице «Обновления».")
        return False
    if not token:
        token = ACCESS_TOKEN.read_text(encoding="utf-8").strip()
    rc, out = ssh(args, "ucode /usr/share/dualroute/update.uc pkg-token", data=token.encode())
    text = (out or b"").decode("utf-8", "replace")
    if rc != 0 or '"error"' in text:
        say("\nНе удалось положить токен доступа к пакетам: " + text.strip())
        return False
    say("\nОбновления dualroute настроены: роутер берёт их сам, свой токен GitHub не нужен.")
    return True


def cmd_setup(args):
    kit = Path(args.kit)
    kit.mkdir(parents=True, exist_ok=True)
    info = router_info(args, kit)
    current = info["version"]
    match = re.match(r"^(\d+)\.(\d+)\.", current)
    say(f"Роутер: {info['model']} ({info['board']}), OpenWrt {current}")
    fw_series = tuple(map(int, match.groups())) if match else ()
    if fw_series != (24, 10) and fw_series < (25, 12):
        die(f"обновление поддерживается с OpenWrt 24.10, установка DualRoute — с OpenWrt 25.12. Сейчас {current}.")

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            args.packages_token = getpass.getpass("Токен доступа к пакетам DualRoute (ввод скрыт): ").strip()
    except (getpass.GetPassWarning, EOFError):
        die("для скрытого ввода токена откройте обычное окно PowerShell")
    if not re.fullmatch(r"github_pat_[A-Za-z0-9_]{20,244}", args.packages_token):
        die("нужен токен только для чтения репозитория пакетов, он начинается с github_pat_")

    if fw_series >= (25, 12):
        cmd_install(args)
        return

    args.version = SETUP_OPENWRT
    cmd_prepare(args, info)
    say(f"\nРоутер {info['model']} ({args.router}) будет обновлён с OpenWrt {current} до {SETUP_OPENWRT} "
        "с сохранением настроек. Компьютер должен быть подключён кабелем к LAN роутера.")
    answer = input("Начать прошивку и установку DualRoute? [д/Н] ").strip().lower()
    if answer not in ("д", "да", "y", "yes"):
        say(f"Прошивка отменена. Комплект и резервная копия сохранены в {kit}.")
        return
    cmd_upgrade(args)


def cmd_status(args):
    rc, out = ssh(args, "ubus call system board | jsonfilter -e '@.release.description'; "
                        "apk info -v 2>/dev/null | grep -E '^(luci-app-)?dualroute' ; "
                        "echo \"установка: $(cat /etc/dualroute/kit-install.done 2>/dev/null || echo нет итога)\"; "
                        "tail -n 20 /etc/dualroute/kit-install.log 2>/dev/null; "
                        "echo \"dualroute: $(uci -q get dualroute.main.enabled | sed 's/1/включён/;s/0/выключен/'), "
                        "sing-box: $(pgrep -x sing-box >/dev/null && echo работает || echo не запущен)\"")
    if rc != 0:
        die(f"не подключиться к роутеру {args.router}")
    say(out.decode("utf-8", "replace"))


def main():
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["install", "prepare", "upgrade", "status", "setup"])
    ap.add_argument("--router", help="адрес роутера (по умолчанию 192.168.1.1; install без него спросит)")
    ap.add_argument("--kit", default=str(Path.home() / "dualroute-router-kit"))
    ap.add_argument("--version", help="OpenWrt, например 25.12.6 (по умолчанию — последняя)")
    ap.add_argument("--release", help="релиз dualroute, например v0.11.0 (по умолчанию — последний)")
    ap.add_argument("--xray", action="store_true", help="Xray для ссылок VLESS с XHTTP / VLESS Encryption (~30 МБ)")
    ap.add_argument("--no-migrate", action="store_true", help="не переносить настройки podkop")
    ap.add_argument("--no-asu", action="store_true", help="обычная прошивка без сервера сборки")
    ap.add_argument("--force-flash", action="store_true", help="прошить, даже если версия та же (25.12.x)")
    ap.add_argument("--ssh-opt", action="append", default=[], help="доп. параметр ssh (для проверки на ВМ)")
    args = ap.parse_args()
    if not args.router and args.command in ("install", "setup"):
        try:
            args.router = input("Адрес роутера [192.168.1.1]: ").strip()
        except EOFError:
            pass
    args.router = args.router or "192.168.1.1"
    {"install": cmd_install, "prepare": cmd_prepare, "upgrade": cmd_upgrade,
     "status": cmd_status, "setup": cmd_setup}[args.command](args)


if __name__ == "__main__":
    main()

#!/bin/sh
# dualroute: установка одной командой на роутер с OpenWrt 25.12 (пакеты apk) — в консоли роутера (ssh root@192.168.1.1):
#
#     sh <(wget -O - https://raw.githubusercontent.com/LEH1CH/dualroute-install/main/install.sh)
#
# Пакеты лежат в закрытом репозитории пакетов LEH1CH/dualroute-packages (только файлы релизов), поэтому скрипт спрашивает
# токен доступа: «только чтение» на этот репозиторий (github_pat_…) — его даёт владелец dualroute. Подходит и свой
# токен соавтора репозитория исходников LEH1CH/dualroute-openwrt (Tokens (classic) с правом repo) — тогда пакеты
# берутся оттуда. Токен не печатается и не попадает в список процессов (curl читает заголовок из файла с правами
# 600); после установки он остаётся на роутере — обновления кнопкой на странице «Обновления» работают сразу.
# Без доступа скрипт ничего не скачает. Токен можно передать и так: DUALROUTE_TOKEN=… sh install.sh
#
# Что делает: проверяет OpenWrt и архитектуру пакетов (/etc/apk/arch), ставит curl, скачивает последний релиз
# (release.json, SHA256SUMS.txt) и пакеты под эту архитектуру, сверяет контрольные суммы, останавливает podkop
# (до перезагрузки — перенос его настроек делается в LuCI), ставит пакеты (зависимости — из репозитория OpenWrt).
# Повторный запуск обновляет до последнего релиза, настройки остаются.
#
# Параметры: --corp — ещё корп. VPN (dualroute-corp); --xray — ещё Xray (около 30 МБ на флеше, для ссылок VLESS с
# XHTTP или VLESS Encryption); --no-zapret — без обхода DPI.
#
# Этот файл — копия tools/install/install.sh из LEH1CH/dualroute-openwrt; правится там.

PKG_REPO=LEH1CH/dualroute-packages        # репозиторий пакетов: токен доступа → /etc/dualroute/packages.token
OLD_REPO=LEH1CH/dualroute-openwrt         # репозиторий исходников: свой токен соавтора → /etc/dualroute/github.token
REPO=$PKG_REPO
API=${DUALROUTE_API:-https://api.github.com}   # другой адрес — только для проверки на макете
WORK=
TTY_STATE=
PKG_TOKEN=/etc/dualroute/packages.token
OLD_TOKEN=/etc/dualroute/github.token

say() { echo "$*"; }
die() { echo "ОШИБКА: $*" >&2; [ -z "$WORK" ] || rm -rf "$WORK"; exit 1; }

ZAPRET="dualroute-zapret2 dualroute-zapret1"
EXTRA=""
for a in "$@"; do
	case "$a" in
	--corp) EXTRA="$EXTRA dualroute-corp" ;;
	--xray) EXTRA="$EXTRA dualroute-xray" ;;
	--no-zapret) ZAPRET="" ;;
	*) die "непонятный параметр $a (есть --corp, --xray, --no-zapret)" ;;
	esac
done
WANT="dualroute luci-app-dualroute $ZAPRET $EXTRA"

[ "$(id -u)" = 0 ] || die "запускать от root"
[ -f /etc/openwrt_release ] || die "это не OpenWrt"
. /etc/openwrt_release
command -v apk >/dev/null || die "нужна OpenWrt 25.12 или новее (пакеты apk), здесь ${DISTRIB_RELEASE:-?}. Обновление прошивки — docs/install.md, «Способ 1»"
ARCH=$(head -n 1 /etc/apk/arch 2>/dev/null)
[ -n "$ARCH" ] || die "не удалось узнать архитектуру пакетов (/etc/apk/arch)"
say "Роутер: $(cat /tmp/sysinfo/model 2>/dev/null), OpenWrt $DISTRIB_RELEASE, пакеты $ARCH"

WORK=$(mktemp -d /tmp/dualroute-install.XXXXXX) || die "не создать временный каталог"
case "$API" in
https://api.github.com|http://127.0.0.1:8098) ;;
*) die "недопустимый адрес API" ;;
esac
trap '[ -z "$TTY_STATE" ] || stty "$TTY_STATE" 2>/dev/null </dev/tty; rm -rf "$WORK"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

say "Обновляю список пакетов OpenWrt…"
apk update >/dev/null 2>&1 || die "apk update не прошёл — есть ли интернет на роутере?"
command -v usign >/dev/null || apk add usign >/dev/null 2>&1 || die "не ставится usign"
command -v curl >/dev/null || apk add curl >/dev/null 2>&1 || die "не ставится curl"

# Токен: сохранённый (повторная установка: сначала доступ к пакетам), из DUALROUTE_TOKEN или спросить
HDR="$WORK/token"
if [ -z "$DUALROUTE_TOKEN" ] && [ -s "$PKG_TOKEN" ]; then
	(umask 077; cp "$PKG_TOKEN" "$HDR")
	say "Токен доступа к пакетам — сохранённый на роутере"
elif [ -z "$DUALROUTE_TOKEN" ] && [ -s "$OLD_TOKEN" ]; then
	(umask 077; cp "$OLD_TOKEN" "$HDR")
	say "Токен GitHub — сохранённый на роутере"
else
	t=$DUALROUTE_TOKEN
	if [ -z "$t" ]; then
		command -v stty >/dev/null || apk add coreutils-stty >/dev/null 2>&1 ||
			die "не ставится coreutils-stty для скрытого ввода токена"
		TTY_STATE=$(stty -g 2>/dev/null </dev/tty) || die "для ввода токена нужна консоль роутера"
		stty -echo 2>/dev/null </dev/tty || die "не удалось скрыть ввод токена"
		say ""
		say "Нужен токен доступа к пакетам dualroute (github_pat_…) — его даёт владелец dualroute."
		say "Соавтор репозитория $OLD_REPO может вставить свой токен GitHub (Tokens (classic), право repo)."
		printf "Токен (ввод не виден): "
		read -r t </dev/tty || die "ввод токена прерван"
		stty "$TTY_STATE" 2>/dev/null </dev/tty || die "не удалось восстановить настройки терминала"
		TTY_STATE=
		echo
	fi
	t=$(echo "$t" | tr -d ' \r\n')
	echo "$t" | grep -Eq '^[A-Za-z0-9_]{20,255}$' || die "токен GitHub — строка вида ghp_… или github_pat_…"
	(umask 077; echo "Authorization: Bearer $t" > "$HDR")
	t=
fi

# Чей токен: открывает репозиторий пакетов — берём оттуда, иначе — репозиторий исходников (свой токен соавтора)
probe() {
	curl -q -sS -m 60 -H @"$HDR" -H 'Accept: application/vnd.github+json' -H 'X-GitHub-Api-Version: 2022-11-28' \
		-A dualroute-install -o /dev/null -w '%{http_code}' "$API/repos/$1" 2>"$WORK/curl.err"
}
code=$(probe "$PKG_REPO")
case "$code" in
200) REPO=$PKG_REPO; TOKEN_FILE=$PKG_TOKEN ;;
401) die "токен GitHub не принят — попросите новый" ;;
000) die "нет связи с GitHub: $(cat "$WORK/curl.err")" ;;
*)
	[ "$(probe "$OLD_REPO")" = 200 ] || die "у токена нет доступа ни к $PKG_REPO, ни к $OLD_REPO (код $code)"
	REPO=$OLD_REPO; TOKEN_FILE=$OLD_TOKEN ;;
esac

# Запрос к API GitHub: gh <url> <accept> <файл>
gh() {
	case "$1" in "$API"/*) ;; *) die "недопустимый адрес файла" ;; esac
	code=$(curl -q -gsS -L --proto-redir =https -m 120 -H @"$HDR" -H "Accept: $2" -H 'X-GitHub-Api-Version: 2022-11-28' -A dualroute-install \
		-o "$3" -w '%{http_code}' "$1" 2>"$WORK/curl.err")
	case "$code" in
	200) return 0 ;;
	401) die "токен GitHub не принят — попросите новый" ;;
	403|404) die "нет доступа к $REPO (код $code)" ;;
	000) die "нет связи с GitHub: $(cat "$WORK/curl.err")" ;;
	*) die "GitHub ответил кодом $code" ;;
	esac
}

say "Ищу последний релиз dualroute…"
gh "$API/repos/$REPO/releases/latest" application/vnd.github+json "$WORK/rel.json"
VERSION=$(jsonfilter -i "$WORK/rel.json" -e '@.tag_name')
[ -n "$VERSION" ] || die "ответ GitHub не похож на релиз"
asset() { jsonfilter -i "$WORK/rel.json" -e "@.assets[@.name='$1'].url"; }
for f in SHA256SUMS.txt SHA256SUMS.txt.sig release.json; do
	u=$(asset "$f")
	[ -n "$u" ] || die "в релизе $VERSION нет $f"
	gh "$u" application/octet-stream "$WORK/$f"
done

cat > "$WORK/key" <<'KEY'
untrusted comment: dualroute releases
RWSjM/bxEluYlMNntGxOAeHX5ntjvKClB6RrKrZ4XLNiEB94vIY/hYd2
KEY
usign -V -q -p "$WORK/key" -m "$WORK/SHA256SUMS.txt" -x "$WORK/SHA256SUMS.txt.sig" ||
	die "Подпись релиза не подтверждена"

verify_file() {
	expected=$(awk -v name="$1" '$2 == name {print $1}' "$WORK/SHA256SUMS.txt")
	[ -n "$expected" ] && [ "$(sha256sum "$WORK/$1" | cut -d' ' -f1)" = "$expected" ] ||
		die "$1: контрольная сумма не совпала"
}
verify_file release.json
[ "$(jsonfilter -i "$WORK/release.json" -e '@.version')" = "${VERSION#v}" ] || die "версия релиза не совпала"

FILES=""
for n in $WANT; do
	file=$(jsonfilter -i "$WORK/release.json" -e "@.packages[@.name='$n' && @.arch='$ARCH'].file")
	[ -n "$file" ] || file=$(jsonfilter -i "$WORK/release.json" -e "@.packages[@.name='$n' && @.arch='all'].file")
	if [ -z "$file" ]; then
		case "$n" in
		dualroute-zapret*) say "  $n: в релизе нет сборки под $ARCH — без него (обход DPI через другой движок или VPN)"; continue ;;
		*) die "в релизе $VERSION нет пакета $n" ;;
		esac
	fi
	case "$file" in *[!A-Za-z0-9._-]*) die "недопустимое имя пакета" ;; "$n"-*.apk) ;; *) die "неверный пакет" ;; esac
	u=$(asset "$file")
	[ -n "$u" ] || die "в релизе нет файла $file"
	say "  скачиваю $file"
	gh "$u" application/octet-stream "$WORK/$file"
	verify_file "$file"
	FILES="$FILES $WORK/$file"
done

# podkop и dualroute вместе не работают (оба перехватывают трафик и DNS); stop возвращает dnsmasq как было.
# Не disable: до переноса перезагрузка вернёт podkop, перенос («Обзор» → «Перенести») выключит его совсем
PODKOP=
if [ -x /etc/init.d/podkop ]; then
	/etc/init.d/podkop stop >/dev/null 2>&1 && say "podkop остановлен (до перезагрузки)"
	[ -f /etc/config/podkop ] && PODKOP=1
fi

say "Ставлю dualroute ${VERSION#v} (зависимости — из репозитория OpenWrt, до нескольких минут)…"
# shellcheck disable=SC2086
apk add --allow-untrusted $FILES || die "apk add не прошёл — подробности выше; повторить — та же команда"

mkdir -p /etc/dualroute
(umask 077; cp "$HDR" "$TOKEN_FILE.new" && chmod 600 "$TOKEN_FILE.new") && mv "$TOKEN_FILE.new" "$TOKEN_FILE" ||
	die "пакеты установлены, не удалось сохранить доступ к обновлениям"
# Комплект первой установки для автоматического отката при следующем обновлении.
KEEP=/etc/dualroute/packages
if mkdir -p "$KEEP" && cache=$(mktemp -d "$KEEP/install.XXXXXX") && cp $FILES "$cache/" &&
	rm -rf "$KEEP/current" && mv "$cache" "$KEEP/current"; then
	say "Пакеты сохранены для отката"
else
	[ -z "$cache" ] || rm -rf "$cache"
	say "Не удалось сохранить пакеты. Автооткат при следующем обновлении недоступен."
fi

LAN=$(uci -q get network.lan.ipaddr | cut -d/ -f1)
say ""
apk info -v 2>/dev/null | grep -E '^(luci-app-)?dualroute' | sed 's/^/  /'
say ""
say "Готово: dualroute ${VERSION#v} стоит. LuCI: https://${LAN:-192.168.1.1} → Службы → dualroute"
if uci -q show dualroute | grep -Eq '=(profile|subscription)$'; then
	say "Настройки dualroute на месте — профили и подписки те же."
elif [ -n "$PODKOP" ]; then
	say "podkop остановлен до перезагрузки — пока его настройки не перенесены, VPN не работает (интернет идёт напрямую)."
	say "Перенести профили, сервисы и свои списки: мастер первой настройки → «Перенести из podkop»."
else
	say "Дальше: откроется мастер первой настройки — ссылка подписки или профилей, что пускать через VPN, проверка."
fi
say "Обновления — кнопкой на странице «Обновления»: доступ уже сохранён на роутере."

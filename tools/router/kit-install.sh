#!/bin/sh
# Установка dualroute из комплекта (/etc/dualroute-kit) после обновления OpenWrt. Запускается сам из /etc/rc.local
# после первой загрузки новой прошивки (строку туда кладёт kit-flash.sh), с --now — сразу (прошивка не менялась).
# Интернет не нужен, если зависимости уже в прошивке (комплект из router.py prepare собран с ними); иначе apk
# докачает их сам, когда появится связь.
#
# Что делает: ставит пакеты dualroute; если есть настройки podkop, а профилей в dualroute ещё нет, — переносит их
# (podkop.uc import: профили, сервисы, свои списки; dualroute включается, если профили есть); пакеты кладёт в
# /etc/dualroute/packages/current (для отката первого обновления со страницы «Обновления»); убирает за собой
# строку из /etc/rc.local и /etc/sysupgrade.conf.
# Журнал — /etc/dualroute/kit-install.log, итог — /etc/dualroute/kit-install.done (ok или ошибка).

KIT=/etc/dualroute-kit
LOG=/etc/dualroute/kit-install.log
DONE=/etc/dualroute/kit-install.done

# Ещё старая прошивка (opkg) — ждём новой
command -v apk >/dev/null || exit 0
[ -f "$KIT/kit.conf" ] || exit 0
. "$KIT/kit.conf"
mkdir -p /etc/dualroute

# --now: то же, но ход установки — и на экран
if [ "$1" = --now ]; then
	start=$(cat "$LOG" 2>/dev/null | wc -c)
	"$0"
	rc=$?
	tail -c +$((start + 1)) "$LOG"
	exit $rc
fi

mkdir /tmp/dualroute-kit.lock 2>/dev/null || exit 0
rm -f "$DONE"
exec >> "$LOG" 2>&1
echo "== $(date '+%F %T') установка dualroute: OpenWrt $(ubus call system board | jsonfilter -e '@.release.version')"

finish() {   # $1 — итог: ok или текст ошибки
	sed -i '/# dualroute-kit$/d' /etc/rc.local 2>/dev/null
	sed -i "\\#^$KIT/\$#d" /etc/sysupgrade.conf 2>/dev/null
	# Строка от kit-flash.sh не нужна, если новый пакет сохраняет /etc/dualroute сам
	[ -f /lib/upgrade/keep.d/dualroute ] && sed -i '\#^/etc/dualroute/$#d' /etc/sysupgrade.conf 2>/dev/null
	if [ "$1" = ok ]; then
		mkdir -p /etc/dualroute/packages/current
		rm -f /etc/dualroute/packages/current/*.apk
		mv "$KIT"/*.apk /etc/dualroute/packages/current/ 2>/dev/null
		rm -rf "$KIT"
	fi
	echo "$1" > "$DONE"
	logger -t dualroute "установка из комплекта: $1"
	echo "== итог: $1"
	rmdir /tmp/dualroute-kit.lock
	[ "$1" = ok ]
	exit
}

# Связь с репозиторием OpenWrt — ждём до 10 минут
repo() {
	[ -n "$REPO_OK" ] && return 0
	n=0
	until apk update >/dev/null 2>&1; do
		n=$((n + 1))
		[ $n -ge 60 ] && return 1
		sleep 10
	done
	REPO_OK=1
}

# Без сети — зависимости в прошивке. Не вышло — с сетью: apk докачает зависимости (ошибку первой попытки не
# показываем: «masked in: --no-network» пугает, а настоящая ошибка, если есть, повторится во второй)
set -- "$KIT"/*.apk
if apk add --allow-untrusted --network=no "$@" 2>/dev/null; then
	:
else
	echo "-- без сети не ставится (зависимостей нет в прошивке?) — пробую с сетью"
	repo || finish "нет связи с репозиторием OpenWrt — пакеты лежат в $KIT, повторить: $KIT/kit-install.sh --now"
	apk add --allow-untrusted "$@" || finish "apk add не прошёл — подробности выше, повторить: $KIT/kit-install.sh --now"
fi

# Ваши пакеты, которых не было в прошивке (сервер сборки не смог) — из репозитория
if [ -n "$REINSTALL" ]; then
	echo "-- ставлю ваши пакеты из репозитория: $REINSTALL"
	if repo; then
		# shellcheck disable=SC2086
		apk add $REINSTALL || echo "-- не все поставились — поставьте вручную: apk add $REINSTALL"
	else
		echo "-- нет связи с репозиторием — поставьте позже: apk update && apk add $REINSTALL"
	fi
fi

# Перенос из podkop — только в пустой dualroute: повторный запуск ничего не задвоит и не перезапишет
if [ "$MIGRATE" = 1 ] && [ -f /etc/config/podkop ] && ! uci -q show dualroute | grep -q '=profile$'; then
	out=/etc/dualroute/podkop-import.json
	if ucode /usr/share/dualroute/podkop.uc import > "$out"; then
		get() { jsonfilter -i "$out" -e "$1" 2>/dev/null; }
		echo "-- перенесено из podkop: профилей $(get '@.profiles'), сервисов $(get '@.services'), записей своих списков $(get '@.lists'); пропущено ссылок: $(get '@.skipped[*]' | grep -c .)"
		[ "$(get '@.enabled')" = true ] && echo "-- dualroute включён" ||
			echo "-- профилей нет — dualroute не включён: добавьте профиль на странице «Профили»"
	else
		echo "-- перенос из podkop не удался: $(cat "$out") — можно повторить на странице «Обзор»"
	fi
elif [ "$MIGRATE" = 1 ] && [ -f /etc/config/podkop ]; then
	echo "-- в dualroute уже есть профили — перенос из podkop пропущен (можно сделать на странице «Обзор»)"
fi

# Запустился ли sing-box (служба стартует в фоне)
if [ "$(uci -q get dualroute.main.enabled)" = 1 ]; then
	n=0
	while [ $n -lt 30 ] && ! pgrep -x sing-box >/dev/null; do sleep 2; n=$((n + 1)); done
	pgrep -x sing-box >/dev/null && echo "-- sing-box работает" ||
		echo "-- sing-box не запустился — смотрите «Обзор» и Система → Системный журнал"
fi

finish ok

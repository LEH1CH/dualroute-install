#!/bin/sh
# Шаг на роутере перед прошивкой (запускает tools/router/router.py upgrade, комплект распакован в /tmp/drk):
# проверить, что прошивка для этого роутера и цела, отложить пакеты dualroute до первой загрузки новой прошивки
# и прошить с сохранением настроек. Новая прошивка уже 25.12 — без прошивки, сразу установка.
#
# Пакеты лежат в /etc/dualroute-kit (сохраняется при прошивке — строка в /etc/sysupgrade.conf), установку после
# загрузки запускает строка в /etc/rc.local (тоже сохраняется) — без компьютера и без интернета.

D=/tmp/drk
KIT=/etc/dualroute-kit
INBOUND=127.0.0.42   # куда podkop направлял dnsmasq

die() { echo "ОШИБКА: $*"; exit 1; }

[ -f "$D/kit.conf" ] || die "нет $D/kit.conf"
. "$D/kit.conf"

board=$(ubus call system board | jsonfilter -e '@.board_name')
[ "$board" = "$BOARD" ] || die "комплект для «$BOARD», а это «$board» — подготовьте комплект для этого роутера"

# Отложить пакеты и установщик до первой загрузки
stash() {
	rm -rf "$KIT" && mkdir -p "$KIT" || die "не создать $KIT"
	cp "$D"/apk/*.apk "$D/kit.conf" "$KIT/" && cp "$D/router/kit-install.sh" "$KIT/" && chmod +x "$KIT/kit-install.sh" ||
		die "не скопировать комплект в $KIT (мало места?)"
}

if [ "$MODE" = install ]; then
	stash
	echo "Прошивка не меняется (уже $(ubus call system board | jsonfilter -e '@.release.version')) — ставлю dualroute"
	"$KIT/kit-install.sh" --now
	exit $?
fi

fw="$D/$FIRMWARE"
[ -f "$fw" ] || die "нет файла прошивки"
echo "Проверка прошивки…"
[ "$(sha256sum "$fw" | cut -d' ' -f1)" = "$SHA256" ] || die "прошивка повреждена при копировании (sha256 не сходится)"
if ! out=$(sysupgrade -T "$fw" 2>&1); then
	echo "$out"
	die "sysupgrade не принимает эту прошивку — ничего не прошито"
fi

stash
grep -qx "$KIT/" /etc/sysupgrade.conf 2>/dev/null || echo "$KIT/" >> /etc/sysupgrade.conf
# Состояние dualroute (токены, удалённая помощь, свой сервер…): пакеты до 1.1.5 не просят прошивку его сохранить
[ -f /lib/upgrade/keep.d/dualroute ] || grep -qx /etc/dualroute/ /etc/sysupgrade.conf 2>/dev/null ||
	echo /etc/dualroute/ >> /etc/sysupgrade.conf

# Запуск установки после загрузки: строка в /etc/rc.local перед exit 0 (kit-install.sh уберёт её сам)
hook="[ -x $KIT/kit-install.sh ] && $KIT/kit-install.sh >/dev/null 2>&1 &   # dualroute-kit"
[ -f /etc/rc.local ] || printf '#!/bin/sh\nexit 0\n' > /etc/rc.local
grep -v '# dualroute-kit$' /etc/rc.local | awk -v h="$hook" '!done && /^exit 0/ { print h; done = 1 } { print } END { if (!done) print h }' \
	> /etc/rc.local.new && mv /etc/rc.local.new /etc/rc.local && chmod +x /etc/rc.local || die "не записать /etc/rc.local"

# podkop после прошивки пропадёт, а его настройка dnsmasq (DNS — в sing-box podkop) останется: без неё у роутера
# и сети не было бы DNS, пока не поставлен dualroute. Возвращаем dnsmasq как было до podkop — только в настройках:
# сейчас podkop продолжает работать до перезагрузки. То же делает перенос из podkop (podkop.uc clean).
changed=
for s in $(uci -qX show dhcp | sed -n 's/^dhcp\.\([^.=]*\)=dnsmasq$/\1/p'); do
	servers=$(uci -q get "dhcp.$s.server")
	saved=$(uci -q get "dhcp.$s.podkop_server")
	inbound= this=
	case " $servers " in *" $INBOUND "*) inbound=1 ;; esac
	if [ -n "$inbound" ] || [ -n "$saved" ]; then
		uci -q delete "dhcp.$s.server"
		for x in $servers $saved; do
			[ "$x" = "$INBOUND" ] || uci add_list "dhcp.$s.server=$x"
		done
		uci -q delete "dhcp.$s.podkop_server"
		this=1
	fi
	noresolv=$(uci -q get "dhcp.$s.podkop_noresolv")
	if [ -n "$noresolv" ] || [ -n "$inbound" ]; then
		uci set "dhcp.$s.noresolv=${noresolv:-0}"
		uci -q delete "dhcp.$s.podkop_noresolv"
		this=1
	fi
	cache=$(uci -q get "dhcp.$s.podkop_cachesize")
	if [ -n "$cache" ]; then
		uci set "dhcp.$s.cachesize=$cache"
		uci -q delete "dhcp.$s.podkop_cachesize"
		this=1
	elif [ -n "$this" ] && [ "$(uci -q get "dhcp.$s.cachesize")" = 0 ]; then
		uci -q delete "dhcp.$s.cachesize"
	fi
	[ -n "$this" ] && changed=1
done
if [ -n "$changed" ]; then
	uci commit dhcp
	echo "DNS: настройка podkop в dnsmasq убрана (подействует после прошивки)"
fi

echo "Прошиваю $FIRMWARE с сохранением настроек. Роутер перезагрузится — 3–5 минут, не выключайте питание."
# В фоне: ssh отключится, когда sysupgrade остановит службы
( sleep 3; sysupgrade "$fw" ) </dev/null >/dev/null 2>&1 &
exit 0

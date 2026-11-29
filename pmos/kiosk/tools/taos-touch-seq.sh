#!/bin/sh
# taos-touch-seq.sh: drive the glass from a script on stdin, as root on the handset.
#   lines: "shot NAME" -> $OUT/NAME.png (grim; OUT is a fresh root-owned dir, printed first) | "wait SECS" | "key KEY" (wtype, e.g. F5 reloads the kiosk) | any taos-touch command
# One persistent touch device for the whole run; wakes a dark panel first and ALWAYS
# powers it off at the end (Jay: no burn-in). Uses $TAOS_TOUCH, default the installed /usr/local/bin/taos-touch.
R=${R:-/run/user/$(id -u taos)}
ENV="XDG_RUNTIME_DIR=$R WAYLAND_DISPLAY=$(cd $R && ls | grep -m1 '^wayland-[0-9]*$') SWAYSOCK=$(ls $R/sway-ipc.*.sock|head -1)"
D=$(mktemp -d -m 0700) || exit 1; F=$D/tt.fifo; P=
OUT=$D/shots; mkdir -m 0755 "$OUT"; echo "shots $OUT"
WOKE=0
CLEANED=0
cleanup() {
  [ "$CLEANED" = 1 ] && return
  CLEANED=1
  exec 3>&- 2>/dev/null || true
  [ -n "$P" ] && { kill $P 2>/dev/null; wait $P 2>/dev/null; }
  if [ "$WOKE" = 1 ]; then
    if su taos -s /bin/sh -c "$ENV /usr/local/bin/taos-kiosk-screen off" >/dev/null 2>&1; then echo panel off
    else echo "PANEL OFF FAILED: panel may be lit" >&2; fi
  fi
  rm -rf "$D"
}
trap cleanup EXIT INT TERM
if su taos -s /bin/sh -c "$ENV swaymsg -t get_outputs -r" | grep -q '"power": *false'; then
  su taos -s /bin/sh -c "$ENV /usr/local/bin/taos-kiosk-screen on" >/dev/null 2>&1; sleep 1.5; WOKE=1; echo woke
fi
mkfifo -m 600 "$F" || exit 1
python3 "${TAOS_TOUCH:-/usr/local/bin/taos-touch}" - < "$F" & P=$!
exec 3>"$F"
sleep 1.2
while read -r c a1 rest; do
  case $c in
    shot) case $a1 in ''|*/*|.*) echo "bad shot name: $a1" >&2; continue ;; esac
      # grim writes to stdout as taos; write directly to private dir as taos, no root chmod
      if su taos -s /bin/sh -c "$ENV grim -" > "$OUT/$a1.png"; then echo shot $a1; else echo "shot $a1 FAILED" >&2; fi ;;
    wait) sleep $a1 ;;
    key) su taos -s /bin/sh -c "$ENV wtype -k $a1"; echo key $a1 ;;
    *) echo "$c $a1 $rest" >&3 ;;
  esac
done
exec 3>&-; wait $P; P=

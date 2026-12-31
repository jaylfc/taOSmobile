#!/bin/sh
# Real PAM (pamtester) test suite generated directly from pmos/kwin/etc/pam.d/kde
# and pmos/kwin/etc/pam.d/base-password (tsk-mxpykp).
#
# Requires root in a throwaway container (TAOS_THROWAWAY=1) and pamtester.
# Part 1: 36-case matrix derived from the real etc/pam.d/kde file via sed.
# Part 2: Real root-owned 4755 /usr/libexec/taos-pin-grace binary + real
#         etc/pam.d/kde, etc/pam.d/base-password, etc/pam.d/taos-pin-grace,
#         and throwaway /run/systemd/seats/seat0 (CI runner has no logind seat0):
#         - right PIN via pamtester -> unlocks, record exists (root, 0644), status=0
#         - wrong PIN via pamtester -> refused, record gone, status=1
#         - PIN change via chauthtok -> record gone, status=1
set -eu

if [ "${TAOS_THROWAWAY:-0}" != "1" ]; then
    echo "Refusing to modify /etc/pam.d and test users without TAOS_THROWAWAY=1" >&2
    exit 2
fi

command -v pamtester >/dev/null 2>&1 || {
    echo "pamtester is required" >&2
    exit 2
}

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
PAM_SRC="$SCRIPT_DIR/../etc/pam.d"
TEST_USER="taospintest"
TEST_PIN="246810"
NEW_PIN="135791"
SVC="taos-pin-grace-matrix"
SVC_REAL="taos-pin-grace-real-kde"
SVC_PW="taos-pin-grace-real-pw"
WORK="$(mktemp -d /tmp/taos-pam-matrix.XXXXXX)"

cleanup() {
    rm -f "/etc/pam.d/$SVC" "/etc/pam.d/$SVC_REAL" "/etc/pam.d/$SVC_PW" "/etc/pam.d/taos-pin-grace"
    rm -f /usr/libexec/taos-pin-grace /etc/taos-pin-grace-user
    rm -rf /run/taos-pin-grace /var/lib/taos-pin-grace
    userdel -r "$TEST_USER" >/dev/null 2>&1 || true
    rm -rf "$WORK"
}
trap cleanup EXIT

# Generate a PAM service file from the real repo etc/pam.d/kde, adapting only
# Alpine's base-* includes (which Ubuntu CI does not ship) and optionally
# substituting the clear/record helper paths for matrix stub runs.
render_kde_pam() {
    clear_cmd="$1"
    record_cmd="$2"
    sed \
        -e "s|/usr/libexec/taos-pin-grace clear|$clear_cmd|g" \
        -e "s|/usr/libexec/taos-pin-grace record|$record_cmd|g" \
        -e 's|^account[[:space:]]\+include[[:space:]]\+base-account$|account required pam_unix.so|' \
        -e '/^password[[:space:]]\+include[[:space:]]\+base-password$/d' \
        -e '/^session[[:space:]]\+include[[:space:]]\+base-session$/d' \
        "$PAM_SRC/kde"
}

useradd -m -s /bin/sh "$TEST_USER"
TEST_UID="$(id -u "$TEST_USER")"
printf '%s:%s\n' "$TEST_USER" "$TEST_PIN" | chpasswd

# --- Part 1: 36-case matrix derived from the real etc/pam.d/kde ---
cat >"$WORK/helper-ok" <<EOF
#!/bin/sh
echo "record" >>"$WORK/log"
exit 0
EOF
cat >"$WORK/helper-fail" <<EOF
#!/bin/sh
echo "record" >>"$WORK/log"
exit 1
EOF
cat >"$WORK/helper-hang" <<EOF
#!/bin/sh
echo "record" >>"$WORK/log"
sleep 1
exit 124
EOF
cat >"$WORK/clear-ok" <<EOF
#!/bin/sh
echo "clear" >>"$WORK/log"
exit 0
EOF
cat >"$WORK/clear-fail" <<EOF
#!/bin/sh
echo "clear" >>"$WORK/log"
exit 1
EOF
chmod 755 "$WORK/helper-ok" "$WORK/helper-fail" "$WORK/helper-hang" "$WORK/clear-ok" "$WORK/clear-fail"

CASES=0
for hmode in ok fail missing hang; do
    case "$hmode" in
        ok)      HBIN="$WORK/helper-ok" ;;
        fail)    HBIN="$WORK/helper-fail" ;;
        missing) HBIN="$WORK/does-not-exist-helper" ;;
        hang)    HBIN="$WORK/helper-hang" ;;
    esac
    for cmode in ok fail missing; do
        case "$cmode" in
            ok)      CBIN="$WORK/clear-ok" ;;
            fail)    CBIN="$WORK/clear-fail" ;;
            missing) CBIN="$WORK/does-not-exist-clear" ;;
        esac

        render_kde_pam "$CBIN" "$HBIN" >"/etc/pam.d/$SVC"

        for pmode in right wrong empty; do
            : >"$WORK/log"
            chmod 666 "$WORK/log"
            case "$pmode" in
                right) PASS="$TEST_PIN"; EXPECT=0 ;;
                wrong) PASS="999999";    EXPECT=1 ;;
                empty) PASS="";          EXPECT=1 ;;
            esac

            set +e
            printf '%s\n' "$PASS" | pamtester "$SVC" "$TEST_USER" authenticate >/dev/null 2>&1
            RC=$?
            set -e

            if [ "$EXPECT" -eq 0 ] && [ "$RC" -ne 0 ]; then
                echo "FAIL: pin=$pmode helper=$hmode clear=$cmode expected UNLOCK (0), got $RC" >&2
                exit 1
            fi
            if [ "$EXPECT" -ne 0 ] && [ "$RC" -eq 0 ]; then
                echo "FAIL: pin=$pmode helper=$hmode clear=$cmode expected REFUSE (!=0), got 0" >&2
                exit 1
            fi
            if [ "$pmode" != "right" ] && grep -qx "record" "$WORK/log"; then
                echo "FAIL: pin=$pmode helper=$hmode clear=$cmode invoked record helper!" >&2
                exit 1
            fi
            if [ "$pmode" != "right" ] && [ "$cmode" != "missing" ] && ! grep -qx "clear" "$WORK/log"; then
                echo "FAIL: pin=$pmode helper=$hmode clear=$cmode did not invoke clear!" >&2
                exit 1
            fi
            CASES=$((CASES + 1))
        done
    done
done
echo "PASS: all $CASES PAM matrix combinations verified"

# --- Part 2: Real root-owned 4755 /usr/libexec/taos-pin-grace end-to-end ---
make -C "$SCRIPT_DIR" taos-pin-grace
install -d -m 0755 -o root -g root /usr/libexec /run/taos-pin-grace /var/lib/taos-pin-grace /run/systemd/seats
install -m 4755 -o root -g root "$SCRIPT_DIR/taos-pin-grace" /usr/libexec/taos-pin-grace
printf '%s\n' "$TEST_USER" >/etc/taos-pin-grace-user
chmod 0644 /etc/taos-pin-grace-user
# CI runner has no logind seat0 session; provide a synthetic seat0 for TEST_UID.
printf 'IS_SEAT0=1\nACTIVE=c1\nACTIVE_UID=%s\n' "$TEST_UID" >/run/systemd/seats/seat0
chmod 0644 /run/systemd/seats/seat0

cp "$PAM_SRC/taos-pin-grace" /etc/pam.d/taos-pin-grace
render_kde_pam "/usr/libexec/taos-pin-grace clear" "/usr/libexec/taos-pin-grace record" >"/etc/pam.d/$SVC_REAL"
cp "$PAM_SRC/base-password" "/etc/pam.d/$SVC_PW"

# 1. Right PIN as unprivileged TEST_USER -> unlocks, root:0644 record created, status=0
printf '%s\n' "$TEST_PIN" | su -s /bin/sh "$TEST_USER" -c "pamtester '$SVC_REAL' '$TEST_USER' authenticate" >/dev/null
REC="/run/taos-pin-grace/$TEST_UID"
[ -f "$REC" ] || { echo "FAIL: record not created at $REC" >&2; exit 1; }
OWNER_MODE="$(stat -c '%u:%a' "$REC")"
[ "$OWNER_MODE" = "0:644" ] || { echo "FAIL: expected 0:644 on $REC, got $OWNER_MODE" >&2; exit 1; }
su -s /bin/sh "$TEST_USER" -c "/usr/libexec/taos-pin-grace status" | grep -q '^active=1$'

# 2. Wrong PIN as unprivileged TEST_USER -> refused, record gone, status=1
if printf '999999\n' | su -s /bin/sh "$TEST_USER" -c "pamtester '$SVC_REAL' '$TEST_USER' authenticate" >/dev/null 2>&1; then
    echo "FAIL: wrong PIN unlocked in real binary test" >&2
    exit 1
fi
[ ! -e "$REC" ] || { echo "FAIL: record still exists after wrong PIN" >&2; exit 1; }
if su -s /bin/sh "$TEST_USER" -c "/usr/libexec/taos-pin-grace status" >/dev/null 2>&1; then
    echo "FAIL: status still active after wrong PIN" >&2
    exit 1
fi

# 3. Re-establish record with right PIN, then change PIN via real base-password -> record gone
# Note: pamtester is not setuid root, so chauthtok runs as root (just like setuid /usr/sbin/passwd
# holds euid 0 to lock /etc/shadow).
printf '%s\n' "$TEST_PIN" | su -s /bin/sh "$TEST_USER" -c "pamtester '$SVC_REAL' '$TEST_USER' authenticate" >/dev/null
[ -f "$REC" ] || { echo "FAIL: record not re-created" >&2; exit 1; }
printf '%s\n%s\n' "$NEW_PIN" "$NEW_PIN" | pamtester "$SVC_PW" "$TEST_USER" chauthtok >/dev/null
[ ! -e "$REC" ] || { echo "FAIL: record still exists after PIN change" >&2; exit 1; }

echo "PASS: real 4755 taos-pin-grace binary verified (unlock, wrong PIN clear, PIN change clear)"

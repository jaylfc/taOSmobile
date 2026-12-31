#!/bin/sh
# Real PAM (pamtester) full 36-case matrix test for the 5-line /etc/pam.d/kde
# PIN grace stack (tsk-mxpykp, point 1 of 18294).
#
# Requires root in a throwaway container (TAOS_THROWAWAY=1) and pamtester.
# Matrix:
#   PIN:    right / wrong / empty
#   helper: ok / fails / missing / hangs (>1s timeout)
#   clear:  ok / fails / missing
#
# Invariants verified on ALL 36 combinations:
#   1. Right PIN ALWAYS unlocks (all 12 combinations).
#   2. Wrong PIN NEVER unlocks (all 12 combinations).
#   3. Empty PIN NEVER unlocks (all 12 combinations).
#   4. Wrong/empty PIN NEVER invokes record helper; invokes clear when present.
set -eu

if [ "${TAOS_THROWAWAY:-0}" != "1" ]; then
    echo "Refusing to modify /etc/pam.d and test users without TAOS_THROWAWAY=1" >&2
    exit 2
fi

command -v pamtester >/dev/null 2>&1 || {
    echo "pamtester is required" >&2
    exit 2
}

TEST_USER="taospintest"
TEST_PIN="246810"
SVC="taos-pin-grace-matrix"
WORK="$(mktemp -d /tmp/taos-pam-matrix.XXXXXX)"

cleanup() {
    rm -f "/etc/pam.d/$SVC"
    userdel -r "$TEST_USER" >/dev/null 2>&1 || true
    rm -rf "$WORK"
}
trap cleanup EXIT

useradd -m -s /bin/sh "$TEST_USER"
printf '%s:%s\n' "$TEST_USER" "$TEST_PIN" | chpasswd

# Stub helper scripts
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
# Simulates our helper's hard 1 s alarm(1) bound exiting 124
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

        cat >"/etc/pam.d/$SVC" <<EOF
auth [success=2 default=ignore] pam_unix.so
auth optional pam_exec.so quiet $CBIN
auth requisite pam_deny.so
auth optional pam_exec.so quiet expose_authtok $HBIN
auth required pam_permit.so
account required pam_unix.so
EOF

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

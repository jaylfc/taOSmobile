"""tsk-f3kbea: the polkit rules are tested here.

Two rule files are loaded into node with a stand-in for polkit (addRule, Result,
spawn): the status-page rule (pmos/kwin/etc/40-taos-status.rules) and the
session-lock rule (pmos/kwin/etc/60-taos-session-lock.rules). The narrowed
session-switch rule (pmos/kiosk/etc/50-taos-session.rules) is loaded too.

Every power action and every unit-management action is refused for taos-status;
the same action for root is not handled; an active local session of another
account no longer gets YES for the three units; user taos still does; an unknown
unit is not handled. The lock rule is tested with the stand-in's spawn: locked,
unlocked, empty answer, spawn throws, odd session id.

The real refusal of systemctl reboot and systemctl start taos-kiosk as that
account is a second proof, on a throwaway machine, and is owed until the CI job
has it; that is written in the PR text.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

KWIN = Path(__file__).resolve().parents[1]
KIOSK = KWIN.parent / "kiosk"
STATUS_RULE = KWIN / "etc" / "40-taos-status.rules"
LOCK_RULE = KWIN / "etc" / "60-taos-session-lock.rules"
SESSION_RULE = KIOSK / "etc" / "50-taos-session.rules"

# A minimal stand-in for polkit's JavaScript API. addRule collects the rule
# functions; Result carries the three constants; spawn answers from a value the
# test sets per case (or throws). The rules are loaded with eval, in order.
HARNESS = r"""
var rules = [];
var spawnAnswer = null;
var spawnAnswers = null;
var spawnThrows = false;
var spawnCalls = 0;
var polkit = {
    Result: { YES: "yes", NO: "no", NOT_HANDLED: "not-handled" },
    addRule: function (fn) { rules.push(fn); },
    spawn: function (argv) {
        spawnCalls++;
        if (spawnThrows) { throw new Error("spawn failed"); }
        if (spawnAnswers !== null) {
            return spawnAnswers[spawnCalls - 1];
        }
        return spawnAnswer;
    }
};
var fs = require("fs");
var files = process.argv.slice(2);
for (var i = 0; i < files.length; i++) {
    eval(fs.readFileSync(files[i], "utf8"));
}
var cases = JSON.parse(fs.readFileSync(process.argv[process.argv.length - 1], "utf8"));
var out = [];
for (var c = 0; c < cases.length; c++) {
    var t = cases[c];
    spawnAnswer = t.spawnAnswer !== undefined ? t.spawnAnswer : null;
    spawnAnswers = t.spawnAnswers !== undefined ? t.spawnAnswers : null;
    spawnThrows = t.spawnThrows === true;
    spawnCalls = 0;
    var answer = "not-handled";
    var action = {
        id: t.action,
        lookup: function (name) { return name === "unit" ? t.unit : undefined; }
    };
    for (var r = 0; r < rules.length; r++) {
        var res = rules[r](action, t.subject);
        if (res !== "not-handled") { answer = res; break; }
    }
    out.push({ action: t.action, subject: t.subject, answer: answer, spawnCalls: spawnCalls });
}
process.stdout.write(JSON.stringify(out) + "\n");
"""


def run_rules(cases: list[dict], rules: list[Path], tmp_path, substitute: dict | None = None) -> list[dict]:
    """Load the rule files in node, feed the cases, return one answer per case.

    `substitute` maps a literal token to a value applied to the rule text before
    it is evaluated (the lock rule is a template holding USER_NAME).
    """
    import tempfile

    with tempfile.NamedTemporaryFile(mode="w", suffix=".js", delete=False) as f:
        f.write(HARNESS)
        harness_path = f.name
    case_path = Path(tmp_path) / "cases.json"
    case_path.write_text(json.dumps(cases))
    rule_paths = []
    try:
        for r in rules:
            text = r.read_text()
            if substitute:
                for token, value in substitute.items():
                    text = text.replace(token, value)
            rp = Path(tmp_path) / (r.name + ".rendered")
            rp.write_text(text)
            rule_paths.append(rp)
        proc = subprocess.run(
            ["node", harness_path, *[str(r) for r in rule_paths], str(case_path)],
            capture_output=True, text=True, timeout=15,
        )
        assert proc.returncode == 0, f"node failed: {proc.stderr}"
        return json.loads(proc.stdout.strip())
    finally:
        Path(harness_path).unlink(missing_ok=True)


def case(action: str, subject: dict, unit=None, spawn_answer=None, spawn_throws=False,
         spawn_answers=None) -> dict:
    return {"action": action, "subject": subject, "unit": unit,
            "spawnAnswer": spawn_answer, "spawnThrows": spawn_throws,
            "spawnAnswers": spawn_answers}


# The power action ids the card names: reboot, power-off, suspend, hibernate and
# halt, each with its -multiple-sessions and -ignore-inhibit variants, plus the
# four set-reboot-* actions (read in the login1 policy file: these are the actions
# that change the machine's power state or its next boot; tsk-f3kbea round 2 item
# 2). (There is no org.freedesktop.login1.power action; the power action is
# power-off.) inhibit-block-sleep is NOT in this list: it is the control action
# the tests check is left alone.
POWER_ACTIONS = [
    "reboot", "power-off", "suspend", "hibernate", "halt",
    "reboot-multiple-sessions", "power-off-multiple-sessions",
    "suspend-multiple-sessions", "hibernate-multiple-sessions",
    "halt-multiple-sessions",
    "reboot-ignore-inhibit", "power-off-ignore-inhibit",
    "suspend-ignore-inhibit", "hibernate-ignore-inhibit",
    "halt-ignore-inhibit",
    "set-reboot-parameter", "set-reboot-to-firmware-setup",
    "set-reboot-to-boot-loader-menu", "set-reboot-to-boot-loader-entry",
]
POWER_IDS = ["org.freedesktop.login1." + s for s in POWER_ACTIONS]
UNIT_ACTIONS = [
    "org.freedesktop.systemd1.manage-units",
    "org.freedesktop.systemd1.manage-unit-files",
    "org.freedesktop.systemd1.reload-daemon",
]

# The phone's session account: the template in the repo holds USER_NAME; install
# substitutes it. The node tests use a name that matches the placeholder after
# substitution. (The installer test checks the real substitution.)
PHONE_USER = "taosphone"


# ---- the status page's account (taos-status) is refused everything ----

def test_status_account_is_refused_every_power_action(tmp_path):
    cases = [case(a, {"user": "taos-status"}) for a in POWER_IDS]
    for r in run_rules(cases, [STATUS_RULE], tmp_path):
        assert r["answer"] == "no", f"{r['action']}: expected no, got {r['answer']}"


def test_status_account_is_refused_every_unit_action(tmp_path):
    cases = [case(a, {"user": "taos-status"}) for a in UNIT_ACTIONS]
    for r in run_rules(cases, [STATUS_RULE], tmp_path):
        assert r["answer"] == "no", f"{r['action']}: expected no, got {r['answer']}"


def test_status_account_does_not_handle_a_login1_action_outside_the_list(tmp_path):
    # lock-session is a login1 action the card does not name; it is not handled.
    cases = [case("org.freedesktop.login1.lock-session", {"user": "taos-status"})]
    for r in run_rules(cases, [STATUS_RULE], tmp_path):
        assert r["answer"] == "not-handled", f"{r['action']}: expected not-handled, got {r['answer']}"


def test_status_account_control_inhibit_block_sleep_is_not_handled(tmp_path):
    # The item-2 control: inhibit-block-sleep is an inhibit action, not a power
    # action, and neither rule handles it. (tsk-f3kbea round 2 item 2.)
    cases = [case("org.freedesktop.login1.inhibit-block-sleep", {"user": "taos-status"})]
    for r in run_rules(cases, [STATUS_RULE], tmp_path):
        assert r["answer"] == "not-handled", f"{r['action']}: expected not-handled, got {r['answer']}"


# ---- root's own path is not handled by the status rule ----

def test_root_is_not_handled_by_the_status_rule(tmp_path):
    cases = [case(a, {"user": "root"}) for a in POWER_IDS + UNIT_ACTIONS]
    for r in run_rules(cases, [STATUS_RULE], tmp_path):
        assert r["answer"] == "not-handled", f"{r['action']} for root: expected not-handled, got {r['answer']}"


# ---- the session rule: an active local session of another account no longer gets YES ----

def test_session_rule_no_longer_allows_an_active_local_session_of_another_account(tmp_path):
    # Before the card this arm said YES; now it is gone, so the answer falls
    # through to NOT_HANDLED (the normal polkit prompt).
    cases = [
        case("org.freedesktop.systemd1.manage-units", {"user": "alice", "local": True, "active": True},
             unit="taos-kiosk.service"),
        case("org.freedesktop.systemd1.manage-units", {"user": "bob", "local": True, "active": True},
             unit="taos-mobile.service"),
    ]
    for r in run_rules(cases, [SESSION_RULE], tmp_path):
        assert r["answer"] == "not-handled", f"{r['subject']['user']}: expected not-handled, got {r['answer']}"


def test_session_rule_still_allows_user_taos(tmp_path):
    cases = [
        case("org.freedesktop.systemd1.manage-units", {"user": "taos"}, unit="taos-kiosk.service"),
        case("org.freedesktop.systemd1.manage-units", {"user": "taos"}, unit="taos-mobile.service"),
        case("org.freedesktop.systemd1.manage-units", {"user": "taos"}, unit="plasma-mobile.service"),
    ]
    for r in run_rules(cases, [SESSION_RULE], tmp_path):
        assert r["answer"] == "yes", f"manage-units for taos: expected yes, got {r['answer']}"


def test_session_rule_does_not_handle_an_unknown_unit(tmp_path):
    cases = [case("org.freedesktop.systemd1.manage-units", {"user": "taos"}, unit="sshd.service")]
    for r in run_rules(cases, [SESSION_RULE], tmp_path):
        assert r["answer"] == "not-handled", f"unknown unit: expected not-handled, got {r['answer']}"


def test_session_rule_does_not_handle_another_action(tmp_path):
    cases = [case("org.freedesktop.login1.reboot", {"user": "taos"}, unit="taos-kiosk.service")]
    for r in run_rules(cases, [SESSION_RULE], tmp_path):
        assert r["answer"] == "not-handled", f"{r['action']}: expected not-handled, got {r['answer']}"


# ---- the lock rule: the session is locked or not (only for the phone's account) ----

def test_lock_rule_refuses_when_locked(tmp_path):
    cases = [case(a, {"user": PHONE_USER, "session": {"id": "1"}}, spawn_answer="yes") for a in POWER_IDS]
    for r in run_rules(cases, [LOCK_RULE], tmp_path, substitute={"USER_NAME": PHONE_USER}):
        assert r["answer"] == "no", f"{r['action']} when locked: expected no, got {r['answer']}"


def test_lock_rule_allows_when_unlocked(tmp_path):
    cases = [case(a, {"user": PHONE_USER, "session": {"id": "1"}}, spawn_answer="no") for a in POWER_IDS]
    for r in run_rules(cases, [LOCK_RULE], tmp_path, substitute={"USER_NAME": PHONE_USER}):
        assert r["answer"] == "not-handled", f"{r['action']} when unlocked: expected not-handled, got {r['answer']}"


def test_lock_rule_refuses_on_empty_answer(tmp_path):
    cases = [case(a, {"user": PHONE_USER, "session": {"id": "1"}}, spawn_answer="") for a in POWER_IDS]
    for r in run_rules(cases, [LOCK_RULE], tmp_path, substitute={"USER_NAME": PHONE_USER}):
        assert r["answer"] == "no", f"{r['action']} on empty answer: expected no, got {r['answer']}"


def test_lock_rule_refuses_on_missing_answer(tmp_path):
    # spawn answers null (no output): refuse.
    cases = [case(a, {"user": PHONE_USER, "session": {"id": "1"}}, spawn_answer=None) for a in POWER_IDS]
    for r in run_rules(cases, [LOCK_RULE], tmp_path, substitute={"USER_NAME": PHONE_USER}):
        assert r["answer"] == "no", f"{r['action']} on missing answer: expected no, got {r['answer']}"


def test_lock_rule_refuses_when_spawn_throws(tmp_path):
    cases = [case(a, {"user": PHONE_USER, "session": {"id": "1"}}, spawn_throws=True) for a in POWER_IDS]
    for r in run_rules(cases, [LOCK_RULE], tmp_path, substitute={"USER_NAME": PHONE_USER}):
        assert r["answer"] == "no", f"{r['action']} when spawn throws: expected no, got {r['answer']}"


def test_lock_rule_refuses_on_odd_session_id(tmp_path):
    cases = [
        case("org.freedesktop.login1.reboot", {"user": PHONE_USER, "session": {"id": "../etc/passwd"}}, spawn_answer="no"),
        case("org.freedesktop.login1.power-off", {"user": PHONE_USER, "session": {"id": "1; rm -rf /"}}, spawn_answer="no"),
        case("org.freedesktop.login1.reboot", {"user": PHONE_USER, "session": {"id": ""}}, spawn_answer="no"),
    ]
    for r in run_rules(cases, [LOCK_RULE], tmp_path, substitute={"USER_NAME": PHONE_USER}):
        assert r["answer"] == "no", f"{r['action']} on odd session id: expected no, got {r['answer']}"


def test_lock_rule_refuses_when_session_id_missing(tmp_path):
    cases = [case(a, {"user": PHONE_USER}, spawn_answer="no") for a in POWER_IDS]
    for r in run_rules(cases, [LOCK_RULE], tmp_path, substitute={"USER_NAME": PHONE_USER}):
        assert r["answer"] == "no", f"{r['action']} with no session: expected no, got {r['answer']}"


def test_lock_rule_does_not_handle_other_accounts(tmp_path):
    # taos, root, and another person's account: NOT_HANDLED for all power actions,
    # with hint yes, no and empty. (The rule only fires for the phone's account.)
    # spawn must NOT be called for any of them.
    others = ["taos", "root", "alice"]
    cases = []
    for user in others:
        for hint in ["yes", "no", ""]:
            for action in POWER_IDS:
                cases.append(case(action, {"user": user, "session": {"id": "1"}}, spawn_answer=hint))
    for r in run_rules(cases, [LOCK_RULE], tmp_path, substitute={"USER_NAME": PHONE_USER}):
        assert r["answer"] == "not-handled", f"{r['action']} for {r['subject']['user']}: expected not-handled, got {r['answer']}"
        assert r["spawnCalls"] == 0, f"{r['action']} for {r['subject']['user']}: spawn was called ({r['spawnCalls']} times), expected 0"


def test_lock_rule_calls_spawn_for_the_phone_account(tmp_path):
    # Positive control that the spawn counter works: for the phone's account the
    # rule does call spawn (to read the hint).
    cases = [case("org.freedesktop.login1.reboot", {"user": PHONE_USER, "session": {"id": "1"}}, spawn_answer="yes")]
    for r in run_rules(cases, [LOCK_RULE], tmp_path, substitute={"USER_NAME": PHONE_USER}):
        assert r["spawnCalls"] == 1, f"spawn was called {r['spawnCalls']} times for the phone account, expected 1"


def test_lock_rule_does_not_handle_root(tmp_path):
    cases = [case(a, {"user": "root", "session": {"id": "1"}}, spawn_answer="yes") for a in POWER_IDS]
    for r in run_rules(cases, [LOCK_RULE], tmp_path, substitute={"USER_NAME": PHONE_USER}):
        assert r["answer"] == "not-handled", f"{r['action']} for root: expected not-handled, got {r['answer']}"


def test_lock_rule_does_not_handle_a_unit_action(tmp_path):
    # Even for the phone's account, a unit-management action is not a power action.
    cases = [case("org.freedesktop.systemd1.manage-units", {"user": PHONE_USER, "session": {"id": "1"}},
                  spawn_answer="yes")]
    for r in run_rules(cases, [LOCK_RULE], tmp_path, substitute={"USER_NAME": PHONE_USER}):
        assert r["answer"] == "not-handled", f"{r['action']}: expected not-handled, got {r['answer']}"


def test_lock_rule_control_inhibit_block_sleep_is_not_handled(tmp_path):
    # The item-2 control for the lock rule: inhibit-block-sleep is not handled, and
    # spawn is not called for it. (tsk-f3kbea round 2 item 2.)
    cases = [case("org.freedesktop.login1.inhibit-block-sleep",
                  {"user": PHONE_USER, "session": {"id": "1"}}, spawn_answer="yes")]
    for r in run_rules(cases, [LOCK_RULE], tmp_path, substitute={"USER_NAME": PHONE_USER}):
        assert r["answer"] == "not-handled", f"{r['action']}: expected not-handled, got {r['answer']}"


# ---- round 3 (msg 17842 BUILD 1-2): empty subject.session -> seat0 resolution ----
#
# A launcher-started process (systemd-run --user --scope) lives under
# user@UID.service, not in the login session, so polkit gives an empty
# subject.session. The rule then asks logind for the account's OWN seat0
# session (NOT the Display session, which can be an ssh login) and uses its
# LockedHint. The default stands only when at least one session is on seat0 AND
# every seat0 session says LockedHint=no. Everything unclear stays NO.
#
# The empty-session path makes several spawn calls: first show-user -p Sessions,
# then one show-session per id. The harness answers them from a list.

SEAT0_NO = "Seat=seat0\nLockedHint=no"
SEAT0_YES = "Seat=seat0\nLockedHint=yes"
SSH_NO = "Seat=\nLockedHint=no"


def _empty_session_case(action="org.freedesktop.login1.reboot", spawn_answers=None,
                        spawn_throws=False):
    return case(action, {"user": PHONE_USER, "session": ""},
                spawn_answers=spawn_answers, spawn_throws=spawn_throws)


def test_lock_rule_empty_session_with_seat0_unlocked_is_not_handled(tmp_path):
    # One session, on seat0, hint no: the default stands. (BUILD 2 case 1.)
    cases = [_empty_session_case(spawn_answers=["224", SEAT0_NO])]
    for r in run_rules(cases, [LOCK_RULE], tmp_path, substitute={"USER_NAME": PHONE_USER}):
        assert r["answer"] == "not-handled", f"expected not-handled, got {r['answer']}"


def test_lock_rule_empty_session_with_seat0_locked_is_refused(tmp_path):
    # One session, on seat0, hint yes: refuse. (BUILD 2 case 2.)
    cases = [_empty_session_case(spawn_answers=["224", SEAT0_YES])]
    for r in run_rules(cases, [LOCK_RULE], tmp_path, substitute={"USER_NAME": PHONE_USER}):
        assert r["answer"] == "no", f"expected no, got {r['answer']}"


def test_lock_rule_empty_session_ssh_no_plus_seat0_yes_is_refused(tmp_path):
    # An ssh session (no seat) says no, the seat0 session says yes: refuse. The
    # ssh "no" must not be what decides. (BUILD 2 case 3, order ssh-then-seat0.)
    cases = [_empty_session_case(spawn_answers=["232 224", SSH_NO, SEAT0_YES])]
    for r in run_rules(cases, [LOCK_RULE], tmp_path, substitute={"USER_NAME": PHONE_USER}):
        assert r["answer"] == "no", f"expected no, got {r['answer']}"


def test_lock_rule_empty_session_seat0_yes_plus_ssh_no_is_refused(tmp_path):
    # Same, the other order: seat0 first, ssh second. (BUILD 2 case 3, both orders.)
    cases = [_empty_session_case(spawn_answers=["224 232", SEAT0_YES, SSH_NO])]
    for r in run_rules(cases, [LOCK_RULE], tmp_path, substitute={"USER_NAME": PHONE_USER}):
        assert r["answer"] == "no", f"expected no, got {r['answer']}"


def test_lock_rule_empty_session_only_ssh_is_refused(tmp_path):
    # No seat0 session at all (only an ssh session): refuse. (BUILD 2 case 4.)
    cases = [_empty_session_case(spawn_answers=["232", SSH_NO])]
    for r in run_rules(cases, [LOCK_RULE], tmp_path, substitute={"USER_NAME": PHONE_USER}):
        assert r["answer"] == "no", f"expected no, got {r['answer']}"


def test_lock_rule_empty_session_two_seat0_one_locked_is_refused(tmp_path):
    # Two seat0 sessions, one locked: refuse. (BUILD 2 case 5.)
    cases = [_empty_session_case(spawn_answers=["224 225", SEAT0_NO, SEAT0_YES])]
    for r in run_rules(cases, [LOCK_RULE], tmp_path, substitute={"USER_NAME": PHONE_USER}):
        assert r["answer"] == "no", f"expected no, got {r['answer']}"


def test_lock_rule_empty_session_spawn_error_is_refused(tmp_path):
    # show-user throws: refuse. (BUILD 2 case 6.)
    cases = [_empty_session_case(spawn_throws=True)]
    for r in run_rules(cases, [LOCK_RULE], tmp_path, substitute={"USER_NAME": PHONE_USER}):
        assert r["answer"] == "no", f"expected no, got {r['answer']}"


def test_lock_rule_empty_session_odd_id_is_refused(tmp_path):
    # An id that is not alphanumeric: refuse. (BUILD 2 case 6.)
    cases = [_empty_session_case(spawn_answers=["../etc/passwd", SEAT0_NO])]
    for r in run_rules(cases, [LOCK_RULE], tmp_path, substitute={"USER_NAME": PHONE_USER}):
        assert r["answer"] == "no", f"expected no, got {r['answer']}"


def test_lock_rule_empty_session_seventeen_ids_is_refused(tmp_path):
    # More than 16 ids: refuse (the bound). (BUILD 2 case 6.)
    ids = " ".join(str(n) for n in range(1, 18))
    cases = [_empty_session_case(spawn_answers=[ids])]
    for r in run_rules(cases, [LOCK_RULE], tmp_path, substitute={"USER_NAME": PHONE_USER}):
        assert r["answer"] == "no", f"expected no, got {r['answer']}"


def test_lock_rule_empty_session_missing_key_is_refused(tmp_path):
    # A show-session answer with no LockedHint key: refuse. (BUILD 2 case 6.)
    cases = [_empty_session_case(spawn_answers=["224", "Seat=seat0"])]
    for r in run_rules(cases, [LOCK_RULE], tmp_path, substitute={"USER_NAME": PHONE_USER}):
        assert r["answer"] == "no", f"expected no, got {r['answer']}"


def test_lock_rule_empty_session_doubled_key_is_refused(tmp_path):
    # A show-session answer with LockedHint twice: refuse (a doubled key is odd).
    cases = [_empty_session_case(spawn_answers=["224", "Seat=seat0\nLockedHint=no\nLockedHint=yes"])]
    for r in run_rules(cases, [LOCK_RULE], tmp_path, substitute={"USER_NAME": PHONE_USER}):
        assert r["answer"] == "no", f"expected no, got {r['answer']}"


def test_lock_rule_empty_session_no_sessions_at_all_is_refused(tmp_path):
    # show-user answers empty (no sessions): refuse.
    cases = [_empty_session_case(spawn_answers=[""])]
    for r in run_rules(cases, [LOCK_RULE], tmp_path, substitute={"USER_NAME": PHONE_USER}):
        assert r["answer"] == "no", f"expected no, got {r['answer']}"

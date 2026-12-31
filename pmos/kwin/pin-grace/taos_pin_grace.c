/* Single setuid-root helper for taOS Phone PIN Grace Record (tsk-mxpykp).
 *
 * Subcommands:
 *   taos-pin-grace clear [uid]     - unlink grace record (no PIN required)
 *   taos-pin-grace record          - verify PIN on stdin via PAM, write record
 *   taos-pin-grace set <seconds>   - shorten without PIN; lengthen needs PIN on stdin
 *   taos-pin-grace status          - read-only active check for caller's UID
 *
 * Design invariants (rev 3 / 18294):
 * - Setuid hygiene first: clearenv(), umask(0077), RLIMIT_CORE=0,
 *   PR_SET_DUMPABLE=0, close all FDs >= 3, alarm(1) hard bound.
 * - Fixed absolute paths only, O_NOFOLLOW|O_CLOEXEC, zero shell calls.
 * - Non-blocking per-UID flock + CLOCK_BOOTTIME next_try_allowed_at_ns counted
 *   UP BEFORE PAM check, reset only on PAM success; zero sleeping.
 * - Candidate PIN read from stdin (max 128 bytes) and wiped with explicit_bzero
 *   on every exit path.
 */
#define _GNU_SOURCE

#include "pin_grace_parse.h"

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <pwd.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#if defined(__has_include)
#  if __has_include(<security/pam_appl.h>)
#    include <security/pam_appl.h>
#    define TAOS_HAVE_PAM_HEADER 1
#  endif
#endif

#ifndef TAOS_HAVE_PAM_HEADER
/* Minimal Linux-PAM ABI declarations when libpam0g-dev headers are absent. */
typedef struct pam_handle pam_handle_t;
struct pam_message {
    int msg_style;
    const char *msg;
};
struct pam_response {
    char *resp;
    int resp_retcode;
};
struct pam_conv {
    int (*conv)(int num_msg, const struct pam_message **msg,
                struct pam_response **resp, void *appdata_ptr);
    void *appdata_ptr;
};
#define PAM_SUCCESS            0
#define PAM_CONV_ERR           19
#define PAM_PROMPT_ECHO_OFF    1
#define PAM_PROMPT_ECHO_ON     2
#define PAM_ERROR_MSG          3
#define PAM_TEXT_INFO          4
extern int pam_start(const char *service_name, const char *user,
                     const struct pam_conv *pam_conversation,
                     pam_handle_t **pamh);
extern int pam_authenticate(pam_handle_t *pamh, int flags);
extern int pam_acct_mgmt(pam_handle_t *pamh, int flags);
extern int pam_end(pam_handle_t *pamh, int pam_status);
#endif

#define PIN_MAX_BYTES 128

/* Production fixed absolute paths (overridable ONLY in test builds compiled
 * with -DTAOS_PIN_GRACE_TEST_HOOKS; production binary has zero env overrides).
 */
#ifndef TAOS_PIN_GRACE_TEST_HOOKS
static const char *path_run_dir(void)     { return "/run/taos-pin-grace"; }
static const char *path_var_dir(void)     { return "/var/lib/taos-pin-grace"; }
static const char *path_user_file(void)   { return "/etc/taos-pin-grace-user"; }
static const char *path_boot_id(void)     { return "/proc/sys/kernel/random/boot_id"; }
static const char *path_seat0(void)       { return "/run/systemd/seats/seat0"; }
static uid_t expected_file_owner(void)    { return 0; }
#else
static char g_test_run_dir[PATH_MAX];
static char g_test_var_dir[PATH_MAX];
static char g_test_user_file[PATH_MAX];
static char g_test_boot_id[PATH_MAX];
static char g_test_seat0[PATH_MAX];
static char g_test_expect_pin[PIN_MAX_BYTES + 1];
static int  g_test_has_expect_pin = 0;
static uint64_t g_test_now_ns = 0;
static int  g_test_has_now_ns = 0;
static uid_t g_test_owner_uid = 0;
static int  g_test_dump_hygiene = 0;
static int  g_test_hang_s = 0;

static void init_test_hooks_before_clearenv(void) {
    const char *v;
    g_test_owner_uid = geteuid();
    if ((v = getenv("TAOS_TEST_RUN_DIR")) != NULL)
        snprintf(g_test_run_dir, sizeof(g_test_run_dir), "%s", v);
    if ((v = getenv("TAOS_TEST_VAR_DIR")) != NULL)
        snprintf(g_test_var_dir, sizeof(g_test_var_dir), "%s", v);
    if ((v = getenv("TAOS_TEST_USER_FILE")) != NULL)
        snprintf(g_test_user_file, sizeof(g_test_user_file), "%s", v);
    if ((v = getenv("TAOS_TEST_BOOT_ID")) != NULL)
        snprintf(g_test_boot_id, sizeof(g_test_boot_id), "%s", v);
    if ((v = getenv("TAOS_TEST_SEAT0")) != NULL)
        snprintf(g_test_seat0, sizeof(g_test_seat0), "%s", v);
    if ((v = getenv("TAOS_TEST_EXPECT_PIN")) != NULL) {
        snprintf(g_test_expect_pin, sizeof(g_test_expect_pin), "%s", v);
        g_test_has_expect_pin = 1;
    }
    if ((v = getenv("TAOS_TEST_NOW_NS")) != NULL) {
        g_test_now_ns = strtoull(v, NULL, 10);
        g_test_has_now_ns = 1;
    }
    if ((v = getenv("TAOS_TEST_DUMP_HYGIENE")) != NULL && v[0] == '1') {
        g_test_dump_hygiene = 1;
    }
    if ((v = getenv("TAOS_TEST_HANG_S")) != NULL) {
        g_test_hang_s = atoi(v);
    }
}

static const char *path_run_dir(void)     { return g_test_run_dir[0] ? g_test_run_dir : "/run/taos-pin-grace"; }
static const char *path_var_dir(void)     { return g_test_var_dir[0] ? g_test_var_dir : "/var/lib/taos-pin-grace"; }
static const char *path_user_file(void)   { return g_test_user_file[0] ? g_test_user_file : "/etc/taos-pin-grace-user"; }
static const char *path_boot_id(void)     { return g_test_boot_id[0] ? g_test_boot_id : "/proc/sys/kernel/random/boot_id"; }
static const char *path_seat0(void)       { return g_test_seat0[0] ? g_test_seat0 : "/run/systemd/seats/seat0"; }
static uid_t expected_file_owner(void)    { return g_test_owner_uid; }
#endif

static void secure_wipe(void *p, size_t n) {
    if (!p || n == 0) return;
    explicit_bzero(p, n);
}

static void on_sigalrm(int sig) {
    (void)sig;
    _exit(124);
}

static void close_foreign_fds(void) {
#if defined(__linux__) && defined(__GLIBC__)
    /* close_range(3, ~0U, 0) is fast and atomic on Linux >= 5.9. */
    if (close_range(3U, ~0U, 0U) == 0) {
        return;
    }
#endif
    long maxfd = sysconf(_SC_OPEN_MAX);
    if (maxfd < 3 || maxfd > 65536) {
        maxfd = 4096;
    }
    for (int fd = 3; fd < (int)maxfd; fd++) {
        (void)close(fd);
    }
}

/* Mandatory setuid hygiene (point 5 of 18294). */
static void pin_grace_harden(void) {
    /* 1. Clear environment first. */
    (void)clearenv();
    /* 2. Restrictive umask. */
    (void)umask(0077);
    /* 3. Disable core dumps. */
    struct rlimit rl = {0, 0};
    (void)setrlimit(RLIMIT_CORE, &rl);
    (void)prctl(PR_SET_DUMPABLE, 0, 0, 0, 0);
    /* 4. Close every foreign file descriptor >= 3. */
    close_foreign_fds();
    /* 5. Hard 1-second execution bound so unlock never waits behind helper. */
    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = on_sigalrm;
    sigemptyset(&sa.sa_mask);
    (void)sigaction(SIGALRM, &sa, NULL);
    (void)alarm(1);
}

static int get_boottime_ns(uint64_t *out) {
#ifdef TAOS_PIN_GRACE_TEST_HOOKS
    if (g_test_has_now_ns) {
        *out = g_test_now_ns;
        return 0;
    }
#endif
    struct timespec ts;
    if (clock_gettime(CLOCK_BOOTTIME, &ts) != 0 || ts.tv_sec < 0 || ts.tv_nsec < 0) {
        return -1;
    }
    *out = (uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec;
    return 0;
}

static int read_small_file(const char *path, char *buf, size_t cap, size_t *len_out) {
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) return -1;
    size_t total = 0;
    while (total + 1 < cap) {
        ssize_t n = read(fd, buf + total, cap - 1 - total);
        if (n < 0) {
            if (errno == EINTR) continue;
            close(fd);
            return -1;
        }
        if (n == 0) break;
        total += (size_t)n;
    }
    close(fd);
    buf[total] = '\0';
    if (len_out) *len_out = total;
    return 0;
}

static int read_boot_id(char *out, size_t cap) {
    char buf[128];
    size_t len = 0;
    if (read_small_file(path_boot_id(), buf, sizeof(buf), &len) != 0) {
        return -1;
    }
    while (len > 0 && (buf[len - 1] == '\n' || buf[len - 1] == '\r')) {
        buf[--len] = '\0';
    }
    if (len == 0 || len >= cap) return -1;
    memcpy(out, buf, len + 1);
    return 0;
}

static int read_seat0_active_session(char *out, size_t cap) {
    char buf[2048];
    size_t len = 0;
    if (read_small_file(path_seat0(), buf, sizeof(buf), &len) != 0) {
        return -1;
    }
    const char *p = buf;
    while (*p) {
        const char *nl = strchr(p, '\n');
        size_t llen = nl ? (size_t)(nl - p) : strlen(p);
        if (llen > 7 && memcmp(p, "ACTIVE=", 7) == 0) {
            size_t vlen = llen - 7;
            if (vlen > 0 && vlen < cap) {
                memcpy(out, p + 7, vlen);
                out[vlen] = '\0';
                return 0;
            }
            return -1;
        }
        if (!nl) break;
        p = nl + 1;
    }
    return -1;
}

/* Read allowed phone session username from root-owned /etc/taos-pin-grace-user
 * and verify caller_uid matches it (unless caller is root for clear).
 */
static int read_allowed_user(char *uname_out, size_t uname_cap, uid_t *uid_out) {
    int fd = open(path_user_file(), O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) return -1;
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) ||
        st.st_uid != expected_file_owner() || (st.st_mode & 0022) != 0 ||
        st.st_size <= 0 || st.st_size > 128) {
        close(fd);
        return -1;
    }
    char buf[130];
    ssize_t n = read(fd, buf, sizeof(buf) - 1);
    close(fd);
    if (n <= 0) return -1;
    buf[n] = '\0';
    while (n > 0 && (buf[n - 1] == '\n' || buf[n - 1] == '\r')) {
        buf[--n] = '\0';
    }
    if (n <= 0 || (size_t)n >= uname_cap) return -1;
    struct passwd *pw = getpwnam(buf);
    if (!pw) return -1;
    memcpy(uname_out, buf, (size_t)n + 1);
    *uid_out = pw->pw_uid;
    return 0;
}

static int open_safe_dir(const char *path) {
    int fd = open(path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) return -1;
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISDIR(st.st_mode) ||
        st.st_uid != expected_file_owner() || (st.st_mode & 0022) != 0) {
        close(fd);
        return -1;
    }
    return fd;
}

static int atomic_write_at(int dirfd, const char *target_name,
                           const char *data, size_t len, mode_t mode) {
    char tmp_name[128];
    int n = snprintf(tmp_name, sizeof(tmp_name), ".%s.tmp.%ld",
                     target_name, (long)getpid());
    if (n <= 0 || (size_t)n >= sizeof(tmp_name)) return -1;

    (void)unlinkat(dirfd, tmp_name, 0);
    int fd = openat(dirfd, tmp_name,
                    O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC,
                    0600);
    if (fd < 0) return -1;

    size_t off = 0;
    while (off < len) {
        ssize_t w = write(fd, data + off, len - off);
        if (w < 0) {
            if (errno == EINTR) continue;
            close(fd);
            (void)unlinkat(dirfd, tmp_name, 0);
            return -1;
        }
        off += (size_t)w;
    }
    if (fchmod(fd, mode) != 0 || fsync(fd) != 0) {
        close(fd);
        (void)unlinkat(dirfd, tmp_name, 0);
        return -1;
    }
    if (close(fd) != 0) {
        (void)unlinkat(dirfd, tmp_name, 0);
        return -1;
    }
    if (renameat(dirfd, tmp_name, dirfd, target_name) != 0) {
        (void)unlinkat(dirfd, tmp_name, 0);
        return -1;
    }
    (void)fsync(dirfd);
    return 0;
}

/* Read candidate PIN from stdin (bounded to PIN_MAX_BYTES). */
static int read_pin_stdin(char *pin_out, size_t cap) {
    if (cap < PIN_MAX_BYTES + 1) return -1;
    size_t total = 0;
    while (total < PIN_MAX_BYTES) {
        ssize_t n = read(STDIN_FILENO, pin_out + total, PIN_MAX_BYTES - total);
        if (n < 0) {
            if (errno == EINTR) continue;
            secure_wipe(pin_out, cap);
            return -1;
        }
        if (n == 0) break;
        total += (size_t)n;
    }
    pin_out[total] = '\0';
    /* pam_exec expose_authtok terminates the token with NUL; interactive/pipe
     * callers may append \r or \n. Strip trailing NUL/CR/LF.
     */
    while (total > 0 &&
           (pin_out[total - 1] == '\0' || pin_out[total - 1] == '\n' ||
            pin_out[total - 1] == '\r')) {
        pin_out[--total] = '\0';
    }
    if (total == 0) {
        secure_wipe(pin_out, cap);
        return -1;
    }
    return 0;
}

static int pam_pin_conv(int num_msg, const struct pam_message **msg,
                        struct pam_response **resp, void *appdata_ptr) {
    if (num_msg <= 0 || !msg || !resp || !appdata_ptr) {
        return PAM_CONV_ERR;
    }
    const char *pin = (const char *)appdata_ptr;
    struct pam_response *reply = calloc((size_t)num_msg, sizeof(*reply));
    if (!reply) return PAM_CONV_ERR;

    for (int i = 0; i < num_msg; i++) {
        switch (msg[i]->msg_style) {
            case PAM_PROMPT_ECHO_OFF:
            case PAM_PROMPT_ECHO_ON:
                reply[i].resp = strdup(pin);
                if (!reply[i].resp) {
                    for (int j = 0; j < i; j++) {
                        if (reply[j].resp) {
                            secure_wipe(reply[j].resp, strlen(reply[j].resp));
                            free(reply[j].resp);
                        }
                    }
                    free(reply);
                    return PAM_CONV_ERR;
                }
                break;
            case PAM_ERROR_MSG:
            case PAM_TEXT_INFO:
                reply[i].resp = NULL;
                break;
            default:
                for (int j = 0; j < i; j++) {
                    if (reply[j].resp) {
                        secure_wipe(reply[j].resp, strlen(reply[j].resp));
                        free(reply[j].resp);
                    }
                }
                free(reply);
                return PAM_CONV_ERR;
        }
    }
    *resp = reply;
    return PAM_SUCCESS;
}

static int verify_pin_pam(const char *username, const char *pin) {
#ifdef TAOS_PIN_GRACE_TEST_HOOKS
    if (g_test_has_expect_pin) {
        size_t a = strlen(pin);
        size_t b = strlen(g_test_expect_pin);
        unsigned char diff = (a != b) ? 1U : 0U;
        size_t n = a < b ? a : b;
        for (size_t i = 0; i < n; i++) {
            diff |= (unsigned char)(pin[i] ^ g_test_expect_pin[i]);
        }
        return diff == 0U ? 0 : -1;
    }
#endif
    struct pam_conv conv = { pam_pin_conv, (void *)pin };
    pam_handle_t *pamh = NULL;
    int rc = pam_start("taos-pin-grace", username, &conv, &pamh);
    if (rc != PAM_SUCCESS || !pamh) {
        if (pamh) (void)pam_end(pamh, rc);
        return -1;
    }
    rc = pam_authenticate(pamh, 0);
    if (rc == PAM_SUCCESS) {
        rc = pam_acct_mgmt(pamh, 0);
    }
    (void)pam_end(pamh, rc);
    return rc == PAM_SUCCESS ? 0 : -1;
}

static int read_rate_file(int run_dirfd, const char *rate_name,
                          struct pin_grace_rate *out) {
    memset(out, 0, sizeof(*out));
    int fd = openat(run_dirfd, rate_name, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) {
        if (errno == ENOENT) return 0;
        return -1;
    }
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) ||
        st.st_uid != expected_file_owner() || (st.st_mode & 0077) != 0 ||
        st.st_size <= 0 || st.st_size > PIN_GRACE_MAX_RATE_BYTES) {
        close(fd);
        return -1;
    }
    char buf[PIN_GRACE_MAX_RATE_BYTES + 2];
    ssize_t n = read(fd, buf, sizeof(buf) - 1);
    close(fd);
    if (n <= 0) return -1;
    return pin_grace_parse_rate_buf(buf, (size_t)n, out);
}

static int write_rate_file(int run_dirfd, const char *rate_name,
                           const struct pin_grace_rate *rate) {
    char buf[PIN_GRACE_MAX_RATE_BYTES + 2];
    int n = pin_grace_format_rate_buf(rate, buf, sizeof(buf));
    if (n <= 0) return -1;
    return atomic_write_at(run_dirfd, rate_name, buf, (size_t)n, 0600);
}

/* Shared non-blocking lock + count-up-before-check + PAM verification.
 * Returns 0 on verified PIN (with rate state reset), -1 otherwise.
 * Never sleeps; on lock contention or active backoff returns -1 immediately.
 */
static int check_pin_rate_limited(int run_dirfd, uid_t uid,
                                  const char *username, const char *pin,
                                  uint64_t *now_ns_out) {
    char lock_name[64], rate_name[64];
    snprintf(lock_name, sizeof(lock_name), "%u.lock", (unsigned)uid);
    snprintf(rate_name, sizeof(rate_name), "%u.rate", (unsigned)uid);

    int lock_fd = openat(run_dirfd, lock_name,
                         O_RDWR | O_CREAT | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (lock_fd < 0) return -1;
    struct stat lst;
    if (fstat(lock_fd, &lst) != 0 || !S_ISREG(lst.st_mode) ||
        lst.st_uid != expected_file_owner()) {
        close(lock_fd);
        return -1;
    }
    if (flock(lock_fd, LOCK_EX | LOCK_NB) != 0) {
        /* Another helper is already running for this UID: refuse at once. */
        close(lock_fd);
        return -1;
    }

    uint64_t now_ns = 0;
    if (get_boottime_ns(&now_ns) != 0) {
        close(lock_fd);
        return -1;
    }
    if (now_ns_out) *now_ns_out = now_ns;

    struct pin_grace_rate cur_rate, bumped_rate;
    if (read_rate_file(run_dirfd, rate_name, &cur_rate) != 0) {
        /* Corrupted rate file: fail closed without resetting. */
        close(lock_fd);
        return -1;
    }
    if (!pin_grace_rate_check_and_bump(now_ns, &cur_rate, &bumped_rate)) {
        /* Still inside backoff window: return immediately without checking PAM. */
        close(lock_fd);
        return -1;
    }
    /* Count UP BEFORE calling PAM so killing the process cannot evade backoff. */
    if (write_rate_file(run_dirfd, rate_name, &bumped_rate) != 0) {
        close(lock_fd);
        return -1;
    }

    int ok = (verify_pin_pam(username, pin) == 0);
    if (ok) {
        struct pin_grace_rate zero_rate = {0, 0};
        (void)write_rate_file(run_dirfd, rate_name, &zero_rate);
    }
    close(lock_fd);
    return ok ? 0 : -1;
}

static int cmd_clear(int argc, char **argv) {
    char uname[128];
    uid_t allowed_uid = 0;
    if (read_allowed_user(uname, sizeof(uname), &allowed_uid) != 0) {
        return 1;
    }
    uid_t caller = getuid();
    uid_t target_uid = allowed_uid;
    if (caller == 0 && argc >= 3) {
        char *end = NULL;
        unsigned long v = strtoul(argv[2], &end, 10);
        if (!end || *end != '\0' || v > UINT32_MAX) return 1;
        target_uid = (uid_t)v;
    } else if (caller != 0 && caller != allowed_uid) {
        return 1;
    }
    int run_dirfd = open_safe_dir(path_run_dir());
    if (run_dirfd < 0) return 1;
    char rec_name[64];
    snprintf(rec_name, sizeof(rec_name), "%u", (unsigned)target_uid);
    int rc = unlinkat(run_dirfd, rec_name, 0);
    int err = errno;
    close(run_dirfd);
    return (rc == 0 || err == ENOENT) ? 0 : 1;
}

static int cmd_record(void) {
    char uname[128];
    uid_t allowed_uid = 0;
    if (read_allowed_user(uname, sizeof(uname), &allowed_uid) != 0) {
        return 1;
    }
    uid_t caller = getuid();
    if (caller != allowed_uid) {
        return 1;
    }
    int run_dirfd = open_safe_dir(path_run_dir());
    if (run_dirfd < 0) return 1;

    char rec_name[64];
    snprintf(rec_name, sizeof(rec_name), "%u", (unsigned)caller);

    char pin[PIN_MAX_BYTES + 1];
    memset(pin, 0, sizeof(pin));
    if (read_pin_stdin(pin, sizeof(pin)) != 0) {
        (void)unlinkat(run_dirfd, rec_name, 0);
        close(run_dirfd);
        return 1;
    }

    uint64_t now_ns = 0;
    int verified = check_pin_rate_limited(run_dirfd, caller, uname, pin, &now_ns);
    secure_wipe(pin, sizeof(pin));
    if (verified != 0) {
        (void)unlinkat(run_dirfd, rec_name, 0);
        close(run_dirfd);
        return 1;
    }

    struct pin_grace_record rec;
    memset(&rec, 0, sizeof(rec));
    rec.version = 1U;
    rec.uid = (uint32_t)caller;
    rec.boottime_ns = now_ns;
    if (read_boot_id(rec.boot_id, sizeof(rec.boot_id)) != 0 ||
        read_seat0_active_session(rec.session_id, sizeof(rec.session_id)) != 0) {
        (void)unlinkat(run_dirfd, rec_name, 0);
        close(run_dirfd);
        return 1;
    }
    char out_buf[PIN_GRACE_MAX_RECORD_BYTES + 2];
    int n = pin_grace_format_record_buf(&rec, out_buf, sizeof(out_buf));
    if (n <= 0 || atomic_write_at(run_dirfd, rec_name, out_buf, (size_t)n, 0644) != 0) {
        close(run_dirfd);
        return 1;
    }
    close(run_dirfd);
    return 0;
}

static int cmd_set(int argc, char **argv) {
    if (argc != 3) return 1;
    char *end = NULL;
    unsigned long req = strtoul(argv[2], &end, 10);
    if (!end || *end != '\0' || req > UINT32_MAX ||
        !pin_grace_allowlisted_seconds((uint32_t)req)) {
        return 1;
    }
    uint32_t new_sec = (uint32_t)req;

    char uname[128];
    uid_t allowed_uid = 0;
    if (read_allowed_user(uname, sizeof(uname), &allowed_uid) != 0) {
        return 1;
    }
    uid_t caller = getuid();
    if (caller != allowed_uid) {
        return 1;
    }

    int var_dirfd = open_safe_dir(path_var_dir());
    if (var_dirfd < 0) return 1;

    char conf_name[64];
    snprintf(conf_name, sizeof(conf_name), "%u.conf", (unsigned)caller);
    uint32_t cur_sec = 0;
    (void)pin_grace_read_config_fd(var_dirfd, conf_name, expected_file_owner(), &cur_sec);

    if (new_sec > cur_sec) {
        int run_dirfd = open_safe_dir(path_run_dir());
        if (run_dirfd < 0) {
            close(var_dirfd);
            return 1;
        }
        char pin[PIN_MAX_BYTES + 1];
        memset(pin, 0, sizeof(pin));
        if (read_pin_stdin(pin, sizeof(pin)) != 0) {
            close(run_dirfd);
            close(var_dirfd);
            return 1;
        }
        int verified = check_pin_rate_limited(run_dirfd, caller, uname, pin, NULL);
        secure_wipe(pin, sizeof(pin));
        close(run_dirfd);
        if (verified != 0) {
            close(var_dirfd);
            return 1;
        }
    }

    char buf[PIN_GRACE_MAX_CONFIG_BYTES + 2];
    int n = pin_grace_format_config_buf(new_sec, buf, sizeof(buf));
    if (n <= 0 || atomic_write_at(var_dirfd, conf_name, buf, (size_t)n, 0644) != 0) {
        close(var_dirfd);
        return 1;
    }
    close(var_dirfd);

    /* Setting Always (0) also clears any active grace record immediately. */
    if (new_sec == 0U) {
        int run_dirfd = open_safe_dir(path_run_dir());
        if (run_dirfd >= 0) {
            char rec_name[64];
            snprintf(rec_name, sizeof(rec_name), "%u", (unsigned)caller);
            (void)unlinkat(run_dirfd, rec_name, 0);
            close(run_dirfd);
        }
    }
    return 0;
}

static int cmd_status(void) {
    uid_t caller = getuid();
    uint32_t grace_sec = 0;
    int var_dirfd = open_safe_dir(path_var_dir());
    if (var_dirfd >= 0) {
        char conf_name[64];
        snprintf(conf_name, sizeof(conf_name), "%u.conf", (unsigned)caller);
        (void)pin_grace_read_config_fd(var_dirfd, conf_name, expected_file_owner(), &grace_sec);
        close(var_dirfd);
    }

    int active = 0;
    uint64_t remaining_ns = 0;
    char cur_boot[PIN_GRACE_MAX_ID_LEN];
    char cur_session[PIN_GRACE_MAX_ID_LEN];
    uint64_t now_ns = 0;
    int run_dirfd = open_safe_dir(path_run_dir());
    if (run_dirfd >= 0 &&
        read_boot_id(cur_boot, sizeof(cur_boot)) == 0 &&
        read_seat0_active_session(cur_session, sizeof(cur_session)) == 0 &&
        get_boottime_ns(&now_ns) == 0) {
        char rec_name[64];
        snprintf(rec_name, sizeof(rec_name), "%u", (unsigned)caller);
        struct pin_grace_record rec;
        if (pin_grace_read_record_fd(run_dirfd, rec_name, expected_file_owner(), &rec) == 0) {
            active = pin_grace_is_active(&rec, caller, cur_boot, cur_session,
                                         now_ns, grace_sec, &remaining_ns);
        }
    }
    if (run_dirfd >= 0) close(run_dirfd);
    printf("active=%d\ngrace_seconds=%u\nremaining_ns=%llu\n",
           active, (unsigned)grace_sec, (unsigned long long)remaining_ns);
    return active ? 0 : 1;
}

int main(int argc, char **argv) {
#ifdef TAOS_PIN_GRACE_TEST_HOOKS
    init_test_hooks_before_clearenv();
#endif
    pin_grace_harden();

#ifdef TAOS_PIN_GRACE_TEST_HOOKS
    if (g_test_hang_s > 0) {
        /* Test helper to prove alarm(1) terminates a hung run. */
        pause();
        return 0;
    }
    if (g_test_dump_hygiene) {
        extern char **environ;
        int env_count = 0;
        if (environ) {
            while (environ[env_count]) env_count++;
        }
        struct rlimit rl = {1, 1};
        (void)getrlimit(RLIMIT_CORE, &rl);
        int dumpable = prctl(PR_GET_DUMPABLE, 0, 0, 0, 0);
        mode_t prev_mask = umask(0077);
        (void)umask(prev_mask);
        int open_foreign = 0;
        for (int fd = 3; fd < 64; fd++) {
            if (fcntl(fd, F_GETFD) != -1) open_foreign++;
        }
        printf("env=%d core=%llu dumpable=%d umask=%04o foreign_fds=%d\n",
               env_count, (unsigned long long)rl.rlim_cur, dumpable,
               (unsigned)prev_mask, open_foreign);
        return 0;
    }
#endif

    if (argc < 2) return 1;
    if (strcmp(argv[1], "clear") == 0)  return cmd_clear(argc, argv);
    if (strcmp(argv[1], "record") == 0) return cmd_record();
    if (strcmp(argv[1], "set") == 0)    return cmd_set(argc, argv);
    if (strcmp(argv[1], "status") == 0) return cmd_status();
    return 1;
}

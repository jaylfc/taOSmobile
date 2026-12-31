/* Unit, setuid-hygiene, rate-limit, and end-to-end tests for taos-pin-grace. */
#define _GNU_SOURCE

#include "pin_grace_parse.h"

#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <pwd.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static int g_pass = 0;

#define CHECK(expr) do { \
    if (!(expr)) { \
        fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #expr); \
        exit(1); \
    } \
    g_pass++; \
} while (0)

static void write_file_mode(const char *path, const char *data, size_t len, mode_t mode) {
    (void)unlink(path);
    int fd = open(path, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
    CHECK(fd >= 0);
    size_t off = 0;
    while (off < len) {
        ssize_t n = write(fd, data + off, len - off);
        CHECK(n > 0);
        off += (size_t)n;
    }
    CHECK(fchmod(fd, mode) == 0);
    CHECK(close(fd) == 0);
}

static void test_parser_buffers(void) {
    struct pin_grace_record rec;
    const char *good =
        "version=1\n"
        "uid=10000\n"
        "boot_id=550e8400-e29b-41d4-a716-446655440000\n"
        "session_id=c2\n"
        "boottime_ns=100000000000\n";
    CHECK(pin_grace_parse_record_buf(good, strlen(good), &rec) == 0);
    CHECK(rec.version == 1U);
    CHECK(rec.uid == 10000U);
    CHECK(strcmp(rec.boot_id, "550e8400-e29b-41d4-a716-446655440000") == 0);
    CHECK(strcmp(rec.session_id, "c2") == 0);
    CHECK(rec.boottime_ns == 100000000000ULL);

    /* Round-trip format */
    char formatted[PIN_GRACE_MAX_RECORD_BYTES + 2];
    int flen = pin_grace_format_record_buf(&rec, formatted, sizeof(formatted));
    CHECK(flen > 0);
    struct pin_grace_record rec2;
    CHECK(pin_grace_parse_record_buf(formatted, (size_t)flen, &rec2) == 0);
    CHECK(rec2.boottime_ns == rec.boottime_ns);

    /* Missing key */
    const char *missing =
        "version=1\nuid=10000\nboot_id=abc-123\nboottime_ns=100\n";
    CHECK(pin_grace_parse_record_buf(missing, strlen(missing), &rec) == -1);

    /* Duplicate key */
    const char *dup =
        "version=1\nversion=1\nuid=10000\nboot_id=abc-123\nsession_id=1\nboottime_ns=100\n";
    CHECK(pin_grace_parse_record_buf(dup, strlen(dup), &rec) == -1);

    /* Unknown key */
    const char *unk =
        "version=1\nuid=10000\nboot_id=abc-123\nsession_id=1\nboottime_ns=100\nextra=1\n";
    CHECK(pin_grace_parse_record_buf(unk, strlen(unk), &rec) == -1);

    /* Bad version */
    const char *badver =
        "version=2\nuid=10000\nboot_id=abc-123\nsession_id=1\nboottime_ns=100\n";
    CHECK(pin_grace_parse_record_buf(badver, strlen(badver), &rec) == -1);

    /* Bad session_id (non-alnum) */
    const char *badsess =
        "version=1\nuid=10000\nboot_id=abc-123\nsession_id=c2;rm\nboottime_ns=100\n";
    CHECK(pin_grace_parse_record_buf(badsess, strlen(badsess), &rec) == -1);

    /* Embedded NUL */
    char nulbuf[128];
    memcpy(nulbuf, good, strlen(good));
    nulbuf[10] = '\0';
    CHECK(pin_grace_parse_record_buf(nulbuf, strlen(good), &rec) == -1);

    /* Oversized (>512 bytes) */
    char big[600];
    memset(big, 'a', sizeof(big));
    CHECK(pin_grace_parse_record_buf(big, sizeof(big), &rec) == -1);

    /* Boundary evaluation */
    uint64_t rem = 999;
    uint64_t win = 1800ULL * 1000000000ULL;
    /* Active at window - 1 ns */
    CHECK(pin_grace_is_active(&rec, 10000, rec.boot_id, "c2",
                              rec.boottime_ns + win - 1ULL, 1800, &rem) == 1);
    CHECK(rem == 1ULL);
    /* Expired at exact window */
    CHECK(pin_grace_is_active(&rec, 10000, rec.boot_id, "c2",
                              rec.boottime_ns + win, 1800, &rem) == 0);
    CHECK(rem == 0ULL);
    /* Future timestamp rejected */
    CHECK(pin_grace_is_active(&rec, 10000, rec.boot_id, "c2",
                              rec.boottime_ns - 1ULL, 1800, &rem) == 0);
    /* Wrong uid / boot_id / session_id / non-allowlisted grace_seconds */
    CHECK(pin_grace_is_active(&rec, 10001, rec.boot_id, "c2",
                              rec.boottime_ns + 10, 1800, NULL) == 0);
    CHECK(pin_grace_is_active(&rec, 10000, "other-boot", "c2",
                              rec.boottime_ns + 10, 1800, NULL) == 0);
    CHECK(pin_grace_is_active(&rec, 10000, rec.boot_id, "c3",
                              rec.boottime_ns + 10, 1800, NULL) == 0);
    CHECK(pin_grace_is_active(&rec, 10000, rec.boot_id, "c2",
                              rec.boottime_ns + 10, 0, NULL) == 0);
    CHECK(pin_grace_is_active(&rec, 10000, rec.boot_id, "c2",
                              rec.boottime_ns + 10, 1234, NULL) == 0);
}

static void test_fd_and_config_rules(void) {
    char tmpdir[] = "/tmp/taos-pg-test-XXXXXX";
    CHECK(mkdtemp(tmpdir) != NULL);
    CHECK(chmod(tmpdir, 0755) == 0);
    int dirfd = open(tmpdir, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    CHECK(dirfd >= 0);
    uid_t me = geteuid();

    /* Missing config -> Jay's default 1800 */
    uint32_t sec = 99;
    CHECK(pin_grace_read_config_fd(dirfd, "10000.conf", me, &sec) == 0);
    CHECK(sec == 1800U);

    /* Valid allowlisted values */
    char p[512];
    snprintf(p, sizeof(p), "%s/10000.conf", tmpdir);
    write_file_mode(p, "grace_seconds=900\n", 18, 0644);
    CHECK(pin_grace_read_config_fd(dirfd, "10000.conf", me, &sec) == 0);
    CHECK(sec == 900U);

    /* Non-allowlisted value -> fail closed to 0 */
    write_file_mode(p, "grace_seconds=9999\n", 19, 0644);
    CHECK(pin_grace_read_config_fd(dirfd, "10000.conf", me, &sec) == -1);
    CHECK(sec == 0U);

    /* Malformed trailing junk -> fail closed to 0 */
    write_file_mode(p, "grace_seconds=900\nextra=1\n", 26, 0644);
    CHECK(pin_grace_read_config_fd(dirfd, "10000.conf", me, &sec) == -1);
    CHECK(sec == 0U);

    /* Group-writable config -> fail closed to 0 */
    write_file_mode(p, "grace_seconds=900\n", 18, 0664);
    CHECK(pin_grace_read_config_fd(dirfd, "10000.conf", me, &sec) == -1);
    CHECK(sec == 0U);

    /* Symlink config -> fail closed to 0 */
    char sym[512];
    snprintf(sym, sizeof(sym), "%s/sym.conf", tmpdir);
    write_file_mode(p, "grace_seconds=900\n", 18, 0644);
    CHECK(symlink(p, sym) == 0);
    CHECK(pin_grace_read_config_fd(dirfd, "sym.conf", me, &sec) == -1);
    CHECK(sec == 0U);

    /* Wrong owner -> fail closed */
    CHECK(pin_grace_read_config_fd(dirfd, "10000.conf", me + 1, &sec) == -1);
    CHECK(sec == 0U);

    /* Record file: valid, group-writable rejected, symlink rejected */
    const char *good_rec =
        "version=1\nuid=10000\nboot_id=abc-123\nsession_id=c1\nboottime_ns=500\n";
    char rp[512], rsym[512];
    snprintf(rp, sizeof(rp), "%s/10000", tmpdir);
    snprintf(rsym, sizeof(rsym), "%s/symrec", tmpdir);
    write_file_mode(rp, good_rec, strlen(good_rec), 0644);
    struct pin_grace_record out;
    CHECK(pin_grace_read_record_fd(dirfd, "10000", me, &out) == 0);
    CHECK(out.boottime_ns == 500ULL);
    /* Wrong owner */
    CHECK(pin_grace_read_record_fd(dirfd, "10000", me + 1, &out) == -1);
    /* Symlink */
    CHECK(symlink(rp, rsym) == 0);
    CHECK(pin_grace_read_record_fd(dirfd, "symrec", me, &out) == -1);
    /* Group-writable file */
    CHECK(chmod(rp, 0664) == 0);
    CHECK(pin_grace_read_record_fd(dirfd, "10000", me, &out) == -1);
    /* Group-writable parent dir */
    CHECK(chmod(rp, 0644) == 0);
    CHECK(chmod(tmpdir, 0775) == 0);
    CHECK(pin_grace_read_record_fd(dirfd, "10000", me, &out) == -1);
    CHECK(chmod(tmpdir, 0755) == 0);

    close(dirfd);
    unlink(p); unlink(sym); unlink(rp); unlink(rsym);
    rmdir(tmpdir);
}

static void test_rate_limit_math(void) {
    struct pin_grace_rate cur = {0, 0}, next = {0, 0};
    uint64_t t0 = 1000ULL * 1000000000ULL;

    /* 1st attempt: allowed, bumps fail_count=1, backoff=2s */
    CHECK(pin_grace_rate_check_and_bump(t0, &cur, &next) == 1);
    CHECK(next.fail_count == 1U);
    CHECK(next.next_try_allowed_at_ns == t0 + 2ULL * 1000000000ULL);

    /* Too early (1s later): refused immediately */
    struct pin_grace_rate ignored = {99, 99};
    CHECK(pin_grace_rate_check_and_bump(t0 + 1ULL * 1000000000ULL, &next, &ignored) == 0);

    /* At exact next_try_allowed_at_ns: allowed, backoff doubles to 4s */
    cur = next;
    CHECK(pin_grace_rate_check_and_bump(cur.next_try_allowed_at_ns, &cur, &next) == 1);
    CHECK(next.fail_count == 2U);
    CHECK(next.next_try_allowed_at_ns == cur.next_try_allowed_at_ns + 4ULL * 1000000000ULL);

    /* Cap at 60s */
    cur.fail_count = 9;
    cur.next_try_allowed_at_ns = t0;
    CHECK(pin_grace_rate_check_and_bump(t0, &cur, &next) == 1);
    CHECK(next.fail_count == 10U);
    CHECK(next.next_try_allowed_at_ns == t0 + 60ULL * 1000000000ULL);
}

static int run_helper_opts(const char *bin, char *const argv[], char *const envp[],
                           const char *stdin_data, char *stdout_buf, size_t stdout_cap,
                           int extra_open_fd, int extra_target_fd,
                           int lower_nofile, int block_sigalrm, int close_stdio) {
    int in_pipe[2], out_pipe[2];
    CHECK(pipe(in_pipe) == 0);
    CHECK(pipe(out_pipe) == 0);
    pid_t pid = fork();
    CHECK(pid >= 0);
    if (pid == 0) {
        dup2(in_pipe[0], STDIN_FILENO);
        dup2(out_pipe[1], STDOUT_FILENO);
        close(in_pipe[0]); close(in_pipe[1]);
        close(out_pipe[0]); close(out_pipe[1]);
        if (extra_open_fd >= 0) {
            dup2(extra_open_fd, extra_target_fd);
            fcntl(extra_target_fd, F_SETFD, 0);
        }
        if (lower_nofile > 0) {
            struct rlimit rl;
            if (getrlimit(RLIMIT_NOFILE, &rl) == 0) {
                rl.rlim_cur = (rlim_t)lower_nofile;
                (void)setrlimit(RLIMIT_NOFILE, &rl);
            }
        }
        if (block_sigalrm) {
            sigset_t mask;
            sigemptyset(&mask);
            sigaddset(&mask, SIGALRM);
            (void)sigprocmask(SIG_BLOCK, &mask, NULL);
        }
        if (close_stdio) {
            close(0); close(1); close(2);
        }
        execve(bin, argv, envp);
        _exit(127);
    }
    close(in_pipe[0]);
    close(out_pipe[1]);
    if (stdin_data && stdin_data[0]) {
        ssize_t w = write(in_pipe[1], stdin_data, strlen(stdin_data));
        (void)w;
    }
    close(in_pipe[1]);
    size_t got = 0;
    if (stdout_buf && stdout_cap > 0) {
        while (got + 1 < stdout_cap) {
            ssize_t n = read(out_pipe[0], stdout_buf + got, stdout_cap - 1 - got);
            if (n <= 0) break;
            got += (size_t)n;
        }
        stdout_buf[got] = '\0';
    }
    close(out_pipe[0]);
    int status = 0;
    CHECK(waitpid(pid, &status, 0) == pid);
    return WIFEXITED(status) ? WEXITSTATUS(status) : -1;
}

static int run_helper(const char *bin, char *const argv[], char *const envp[],
                      const char *stdin_data, char *stdout_buf, size_t stdout_cap,
                      int extra_open_fd) {
    return run_helper_opts(bin, argv, envp, stdin_data, stdout_buf, stdout_cap,
                           extra_open_fd, 7, 0, 0, 0);
}

static void test_hygiene_and_helper_e2e(const char *bin) {
    char tmp[] = "/tmp/taos-pg-e2e-XXXXXX";
    CHECK(mkdtemp(tmp) != NULL);
    CHECK(chmod(tmp, 0755) == 0);

    char run_dir[256], var_dir[256], user_f[256], boot_f[256], seat_f[256];
    snprintf(run_dir, sizeof(run_dir), "%s/run", tmp);
    snprintf(var_dir, sizeof(var_dir), "%s/var", tmp);
    snprintf(user_f, sizeof(user_f), "%s/user", tmp);
    snprintf(boot_f, sizeof(boot_f), "%s/boot_id", tmp);
    snprintf(seat_f, sizeof(seat_f), "%s/seat0", tmp);
    CHECK(mkdir(run_dir, 0755) == 0 && chmod(run_dir, 0755) == 0);
    CHECK(mkdir(var_dir, 0755) == 0 && chmod(var_dir, 0755) == 0);

    struct passwd *pw = getpwuid(getuid());
    CHECK(pw != NULL);
    write_file_mode(user_f, pw->pw_name, strlen(pw->pw_name), 0644);
    write_file_mode(boot_f, "11111111-2222-3333-4444-555555555555\n", 37, 0644);
    char seat_good[128];
    snprintf(seat_good, sizeof(seat_good), "IS_SEAT0=1\nACTIVE=c42\nACTIVE_UID=%u\n", (unsigned)getuid());
    write_file_mode(seat_f, seat_good, strlen(seat_good), 0644);

    char e_run[300], e_var[300], e_usr[300], e_boot[300], e_seat[300];
    snprintf(e_run, sizeof(e_run), "TAOS_TEST_RUN_DIR=%s", run_dir);
    snprintf(e_var, sizeof(e_var), "TAOS_TEST_VAR_DIR=%s", var_dir);
    snprintf(e_usr, sizeof(e_usr), "TAOS_TEST_USER_FILE=%s", user_f);
    snprintf(e_boot, sizeof(e_boot), "TAOS_TEST_BOOT_ID=%s", boot_f);
    snprintf(e_seat, sizeof(e_seat), "TAOS_TEST_SEAT0=%s", seat_f);

    /* 1. Setuid hygiene: dirty env, open foreign FD 63 WITH soft RLIMIT_NOFILE lowered to 20 */
    int devnull = open("/dev/null", O_RDONLY);
    CHECK(devnull >= 0);
    char out[256];
    char *hyg_argv[] = {(char *)bin, "status", NULL};
    char *hyg_env[] = {
        "TAOS_TEST_DUMP_HYGIENE=1",
        "LD_PRELOAD=/evil.so",
        "PAM_USER=root",
        "PATH=/tmp/evil",
        NULL
    };
    int rc = run_helper_opts(bin, hyg_argv, hyg_env, NULL, out, sizeof(out),
                             devnull, 63, 20, 0, 0);
    close(devnull);
    CHECK(rc == 0);
    CHECK(strcmp(out, "env=0 core=0 dumpable=0 umask=0077 foreign_fds=0\n") == 0);

    /* 2. Hard 1-second alarm bound EVEN when caller blocks SIGALRM before exec */
    char *hang_env[] = {"TAOS_TEST_HANG_S=5", NULL};
    struct timespec t_start, t_end;
    clock_gettime(CLOCK_MONOTONIC, &t_start);
    rc = run_helper_opts(bin, hyg_argv, hang_env, NULL, NULL, 0, -1, 7, 0, 1, 0);
    clock_gettime(CLOCK_MONOTONIC, &t_end);
    double elapsed = (t_end.tv_sec - t_start.tv_sec) + (t_end.tv_nsec - t_start.tv_nsec) / 1e9;
    CHECK(rc == 124);
    CHECK(elapsed < 2.5);

    /* 3. Record with valid PIN -> status active=1 */
    char *rec_argv[] = {(char *)bin, "record", NULL};
    char *st_argv[]  = {(char *)bin, "status", NULL};
    char *env_t1000[] = {
        e_run, e_var, e_usr, e_boot, e_seat,
        "TAOS_TEST_EXPECT_PIN=123456",
        "TAOS_TEST_NOW_NS=1000000000000",
        NULL
    };
    CHECK(run_helper(bin, rec_argv, env_t1000, "123456\n", NULL, 0, -1) == 0);
    CHECK(run_helper(bin, st_argv, env_t1000, NULL, out, sizeof(out), -1) == 0);
    CHECK(strstr(out, "active=1\ngrace_seconds=1800\n") != NULL);

    /* 4. 35 minutes later (CLOCK_BOOTTIME) -> expired (active=0) */
    char *env_t35m[] = {
        e_run, e_var, e_usr, e_boot, e_seat,
        "TAOS_TEST_EXPECT_PIN=123456",
        "TAOS_TEST_NOW_NS=3100000000000", /* +2100 s = 35 min */
        NULL
    };
    CHECK(run_helper(bin, st_argv, env_t35m, NULL, out, sizeof(out), -1) == 1);
    CHECK(strstr(out, "active=0\n") != NULL);

    /* 5. Wrong PIN clears existing record AND arms non-blocking rate limit */
    CHECK(run_helper(bin, rec_argv, env_t1000, "123456", NULL, 0, -1) == 0);
    CHECK(run_helper(bin, rec_argv, env_t1000, "000000", NULL, 0, -1) == 1);
    CHECK(run_helper(bin, st_argv, env_t1000, NULL, out, sizeof(out), -1) == 1);
    /* Immediate retry with RIGHT PIN 1s later is refused at once without sleeping! */
    char *env_t1001[] = {
        e_run, e_var, e_usr, e_boot, e_seat,
        "TAOS_TEST_EXPECT_PIN=123456",
        "TAOS_TEST_NOW_NS=1001000000000", /* +1s < 2s backoff */
        NULL
    };
    clock_gettime(CLOCK_MONOTONIC, &t_start);
    CHECK(run_helper(bin, rec_argv, env_t1001, "123456", NULL, 0, -1) == 1);
    clock_gettime(CLOCK_MONOTONIC, &t_end);
    elapsed = (t_end.tv_sec - t_start.tv_sec) + (t_end.tv_nsec - t_start.tv_nsec) / 1e9;
    CHECK(elapsed < 0.5); /* Zero sleeping! */

    /* After backoff window (t=1002s), right PIN succeeds and resets backoff */
    char *env_t1002[] = {
        e_run, e_var, e_usr, e_boot, e_seat,
        "TAOS_TEST_EXPECT_PIN=123456",
        "TAOS_TEST_NOW_NS=1002000000000",
        NULL
    };
    CHECK(run_helper(bin, rec_argv, env_t1002, "123456", NULL, 0, -1) == 0);

    /* 6. Non-blocking flock contention: holding <uid>.lock causes immediate refusal */
    char lock_p[300];
    snprintf(lock_p, sizeof(lock_p), "%s/%u.lock", run_dir, (unsigned)getuid());
    int lfd = open(lock_p, O_RDWR | O_CREAT | O_CLOEXEC, 0600);
    CHECK(lfd >= 0 && flock(lfd, LOCK_EX | LOCK_NB) == 0);
    CHECK(run_helper(bin, rec_argv, env_t1002, "123456", NULL, 0, -1) == 1);
    close(lfd);

    /* 7. set shortening (1800 -> 300) works WITHOUT PIN */
    char *set300[] = {(char *)bin, "set", "300", NULL};
    CHECK(run_helper(bin, set300, env_t1002, "", NULL, 0, -1) == 0);
    CHECK(run_helper(bin, st_argv, env_t1002, NULL, out, sizeof(out), -1) == 1); /* record cleared by contended call */
    CHECK(strstr(out, "grace_seconds=300\n") != NULL);

    /* 8. set lengthening (300 -> 3600) FAILS without PIN / wrong PIN, SUCCEEDS with right PIN */
    char *set3600[] = {(char *)bin, "set", "3600", NULL};
    CHECK(run_helper(bin, set3600, env_t1002, "", NULL, 0, -1) == 1);
    CHECK(run_helper(bin, set3600, env_t1002, "wrong", NULL, 0, -1) == 1);
    char *env_t1010[] = {
        e_run, e_var, e_usr, e_boot, e_seat,
        "TAOS_TEST_EXPECT_PIN=123456",
        "TAOS_TEST_NOW_NS=1010000000000",
        NULL
    };
    CHECK(run_helper(bin, set3600, env_t1010, "123456", NULL, 0, -1) == 0);
    CHECK(run_helper(bin, st_argv, env_t1010, NULL, out, sizeof(out), -1) == 1);
    CHECK(strstr(out, "grace_seconds=3600\n") != NULL);

    /* 9. clear works without PIN and invalidates active record */
    CHECK(run_helper(bin, rec_argv, env_t1010, "123456", NULL, 0, -1) == 0);
    CHECK(run_helper(bin, st_argv, env_t1010, NULL, out, sizeof(out), -1) == 0);
    char *clr_argv[] = {(char *)bin, "clear", NULL};
    CHECK(run_helper(bin, clr_argv, env_t1010, NULL, NULL, 0, -1) == 0);
    CHECK(run_helper(bin, st_argv, env_t1010, NULL, out, sizeof(out), -1) == 1);

    /* 10. set 0 (Always) clears active record without PIN */
    CHECK(run_helper(bin, rec_argv, env_t1010, "123456", NULL, 0, -1) == 0);
    char *set0[] = {(char *)bin, "set", "0", NULL};
    CHECK(run_helper(bin, set0, env_t1010, NULL, NULL, 0, -1) == 0);
    CHECK(run_helper(bin, st_argv, env_t1010, NULL, out, sizeof(out), -1) == 1);
    CHECK(strstr(out, "active=0\ngrace_seconds=0\n") != NULL);

    /* 11. Closed stdio FDs (0, 1, 2) do not break clear */
    CHECK(run_helper_opts(bin, clr_argv, env_t1010, NULL, NULL, 0, -1, 7, 0, 0, 1) == 0);

    /* 12. seat0 ACTIVE_UID mismatch or missing ACTIVE_UID -> refused in record & status */
    char *set1800[] = {(char *)bin, "set", "1800", NULL};
    CHECK(run_helper(bin, set1800, env_t1010, "123456", NULL, 0, -1) == 0);
    write_file_mode(seat_f, "IS_SEAT0=1\nACTIVE=c42\nACTIVE_UID=99999\n", 39, 0644);
    CHECK(run_helper(bin, rec_argv, env_t1010, "123456", NULL, 0, -1) == 1);
    CHECK(run_helper(bin, st_argv, env_t1010, NULL, out, sizeof(out), -1) == 1);
    write_file_mode(seat_f, "IS_SEAT0=1\nACTIVE=c42\n", 22, 0644);
    CHECK(run_helper(bin, rec_argv, env_t1010, "123456", NULL, 0, -1) == 1);
    write_file_mode(seat_f, seat_good, strlen(seat_good), 0644);

    /* 13. Concurrent clear during PAM check wins race (no stale record written) */
    char *env_race[] = {
        e_run, e_var, e_usr, e_boot, e_seat,
        "TAOS_TEST_EXPECT_PIN=123456",
        "TAOS_TEST_NOW_NS=1020000000000",
        "TAOS_TEST_CLEAR_DURING_PAM=1",
        NULL
    };
    CHECK(run_helper(bin, rec_argv, env_race, "123456", NULL, 0, -1) == 1);
    CHECK(run_helper(bin, st_argv, env_t1010, NULL, out, sizeof(out), -1) == 1);

    /* 14. Full clear (bump + unlink) landing directly BEFORE renameat still loses no race */
    char *env_race2[] = {
        e_run, e_var, e_usr, e_boot, e_seat,
        "TAOS_TEST_EXPECT_PIN=123456",
        "TAOS_TEST_NOW_NS=1030000000000",
        "TAOS_TEST_CLEAR_BEFORE_RENAME=1",
        NULL
    };
    CHECK(run_helper(bin, rec_argv, env_race2, "123456", NULL, 0, -1) == 1);
    CHECK(run_helper(bin, st_argv, env_t1010, NULL, out, sizeof(out), -1) == 1);
}

int main(int argc, char **argv) {
    test_parser_buffers();
    test_fd_and_config_rules();
    test_rate_limit_math();
    if (argc >= 2) {
        test_hygiene_and_helper_e2e(argv[1]);
    }
    printf("PASS: %d assertions passed\n", g_pass);
    return 0;
}

/* Strict parser and evaluator for taOS PIN grace records and settings.
 *
 * Fail-closed by construction: every structural, ownership, permission,
 * boundary, or clock anomaly returns an error / inactive state.
 */
#ifndef TAOS_PIN_GRACE_PARSE_H
#define TAOS_PIN_GRACE_PARSE_H

#include <stddef.h>
#include <stdint.h>
#include <sys/types.h>

#define PIN_GRACE_MAX_RECORD_BYTES 512
#define PIN_GRACE_MAX_CONFIG_BYTES 128
#define PIN_GRACE_MAX_RATE_BYTES   128
#define PIN_GRACE_DEFAULT_SECONDS  1800U
#define PIN_GRACE_MAX_ID_LEN       64

struct pin_grace_record {
    uint32_t version;
    uint32_t uid;
    char boot_id[PIN_GRACE_MAX_ID_LEN];
    char session_id[PIN_GRACE_MAX_ID_LEN];
    uint64_t boottime_ns;
};

struct pin_grace_rate {
    uint32_t fail_count;
    uint64_t next_try_allowed_at_ns;
};

/* Returns 1 if seconds is in {0, 300, 900, 1800, 3600}, else 0. */
int pin_grace_allowlisted_seconds(uint32_t seconds);

/* Strictly parse a grace record buffer. Returns 0 on success, -1 on error. */
int pin_grace_parse_record_buf(const char *buf, size_t len,
                               struct pin_grace_record *out);

/* Format a grace record into buf. Returns length written (>0), or -1. */
int pin_grace_format_record_buf(const struct pin_grace_record *rec,
                                char *buf, size_t cap);

/* Read and validate a grace record file from an already-opened parent dirfd.
 * Checks parent dirfd and file ownership (expected_owner), non-symlink
 * (O_NOFOLLOW), regular file, and mode ((mode & 0022) == 0).
 * Returns 0 on success, -1 on any error.
 */
int pin_grace_read_record_fd(int dirfd, const char *name,
                             uid_t expected_owner,
                             struct pin_grace_record *out);

/* Evaluate whether a parsed record grants active grace at now_boottime_ns.
 * Returns 1 if active, 0 otherwise (fail-closed).
 * If remaining_ns_out != NULL, writes remaining nanoseconds (or 0).
 */
int pin_grace_is_active(const struct pin_grace_record *rec,
                        uid_t expected_uid,
                        const char *cur_boot_id,
                        const char *cur_session_id,
                        uint64_t now_boottime_ns,
                        uint32_t grace_seconds,
                        uint64_t *remaining_ns_out);

/* Read and validate /var/lib/taos-pin-grace/<uid>.conf from dirfd.
 * - ENOENT -> *out_seconds = 1800 (Jay's default), returns 0.
 * - Any other error (EACCES, symlink, bad owner/mode, malformed, not allowlisted)
 *   -> *out_seconds = 0 (Always ask PIN), returns -1.
 */
int pin_grace_read_config_fd(int dirfd, const char *name,
                             uid_t expected_owner,
                             uint32_t *out_seconds);

/* Format config file content. Returns length (>0) or -1. */
int pin_grace_format_config_buf(uint32_t seconds, char *buf, size_t cap);

/* Parse/format rate-limit state file. */
int pin_grace_parse_rate_buf(const char *buf, size_t len,
                             struct pin_grace_rate *out);
int pin_grace_format_rate_buf(const struct pin_grace_rate *rate,
                              char *buf, size_t cap);

/* Non-blocking rate-limit check & count-up-before-check transition.
 * If now_ns < cur->next_try_allowed_at_ns: returns 0 (refuse immediately).
 * Otherwise computes bumped next state (fail_count+1 capped at 10,
 * backoff min(2s * 2^(fc-1), 60s)) into *next_out and returns 1.
 */
int pin_grace_rate_check_and_bump(uint64_t now_ns,
                                  const struct pin_grace_rate *cur,
                                  struct pin_grace_rate *next_out);

#endif /* TAOS_PIN_GRACE_PARSE_H */

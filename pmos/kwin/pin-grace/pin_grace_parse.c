#define _POSIX_C_SOURCE 200809L

#include "pin_grace_parse.h"

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static int parse_u64_strict(const char *s, size_t len, uint64_t *out) {
    if (len == 0 || len > 20) {
        return -1;
    }
    uint64_t val = 0;
    for (size_t i = 0; i < len; i++) {
        unsigned char c = (unsigned char)s[i];
        if (c < '0' || c > '9') {
            return -1;
        }
        uint64_t d = (uint64_t)(c - '0');
        if (val > (UINT64_MAX - d) / 10ULL) {
            return -1;
        }
        val = val * 10ULL + d;
    }
    *out = val;
    return 0;
}

static int parse_u32_strict(const char *s, size_t len, uint32_t *out) {
    uint64_t v = 0;
    if (parse_u64_strict(s, len, &v) != 0 || v > UINT32_MAX) {
        return -1;
    }
    *out = (uint32_t)v;
    return 0;
}

static int valid_boot_id(const char *s, size_t len) {
    if (len == 0 || len >= PIN_GRACE_MAX_ID_LEN) {
        return 0;
    }
    for (size_t i = 0; i < len; i++) {
        unsigned char c = (unsigned char)s[i];
        int ok = (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') ||
                 (c >= 'A' && c <= 'F') || c == '-';
        if (!ok) {
            return 0;
        }
    }
    return 1;
}

static int valid_session_id(const char *s, size_t len) {
    if (len == 0 || len >= PIN_GRACE_MAX_ID_LEN) {
        return 0;
    }
    for (size_t i = 0; i < len; i++) {
        unsigned char c = (unsigned char)s[i];
        int ok = (c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') ||
                 (c >= 'A' && c <= 'Z');
        if (!ok) {
            return 0;
        }
    }
    return 1;
}

static int check_dir_safe(int dirfd, uid_t expected_owner) {
    struct stat st;
    if (dirfd < 0 || fstat(dirfd, &st) != 0) {
        return -1;
    }
    if (!S_ISDIR(st.st_mode)) {
        return -1;
    }
    if (st.st_uid != expected_owner) {
        return -1;
    }
    if ((st.st_mode & 0022) != 0) {
        return -1;
    }
    return 0;
}

static int read_all_bounded(int fd, char *buf, size_t max_bytes, size_t *len_out) {
    size_t total = 0;
    for (;;) {
        if (total > max_bytes) {
            return -1;
        }
        /* Read up to max_bytes + 1 so files larger than max_bytes are rejected. */
        ssize_t n = read(fd, buf + total, (max_bytes + 1) - total);
        if (n < 0) {
            if (errno == EINTR) {
                continue;
            }
            return -1;
        }
        if (n == 0) {
            break;
        }
        total += (size_t)n;
        if (total > max_bytes) {
            return -1;
        }
    }
    *len_out = total;
    return 0;
}

int pin_grace_allowlisted_seconds(uint32_t seconds) {
    return seconds == 0U || seconds == 300U || seconds == 900U ||
           seconds == 1800U || seconds == 3600U;
}

int pin_grace_parse_record_buf(const char *buf, size_t len,
                               struct pin_grace_record *out) {
    if (!buf || !out || len == 0 || len > PIN_GRACE_MAX_RECORD_BYTES) {
        return -1;
    }
    /* Reject NUL bytes anywhere in the record. */
    if (memchr(buf, '\0', len) != NULL) {
        return -1;
    }

    struct pin_grace_record tmp;
    memset(&tmp, 0, sizeof(tmp));
    unsigned int seen = 0;
    enum {
        SEEN_VERSION = 1U << 0,
        SEEN_UID     = 1U << 1,
        SEEN_BOOT    = 1U << 2,
        SEEN_SESSION = 1U << 3,
        SEEN_TIME    = 1U << 4,
        SEEN_ALL     = (1U << 5) - 1U
    };

    size_t pos = 0;
    while (pos < len) {
        const char *nl = (const char *)memchr(buf + pos, '\n', len - pos);
        size_t line_len = nl ? (size_t)(nl - (buf + pos)) : (len - pos);
        const char *line = buf + pos;
        pos = nl ? (size_t)((nl - buf) + 1) : len;

        /* No empty lines or CR junk allowed. */
        if (line_len == 0 || memchr(line, '\r', line_len) != NULL) {
            return -1;
        }
        const char *eq = (const char *)memchr(line, '=', line_len);
        if (!eq || eq == line) {
            return -1;
        }
        size_t klen = (size_t)(eq - line);
        const char *val = eq + 1;
        size_t vlen = line_len - klen - 1;

        if (klen == 7 && memcmp(line, "version", 7) == 0) {
            if (seen & SEEN_VERSION) return -1;
            if (parse_u32_strict(val, vlen, &tmp.version) != 0 || tmp.version != 1U) {
                return -1;
            }
            seen |= SEEN_VERSION;
        } else if (klen == 3 && memcmp(line, "uid", 3) == 0) {
            if (seen & SEEN_UID) return -1;
            if (parse_u32_strict(val, vlen, &tmp.uid) != 0) {
                return -1;
            }
            seen |= SEEN_UID;
        } else if (klen == 7 && memcmp(line, "boot_id", 7) == 0) {
            if (seen & SEEN_BOOT) return -1;
            if (!valid_boot_id(val, vlen)) {
                return -1;
            }
            memcpy(tmp.boot_id, val, vlen);
            tmp.boot_id[vlen] = '\0';
            seen |= SEEN_BOOT;
        } else if (klen == 10 && memcmp(line, "session_id", 10) == 0) {
            if (seen & SEEN_SESSION) return -1;
            if (!valid_session_id(val, vlen)) {
                return -1;
            }
            memcpy(tmp.session_id, val, vlen);
            tmp.session_id[vlen] = '\0';
            seen |= SEEN_SESSION;
        } else if (klen == 11 && memcmp(line, "boottime_ns", 11) == 0) {
            if (seen & SEEN_TIME) return -1;
            if (parse_u64_strict(val, vlen, &tmp.boottime_ns) != 0) {
                return -1;
            }
            seen |= SEEN_TIME;
        } else {
            return -1;
        }
    }

    if (seen != SEEN_ALL) {
        return -1;
    }
    *out = tmp;
    return 0;
}

int pin_grace_format_record_buf(const struct pin_grace_record *rec,
                                char *buf, size_t cap) {
    if (!rec || !buf || cap == 0) {
        return -1;
    }
    if (rec->version != 1U ||
        !valid_boot_id(rec->boot_id, strlen(rec->boot_id)) ||
        !valid_session_id(rec->session_id, strlen(rec->session_id))) {
        return -1;
    }
    int n = snprintf(buf, cap,
                     "version=%u\nuid=%u\nboot_id=%s\nsession_id=%s\nboottime_ns=%llu\n",
                     (unsigned)rec->version,
                     (unsigned)rec->uid,
                     rec->boot_id,
                     rec->session_id,
                     (unsigned long long)rec->boottime_ns);
    if (n <= 0 || (size_t)n >= cap || n > PIN_GRACE_MAX_RECORD_BYTES) {
        return -1;
    }
    return n;
}

int pin_grace_read_record_fd(int dirfd, const char *name,
                             uid_t expected_owner,
                             struct pin_grace_record *out) {
    if (!name || !out || check_dir_safe(dirfd, expected_owner) != 0) {
        return -1;
    }
    int fd = openat(dirfd, name, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) {
        return -1;
    }
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) ||
        st.st_uid != expected_owner || (st.st_mode & 0022) != 0 ||
        st.st_size <= 0 || st.st_size > PIN_GRACE_MAX_RECORD_BYTES) {
        close(fd);
        return -1;
    }
    char buf[PIN_GRACE_MAX_RECORD_BYTES + 2];
    size_t len = 0;
    int rc = read_all_bounded(fd, buf, PIN_GRACE_MAX_RECORD_BYTES, &len);
    close(fd);
    if (rc != 0) {
        return -1;
    }
    return pin_grace_parse_record_buf(buf, len, out);
}

int pin_grace_is_active(const struct pin_grace_record *rec,
                        uid_t expected_uid,
                        const char *cur_boot_id,
                        const char *cur_session_id,
                        uint64_t now_boottime_ns,
                        uint32_t grace_seconds,
                        uint64_t *remaining_ns_out) {
    if (remaining_ns_out) {
        *remaining_ns_out = 0;
    }
    if (!rec || !cur_boot_id || !cur_session_id) {
        return 0;
    }
    if (grace_seconds == 0U || !pin_grace_allowlisted_seconds(grace_seconds)) {
        return 0;
    }
    if (rec->version != 1U || rec->uid != (uint32_t)expected_uid) {
        return 0;
    }
    if (!valid_boot_id(cur_boot_id, strlen(cur_boot_id)) ||
        strcmp(rec->boot_id, cur_boot_id) != 0) {
        return 0;
    }
    if (!valid_session_id(cur_session_id, strlen(cur_session_id)) ||
        strcmp(rec->session_id, cur_session_id) != 0) {
        return 0;
    }
    /* Reject future timestamps. */
    if (rec->boottime_ns > now_boottime_ns) {
        return 0;
    }
    uint64_t elapsed = now_boottime_ns - rec->boottime_ns;
    uint64_t window_ns = (uint64_t)grace_seconds * 1000000000ULL;
    if (elapsed >= window_ns) {
        return 0;
    }
    if (remaining_ns_out) {
        *remaining_ns_out = window_ns - elapsed;
    }
    return 1;
}

int pin_grace_read_config_fd(int dirfd, const char *name,
                             uid_t expected_owner,
                             uint32_t *out_seconds) {
    if (!out_seconds) {
        return -1;
    }
    *out_seconds = 0U;
    if (!name || check_dir_safe(dirfd, expected_owner) != 0) {
        return -1;
    }
    int fd = openat(dirfd, name, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) {
        if (errno == ENOENT) {
            *out_seconds = PIN_GRACE_DEFAULT_SECONDS;
            return 0;
        }
        return -1;
    }
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) ||
        st.st_uid != expected_owner || (st.st_mode & 0022) != 0 ||
        st.st_size <= 0 || st.st_size > PIN_GRACE_MAX_CONFIG_BYTES) {
        close(fd);
        return -1;
    }
    char buf[PIN_GRACE_MAX_CONFIG_BYTES + 2];
    size_t len = 0;
    int rc = read_all_bounded(fd, buf, PIN_GRACE_MAX_CONFIG_BYTES, &len);
    close(fd);
    if (rc != 0 || len == 0 || memchr(buf, '\0', len) != NULL) {
        return -1;
    }

    /* Strip one optional trailing newline; reject any other newline/CR. */
    if (buf[len - 1] == '\n') {
        len--;
    }
    if (len == 0 || memchr(buf, '\n', len) != NULL || memchr(buf, '\r', len) != NULL) {
        return -1;
    }
    static const char prefix[] = "grace_seconds=";
    size_t plen = sizeof(prefix) - 1;
    if (len <= plen || memcmp(buf, prefix, plen) != 0) {
        return -1;
    }
    uint32_t val = 0;
    if (parse_u32_strict(buf + plen, len - plen, &val) != 0 ||
        !pin_grace_allowlisted_seconds(val)) {
        return -1;
    }
    *out_seconds = val;
    return 0;
}

int pin_grace_format_config_buf(uint32_t seconds, char *buf, size_t cap) {
    if (!buf || cap == 0 || !pin_grace_allowlisted_seconds(seconds)) {
        return -1;
    }
    int n = snprintf(buf, cap, "grace_seconds=%u\n", (unsigned)seconds);
    if (n <= 0 || (size_t)n >= cap || n > PIN_GRACE_MAX_CONFIG_BYTES) {
        return -1;
    }
    return n;
}

int pin_grace_parse_rate_buf(const char *buf, size_t len,
                             struct pin_grace_rate *out) {
    if (!buf || !out || len == 0 || len > PIN_GRACE_MAX_RATE_BYTES) {
        return -1;
    }
    if (memchr(buf, '\0', len) != NULL) {
        return -1;
    }
    struct pin_grace_rate tmp;
    memset(&tmp, 0, sizeof(tmp));
    unsigned int seen = 0;
    size_t pos = 0;
    while (pos < len) {
        const char *nl = (const char *)memchr(buf + pos, '\n', len - pos);
        size_t line_len = nl ? (size_t)(nl - (buf + pos)) : (len - pos);
        const char *line = buf + pos;
        pos = nl ? (size_t)((nl - buf) + 1) : len;
        if (line_len == 0 || memchr(line, '\r', line_len) != NULL) {
            return -1;
        }
        const char *eq = (const char *)memchr(line, '=', line_len);
        if (!eq || eq == line) {
            return -1;
        }
        size_t klen = (size_t)(eq - line);
        const char *val = eq + 1;
        size_t vlen = line_len - klen - 1;
        if (klen == 10 && memcmp(line, "fail_count", 10) == 0) {
            if (seen & 1U) return -1;
            if (parse_u32_strict(val, vlen, &tmp.fail_count) != 0) return -1;
            seen |= 1U;
        } else if (klen == 22 && memcmp(line, "next_try_allowed_at_ns", 22) == 0) {
            if (seen & 2U) return -1;
            if (parse_u64_strict(val, vlen, &tmp.next_try_allowed_at_ns) != 0) return -1;
            seen |= 2U;
        } else {
            return -1;
        }
    }
    if (seen != 3U) {
        return -1;
    }
    *out = tmp;
    return 0;
}

int pin_grace_format_rate_buf(const struct pin_grace_rate *rate,
                              char *buf, size_t cap) {
    if (!rate || !buf || cap == 0) {
        return -1;
    }
    int n = snprintf(buf, cap, "fail_count=%u\nnext_try_allowed_at_ns=%llu\n",
                     (unsigned)rate->fail_count,
                     (unsigned long long)rate->next_try_allowed_at_ns);
    if (n <= 0 || (size_t)n >= cap || n > PIN_GRACE_MAX_RATE_BYTES) {
        return -1;
    }
    return n;
}

int pin_grace_rate_check_and_bump(uint64_t now_ns,
                                  const struct pin_grace_rate *cur,
                                  struct pin_grace_rate *next_out) {
    if (!cur || !next_out) {
        return 0;
    }
    if (now_ns < cur->next_try_allowed_at_ns) {
        return 0;
    }
    uint32_t fc = (cur->fail_count < 10U) ? (cur->fail_count + 1U) : 10U;
    uint64_t backoff_s = 2ULL << (fc - 1U);
    if (backoff_s > 60ULL) {
        backoff_s = 60ULL;
    }
    uint64_t delta_ns = backoff_s * 1000000000ULL;
    uint64_t next_ns = (UINT64_MAX - now_ns < delta_ns) ? UINT64_MAX : (now_ns + delta_ns);
    next_out->fail_count = fc;
    next_out->next_try_allowed_at_ns = next_ns;
    return 1;
}

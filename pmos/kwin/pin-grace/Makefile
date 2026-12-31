CC ?= cc
CFLAGS ?= -O2
LDFLAGS ?=

# Mandatory hardening flags stay enforced even when CFLAGS/LDFLAGS are passed
# from outside (point 10 of 18311).
override CFLAGS += -std=c11 -Wall -Wextra -Werror -Wpedantic -fPIE -fstack-protector-strong -D_FORTIFY_SOURCE=2
override LDFLAGS += -pie -Wl,-z,relro,-z,now

# Link against -lpam if available in the standard linker search path, else
# directly against libpam.so.0 (e.g., minimal container without libpam0g-dev).
PAM_LIB := $(shell printf 'int main(void){return 0;}\n' | $(CC) -x c - -lpam -o /dev/null 2>/dev/null && echo -lpam || echo /lib/$(shell uname -m)-linux-gnu/libpam.so.0)

.PHONY: all test clean

all: taos-pin-grace

taos-pin-grace: taos_pin_grace.c pin_grace_parse.c pin_grace_parse.h
	$(CC) $(CFLAGS) taos_pin_grace.c pin_grace_parse.c -o $@ $(LDFLAGS) $(PAM_LIB)

taos-pin-grace-testbin: taos_pin_grace.c pin_grace_parse.c pin_grace_parse.h
	$(CC) $(CFLAGS) -DTAOS_PIN_GRACE_TEST_HOOKS taos_pin_grace.c pin_grace_parse.c -o $@ $(LDFLAGS) $(PAM_LIB)

test_pin_grace: test_pin_grace.c pin_grace_parse.c pin_grace_parse.h taos-pin-grace-testbin
	$(CC) $(CFLAGS) test_pin_grace.c pin_grace_parse.c -o $@ $(LDFLAGS)

test: test_pin_grace taos-pin-grace
	./test_pin_grace ./taos-pin-grace-testbin

clean:
	rm -f taos-pin-grace taos-pin-grace-testbin test_pin_grace

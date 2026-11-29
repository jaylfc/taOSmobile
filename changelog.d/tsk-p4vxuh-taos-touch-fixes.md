### Fixed
- taos-touch: validate stdin commands (verb, arg count, integer args, coordinate bounds) before acknowledging; malformed lines return error and keep uinput device open
- taos-touch-seq.sh: use private mktemp -d directory (mode 0700) per run for FIFO and screenshots; no fixed /tmp path a second run could remove
- taos-touch-seq.sh shot: write screenshots into private directory as taos user; no root chmod on user-controlled path
- taos-touch-seq.sh: trap EXIT INT TERM to power panel off only if script woke it; interrupted run cannot leave panel lit

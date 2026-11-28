#!/bin/sh
# S6 (aura-perf#51, M1 exit criterion): a restricted machine.
#
# The evaluation environment is perf_event_paranoid=2 with no PMU: perf
# can record, but not with a call graph, and not with the cycles event.
# This scenario reproduces that with a stub perf, so the expectation
# does not depend on the host's kernel:
#   - a call-graph flag is refused the way paranoid=2 refuses it,
#   - the cycles event is refused the way a host without a PMU refuses it,
#   - everything else records and reports.
#
# The expectation: the degrade chain finds the working level, the
# diagnosis is still produced, and the JSON says it was degraded.
set -eu
# The artifacts land in the current directory: the judge runs this
# script with its own build directory as the cwd, so the repository
# stays clean.

cat > "fake-perf" <<'PERF'
#!/bin/sh
# A perf that can record, but not with a call graph and not with the
# cycles event: the shape of paranoid=2 on a host without a PMU.
out=""
prev=""
for a in "$@"; do
  if [ "$prev" = "-o" ]; then out=$a; fi
  prev=$a
done
case "$1" in
  stat) exit 0 ;;
  record)
    for a in "$@"; do
      case "$a" in
        -g|--call-graph)
          echo "Access to performance monitoring is limited; perf_event_paranoid setting is 2" >&2
          exit 1 ;;
        cycles)
          echo "event 'cycles' not supported" >&2
          exit 1 ;;
      esac
    done
    printf 'fake perf data\n' > "$out"
    # The workload still runs: perf record execs it.
    if [ "$prev" != "" ]; then :; fi
    shift
    if [ "$1" = "--" ]; then shift; exec "$@"; fi
    exit 0 ;;
  report)
    cat <<'EOF'
# Overhead  Shared Object  Symbol                  Source:Line
    62.30%  libc.so.6       [.] strcmp              strcmp+172
    24.80%  slow            [.] strcmp@plt          strcmp@plt+4
    12.90%  slow            [.] main                slow.c:7
EOF
    exit 0 ;;
esac
exit 0
PERF
chmod +x "fake-perf"

cat > "slow.c" <<'EOF'
#include <stdio.h>
#include <string.h>
/* The slow spot: a linear strcmp scan over the table (slow.c line 7). */
static int find(const char *k)
{
    for (int i = 0; i < 2000; i++)
        if (strcmp(k, "key") == 0) return i;
    return -1;
}
int main(void) { printf("%d\n", find("key")); return 0; }
EOF

if command -v gcc >/dev/null 2>&1; then
  gcc -O2 -g -fno-omit-frame-pointer slow.c -o slow
else
  printf '#!/bin/sh\necho 0\n' > slow
  chmod +x slow
fi
echo "$PWD/slow"

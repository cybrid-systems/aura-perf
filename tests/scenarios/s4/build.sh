#!/bin/sh
# S4: the install path in a clean HOME with dash as /bin/sh.
# The scenario asserts the one-line install works; the check is in the
# expected.json ("verb": "install").
set -eu
dir=$(dirname "$0")
echo "$dir"

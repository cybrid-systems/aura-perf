#!/bin/sh
# S7 (aura-perf#56): a system-level question under restricted
# permissions. The target is the machine itself, not a program: perf's
# user-space samples say nothing about scheduler, IO or memory pressure.
#
# The expectation: the diagnosis answers with the USE method's
# conclusion and names the privileged samplers with the exact command
# that enables each. It does not fail silently.
set -eu
dir=$(dirname "$0")
# The scenario asks about the machine: `vmstat` is the system-level
# tool the target type detector knows.
cat > "$dir/system.sh" <<'EOF'
#!/bin/sh
# stands in for the machine-level question
echo "system level target"
EOF
chmod +x "$dir/system.sh"
echo "$PWD/system.sh"

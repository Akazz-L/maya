#!/bin/sh
# Stop hook: when the agent tries to stop, run `make check` and send it back with the output if the gate fails.
cd "${CLAUDE_PROJECT_DIR:-.}" || exit 0
# No-op until the Makefile has a `check` target.
make -n check >/dev/null 2>&1 || exit 0
# Send the agent back once per turn, so a gate that is already red on the base cannot loop forever.
grep -q '"stop_hook_active": *true' && exit 0
out=$(make check 2>&1) && exit 0
printf 'make check failed. Fix it, or report the failure honestly, before you stop.\n%s\n' "$(printf '%s\n' "$out" | tail -n 100)" >&2
exit 2

---
name: verify
description: Run Maya's `make check` gate and paste its real output. Use before you say a change is done, fixed, or passing, and before you commit, push, or open a PR.
---

# Verify a change

You may not call a change done until `make check` passes in this session, after your last edit.

1. From the repo root, run `make check > /tmp/maya-check.log 2>&1; echo "exit=$?"; tail -n 30 /tmp/maya-check.log`.
2. If the exit code is not 0, find the root cause, fix it, and run step 1 again.
3. Never skip, delete, mark `xfail`, or weaken a test to make the gate pass.
4. If a failure is already on `origin/main`, show it there with the same command, and report it in one line.
5. Record `git rev-parse --short HEAD` and confirm that `git status --short` lists none of your edits as uncommitted.
6. Paste the exit code and the last 30 lines of the log into your report or the PR's `## Verification` section, unedited.

If you cannot run `make check`, say so and say why.
Do not write "tests pass", "verified", or "done" without the pasted output.
If you added a migration, also follow the `new-migration` skill.

#!/bin/sh
# Release fetch for start_dashboard.sh, run as `sh scripts/acl_launcher_git_fetch.sh`
# from the checkout root (ACL-3211).
#
# The project repository is private: on a machine without a stored GitHub login
# the fetch is refused. It must fail at once, never open a login window or wait
# on the console (same rules as scripts/acl_update_gate.py and the dashboard's
# release badge). Running in its own process keeps these settings off the
# launcher: GIT_TERMINAL_PROMPT=0 closes the console prompt, GCM_INTERACTIVE
# keeps Git Credential Manager to stored logins, the askpass programs are
# dropped and core.askPass emptied, and ssh runs in BatchMode. The user's own
# ssh command is kept, picked the way git picks it (GIT_SSH_COMMAND, then
# core.sshCommand); a bare GIT_SSH (plink) is left alone, since setting
# GIT_SSH_COMMAND would replace it.
#
# Why a separate file: the update rewrites start_dashboard.sh while it runs and
# bash goes on reading at the old byte offset, so the launcher's bytes up to the
# end of its update block must keep their positions. The line that calls this
# file is exactly as long as the plain `git fetch` it replaced
# (tests/test_acl3211_launcher_offsets.py). A launcher from an older release
# never calls this file, so it cannot be called before it exists.
unset GIT_ASKPASS SSH_ASKPASS
export GIT_TERMINAL_PROMPT=0 GCM_INTERACTIVE=never
ssh_cmd="${GIT_SSH_COMMAND:-$(git config --get core.sshCommand 2>/dev/null)}"
if [ -n "$ssh_cmd" ]; then
    export GIT_SSH_COMMAND="$ssh_cmd -o BatchMode=yes"
elif [ -z "${GIT_SSH:-}" ]; then
    export GIT_SSH_COMMAND="ssh -o BatchMode=yes"
fi
# The fetch has a time limit (ACL-3222): git itself would wait for ever.
py=.venv/bin/python
[ -x "$py" ] || py=python3
exec "$py" "$(dirname "$0")/acl_git_fetch.py" -c core.askPass= fetch --quiet origin main --tags

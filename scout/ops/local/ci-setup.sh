#!/usr/bin/env bash
# One-time setup of the local CI on the Windows build machine (WSL Ubuntu-24.04).
# Run as the normal user from the repository: scout/ops/local/ci-setup.sh
#
# The script:
#   1. Installs the system packages for the Playwright test browser (as root through "wsl.exe -u root").
#      The browser stays on this computer. No image gets a browser (E-3).
#   2. Copies ci-poll.sh and local-ci.sh to ~/ci/bin and installs the systemd user timer scout-ci.timer (each 5 minutes).
#   3. Adds the Windows logon task "Scout WSL keep-alive". It keeps WSL on, so the timer runs after a restart.
# Run it again after a change to ci-poll.sh or to the unit files.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
PW_VERSION="$(sed -n 's/^PW_VERSION="\([0-9.]*\)".*/\1/p' "$HERE/../../web/e2e/run.sh")"
DISTRO="${WSL_DISTRO_NAME:-Ubuntu-24.04}"
[[ -n $PW_VERSION ]] || { echo "PW_VERSION not found in scout/web/e2e/run.sh." >&2; exit 1; }

echo "== 1. Playwright $PW_VERSION system packages"
if [[ ${SKIP_PW_DEPS:-} != 1 ]]; then
  wsl.exe -d "$DISTRO" -u root --exec bash -c \
    "cd /tmp && npx -y --prefer-online playwright@$PW_VERSION install-deps chromium"
fi

echo "== 2. Timer"
mkdir -p "$HOME/ci/bin" "$HOME/.config/systemd/user"
install -m 755 "$HERE/ci-poll.sh" "$HOME/ci/bin/ci-poll.sh"
# Older commits have no local-ci.sh. ci-poll.sh gives them this copy.
install -m 755 "$HERE/../ci/local-ci.sh" "$HOME/ci/bin/local-ci.sh"
install -m 644 "$HERE/systemd/scout-ci.service" "$HERE/systemd/scout-ci.timer" "$HOME/.config/systemd/user/"
systemctl --user daemon-reload
systemctl --user enable --now scout-ci.timer
systemctl --user list-timers scout-ci.timer --no-pager

echo "== 3. Windows logon task"
powershell.exe -NoProfile -NonInteractive -Command "
\$a = New-ScheduledTaskAction -Execute 'wsl.exe' -Argument '-d $DISTRO --exec /bin/sleep 3153600000'
\$t = New-ScheduledTaskTrigger -AtLogOn -User \$env:USERNAME
\$s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -Hidden
Register-ScheduledTask -TaskName 'Scout WSL keep-alive' -Action \$a -Trigger \$t -Settings \$s -Force | Out-Null
Get-ScheduledTask -TaskName 'Scout WSL keep-alive' | Select-Object -ExpandProperty State"
echo "Setup done. Logs: ~/ci/logs. Watch: journalctl --user -u scout-ci -f"

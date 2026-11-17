# Install the Windows password dialog for the Scout secrets. Run again after a change to bw-load.sh or bw-unlock.ps1.
#   - Copies bw-load.sh into WSL as ~/.local/bin/scout-bw-load. It does not depend on the branch of the clone.
#   - Copies bw-unlock.ps1 to %USERPROFILE%\.scout. Not AppData: a packaged (MSIX) app sees its own private AppData.
#   - Makes the desktop shortcut "Load Scout secrets".
#   - Adds the logon task "Scout load secrets". It shows the dialog 1 minute after logon when no secrets are loaded.
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File scout\ops\local\bw-unlock-setup.ps1
$ErrorActionPreference = 'Stop'
$Distro = 'Ubuntu-24.04'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$dest = Join-Path $env:USERPROFILE '.scout'
New-Item -ItemType Directory -Force $dest | Out-Null
Copy-Item (Join-Path $here 'bw-unlock.ps1') $dest -Force
$script = Join-Path $dest 'bw-unlock.ps1'

$loader = & wsl.exe -d $Distro --exec wslpath -u ((Join-Path $here 'bw-load.sh') -replace '\\', '/')
& wsl.exe -d $Distro --exec bash -lc "mkdir -p ~/.local/bin && install -m 755 '$loader' ~/.local/bin/scout-bw-load"
if ($LASTEXITCODE -ne 0) { throw 'The copy of bw-load.sh into WSL failed.' }

$psArgs = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$script`""
$shell = New-Object -ComObject WScript.Shell
$lnk = $shell.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) 'Load Scout secrets.lnk'))
$lnk.TargetPath = 'powershell.exe'
$lnk.Arguments = $psArgs
$lnk.IconLocation = 'imageres.dll,77'
$lnk.Save()

$a = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "$psArgs -AtLogon"
$t = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$t.Delay = 'PT1M'
$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 30)
Register-ScheduledTask -TaskName 'Scout load secrets' -Action $a -Trigger $t -Settings $s -Force | Out-Null
# The task "Scout show unlock" has no trigger. The lead agent starts it to show the dialog on the owner's desktop.
$a2 = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $psArgs
$p2 = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive
Register-ScheduledTask -TaskName 'Scout show unlock' -Action $a2 -Principal $p2 -Settings $s -Force | Out-Null
Write-Output "Installed: desktop shortcut 'Load Scout secrets', logon task 'Scout load secrets', WSL command scout-bw-load."

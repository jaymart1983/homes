# Ask for the Bitwarden master password in a Windows dialog. Then load the AiAutomation folder into RAM in WSL.
# The logon task "Scout load secrets" and the desktop shortcut "Load Scout secrets" run this script
# (bw-unlock-setup.ps1 installs both). The password goes to bw-load.sh on stdin. It is not on a command line.
param([switch]$AtLogon)

# Continue: PowerShell 5.1 makes each stderr line of wsl.exe an error record. With Stop, a WSL warning ends the script.
$ErrorActionPreference = 'Continue'
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
# The log holds the steps and the loader output. It never holds the password.
$Log = Join-Path $env:LOCALAPPDATA 'Scout\bw-unlock.log'
Start-Transcript -Path $Log -Force | Out-Null
trap {
    Show-Result "Error: $_`n`nLog: $Log" 'Error'
    exit 1
}
$Distro = 'Ubuntu-24.04'

# A hidden window that stays on top. Each message box uses it as owner, so the box shows in front of other windows.
$top = New-Object System.Windows.Forms.Form -Property @{ TopMost = $true; ShowInTaskbar = $false; Opacity = 0 }
$top.Show()
function Show-Result([string]$Text, [string]$Icon) {
    $top.Activate()
    [System.Windows.Forms.MessageBox]::Show($top, $Text, 'Scout secrets', 'OK', $Icon) | Out-Null
}

# Do nothing at logon when the secrets are already in RAM.
$status = & wsl.exe -d $Distro --exec bash -lc 'scout-bw-load --status' 2>&1 | Out-String
if ($AtLogon -and $status -match 'Loaded variables: \S') { exit 0 }

$form = New-Object System.Windows.Forms.Form
$form.Text = 'Scout secrets'
$form.Size = New-Object System.Drawing.Size(360, 160)
$form.StartPosition = 'CenterScreen'
$form.FormBorderStyle = 'FixedDialog'
$form.MaximizeBox = $false
$form.MinimizeBox = $false
$form.TopMost = $true

$label = New-Object System.Windows.Forms.Label
$label.Text = 'Bitwarden master password'
$label.Location = New-Object System.Drawing.Point(12, 14)
$label.AutoSize = $true
$form.Controls.Add($label)

$box = New-Object System.Windows.Forms.TextBox
$box.UseSystemPasswordChar = $true
$box.Location = New-Object System.Drawing.Point(12, 38)
$box.Width = 320
$form.Controls.Add($box)

$ok = New-Object System.Windows.Forms.Button
$ok.Text = 'Load'
$ok.DialogResult = 'OK'
$ok.Location = New-Object System.Drawing.Point(176, 76)
$form.Controls.Add($ok)
$form.AcceptButton = $ok

$cancel = New-Object System.Windows.Forms.Button
$cancel.Text = 'Cancel'
$cancel.DialogResult = 'Cancel'
$cancel.Location = New-Object System.Drawing.Point(257, 76)
$form.Controls.Add($cancel)
$form.CancelButton = $cancel

$form.Add_Shown({ $form.Activate(); $box.Focus() })
if ($form.ShowDialog() -ne 'OK' -or $box.Text.Length -eq 0) { exit 1 }

# Send UTF-8 without a byte order mark, so that each character of the password arrives as typed.
$OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$pw = $box.Text
$box.Text = ''
$form.Dispose()
# Show a "Loading" window while bw-load.sh runs. The load takes about 1 to 2 minutes.
$wait = New-Object System.Windows.Forms.Form -Property @{
    Text = 'Scout secrets'; Size = New-Object System.Drawing.Size(300, 100); StartPosition = 'CenterScreen'
    FormBorderStyle = 'FixedDialog'; ControlBox = $false; TopMost = $true }
$wl = New-Object System.Windows.Forms.Label -Property @{
    Text = 'Loading secrets. Wait 1 to 2 minutes.'; AutoSize = $true; Location = New-Object System.Drawing.Point(14, 22) }
$wait.Controls.Add($wl)
$wait.Show()
$wait.Refresh()
$out = $pw | & wsl.exe -d $Distro --exec bash -lc 'scout-bw-load --password-stdin' 2>&1 | Out-String
$code = $LASTEXITCODE
$wait.Close()
$pw = $null

if ($code -eq 0) {
    $count = if ($out -match 'Loaded (\d+) variables') { $Matches[1] } else { '?' }
    Show-Result "Loaded $count secrets. The vault is locked again." 'Information'
} else {
    $last = ($out.Trim() -split "`n" | Select-Object -Last 3) -join "`n"
    Show-Result "The load failed.`n`n$last" 'Error'
    exit 1
}

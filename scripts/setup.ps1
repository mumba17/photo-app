# One-time setup on Windows. Run from the repo folder:
#   powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
# Installs Python packages, downloads exiftool, writes a default config, and starts the app at logon.
# Touches nothing in your photo folders.
$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
$data = Join-Path $env:LOCALAPPDATA "PhotoApp"
New-Item -ItemType Directory -Force $data | Out-Null

Write-Host "Installing Python packages..."
python -m pip install --user --quiet -r (Join-Path $repo "requirements.txt")

$etDir = Join-Path $data "exiftool"
$etExe = Join-Path $etDir "exiftool.exe"
if (-not (Test-Path $etExe)) {
    Write-Host "Downloading exiftool..."
    $ver = (Invoke-WebRequest "https://exiftool.org/ver.txt" -UseBasicParsing).Content.Trim()
    $zip = Join-Path $env:TEMP "exiftool-$ver.zip"
    Invoke-WebRequest "https://exiftool.org/exiftool-${ver}_64.zip" -OutFile $zip -UseBasicParsing
    $tmp = Join-Path $env:TEMP "exiftool-$ver"
    Expand-Archive $zip $tmp -Force
    $inner = Get-ChildItem $tmp -Directory | Select-Object -First 1
    New-Item -ItemType Directory -Force $etDir | Out-Null
    Copy-Item (Join-Path $inner.FullName "*") $etDir -Recurse -Force
    Rename-Item (Join-Path $etDir "exiftool(-k).exe") "exiftool.exe"
}

$cfg = Join-Path $data "config.toml"
if (-not (Test-Path $cfg)) {
@"
# Photo app settings. Paths use single quotes so backslashes are literal.
library_root  = 'X:\Media\Photos\Library'
index_roots   = ['X:\Media\Photos']
# Google Drive for desktop folder(s) to pull new uploads from, e.g. 'G:\My Drive\Camera Uploads'
drive_folders = []
import_videos = true
exiftool      = '$etExe'
port          = 8765
"@ | Set-Content -Encoding utf8 $cfg
    Write-Host "Wrote $cfg"
}

$pyw = (Get-Command pythonw -ErrorAction SilentlyContinue).Source
if (-not $pyw) { $pyw = Join-Path (Split-Path (Get-Command python).Source) "pythonw.exe" }
$action = New-ScheduledTaskAction -Execute $pyw -Argument "-m photoapp run --no-browser" -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries
Register-ScheduledTask -TaskName "PhotoApp" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Write-Host "PhotoApp will start at logon. Start it now with:  python -m photoapp run"

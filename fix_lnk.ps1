# Rebuild Launcher.lnk after moving or renaming the folder.
# Icon is stored outside the folder (%LOCALAPPDATA%\CxStudyBrowser\icon.ico) and
# referenced through an environment variable, so it survives folder moves.
# ASCII only.

$ErrorActionPreference = 'SilentlyContinue'

$root    = Split-Path -Parent $MyInvocation.MyCommand.Path
$ws      = New-Object -ComObject WScript.Shell
$iconSrc = Join-Path $root 'icon.ico'
$target  = Join-Path $root 'start.bat'
$store   = Join-Path $env:LOCALAPPDATA 'CxStudyBrowser'
$iconDst = Join-Path $store 'icon.ico'

Write-Host ''
Write-Host "Folder : $root"
Write-Host ''

if (-not (Test-Path -LiteralPath $target)) {
    Write-Host 'ERROR: start.bat not found in this folder.'
    Read-Host 'Press Enter to exit'
    exit 1
}

# ---- copy icon to a location-independent place ----
$iconRef = ''
if (Test-Path -LiteralPath $iconSrc) {
    New-Item -ItemType Directory -Force -Path $store | Out-Null
    Copy-Item -LiteralPath $iconSrc -Destination $iconDst -Force
    if (Test-Path -LiteralPath $iconDst) {
        $iconRef = '%LOCALAPPDATA%\CxStudyBrowser\icon.ico,0'
        Write-Host "Icon copied to: $iconDst"
        Write-Host "Icon reference : $iconRef"
    }
}
if (-not $iconRef) {
    Write-Host 'WARNING: icon.ico not found, shortcut will use default icon.'
}

function New-Lnk($path) {
    Remove-Item -LiteralPath $path -Force
    $s = $ws.CreateShortcut($path)
    $s.TargetPath = $target
    $s.WorkingDirectory = $root
    if ($iconRef) { $s.IconLocation = $iconRef }
    $s.Description = 'Chaoxing study browser'
    $s.Save()
}

# ---- Launcher.lnk inside the folder ----
$lnk = Join-Path $root 'Launcher.lnk'
New-Lnk $lnk
Write-Host 'Launcher.lnk rebuilt'

# ---- Desktop shortcut ----
$answer = Read-Host 'Also create a shortcut on the desktop? (Y/N)'
if ($answer -match '^[Yy]') {
    $desktop = [Environment]::GetFolderPath('Desktop')
    $dlnk = Join-Path $desktop 'Chaoxing Browser.lnk'
    New-Lnk $dlnk
    Write-Host "Desktop shortcut: $dlnk"
}

# ---- verify ----
$check = $ws.CreateShortcut($lnk)
Write-Host ''
Write-Host 'Result:'
Write-Host ("  Target : " + $check.TargetPath)
Write-Host ("  Icon   : " + $check.IconLocation)
Write-Host ("  Target exists : " + (Test-Path -LiteralPath $check.TargetPath))
Write-Host ''
Read-Host 'Press Enter to exit'

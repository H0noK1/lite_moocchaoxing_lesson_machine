# Wipe all login data from the browser profile.
# Run this before handing the folder to someone else, or when you want a clean logout.
# ASCII only.

$ErrorActionPreference = 'SilentlyContinue'

$root    = Split-Path -Parent $MyInvocation.MyCommand.Path
$profile = Join-Path $root 'profile'

Write-Host ''
Write-Host 'This will delete all saved login data for this browser:'
Write-Host '  cookies, local storage, session storage, indexeddb, cache'
Write-Host ''
$answer = Read-Host 'Continue? (Y/N)'
if ($answer -notmatch '^[Yy]') {
    Write-Host 'Cancelled.'
    Start-Sleep -Seconds 2
    exit 0
}

# 1) close browser and daemon first
Write-Host 'Closing browser ...'
Get-CimInstance Win32_Process -Filter "Name='cxdaemon.exe'" -ErrorAction SilentlyContinue |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like '*daemon*' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Get-CimInstance Win32_Process -Filter "Name='msedge.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like "*$root*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 6

if (-not (Test-Path -LiteralPath $profile)) {
    Write-Host 'No profile found, nothing to clean.'
    Start-Sleep -Seconds 2
    exit 0
}

# 2) remove login-related data
$targets = @(
    'Default\Network\Cookies',
    'Default\Network\Cookies-journal',
    'Default\Network\Cookies-wal',
    'Default\Network\Cookies-shm',
    'Default\Local Storage',
    'Default\Session Storage',
    'Default\IndexedDB',
    'Default\Web Data',
    'Default\Login Data',
    'Default\Login Data-journal',
    'Default\History',
    'Default\History-journal',
    'Default\Sessions',
    'Default\Sessions_Encrypted',
    'Default\Cache',
    'Default\Code Cache',
    'Default\GPUCache'
)

$removed = 0
foreach ($t in $targets) {
    $p = Join-Path $profile $t
    if (Test-Path -LiteralPath $p) {
        Remove-Item -LiteralPath $p -Recurse -Force -ErrorAction SilentlyContinue
        if (-not (Test-Path -LiteralPath $p)) {
            Write-Host ("  removed: " + $t)
            $removed++
        } else {
            Write-Host ("  FAILED : " + $t + "  (file still in use, close all browser windows)")
        }
    }
}

# 3) also clear saved state files
foreach ($f in @('Local State','Last Browser','Last Version')) {
    $p = Join-Path $profile $f
    if (Test-Path -LiteralPath $p) {
        Remove-Item -LiteralPath $p -Force -ErrorAction SilentlyContinue
    }
}

Write-Host ''
Write-Host ("Done. Removed $removed item(s).")
Write-Host 'Next launch will start logged out.'
Write-Host ''
Read-Host 'Press Enter to exit'

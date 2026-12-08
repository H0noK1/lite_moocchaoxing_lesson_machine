# Chaoxing Study Browser launcher
# ASCII ONLY. Windows PowerShell 5.1 reads .ps1 as ANSI/GBK when there is no BOM,
# so any CJK text here breaks parsing the moment the BOM is lost.

$ErrorActionPreference = 'SilentlyContinue'

$root    = Split-Path -Parent $MyInvocation.MyCommand.Path
$profile = Join-Path $root 'profile'
$daemon  = Join-Path $root 'daemon.py'
$exeD    = Join-Path $root 'cxdaemon.exe'
$logFile = Join-Path $root 'launch.log'

function Log($m) {
    $line = "[{0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $m
    try { Add-Content -LiteralPath $logFile -Value $line -Encoding UTF8 } catch {}
}

# ============ keep Launcher.lnk healthy ============
# People unzip this folder somewhere else; the bundled .lnk still points at the
# packer's path. Repair it silently on every launch so the icon always shows.
function Repair-Shortcut {
    $iconSrc = Join-Path $root 'icon.ico'
    $store   = Join-Path $env:LOCALAPPDATA 'CxStudyBrowser'
    $iconDst = Join-Path $store 'icon.ico'
    $target  = Join-Path $root 'start.bat'

    if ((Test-Path -LiteralPath $iconSrc) -and -not (Test-Path -LiteralPath $iconDst)) {
        New-Item -ItemType Directory -Force -Path $store | Out-Null
        Copy-Item -LiteralPath $iconSrc -Destination $iconDst -Force
    }

    $iconRef = ''
    if (Test-Path -LiteralPath $iconDst) { $iconRef = '%LOCALAPPDATA%\CxStudyBrowser\icon.ico,0' }

    $wsx = New-Object -ComObject WScript.Shell
    foreach ($lnk in @((Join-Path $root 'Launcher.lnk'))) {
        $needFix = $true
        if (Test-Path -LiteralPath $lnk) {
            $cur = $wsx.CreateShortcut($lnk)
            if ($cur.TargetPath -eq $target -and $cur.WorkingDirectory -eq $root -and $cur.IconLocation -eq $iconRef) {
                $needFix = $false
            }
        }
        if ($needFix) {
            Remove-Item -LiteralPath $lnk -Force -ErrorAction SilentlyContinue
            $s = $wsx.CreateShortcut($lnk)
            $s.TargetPath = $target
            $s.WorkingDirectory = $root
            if ($iconRef) { $s.IconLocation = $iconRef }
            $s.Description = 'Chaoxing study browser'
            $s.Save()
            Log 'Launcher.lnk repaired'
        }
    }
}

# ============ locate Edge ============
function Find-Edge {
    $cands = @(
        "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
        "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe",
        "$env:LOCALAPPDATA\Microsoft\Edge\Application\msedge.exe"
    )
    foreach ($c in $cands) {
        if ($c -and (Test-Path -LiteralPath $c)) { return $c }
    }
    $cmd = Get-Command msedge.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    return $null
}

# ============ locate Python (fallback only) ============
function Find-PythonW {
    $tried = New-Object System.Collections.Generic.List[string]
    $cands = New-Object System.Collections.Generic.List[object]

    function Add-Cand($exePath) {
        if (-not $exePath) { return }
        if (-not (Test-Path -LiteralPath $exePath)) { return }
        foreach ($c in $cands) { if ($c.exe -ieq $exePath) { return } }
        $dir  = Split-Path $exePath -Parent
        $pw   = Join-Path $dir 'pythonw.exe'
        $site = Join-Path $dir 'Lib\site-packages\websocket'
        $cands.Add([pscustomobject]@{
            exe   = $exePath
            pyw   = $(if (Test-Path -LiteralPath $pw) { $pw } else { $exePath })
            hasWS = (Test-Path -LiteralPath $site)
            dir   = $dir
        }) | Out-Null
    }

    $dirs = @("$env:LOCALAPPDATA\Programs\Python", "$env:ProgramFiles",
              "${env:ProgramFiles(x86)}", "C:\", "D:\", "E:\")
    foreach ($d in $dirs) {
        if (-not (Test-Path -LiteralPath $d)) { continue }
        $subs = Get-ChildItem -LiteralPath $d -Directory -ErrorAction SilentlyContinue |
                Where-Object { $_.Name -match '^Python\s?3' }
        foreach ($s in $subs) {
            $p = Join-Path $s.FullName 'python.exe'
            $tried.Add($p) | Out-Null
            Add-Cand $p
        }
        $p2 = Join-Path $d 'python.exe'
        $tried.Add($p2) | Out-Null
        Add-Cand $p2
    }

    $cmdPy = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($cmdPy) { $tried.Add("PATH:" + $cmdPy.Source) | Out-Null; Add-Cand $cmdPy.Source }

    $pyCmd = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($pyCmd) {
        $real = & $pyCmd.Source -3 -c "import sys;print(sys.executable)" 2>$null
        if ($real) {
            $real = $real.Trim()
            $tried.Add("PY:" + $real) | Out-Null
            Add-Cand $real
        }
    }

    foreach ($rr in @('HKLM:\SOFTWARE\Python\PythonCore', 'HKCU:\SOFTWARE\Python\PythonCore',
                      'HKLM:\SOFTWARE\WOW6432Node\Python\PythonCore')) {
        if (-not (Test-Path $rr)) { continue }
        foreach ($ver in (Get-ChildItem $rr -ErrorAction SilentlyContinue)) {
            $val = Get-ItemProperty -Path (Join-Path $ver.PSPath 'InstallPath') -ErrorAction SilentlyContinue
            $d2 = $val.'(default)'
            if (-not $d2) { $d2 = $val.'ExecutablePath' }
            if (-not $d2) { continue }
            $p = Join-Path (Split-Path $d2 -Parent) 'python.exe'
            $tried.Add($p) | Out-Null
            Add-Cand $p
        }
    }

    $withWS = $cands | Where-Object { $_.hasWS }
    if ($withWS) {
        return @{ pick = ($withWS | Select-Object -First 1); all = $cands; tried = $tried; hasDep = $true }
    }
    return @{ pick = ($cands | Select-Object -First 1); all = $cands; tried = $tried; hasDep = $false }
}

# ==================== main ====================
Repair-Shortcut

Log '----------------------------------------'
Log "root = $root"

$edge = Find-Edge
if (-not $edge) {
    Log 'ERROR: Edge not found'
    Write-Host 'Microsoft Edge not found.'
    exit 1
}
Log "edge = $edge"

if (-not (Test-Path -LiteralPath $profile)) {
    New-Item -ItemType Directory -Path $profile -Force | Out-Null
    Log 'profile created'
}

# Aggressive but safe set: stops Edge from re-downloading component packs,
# telemetry, crash dumps and model files, which is what made the folder huge.
$disableFeatures = @(
    'CalculateNativeWinOcclusion',
    'OptimizationHints',
    'OptimizationGuideModelDownloading',
    'InterestFeedContentSuggestions',
    'AutofillServerCommunication',
    'Translate',
    'MediaRouter',
    'SegmentationPlatform',
    'OptimizationTargetPrediction'
) -join ','

$argList = @(
    "--user-data-dir=$profile",
    "--autoplay-policy=no-user-gesture-required",
    "--disable-background-timer-throttling",
    "--disable-renderer-backgrounding",
    "--disable-backgrounding-occluded-windows",
    "--disable-component-update",
    "--disable-background-networking",
    "--disable-breakpad",
    "--disable-client-side-phishing-detection",
    "--disable-domain-reliability",
    "--disable-default-apps",
    "--no-pings",
    "--no-service-autorun",
    "--disable-features=$disableFeatures",
    "--mute-audio",
    "--remote-debugging-port=9222",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-sync",
    "https://mooc1.chaoxing.com/"
)

# ---- reuse a healthy instance, otherwise clean leftovers and launch ----
$allEdge  = Get-CimInstance Win32_Process -Filter "Name='msedge.exe'" -ErrorAction SilentlyContinue |
            Where-Object { $_.CommandLine -and $_.CommandLine -like "*$profile*" }
$mainEdge = $allEdge | Where-Object { $_.CommandLine -notmatch '--type=' }

if ($mainEdge) {
    $mpid = ($mainEdge | Select-Object -First 1).ProcessId
    Log "browser already running (pid $mpid), skip launch"
} else {
    if ($allEdge) {
        Log ('cleaning ' + ($allEdge | Measure-Object).Count + ' leftover process(es)')
        $allEdge | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
        Start-Sleep -Seconds 3
    }

    # Do not restore the previous session, otherwise windows accumulate.
    $prefFile = Join-Path $profile 'Default\Preferences'
    if (Test-Path -LiteralPath $prefFile) {
        try {
            $pj = Get-Content -LiteralPath $prefFile -Raw -Encoding UTF8 | ConvertFrom-Json
            if (-not $pj.session) {
                $pj | Add-Member -NotePropertyName session -NotePropertyValue ([pscustomobject]@{}) -Force
            }
            $pj.session | Add-Member -NotePropertyName restore_on_startup -NotePropertyValue 5 -Force
            $pj.session | Add-Member -NotePropertyName startup_urls -NotePropertyValue @() -Force
            $pj | ConvertTo-Json -Depth 100 -Compress | Set-Content -LiteralPath $prefFile -Encoding UTF8
            Log 'session restore disabled (restore_on_startup=5)'
        } catch {
            Log 'could not update Preferences, skip'
        }
    }

    try {
        Start-Process -FilePath $edge -ArgumentList $argList -ErrorAction Stop
        Log 'Edge started'
    } catch {
        Log ("Edge start failed: " + $_.Exception.Message)
    }
}

Start-Sleep -Seconds 4

# ---- daemon: bundled exe first, system python as fallback ----
Log 'starting daemon ...'

$useExe = $false
if (Test-Path -LiteralPath $exeD) {
    $useExe = $true
    if (Test-Path -LiteralPath $daemon) {
        if ((Get-Item -LiteralPath $daemon).LastWriteTime -gt (Get-Item -LiteralPath $exeD).LastWriteTime.AddSeconds(2)) {
            Log 'daemon.py is newer than cxdaemon.exe, will try python first'
            $useExe = $false
        }
    }
}

if ($useExe) {
    $running = Get-CimInstance Win32_Process -Filter "Name='cxdaemon.exe'"
    if ($running) {
        Log 'daemon already running (bundled)'
    } else {
        Start-Process -FilePath $exeD -WindowStyle Hidden
        Start-Sleep -Seconds 2
        $alive = Get-CimInstance Win32_Process -Filter "Name='cxdaemon.exe'"
        if ($alive) { Log 'daemon started (bundled cxdaemon.exe)' }
        else { Log 'daemon exited immediately, check daemon.log' }
    }
    return
}

Log 'trying system python (daemon.py)'
$pyResult = Find-PythonW

if ($pyResult.all.Count -gt 0) {
    foreach ($c in $pyResult.all) {
        Log ("  candidate: " + $c.exe + "  websocket-client: " + $(if ($c.hasWS) { 'yes' } else { 'no' }))
    }
}

$pick = $pyResult.pick
if (-not $pick) {
    Log 'python NOT found. tried:'
    foreach ($t in ($pyResult.tried | Select-Object -Unique)) { Log ("    " + $t) }
    Log 'daemon skipped: no bundled exe and no python'
} elseif (-not $pyResult.hasDep) {
    Log ("python found but websocket-client missing: " + $pick.exe)
    Log ('run: "' + $pick.exe + '" -m pip install websocket-client')
    Log 'daemon skipped: missing dependency'
} elseif (-not (Test-Path -LiteralPath $daemon)) {
    Log 'daemon skipped: daemon.py missing'
} else {
    $running = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" |
               Where-Object { $_.CommandLine -like '*daemon.py*' }
    if ($running) {
        Log 'daemon already running'
    } else {
        Start-Process -FilePath $pick.pyw -ArgumentList "`"$daemon`"" -WindowStyle Hidden
        Start-Sleep -Seconds 2
        $alive = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" |
                 Where-Object { $_.CommandLine -like '*daemon.py*' }
        if ($alive) { Log ("daemon started (" + (Split-Path $pick.pyw -Leaf) + ")") }
        else { Log 'daemon exited immediately, check daemon.log' }
    }
}

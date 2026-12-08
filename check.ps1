$ErrorActionPreference = 'SilentlyContinue'

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$out  = Join-Path $root 'check.txt'

$lines = New-Object System.Collections.Generic.List[string]
function W($s) { $lines.Add($s) }

W '=============================='
W ("time      : " + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'))
W ("folder    : " + $root)
W ''

# ---------- OS ----------
W '[1] Windows'
W ("  " + [System.Environment]::OSVersion.VersionString)
W ("  PSVersion : " + $PSVersionTable.PSVersion.ToString())
W ''

# ---------- Edge ----------
W '[2] Edge'
$edgeCand = @(
    "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
    "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe",
    "$env:LOCALAPPDATA\Microsoft\Edge\Application\msedge.exe"
)
$found = $null
foreach ($c in $edgeCand) {
    if (Test-Path -LiteralPath $c) {
        W ("  OK   " + $c)
        if (-not $found) { $found = $c }
    } else {
        W ("  MISS " + $c)
    }
}
$cmdEdge = Get-Command msedge.exe -ErrorAction SilentlyContinue
if ($cmdEdge) { W ("  PATH " + $cmdEdge.Source) } else { W '  PATH not found' }
if ($found) {
    $ver = (Get-Item -LiteralPath $found).VersionInfo.ProductVersion
    W ("  version : " + $ver)
}
W ''

# ---------- Python ----------
W '[3] Python'
$pyCand = @(
    "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe",
    "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
    "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe",
    "C:\Python313\python.exe"
)
$py = $null
foreach ($c in $pyCand) {
    if (Test-Path -LiteralPath $c) {
        W ("  OK   " + $c)
        if (-not $py) { $py = $c }
    } else {
        W ("  MISS " + $c)
    }
}
$cmdPy = Get-Command python.exe -ErrorAction SilentlyContinue
if ($cmdPy) { W ("  PATH " + $cmdPy.Source); if (-not $py) { $py = $cmdPy.Source } } else { W '  PATH not found' }

if ($py) {
    $v = & $py --version 2>&1
    W ("  version : " + $v)
    $ws = & $py -c "import websocket; print(websocket.__version__)" 2>&1
    if ($LASTEXITCODE -eq 0) { W ("  websocket-client : OK " + $ws) }
    else { W "  websocket-client : MISSING  <-- daemon will not run" }
    $enc = & $py -c "import sys; print(sys.getdefaultencoding())" 2>&1
    W ("  default encoding : " + $enc)
}
W ''

# ---------- files ----------
W '[4] Files'
foreach ($n in @('start.bat','launch.ps1','daemon.py','stop.bat','stop.py','icon.ico')) {
    $p = Join-Path $root $n
    if (Test-Path -LiteralPath $p) {
        $len = (Get-Item -LiteralPath $p).Length
        W ("  OK   {0,-14} {1} bytes" -f $n, $len)
    } else {
        W ("  MISS {0}" -f $n)
    }
}
W ("  profile dir : " + $(if (Test-Path -LiteralPath (Join-Path $root 'profile')) { 'exists' } else { 'not created yet' }))
W ''

# ---------- launch.ps1 encoding ----------
W '[5] launch.ps1 encoding'
$lp = Join-Path $root 'launch.ps1'
if (Test-Path -LiteralPath $lp) {
    $bytes = [System.IO.File]::ReadAllBytes($lp)
    $nonAscii = 0
    foreach ($b in $bytes) { if ($b -gt 127) { $nonAscii++ } }
    $bom = ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF)
    W ("  non-ASCII bytes : " + $nonAscii + $(if ($nonAscii -gt 0) { '   <-- MUST BE 0' } else { '' }))
    W ("  has BOM         : " + $bom)
    $errs = $null
    [System.Management.Automation.Language.Parser]::ParseFile($lp, [ref]$null, [ref]$errs) | Out-Null
    if ($errs -and $errs.Count -gt 0) {
        W ("  parse errors    : " + $errs.Count + "   <-- THIS IS WHY launcher fails")
        foreach ($e in $errs | Select-Object -First 3) {
            W ("    line " + $e.Extent.StartLineNumber + ": " + $e.Message)
        }
    } else {
        W '  parse           : OK'
    }
}
W ''

# ---------- port ----------
W '[6] Port 9222'
$conn = Get-NetTCPConnection -LocalPort 9222 -ErrorAction SilentlyContinue
if ($conn) {
    foreach ($c in $conn) { W ("  in use by PID " + $c.OwningProcess + " state " + $c.State) }
} else {
    W '  free'
}
W ''

# ---------- running ----------
W '[7] Running processes'
$e = Get-CimInstance Win32_Process -Filter "Name='msedge.exe'" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -like '*刷课*' -or $_.CommandLine -like '*CxStudy*' -or $_.CommandLine -like '*remote-debugging-port*' }
if ($e) { foreach ($p in $e) { W ("  msedge PID " + $p.ProcessId) } } else { W '  no study-browser edge instance' }
$d = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -like '*daemon' }
if ($d) { foreach ($p in $d) { W ("  daemon PID " + $p.ProcessId) } } else { W '  no daemon' }
W ''

# ---------- existing logs ----------
W '[8] Existing logs'
foreach ($n in @('launch.log','daemon.log')) {
    $p = Join-Path $root $n
    W ("  --- " + $n + " ---")
    if (Test-Path -LiteralPath $p) {
        $tail = Get-Content -LiteralPath $p -Encoding UTF8 -ErrorAction SilentlyContinue | Select-Object -Last 12
        if ($tail) { foreach ($t in $tail) { W ("    " + $t) } } else { W '    (empty)' }
    } else {
        W '    (not found)'
    }
}
W ''

# ---------- live launch test ----------
W '[9] Live launch test'
W '  starting launch.ps1 directly, capturing errors...'
$job = Start-Job -ScriptBlock {
    param($p)
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $p 2>&1
} -ArgumentList $lp
$done = Wait-Job $job -Timeout 30
$jobOut = Receive-Job $job -ErrorAction SilentlyContinue
if ($jobOut) { foreach ($o in $jobOut) { W ("  " + $o) } } else { W '  (no console output)' }
Remove-Job $job -Force
Start-Sleep -Seconds 6
W '  after 6s:'
$conn2 = Get-NetTCPConnection -LocalPort 9222 -ErrorAction SilentlyContinue
if ($conn2) { W '    9222 LISTENING' } else { W '    9222 not listening' }
$e2 = Get-CimInstance Win32_Process -Filter "Name='msedge.exe'" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -like '*remote-debugging-port*' -or $_.CommandLine -like '*CxStudy*' -or $_.CommandLine -like '*刷课*' }
if ($e2) { foreach ($p in $e2) { W ("    msedge PID " + $p.ProcessId) } } else { W '    no edge instance' }
W ''

W '=============================='
W 'CHECK END'

$lines | Out-File -LiteralPath $out -Encoding UTF8
Write-Host ''
Write-Host ("Result written to: " + $out)
Write-Host ''
$lines | ForEach-Object { Write-Host $_ }

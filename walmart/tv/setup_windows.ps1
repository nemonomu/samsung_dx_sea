[CmdletBinding()]
param([switch]$CheckOnly)

$ErrorActionPreference = 'Stop'
$tvDir = $PSScriptRoot
$projectRoot = Split-Path (Split-Path $tvDir -Parent) -Parent
$mainPython = Join-Path $tvDir '.venv\Scripts\python.exe'
$browserPython = Join-Path $tvDir 'seleniumbase-venv\Scripts\python.exe'
$mainLock = Join-Path $tvDir 'requirements-lab.lock'
$browserLock = Join-Path $tvDir 'requirements-seleniumbase.lock'

function Find-Python311 {
    $candidates = @()
    $py = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($py) { $candidates += ,@($py.Source, '-3.11') }
    $python = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($python) { $candidates += ,@($python.Source) }
    if ($env:LOCALAPPDATA) { $candidates += ,@(Join-Path $env:LOCALAPPDATA 'Programs\Python\Python311\python.exe') }
    foreach ($candidate in $candidates) {
        try {
            $exe = $candidate[0]
            $prefix = @($candidate | Select-Object -Skip 1)
            & $exe @prefix -c 'import sys;sys.exit(not (sys.version_info[:2]==(3,11) and sys.maxsize>2**32))' 2>$null
            if ($LASTEXITCODE -eq 0) { return ,$candidate }
        } catch { }
    }
    return $null
}

function Find-Chrome {
    $paths = @()
    foreach ($base in @($env:ProgramFiles, ${env:ProgramFiles(x86)}, $env:LOCALAPPDATA)) {
        if ($base) { $paths += (Join-Path $base 'Google\Chrome\Application\chrome.exe') }
    }
    $command = Get-Command chrome.exe -ErrorAction SilentlyContinue
    if ($command) { $paths += $command.Source }
    foreach ($path in $paths) { if (Test-Path -LiteralPath $path -PathType Leaf) { return $path } }
    return $null
}

$lockPath = Join-Path ([IO.Path]::GetTempPath()) 'samsung-dx-sea-walmart-tv.lock'
$lockStream = [IO.File]::Open($lockPath, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::ReadWrite)
try {
    try { $lockStream.Lock(0, 1) }
    catch { throw 'A Walmart TV batch or setup is already running. Finish it before installing dependencies.' }

foreach ($required in @('common\setup.py', 'common\walmart_base.py', 'common\base_crawler.py', 'common\data_extractor.py', 'common\alert_hhp_monitor.py', 'walmart\__init__.py', 'walmart\tv\wmart_tv_launcher.py')) {
    if (-not (Test-Path -LiteralPath (Join-Path $projectRoot $required) -PathType Leaf)) {
        throw "Missing $required. Extract the complete Walmart TV distribution; the tv folder alone is insufficient."
    }
}
foreach ($path in @($mainLock, $browserLock)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Missing lock file: $path" }
}

$systemPython = Find-Python311
if (-not $systemPython) { throw '64-bit Python 3.11 not found. Install it for the current user and rerun setup.' }

$chrome = Find-Chrome
if (-not $chrome) { throw 'Google Chrome not found. Install Chrome and rerun setup.' }

if (-not $CheckOnly) {
    $exe = $systemPython[0]
    $prefix = @($systemPython | Select-Object -Skip 1)
    foreach ($path in @($mainPython, $browserPython)) {
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
            $venv = Split-Path (Split-Path $path -Parent) -Parent
            & $exe @prefix -m venv $venv
            if ($LASTEXITCODE -ne 0) { throw "Could not create Python environment: $venv" }
        }
    }
    & $mainPython -m pip install -r $mainLock 'psycopg2-binary==2.9.13' 'pytz==2026.6' 'pillow==13.0.0' 'webdriver-manager==4.1.2'
    if ($LASTEXITCODE -ne 0) { throw 'Main environment installation failed.' }
    & $browserPython -m pip install -r $browserLock
    if ($LASTEXITCODE -ne 0) { throw 'SeleniumBase environment installation failed.' }

}

foreach ($path in @($mainPython, $browserPython)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Python environment missing: $path" }
    & $path -c 'import sys;sys.exit(not (sys.version_info[:2]==(3,11) and sys.maxsize>2**32))'
    if ($LASTEXITCODE -ne 0) { throw "Wrong Python version or architecture: $path" }
    & $path -m pip check
    if ($LASTEXITCODE -ne 0) { throw "Dependency check failed: $path" }
}
& $mainPython -c 'import scrapling,curl_cffi,psycopg2,pytz,PIL,webdriver_manager,DrissionPage'
if ($LASTEXITCODE -ne 0) { throw 'A main collector dependency is missing.' }
& $browserPython -c 'import seleniumbase,psutil'
if ($LASTEXITCODE -ne 0) { throw 'A SeleniumBase dependency is missing.' }
Write-Host 'Environment check passed. Configure config.py and ZENROWS_API_KEY locally; no DB or retailer connection was made.'
} finally {
    $lockStream.Dispose()
}

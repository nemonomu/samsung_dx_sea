[CmdletBinding()]
param([string]$Destination)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
if (-not $Destination) {
    $outDir = Join-Path $projectRoot 'dist'
    New-Item -ItemType Directory -Path $outDir -Force | Out-Null
    $Destination = Join-Path $outDir ('walmart-us-tv-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.zip')
}
$Destination = [IO.Path]::GetFullPath($Destination)
if (Test-Path -LiteralPath $Destination) { throw "Destination already exists: $Destination" }
$parent = Split-Path $Destination -Parent
if (-not (Test-Path -LiteralPath $parent -PathType Container)) { throw "Destination directory not found: $parent" }

$files = @(
    '.gitignore',
    'common/__init__.py', 'common/setup.py', 'common/base_crawler.py', 'common/walmart_base.py',
    'common/data_extractor.py', 'common/alert_hhp_monitor.py', 'common/sea_telegram.py', 'walmart/__init__.py',
    'walmart/tv/__init__.py', 'walmart/tv/wmart_tv_launcher.py', 'walmart/tv/wmart_tv_crawl.py',
    'walmart/tv/wmart_tv_main.py', 'walmart/tv/wmart_tv_bsr.py', 'walmart/tv/wmart_tv_dt.py',
    'walmart/tv/wmart_tv_dt_update.py', 'walmart/tv/wmart_tv_next_data.py', 'walmart/tv/wmart_tv_render.py',
    'common/tv_collection_receipt.py', 'common/tv_rating_evidence.py',
    'walmart/tv/btf_hash.py', 'walmart/tv/listing_quota.py',
    'walmart/tv/wmart_tv_save_recovery.py', 'walmart/tv/wmart_tv_replay_saves.py',
    'walmart/tv/lab_batch.py', 'walmart/tv/lab_chain.py', 'walmart/tv/lab_full_miss.py',
    'walmart/tv/lab_listing.py', 'walmart/tv/lab_next_data.py', 'walmart/tv/lab_partial_recovery.py',
    'walmart/tv/lab_saved_full.py', 'walmart/tv/lab_saved_partial.py', 'walmart/tv/lab_staged_details.py',
    'walmart/tv/lab_transport.py', 'walmart/tv/seleniumbase_adapter.py', 'walmart/tv/seleniumbase_worker.py',
    'walmart/tv/verification_page.py',
    'walmart/tv/walmart_tv_telegram.py', 'walmart/tv/walmart_telegram_setup.ps1', 'walmart/tv/telegram_setup.bat',
    'walmart/tv/seleniumbase_isolation.py', 'walmart/tv/requirements-lab.lock',
    'walmart/tv/requirements-seleniumbase.lock', 'walmart/tv/setup_windows.ps1', 'walmart/tv/setup_windows.bat',
    'walmart/tv/build_distribution.ps1', 'walmart/tv/walmart-config.example.py', 'walmart/tv/walmart_tv_config_check.py',
    'walmart/tv/run_walmart_tv.bat', 'walmart/tv/run_walmart_tv_recovery.bat',
    'walmart/tv/run_walmart_tv_zenrows_recovery.bat', 'walmart/tv/README-walmart-tv-recovery.md'
)
foreach ($name in $files) {
    if (-not (Test-Path -LiteralPath (Join-Path $projectRoot $name) -PathType Leaf)) { throw "Distribution source missing: $name" }
}
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
$archive = [System.IO.Compression.ZipFile]::Open($Destination, [System.IO.Compression.ZipArchiveMode]::Create)
try {
    foreach ($name in $files) {
        [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($archive, (Join-Path $projectRoot $name), $name) | Out-Null
    }
} finally {
    $archive.Dispose()
}
Write-Host "Created $Destination"
Write-Host 'No config.py, credentials, virtual environments, logs, recovery data, or cookies are included.'

param([switch]$Read)
$ErrorActionPreference = 'Stop'
$path = Join-Path $env:LOCALAPPDATA 'WalmartUSTV\telegram.xml'
if ($Read) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        $path = Join-Path $env:LOCALAPPDATA 'CarrefourTV\telegram.xml'
    }
    $config = Import-Clixml -LiteralPath $path
    $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($config.Token)
    try {
        [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
        @{token=[Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr); chat_id=$config.ChatId} | ConvertTo-Json -Compress
    } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
    exit
}
$token = Read-Host 'Paste bot token (input hidden)' -AsSecureString
if ($token.Length -eq 0) { throw 'Token is empty.' }
$ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($token)
try {
    $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr)
    try { $updates = Invoke-RestMethod -Uri "https://api.telegram.org/bot$plain/getUpdates" -TimeoutSec 15 }
    catch { throw 'Telegram connection failed. Check the token and network.' }
    $chats = @($updates.result | ForEach-Object { $_.message.chat } | Where-Object { $_ -and $_.type -eq 'private' } | Select-Object -ExpandProperty id -Unique)
    if ($chats.Count -ne 1) { throw 'Send /start to this bot first; exactly one private chat must be present.' }
    if (Test-Path -LiteralPath $path) { throw 'Walmart Telegram settings already exist; preserve the existing file.' }
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $path) | Out-Null
    @{Token=$token; ChatId=$chats[0]} | Export-Clixml -LiteralPath $path
    Write-Host 'Settings saved for this Windows user.'
} finally { $plain = $null; [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }

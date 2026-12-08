# Runs the LiveKit server on Windows. Keep this window open. Restart it after changing Wi-Fi.
# First use: downloads the official build and checks its published SHA-256.
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'env.ps1')
$version = '1.13.11'
$dir = Join-Path $root 'tools\livekit'
$exe = Join-Path $dir 'livekit-server.exe'
if (-not (Test-Path $exe)) {
    $base = "https://github.com/livekit/livekit/releases/download/v$version"
    $name = "livekit_${version}_windows_amd64.zip"
    $zip = Join-Path $env:TEMP $name
    $sums = Join-Path $env:TEMP 'livekit-checksums.txt'
    Invoke-WebRequest -UseBasicParsing "$base/$name" -OutFile $zip
    Invoke-WebRequest -UseBasicParsing "$base/checksums.txt" -OutFile $sums
    $line = Get-Content $sums | Where-Object { $_ -like "*$name" }
    if (-not $line -or ($line -split '\s+')[0] -ne (Get-FileHash $zip -Algorithm SHA256).Hash) { throw 'LiveKit download failed its checksum' }
    Expand-Archive $zip $dir -Force
}
Write-Host "LiveKit media address: $env:LIVEKIT_NODE_IP"
$ErrorActionPreference = 'Continue'  # the server logs to stderr, which is not a failure
& $exe --config (Join-Path $root 'livekit.yaml') --node-ip $env:LIVEKIT_NODE_IP

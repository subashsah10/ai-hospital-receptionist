# Load before any install or run:  . .\scripts\env.ps1
# Keeps every cache and temp file off C:.
$root = Split-Path -Parent $PSScriptRoot
$cache = Join-Path $root '.cache'
foreach ($d in 'tmp','pip','npm','fastembed','hf') { New-Item -ItemType Directory -Force (Join-Path $cache $d) | Out-Null }
$env:PIP_CACHE_DIR        = Join-Path $cache 'pip'
$env:npm_config_cache     = Join-Path $cache 'npm'
$env:FASTEMBED_CACHE_PATH = Join-Path $cache 'fastembed'
$env:HF_HOME              = Join-Path $cache 'hf'
$env:TEMP                 = Join-Path $cache 'tmp'
$env:TMP                  = $env:TEMP
$env:PYTHONUTF8           = '1'

# LiveKit media is offered on this PC's network address, the setup tested with Chrome.
$net = Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway -and $_.NetAdapter.Status -eq 'Up' } | Select-Object -First 1
$env:LIVEKIT_NODE_IP = if ($net) { @($net.IPv4Address)[0].IPAddress } else { '127.0.0.1' }

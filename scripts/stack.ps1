# Starts the whole demo, each part in its own window:  .\scripts\stack.ps1
# Docker Desktop must be running. Close the windows to stop.
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'env.ps1')
Set-Location $root
$py = Join-Path $root '.venv\Scripts\python.exe'
docker compose up -d --wait
if ($LASTEXITCODE) { throw 'Docker services did not start' }
Push-Location backend
& $py -m alembic upgrade head; if ($LASTEXITCODE) { throw 'Migration failed' }
& $py -m app.db.seed;          if ($LASTEXITCODE) { throw 'Seeding failed' }
& $py -m app.rag.knowledge;    if ($LASTEXITCODE) { throw 'Knowledge index failed' }
Pop-Location
function Start-Part($title, $dir, $command) {
    $full = ". '$root\scripts\env.ps1'; `$host.UI.RawUI.WindowTitle='$title'; Set-Location '$dir'; $command"
    Start-Process powershell -ArgumentList '-NoExit', '-ExecutionPolicy', 'Bypass', '-Command', $full
}
Start-Part 'LiveKit'  $root "& '$root\scripts\livekit.ps1'"
Start-Part 'Backend'  "$root\backend" "& '$py' -m uvicorn app.main:app --host 127.0.0.1 --port 8000"
Start-Part 'Voice'    "$root\backend" "& '$py' -m app.voice.worker start"
Start-Part 'Frontend' "$root\frontend" 'npm run start'
Write-Host 'Caller: http://localhost:3000/call   Dashboard: http://localhost:3000/dashboard'

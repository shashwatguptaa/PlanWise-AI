[CmdletBinding()]
param([switch]$Restart)
$ErrorActionPreference = "Stop"
Push-Location -LiteralPath $PSScriptRoot
try {
    $python = (Resolve-Path -LiteralPath ".venv\Scripts\python.exe").Path
    docker compose -p planwise8 -f compose.phase8.yml up -d redis
    if ($LASTEXITCODE -ne 0) { throw "Start Docker Desktop, then retry." }
    foreach ($role in @("worker","beat")) {
        $pidFile = Join-Path $PSScriptRoot "planwise-$role.pid"
        if (Test-Path -LiteralPath $pidFile) {
            $processId = [int](Get-Content -LiteralPath $pidFile -Raw)
            $existing = Get-CimInstance Win32_Process -Filter "ProcessId = $processId"
            if ($existing) {
                if ($existing.CommandLine -notlike "*celery*src.adaptive.workers:app $role*planwise-$role.pid*") {
                    throw "PID $processId belongs to another process. Check $pidFile."
                }
                if (!$Restart) { Write-Output "$role is already running"; continue }
                Stop-Process -Id $processId -ErrorAction Stop
                Wait-Process -Id $processId -Timeout 10 -ErrorAction SilentlyContinue
                if (Get-Process -Id $processId -ErrorAction SilentlyContinue) { throw "$role is still active." }
            }
            if (Test-Path -LiteralPath $pidFile) { Remove-Item -LiteralPath $pidFile }
        }
        $options = @("-m","celery","-A","src.adaptive.workers:app",$role,"--loglevel=INFO","--pidfile=planwise-$role.pid")
        if ($role -eq "worker") {
            $options += @("--pool=solo","--concurrency=1","--hostname=planwise@%h")
        } else {
            $options += @("--schedule=planwise-beat")
        }
        $process = Start-Process -FilePath $python -ArgumentList $options -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -RedirectStandardError "$PSScriptRoot\phase8-$role.log" -RedirectStandardOutput "$PSScriptRoot\phase8-$role-out.log" -PassThru
        Start-Sleep -Seconds 3
        if ($process.HasExited) { throw "$role failed to start. Check phase8-$role.log" }
        Write-Output "Started $role"
    }
} finally {
    Pop-Location
}

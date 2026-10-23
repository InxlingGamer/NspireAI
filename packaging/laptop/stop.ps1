. "$PSScriptRoot\common.ps1"
try {
    $status = Get-PageStatus
    if (-not $status.ok) { Write-Host 'Bridge is not running.'; exit 0 }
    # Retain the exact process object before requesting graceful stop. Never kill.
    $port = [int](Get-Content -LiteralPath (Join-Path $DataHome 'bridge.port'))
    $owner = Get-NetTCPConnection -LocalPort $port -State Listen | Select-Object -First 1
    if (-not $owner) { throw 'Cannot identify bridge process. Try Stop again.' }
    $process = Get-Process -Id $owner.OwningProcess
    $null = $process.Handle
    $reply = (& $Python (Join-Path $PSScriptRoot 'local-check.py') stop) | ConvertFrom-Json
    if (-not $reply.ok) {
        Write-Host 'The calculator page may still be open. Press Esc on the calculator to close NspireAI, then run Stop again.'
        exit 1
    }
    if (-not $process.WaitForExit(30000)) { throw 'Bridge is still shutting down. Check Status and the log; no process was killed.' }
    Write-Host 'Bridge stopped.'
} catch { Write-Host ('[!!] ' + $_.Exception.Message); exit 1 }

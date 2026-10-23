param([switch]$DryRun)
. "$PSScriptRoot\common.ps1"
try {
    $runner = Join-Path $App 'scripts\win\run-bridge.cmd'
    $arguments = Get-LaunchArguments $runner $Log
    if ($DryRun) {
        Write-Host ('PYTHONUNBUFFERED=1 NSPIREAI_NO_TAKEOVER=1 NSPIREAI_FORCE_TAKEOVER=0')
        Write-Host ('cmd.exe ' + $arguments)
        Write-Host ('WorkingDirectory: ' + $App)
        exit 0
    }
    if ((Get-PageStatus).ok) { Write-Host 'Bridge is already running.'; exit 0 }
    if (Test-StudentRunning) { throw 'Close TI-Nspire Student Software first' }
    New-Item -ItemType Directory -Force -Path $DataHome | Out-Null
    if ((Test-Path -LiteralPath $Log) -and (Get-Item -LiteralPath $Log).Length -gt 20MB) {
        Move-Item -LiteralPath $Log -Destination "$Log.old" -Force
    }
    $marker = '=== bridge start ' + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' (shortcut) ==='
    Add-Content -LiteralPath $Log -Value $marker -Encoding UTF8
    $env:PYTHONUNBUFFERED = '1'
    $env:NSPIREAI_NO_TAKEOVER = '1'
    $env:NSPIREAI_FORCE_TAKEOVER = '0'
    $process = Start-Process -FilePath $env:ComSpec -ArgumentList $arguments -WorkingDirectory $App -WindowStyle Hidden -PassThru
    $deadline = (Get-Date).AddSeconds(60)
    do {
        if ((Get-PageStatus).ok) { Write-Host 'Bridge running. Open nspire_ai on the calculator.'; exit 0 }
        $process.Refresh()
        if ($process.HasExited) {
            Get-Content -LiteralPath $Log -Tail 15 | Write-Host
            throw 'Bridge launcher exited. See the log above.'
        }
        # Only look at this launch, not a USB wait line from an earlier run.
        $tail = @(Get-Content -LiteralPath $Log -Tail 100)
        $index = [Array]::LastIndexOf($tail, $marker)
        if ($index -ge 0 -and ($tail[$index..($tail.Count-1)] -match '^waiting for a TI-Nspire CX II on USB')) {
            Write-Host 'Waiting for the calculator: plug it in (USB)'
            Write-Host ('The launcher is running; the control endpoint starts after USB is detected. Log: ' + $Log)
            exit 0
        }
        Start-Sleep -Seconds 1
    } while ((Get-Date) -lt $deadline)
    Write-Host 'Bridge is still starting. Use NspireAI Status to check progress.'
    Write-Host ('Log: ' + $Log)
    exit 1
} catch { Write-Host ('[!!] ' + $_.Exception.Message); exit 1 }

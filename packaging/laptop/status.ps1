param([switch]$NoPrompt)
. "$PSScriptRoot\common.ps1"
try {
    $chat = Get-ChatStatus
    if ($chat.signed_in -and $chat.plan_usage_enabled) { Write-Host 'ChatGPT: signed in (plan usage on)' }
    else { Write-Host 'ChatGPT: not signed in -> run Setup again' }
    $status = Get-PageStatus
    if ($status.ok) {
        Write-Host 'Bridge: running'
        $states = @{none='not opened since the bridge started'; open='open'; closed='closed'; silent='not heard from recently (may be closing or unplugged)'}
        Write-Host ('Calculator page: ' + $states[$status.page_state])
        Write-Host ('Helper restarts: ' + $status.helper_restarts)
    } else {
        Write-Host 'Bridge: not running'
        Write-Host 'Calculator page: not running (no bridge)'
        Write-Host 'Helper restarts: 0'
    }
    Write-Host ('Log: ' + $Log)
    if (-not $NoPrompt) {
        Write-Host 'Press L to open the log in Notepad, any other key to close.'
        if ([Console]::ReadKey($true).Key -eq 'L') { Start-Process notepad.exe -ArgumentList ('"' + $Log + '"') -WindowStyle Normal }
    }
} catch { Write-Host ('[!!] ' + $_.Exception.Message); exit 1 }

$ErrorActionPreference = 'Stop'
$App = Split-Path $PSScriptRoot -Parent
$Package = Split-Path $App -Parent
$Python = Join-Path $App 'bridge\.venv\Scripts\python.exe'
$DataHome = if ($env:NSPIREAI_HOME) { [IO.Path]::GetFullPath($env:NSPIREAI_HOME) } else { Join-Path $env:APPDATA 'NspireAI' }
$env:NSPIREAI_HOME = $DataHome
$Log = Join-Path $DataHome 'bridge.log'
function Test-StudentRunning {
    # Include both editions; winhost currently excludes only the CAS executable.
    return [bool](Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -like 'TI-Nspire*Student Software' })
}
function Get-PageStatus {
    $raw = & $Python (Join-Path $PSScriptRoot 'local-check.py') status
    if ($LASTEXITCODE -ne 0) { throw 'Cannot check bridge status. Run Setup again.' }
    return ($raw | ConvertFrom-Json)
}
function Get-ChatStatus {
    $raw = & $Python (Join-Path $App 'scripts\chatgpt.py') status
    if ($LASTEXITCODE -ne 0) { throw 'Cannot read ChatGPT status. Run Setup again.' }
    return ($raw | ConvertFrom-Json)
}
function Get-LaunchArguments([string]$Runner, [string]$OutputLog) {
    # cmd /s strips the outside quotes; the inner quotes protect both paths.
    return '/d /s /c ""' + $Runner + '" chatgpt >> "' + $OutputLog + '" 2>&1"'
}

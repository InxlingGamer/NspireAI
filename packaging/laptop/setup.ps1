param(
    [switch]$SkipPythonInstall,
    [switch]$SkipSignIn,
    [string]$DesktopDir,
    [switch]$NoShortcuts,
    # Host-only verification: never starts TI Java. Do not use on the laptop.
    [switch]$SkipJavaVersionCheck
)
. "$PSScriptRoot\common.ps1"
function Invoke-Checked([string]$Exe, [string[]]$Arguments) {
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw ('Command failed (exit ' + $LASTEXITCODE + '): ' + $Exe) }
}
function Test-TI([string]$Path) {
    return ((Test-Path -LiteralPath "$Path\lib\navnet.jar") -and
            (Test-Path -LiteralPath "$Path\lib\navnet.dll") -and
            (Test-Path -LiteralPath "$Path\lib\connectors" -PathType Container) -and
            (Test-Path -LiteralPath "$Path\jre\bin\java.exe"))
}
function Find-Python {
    $localPython = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'
    $candidates = @(@{exe='py'; args=@('-3.12')}, @{exe=$localPython; args=@()}, @{exe='python'; args=@()}, @{exe='py'; args=@('-3.11')}, @{exe='py'; args=@('-3.13')})
    $fallback = $null
    foreach ($candidate in $candidates) {
        if (-not (Get-Command $candidate.exe -ErrorAction SilentlyContinue)) { continue }
        $prefix = $candidate.args
        try {
            $info = & $candidate.exe @prefix -c 'import sys; print(sys.version_info.major,sys.version_info.minor,sep=chr(46)); print(sys.executable)' 2>$null
            if ($LASTEXITCODE -ne 0 -or $info.Count -ne 2) { continue }
            if ($info[0] -eq '3.12') { return $info[1] }
            if ($info[0] -in @('3.11', '3.13') -and -not $fallback) { $fallback = $info[1] }
        } catch { continue }
    }
    return $fallback
}
New-Item -ItemType Directory -Force -Path $DataHome | Out-Null
Start-Transcript -Path (Join-Path $DataHome 'setup.log') -Append | Out-Null
$result = 1
try {
    Write-Host '[OK] Unblocking the extracted package.'
    Get-ChildItem -LiteralPath $Package -Recurse -File | Unblock-File
    Write-Host '[OK] Looking for TI-Nspire Student Software.'
    $installs = @(foreach ($key in @('HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*', 'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*')) {
        Get-ItemProperty $key -ErrorAction SilentlyContinue | Where-Object { $_.DisplayName -like '*TI-Nspire*Student Software*' }
    })
    $candidates = if ($env:NSPIRE_TI_HOME) { @($env:NSPIRE_TI_HOME) } else {
        @( (Join-Path $env:ProgramFiles 'TI Education\TI-Nspire CX CAS Student Software') ) + @($installs | ForEach-Object { if ($_.InstallLocation) { $_.InstallLocation; Join-Path $_.InstallLocation $_.DisplayName } })
    }
    $ti = $candidates | Where-Object { Test-TI $_ } | Select-Object -First 1
    if (-not $ti) {
        throw 'Install TI-Nspire CX CAS Student Software from education.ti.com, open it once, close it, and run Setup again. If NSPIRE_TI_HOME is set, check that path.'
    }
    $ti = [IO.Path]::GetFullPath($ti).TrimEnd('\')
    $version = ($installs | Where-Object { $_.InstallLocation -and (([IO.Path]::GetFullPath($_.InstallLocation).TrimEnd('\') -eq $ti) -or ([IO.Path]::GetFullPath((Join-Path $_.InstallLocation $_.DisplayName)).TrimEnd('\') -eq $ti)) } | Select-Object -First 1).DisplayVersion
    $built = Get-Content -LiteralPath (Join-Path $Package 'VERSION.txt') -Raw | ConvertFrom-Json
    Write-Host ('[OK] TI location: ' + $ti)
    Write-Host ('[OK] Installed TI DisplayVersion: ' + $version + '; package built against: ' + $built.ti_display_version)
    if (-not $version -or $version -ne $built.ti_display_version) { Write-Host '[!!] TI version differs or is unknown. This is a warning; try the installed version.' }
    if ($SkipJavaVersionCheck) { Write-Host '[!!] Test only: Java execution/version check skipped.' }
    else {
        $info = New-Object Diagnostics.ProcessStartInfo
        $info.FileName = Join-Path $ti 'jre\bin\java.exe'
        $info.Arguments = '-version'
        $info.UseShellExecute = $false
        $info.CreateNoWindow = $true
        $info.RedirectStandardOutput = $true
        $info.RedirectStandardError = $true
        $proc = [Diagnostics.Process]::Start($info)
        $javaVersion = $proc.StandardOutput.ReadToEnd() + $proc.StandardError.ReadToEnd()
        $proc.WaitForExit()
        if ($proc.ExitCode -ne 0 -or $javaVersion -notmatch 'version "(\d+)') { throw 'Cannot determine the bundled Java version.' }
        if ([int]$Matches[1] -lt 22) { throw 'TI bundled Java must be version 22 or newer. Update TI Student Software and run Setup again.' }
        Write-Host ('[OK] Bundled Java major version: ' + $Matches[1])
    }
    while (Test-StudentRunning) {
        Write-Host '[!!] Close TI-Nspire Student Software first.'
        $null = Read-Host 'Press Enter to re-check'
    }
    Write-Host '[OK] TI Student Software is closed. Looking for Python (prefer 3.12).'
    $basePython = Find-Python
    if (-not $basePython) {
        if ($SkipPythonInstall) { throw 'Python 3.12 was not found. Install it from python.org and run Setup again (-SkipPythonInstall is active).' }
        if ((Read-Host 'Install Python 3.12 for this user using winget? Y/N') -notmatch '^[Yy]$') { throw 'Install Python 3.12 from python.org and run Setup again.' }
        if (-not (Get-Command winget -ErrorAction SilentlyContinue)) { throw 'winget is missing. Install Python 3.12 from python.org and run Setup again.' }
        & winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
        if ($LASTEXITCODE -ne 0) { throw 'Python install failed. Install Python 3.12 from python.org and run Setup again.' }
        $basePython = Find-Python
        if (-not $basePython) { throw 'Python still not found. Install Python 3.12 from python.org and run Setup again.' }
    }
    Write-Host ('[OK] Python: ' + $basePython)
    $venv = Join-Path $App 'bridge\.venv'
    $healthy = $false
    if (Test-Path -LiteralPath $Python) {
        try {
            & $Python -c 'import sys; assert sys.version_info[:2] in ((3,11),(3,12),(3,13)); import pip' 2>$null
            $healthy = $LASTEXITCODE -eq 0
        } catch { $healthy = $false }
    }
    if (-not $healthy) {
        if (Test-Path -LiteralPath $venv) {
            Move-Item -LiteralPath $venv -Destination ($venv + '.broken-' + [guid]::NewGuid().ToString('N'))
        }
        Write-Host '[OK] Creating the Python environment in app\bridge\.venv.'
        Invoke-Checked $basePython @('-m', 'venv', $venv)
    }
    $requirements = Join-Path $App 'bridge\requirements.txt'
    $stamp = Join-Path $venv 'laptop-requirements.sha256'
    $hash = (Get-FileHash -LiteralPath $requirements -Algorithm SHA256).Hash
    $current = (Test-Path -LiteralPath $stamp) -and ((Get-Content -LiteralPath $stamp -Raw).Trim() -eq $hash)
    if ($current) {
        & $Python -m pip check
        $current = $LASTEXITCODE -eq 0
    }
    if (-not $current) {
        Write-Host '[OK] Installing Python requirements (internet required).'
        Invoke-Checked $Python @('-m', 'pip', 'install', '--upgrade', 'pip')
        Invoke-Checked $Python @('-m', 'pip', 'install', '-r', $requirements)
        Invoke-Checked $Python @('-m', 'pip', 'check')
    } else { Write-Host '[OK] Requirements unchanged; installed dependencies are consistent.' }
    Push-Location -LiteralPath $App
    try { Invoke-Checked $Python @((Join-Path $PSScriptRoot 'self-check.py')) } finally { Pop-Location }
    foreach ($name in @('NspireNavnetHelper.class', 'NspireRemoteControl.class')) {
        if (-not (Test-Path -LiteralPath (Join-Path $App "bridge\nspire-navnet-helper\build\$name"))) { throw ('Helper class missing: ' + $name + '. Extract the complete package again.') }
    }
    Set-Content -LiteralPath $stamp -Value $hash -Encoding ASCII
    Write-Host '[OK] Prebuilt Java helper classes are present.'
    $chat = Get-ChatStatus
    if (-not $chat.signed_in -or -not $chat.plan_usage_enabled) {
        if ($SkipSignIn) { Write-Host '[!!] ChatGPT: not signed in (sign-in skipped). Run Setup again without -SkipSignIn before chatting.' }
        else {
            Write-Host '[OK] A browser will open. Sign in with your ChatGPT Plus account and allow plan usage.'
            Invoke-Checked $Python @((Join-Path $App 'scripts\chatgpt.py'), 'signin')
            $chat = Get-ChatStatus
            if (-not $chat.signed_in -or -not $chat.plan_usage_enabled) { throw 'Sign-in did not grant ChatGPT plan usage. Run Setup again and allow access.' }
        }
    } else { Write-Host '[OK] ChatGPT: signed in (plan usage on).' }
    if (-not $NoShortcuts) {
        if (-not $DesktopDir) { $DesktopDir = [Environment]::GetFolderPath('Desktop') }
        New-Item -ItemType Directory -Path $DesktopDir -Force | Out-Null
        $shell = New-Object -ComObject WScript.Shell
        foreach ($entry in @(@('NspireAI Start', 'Start NspireAI.cmd'), @('NspireAI Stop', 'Stop NspireAI.cmd'), @('NspireAI Status', 'NspireAI Status.cmd'))) {
            $link = $shell.CreateShortcut((Join-Path $DesktopDir ($entry[0] + '.lnk')))
            $link.TargetPath = Join-Path $PSScriptRoot $entry[1]
            $link.WorkingDirectory = $App
            $link.Save()
            Write-Host ('[OK] Shortcut: ' + $entry[0])
            Write-Host ('TargetPath: ' + $link.TargetPath + '; Arguments: ' + $link.Arguments + '; WorkingDirectory: ' + $link.WorkingDirectory)
        }
    }
    Write-Host '[OK] Python, rendering and helper files are ready. Setup installs in place; keep this folder.'
    if ($SkipSignIn -and (-not $chat.signed_in -or -not $chat.plan_usage_enabled)) { Write-Host '[!!] Next: run Setup again to sign in.' }
    Write-Host '[OK] Plug in the calculator, double-click NspireAI Start, then open nspire_ai on the calculator.'
    Write-Host ('[OK] Setup log: ' + (Join-Path $DataHome 'setup.log'))
    $result = 0
} catch { Write-Host ('[!!] ' + $_.Exception.Message) }
finally { Stop-Transcript | Out-Null }
exit $result

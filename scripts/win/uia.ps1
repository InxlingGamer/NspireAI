# Development helper: drive the NspireAI window through UI Automation (accessible names)
# and capture it, for tests without taking over the screen.
#   uia.ps1 list                      every named control
#   uia.ps1 click "<accessible name>" invoke a button / nav item
#   uia.ps1 shot <file.png>           capture the window (PrintWindow)
#   uia.ps1 close                     close the window (title-bar X)
param([Parameter(Mandatory)][string]$Command, [string]$Arg)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Drawing
$root = [Windows.Automation.AutomationElement]::RootElement
$cond = New-Object Windows.Automation.PropertyCondition([Windows.Automation.AutomationElement]::NameProperty, 'NspireAI')
$window = $null
foreach ($i in 1..20) {
    $window = $root.FindFirst([Windows.Automation.TreeScope]::Children, $cond)
    if ($window) { break }
    Start-Sleep -Milliseconds 250
}
if (-not $window) { throw 'NspireAI window not found (hidden in the tray?)' }
$all = $window.FindAll([Windows.Automation.TreeScope]::Descendants, [Windows.Automation.Condition]::TrueCondition)
switch ($Command) {
    'list' {
        foreach ($e in $all) {
            $n = $e.Current.Name
            if ($n) { '{0,-14} {1} {2}' -f $e.Current.ControlType.ProgrammaticName.Replace('ControlType.', ''), $n, ($(if ($e.Current.IsEnabled) { '' } else { '(disabled)' })) }
        }
    }
    'click' {
        $target = $all | Where-Object { $_.Current.Name -eq $Arg } | Select-Object -First 1
        if (-not $target) { throw "no control named '$Arg'" }
        if (-not $target.Current.IsEnabled) { "disabled: $Arg"; exit 3 }
        $pattern = $null
        if ($target.TryGetCurrentPattern([Windows.Automation.InvokePattern]::Pattern, [ref]$pattern)) { $pattern.Invoke() }
        elseif ($target.TryGetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pattern)) { $pattern.Select() }
        else { throw "'$Arg' cannot be invoked" }
        "clicked: $Arg"
    }
    'close' {
        $pattern = $window.GetCurrentPattern([Windows.Automation.WindowPattern]::Pattern)
        $pattern.Close()
        'closed'
    }
    'shot' {
        Add-Type @'
using System; using System.Runtime.InteropServices;
public static class Win { [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h, IntPtr dc, uint flags);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  public struct RECT { public int L, T, R, B; } }
'@
        $handle = [IntPtr]$window.Current.NativeWindowHandle
        $r = New-Object Win+RECT
        [void][Win]::GetWindowRect($handle, [ref]$r)
        $bitmap = New-Object Drawing.Bitmap ($r.R - $r.L), ($r.B - $r.T)
        $g = [Drawing.Graphics]::FromImage($bitmap)
        $dc = $g.GetHdc()
        [void][Win]::PrintWindow($handle, $dc, 2)
        $g.ReleaseHdc($dc); $g.Dispose()
        $bitmap.Save($Arg, [Drawing.Imaging.ImageFormat]::Png)
        "saved: $Arg"
    }
    default { throw "unknown command $Command" }
}

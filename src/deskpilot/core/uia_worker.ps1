$ErrorActionPreference = "Stop"
[Console]::InputEncoding = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)

Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Windows.Forms

$dpiCode = @'
using System;
using System.Runtime.InteropServices;
public static class DeskPilotUiaNative {
    [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr dpiFlag);
    [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
    public static void EnableDpi() {
        try {
            if (!SetProcessDpiAwarenessContext(new IntPtr(-4))) { SetProcessDPIAware(); }
        } catch {
            try { SetProcessDPIAware(); } catch { }
        }
    }
}
'@
if (-not ("DeskPilotUiaNative" -as [type])) {
    Add-Type -TypeDefinition $dpiCode -Language CSharp
}
[DeskPilotUiaNative]::EnableDpi()

$script:InteractiveTypes = @(
    "Button","Edit","ComboBox","CheckBox","RadioButton","TabItem",
    "MenuItem","ListItem","Hyperlink","TreeItem","Slider","Document","DataItem","SplitButton"
)

function SafeRect($r) {
    if ($null -eq $r) { return $null }
    if ([double]::IsInfinity($r.X) -or [double]::IsInfinity($r.Y) -or
        [double]::IsInfinity($r.Width) -or [double]::IsInfinity($r.Height) -or
        [double]::IsNaN($r.X) -or [double]::IsNaN($r.Y) -or
        [double]::IsNaN($r.Width) -or [double]::IsNaN($r.Height)) {
        return $null
    }
    if ($r.Width -le 0 -or $r.Height -le 0) { return $null }
    return @{
        x  = [int][Math]::Round($r.X)
        y  = [int][Math]::Round($r.Y)
        w  = [int][Math]::Round($r.Width)
        h  = [int][Math]::Round($r.Height)
        cx = [int][Math]::Round($r.X + $r.Width / 2.0)
        cy = [int][Math]::Round($r.Y + $r.Height / 2.0)
    }
}

function RectInMonitor($sr, $monRect) {
    if ($null -eq $monRect -or $null -eq $sr) { return $true }
    $mx = [int]$monRect[0]; $my = [int]$monRect[1]; $mw = [int]$monRect[2]; $mh = [int]$monRect[3]
    return ($sr.cx -ge $mx -and $sr.cx -lt ($mx + $mw) -and $sr.cy -ge $my -and $sr.cy -lt ($my + $mh))
}

function Get-ControlTypeShort($el) {
    try {
        $pn = $el.Current.ControlType.ProgrammaticName
        if ($pn -and $pn.StartsWith("ControlType.")) { return $pn.Substring(12) }
        return [string]$pn
    } catch { return "" }
}

function Get-ElementPatterns($el) {
    $pats = @()
    $p = $null
    try { if ($el.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$p)) { $pats += "invoke" } } catch { }
    try { if ($el.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$p)) { $pats += "select" } } catch { }
    try { if ($el.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$p)) { $pats += "toggle" } } catch { }
    try { if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$p)) { $pats += "value" } } catch { }
    return $pats
}

function Get-TopWindows($monRect = $null, [string]$winRe = "") {
    $root = [System.Windows.Automation.AutomationElement]::RootElement
    $wins = $root.FindAll([System.Windows.Automation.TreeScope]::Children, [System.Windows.Automation.Condition]::TrueCondition)
    $list = New-Object System.Collections.Generic.List[object]
    foreach ($w in $wins) {
        try {
            $hwndVal = $w.Current.NativeWindowHandle
            if ($hwndVal -eq 0) { continue }
            $hPtr = [IntPtr]$hwndVal
            if (-not [DeskPilotUiaNative]::IsWindowVisible($hPtr)) { continue }
            $title = [string]$w.Current.Name
            $cls = [string]$w.Current.ClassName
            if (-not $title -and $cls -notin @("Shell_TrayWnd", "Shell_SecondaryTrayWnd")) { continue }
            if ($winRe -and ($title -notmatch $winRe) -and ($cls -notmatch $winRe)) { continue }
            $iconic = [DeskPilotUiaNative]::IsIconic($hPtr)
            $sr = if ($iconic) { $null } else { SafeRect $w.Current.BoundingRectangle }
            if ($null -ne $monRect) {
                if ($null -eq $sr -or -not (RectInMonitor $sr $monRect)) { continue }
            }
            $list.Add(@{
                hwnd      = [int64]$hwndVal
                title     = $title
                class     = $cls
                pid       = [int]$w.Current.ProcessId
                minimized = [bool]$iconic
                rect      = if ($sr) { @($sr.x, $sr.y, $sr.w, $sr.h) } else { $null }
                cx        = if ($sr) { $sr.cx } else { $null }
                cy        = if ($sr) { $sr.cy } else { $null }
                _el       = $w
            })
        } catch { }
    }
    return $list.ToArray()
}

function Strip-El($w) {
    return @{
        hwnd      = $w.hwnd
        title     = $w.title
        class     = $w.class
        pid       = $w.pid
        minimized = $w.minimized
        rect      = $w.rect
        cx        = $w.cx
        cy        = $w.cy
    }
}

function Find-TargetWindow($req) {
    $hwndTarget = if ($null -ne $req.hwnd -and [int64]$req.hwnd -gt 0) { [int64]$req.hwnd } else { 0 }
    $winRe = if ($req.window_regex) { [string]$req.window_regex } else { "" }
    $monRect = if ($null -ne $req.monitor_rect -and $req.monitor_rect.Count -eq 4) { $req.monitor_rect } else { $null }
    $wins = @(Get-TopWindows $monRect $winRe)
    if ($hwndTarget -gt 0) {
        foreach ($w in $wins) {
            if ($w.hwnd -eq $hwndTarget) { return $w }
        }
        foreach ($w in @(Get-TopWindows $null "")) {
            if ($w.hwnd -eq $hwndTarget) { return $w }
        }
        return $null
    }
    if ($wins.Count -gt 0) { return $wins[0] }
    if ($monRect -and $req.allow_any_monitor) {
        $allWins = @(Get-TopWindows $null $winRe)
        if ($allWins.Count -gt 0) { return $allWins[0] }
    }
    return $null
}

function Walk-Tree($winEl, [int]$maxDepth, [int]$maxNodes, [int]$timeoutMs, [bool]$interactiveOnly, [string]$findRe, [string]$ctypeFilter, [string]$autoIdFilter) {
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
    $queue = New-Object System.Collections.Generic.Queue[object]
    $queue.Enqueue(@($winEl, 0))
    $items = New-Object System.Collections.Generic.List[object]

    while ($queue.Count -gt 0) {
        if ($sw.ElapsedMilliseconds -ge $timeoutMs -or $items.Count -ge $maxNodes) { break }
        $pair = $queue.Dequeue()
        $el = $pair[0]
        $depth = $pair[1]
        if ($depth -gt 0) {
            try {
                if (-not $el.Current.IsOffscreen) {
                    $ctype = Get-ControlTypeShort $el
                    $name = [string]$el.Current.Name
                    $aid = [string]$el.Current.AutomationId
                    $isMatch = $true
                    if ($interactiveOnly -and ($ctype -notin $script:InteractiveTypes)) { $isMatch = $false }
                    if ($isMatch -and $ctypeFilter -and ($ctype -notmatch $ctypeFilter)) { $isMatch = $false }
                    if ($isMatch -and $autoIdFilter -and ($aid -notmatch $autoIdFilter)) { $isMatch = $false }
                    if ($isMatch -and $findRe -and ($name -notmatch $findRe) -and ($aid -notmatch $findRe)) { $isMatch = $false }

                    if ($isMatch) {
                        $sr = SafeRect $el.Current.BoundingRectangle
                        if ($sr) {
                            $valStr = ""
                            $vp = $null
                            try {
                                if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$vp)) {
                                    $valStr = [string]$vp.Current.Value
                                    if ($valStr.Length -gt 80) { $valStr = $valStr.Substring(0, 80) + "..." }
                                }
                            } catch { }
                            $items.Add(@{
                                idx           = $items.Count
                                type          = $ctype
                                name          = $name
                                automation_id = $aid
                                cx            = $sr.cx
                                cy            = $sr.cy
                                x             = $sr.x
                                y             = $sr.y
                                w             = $sr.w
                                h             = $sr.h
                                enabled       = [bool]$el.Current.IsEnabled
                                value         = $valStr
                                patterns      = @(Get-ElementPatterns $el)
                                _el           = $el
                            })
                        }
                    }
                }
            } catch { }
        }
        if ($depth -lt $maxDepth) {
            try {
                $child = $walker.GetFirstChild($el)
                $cnt = 0
                while ($null -ne $child -and $cnt -lt 80 -and $sw.ElapsedMilliseconds -lt $timeoutMs) {
                    # Parentheses prevent PowerShell comma-vs-plus precedence bug
                    $queue.Enqueue(@($child, ($depth + 1)))
                    $child = $walker.GetNextSibling($child)
                    $cnt++
                }
            } catch { }
        }
    }
    return $items.ToArray()
}

function Strip-Node($n) {
    return @{
        idx           = $n.idx
        type          = $n.type
        name          = $n.name
        automation_id = $n.automation_id
        cx            = $n.cx
        cy            = $n.cy
        x             = $n.x
        y             = $n.y
        w             = $n.w
        h             = $n.h
        enabled       = $n.enabled
        value         = $n.value
        patterns      = $n.patterns
    }
}

while ($true) {
    $raw = [Console]::In.ReadLine()
    if ($null -eq $raw) { break }
    $raw = $raw.Trim()
    if (-not $raw) { continue }

    $reqId = 0
    try {
        $req = $raw | ConvertFrom-Json
        $reqId = if ($null -ne $req.id) { $req.id } else { 0 }
        $cmd = [string]$req.cmd
        $sw = [System.Diagnostics.Stopwatch]::StartNew()

        if ($cmd -eq "quit") {
            [Console]::Out.WriteLine((@{ id = $reqId; ok = $true; bye = $true } | ConvertTo-Json -Compress))
            [Console]::Out.Flush()
            break
        }

        if ($cmd -eq "windows") {
            $monRect = if ($null -ne $req.monitor_rect -and $req.monitor_rect.Count -eq 4) { $req.monitor_rect } else { $null }
            $winRe = if ($req.window_regex) { [string]$req.window_regex } else { "" }
            $wins = @(Get-TopWindows $monRect $winRe)
            $out = @()
            foreach ($w in $wins) { $out += (Strip-El $w) }
            $sw.Stop()
            $resp = @{ id = $reqId; ok = $true; windows = $out; ms = [int]$sw.ElapsedMilliseconds }
        } elseif ($cmd -eq "focus") {
            $w = Find-TargetWindow $req
            if ($null -eq $w) { throw "Window not found" }
            $hPtr = [IntPtr]$w.hwnd
            if ([DeskPilotUiaNative]::IsIconic($hPtr)) { [void][DeskPilotUiaNative]::ShowWindow($hPtr, 9) }
            $okFg = [DeskPilotUiaNative]::SetForegroundWindow($hPtr)
            $sw.Stop()
            $resp = @{ id = $reqId; ok = $true; window = (Strip-El $w); foreground = [bool]$okFg; ms = [int]$sw.ElapsedMilliseconds }
        } elseif ($cmd -eq "tree") {
            $w = Find-TargetWindow $req
            if ($null -eq $w) { throw "Window not found" }
            $maxDepth = if ($req.max_depth) { [int]$req.max_depth } else { 6 }
            $maxNodes = if ($req.max_nodes) { [int]$req.max_nodes } else { 120 }
            $timeoutMs = if ($req.timeout_ms) { [int]$req.timeout_ms } else { 800 }
            $interactive = if ($null -ne $req.interactive_only) { [bool]$req.interactive_only } else { $true }
            $findRe = if ($req.find_regex) { [string]$req.find_regex } else { "" }
            $ctype = if ($req.control_type) { [string]$req.control_type } else { "" }
            $aid = if ($req.automation_id) { [string]$req.automation_id } else { "" }
            $nodes = @(Walk-Tree $w._el $maxDepth $maxNodes $timeoutMs $interactive $findRe $ctype $aid)
            $out = @()
            foreach ($n in $nodes) { $out += (Strip-Node $n) }
            $sw.Stop()
            $resp = @{
                id = $reqId; ok = $true; window = (Strip-El $w);
                elements = $out; count = $out.Count; ms = [int]$sw.ElapsedMilliseconds
            }
        } elseif ($cmd -eq "invoke_element" -or $cmd -eq "find_element" -or $cmd -eq "set_value") {
            $w = Find-TargetWindow $req
            if ($null -eq $w) { throw "Window not found" }
            $maxDepth = if ($req.max_depth) { [int]$req.max_depth } else { 8 }
            $timeoutMs = if ($req.timeout_ms) { [int]$req.timeout_ms } else { 1200 }
            $findRe = if ($req.name_regex) { [string]$req.name_regex } else { "" }
            $ctype = if ($req.control_type) { [string]$req.control_type } else { "" }
            $aid = if ($req.automation_id) { [string]$req.automation_id } else { "" }
            $idx = if ($null -ne $req.index) { [int]$req.index } else { 0 }
            $dry = [bool]$req.dry_run
            $preferPat = if ($null -ne $req.prefer_pattern) { [bool]$req.prefer_pattern } else { $true }

            $nodes = @(Walk-Tree $w._el $maxDepth 30 $timeoutMs $false $findRe $ctype $aid)
            if ($nodes.Count -eq 0) {
                $resp = @{ id = $reqId; ok = $false; error = "Element not found"; window = (Strip-El $w) }
            } elseif ($idx -lt 0 -or $idx -ge $nodes.Count) {
                $resp = @{ id = $reqId; ok = $false; error = "Element index $idx out of range ($($nodes.Count))" }
            } else {
                $n = $nodes[$idx]
                $info = Strip-Node $n
                if ($cmd -eq "find_element" -or $dry) {
                    $sw.Stop()
                    $resp = @{ id = $reqId; ok = $true; dry_run = $dry; element = $info; window = (Strip-El $w); total = $nodes.Count; ms = [int]$sw.ElapsedMilliseconds }
                } elseif ($cmd -eq "set_value") {
                    $val = [string]$req.value
                    $vp = $null
                    if ($preferPat -and $n._el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$vp)) {
                        $vp.SetValue($val)
                        $sw.Stop()
                        $resp = @{ id = $reqId; ok = $true; via = "value_pattern"; element = $info; window = (Strip-El $w); ms = [int]$sw.ElapsedMilliseconds }
                    } else {
                        $sw.Stop()
                        $resp = @{ id = $reqId; ok = $true; fallback_type = $true; element = $info; window = (Strip-El $w); ms = [int]$sw.ElapsedMilliseconds }
                    }
                } else {
                    $usedPat = ""
                    if ($preferPat) {
                        $pat = $null
                        if ($n._el.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pat)) {
                            $pat.Invoke(); $usedPat = "invoke_pattern"
                        } elseif ($n._el.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pat)) {
                            $pat.Select(); $usedPat = "select_pattern"
                        } elseif ($n._el.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$pat)) {
                            $pat.Toggle(); $usedPat = "toggle_pattern"
                        }
                    }
                    $sw.Stop()
                    if ($usedPat) {
                        $resp = @{ id = $reqId; ok = $true; via = $usedPat; element = $info; window = (Strip-El $w); ms = [int]$sw.ElapsedMilliseconds }
                    } else {
                        $resp = @{ id = $reqId; ok = $true; fallback_click = $true; element = $info; window = (Strip-El $w); ms = [int]$sw.ElapsedMilliseconds }
                    }
                }
            }
        } else {
            throw "Unknown UIA cmd: $cmd"
        }

        [Console]::Out.WriteLine(($resp | ConvertTo-Json -Depth 8 -Compress))
        [Console]::Out.Flush()
    } catch {
        $errMsg = $_.Exception.Message
        $resp = @{ id = $reqId; ok = $false; error = $errMsg } | ConvertTo-Json -Compress
        [Console]::Out.WriteLine($resp)
        [Console]::Out.Flush()
    }
}

param(
    [int]$X = 3920,
    [int]$Y = 200,
    [string]$ResultFile = ""
)

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Windows.Forms, System.Drawing

$dpiCode = @'
using System;
using System.Runtime.InteropServices;
public static class BenchDpi {
    [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr dpiFlag);
    public static void Enable() {
        try { SetProcessDpiAwarenessContext(new IntPtr(-4)); } catch { }
    }
}
'@
if (-not ("BenchDpi" -as [type])) {
    Add-Type -TypeDefinition $dpiCode -Language CSharp
}
[BenchDpi]::Enable()

$form = New-Object System.Windows.Forms.Form
$form.Text = "DeskPilot Bench Form"
$form.StartPosition = "Manual"
$form.Location = New-Object System.Drawing.Point($X, $Y)
$form.Size = New-Object System.Drawing.Size(560, 520)
$form.FormBorderStyle = "FixedDialog"
$form.MaximizeBox = $false
$form.Font = New-Object System.Drawing.Font("Segoe UI", 11)
$form.BackColor = [System.Drawing.Color]::FromArgb(245, 247, 250)

$script:StartMs = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
$script:Stage = "INIT"
$script:Events = New-Object System.Collections.Generic.List[object]

function Add-Event([string]$name) {
    $elapsed = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() - $script:StartMs
    $script:Events.Add(@{ event = $name; elapsed_ms = $elapsed })
}

$lblTitle = New-Object System.Windows.Forms.Label
$lblTitle.Text = "Benchmark Task Form"
$lblTitle.Font = New-Object System.Drawing.Font("Segoe UI", 14, [System.Drawing.FontStyle]::Bold)
$lblTitle.Location = New-Object System.Drawing.Point(24, 18)
$lblTitle.Size = New-Object System.Drawing.Size(480, 32)
$form.Controls.Add($lblTitle)

function Add-Field([string]$labelText, [int]$yPos, [string]$aid) {
    $lbl = New-Object System.Windows.Forms.Label
    $lbl.Text = $labelText
    $lbl.Location = New-Object System.Drawing.Point(24, $yPos)
    $lbl.Size = New-Object System.Drawing.Size(160, 28)
    $form.Controls.Add($lbl)

    $tb = New-Object System.Windows.Forms.TextBox
    $tb.Name = $aid
    $tb.AccessibleName = $labelText
    $tb.Location = New-Object System.Drawing.Point(190, ($yPos - 2))
    $tb.Size = New-Object System.Drawing.Size(320, 30)
    $form.Controls.Add($tb)
    return $tb
}

$tbName = Add-Field "Name" 70 "FieldName"
$tbCity = Add-Field "City" 118 "FieldCity"
$tbNote = Add-Field "Note" 166 "FieldNote"

$chk = New-Object System.Windows.Forms.CheckBox
$chk.Name = "ConfirmCheck"
$chk.Text = "Confirm"
$chk.Location = New-Object System.Drawing.Point(190, 214)
$chk.Size = New-Object System.Drawing.Size(200, 30)
$form.Controls.Add($chk)

$btnProcess = New-Object System.Windows.Forms.Button
$btnProcess.Name = "ProcessButton"
$btnProcess.Text = "Process"
$btnProcess.Location = New-Object System.Drawing.Point(190, 258)
$btnProcess.Size = New-Object System.Drawing.Size(200, 42)
$btnProcess.BackColor = [System.Drawing.Color]::FromArgb(37, 99, 235)
$btnProcess.ForeColor = [System.Drawing.Color]::White
$btnProcess.FlatStyle = "Flat"
$form.Controls.Add($btnProcess)

$lblStatus = New-Object System.Windows.Forms.Label
$lblStatus.Name = "StatusLabel"
$lblStatus.Text = "Status: Waiting"
$lblStatus.Font = New-Object System.Drawing.Font("Segoe UI", 12, [System.Drawing.FontStyle]::Bold)
$lblStatus.Location = New-Object System.Drawing.Point(24, 322)
$lblStatus.Size = New-Object System.Drawing.Size(490, 32)
$form.Controls.Add($lblStatus)

# Visual-only icon target (no text, tests template icon matching after async completion)
$iconBox = New-Object System.Windows.Forms.PictureBox
$iconBox.Name = "ConfirmBadgeIcon"
$iconBox.Location = New-Object System.Drawing.Point(190, 368)
$iconBox.Size = New-Object System.Drawing.Size(72, 72)
$iconBox.Visible = $false
$iconBox.Cursor = [System.Windows.Forms.Cursors]::Hand

$bmp = New-Object System.Drawing.Bitmap(72, 72)
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
$g.Clear([System.Drawing.Color]::FromArgb(245, 247, 250))
$brush = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(16, 185, 129))
$g.FillEllipse($brush, 4, 4, 64, 64)
$pen = New-Object System.Drawing.Pen([System.Drawing.Color]::White, 6)
$g.DrawLine($pen, 18, 37, 31, 50)
$g.DrawLine($pen, 31, 50, 54, 24)
$g.Dispose(); $brush.Dispose(); $pen.Dispose()
$iconBox.Image = $bmp
$form.Controls.Add($iconBox)

$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 1200
$timer.Add_Tick({
    $timer.Stop()
    $script:Stage = "READY_FOR_ICON"
    $lblStatus.Text = "Ready: #42"
    $lblStatus.ForeColor = [System.Drawing.Color]::FromArgb(16, 120, 80)
    $iconBox.Visible = $true
    Add-Event "async_ready"
})

$btnProcess.Add_Click({
    if ($script:Stage -eq "PROCESSING") { return }
    $script:Stage = "PROCESSING"
    $lblStatus.Text = "Processing..."
    $lblStatus.ForeColor = [System.Drawing.Color]::FromArgb(180, 100, 0)
    $iconBox.Visible = $false
    Add-Event "process_clicked"
    $timer.Start()
})

$iconBox.Add_Click({
    if ($script:Stage -ne "READY_FOR_ICON") { return }
    $script:Stage = "COMPLETED"
    $lblStatus.Text = "COMPLETED: OK"
    $lblStatus.ForeColor = [System.Drawing.Color]::FromArgb(10, 140, 60)
    Add-Event "icon_clicked"

    if ($ResultFile) {
        $payload = @{
            ok        = ($tbName.Text.Trim() -ne "" -and $tbCity.Text.Trim() -ne "" -and $chk.Checked)
            name      = $tbName.Text
            city      = $tbCity.Text
            note      = $tbNote.Text
            confirmed = [bool]$chk.Checked
            status    = $lblStatus.Text
            total_ms  = ([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() - $script:StartMs)
            events    = @($script:Events.ToArray())
        }
        $dir = Split-Path -Parent $ResultFile
        if ($dir -and -not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir | Out-Null }
        $payload | ConvertTo-Json -Depth 6 | Set-Content -Path $ResultFile -Encoding UTF8
    }
})

$form.Add_FormClosing({
    $timer.Stop()
    $bmp.Dispose()
})

[void]$form.ShowDialog()

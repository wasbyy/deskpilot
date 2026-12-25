param(
    [int]$X = 3900,
    [int]$Y = 120,
    [string]$ResultFile = "",
    [string]$LayoutFile = "",
    [switch]$Occluder
)

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Windows.Forms, System.Drawing

$dpiCode = @'
using System;
using System.Runtime.InteropServices;
public static class ComplexBenchDpi {
    [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr dpiFlag);
    public static void Enable() {
        try { SetProcessDpiAwarenessContext(new IntPtr(-4)); } catch { }
    }
}
'@
if (-not ("ComplexBenchDpi" -as [type])) {
    Add-Type -TypeDefinition $dpiCode -Language CSharp
}
[ComplexBenchDpi]::Enable()

if ($Occluder) {
    $occ = New-Object System.Windows.Forms.Form
    $occ.Text = "DeskPilot Occluder"
    $occ.StartPosition = "Manual"
    $occ.Location = New-Object System.Drawing.Point($X, $Y)
    $occ.Size = New-Object System.Drawing.Size(700, 600)
    $occ.TopMost = $true
    $occ.BackColor = [System.Drawing.Color]::FromArgb(40, 44, 52)
    $lbl = New-Object System.Windows.Forms.Label
    $lbl.Text = "OCCLUSION CURTAIN"
    $lbl.ForeColor = [System.Drawing.Color]::White
    $lbl.Font = New-Object System.Drawing.Font("Segoe UI", 22, [System.Drawing.FontStyle]::Bold)
    $lbl.AutoSize = $true
    $lbl.Location = New-Object System.Drawing.Point(160, 250)
    $occ.Controls.Add($lbl)
    [void]$occ.ShowDialog()
    exit 0
}

$form = New-Object System.Windows.Forms.Form
$form.Text = "DeskPilot Complex Workbench"
$form.StartPosition = "Manual"
$form.Location = New-Object System.Drawing.Point($X, $Y)
$form.Size = New-Object System.Drawing.Size(680, 580)
$form.FormBorderStyle = "FixedDialog"
$form.MaximizeBox = $false
$form.Font = New-Object System.Drawing.Font("Segoe UI", 10)
$form.BackColor = [System.Drawing.Color]::FromArgb(245, 247, 250)

$script:StartMs = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
$script:ModalConfirmed = $false
$script:DarkShifted = $false
$script:CanvasRunning = $false
$script:CanvasReady = $false
$script:CanvasIconClicked = $false
$script:SpinnerAngle = 0
$script:Events = New-Object System.Collections.Generic.List[object]

function Add-Event([string]$name) {
    $elapsed = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() - $script:StartMs
    $script:Events.Add(@{ event = $name; elapsed_ms = $elapsed })
}

$tabs = New-Object System.Windows.Forms.TabControl
$tabs.Name = "MainTabs"
$tabs.Location = New-Object System.Drawing.Point(12, 12)
$tabs.Size = New-Object System.Drawing.Size(640, 480)
$form.Controls.Add($tabs)

$lblStatusBar = New-Object System.Windows.Forms.Label
$lblStatusBar.Name = "StatusBarLabel"
$lblStatusBar.Text = "Status: INIT"
$lblStatusBar.Font = New-Object System.Drawing.Font("Segoe UI", 11, [System.Drawing.FontStyle]::Bold)
$lblStatusBar.Location = New-Object System.Drawing.Point(16, 502)
$lblStatusBar.Size = New-Object System.Drawing.Size(630, 32)
$form.Controls.Add($lblStatusBar)

# --- Вкладка 1: Заявка / Order ---
$tabOrder = New-Object System.Windows.Forms.TabPage
$tabOrder.Text = "Order"
$tabOrder.BackColor = [System.Drawing.Color]::FromArgb(245, 247, 250)
$tabs.TabPages.Add($tabOrder)

function Add-OrderField([string]$labelText, [int]$yPos, [string]$aid) {
    $lbl = New-Object System.Windows.Forms.Label
    $lbl.Text = $labelText
    $lbl.Location = New-Object System.Drawing.Point(24, $yPos)
    $lbl.Size = New-Object System.Drawing.Size(170, 26)
    $tabOrder.Controls.Add($lbl)

    $tb = New-Object System.Windows.Forms.TextBox
    $tb.Name = $aid
    $tb.AccessibleName = $labelText
    $tb.Location = New-Object System.Drawing.Point(205, ($yPos - 2))
    $tb.Size = New-Object System.Drawing.Size(390, 28)
    $tabOrder.Controls.Add($tb)
    return $tb
}

$tbClient = Add-OrderField "Client / Клиент" 30 "ClientName"
$tbCode = Add-OrderField "Order Code" 76 "OrderCode"
$tbCity = Add-OrderField "City / Город" 122 "CityField"
$tbComment = Add-OrderField "Comment" 168 "CommentField"

$chkApprove = New-Object System.Windows.Forms.CheckBox
$chkApprove.Name = "ApproveCheck"
$chkApprove.Text = "Approve limits (Подтвердить лимиты)"
$chkApprove.Location = New-Object System.Drawing.Point(205, 218)
$chkApprove.Size = New-Object System.Drawing.Size(360, 28)
$tabOrder.Controls.Add($chkApprove)

$btnValidate = New-Object System.Windows.Forms.Button
$btnValidate.Name = "ValidateBtn"
$btnValidate.Text = "Validate"
$btnValidate.Location = New-Object System.Drawing.Point(205, 264)
$btnValidate.Size = New-Object System.Drawing.Size(190, 40)
$btnValidate.BackColor = [System.Drawing.Color]::FromArgb(37, 99, 235)
$btnValidate.ForeColor = [System.Drawing.Color]::White
$btnValidate.FlatStyle = "Flat"
$tabOrder.Controls.Add($btnValidate)

$lblOrderMeta = New-Object System.Windows.Forms.Label
$lblOrderMeta.Name = "OrderMetaLabel"
$lblOrderMeta.Text = "OCCLUDED_MARKER: ALPHA-904"
$lblOrderMeta.Location = New-Object System.Drawing.Point(24, 330)
$lblOrderMeta.Size = New-Object System.Drawing.Size(560, 28)
$lblOrderMeta.Font = New-Object System.Drawing.Font("Segoe UI", 12, [System.Drawing.FontStyle]::Bold)
$tabOrder.Controls.Add($lblOrderMeta)

$lblModalState = New-Object System.Windows.Forms.Label
$lblModalState.Name = "ModalStateLabel"
$lblModalState.Text = "Modal: NONE"
$lblModalState.Location = New-Object System.Drawing.Point(24, 370)
$lblModalState.Size = New-Object System.Drawing.Size(560, 28)
$tabOrder.Controls.Add($lblModalState)

# --- Вкладка 2: Каталог / Catalog ---
$tabCatalog = New-Object System.Windows.Forms.TabPage
$tabCatalog.Text = "Catalog"
$tabCatalog.BackColor = [System.Drawing.Color]::FromArgb(245, 247, 250)
$tabs.TabPages.Add($tabCatalog)

$lblPrio = New-Object System.Windows.Forms.Label
$lblPrio.Text = "Priority / Приоритет"
$lblPrio.Location = New-Object System.Drawing.Point(24, 24)
$lblPrio.Size = New-Object System.Drawing.Size(190, 26)
$tabCatalog.Controls.Add($lblPrio)

$cmbPrio = New-Object System.Windows.Forms.ComboBox
$cmbPrio.Name = "PriorityCombo"
$cmbPrio.DropDownStyle = "DropDownList"
[void]$cmbPrio.Items.AddRange(@("Low", "Normal", "High - Urgent"))
$cmbPrio.SelectedIndex = 0
$cmbPrio.Location = New-Object System.Drawing.Point(220, 22)
$cmbPrio.Size = New-Object System.Drawing.Size(260, 28)
$tabCatalog.Controls.Add($cmbPrio)

$lstItems = New-Object System.Windows.Forms.ListBox
$lstItems.Name = "ItemList"
[void]$lstItems.Items.AddRange(@(
    "Модуль #01 — Базовый ввод",
    "Модуль #02 — Проверка схем",
    "Модуль #03 — Архив записей",
    "Модуль #04 — Экспорт отчётов",
    "Модуль #05 — Почтовый шлюз",
    "Модуль #06 — Резервный узел",
    "Модуль #07 — Интеграция API",
    "Модуль #08 — Аудит доступа"
))
$lstItems.Location = New-Object System.Drawing.Point(24, 68)
$lstItems.Size = New-Object System.Drawing.Size(580, 180)
$tabCatalog.Controls.Add($lstItems)

$btnMoveDark = New-Object System.Windows.Forms.Button
$btnMoveDark.Name = "MoveDarkBtn"
$btnMoveDark.Text = "ShiftDark"
$btnMoveDark.Location = New-Object System.Drawing.Point(24, 270)
$btnMoveDark.Size = New-Object System.Drawing.Size(180, 42)
$btnMoveDark.BackColor = [System.Drawing.Color]::FromArgb(75, 85, 99)
$btnMoveDark.ForeColor = [System.Drawing.Color]::White
$btnMoveDark.FlatStyle = "Flat"
$tabCatalog.Controls.Add($btnMoveDark)

$btnRouteTarget = New-Object System.Windows.Forms.Button
$btnRouteTarget.Name = "ApplyTargetBtn"
$btnRouteTarget.Text = "ApplyTarget"
$btnRouteTarget.Location = New-Object System.Drawing.Point(240, 270)
$btnRouteTarget.Size = New-Object System.Drawing.Size(180, 42)
$btnRouteTarget.BackColor = [System.Drawing.Color]::FromArgb(16, 185, 129)
$btnRouteTarget.ForeColor = [System.Drawing.Color]::White
$btnRouteTarget.FlatStyle = "Flat"
$tabCatalog.Controls.Add($btnRouteTarget)

$lblShiftState = New-Object System.Windows.Forms.Label
$lblShiftState.Name = "ShiftStateLabel"
$lblShiftState.Text = "LIGHT_ORIGIN"
$lblShiftState.Location = New-Object System.Drawing.Point(24, 336)
$lblShiftState.Size = New-Object System.Drawing.Size(420, 28)
$tabCatalog.Controls.Add($lblShiftState)

# --- Вкладка 3: Закрытый Owner-Drawn холст (0 UIA-детей) ---
$tabCanvas = New-Object System.Windows.Forms.TabPage
$tabCanvas.Text = "Canvas"
$tabCanvas.BackColor = [System.Drawing.Color]::FromArgb(24, 26, 32)
$tabs.TabPages.Add($tabCanvas)

$canvas = New-Object System.Windows.Forms.PictureBox
$canvas.Name = "CanvasSurface"
$canvas.Location = New-Object System.Drawing.Point(6, 16)
$canvas.Size = New-Object System.Drawing.Size(620, 400)
$canvas.BackColor = [System.Drawing.Color]::FromArgb(24, 26, 32)
$tabCanvas.Controls.Add($canvas)

$canvasLines = @(
    @{ text = "Статус: Готово #904"; x = 24; y = 26 },
    @{ text = "ООО «Вектор-М» — INV-2026/09"; x = 24; y = 62 },
    @{ text = "Сумма: 128 450,00 ₽ (OK)"; x = 24; y = 98 },
    @{ text = "Канал: Node-14 / 96 DPI"; x = 24; y = 134 },
    @{ text = "Путь: C:\App\v2\data"; x = 24; y = 170 },
    @{ text = "Проверка подписи: VALID"; x = 24; y = 206 }
)
$canvasIcons = @(
    @{ name = "gear"; x = 440; y = 40; w = 26; h = 26 },
    @{ name = "search"; x = 492; y = 40; w = 26; h = 26 },
    @{ name = "trash"; x = 544; y = 40; w = 26; h = 26 },
    @{ name = "check_done"; x = 492; y = 290; w = 28; h = 28 }
)
$runRect = New-Object System.Drawing.Rectangle(24, 286, 150, 38)

function Save-CanvasLayout {
    if (-not $LayoutFile) { return }
    $pt = $canvas.PointToScreen([System.Drawing.Point]::Empty)
    $gtLines = @()
    $fontMeasure = New-Object System.Drawing.Font("Segoe UI", 9.5)
    $tmpBmp = New-Object System.Drawing.Bitmap(10, 10)
    $tg = [System.Drawing.Graphics]::FromImage($tmpBmp)
    foreach ($ln in $canvasLines) {
        $sz = $tg.MeasureString($ln.text, $fontMeasure)
        $gtLines += @{
            text = $ln.text
            x = $ln.x; y = $ln.y; w = [int][Math]::Ceiling($sz.Width); h = [int][Math]::Ceiling($sz.Height)
        }
    }
    $tg.Dispose(); $tmpBmp.Dispose(); $fontMeasure.Dispose()
    $payload = @{
        canvas_screen_rect = @($pt.X, $pt.Y, $canvas.Width, $canvas.Height)
        lines = $gtLines
        icons = $canvasIcons
        run_button_rel = @($runRect.X, $runRect.Y, $runRect.Width, $runRect.Height)
        ready_text = "Готово: #904 (OK)"
    }
    $dir = Split-Path -Parent $LayoutFile
    if ($dir -and -not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir | Out-Null }
    $payload | ConvertTo-Json -Depth 6 | Set-Content -Path $LayoutFile -Encoding UTF8
}

$script:AppliedAfterShift = $false
function Write-ResultJson {
    if (-not $ResultFile) { return }
    $okAll = (
        $tbClient.Text.Trim().Length -gt 0 -and
        $tbCode.Text.Trim().Length -gt 0 -and
        $chkApprove.Checked -and
        $script:ModalConfirmed -and
        $script:DarkShifted -and
        $script:AppliedAfterShift -and
        $script:CanvasIconClicked
    )
    $payload = @{
        ok = $okAll
        client = $tbClient.Text
        code = $tbCode.Text
        city = $tbCity.Text
        comment = $tbComment.Text
        approved = [bool]$chkApprove.Checked
        modal_confirmed = $script:ModalConfirmed
        dark_shifted = $script:DarkShifted
        applied_after_shift = $script:AppliedAfterShift
        canvas_icon_clicked = $script:CanvasIconClicked
        priority = [string]$cmbPrio.SelectedItem
        status = $lblStatusBar.Text
        total_ms = ([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() - $script:StartMs)
        events = @($script:Events.ToArray())
    }
    $dir = Split-Path -Parent $ResultFile
    if ($dir -and -not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir | Out-Null }
    $payload | ConvertTo-Json -Depth 6 | Set-Content -Path $ResultFile -Encoding UTF8
}

$canvas.Add_Paint({
    param($s, $e)
    $g = $e.Graphics
    $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $g.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::ClearTypeGridFit
    $g.Clear([System.Drawing.Color]::FromArgb(24, 26, 32))

    $fText = New-Object System.Drawing.Font("Segoe UI", 9.5)
    $bWhite = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(238, 240, 244))
    $bDim = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(148, 163, 184))
    foreach ($ln in $canvasLines) {
        $g.DrawString($ln.text, $fText, $bWhite, [float]$ln.x, [float]$ln.y)
    }

    # Иконка 1: шестерёнка (26x26)
    $pIcon = New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(96, 165, 250), 2)
    $g.DrawRectangle($pIcon, 440, 40, 26, 26)
    $g.DrawEllipse($pIcon, 447, 47, 12, 12)
    # Иконка 2: лупа (26x26)
    $pMag = New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(250, 204, 21), 2)
    $g.DrawEllipse($pMag, 496, 44, 13, 13)
    $g.DrawLine($pMag, 507, 55, 515, 63)
    # Иконка 3: корзина (26x26)
    $pDel = New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(248, 113, 113), 2)
    $g.DrawRectangle($pDel, 549, 46, 16, 16)
    $g.DrawLine($pDel, 546, 46, 568, 46)
    $g.DrawLine($pDel, 554, 43, 560, 43)

    # Область кнопки "Запуск" на холсте
    $bRun = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(37, 99, 235))
    $g.FillRectangle($bRun, $runRect)
    $g.DrawString("Запуск / Run", $fText, $bWhite, [float]($runRect.X + 26), [float]($runRect.Y + 10))

    if ($script:CanvasRunning) {
        $pSpin = New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(56, 189, 248), 3)
        $g.DrawArc($pSpin, 210, 290, 28, 28, $script:SpinnerAngle, 220)
        $pSpin.Dispose()
    }
    if ($script:CanvasReady) {
        $bOk = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(16, 185, 129))
        $g.FillEllipse($bOk, 492, 290, 28, 28)
        $pChk = New-Object System.Drawing.Pen([System.Drawing.Color]::White, 3)
        $g.DrawLine($pChk, 499, 304, 504, 310)
        $g.DrawLine($pChk, 504, 310, 514, 298)
        $g.DrawString("Готово: #904 (OK)", $fText, $bWhite, 255, 296)
        $bOk.Dispose(); $pChk.Dispose()
    }

    $bRun.Dispose(); $pDel.Dispose(); $pMag.Dispose(); $pIcon.Dispose()
    $bDim.Dispose(); $bWhite.Dispose(); $fText.Dispose()
})

$spinTimer = New-Object System.Windows.Forms.Timer
$spinTimer.Interval = 80
$script:SpinTicks = 0
$spinTimer.Add_Tick({
    $script:SpinTicks++
    $script:SpinnerAngle = ($script:SpinnerAngle + 45) % 360
    if ($script:SpinTicks -ge 9) {
        $spinTimer.Stop()
        $script:CanvasRunning = $false
        $script:CanvasReady = $true
        $lblStatusBar.Text = "Status: CANVAS_READY"
        Add-Event "canvas_ready"
    }
    $canvas.Invalidate()
})

$canvas.Add_MouseClick({
    param($s, $e)
    if ($runRect.Contains($e.X, $e.Y) -and -not $script:CanvasRunning) {
        $script:CanvasRunning = $true
        $script:CanvasReady = $false
        $script:SpinTicks = 0
        $lblStatusBar.Text = "Status: CANVAS_SPINNING"
        Add-Event "canvas_run_clicked"
        $spinTimer.Start()
        $canvas.Invalidate()
    } elseif ($script:CanvasReady -and $e.X -ge 484 -and $e.X -le 528 -and $e.Y -ge 282 -and $e.Y -le 326) {
        $script:CanvasIconClicked = $true
        $lblStatusBar.Text = "WORKBENCH_DONE: 100%"
        Add-Event "canvas_icon_clicked"
        Write-ResultJson
    }
})

# --- Таймер модального окна ---
$modalTimer = New-Object System.Windows.Forms.Timer
$modalTimer.Interval = 250
$modalTimer.Add_Tick({
    $modalTimer.Stop()
    $dlg = New-Object System.Windows.Forms.Form
    $dlg.Text = "Подтверждение лимита / Limit Warning"
    $dlg.Size = New-Object System.Drawing.Size(380, 170)
    $dlg.StartPosition = "CenterParent"
    $dlg.FormBorderStyle = "FixedDialog"
    $dlg.MinimizeBox = $false
    $dlg.MaximizeBox = $false

    $ml = New-Object System.Windows.Forms.Label
    $ml.Text = "Confirm limit override for INV-2026/09?"
    $ml.Location = New-Object System.Drawing.Point(20, 22)
    $ml.Size = New-Object System.Drawing.Size(330, 32)
    $dlg.Controls.Add($ml)

    $mb = New-Object System.Windows.Forms.Button
    $mb.Name = "ConfirmLimitBtn"
    $mb.Text = "Подтвердить"
    $mb.Location = New-Object System.Drawing.Point(110, 72)
    $mb.Size = New-Object System.Drawing.Size(150, 36)
    $mb.Add_Click({
        $script:ModalConfirmed = $true
        $lblModalState.Text = "Modal: CONFIRMED"
        $lblStatusBar.Text = "Status: MODAL_CONFIRMED"
        Add-Event "modal_confirmed"
        $dlg.DialogResult = [System.Windows.Forms.DialogResult]::OK
        $dlg.Close()
    })
    $dlg.Controls.Add($mb)
    [void]$dlg.ShowDialog($form)
})

$btnValidate.Add_Click({
    $lblStatusBar.Text = "Status: VALIDATING"
    Add-Event "validate_clicked"
    $modalTimer.Start()
})

$btnMoveDark.Add_Click({
    $script:DarkShifted = $true
    $form.Location = New-Object System.Drawing.Point(($form.Location.X + 85), ($form.Location.Y + 60))
    $darkBg = [System.Drawing.Color]::FromArgb(30, 32, 38)
    $lightFg = [System.Drawing.Color]::FromArgb(240, 242, 245)
    $form.BackColor = $darkBg
    $lblStatusBar.ForeColor = $lightFg
    $tabOrder.BackColor = $darkBg
    $tabCatalog.BackColor = $darkBg
    $lblShiftState.ForeColor = $lightFg
    $lblPrio.ForeColor = $lightFg
    $lblShiftState.Text = "DARK_SHIFTED"
    $lblStatusBar.Text = "Status: DARK_SHIFTED"
    Add-Event "dark_shifted"
    Save-CanvasLayout
})

$btnRouteTarget.Add_Click({
    if ($script:DarkShifted) {
        $script:AppliedAfterShift = $true
        $lblStatusBar.Text = "Status: APPLIED_AFTER_SHIFT"
        Add-Event "applied_after_shift"
        Write-ResultJson
    } else {
        $lblStatusBar.Text = "Status: APPLIED_EARLY"
    }
})

$tabs.Add_SelectedIndexChanged({
    if ($tabs.SelectedIndex -eq 2) {
        Save-CanvasLayout
    }
})

$form.Add_Shown({
    Save-CanvasLayout
    Write-ResultJson
})

$form.Add_FormClosing({
    $modalTimer.Stop()
    $spinTimer.Stop()
})

[void]$form.ShowDialog()

$ErrorActionPreference = "Stop"
[Console]::InputEncoding = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)

Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType = WindowsRuntime]
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Foundation, ContentType = WindowsRuntime]

$script:AsTaskMethod = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1

function Wait-WinRt($op, [Type]$t) {
    $task = $script:AsTaskMethod.MakeGenericMethod($t).Invoke($null, @($op))
    $task.Wait()
    return $task.Result
}

$script:Engines = @{}
function Get-OcrEngine([string]$langCode) {
    if (-not $langCode) { $langCode = "en" }
    if ($script:Engines.ContainsKey($langCode)) {
        return $script:Engines[$langCode]
    }
    $eng = $null
    try {
        $eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new($langCode))
    } catch { }
    if (-not $eng) {
        $eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
    }
    $script:Engines[$langCode] = $eng
    return $eng
}

# Warm up default user-profile engine once at startup
$null = Get-OcrEngine "en"

while ($true) {
    $raw = [Console]::In.ReadLine()
    if ($null -eq $raw) { break }
    $raw = $raw.Trim()
    if (-not $raw) { continue }

    $reqId = 0
    try {
        $req = $raw | ConvertFrom-Json
        $reqId = if ($null -ne $req.id) { $req.id } else { 0 }
        if ($req.cmd -eq "quit") {
            $resp = @{ id = $reqId; ok = $true; bye = $true } | ConvertTo-Json -Compress
            [Console]::Out.WriteLine($resp)
            [Console]::Out.Flush()
            break
        }

        $sw = [System.Diagnostics.Stopwatch]::StartNew()
        $path = [string]$req.path
        $lang = if ($req.lang) { [string]$req.lang } else { "en" }
        $ox = if ($null -ne $req.origin_x) { [int]$req.origin_x } else { 0 }
        $oy = if ($null -ne $req.origin_y) { [int]$req.origin_y } else { 0 }

        if (-not (Test-Path -LiteralPath $path)) {
            throw "File not found: $path"
        }

        $file = Wait-WinRt ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path)) ([Windows.Storage.StorageFile])
        $stream = Wait-WinRt ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        try {
            $dec = Wait-WinRt ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
            $sbmp = Wait-WinRt ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
            $eng = Get-OcrEngine $lang
            $res = Wait-WinRt ($eng.RecognizeAsync($sbmp)) ([Windows.Media.Ocr.OcrResult])
        } finally {
            if ($stream) { $stream.Dispose() }
        }

        $lines = New-Object System.Collections.Generic.List[object]
        foreach ($line in $res.Lines) {
            $minX = [double]::MaxValue
            $minY = [double]::MaxValue
            $maxX = [double]::MinValue
            $maxY = [double]::MinValue
            foreach ($w in $line.Words) {
                $r = $w.BoundingRect
                if ($r.X -lt $minX) { $minX = $r.X }
                if ($r.Y -lt $minY) { $minY = $r.Y }
                $rx = $r.X + $r.Width
                $ry = $r.Y + $r.Height
                if ($rx -gt $maxX) { $maxX = $rx }
                if ($ry -gt $maxY) { $maxY = $ry }
            }
            if ($maxX -lt $minX) { continue }
            $lines.Add(@{
                text = $line.Text
                cx   = [int][Math]::Round($ox + ($minX + $maxX) / 2.0)
                cy   = [int][Math]::Round($oy + ($minY + $maxY) / 2.0)
                x    = [int][Math]::Round($ox + $minX)
                y    = [int][Math]::Round($oy + $minY)
                w    = [int][Math]::Round($maxX - $minX)
                h    = [int][Math]::Round($maxY - $minY)
            })
        }
        $sw.Stop()
        $resp = @{
            id    = $reqId
            ok    = $true
            lines = @($lines.ToArray())
            ms    = [int]$sw.ElapsedMilliseconds
        } | ConvertTo-Json -Depth 5 -Compress
        [Console]::Out.WriteLine($resp)
        [Console]::Out.Flush()
    } catch {
        $errMsg = $_.Exception.Message
        $resp = @{ id = $reqId; ok = $false; error = $errMsg } | ConvertTo-Json -Compress
        [Console]::Out.WriteLine($resp)
        [Console]::Out.Flush()
    }
}

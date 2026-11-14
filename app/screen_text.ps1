# Reads the text shown in ONE window (captured with PrintWindow, so windows on top of it can't leak in) using
# Windows' built-in OCR. Prints one JSON object: {"ok":bool,"black":bool,"w":int,"h":int,"text":"line | line | ..."}
# Used by APICapture.py to spot on-screen errors such as "Server shutdown":  powershell -NoProfile -File screen_text.ps1 -Hwnd 12345
param([Parameter(Mandatory = $true)][Int64]$Hwnd, [string]$SavePng = "")
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.Runtime.WindowsRuntime
Add-Type @"
using System; using System.Runtime.InteropServices;
public class PW {
  [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h, IntPtr hdc, uint flags);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int L, T, R, B; }
}
"@
function Done($ok, $black, $w, $h, $text) {
    $json = [pscustomobject]@{ ok = $ok; black = $black; w = $w; h = $h; text = $text } | ConvertTo-Json -Compress
    # ASCII only: OCR text can contain junk characters that a console code page would mangle
    [regex]::Replace($json, '[^\x00-\x7F]', { param($m) ('\u{0:x4}' -f [int][char]$m.Value) })
    exit 0
}
$h = [IntPtr]$Hwnd
$r = New-Object PW+RECT
if (-not [PW]::GetWindowRect($h, [ref]$r)) { Done $false $false 0 0 "" }
$w = $r.R - $r.L; $ht = $r.B - $r.T
if ($w -lt 50 -or $ht -lt 50) { Done $false $false $w $ht "" }
$bmp = New-Object System.Drawing.Bitmap $w, $ht
$g = [System.Drawing.Graphics]::FromImage($bmp)
$hdc = $g.GetHdc()
$okPrint = [PW]::PrintWindow($h, $hdc, 2)   # 2 = PW_RENDERFULLCONTENT (also captures DirectX content)
$g.ReleaseHdc($hdc); $g.Dispose()
# a black / empty capture means the window can't be read this way
$sum = 0; $n = 0
for ($y = 0; $y -lt $ht; $y += [Math]::Max(1, [int]($ht / 24))) {
    for ($x = 0; $x -lt $w; $x += [Math]::Max(1, [int]($w / 24))) { $c = $bmp.GetPixel($x, $y); $sum += $c.R + $c.G + $c.B; $n++ }
}
$black = ($n -gt 0 -and ($sum / $n) -lt 3)
if ($SavePng) { $bmp.Save($SavePng, [System.Drawing.Imaging.ImageFormat]::Png) }
if (-not $okPrint -or $black) { $bmp.Dispose(); Done $okPrint $black $w $ht "" }

$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Storage.Streams, ContentType = WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, $type) { $t = $asTask.MakeGenericMethod($type).Invoke($null, @($op)); $t.Wait(-1) | Out-Null; $t.Result }
$ms = New-Object System.IO.MemoryStream
$bmp.Save($ms, [System.Drawing.Imaging.ImageFormat]::Png); $bmp.Dispose()
$ras = New-Object Windows.Storage.Streams.InMemoryRandomAccessStream
$dw = New-Object Windows.Storage.Streams.DataWriter($ras.GetOutputStreamAt(0))
$dw.WriteBytes($ms.ToArray()); [void](Await ($dw.StoreAsync()) ([uint32]))
$dec = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($ras)) ([Windows.Graphics.Imaging.BitmapDecoder])
$sb = Await ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
$res = Await ($engine.RecognizeAsync($sb)) ([Windows.Media.Ocr.OcrResult])
Done $true $false $w $ht ((@($res.Lines) | ForEach-Object { $_.Text }) -join ' | ')

# Reads text from image files with the OCR engine built into Windows.
# Runs as one long-lived Windows PowerShell process: reads an image path per line on stdin,
# writes the recognised text as one JSON line per image on stdout.
$ErrorActionPreference = "Stop"
# Talk UTF-8 both ways; the console default is the old OEM code page (umlauts would break).
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
[Console]::InputEncoding = New-Object System.Text.UTF8Encoding $false
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]

$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq "AsTask" -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq "IAsyncOperation``1" } | Select-Object -First 1

function Await($operation, [Type]$resultType) {
    $task = $asTask.MakeGenericMethod($resultType).Invoke($null, @($operation))
    $task.Wait() | Out-Null
    $task.Result
}

$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { [Console]::Out.WriteLine('{"error":"no OCR language installed"}'); exit 1 }
[Console]::Out.WriteLine((ConvertTo-Json -Compress @{ ready = $true; language = $engine.RecognizerLanguage.LanguageTag;
    max_dimension = [Windows.Media.Ocr.OcrEngine]::MaxImageDimension }))
[Console]::Out.Flush()

while ($null -ne ($path = [Console]::In.ReadLine())) {
    $stream = $null; $bitmap = $null
    try {
        $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path)) ([Windows.Storage.StorageFile])
        $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $lines = @($result.Lines | ForEach-Object { $_.Text })
        # One box per recognised word, so the caller can show what was read and what was missed.
        $boxes = @($result.Lines | ForEach-Object { $_.Words } | ForEach-Object {
            $r = $_.BoundingRect; ,@([int]$r.X, [int]$r.Y, [int]$r.Width, [int]$r.Height) })
        [Console]::Out.WriteLine((ConvertTo-Json -Compress -Depth 4 @{ lines = $lines; boxes = $boxes }))
    } catch {
        [Console]::Out.WriteLine((ConvertTo-Json -Compress @{ error = $_.Exception.Message }))
    } finally {
        # Release the file right away; a held file makes the next write fail with "Invalid argument".
        if ($bitmap) { $bitmap.Dispose() }
        if ($stream) { $stream.Dispose() }
    }
    [Console]::Out.Flush()
}

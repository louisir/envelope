[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$androidRoot = Join-Path $repoRoot 'apps\envelope_app\android\app\src\main\res'
$destination = Join-Path $repoRoot 'apps\envelope_windows\Envelope.Windows\Resources'
Add-Type -AssemblyName System.Drawing

function ConvertTo-DesktopIconPng([string]$Path) {
    $source = [Drawing.Bitmap]::new($Path)
    $bitmap = $null
    $stream = [IO.MemoryStream]::new()
    try {
        if ($source.Width -ne $source.Height -or $source.Width -lt 1 -or $source.Width -gt 256) {
            throw 'Unexpected Android icon dimensions.'
        }
        $size = $source.Width
        $bitmap = $source.Clone([Drawing.Rectangle]::new(0, 0, $size, $size), [Drawing.Imaging.PixelFormat]::Format32bppArgb)
        # The launcher artwork was flattened onto white. Flood only from the
        # outside corners, stopping at the solid background, so the white
        # envelope and lock remain intact. Recover edge coverage from the
        # white/background blend instead of leaving a white antialiasing halo.
        $background = $source.GetPixel([int]($size / 2), 0)
        if ($background.A -ne 255 -or $background.B -eq 255) {
            throw 'Expected an opaque colored background at the top center.'
        }
        $visited = [bool[]]::new($size * $size)
        $pending = [Collections.Generic.Queue[int]]::new()
        foreach ($index in @(0, ($size - 1), ($size * ($size - 1)), ($size * $size - 1))) {
            $pending.Enqueue($index)
        }
        while ($pending.Count -gt 0) {
            $index = $pending.Dequeue()
            if ($visited[$index]) { continue }
            $visited[$index] = $true
            $x = $index % $size
            $y = [int][Math]::Floor($index / $size)
            $pixel = $source.GetPixel($x, $y)
            if ($pixel.A -gt 0) {
                $coverage = (255.0 - $pixel.B) / (255.0 - $background.B)
                if ($coverage -ge 1 -or
                    [Math]::Abs($pixel.R - (255 + $coverage * ($background.R - 255))) -gt 3 -or
                    [Math]::Abs($pixel.G - (255 + $coverage * ($background.G - 255))) -gt 3) {
                    continue
                }
                $alpha = [int][Math]::Round($pixel.A * $coverage)
                $bitmap.SetPixel($x, $y, [Drawing.Color]::FromArgb($alpha, $background.R, $background.G, $background.B))
            }
            if ($x -gt 0) { $pending.Enqueue($index - 1) }
            if ($x -lt ($size - 1)) { $pending.Enqueue($index + 1) }
            if ($y -gt 0) { $pending.Enqueue($index - $size) }
            if ($y -lt ($size - 1)) { $pending.Enqueue($index + $size) }
        }
        $bitmap.Save($stream, [Drawing.Imaging.ImageFormat]::Png)
        return ,$stream.ToArray()
    } finally {
        if ($null -ne $bitmap) { $bitmap.Dispose() }
        $source.Dispose()
        $stream.Dispose()
    }
}

function Resize-DesktopIconPng([byte[]]$Bytes, [int]$Size) {
    $sourceStream = [IO.MemoryStream]::new($Bytes)
    $source = [Drawing.Bitmap]::new($sourceStream)
    $bitmap = [Drawing.Bitmap]::new($Size, $Size, [Drawing.Imaging.PixelFormat]::Format32bppArgb)
    $graphics = [Drawing.Graphics]::FromImage($bitmap)
    $attributes = [Drawing.Imaging.ImageAttributes]::new()
    $output = [IO.MemoryStream]::new()
    try {
        # Resize only after restoring transparency. Interpolate RGBA together
        # and clamp the source edges, keeping the rounded edge free of a white
        # matte or a semitransparent seam along the solid outer edges.
        $graphics.CompositingMode = [Drawing.Drawing2D.CompositingMode]::SourceCopy
        $graphics.CompositingQuality = [Drawing.Drawing2D.CompositingQuality]::HighQuality
        $graphics.InterpolationMode = [Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
        $graphics.PixelOffsetMode = [Drawing.Drawing2D.PixelOffsetMode]::HighQuality
        $attributes.SetWrapMode([Drawing.Drawing2D.WrapMode]::TileFlipXY)
        $graphics.DrawImage($source, [Drawing.Rectangle]::new(0, 0, $Size, $Size),
            0, 0, $source.Width, $source.Height, [Drawing.GraphicsUnit]::Pixel, $attributes)
        $bitmap.Save($output, [Drawing.Imaging.ImageFormat]::Png)
        return ,$output.ToArray()
    } finally {
        $output.Dispose()
        $attributes.Dispose()
        $graphics.Dispose()
        $bitmap.Dispose()
        $source.Dispose()
        $sourceStream.Dispose()
    }
}

# WPF keeps the original highest-resolution launcher artwork. Supply exact
# desktop sizes in the ICO so the shell and 32px unread badge need no implicit
# frame selection or resizing from Android-only icon sizes.
$windowPng = ConvertTo-DesktopIconPng (Join-Path $androidRoot 'drawable-xxxhdpi\envelope_artwork.png')
$frames = @(16, 24, 32, 48, 64, 128, 256) | ForEach-Object {
    $data = Resize-DesktopIconPng $windowPng $_
    [PSCustomObject]@{ Width=$_; Height=$_; Bytes=$data }
}
$buffer = [IO.MemoryStream]::new()
$writer = [IO.BinaryWriter]::new($buffer)
try {
    $writer.Write([uint16]0); $writer.Write([uint16]1); $writer.Write([uint16]$frames.Count)
    $offset = 6 + 16 * $frames.Count
    foreach ($frame in $frames) {
        $writer.Write([byte]($frame.Width % 256)); $writer.Write([byte]($frame.Height % 256))
        $writer.Write([byte]0); $writer.Write([byte]0)
        $writer.Write([uint16]1); $writer.Write([uint16]32)
        $writer.Write([uint32]$frame.Bytes.Length); $writer.Write([uint32]$offset)
        $offset += $frame.Bytes.Length
    }
    foreach ($frame in $frames) { $writer.Write([byte[]]$frame.Bytes) }
    $writer.Flush()
    [IO.File]::WriteAllBytes((Join-Path $destination 'AppIcon.ico'), $buffer.ToArray())
    [IO.File]::WriteAllBytes((Join-Path $destination 'AppIcon.png'), $windowPng)
} finally { $writer.Dispose(); $buffer.Dispose() }

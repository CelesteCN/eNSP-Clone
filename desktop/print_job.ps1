param(
  [string]$Printer,
  [string]$Png,
  [int]$Copies = 1
)
Add-Type -AssemblyName System.Drawing
$doc = New-Object System.Drawing.Printing.PrintDocument
$doc.PrinterSettings.PrinterName = $Printer
if (-not $doc.PrinterSettings.IsValid) {
  Write-Output ("ERR: 找不到打印机 " + $Printer)
  exit 1
}
$doc.PrinterSettings.Copies = $Copies
$doc.DocumentName = "eNSP 克隆 - 拓扑"
$doc.add_PrintPage({
  param($s, $e)
  $img = [System.Drawing.Image]::FromFile($Png)
  $w = $e.MarginBounds.Width
  $h = [int]($img.Height * $w / $img.Width)
  if ($h -gt $e.MarginBounds.Height) {
    $h = $e.MarginBounds.Height
    $w = [int]($img.Width * $h / $img.Height)
  }
  $e.Graphics.DrawImage($img, $e.MarginBounds.X, $e.MarginBounds.Y, $w, $h)
  $img.Dispose()
  $e.HasMorePages = $false
})
try {
  $doc.Print()
  Write-Output "OK"
} catch {
  Write-Output ("ERR: " + $_.Exception.Message)
}

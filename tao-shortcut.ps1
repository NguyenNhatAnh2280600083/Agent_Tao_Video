# Tao loi tat "Agent Tao Video" tren Desktop, tro toi Start.cmd trong thu muc nay.
# Chay khi ban muon: powershell -ExecutionPolicy Bypass -File .\tao-shortcut.ps1
$ErrorActionPreference = "Stop"
$target = Join-Path $PSScriptRoot "Start.cmd"
$desktop = [Environment]::GetFolderPath("Desktop")
$link = Join-Path $desktop "Agent Tao Video.lnk"
if (Test-Path $link) {
    Write-Host "Da co loi tat: $link (khong ghi de)."
    exit 0
}
$shell = New-Object -ComObject WScript.Shell
$sc = $shell.CreateShortcut($link)
$sc.TargetPath = $target
$sc.WorkingDirectory = $PSScriptRoot
$sc.Description = "Mo giao dien Agent Tao Video (127.0.0.1)"
$sc.Save()
Write-Host "Da tao loi tat: $link"

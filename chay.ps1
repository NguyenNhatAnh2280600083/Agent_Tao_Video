# Chay mot lenh cua ung dung. Vi du:
#   .\chay.ps1 doctor
#   .\chay.ps1 sheet-sync
#   .\chay.ps1 flow-session
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
chcp 65001 > $null
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONUTF8 = "1"
& .\.venv\Scripts\python.exe -m app.cli @args
exit $LASTEXITCODE

# Cai dat moi truong cho ung dung (Windows PowerShell 5.1).
# Chay: powershell -ExecutionPolicy Bypass -File .\setup.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "Tao moi truong ao .venv ..."
    py -3.12 -m venv .venv
    if (-not $?) { python -m venv .venv }
}
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

if (-not (Test-Path "config\config.toml")) {
    Copy-Item "config\config.example.toml" "config\config.toml"
    Write-Host "Da tao config\config.toml tu ban mau."
}

# Ung dung dung Google Chrome da cai tren may (channel=chrome), khong tai trinh duyet khac.
.\.venv\Scripts\python.exe -m app.cli doctor

Write-Host ""
Write-Host "Cai dat xong. Mo ung dung: bam dup Start.cmd (giao dien chi chay tren 127.0.0.1)."
Write-Host "Muon co loi tat tren Desktop: powershell -ExecutionPolicy Bypass -File .\tao-shortcut.ps1"

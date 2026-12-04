# Khoi dong giao dien web Agent Tao Video tren may nay (chi 127.0.0.1).
# Chay: bam dup Start.cmd, hoac: powershell -ExecutionPolicy Bypass -File .\start.ps1 [-Port 8765] [-NoBrowser] [-NoOllama]
param(
    [int]$Port = 0,
    [switch]$NoBrowser,
    [switch]$NoOllama
)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
chcp 65001 > $null
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONUTF8 = "1"

$problems = @()
$py = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"

# 1. Moi truong Python
if (-not (Test-Path $py)) {
    $problems += "Chua co moi truong Python cua ung dung (.venv). Hay chay setup.ps1 truoc: powershell -ExecutionPolicy Bypass -File .\setup.ps1"
} else {
    $ok = $true
    try {
        & $py -c "import fastapi, uvicorn, playwright" 2>$null
        if ($LASTEXITCODE -ne 0) { $ok = $false }
    } catch { $ok = $false }
    if (-not $ok) {
        $problems += "Thieu thu vien Python (fastapi/uvicorn/playwright). Hay chay lai setup.ps1."
    }
}

# 2. Cau hinh
if (-not (Test-Path "config\config.toml")) {
    $problems += "Chua co config\config.toml. Hay chay setup.ps1 (no se chep tu config\config.example.toml)."
}

# 3. ffmpeg / ffprobe
foreach ($tool in @("ffmpeg", "ffprobe")) {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
        $problems += "Khong tim thay $tool trong PATH. Can cai FFmpeg va them thu muc bin vao PATH (ung dung dung no de kiem tra va ghep video)."
    }
}

# 4. Google Chrome (ung dung mo Chrome voi profile RIENG, khong dung profile ca nhan)
$chromePaths = @(
    "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
    "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
    "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe"
)
if (-not ($chromePaths | Where-Object { $_ -and (Test-Path $_) })) {
    $problems += "Khong tim thay Google Chrome. Can cai Chrome de dieu khien Google Flow."
}

if ($problems.Count -gt 0) {
    Write-Host ""
    Write-Host "Chua the khoi dong vi:" -ForegroundColor Yellow
    foreach ($p in $problems) { Write-Host " - $p" -ForegroundColor Yellow }
    Write-Host ""
    exit 1
}

# 4b. Mo san Ollama (mo hinh viet kich ban chay tren may) neu chua chay. Khong chan khoi dong neu that bai.
if (-not $NoOllama) {
    $ollamaHost = if ($env:OLLAMA_HOST) { $env:OLLAMA_HOST.Trim() } else { "127.0.0.1:11434" }
    if ($ollamaHost -notmatch "^https?://") { $ollamaHost = "http://$ollamaHost" }
    $ollamaHost = $ollamaHost.TrimEnd("/").Replace("://0.0.0.0", "://127.0.0.1")
    $ollamaUp = {
        try { Invoke-RestMethod -Uri "$ollamaHost/api/tags" -TimeoutSec 1 | Out-Null; $true } catch { $false }
    }
    if (& $ollamaUp) {
        Write-Host "Ollama da san sang."
    } elseif ($ollamaHost -notmatch "^https?://(127\.0\.0\.1|localhost|\[::1\])(:|$)") {
        Write-Host "Ollama dat o may khac ($ollamaHost) va chua tra loi. Bo qua buoc tu mo." -ForegroundColor Yellow
    } else {
        $ollamaExe = (Get-Command ollama -ErrorAction SilentlyContinue).Source
        if (-not $ollamaExe) {
            $try = Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe"
            if (Test-Path $try) { $ollamaExe = $try }
        }
        if (-not $ollamaExe) {
            Write-Host "Khong tim thay Ollama tren may nen khong tu mo duoc (cai tai ollama.com neu muon dung mo hinh local)." -ForegroundColor Yellow
        } else {
            Write-Host "Dang mo Ollama..."
            Start-Process -FilePath $ollamaExe -ArgumentList "serve" -WindowStyle Hidden
            $ready = $false
            for ($i = 0; $i -lt 30; $i++) {
                if (& $ollamaUp) { $ready = $true; break }
                Start-Sleep -Seconds 1
            }
            if ($ready) { Write-Host "Ollama da san sang." }
            else { Write-Host "Ollama chua tra loi sau 30 giay. Ung dung van mo; hay mo Ollama thu cong neu can viet kich ban." -ForegroundColor Yellow }
        }
    }
}

# 5. Cong da co ung dung khac chiem?
if ($Port -eq 0) {
    $Port = [int](& $py -c "from app.config import load_config; print(load_config().web['port'])")
}
$url = "http://127.0.0.1:$Port/"
try {
    $health = Invoke-RestMethod -Uri "${url}api/health" -TimeoutSec 2
    if ($health.app -eq "agent-tao-video") {
        Write-Host "Ung dung da dang chay: $url"
        if (-not $NoBrowser) { Start-Process $url }
        exit 0
    }
    Write-Host "Cong $Port dang bi mot chuong trinh khac dung. Chay lai voi cong khac, vi du: .\start.ps1 -Port 8766" -ForegroundColor Yellow
    exit 1
} catch {
    $listening = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    if ($listening) {
        Write-Host "Cong $Port dang bi mot chuong trinh khac dung. Chay lai voi cong khac, vi du: .\start.ps1 -Port 8766" -ForegroundColor Yellow
        exit 1
    }
}

$argsList = @("-m", "app.web", "--port", "$Port")
if ($NoBrowser) { $argsList += "--no-browser" }
& $py @argsList
exit $LASTEXITCODE

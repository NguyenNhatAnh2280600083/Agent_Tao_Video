# Cai cong cu giong noi chay tren may (VieNeu-TTS v3 Turbo) vao moi truong rieng .venv-voice.
# Chay: powershell -ExecutionPolicy Bypass -File .\setup_voice.ps1
# Can mang: tai thu vien tu pypi.org va khoang 640 MB mo hinh tu huggingface.co.
# Khong gui ban thu hay du lieu cua ung dung ra ngoai.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$python = ".\.venv-voice\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Host "Tao moi truong ao .venv-voice ..."
    py -3.12 -m venv .venv-voice
    if (-not $?) { python -m venv .venv-voice }
}
& $python -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { throw "Khong cap nhat duoc pip." }
& $python -m pip install "vieneu==3.8.6"
if ($LASTEXITCODE -ne 0) { throw "Khong cai duoc vieneu." }

$dataDir = (& .\.venv\Scripts\python.exe -c "from app.config import load_config; print(load_config().data_dir)")
if ($LASTEXITCODE -ne 0 -or -not $dataDir) { throw "Khong doc duoc thu muc du lieu cua ung dung." }
$home_ = Join-Path $dataDir "voice_models"
New-Item -ItemType Directory -Force $home_ | Out-Null
$marker = Join-Path $home_ "vieneu.json"
if (Test-Path $marker) { Remove-Item $marker -Confirm:$false }

$sample = Join-Path $home_ "selftest_sample.wav"
$out = Join-Path $home_ "selftest_out.wav"
$request = Join-Path $home_ "selftest_request.json"
$result = Join-Path $home_ "selftest_result.json"
$json = @{ op = "selftest"; sample = $sample; items = @(@{ text = "Xin chao."; target = $out }) } | ConvertTo-Json -Depth 4
[System.IO.File]::WriteAllText($request, $json, (New-Object System.Text.UTF8Encoding($false)))

$env:HF_HOME = Join-Path $home_ "hf"
Write-Host "Tai mo hinh (lan dau co the lau) ..."
& $python -I -X utf8 .\app\voice_worker\vieneu_worker.py $request $result
if ($LASTEXITCODE -ne 0) { throw "Chay thu that bai. Xem loi phia tren." }

Write-Host "Kiem tra chay khong mang ..."
$env:HF_HUB_OFFLINE = "1"
& $python -I -X utf8 .\app\voice_worker\vieneu_worker.py $request $result
$offlineOk = ($LASTEXITCODE -eq 0)
Remove-Item Env:HF_HUB_OFFLINE
Remove-Item Env:HF_HOME
if (-not $offlineOk) { throw "Chay khong mang that bai, nen chua danh dau la da cai." }

Copy-Item $result $marker
Remove-Item $sample, $out, $request, $result -Confirm:$false
Write-Host ""
Write-Host "Xong. Mo ung dung, vao trang 'Giong noi', chon 'VieNeu-TTS (tren may)'."
Write-Host "Luu y: buoc chay thu chi xac nhan mo hinh chay duoc, chua danh gia chat luong giong. Hay nghe thu."

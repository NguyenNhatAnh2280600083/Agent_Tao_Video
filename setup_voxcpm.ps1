# Cai cong cu giong noi VoxCPM2 (chay tren card NVIDIA) vao moi truong rieng .venv-voxcpm.
# Chay: powershell -ExecutionPolicy Bypass -File .\setup_voxcpm.ps1
# Can mang: PyTorch GPU tu download.pytorch.org, thu vien tu pypi.org, mo hinh khoang 5 GB tu huggingface.co.
# Tong dung luong tai va dia chiem nhieu GB. Khong dung vao .venv-voice (VieNeu).
# Khong gui ban thu hay du lieu cua ung dung ra ngoai.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$python = ".\.venv-voxcpm\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Host "Tao moi truong ao .venv-voxcpm ..."
    py -3.12 -m venv .venv-voxcpm
    if (-not $?) { python -m venv .venv-voxcpm }
}
& $python -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { throw "Khong cap nhat duoc pip." }

Write-Host "Cai PyTorch GPU ..."
& $python -m pip install --no-cache-dir "torch==2.8.0" "torchaudio==2.8.0" --index-url https://download.pytorch.org/whl/cu128
if ($LASTEXITCODE -ne 0) { throw "Khong cai duoc PyTorch GPU." }

Write-Host "Cai voxcpm ..."
& $python -m pip install --no-cache-dir "voxcpm==2.0.3" "torch==2.8.0" "torchaudio==2.8.0" "torchcodec==0.7.0"
if ($LASTEXITCODE -ne 0) { throw "Khong cai duoc voxcpm." }

$dataDir = (& .\.venv\Scripts\python.exe -c "from app.config import load_config; print(load_config().data_dir)")
if ($LASTEXITCODE -ne 0 -or -not $dataDir) { throw "Khong doc duoc thu muc du lieu cua ung dung." }
$home_ = Join-Path $dataDir "voice_models"
$modelDir = Join-Path $home_ "voxcpm2"
New-Item -ItemType Directory -Force $modelDir | Out-Null
$marker = Join-Path $home_ "voxcpm.json"
if (Test-Path $marker) { Remove-Item $marker -Confirm:$false }

$env:HF_HOME = Join-Path $home_ "hf"
$env:HF_HUB_DISABLE_TELEMETRY = "1"
Write-Host "Tai mo hinh VoxCPM2 (khoang 5 GB) ..."
$revision = "7936080b41163874f38610f46f438e2c0757f9fd"
& $python -I -X utf8 -c "import sys; from huggingface_hub import snapshot_download; snapshot_download('openbmb/VoxCPM2', revision=sys.argv[2], local_dir=sys.argv[1])" $modelDir $revision
if ($LASTEXITCODE -ne 0) { throw "Khong tai duoc mo hinh." }

$out = Join-Path $home_ "voxcpm_selftest.wav"
$request = Join-Path $home_ "voxcpm_selftest_request.json"
$result = Join-Path $home_ "voxcpm_selftest_result.json"
$json = @{ op = "selftest"; model_dir = $modelDir; items = @(@{ text = "Xin chao cac ban."; target = $out }) } | ConvertTo-Json -Depth 4
[System.IO.File]::WriteAllText($request, $json, (New-Object System.Text.UTF8Encoding($false)))

Write-Host "Chay thu o che do khong mang ..."
$env:HF_HUB_OFFLINE = "1"
& $python -I -X utf8 .\app\voice_worker\voxcpm_worker.py $request $result
$ok = ($LASTEXITCODE -eq 0)
Remove-Item Env:HF_HUB_OFFLINE
Remove-Item Env:HF_HOME
Remove-Item Env:HF_HUB_DISABLE_TELEMETRY
if (-not $ok) { throw "Chay thu that bai (xem loi phia tren), nen chua danh dau la da cai." }

Copy-Item $result $marker
Remove-Item $out, $request, $result -Confirm:$false
Write-Host ""
Write-Host "Xong. Khoi dong lai ung dung, vao trang 'Giong noi', chon 'VoxCPM2 (tren may)'."
Write-Host "Luu y: buoc chay thu chi xac nhan mo hinh chay duoc, chua danh gia chat luong giong. Hay nghe thu."

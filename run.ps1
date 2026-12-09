$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    Write-Host "Creating virtual environment..."
    python -m venv .venv
    & $venvPython -m pip install -r requirements.txt
}

Write-Host "Starting vllm-ascend PR Auto-Review Workbench at http://127.0.0.1:8765 ..."
& $venvPython -m uvicorn app.main:app --host 127.0.0.1 --port 8765 --reload

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "Creating virtual environment..."
    python -m venv .venv
    .\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-local.txt
    .\.venv\Scripts\playwright.exe install chromium
}

Write-Host "Starting Job AI dashboard at http://127.0.0.1:8000 ..."
Start-Process "http://127.0.0.1:8000"
.\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000

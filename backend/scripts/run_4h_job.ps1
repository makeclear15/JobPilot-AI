$backendDir = "C:\Users\Dinesh\.gemini\antigravity\scratch\JobPilot-AI\backend"
$frontendDir = "C:\Users\Dinesh\.gemini\antigravity\scratch\JobPilot-AI\frontend"

# Start backend if port 8000 is not already listening
if (-not (Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue)) {
    Start-Process -FilePath "$backendDir\.venv\Scripts\python.exe" `
        -ArgumentList "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000" `
        -WorkingDirectory $backendDir `
        -WindowStyle Hidden
}

# Start frontend if port 5173 is not already listening
if (-not (Get-NetTCPConnection -LocalPort 5173 -State Listen -ErrorAction SilentlyContinue)) {
    Start-Process -FilePath "npm.cmd" `
        -ArgumentList "run", "dev" `
        -WorkingDirectory $frontendDir `
        -WindowStyle Hidden
}

Set-Location $backendDir
$env:PYTHONPATH = "."
& ".\.venv\Scripts\python.exe" "scripts\run_4h_scheduler.py"

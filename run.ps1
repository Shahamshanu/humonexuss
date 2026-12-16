# Windows launcher (serves LAN for iOS/Android devices on the same Wi-Fi)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$needsVenv = -not (Test-Path ".venv\Scripts\python.exe")
if (-not $needsVenv) {
    try {
        & .\.venv\Scripts\python.exe -c "import flask" 2>$null | Out-Null
        if ($LASTEXITCODE -ne 0) { $needsVenv = $true }
    } catch {
        $needsVenv = $true
    }
}

if ($needsVenv) {
    if (Test-Path ".venv") { Remove-Item -Recurse -Force ".venv" }
    python -m venv .venv
    & .\.venv\Scripts\python.exe -m pip install --upgrade pip
    & .\.venv\Scripts\pip.exe install -r requirements.txt
}

if (-not $env:HOST) { $env:HOST = "0.0.0.0" }
if (-not $env:PORT) { $env:PORT = "5000" }

& .\.venv\Scripts\python.exe app.py

param(
    [string]$Message = ""
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Find-Exe {
    param([string]$Name, [string[]]$Fallbacks)
    $cmd = Get-Command $Name -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    foreach ($p in $Fallbacks) {
        if (Test-Path $p) { return $p }
    }
    return $null
}

$git = Find-Exe "git" @(
    "C:\Program Files\Git\cmd\git.exe",
    "C:\Program Files (x86)\Git\cmd\git.exe",
    "$env:LOCALAPPDATA\Programs\Git\cmd\git.exe"
)
if (-not $git) {
    Write-Error "Git is not installed yet. Install Git for Windows (https://git-scm.com/download/win) or GitHub Desktop, then re-run .\sync-github.ps1"
}

$gh = Find-Exe "gh" @(
    "C:\Program Files\GitHub CLI\gh.exe",
    "$env:LOCALAPPDATA\Programs\GitHub CLI\gh.exe"
)

if (-not (Test-Path ".git")) {
    & $git init -b main
}

$userName = (& $git config user.name 2>$null)
$userEmail = (& $git config user.email 2>$null)
if (-not $userName -or -not $userEmail) {
    Write-Host "Git author identity is not configured yet." -ForegroundColor Yellow
    Write-Host "Run once with your name and GitHub email:" -ForegroundColor Yellow
    Write-Host '  git config --global user.name "Your Name"' -ForegroundColor Cyan
    Write-Host '  git config --global user.email "you@example.com"' -ForegroundColor Cyan
    exit 1
}

$origin = (& $git remote get-url origin 2>$null)
if (-not $origin) {
    if ($gh) {
        & $gh auth status 2>$null | Out-Null
        if ($LASTEXITCODE -ne 0) {
            Write-Host "Signing in to GitHub via browser..." -ForegroundColor Cyan
            & $gh auth login --web -p https
        }
        & $git add -A
        $hasCommit = $false
        & $git rev-parse --verify HEAD 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) { $hasCommit = $true }
        if (-not $hasCommit) {
            $initMsg = if ($Message) { $Message } else { "Initial commit: HUMONEXUS Kerala emergency grid" }
            & $git commit -m $initMsg
        }
        Write-Host "Creating public GitHub repository 'humonexus' and pushing..." -ForegroundColor Cyan
        & $gh repo create humonexus --public --source=. --remote=origin --push
        exit $LASTEXITCODE
    } else {
        Write-Host "No 'origin' remote is configured yet." -ForegroundColor Yellow
        Write-Host "Either publish via GitHub Desktop as a Public repo named 'humonexus', or create it on github.com and run:" -ForegroundColor Yellow
        Write-Host "  git remote add origin https://github.com/<YOUR_USERNAME>/humonexus.git" -ForegroundColor Cyan
        Write-Host "Then re-run .\sync-github.ps1" -ForegroundColor Cyan
        exit 1
    }
}

& $git add -A
$status = & $git status --porcelain
if (-not $status) {
    Write-Host "Working tree clean. Pushing any unpushed commits..." -ForegroundColor Green
    & $git push -u origin main
    exit $LASTEXITCODE
}

if (-not $Message) {
    $Message = "Update HUMONEXUS ($(Get-Date -Format 'yyyy-MM-dd HH:mm'))"
}

& $git commit -m $Message
& $git push -u origin main
Write-Host "Synced to GitHub successfully!" -ForegroundColor Green

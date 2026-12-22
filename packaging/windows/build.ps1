<#
.SYNOPSIS
  Build 撒豆自动投稿 (Sadou) Windows x64 installer (Sadou-Setup-<version>.exe)
#>
param(
    [string]$Version = "0.1.0",
    [int]$BuildNumber = -1,
    [string]$BuiltAt = "",
    [string]$PythonArchive = "",
    [switch]$SkipFrontend
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Resolve-Path (Join-Path $ScriptDir "..\..")
$DesktopDir = Join-Path $RepoRoot "desktop"
$EmbeddedDir = Join-Path $DesktopDir "src-tauri\resources\embedded-python"
$StageDir = Join-Path $ScriptDir "build\staging"
$DistDir = Join-Path $ScriptDir "dist"
$CleanVer = $Version.TrimStart('v', 'V')

Write-Host "==> [1/5] Preparing trimmed Windows embedded Python (x86_64-pc-windows-msvc)" -ForegroundColor Cyan
$pyArgs = @(
    (Join-Path $RepoRoot "packaging\build_embedded_python.py"),
    "--target", "windows-x64",
    "--output", $EmbeddedDir,
    "--backend", (Join-Path $RepoRoot "backend")
)
if ($PythonArchive) {
    $pyArgs += @("--archive", $PythonArchive)
}
python @pyArgs
if ($LASTEXITCODE -ne 0) { throw "build_embedded_python.py failed" }

$EmbeddedPy = Join-Path $EmbeddedDir "python.exe"
$prevNoUserSite = $env:PYTHONNOUSERSITE
$env:PYTHONNOUSERSITE = "1"
try {
    & $EmbeddedPy -c "import sadou, sadou.daemon, sadou.cli, sadou.mcp_server; from patchright.sync_api import sync_playwright; p = sync_playwright().start(); assert p.chromium.name == 'chromium'; p.stop()"
    if ($LASTEXITCODE -ne 0) { throw "Embedded Python sadou/patchright self-test failed" }
    Write-Host "[OK] Embedded Python sadou & patchright self-test passed" -ForegroundColor Green
} finally {
    if ($null -eq $prevNoUserSite) { Remove-Item Env:PYTHONNOUSERSITE -ErrorAction SilentlyContinue } else { $env:PYTHONNOUSERSITE = $prevNoUserSite }
}

if (-not $SkipFrontend) {
    Write-Host "==> [2/5] Building React 19 frontend" -ForegroundColor Cyan
    Push-Location $DesktopDir
    try {
        npm ci --no-audit --no-fund
        if ($LASTEXITCODE -ne 0) { throw "npm ci failed" }
        npm run build
        if ($LASTEXITCODE -ne 0) { throw "npm run build failed" }
    } finally {
        Pop-Location
    }
} else {
    Write-Host "==> [2/5] Skipping frontend build" -ForegroundColor DarkGray
}

Write-Host "==> [3/5] Building Tauri v2 Windows binary" -ForegroundColor Cyan
$TempTauriConfig = $null
Push-Location $DesktopDir
try {
    $tauriArgs = @("--yes", "@tauri-apps/cli@2", "build", "--no-bundle")
    if ($CleanVer -match '^\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?$') {
        $TempTauriConfig = Join-Path ([System.IO.Path]::GetTempPath()) ("sadou-tauri-version-" + [guid]::NewGuid().ToString("N") + ".json")
        @{ version = $CleanVer } | ConvertTo-Json | Set-Content -Path $TempTauriConfig -Encoding UTF8
        $tauriArgs += @("--config", $TempTauriConfig)
    }
    npx @tauriArgs
    if ($LASTEXITCODE -ne 0) { throw "tauri build failed" }
} finally {
    if ($TempTauriConfig -and (Test-Path $TempTauriConfig)) {
        Remove-Item $TempTauriConfig -Force -ErrorAction SilentlyContinue
    }
    Pop-Location
}

$ExePath = Join-Path $DesktopDir "src-tauri\target\release\sadou.exe"
if (-not (Test-Path $ExePath)) { throw "Expected binary not found: $ExePath" }

Write-Host "==> [4/5] Staging installer payload" -ForegroundColor Cyan
if (Test-Path $StageDir) { Remove-Item $StageDir -Recurse -Force }
New-Item -ItemType Directory -Path (Join-Path $StageDir "resources") -Force | Out-Null
Copy-Item $ExePath (Join-Path $StageDir "sadou.exe") -Force
Copy-Item $EmbeddedDir (Join-Path $StageDir "resources\embedded-python") -Recurse -Force
Set-Content -Path (Join-Path $StageDir "VERSION") -Value $CleanVer -Encoding ASCII
@"
@echo off
set PYTHONNOUSERSITE=1
"%~dp0resources\embedded-python\python.exe" -m sadou.cli %*
"@ | Set-Content -Path (Join-Path $StageDir "sadou.cmd") -Encoding ASCII
@"
@echo off
set PYTHONNOUSERSITE=1
"%~dp0resources\embedded-python\python.exe" -m sadou.mcp_server %*
"@ | Set-Content -Path (Join-Path $StageDir "sadou-mcp.cmd") -Encoding ASCII
@"
@echo off
set PYTHONNOUSERSITE=1
"%~dp0resources\embedded-python\python.exe" -m sadou.cli %*
"@ | Set-Content -Path (Join-Path $StageDir "sau-desk.cmd") -Encoding ASCII
@"
@echo off
set PYTHONNOUSERSITE=1
"%~dp0resources\embedded-python\python.exe" -m sadou.mcp_server %*
"@ | Set-Content -Path (Join-Path $StageDir "sau-mcp.cmd") -Encoding ASCII

if ($BuildNumber -lt 0) {
    try {
        $BuildNumber = [int]((& git -C $RepoRoot rev-list --count HEAD).Trim())
    } catch {
        $BuildNumber = 0
    }
}
if (-not $BuiltAt) {
    $BuiltAt = [DateTime]::UtcNow.ToString("yyyy-MM-ddTHH:mm:ssZ")
}
$Channel = if ($CleanVer -like "*-*") { "beta" } else { "stable" }
@{
    version      = $CleanVer
    build_number = $BuildNumber
    built_at     = $BuiltAt
    channel      = $Channel
} | ConvertTo-Json | Set-Content -Path (Join-Path $StageDir "resources\embedded-python\build-meta.json") -Encoding UTF8

# Prefer real Inno Setup 6 install directories over Chocolatey shims so Languages\ resolves accurately.
$candidates = @(
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
)
$Iscc = $candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $Iscc) {
    $Iscc = (Get-Command ISCC.exe -ErrorAction SilentlyContinue)?.Source
}
if (-not $Iscc) { throw "ISCC.exe (Inno Setup 6) not found. Install via: choco install innosetup -y" }

$InnoRoot = Split-Path -Parent $Iscc
$OfficialIsl = Join-Path $InnoRoot "Languages\ChineseSimplified.isl"
$UnofficialIsl = Join-Path $InnoRoot "Languages\Unofficial\ChineseSimplified.isl"
if (Test-Path $OfficialIsl) {
    $ChineseIsl = "compiler:Languages\ChineseSimplified.isl"
} elseif (Test-Path $UnofficialIsl) {
    $ChineseIsl = "compiler:Languages\Unofficial\ChineseSimplified.isl"
} else {
    $FallbackIsl = Join-Path $ScriptDir "build\ChineseSimplified.isl"
    New-Item -ItemType Directory -Path (Split-Path -Parent $FallbackIsl) -Force | Out-Null
    $islUrls = @(
        "https://raw.githubusercontent.com/jrsoftware/issrc/main/Files/Languages/ChineseSimplified.isl",
        "https://raw.githubusercontent.com/kira-96/Inno-Setup-Chinese-Simplified-Translation/master/ChineseSimplified.isl"
    )
    $downloaded = $false
    foreach ($url in $islUrls) {
        try {
            Invoke-WebRequest -Uri $url -OutFile $FallbackIsl -UseBasicParsing -ErrorAction Stop
            $downloaded = $true
            break
        } catch {
            Write-Host "[WARN] Failed downloading ChineseSimplified.isl from $url : $($_.Exception.Message)" -ForegroundColor Yellow
        }
    }
    if ($downloaded) {
        $ChineseIsl = $FallbackIsl
    } else {
        Write-Host "[WARN] Falling back to compiler:Default.isl for ChineseSimplified.isl" -ForegroundColor Yellow
        $ChineseIsl = "compiler:Default.isl"
    }
}

Write-Host "==> [5/5] Compiling Inno Setup installer" -ForegroundColor Cyan
if (-not (Test-Path $DistDir)) { New-Item -ItemType Directory -Path $DistDir -Force | Out-Null }
& $Iscc "/DAppVersion=$CleanVer" "/DSourceDir=$StageDir" "/DOutputDir=$DistDir" "/DChineseIslFile=$ChineseIsl" (Join-Path $ScriptDir "installer.iss")
if ($LASTEXITCODE -ne 0) { throw "ISCC compilation failed" }

$SetupExe = Join-Path $DistDir "Sadou-Setup-$CleanVer.exe"
if (-not (Test-Path $SetupExe)) { throw "Expected installer not created: $SetupExe" }

$Hash = (Get-FileHash -Path $SetupExe -Algorithm SHA256).Hash.ToLower()
"$Hash  $(Split-Path -Leaf $SetupExe)" | Set-Content -Path (Join-Path $DistDir "SHA256SUMS.txt") -Encoding ASCII
@{
    version  = $CleanVer
    platform = "windows"
    arch     = "x64"
    filename = (Split-Path -Leaf $SetupExe)
    sha256   = $Hash
} | ConvertTo-Json | Set-Content -Path (Join-Path $DistDir "latest-win.json") -Encoding UTF8

Write-Host "[OK] Windows installer ready: $SetupExe" -ForegroundColor Green

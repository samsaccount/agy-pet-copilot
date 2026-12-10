param(
    [switch]$SkipAssets,
    [switch]$SkipPluginSync,
    [string]$PythonExe = ""
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$RepoRoot = (Resolve-Path $PSScriptRoot).Path
$VenvDir = Join-Path $RepoRoot ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$ReqFile = Join-Path $RepoRoot "requirements.txt"

function Resolve-CompatiblePython {
    param([string]$Preferred)

    $candidates = @()
    if ($Preferred) {
        $candidates += ,@($Preferred)
    }
    foreach ($ver in @("-3.12", "-3.11", "-3.13")) {
        $pyCmd = Get-Command py -ErrorAction SilentlyContinue
        if ($pyCmd) {
            try {
                $resolved = (& py $ver -c "import sys; print(sys.executable)" 2>$null | Select-Object -First 1).Trim()
                if ($resolved) { $candidates += $resolved }
            } catch {}
        }
    }
    foreach ($cmdName in @("python.exe", "python3.exe", "python")) {
        $cmd = Get-Command $cmdName -ErrorAction SilentlyContinue
        if ($cmd -and $cmd.Source) {
            $candidates += $cmd.Source
        }
    }

    $seen = @{}
    foreach ($exe in $candidates) {
        if (-not $exe -or $seen.ContainsKey($exe)) { continue }
        $seen[$exe] = $true
        try {
            $verOk = (& $exe -c "import sys; print('OK' if (3,11) <= sys.version_info[:2] < (3,14) else 'NO')" 2>$null | Select-Object -First 1).Trim()
            if ($verOk -eq "OK") {
                return $exe
            }
        } catch {}
    }
    throw "Compatible Python (>=3.11, <3.14) not found. Please install Python 3.12 or pass -PythonExe."
}

Write-Host "[1/4] Locating Python 3.11-3.13..."
$BasePython = Resolve-CompatiblePython -Preferred $PythonExe
Write-Host "      Using: $BasePython"

if (-not (Test-Path $VenvPython)) {
    Write-Host "[2/4] Creating virtual environment at .venv..."
    & $BasePython -m venv $VenvDir
    if ($LASTEXITCODE -ne 0) { throw "Failed to create .venv" }
} else {
    Write-Host "[2/4] Reusing existing .venv..."
}

Write-Host "[2/4] Installing dependencies from requirements.txt..."
& $VenvPython -m pip install --upgrade pip --quiet
& $VenvPython -m pip install -r $ReqFile
if ($LASTEXITCODE -ne 0) { throw "Failed to install Python dependencies" }

$ManifestPath = Join-Path $RepoRoot "assets\hakimi\sheets\manifest.json"
if ($SkipAssets) {
    Write-Host "[3/4] Skipping sample sprite/sound asset download (-SkipAssets)."
} elseif (Test-Path $ManifestPath) {
    Write-Host "[3/4] Sample sprite assets already present at assets\hakimi."
} else {
    Write-Host "[3/4] Fetching optional sample sprite/sound assets via fetch_hakimi_assets.ps1..."
    & powershell -ExecutionPolicy Bypass -File (Join-Path $RepoRoot "fetch_hakimi_assets.ps1")
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "Asset download returned exit code $LASTEXITCODE. You can retry .\fetch_hakimi_assets.ps1 later."
    }
}

$BasePythonw = Join-Path (Split-Path -Parent $BasePython) "pythonw.exe"
if (-not (Test-Path $BasePythonw)) { $BasePythonw = $BasePython }

$PluginDir = Join-Path $env:USERPROFILE ".gemini\config\plugins\agy-pet-copilot"
if ($SkipPluginSync) {
    Write-Host "[4/4] Skipping Antigravity plugin sync (-SkipPluginSync)."
} else {
    $ResolvedPlugin = if (Test-Path $PluginDir) { (Resolve-Path $PluginDir).Path } else { [System.IO.Path]::GetFullPath($PluginDir) }
    $HooksDest = Join-Path $PluginDir "hooks"
    $McpDest = Join-Path $PluginDir "mcp"
    $SkillDest = Join-Path $PluginDir "skills\agy-pet-copilot"
    $AssetsDest = Join-Path $PluginDir "assets"

    if ($RepoRoot.TrimEnd('\') -ieq $ResolvedPlugin.TrimEnd('\')) {
        Write-Host "[4/4] Repo is already inside $PluginDir; writing local runtime.json..."
    } else {
        Write-Host "[4/4] Syncing Antigravity plugin bundle -> $PluginDir"
        New-Item -ItemType Directory -Force -Path $PluginDir, $HooksDest, $McpDest, $SkillDest, $AssetsDest | Out-Null

        Copy-Item (Join-Path $RepoRoot "plugin.json") (Join-Path $PluginDir "plugin.json") -Force
        Copy-Item (Join-Path $RepoRoot "hooks.json") (Join-Path $PluginDir "hooks.json") -Force
        Copy-Item (Join-Path $RepoRoot "mcp_config.json") (Join-Path $PluginDir "mcp_config.json") -Force
        Copy-Item (Join-Path $RepoRoot "hooks\notify_pet.mjs") (Join-Path $HooksDest "notify_pet.mjs") -Force
        Copy-Item (Join-Path $RepoRoot "hooks\pet_launcher.mjs") (Join-Path $HooksDest "pet_launcher.mjs") -Force
        Copy-Item (Join-Path $RepoRoot "mcp\server.mjs") (Join-Path $McpDest "server.mjs") -Force
        Copy-Item (Join-Path $RepoRoot "skills\agy-pet-copilot\SKILL.md") (Join-Path $SkillDest "SKILL.md") -Force
        Copy-Item (Join-Path $RepoRoot "assets\logo.svg") (Join-Path $AssetsDest "logo.svg") -Force
    }

    $RuntimeJson = @{
        appRoot    = $RepoRoot
        pythonwExe = $BasePythonw
    } | ConvertTo-Json -Compress
    [System.IO.File]::WriteAllText((Join-Path $PluginDir "runtime.json"), $RuntimeJson, [System.Text.UTF8Encoding]::new($false))
    Write-Host "      Plugin bundle & runtime.json synced cleanly (data/ and .venv/ kept isolated)."
}

Write-Host ""
Write-Host "Setup complete!"
Write-Host "  - Open or reload Antigravity and the pet will auto-start silently alongside it (no cmd flash)."
Write-Host "  - Optional silent manual launch: double-click start_silent.vbs (or run start.bat --console for debug logs)."

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$ProjDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$TargetRoot = Join-Path $ProjDir "assets\hakimi"
$SheetsDir = Join-Path $TargetRoot "sheets"
$SoundsDir = Join-Path $TargetRoot "sounds"
New-Item -ItemType Directory -Force -Path $SheetsDir, $SoundsDir | Out-Null

$TempRepo = Join-Path $env:TEMP ("hakimi_sparse_" + [guid]::NewGuid().ToString("N").Substring(0, 8))

function Fetch-ViaGitSparse {
    Write-Host "[assets] Cloning gemini-loop/sheets and gemini-loop/sounds via git sparse-checkout..."
    git clone --depth 1 --filter=blob:none --sparse https://github.com/hillarybeasley8876-dot/antigravity-hakimi-theme.git $TempRepo
    if ($LASTEXITCODE -ne 0) { throw "git clone failed" }
    Push-Location $TempRepo
    try {
        git sparse-checkout set gemini-loop/sheets gemini-loop/sounds
        if ($LASTEXITCODE -ne 0) { throw "git sparse-checkout failed" }
    } finally {
        Pop-Location
    }
    Copy-Item (Join-Path $TempRepo "gemini-loop\sheets\*") $SheetsDir -Force
    Copy-Item (Join-Path $TempRepo "gemini-loop\sounds\*") $SoundsDir -Force
}

function Fetch-ViaHttpFallback {
    Write-Host "[assets] Falling back to raw HTTP download for core assets..."
    $Base = "https://raw.githubusercontent.com/hillarybeasley8876-dot/antigravity-hakimi-theme/main/gemini-loop"
    $StaticSheets = @("manifest.json", "rest.png", "drowsy.png", "sleep.png")
    foreach ($f in $StaticSheets) {
        Invoke-WebRequest -UseBasicParsing "$Base/sheets/$f" -Headers @{"User-Agent"="agy-pet-copilot"} -OutFile (Join-Path $SheetsDir $f)
    }
    $Manifest = Get-Content (Join-Path $SheetsDir "manifest.json") -Raw | ConvertFrom-Json
    foreach ($prop in $Manifest.clips.PSObject.Properties) {
        foreach ($f in $prop.Value.files) {
            Invoke-WebRequest -UseBasicParsing "$Base/sheets/$f" -Headers @{"User-Agent"="agy-pet-copilot"} -OutFile (Join-Path $SheetsDir $f)
        }
    }
    foreach ($s in @("alert.wav", "bonk.wav", "hiss.wav", "land.wav", "nom.wav", "nya.wav", "palm.wav")) {
        Invoke-WebRequest -UseBasicParsing "$Base/sounds/$s" -Headers @{"User-Agent"="agy-pet-copilot"} -OutFile (Join-Path $SoundsDir $s)
    }
}

try {
    Fetch-ViaGitSparse
} catch {
    Write-Warning "Sparse checkout failed: $_"
    Fetch-ViaHttpFallback
} finally {
    if (Test-Path $TempRepo) {
        Remove-Item -Recurse -Force $TempRepo -ErrorAction SilentlyContinue
    }
}

$SheetCount = (Get-ChildItem $SheetsDir -File | Measure-Object).Count
$SoundCount = (Get-ChildItem $SoundsDir -File | Measure-Object).Count
Write-Host "[assets] Done! sheets=$SheetCount files, sounds=$SoundCount files -> $TargetRoot"

$ErrorActionPreference = "Stop"

$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$Entry = Join-Path $Root "PolaroidTool.py"
$Python = "python"
$Dist = Join-Path $Root "dist"
$Build = Join-Path $Root "build"
New-Item -ItemType Directory -Force -Path $Dist, $Build | Out-Null

$Common = @(
    "--noconfirm", "--clean",
    "--icon", (Join-Path $Root "assets\polaroid_tool.ico"),
    "--version-file", (Join-Path $Root "tools\version_info.txt"),
    "--add-data", "$Root\polaroid_translations.json;.",
    "--add-data", "$Root\settings.json;.",
    "--add-data", "$Root\custom_styles.json;.",
    "--add-data", "$Root\assets;assets",
    "--add-data", "$Root\fonts;fonts",
    "--add-data", "$Root\samples;samples",
    "--add-data", "$Root\print_test;print_test",
    "--collect-all", "pillow_heif",
    "--collect-all", "reportlab"
)

& $Python -m PyInstaller @Common --onefile --runtime-tmpdir=. --windowed --name PolaroidTool `
    --distpath "$Dist\onefile" --workpath "$Build\onefile" `
    --specpath "$Build\onefile" $Entry
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

& $Python -m PyInstaller @Common --onefile --runtime-tmpdir=. --console --name PolaroidToolCLI `
    --distpath "$Dist\cli" --workpath "$Build\cli" `
    --specpath "$Build\cli" $Entry
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

& $Python -m PyInstaller @Common --onedir --windowed --name PolaroidTool `
    --distpath "$Dist\portable" --workpath "$Build\portable" `
    --specpath "$Build\portable" $Entry
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "Built: $Dist\onefile\PolaroidTool.exe"
Write-Host "Built: $Dist\cli\PolaroidToolCLI.exe"
Write-Host "Built: $Dist\portable\PolaroidTool\"

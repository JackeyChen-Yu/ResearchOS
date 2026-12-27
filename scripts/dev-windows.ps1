# Dot-source this file from PowerShell to select the project's local tools.
$repo = Split-Path -Parent $PSScriptRoot
$tools = Join-Path $repo '.frontend-tools'
$version = (Get-Content -LiteralPath (Join-Path $repo '.nvmrc') -Raw).Trim()
$nodeDir = Join-Path $tools "node-v$version-win-x64"
$pythonDir = Join-Path $tools 'python'
$venv = Join-Path $repo '.venv\Scripts'
if (Test-Path -LiteralPath (Join-Path $nodeDir 'node.exe')) {
    $env:PATH = "$nodeDir;$env:PATH"
}
if (Test-Path -LiteralPath $pythonDir) {
    $env:UV_PYTHON_INSTALL_DIR = $pythonDir
}
if (Test-Path -LiteralPath (Join-Path $venv 'python.exe')) {
    $env:PATH = "$venv;$env:PATH"
}
$env:PYTHONUTF8 = '1'
$env:UV_CACHE_DIR = Join-Path $repo '.uv-cache'
$env:npm_config_cache = Join-Path $repo '.npm-cache'
$edge = Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'Microsoft\Edge\Application\msedge.exe'
if (-not $env:RESEARCHOS_E2E_BROWSER -and (Test-Path -LiteralPath $edge)) {
    $env:RESEARCHOS_E2E_BROWSER = $edge
}
if ((node --version) -ne "v$version") {
    Write-Warning "ResearchOS expects Node.js $version. Check .nvmrc and PATH."
}

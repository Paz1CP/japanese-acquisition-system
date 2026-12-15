$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
if (-not (Test-Path '.venv\Scripts\python.exe')) {
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        & uv venv --python 3.12 .venv
    } elseif (Get-Command py -ErrorAction SilentlyContinue) {
        & py -3.12 -m venv .venv
        if ($LASTEXITCODE -ne 0) { & py -3.11 -m venv .venv }
        if ($LASTEXITCODE -ne 0) { & py -3.13 -m venv .venv }
    } else {
        & python -m venv .venv
    }
    if ($LASTEXITCODE -ne 0) { throw 'Se necesita Python 3.12 o uv.' }
}
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$stamp = '.venv\requirements.sha256'
$hash = (Get-FileHash requirements.txt -Algorithm SHA256).Hash
if (-not (Test-Path $stamp) -or (Get-Content $stamp -Raw).Trim() -ne $hash) {
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        & uv pip install --python $python -r requirements.txt
    } else {
        & $python -m pip install -r requirements.txt
    }
    if ($LASTEXITCODE -ne 0) { throw 'Error al instalar dependencias.' }
    Set-Content $stamp $hash
}
$approved = $false
if (Test-Path 'review\approval.json') {
    $approved = (Get-Content 'review\approval.json' -Raw | ConvertFrom-Json).approved -eq $true
}
if ($approved) {
    & $python -m unittest discover -s tests -v
} else {
    # Text-only preparation; no repeated Anki round-trip or audio generation.
    & $python -m unittest discover -s tests -p 'test_bulk.py' -v
}
if ($LASTEXITCODE -ne 0) { throw 'Pruebas fallidas.' }
& $python -m jas
if ($LASTEXITCODE -ne 0) { throw "Build detenido (codigo $LASTEXITCODE)." }

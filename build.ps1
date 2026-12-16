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
# Run regression tests only when the actual code or test fixtures change.
$testStamp = '.venv\tests.sha256'
$hashes = Get-ChildItem jas,tests,templates -Recurse -File |
    Where-Object { $_.Extension -in '.py','.css' } |
    Sort-Object FullName | ForEach-Object { (Get-FileHash $_.FullName -Algorithm SHA256).Hash }
$testHash = ($hashes -join '') + $hash + (Get-FileHash config.toml -Algorithm SHA256).Hash
if (-not (Test-Path $testStamp) -or (Get-Content $testStamp -Raw).Trim() -ne $testHash) {
    & $python -m unittest discover -s tests -v
    if ($LASTEXITCODE -ne 0) { throw 'Pruebas fallidas.' }
    Set-Content $testStamp $testHash
}
& $python -m jas
if ($LASTEXITCODE -ne 0) { throw "Build detenido (codigo $LASTEXITCODE)." }

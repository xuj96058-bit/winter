# One-time bootstrap for the isolated Windows data worker. Does not start Winter services.
[CmdletBinding()]
param([string]$BasePython)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$worker = Join-Path $root 'engine\.venv-market'
$python = Join-Path $worker 'Scripts\python.exe'
$dependencies = Join-Path $root 'engine\requirements-market.lock'
if (-not (Test-Path -LiteralPath $dependencies -PathType Leaf)) {throw 'Market requirements lock is missing.'}
function Test-WinterWorkerPython([string]$Executable) {
    if (-not (Test-Path -LiteralPath $Executable -PathType Leaf)) {throw 'Specify the path to a 64-bit Python 3.12 executable.'}
    & $Executable -I -B -X utf8 -c "import sys, struct; sys.exit(0 if sys.version_info[:2] == (3,12) and struct.calcsize('P')==8 else 2)"
    if ($LASTEXITCODE -ne 0) {throw 'Requires 64-bit Python 3.12.'}
}
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    if (Test-Path -LiteralPath $worker) {throw 'Worker directory already exists. Retained unchanged.'}
    if (-not $BasePython) {$BasePython = Join-Path $root 'engine\.venv-vibe\Scripts\python.exe'}
    Test-WinterWorkerPython $BasePython
    & $BasePython -I -B -X utf8 -m venv $worker
    if ($LASTEXITCODE -ne 0) {throw 'Could not create a separate environment.'}
    & $python -I -B -X utf8 -m pip --isolated --disable-pip-version-check install --only-binary=:all: -r $dependencies
    if ($LASTEXITCODE -ne 0) {throw 'Installation failed. The application environment was not changed.'}
}
Test-WinterWorkerPython $python
$check = @'
from importlib.metadata import version
from pathlib import Path
import sys
mismatches=[]
for line in Path(sys.argv[1]).read_text(encoding="utf-8-sig").splitlines():
    if not line or line.startswith("#"):
        continue
    package, expected=line.strip().split("==")
    if version(package)!=expected:
        mismatches.append(package)
if mismatches:
    sys.exit("Version mismatch: "+", ".join(mismatches))
print("Pinned market packages verified")
'@
& $python -I -B -X utf8 -c $check $dependencies
if ($LASTEXITCODE -ne 0) {throw 'Check the separate market environment. Existing packages retained.'}
& $python -I -B -X utf8 -m pip --isolated --disable-pip-version-check check
if ($LASTEXITCODE -ne 0) {throw 'Dependency verification failed.'}
& $python -I -B -X utf8 (Join-Path $PSScriptRoot 'market_hub_selftest.py')
if ($LASTEXITCODE -ne 0) {throw 'Offline market checks failed.'}
Write-Output 'Winter market worker ready.'

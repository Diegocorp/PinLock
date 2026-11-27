<#
.SYNOPSIS
  Builds dist\MullvadLocker.exe (one file, no console window).

.DESCRIPTION
  Creates .venv if needed, installs the dependencies, runs the tests,
  draws the icon, runs PyInstaller, then runs the new exe's self-test.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\build.ps1
  powershell -ExecutionPolicy Bypass -File .\build.ps1 -SkipTests
#>
param([switch]$SkipTests)

$ErrorActionPreference = 'Stop'

function Invoke-Step([string]$What, [scriptblock]$Run) {
    Write-Host "==> $What" -ForegroundColor Cyan
    # Native tools log to stderr; in Windows PowerShell 5.1 that must not count
    # as an error. Success or failure is judged by the exit code alone.
    $ErrorActionPreference = 'Continue'
    & $Run 2>&1 | ForEach-Object { "$_" }
    if ($LASTEXITCODE) { throw "$What failed (exit code $LASTEXITCODE)." }
}

Push-Location $PSScriptRoot
try {
    $py = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path $py)) {
        Invoke-Step 'Creating .venv (Python 3.11+)' { py -3 -m venv .venv }
    }
    Invoke-Step 'Checking the Python version' {
        & $py -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)"
    }
    Invoke-Step 'Installing dependencies' {
        & $py -m pip install --disable-pip-version-check -q -r requirements-dev.txt
    }
    if (-not $SkipTests) {
        Invoke-Step 'Running tests' { & $py -m pytest -q }
    }

    New-Item -ItemType Directory -Force build | Out-Null
    $ico = Join-Path $PSScriptRoot 'build\MullvadLocker.ico'
    Invoke-Step 'Drawing the icon' {
        & $py -c "import sys; from mullvad_locker.ui import make_icon; make_icon(256).save(sys.argv[1], sizes=[(s, s) for s in (16, 20, 24, 32, 40, 48, 64, 128, 256)])" $ico
    }

    $entry = Join-Path $PSScriptRoot 'MullvadLocker.pyw'
    Invoke-Step 'Running PyInstaller' {
        & $py -m PyInstaller --noconfirm --clean --log-level WARN `
            --onefile --windowed --name MullvadLocker --icon $ico `
            --hidden-import pystray._win32 `
            --exclude-module pytest --exclude-module PyInstaller `
            --exclude-module pystray._gtk --exclude-module pystray._appindicator `
            --exclude-module pystray._xorg --exclude-module pystray._darwin `
            --exclude-module pystray._util.gtk `
            --distpath (Join-Path $PSScriptRoot 'dist') `
            --workpath (Join-Path $PSScriptRoot 'build\pyinstaller') `
            --specpath (Join-Path $PSScriptRoot 'build') `
            $entry
    }

    $exe = Join-Path $PSScriptRoot 'dist\MullvadLocker.exe'
    $report = Join-Path $PSScriptRoot 'build\self-test.txt'
    Remove-Item $report -ErrorAction SilentlyContinue
    Write-Host '==> Self-testing the exe' -ForegroundColor Cyan
    $proc = Start-Process -FilePath $exe -ArgumentList '--self-test', "`"$report`"" -PassThru
    if (-not $proc.WaitForExit(120000)) {
        $proc.Kill()
        throw "Self-test of $exe did not finish within 2 minutes."
    }
    if ($proc.ExitCode -ne 0) {
        if (Test-Path $report) { Get-Content $report | Write-Host }
        throw "Self-test of $exe failed (exit code $($proc.ExitCode))."
    }

    $size = [math]::Round((Get-Item $exe).Length / 1MB, 1)
    Write-Host "Built $exe ($size MB)" -ForegroundColor Green
}
finally {
    Pop-Location
}

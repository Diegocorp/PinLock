<#
.SYNOPSIS
  Builds PinLock: dist\PinLock.exe and the installer dist\PinLock-Setup-<version>.exe.

.DESCRIPTION
  Creates .venv if needed, installs the dependencies, runs the tests, draws
  the icon, runs PyInstaller, self-tests the new exe, then compiles the Inno
  Setup installer. Inno Setup is installed for the current user with winget
  if it is missing.

  The exe is built into build\out first and then copied to dist, so a
  PinLock.exe that is running from dist does not stop the build.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\build.ps1
  powershell -ExecutionPolicy Bypass -File .\build.ps1 -SkipTests -SkipInstaller
#>
param([switch]$SkipTests, [switch]$SkipInstaller)

$ErrorActionPreference = 'Stop'

function Invoke-Step([string]$What, [scriptblock]$Run) {
    Write-Host "==> $What" -ForegroundColor Cyan
    # Native tools log to stderr; in Windows PowerShell 5.1 that must not count
    # as an error. Success or failure is judged by the exit code alone.
    $ErrorActionPreference = 'Continue'
    $global:LASTEXITCODE = 0  # a command that never starts must not inherit an old 0
    & $Run 2>&1 | ForEach-Object {
        if ($_ -is [System.Management.Automation.ErrorRecord] -and
                $_.Exception -is [System.Management.Automation.CommandNotFoundException]) {
            throw "$What failed: $($_.Exception.Message)"
        }
        "$_"
    }
    if ($LASTEXITCODE) { throw "$What failed (exit code $LASTEXITCODE)." }
}

function Find-Iscc {
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe'),
        (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'),
        (Join-Path $env:ProgramFiles 'Inno Setup 6\ISCC.exe')
    )
    # Wherever its installer put it (it may have been installed to a custom folder).
    $keys = @('HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Inno Setup 6_is1',
              'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Inno Setup 6_is1',
              'HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\Inno Setup 6_is1')
    foreach ($k in $keys) {
        $loc = (Get-ItemProperty $k -ErrorAction SilentlyContinue).InstallLocation
        if ($loc) { $candidates += (Join-Path $loc 'ISCC.exe') }
    }
    foreach ($c in $candidates) { if ($c -and (Test-Path $c)) { return $c } }
    $cmd = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    return $null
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
    $version = (& $py -c "import pinlock; print(pinlock.__version__)").Trim()

    New-Item -ItemType Directory -Force build, dist | Out-Null
    $ico = Join-Path $PSScriptRoot 'build\PinLock.ico'
    Invoke-Step 'Drawing the icon' {
        & $py -c "import sys; from pinlock.ui import make_icon; make_icon(256).save(sys.argv[1], sizes=[(s, s) for s in (16, 20, 24, 32, 40, 48, 64, 128, 256)])" $ico
    }

    $entry = Join-Path $PSScriptRoot 'PinLock.pyw'
    $out = Join-Path $PSScriptRoot 'build\out'
    Invoke-Step "Running PyInstaller (PinLock $version)" {
        & $py -m PyInstaller --noconfirm --clean --log-level WARN `
            --onefile --windowed --name PinLock --icon $ico `
            --hidden-import pystray._win32 `
            --exclude-module pytest --exclude-module PyInstaller `
            --exclude-module pystray._gtk --exclude-module pystray._appindicator `
            --exclude-module pystray._xorg --exclude-module pystray._darwin `
            --exclude-module pystray._util.gtk `
            --distpath $out `
            --workpath (Join-Path $PSScriptRoot 'build\pyinstaller') `
            --specpath (Join-Path $PSScriptRoot 'build') `
            $entry
    }

    $built = Join-Path $out 'PinLock.exe'
    $report = Join-Path $PSScriptRoot 'build\self-test.txt'
    Remove-Item $report -ErrorAction SilentlyContinue
    Write-Host '==> Self-testing the exe' -ForegroundColor Cyan
    $proc = Start-Process -FilePath $built -ArgumentList '--self-test', "`"$report`"" -PassThru
    if (-not $proc.WaitForExit(120000)) {
        $proc.Kill()
        throw "Self-test of $built did not finish within 2 minutes."
    }
    if ($proc.ExitCode -ne 0) {
        if (Test-Path $report) { Get-Content $report | Write-Host }
        throw "Self-test of $built failed (exit code $($proc.ExitCode))."
    }

    $exe = Join-Path $PSScriptRoot 'dist\PinLock.exe'
    try {
        Copy-Item $built $exe -Force
        $size = [math]::Round((Get-Item $exe).Length / 1MB, 1)
        Write-Host "Built $exe ($size MB)" -ForegroundColor Green
    }
    catch {
        Write-Host "dist\PinLock.exe is in use (PinLock is running from it), so it was not replaced." -ForegroundColor Yellow
    }

    if (-not $SkipInstaller) {
        $iscc = Find-Iscc
        if (-not $iscc) {
            if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
                throw 'Inno Setup is needed for the installer, and winget is not available to install it. Install Inno Setup 6 (https://jrsoftware.org/isdl.php) or run with -SkipInstaller.'
            }
            Invoke-Step 'Installing Inno Setup for this user (winget)' {
                winget install --id JRSoftware.InnoSetup -e --scope user --silent `
                    --accept-package-agreements --accept-source-agreements --disable-interactivity
            }
            $iscc = Find-Iscc
            if (-not $iscc) { throw 'Inno Setup was installed but ISCC.exe was not found.' }
        }
        Invoke-Step "Building the installer" {
            & $iscc /Q "/DAppVersion=$version" (Join-Path $PSScriptRoot 'installer\PinLock.iss')
        }
        $setup = Join-Path $PSScriptRoot "dist\PinLock-Setup-$version.exe"
        $size = [math]::Round((Get-Item $setup).Length / 1MB, 1)
        Write-Host "Built $setup ($size MB)" -ForegroundColor Green
    }
}
finally {
    Pop-Location
}

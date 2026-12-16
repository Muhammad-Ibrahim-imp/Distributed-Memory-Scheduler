param(
    [string]$Python = "python",
    [string]$Iscc = "ISCC.exe",
    [string]$OutputDirectory = "dist"
)

$ErrorActionPreference = "Stop"
Push-Location (Join-Path $PSScriptRoot "..")
try {
    $outputPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputDirectory)
    $appPath = Join-Path $outputPath "MARS"
    $executable = Join-Path $appPath "MARS.exe"
    if (Get-Process -Name MARS -ErrorAction SilentlyContinue | Where-Object Path -eq $executable) {
        throw "MARS is running from this output directory. Use -OutputDirectory to build elsewhere."
    }
    & $Python -c "import win32api, win32job, cryptography, yaml, cv2, numpy, psutil, google.protobuf"
    if ($LASTEXITCODE -ne 0) {
        throw "Install the Windows runtime dependencies listed in packaging/README.md before building."
    }
    & $Python -m PyInstaller --clean --noconfirm --onedir --console --name MARS --distpath $outputPath --icon packaging/dsm-matrix.ico --paths . --add-data "configs/security.yaml;configs" --add-data "configs/scheduler.json;configs" scripts/windows_matrix_app.py
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed." }
    $startup = "1", "q", "3" | & $executable
    if ($LASTEXITCODE -ne 0 -or ($startup -join " ") -notmatch "Coordinator setup cancelled") {
        throw "The packaged MARS executable failed its startup check."
    }
    & $Iscc "/DAppBuildDir=$appPath" "/O$outputPath" packaging/windows.iss
    if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed." }
} finally {
    Pop-Location
}

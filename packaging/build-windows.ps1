param(
    [string]$Python = "python",
    [string]$Iscc = "ISCC.exe"
)

$ErrorActionPreference = "Stop"
Push-Location (Join-Path $PSScriptRoot "..")
try {
    & $Python -m PyInstaller --clean --noconfirm --onedir --console --name MARS --icon packaging/dsm-matrix.ico --paths . --add-data "configs/security.yaml;configs" --add-data "configs/scheduler.json;configs" scripts/windows_matrix_app.py
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed." }
    $startup = "3" | & ./dist/MARS/MARS.exe
    if ($LASTEXITCODE -ne 0 -or ($startup -join " ") -notmatch "1\. Coordinator") {
        throw "The packaged MARS executable failed its startup check."
    }
    & $Iscc packaging/windows.iss
    if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed." }
} finally {
    Pop-Location
}


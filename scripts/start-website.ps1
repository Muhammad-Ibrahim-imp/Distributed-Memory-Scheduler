param([switch]$ConfigureRedirect)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$root = Join-Path $PSScriptRoot '..\sites\placeholder\dist'
$localUrl = 'http://127.0.0.1:8766/'
$tokenPath = Join-Path $env:LOCALAPPDATA 'MARS\runs-on-token.xml'
if (!(Test-Path -LiteralPath $tokenPath)) {
    $legacyToken = Join-Path $env:LOCALAPPDATA 'RAMZ\runs-on-token.xml' # Reuse the credential for the existing hostname.
    if (Test-Path -LiteralPath $legacyToken) { $tokenPath = $legacyToken }
}

function Read-RedirectToken {
    Write-Host 'Create a token with "also edit DNS" enabled at https://runs-on.dev/manage.'
    $token = Read-Host 'Paste the token here, or press Enter to skip' -AsSecureString
    if ($token.Length) {
        New-Item -ItemType Directory -Path (Split-Path -Parent $tokenPath) -Force | Out-Null
        $token | Export-Clixml -LiteralPath $tokenPath
        Write-Host 'Token saved for this Windows user.'
    }
    return $token
}

if ($ConfigureRedirect -or !(Test-Path -LiteralPath $tokenPath)) {
    $token = Read-RedirectToken
    if ($ConfigureRedirect) { return }
} else {
    $token = Import-Clixml -LiteralPath $tokenPath
}

$python = (Get-Command python.exe -ErrorAction Stop).Source
Get-Command ssh.exe -ErrorAction Stop | Out-Null
$homePage = Join-Path $root 'index.html'
$installer = Join-Path $root 'installer\MARS-Setup.exe'
if (!(Test-Path -LiteralPath $homePage) -or !(Test-Path -LiteralPath $installer)) {
    throw 'The website or its installer is missing.'
}

function Get-LocalWebsite {
    try {
        Invoke-WebRequest -Uri $localUrl -UseBasicParsing -TimeoutSec 2
    } catch {}
}

$mutex = [Threading.Mutex]::new($false, 'Local\MarsWebsiteTunnel')
$ownsMutex = $false
$server = $null
try {
    try { $ownsMutex = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $ownsMutex = $true }
    if (!$ownsMutex) { throw 'The MARS website launcher is already running.' }

    $page = Get-LocalWebsite
    if (!$page) {
        $server = Start-Process -FilePath $python -ArgumentList '-m http.server 8766 --bind 127.0.0.1' -WorkingDirectory $root -WindowStyle Hidden -PassThru
        for ($attempt = 0; $attempt -lt 8 -and !$page -and !$server.HasExited; $attempt++) {
            $page = Get-LocalWebsite
            if (!$page) { Start-Sleep -Milliseconds 300 }
        }
    }
    if (!$page -or [Text.Encoding]::UTF8.GetString($page.RawContentStream.ToArray()) -cne [IO.File]::ReadAllText($homePage)) {
        throw 'The MARS website did not respond on port 8766. Check whether another app is using it.'
    }

    Write-Host "Local website: $localUrl"
    Write-Host 'Keep this window open to keep the website and automatic redirect running.'
    $secret = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($token)
    try {
        [Runtime.InteropServices.Marshal]::PtrToStringBSTR($secret) |
            & $python (Join-Path $PSScriptRoot 'website_tunnel.py') $homePage
        if ($LASTEXITCODE) { throw 'The MARS tunnel stopped unexpectedly.' }
    } finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($secret)
    }
} finally {
    if ($server -and !$server.HasExited) { Stop-Process -InputObject $server }
    if ($ownsMutex) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}

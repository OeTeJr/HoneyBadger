<#
.SYNOPSIS
Signs HoneyBadger Windows agent & tray binaries with Authenticode.

.DESCRIPTION
Uses an existing PFX/Thumbprint certificate if provided, or creates/reuses a local
self-signed Code Signing certificate ("CN=HoneyBadger Code Signing") in Cert:\CurrentUser\My
and exports the public .cer file for internal WDAC/AppLocker trust deployment.
#>
param(
    [string]$PfxPath = "",
    [string]$PfxPassword = "",
    [string]$Thumbprint = "",
    [string]$TimestampServer = "http://timestamp.digicert.com"
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$ReleasesDir = Join-Path $RepoRoot "backend\releases"
$Targets = @(
    (Join-Path $ReleasesDir "honeybadger-agent-windows.exe"),
    (Join-Path $ReleasesDir "honeybadger-tray.exe")
)

$cert = $null
if ($PfxPath -and (Test-Path $PfxPath)) {
    Write-Host "[+] Lade Zertifikat aus PFX: $PfxPath" -ForegroundColor Cyan
    if ($PfxPassword) {
        $secPwd = ConvertTo-SecureString -String $PfxPassword -AsPlainText -Force
        $cert = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2($PfxPath, $secPwd)
    } else {
        $cert = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2($PfxPath)
    }
} elseif ($Thumbprint) {
    $cert = Get-ChildItem -Path Cert:\CurrentUser\My, Cert:\LocalMachine\My -CodeSigningCert | Where-Object { $_.Thumbprint -eq $Thumbprint } | Select-Object -First 1
    if (-not $cert) {
        throw "Kein Code-Signing-Zertifikat mit Thumbprint '$Thumbprint' gefunden."
    }
} else {
    $cert = Get-ChildItem -Path Cert:\CurrentUser\My -CodeSigningCert | Where-Object { $_.Subject -eq "CN=HoneyBadger Code Signing" -and $_.NotAfter -gt (Get-Date).AddDays(7) } | Select-Object -First 1
    if (-not $cert) {
        Write-Host "[+] Erstelle lokales Self-Signed Code-Signing-Zertifikat..." -ForegroundColor Yellow
        $cert = New-SelfSignedCertificate `
            -Subject "CN=HoneyBadger Code Signing" `
            -Type CodeSigningCert `
            -CertStoreLocation "Cert:\CurrentUser\My" `
            -NotAfter (Get-Date).AddYears(3)
    }
    $cerOut = Join-Path $ReleasesDir "honeybadger-codesign.cer"
    Export-Certificate -Cert $cert -FilePath $cerOut -Force | Out-Null
    Write-Host "[+] Oeffentliches Zertifikat exportiert nach: $cerOut" -ForegroundColor Green
}

foreach ($exe in $Targets) {
    if (-not (Test-Path $exe)) {
        Write-Warning "Datei nicht gefunden, ueberspringe: $exe"
        continue
    }
    Write-Host "[+] Signiere $exe ..." -ForegroundColor Cyan
    $sig = $null
    try {
        $sig = Set-AuthenticodeSignature -FilePath $exe -Certificate $cert -HashAlgorithm SHA256 -TimestampServer $TimestampServer
    } catch {
        Write-Warning "Timestamp-Server nicht erreichbar, signiere ohne Timestamp..."
        $sig = Set-AuthenticodeSignature -FilePath $exe -Certificate $cert -HashAlgorithm SHA256
    }
    Write-Host "    Status: $($sig.Status) ($($sig.StatusMessage))" -ForegroundColor Green
}

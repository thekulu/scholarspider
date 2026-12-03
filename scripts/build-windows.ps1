# Build the project launcher with its own Python runtime. Use Python 3.13 x64.
param(
    [string]$SigningThumbprint,
    [switch]$RequireSignature
)

$ErrorActionPreference = 'Stop'
$env:PYTHONIOENCODING = 'utf-8'
if ($RequireSignature -and -not $SigningThumbprint) {
    throw 'A code-signing certificate thumbprint is required for this build.'
}
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$version = '3.13.14'
$stage = Join-Path $repo ('build\windows-' + [guid]::NewGuid().ToString('N'))
$runtime = Join-Path $stage 'runtime'
$sitePackages = Join-Path $runtime 'Lib\site-packages'

New-Item -ItemType Directory -Path $sitePackages -Force | Out-Null
try {
    $embed = Join-Path $stage 'python-embed.zip'
    Invoke-WebRequest -UseBasicParsing -Uri "https://www.python.org/ftp/python/$version/python-$version-embed-amd64.zip" -OutFile $embed
    Expand-Archive -LiteralPath $embed -DestinationPath $runtime
    # The executable extracts the runtime into out/runtime/<build-id>.
    @('python313.zip', '.', '..\..\..', 'Lib\site-packages') |
        Set-Content -LiteralPath (Join-Path $runtime 'python313._pth') -Encoding ASCII

    & py -3.13 -m pip install --disable-pip-version-check --only-binary=:all: --platform win_amd64 --no-deps --no-compile --target $sitePackages -r (Join-Path $repo 'launcher/windows/requirements.lock')
    if ($LASTEXITCODE) { throw "pip failed ($LASTEXITCODE)" }

    $env:SCHOLARSPIDER_RUNTIME_LOCK = Join-Path $repo 'launcher/windows/requirements.lock'
    try {
        & (Join-Path $runtime 'python.exe') -B -c @"
import os
from importlib.metadata import version
from pathlib import Path
for line in Path(os.environ['SCHOLARSPIDER_RUNTIME_LOCK']).read_text().splitlines():
    if line and not line.startswith('#'):
        name, expected = line.split('==')
        actual = version(name)
        if actual != expected:
            raise RuntimeError(f'{name}: expected {expected}, installed {actual}')
import cv2, numpy, pypdf, requests, selenium
"@
    } finally {
        Remove-Item Env:SCHOLARSPIDER_RUNTIME_LOCK
    }
    if ($LASTEXITCODE) { throw "Python runtime import check failed ($LASTEXITCODE)" }

    $sdkVersion = '1.0.3719.77'
    $sdkZip = Join-Path $stage 'webview2.zip'
    $sdk = Join-Path $stage 'webview2-sdk'
    $webview = Join-Path $runtime 'webview2'
    $sdkUrl = "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/$sdkVersion/microsoft.web.webview2.$sdkVersion.nupkg"
    Invoke-WebRequest -UseBasicParsing -Uri $sdkUrl -OutFile $sdkZip
    Expand-Archive -LiteralPath $sdkZip -DestinationPath $sdk
    New-Item -ItemType Directory -Path $webview | Out-Null
    $core = Join-Path $webview 'Microsoft.Web.WebView2.Core.dll'
    $winforms = Join-Path $webview 'Microsoft.Web.WebView2.WinForms.dll'
    Copy-Item -LiteralPath (Join-Path $sdk 'lib\net462\Microsoft.Web.WebView2.Core.dll') -Destination $core
    Copy-Item -LiteralPath (Join-Path $sdk 'lib\net462\Microsoft.Web.WebView2.WinForms.dll') -Destination $winforms
    Copy-Item -LiteralPath (Join-Path $sdk 'runtimes\win-x64\native\WebView2Loader.dll') -Destination $webview

    $payload = Join-Path $stage 'python-runtime.zip'
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::CreateFromDirectory($runtime, $payload, [IO.Compression.CompressionLevel]::Optimal, $false)
    $exe = Join-Path $stage 'ScholarSpider.exe'
    $compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
    $icon = Join-Path $repo 'web\static\scholarspider.ico'
    $manifest = Join-Path $repo 'launcher\windows\ScholarSpider.manifest'
    $source = Join-Path $repo 'launcher\windows\ScholarSpiderLauncher.cs'
    $window = Join-Path $repo 'launcher\windows\ScholarSpiderWindow.cs'
    & $compiler '/nologo' '/codepage:65001' '/target:winexe' '/platform:x64' '/optimize+' `
        '/reference:System.Windows.Forms.dll' '/reference:System.Drawing.dll' `
        '/reference:System.IO.Compression.dll' "/reference:$core" "/reference:$winforms" `
        '/reference:System.IO.Compression.FileSystem.dll' "/resource:$payload,ScholarSpider.Python" `
        "/win32manifest:$manifest" "/win32icon:$icon" "/out:$exe" $source $window
    if ($LASTEXITCODE) { throw "Launcher compilation failed ($LASTEXITCODE)" }

    if ($SigningThumbprint) {
        $certificate = Get-ChildItem Cert:\CurrentUser\My,Cert:\LocalMachine\My -CodeSigningCert |
            Where-Object { $_.Thumbprint -eq $SigningThumbprint -and $_.HasPrivateKey } |
            Select-Object -First 1
        if (-not $certificate) { throw 'Code-signing certificate with private key was not found.' }
        $signature = Set-AuthenticodeSignature -LiteralPath $exe -Certificate $certificate `
            -HashAlgorithm SHA256 -TimestampServer 'http://timestamp.digicert.com'
        if ($signature.Status -ne 'Valid' -or -not $signature.TimeStamperCertificate) {
            throw "Launcher signature or timestamp verification failed: $($signature.StatusMessage)"
        }
    }

    Copy-Item -LiteralPath $exe -Destination $repo -Force
    Write-Output (Join-Path $repo 'ScholarSpider.exe')
} finally {
    $resolvedStage = (Resolve-Path -LiteralPath $stage).Path
    $buildRoot = (Resolve-Path -LiteralPath (Join-Path $repo 'build')).Path.TrimEnd('\') + '\'
    if ($resolvedStage.StartsWith($buildRoot, [StringComparison]::OrdinalIgnoreCase)) {
        Remove-Item -LiteralPath $resolvedStage -Recurse -Force
    }
}

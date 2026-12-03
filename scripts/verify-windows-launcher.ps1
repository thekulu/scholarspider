# Run from a fresh checkout on Windows.
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$runs = Join-Path $repo 'out\web-runs'
$runtime = Join-Path $repo 'out\runtime'
if (Test-Path -LiteralPath $runtime) { throw 'Use a checkout without an extracted runtime.' }

function Find-LocalService {
    foreach ($port in 8765..8784) {
        $candidate = "http://127.0.0.1:$port"
        try {
            $state = Invoke-RestMethod "$candidate/api/state" -TimeoutSec 1
            if ($state.runs_dir -eq $runs) { return $candidate }
        } catch {
            continue
        }
    }
}

$url = $null
$launcher = $null
$oldPath = $env:Path
try {
    $env:Path = "$env:WINDIR\System32;$env:WINDIR"
    $launcher = Start-Process -FilePath (Join-Path $repo 'ScholarSpider.exe') -WorkingDirectory $env:TEMP -WindowStyle Hidden -PassThru
    $deadline = (Get-Date).AddSeconds(45)
    do {
        $url = Find-LocalService
        if ($url) { break }
        $launcher.Refresh()
        if ($launcher.HasExited -and $launcher.ExitCode -ne 0) {
            throw "Launcher exited with code $($launcher.ExitCode)."
        }
        Start-Sleep -Milliseconds 250
    } while ((Get-Date) -lt $deadline)
    if (-not $url) { throw 'Launcher did not start a local service.' }

    $state = Invoke-RestMethod "$url/api/state" -TimeoutSec 3
    $homePage = Invoke-WebRequest "$url/" -UseBasicParsing -TimeoutSec 3
    if (-not $state.web_protocol -or -not $state.close_with_page -or $homePage.StatusCode -ne 200 -or
        $homePage.Content -notmatch 'ScholarSpider') {
        throw 'The launcher did not serve the expected application.'
    }
    $embedded = Get-ChildItem -LiteralPath $runtime -Recurse -Filter python.exe |
        Select-Object -First 1
    if (-not $embedded) { throw 'The bundled Python runtime was not extracted.' }

    $env:PYTHONIOENCODING = 'utf-8'
    & $embedded.FullName -B -c 'import cv2, numpy, requests, selenium, pypdf'
    if ($LASTEXITCODE) { throw 'The bundled Python dependencies could not be imported.' }
    Write-Output "Launcher, bundled dependencies, and Web protocol $($state.web_protocol) verified."
} finally {
    $env:Path = $oldPath
    try {
        if ($url) {
            Invoke-RestMethod "$url/api/shutdown" -Method Post -ContentType 'application/json' -Body '{}' -TimeoutSec 4 |
                Out-Null
        }
    } finally {
        if ($launcher -and -not $launcher.WaitForExit(1500)) {
            Stop-Process -InputObject $launcher -ErrorAction SilentlyContinue
        }
    }
}

& $embedded.FullName -B (Join-Path $PSScriptRoot 'verify-windows-window.py')
if ($LASTEXITCODE) { throw 'Native Windows window verification failed.' }

# Build a per-user Windows installer from the checked-out Git commit.
param([string]$Compiler = 'ISCC.exe')

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$iscc = (Get-Command $Compiler -CommandType Application).Source
$versionSource = git -C $repo show 'HEAD:spider/__init__.py'
if ($LASTEXITCODE) { throw 'Unable to read the project version.' }
$version = [regex]::Match(($versionSource -join "`n"), '(?m)^__version__ = "([0-9.]+)"$').Groups[1].Value
if (-not $version) { throw 'Unable to read the project version.' }

$output = Join-Path $repo 'dist'
New-Item -ItemType Directory -Force -Path $output | Out-Null
$work = Join-Path $output ('installer-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $work | Out-Null
try {
    $archive = Join-Path $work 'payload.zip'
    $payload = Join-Path $work 'payload'
    git -C $repo archive --format=zip -o $archive HEAD -- ScholarSpider.exe LICENSE README.md pyproject.toml spider web launcher/windows/WebView2-LICENSE.txt launcher/windows/WebView2-NOTICE.txt
    if ($LASTEXITCODE) { throw 'Unable to package the Windows application.' }
    Expand-Archive -LiteralPath $archive -DestinationPath $payload
    $definition = Join-Path $repo 'launcher/windows/ScholarSpider.iss'
    & $iscc "/O$output" "/DPayload=$payload" "/DProjectVersion=$version" $definition
    if ($LASTEXITCODE) { throw 'Inno Setup could not build the Windows installer.' }
    Write-Output (Join-Path $output 'ScholarSpider-Setup.exe')
} finally {
    $resolved = (Resolve-Path -LiteralPath $work).Path
    $outputRoot = (Resolve-Path -LiteralPath $output).Path.TrimEnd('\') + '\'
    if ($resolved.StartsWith($outputRoot, [StringComparison]::OrdinalIgnoreCase)) {
        Remove-Item -LiteralPath $resolved -Recurse -Force
    }
}

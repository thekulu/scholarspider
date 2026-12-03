<#
.SYNOPSIS
    跑完整测试套件，可选把需要真浏览器的用例一起跑。

.DESCRIPTION
    套件里有一部分用例必须真的开一个 Edge：登录门、反爬页面分类、站点夹具
    的已登录/未登录两条路。它们默认被跳过（每次都要起浏览器，慢），于是
    很容易长期没人跑。这个脚本把「全套」和「含浏览器」做成一条命令。

    -WithBrowser 会把 SPIDER_BROWSER_TESTS=1 交给 pytest；这两个数字加起来
    才是真正的通过数。

.PARAMETER WithBrowser
    连需要浏览器的用例一起跑（约 30 秒额外）。

.PARAMETER Quiet
    只显示最后几行。

.PARAMETER Coverage
    附带覆盖率报告（需要 pytest-cov：pip install -r requirements-dev.txt）。

.EXAMPLE
    pwsh -File scripts/run-tests.ps1
    pwsh -File scripts/run-tests.ps1 -WithBrowser
    pwsh -File scripts/run-tests.ps1 -Coverage
#>
[CmdletBinding()]
param(
    [switch]$WithBrowser,
    [switch]$Quiet,
    [switch]$Coverage
)

$ErrorActionPreference = 'Continue'
$env:PYTHONIOENCODING = 'utf-8'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$py = 'py'

if ($WithBrowser) {
    $env:SPIDER_BROWSER_TESTS = '1'
    Write-Host '模式：含浏览器用例（SPIDER_BROWSER_TESTS=1）'
} else {
    Remove-Item Env:\SPIDER_BROWSER_TESTS -ErrorAction SilentlyContinue
    Write-Host '模式：默认（跳过浏览器用例，加 -WithBrowser 可一起跑）'
}

Push-Location $root
try {
    $pytestArgs = @('-3', '-m', 'pytest', 'tests', '-q')
    if ($Coverage) {
        # Coverage shows what is NOT tested, which matters more here than the
        # headline number: the interesting gaps are the branches a fake driver
        # cannot reach.
        #
        # Name the modules instead of `--cov=.`: the latter also measures
        # probes/, tests/ and web/static, so the TOTAL
        # moves when you add a diagnostic script and says nothing about the
        # code that ships.
        $pytestArgs += @(
            '--cov=academic_spider', '--cov=spider', '--cov=spider_index', '--cov=web.server',
            '--cov-report=term-missing:skip-covered'
        )
    }
    if ($Quiet) {
        & $py @pytestArgs 2>&1 | Select-Object -Last 14
    } else {
        & $py @pytestArgs
    }
    $code = $LASTEXITCODE
} finally {
    Pop-Location
}

Write-Host ''
if ($code -eq 0) {
    Write-Host '测试通过。'
} else {
    Write-Host "测试失败（退出码 $code）。"
}
exit $code

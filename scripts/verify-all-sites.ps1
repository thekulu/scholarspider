<#
.SYNOPSIS
    逐个站点实测：这个站点自己能不能下到全文，下不到时兜底能不能救回来。

.DESCRIPTION
    对 SITES 里的每个站点单独跑一次（串行，共用 Edge profile），每次都开着
    默认的兜底链：

      * 站点自己下到了        -> 日志出现「PDF 已保存」/「下载完成」
      * 站点没下到、兜底救回了 -> 日志出现「[回退]」或「[开放获取]」且最终成功
      * 两条都没有            -> 论文进 unfinished.jsonl

    关键词按站点语言给：中文库用中文词，外文库用英文词。`--no-fallback` /
    `--no-oa-fallback` 都不加，因为要测的正是「最终有没有拿到」。

.PARAMETER Limit
    每个站点要下载几篇。默认 1，够看出这个站点通不通。

.PARAMETER Only
    逗号分隔，只跑这些公开来源。

.PARAMETER Root
    输出根目录，默认 archive\runs\site_matrix。

.PARAMETER Profile
    可选的 Edge 配置目录，传给 --profile DIR。

.EXAMPLE
    pwsh -File scripts/verify-all-sites.ps1
    pwsh -File scripts/verify-all-sites.ps1 -Limit 2
    pwsh -File scripts/verify-all-sites.ps1 -Only cnki,google-scholar
#>
[CmdletBinding()]
param(
    [int]$Limit = 1,
    [string]$Only = '',
    # Runs land under archive/ so a sweep never scatters directories over the
    # top level; the .ps1 is meant to be run repeatedly.
    [string]$Root = 'archive\runs\site_matrix',
    [string]$Profile = ''
)

$ErrorActionPreference = 'Continue'
$env:PYTHONIOENCODING = 'utf-8'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$spider = Join-Path (Split-Path $PSScriptRoot) 'academic_spider.py'
if (-not (Test-Path $spider)) { throw "找不到 $spider" }

# Start with API sources, then check browser sources.
$sites = @(
    [pscustomobject]@{ Name = 'arxiv';           Keyword = 'deep learning'; Headed = $false }
    [pscustomobject]@{ Name = 'pubmed';          Keyword = 'deep learning'; Headed = $false }
    [pscustomobject]@{ Name = 'google-scholar';  Keyword = 'deep learning'; Headed = $false }
    [pscustomobject]@{ Name = 'semantic-scholar';Keyword = 'deep learning'; Headed = $false }
    [pscustomobject]@{ Name = 'cnki';            Keyword = '人工智能';      Headed = $false }
    [pscustomobject]@{ Name = 'cqvip';           Keyword = '人工智能';      Headed = $false }
    [pscustomobject]@{ Name = 'researchgate';    Keyword = 'deep learning'; Headed = $true  }
    [pscustomobject]@{ Name = 'wanfang';         Keyword = '人工智能';      Headed = $true  }
)

if ($Only) {
    $wanted = $Only.Split(',') | ForEach-Object { $_.Trim() } | Where-Object { $_ }
    $sites = $sites | Where-Object { $_.Name -in $wanted }
}

$rows = @()
foreach ($site in $sites) {
    $outDir = Join-Path $Root $site.Name
    $logFile = Join-Path $Root "$($site.Name).log"
    if (Test-Path $outDir) { Remove-Item $outDir -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $outDir | Out-Null
    New-Item -ItemType Directory -Force -Path $Root | Out-Null

    $argv = @(
        $spider, '--keyword', $site.Keyword, '--sites', $site.Name,
        '--limit', $Limit, '--workers', '1',
        '--output', $outDir, '--metadata-file', 'rows.jsonl'
    )
    if ($site.Headed) { $argv += '--headed' }
    if ($Profile) { $argv += @('--profile', $Profile) }

    Write-Host ''
    Write-Host ("=" * 72)
    Write-Host "站点 $($site.Name)  关键词「$($site.Keyword)」  下载 $Limit 篇"
    Write-Host ("=" * 72)

    $started = Get-Date
    & py -3 @argv 2>&1 | Tee-Object -FilePath $logFile | ForEach-Object { Write-Host $_ }
    $elapsed = [int]((Get-Date) - $started).TotalSeconds

    $log = if (Test-Path $logFile) { Get-Content $logFile -Raw -Encoding UTF8 } else { '' }
    $pdfs = @(Get-ChildItem $outDir -Filter *.pdf -File -ErrorAction SilentlyContinue)
    $partials = @(Get-ChildItem $outDir -Include *.crdownload, *.crd -File -Recurse -ErrorAction SilentlyContinue)
    $unfinishedFile = Join-Path $outDir 'unfinished.jsonl'
    $unfinished = if (Test-Path $unfinishedFile) {
        @(Get-Content $unfinishedFile -Encoding UTF8 | Where-Object { $_.Trim() })
    } else { @() }

    # Which leg did the work? The fallback sites say "[回退]", open access says
    # "[开放获取]"; a paper that needed neither needs no such line.
    $fellBack = ([regex]::Matches($log, '\[回退\]')).Count
    $viaOa = ([regex]::Matches($log, '\[开放获取\]')).Count
    $apiMiss = ([regex]::Matches($log, 'API 未返回结果')).Count
    $walled = ([regex]::Matches($log, '付费|机构账号|登录|login|Access restricted')).Count

    $rows += [pscustomobject]@{
        Site       = $site.Name
        PDF        = $pdfs.Count
        Bytes      = ($pdfs | Measure-Object -Property Length -Sum).Sum
        Unfinished = $unfinished.Count
        Partial    = $partials.Count
        Fallback   = $fellBack
        OpenAccess = $viaOa
        Seconds    = $elapsed
    }
}

Write-Host ''
Write-Host '================ 站点矩阵 ================'
$rows | Format-Table -AutoSize

$bad = @($rows | Where-Object { $_.PDF -eq 0 })
if ($bad.Count) {
    Write-Host "一个 PDF 都没拿到的站点：$($bad.Site -join '、')"
    Write-Host '逐个看 tmp_site_matrix\<站点>.log，判断是站点约束还是爬虫缺陷。'
} else {
    Write-Host '每个站点至少拿到一个 PDF。'
}
if (@($rows | Where-Object { $_.Partial -gt 0 }).Count) {
    Write-Host '有站点留下 .crdownload 残骸，说明下载等待还没等到落盘就让步了。'
}

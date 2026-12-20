# KIND IR fetcher -- runs on the owner's Windows PC (higgack/Thesis src/ir/).
#
# Why a PC: kind.krx.co.kr answers 403 to cloud IPs (VM, GCP Seoul, the
# agent session) but 200 to the home connection (2026-12-20).
#
# What it does, every run (Task Scheduler: daily 17:30 + at logon):
#   1. POST the IR materials list (same request as the site's search button)
#   2. every row has a direct PDF link /external/dst/irReference/<irSeq>/<file>
#   3. new ones are downloaded and POSTed to the dashboard /<token>/ir/upload
#   4. the bot learns them at 18:00 KST (note category IR + RAG)
#   5. the list rows themselves (company id + date, no PDF) go to
#      /<token>/ir/list for Alpha campaign 8 (price path after an IR);
#      once, the list is also walked back month by month to 2018-01
#      (backfill_month.txt = next month to fetch, backfill_done.txt = done)
# The very first run only records what is already listed (no download), so
# collection starts with items that appear AFTER setup.
#
# Kept ASCII-only on purpose: Windows PowerShell 5.1 reads a BOM-less file
# as the ANSI code page, so any non-ASCII literal here would be garbled.
# State lives in %LOCALAPPDATA%\kind_ir\ (seen.txt, fails.txt, log.txt).

param([switch]$Baseline)

$ErrorActionPreference = "Stop"
$Dir = Join-Path $env:LOCALAPPDATA "kind_ir"
New-Item -ItemType Directory -Force -Path $Dir | Out-Null
$LogFile = Join-Path $Dir "log.txt"
$SeenFile = Join-Path $Dir "seen.txt"
$FailFile = Join-Path $Dir "fails.txt"
$Site = "https://kind.krx.co.kr"
$Referer = "$Site/corpgeneral/irschedule.do?method=searchIRScheduleMain&gubun=iRMaterials"
$MaxFails = 5
$BackfillFloor = "2018-01"
$BackfillMonthsPerRun = 36
$MonthFile = Join-Path $Dir "backfill_month.txt"
$DoneFile = Join-Path $Dir "backfill_done.txt"

function Log([string]$m) {
    $line = "{0} {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $m
    Add-Content -Path $LogFile -Value $line -Encoding UTF8
    Write-Output $line
}

function Decode([byte[]]$bytes) {
    # The list comes back in EUC-KR (cp949); fall back to it whenever a
    # strict UTF-8 decode fails.
    try {
        $u = New-Object System.Text.UTF8Encoding($false, $true)
        return $u.GetString($bytes)
    } catch {
        return [System.Text.Encoding]::GetEncoding(949).GetString($bytes)
    }
}

function Enc([string]$s) { return [uri]::EscapeDataString($s) }

function Is-Pdf([string]$path) {
    if (-not (Test-Path $path)) { return $false }
    if ((Get-Item $path).Length -lt 100) { return $false }
    $fs = [System.IO.File]::OpenRead($path)
    try {
        $b = New-Object byte[] 4
        [void]$fs.Read($b, 0, 4)
    } finally { $fs.Close() }
    return ([System.Text.Encoding]::ASCII.GetString($b) -eq "%PDF")
}

function Pct-Cp949([string]$s) {
    $out = New-Object System.Text.StringBuilder
    foreach ($b in [System.Text.Encoding]::GetEncoding(949).GetBytes($s)) {
        if (($b -ge 0x30 -and $b -le 0x39) -or ($b -ge 0x41 -and $b -le 0x5A) -or
            ($b -ge 0x61 -and $b -le 0x7A) -or $b -eq 0x2D -or $b -eq 0x2E -or $b -eq 0x5F) {
            [void]$out.Append([char]$b)
        } else {
            [void]$out.Append(('%{0:X2}' -f $b))
        }
    }
    return $out.ToString()
}

function Get-Pdf([string]$href, [string]$out) {
    # The link text is Korean; which byte encoding the server expects in
    # the path is not documented, so try UTF-8 first, then cp949.
    $i = $href.LastIndexOf("/")
    $prefix = $href.Substring(0, $i)
    $name = $href.Substring($i + 1)
    foreach ($encoded in @((Enc $name), (Pct-Cp949 $name))) {
        if (Test-Path $out) { Remove-Item $out -Force }
        & curl.exe -s -g --fail -m 300 -H "Referer: $Referer" -o $out "$Site$prefix/$encoded"
        if ($LASTEXITCODE -eq 0 -and (Is-Pdf $out)) { return $true }
    }
    return $false
}

function Fetch-List([int]$page, [string]$from, [string]$to) {
    $body = "method=searchIRMaterialsSub&forward=searchirmaterials_sub" +
        "&currentPageSize=100&pageIndex=$page&marketType=&searchCodeType=" +
        "&repIsuSrtCd=&searchCorpName=&title=&fromDate=$from&toDate=$to" +
        "&searchFromDate=$from&searchToDate=$to"
    $tmp = Join-Path $Dir "list.html"
    if (Test-Path $tmp) { Remove-Item $tmp -Force }
    & curl.exe -s --fail -m 60 -X POST "$Site/corpgeneral/irschedule.do" `
        -H "Referer: $Referer" -H "X-Requested-With: XMLHttpRequest" `
        -d $body -o $tmp
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $tmp)) {
        throw "list fetch failed (curl exit $LASTEXITCODE)"
    }
    return (Decode ([System.IO.File]::ReadAllBytes($tmp)))
}

function Parse-Rows([string]$html) {
    $items = @()
    $chunks = [regex]::Split($html, '<td class="first txc">')
    foreach ($c in ($chunks | Select-Object -Skip 1)) {
        $seq = [regex]::Match($c, "fnDetailView\('(\d+)'")
        if (-not $seq.Success) { continue }
        $isur = [regex]::Match($c, "companysummary_open\('([0-9A-Za-z]+)'").Groups[1].Value
        $company = [regex]::Match($c, 'companysummary_open[^"]*"[^>]*>([^<]*)</a>').Groups[1].Value
        $title = [regex]::Match($c, 'fnDetailView[^"]*"[^>]*>([^<]*)</a>').Groups[1].Value
        $date = [regex]::Match($c, '(\d{4}-\d{2}-\d{2})').Groups[1].Value
        $hrefs = @()
        foreach ($m in [regex]::Matches($c, 'href="(/external/dst/irReference/[^"]+)"')) {
            $h = [System.Net.WebUtility]::HtmlDecode($m.Groups[1].Value)
            if ($hrefs -notcontains $h) { $hrefs += $h }
        }
        # A row with no attachment still counts as an IR event for the list.
        $items += [pscustomobject]@{
            Id = ""; Seq = $seq.Groups[1].Value; Isur = $isur
            Company = [System.Net.WebUtility]::HtmlDecode($company).Trim()
            Title = ""; Date = $date; Href = ""; File = ""
        }
        $n = 0
        foreach ($h in $hrefs) {
            $n += 1
            $items += [pscustomobject]@{
                Id      = "$($seq.Groups[1].Value)_$n"
                Seq     = $seq.Groups[1].Value
                Isur    = $isur
                Company = [System.Net.WebUtility]::HtmlDecode($company).Trim()
                Title   = [System.Net.WebUtility]::HtmlDecode($title).Trim()
                Date    = $date
                Href    = $h
                File    = $h.Substring($h.LastIndexOf("/") + 1)
            }
        }
    }
    return $items
}

function Read-Fails {
    $t = @{}
    if (Test-Path $FailFile) {
        foreach ($l in Get-Content $FailFile) {
            $p = $l.Split("`t")
            if ($p.Length -eq 2) { $t[$p[0]] = [int]$p[1] }
        }
    }
    return $t
}

function Write-Fails($t) {
    $lines = @()
    foreach ($k in $t.Keys) { $lines += "$k`t$($t[$k])" }
    Set-Content -Path $FailFile -Value $lines -Encoding ASCII
}

function Sync-List($rows) {
    # One JSON object per IR posting (attachments collapse on Seq).
    $bySeq = @{}
    foreach ($r in $rows) {
        if ($r.Seq -and $r.Isur -and $r.Date -and -not $bySeq.ContainsKey($r.Seq)) {
            $bySeq[$r.Seq] = [ordered]@{ seq = $r.Seq; isur = $r.Isur; company = $r.Company; date = $r.Date }
        }
    }
    if ($bySeq.Count -eq 0) { return 0 }
    $json = ConvertTo-Json -InputObject @($bySeq.Values) -Compress
    $tmp = Join-Path $Dir "list.json"
    [System.IO.File]::WriteAllText($tmp, $json, (New-Object System.Text.UTF8Encoding($false)))
    $resp = & curl.exe -s -m 120 -X POST "$Base/ir/list" `
        -H "Content-Type: application/json" --data-binary "@$tmp"
    $j = $null
    try { $j = ($resp | Out-String) | ConvertFrom-Json } catch { }
    if (-not ($j -and $j.ok)) { throw "list upload refused: $resp" }
    return [int]$j.added
}

function Fetch-Range([string]$from, [string]$to) {
    $rows = @()
    for ($page = 1; $page -le 50; $page++) {
        $got = @(Parse-Rows (Fetch-List $page $from $to))
        $rows += $got
        $posts = @($got | Where-Object { -not $_.Id })
        if ($posts.Count -lt 100) { break }
        Start-Sleep -Seconds 1
    }
    return $rows
}

function Run-Backfill {
    # Walk the list back one calendar month per request range, newest first.
    if (Test-Path $DoneFile) { return }
    if (Test-Path $MonthFile) {
        $m = [DateTime]::ParseExact((Get-Content $MonthFile -Raw).Trim(), "yyyy-MM", $null)
    } else {
        $k = [DateTime]::UtcNow.AddHours(9)
        $m = (New-Object DateTime($k.Year, $k.Month, 1)).AddMonths(-3)
    }
    $floor = [DateTime]::ParseExact($BackfillFloor, "yyyy-MM", $null)
    $added = 0; $months = 0
    while ($months -lt $BackfillMonthsPerRun) {
        if ($m -lt $floor) {
            Set-Content -Path $DoneFile -Value "done $(Get-Date -Format s)" -Encoding ASCII
            Log "backfill complete (back to $BackfillFloor)"
            break
        }
        $from = $m.ToString("yyyy-MM-dd")
        $to = $m.AddMonths(1).AddDays(-1).ToString("yyyy-MM-dd")
        $rows = @(Fetch-Range $from $to)
        $added += (Sync-List $rows)
        $months += 1
        $m = $m.AddMonths(-1)
        Set-Content -Path $MonthFile -Value $m.ToString("yyyy-MM") -Encoding ASCII
        Start-Sleep -Seconds 1
    }
    Log "backfill: $months months sent, $added new list rows, next $($m.ToString('yyyy-MM'))"
}

# ---------------------------------------------------------------- main
try {
    $Base = (Get-Content (Join-Path $Dir "upload_url.txt") -Raw).Trim().TrimEnd("/")
    $seen = @{}
    $first = -not (Test-Path $SeenFile)
    if (-not $first) { foreach ($l in Get-Content $SeenFile) { if ($l) { $seen[$l.Trim()] = 1 } } }

    $kst = [DateTime]::UtcNow.AddHours(9)
    $from = $kst.AddDays(-90).ToString("yyyy-MM-dd")
    $to = $kst.AddDays(120).ToString("yyyy-MM-dd")
    $listed = @()
    for ($page = 1; $page -le 5; $page++) {
        $rows = @(Parse-Rows (Fetch-List $page $from $to))
        $listed += $rows
        $rows = @($rows | Where-Object { $_.Id })
        $newHere = @($rows | Where-Object { -not $seen.ContainsKey($_.Id) })
        # Stop paging once a page holds something already seen (or is short).
        if ($rows.Count -lt 100 -or $newHere.Count -lt $rows.Count -or $first) { break }
    }
    $all = @($listed | Where-Object { $_.Id })
    try {
        $n = Sync-List $listed
        if ($n -gt 0) { Log "list: $n new rows sent" }
    } catch { Log "list sync failed: $($_.Exception.Message)" }
    if ($all.Count -eq 0) { Log "list parsed 0 rows -- page layout changed? nothing done"; exit 2 }

    if ($first -or $Baseline) {
        foreach ($it in $all) { $seen[$it.Id] = 1 }
        Set-Content -Path $SeenFile -Value ($seen.Keys | Sort-Object) -Encoding ASCII
        Log "baseline: $($all.Count) listed items marked as seen; new items from now on are uploaded"
        try { Run-Backfill } catch { Log "backfill stopped: $($_.Exception.Message)" }
        exit 0
    }

    $fails = Read-Fails
    $new = @($all | Where-Object { -not $seen.ContainsKey($_.Id) })
    $ok = 0; $bad = 0
    foreach ($it in $new) {
        $pdf = Join-Path $Dir "dl.pdf"
        $done = $false
        try {
            if (Get-Pdf $it.Href $pdf) {
                $resp = & curl.exe -s -m 600 -X POST "$Base/ir/upload" `
                    -H "Content-Type: application/pdf" `
                    -H "X-IR-Id: $($it.Id)" `
                    -H "X-IR-Company: $(Enc $it.Company)" `
                    -H "X-IR-Date: $($it.Date)" `
                    -H "X-IR-Title: $(Enc $it.Title)" `
                    -H "X-IR-File: $(Enc $it.File)" `
                    --data-binary "@$pdf"
                $j = $null
                try { $j = ($resp | Out-String) | ConvertFrom-Json } catch { }
                if ($j -and ($j.ok -or $j.duplicate)) { $done = $true }
                else { Log "upload refused for $($it.Id): $resp" }
            } else {
                Log "download failed for $($it.Id) ($($it.Href))"
            }
        } catch {
            Log "error for $($it.Id): $($_.Exception.Message)"
        } finally {
            if (Test-Path $pdf) { Remove-Item $pdf -Force }
        }
        if ($done) {
            $seen[$it.Id] = 1; $ok += 1
            if ($fails.ContainsKey($it.Id)) { $fails.Remove($it.Id) }
        } else {
            $bad += 1
            $fails[$it.Id] = 1 + [int]$fails[$it.Id]
            if ($fails[$it.Id] -ge $MaxFails) {
                Log "giving up on $($it.Id) after $MaxFails runs"
                $seen[$it.Id] = 1; $fails.Remove($it.Id)
            }
        }
        # Persist after every item so a crash/shutdown loses nothing.
        Set-Content -Path $SeenFile -Value ($seen.Keys | Sort-Object) -Encoding ASCII
        Write-Fails $fails
    }
    Log "run done: listed $($all.Count), new $($new.Count), uploaded $ok, failed $bad"
    # After the downloads, so a long backfill never delays today's PDFs.
    try { Run-Backfill } catch { Log "backfill stopped: $($_.Exception.Message)" }
    exit 0
} catch {
    Log "run failed: $($_.Exception.Message)"
    exit 1
}

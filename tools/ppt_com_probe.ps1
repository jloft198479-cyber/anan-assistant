# 课堂助教 · PowerPoint/WPS 当前页码探针
# 用途：验证外部程序能否稳定读到"老师放映到第几页"，以及读取是否会把放映卡住。
# 用法：先运行本脚本（会等待 30 秒），再打开课件按 F5 放映；然后用翻页器/键盘翻 8-10 页（含往回翻、跳页）。
#      脚本每 250ms 读一次页码，结束后在同目录生成 ppt_probe_log.txt。

param(
    [int]$Seconds = 60,
    [int]$IntervalMs = 250,
    [int]$WaitSeconds = 30
)

$ErrorActionPreference = 'Continue'
$logPath = Join-Path $PSScriptRoot 'ppt_probe_log.txt'
$utf8 = New-Object System.Text.UTF8Encoding($false)

function Write-Log([string]$line) {
    try { [IO.File]::AppendAllText($logPath, $line + "`r`n", $utf8) } catch { }
}

try {
    [IO.File]::WriteAllText($logPath, "time`tprogid`tpos`tshow_windows`tcall_ms`tfile`tnote`r`n", $utf8)
} catch {
    $logPath = Join-Path $env:TEMP 'ppt_probe_log.txt'
    [IO.File]::WriteAllText($logPath, "time`tprogid`tpos`tshow_windows`tcall_ms`tfile`tnote`r`n", $utf8)
}

function Get-ActiveApp([string]$progId) {
    try {
        $t = [Type]::GetTypeFromProgID($progId)
        if (-not $t) { return $null }
        return [Runtime.InteropServices.Marshal]::GetActiveObject($progId)
    } catch {
        return $null
    }
}

Write-Host "正在查找 PowerPoint / WPS，最多等待 $WaitSeconds 秒 ..."
$progId = $null
$app = $null
$deadlineAttach = (Get-Date).AddSeconds($WaitSeconds)
while ($true) {
    foreach ($id in @('PowerPoint.Application', 'KWPP.Application')) {
        $app = Get-ActiveApp $id
        if ($app -ne $null) { $progId = $id; break }
    }
    if ($app -ne $null) { break }
    if ((Get-Date) -ge $deadlineAttach) { break }
    Start-Sleep -Milliseconds 1000
}

if ($app -eq $null) {
    $msg = "未找到正在运行的 PowerPoint/WPS。请打开课件并按 F5 放映后再运行本脚本。"
    Write-Log ("{0:HH:mm:ss.fff}`t-`t-`t-`t-`t-`t{1}" -f (Get-Date), $msg)
    Write-Host $msg
    Write-Host "日志：$logPath"
    exit 2
}

Write-Host "已连接：$progId"
Write-Host "请现在开始翻页（含往回翻、跳页），采样 $Seconds 秒 ..."

$deadline = (Get-Date).AddSeconds($Seconds)
$lastPos = ''
$distinct = New-Object 'System.Collections.Generic.HashSet[int]'
$maxCall = 0
$samples = 0
$errors = 0
$showSeen = $false
$blockEvents = 0

while ((Get-Date) -lt $deadline) {
    $callSw = [Diagnostics.Stopwatch]::StartNew()
    $pos = ''
    $winCount = ''
    $file = ''
    $note = ''
    try {
        $winCount = $app.SlideShowWindows.Count
        if ([int]$winCount -gt 0) {
            $showSeen = $true
            $win = $app.SlideShowWindows.Item(1)
            $pos = [string]$win.View.CurrentShowPosition
            try { $file = [string]$win.Presentation.FullName } catch { }
            if ($pos -ne $lastPos) {
                $note = 'CHANGED'
                $lastPos = $pos
                [void]$distinct.Add([int]$pos)
            }
        } else {
            if ($showSeen) { $note = 'show-ended' } else { $note = 'no-show' }
        }
    } catch {
        $errors++
        $note = 'ERROR:' + $_.Exception.Message
    }
    $callSw.Stop()
    $ms = [int]$callSw.ElapsedMilliseconds
    if ($ms -gt $maxCall) { $maxCall = $ms }
    if ($ms -gt 800) { $blockEvents++ }
    $samples++
    Write-Log ("{0:HH:mm:ss.fff}`t{1}`t{2}`t{3}`t{4}`t{5}`t{6}" -f (Get-Date), $progId, $pos, $winCount, $ms, $file, $note)
    if ($ms -gt 800) { Write-Host "警告：本次读取耗时 $ms ms（可能卡住放映）" }
    Start-Sleep -Milliseconds $IntervalMs
}

$posList = (($distinct | Sort-Object) -join ',')
$summary = "SUMMARY`tsamples=$samples`terrors=$errors`tblock_events=$blockEvents`tmax_call_ms=$maxCall`tdistinct_positions=$($distinct.Count)`tpositions=$posList"
Write-Log $summary
Write-Host $summary
Write-Host "日志已写入：$logPath"

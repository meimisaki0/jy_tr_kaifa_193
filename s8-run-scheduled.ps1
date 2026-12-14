# 计划任务入口：注入 Trae 运行时上下文（TRAE_PROJECT_ID / JWT 等）后再跑 s8-update.ps1
# 背景：trae-deploy.exe 依赖 Trae IDE 交互会话注入的 TRAE_* 环境变量；计划任务是干净进程，
#       缺少时会报 MISSING_RUNTIME_CONTEXT 导致部署失败（抓数本身不受影响）。
# 快照文件由本机 Trae 会话生成，存于 %LOCALAPPDATA%（不进仓库、不上传）。
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
if (-not $root) { $root = Split-Path -Parent $MyInvocation.MyCommand.Path }
if (-not $root) { $root = (Get-Location).Path }

# 调试日志：定位非交互会话里的路径/变量问题
$dbg = Join-Path $root 'v1\ETF_Portfolio_Backtest\logs\sched_debug.log'
try { New-Item -ItemType Directory -Force -Path (Split-Path $dbg -Parent) | Out-Null } catch {}
function Dbg($m) {
    $line = "[" + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + "] $m"
    try { Add-Content -Path $dbg -Value $line -Encoding UTF8 } catch { Write-Host $line }
}
Dbg "=== run start ==="
Dbg "root=$root  USERPROFILE=$env:USERPROFILE  LOCALAPPDATA=$env:LOCALAPPDATA"
Dbg "GetFolderPath(LocalApplicationData)=[$([Environment]::GetFolderPath('LocalApplicationData'))]"

# 三级回退解析快照路径
$snapPath = $null
foreach ($candidate in @(
    $env:LOCALAPPDATA,
    [Environment]::GetFolderPath('LocalApplicationData'),
    (Join-Path $env:USERPROFILE 'AppData\Local')
)) {
    if ($candidate) {
        $p = Join-Path $candidate 's8-trae-env.json'
        if (Test-Path $p) { $snapPath = $p; break }
    }
}
Dbg "resolved snapPath=$snapPath"

if ($snapPath) {
    $snap = Get-Content $snapPath -Raw | ConvertFrom-Json
    $n = 0
    foreach ($p in $snap.PSObject.Properties) {
        [Environment]::SetEnvironmentVariable($p.Name, [string]$p.Value, 'Process')
        $n++
    }
    Dbg "injected $n vars; TRAE_PROJECT_ID_present=$([bool]$env:TRAE_PROJECT_ID)"
} else {
    Dbg "WARN: snapshot not found; deploy will likely fail with MISSING_RUNTIME_CONTEXT"
}

Dbg "invoking s8-update.ps1 ..."
& (Join-Path $root 's8-update.ps1') @args
$code = $LASTEXITCODE
Dbg "s8-update.ps1 exit=$code"
exit $code

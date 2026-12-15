# S8 每日自动更新：收盘后拉取多源行情 -> 重算次日目标 -> 自动部署到开发站
# 任何一步失败都会以非 0 退出并写日志，绝不发布错误仓位。
# 用法：
#   powershell -ExecutionPolicy Bypass -File s8-update.ps1                # 自动判断期末日
#   powershell -ExecutionPolicy Bypass -File s8-update.ps1 -Date 20261209 # 指定期末日
#   powershell -ExecutionPolicy Bypass -File s8-update.ps1 -NoDeploy      # 只更新数据不部署
#   powershell -ExecutionPolicy Bypass -File s8-update.ps1 -AllowSingleSource # 只有 1 个行情源时人工放行
param([string]$Date = "", [switch]$NoDeploy, [switch]$AllowSingleSource)

$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
if (-not $root) { $root = Split-Path -Parent $MyInvocation.MyCommand.Path }
if (-not $root) { $root = (Get-Location).Path }
$bt = Join-Path $root "v1\ETF_Portfolio_Backtest"
$py = Join-Path $bt ".venv\Scripts\python.exe"
$logDir = Join-Path $bt "logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$log = Join-Path $logDir ("s8_update_" + (Get-Date -Format "yyyyMMdd") + ".log")

function Log($msg) {
    $line = "[" + (Get-Date -Format "yyyy-MM-dd HH:mm:ss") + "] $msg"
    $line | Tee-Object -FilePath $log -Append
}

if (-not (Test-Path $py)) { Log "ERROR 找不到 Python：$py"; exit 1 }

try {
    $arguments = @("s8_daily.py", "--also-copy", (Join-Path $root "s8.json"))
    if ($Date) { $arguments += @("--date", $Date) }
    if ($AllowSingleSource) { $arguments += "--allow-single-source" }
    Log "开始更新：$($arguments -join ' ')"
    Push-Location $bt
    $previousEap = $ErrorActionPreference
    try {
        # Python 的 akshare 会把警告写到 stderr，不能让 PowerShell 当成终止错误
        $ErrorActionPreference = "Continue"
        $out = (& $py @arguments 2>&1 | Out-String)
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousEap
        Pop-Location
    }
    $out.TrimEnd() | Tee-Object -FilePath $log -Append
    if ($code -eq 3) {
        Log "PAUSED 只有 1 个行情源可用，已暂停生成仓位（无交叉校验）。确认行情无误后重跑：s8-update.ps1 -AllowSingleSource"
        exit 3
    }
    if ($code -ne 0) {
        Log "ERROR 行情更新失败（退出码 $code），未生成新仓位，未部署。请查看上方各行情源失败原因。"
        exit $code
    }
    Log "行情与次日目标已更新"
    if ($NoDeploy) { Log "按参数要求跳过部署"; exit 0 }

    & (Join-Path $root "s8-deploy.ps1") 2>&1 | Tee-Object -FilePath $log -Append
    if ($LASTEXITCODE -ne 0) { Log "ERROR 部署失败"; exit 1 }
    Log "完成：网页期末日期已为期末交易日，次日目标已刷新"
} catch {
    Log "ERROR $_"
    exit 1
}

# 在 Trae IDE 交互会话里运行：把当前 TRAE_* / COZE_* 环境变量快照到本机，
# 供计划任务入口 s8-run-scheduled.ps1 注入（解决非交互进程缺 Trae 运行时上下文的问题）。
# 何时重跑：Trae 重新登录、或计划任务部署报 MISSING_RUNTIME_CONTEXT 时。
$snapPath = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 's8-trae-env.json'
$snap = @{}
Get-ChildItem env: | Where-Object { $_.Name -match '^(TRAE|COZE)_' } | ForEach-Object { $snap[$_.Name] = $_.Value }
if ($snap.Count -eq 0) {
    Write-Warning "当前会话没有 TRAE_*/COZE_* 变量，请在 Trae IDE 终端里运行本脚本。"
    exit 1
}
$snap | ConvertTo-Json | Set-Content $snapPath -Encoding UTF8
Write-Host "已写入 $snapPath（$($snap.Count) 个变量）"
Write-Host "包含: $($snap.Keys -join ', ')"

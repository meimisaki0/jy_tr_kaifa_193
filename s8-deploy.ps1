# 部署仓位管理器到开发站 193kaif（Site ID 固定，禁止指向生产站）
# 用法： powershell -ExecutionPolicy Bypass -File s8-deploy.ps1
param([switch]$NoWait)

$ErrorActionPreference = "Stop"
# 强制 UTF-8：非交互计划任务默认 GBK(936)，会把中文 --description/--title 参数编码成乱码，
# CLI 写回的 JSON 因此混入非法字节，ConvertFrom-Json 崩在中途。交互终端是 65001，这里显式对齐。
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
try { & chcp 65001 > $null } catch { }
$SiteId = "37n4fvekm46pv168fgq"          # https://193kaif.traesite.cn （开发站）
$root = $PSScriptRoot
if (-not $root) { $root = Split-Path -Parent $MyInvocation.MyCommand.Path }
if (-not $root) { $root = (Get-Location).Path }
# 自动选择已安装的最新版部署 CLI（插件升级后版本号会变）
$cliRoot = Join-Path $env:USERPROFILE ".trae-cn\plugins\trae-remote-official\deployment"
$cli = Get-ChildItem $cliRoot -Directory -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -match '^\d+(\.\d+)+$' } |
    Sort-Object { [version]$_.Name } -Descending |
    ForEach-Object { Join-Path $_.FullName "skills\deployment\bin\win32-x64\trae-deploy.exe" } |
    Where-Object { Test-Path $_ } |
    Select-Object -First 1
$previousStaging = Join-Path $env:TEMP "trae-s8-site"
$staging = Join-Path $env:TEMP ("trae-s8-site-" + [guid]::NewGuid().ToString("N"))

if (-not $cli -or -not (Test-Path $cli)) { throw "找不到 trae-deploy CLI（目录：$cliRoot）" }

New-Item -ItemType Directory -Force -Path $staging | Out-Null

# 云同步运行配置：以仓库内 .deploy/execution-config.json 为准（私有仓库，允许包含密钥）
# 仓库缺失时才回退到本机临时目录缓存；禁止因此改用生产站
$cfgDst = Join-Path $staging "execution-config.json"
$cfgCandidates = @(
    (Join-Path $root ".deploy\execution-config.json"),
    (Join-Path $env:TEMP "trae-s8-execution-config.json"),
    (Join-Path $previousStaging "execution-config.json"),
    (Join-Path $env:TEMP "trae-deploy-s8-v40\execution-config.json")
)
$cfgFound = $cfgCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $cfgFound) {
    throw "缺少 execution-config.json（云同步配置），无法部署。请放到 $($cfgCandidates[1])"
}
Copy-Item $cfgFound $cfgDst -Force
Write-Host "[deploy] 运行配置来自 $cfgFound"

# 站点文件；s8-sources.js 必须一起打包，否则服务器 require 失败
$files = @("index.html", "server.js", "s8-sources.js", "s8.json", "sw.js",
           "package.json", "package-lock.json", "manifest.webmanifest")
foreach ($f in $files) {
    $p = Join-Path $root $f
    if (-not (Test-Path $p)) { throw "缺少站点文件 $f" }
    Copy-Item $p (Join-Path $staging $f) -Force
}
Copy-Item (Join-Path $root "icons") (Join-Path $staging "icons") -Recurse -Force

# 打包 S8 Python 源码 + 原始行情 CSV（容器内打包文件只读，运行时复制到 tmp 再跑 s8_daily.py）
$s8pySrc = Join-Path $root "v1\ETF_Portfolio_Backtest"
$s8pyDst = Join-Path $staging "s8py"
New-Item -ItemType Directory -Force -Path $s8pyDst | Out-Null
# 运行模块（策略本体不再放这里，统一从 on_run_py/ 打包）
foreach ($py in @("s8_daily.py", "config.py", "strategy4.py", "metrics.py", "signals.py")) {
    $p = Join-Path $s8pySrc $py
    if (-not (Test-Path $p)) { throw "缺少 S8 源码 $p" }
    Copy-Item $p (Join-Path $s8pyDst $py) -Force
}
# 策略插槽：on_run_py/ 必须存在，且只能有一个文件，且必须是 .py 文件
$strategyDir = Join-Path $s8pySrc "on_run_py"
if (-not (Test-Path $strategyDir -PathType Container)) { throw "缺少策略目录 $strategyDir" }
$strategyEntries = @(Get-ChildItem $strategyDir -Force)
if ($strategyEntries.Count -ne 1) {
    $names = ($strategyEntries | ForEach-Object { $_.Name }) -join "、"
    throw "策略目录 $strategyDir 必须且只能有 1 个文件，当前 $($strategyEntries.Count) 个（$names）"
}
if ($strategyEntries[0].PSIsContainer -or $strategyEntries[0].Extension -ine ".py") {
    throw "策略目录 $strategyDir 只能放 .py 文件，当前为：$($strategyEntries[0].Name)"
}
Copy-Item $strategyDir (Join-Path $s8pyDst "on_run_py") -Recurse -Force
New-Item -ItemType Directory -Force -Path (Join-Path $s8pyDst "data") | Out-Null
Copy-Item (Join-Path $s8pySrc "data\raw") (Join-Path $s8pyDst "data\raw") -Recurse -Force
# 容器 Python 依赖（numpy/pandas/akshare），build.sh 用 pip --target 装进 dist/pylibs 随包发布
Copy-Item (Join-Path $root "requirements.txt") (Join-Path $staging "requirements.txt") -Force

@"
#!/bin/sh
set -eu
export NPM_CONFIG_REGISTRY='https://registry.npmjs.org/'
npm ci --registry='https://registry.npmjs.org/'
npm prune --omit=dev
mkdir -p dist
cp -R index.html server.js s8-sources.js package.json package-lock.json sw.js manifest.webmanifest icons s8.json run.sh dist/
cp -R s8py dist/s8py
cp requirements.txt dist/requirements.txt
cp -R node_modules dist/node_modules
chmod 755 dist/run.sh
"@ | Set-Content -Path (Join-Path $staging "build.sh") -Encoding ascii -NoNewline

@'
#!/bin/sh
export PYTHONPATH="$(pwd)/pylibs${PYTHONPATH:+:$PYTHONPATH}"
export TMPDIR="${TMPDIR:-/tmp}"
exec node server.js
'@ | Set-Content -Path (Join-Path $staging "run.sh") -Encoding ascii -NoNewline

function Invoke-DeployCli {
    param([string[]]$CliArgs, [string]$OutFile)
    $errFile = "$OutFile.err"
    $previousEap = $ErrorActionPreference
    try {
        # CLI 的 stderr 仅是进度文本；不能由 PowerShell 将其提升为终止错误
        $ErrorActionPreference = "Continue"
        & $cli @CliArgs > $OutFile 2> $errFile
        $exitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousEap
    }
    $raw = if (Test-Path $OutFile) { Get-Content $OutFile -Raw -Encoding UTF8 } else { "" }
    if ($exitCode -ne 0) {
        $progress = if (Test-Path $errFile) { Get-Content $errFile -Raw -Encoding UTF8 } else { "" }
        throw "trae-deploy 失败（退出码 $exitCode）：$raw $progress"
    }
    $result = $raw | ConvertFrom-Json
    if (-not $result.ok) { throw "trae-deploy 返回失败：$raw" }
    return $result
}

$env:TRAE_REGION = "cn"
Write-Host "[deploy] 创建部署 (site=$SiteId) ..."
$createArgs = @(
    "deployments", "create", "--site-id", $SiteId,
    "--title", "193开发 - 单文件策略热替换",
    "--description", "Source: jy_tr_kaifa_193. s8_daily.py 固定从 on_run_py/ 加载策略：该目录必须且只能有 1 个 .py 文件（当前 s8_engine.py = S8风）；策略声明 CODES 并实现 run()，输出严格校验，失败不覆盖旧数据。前端按 strategy 动态显示标题，无 layers 时降级为通用 targets 表。保留后端开机/定时自动刷新与云同步。dev only，禁止生产站。",
    "--type", "function-web", "--source-dir", $staging,
    "--execution-config", $cfgDst, "--app-tags", "123,234"
)
$created = Invoke-DeployCli -CliArgs $createArgs -OutFile (Join-Path $staging "create.txt")
$dep = $created.data.deployment_id
if (-not $dep) { throw "创建部署结果缺少 deployment_id" }
Write-Host "[deploy] deployment_id=$dep"

if (-not $NoWait) {
    $waited = Invoke-DeployCli -CliArgs @("deployments", "wait", "--deployment-id", $dep, "--timeout-seconds", "600") -OutFile (Join-Path $staging "wait.txt")
    $status = [string]$waited.data.deployment.status
    Write-Host "[deploy] status=$status  (9=成功)"
    if ($status -ne "9") { throw "部署未成功，详见 $staging\wait.txt" }
    Write-Host "[deploy] 完成 https://193kaif.traesite.cn  ($dep)"
}

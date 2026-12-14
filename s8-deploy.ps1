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
$cli = "$env:USERPROFILE\.trae-cn\plugins\trae-remote-official\deployment\0.0.43\skills\deployment\bin\win32-x64\trae-deploy.exe"
$previousStaging = Join-Path $env:TEMP "trae-s8-site"
$staging = Join-Path $env:TEMP ("trae-s8-site-" + [guid]::NewGuid().ToString("N"))

if (-not (Test-Path $cli)) { throw "找不到 trae-deploy CLI：$cli" }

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

@"
#!/bin/sh
set -eu
export NPM_CONFIG_REGISTRY='https://registry.npmjs.org/'
npm ci --registry='https://registry.npmjs.org/'
npm prune --omit=dev
mkdir -p dist
cp -R index.html server.js s8-sources.js package.json package-lock.json sw.js manifest.webmanifest icons s8.json run.sh dist/
cp -R node_modules dist/node_modules
chmod 755 dist/run.sh
"@ | Set-Content -Path (Join-Path $staging "build.sh") -Encoding ascii -NoNewline

"#!/bin/sh`nexec node server.js" | Set-Content -Path (Join-Path $staging "run.sh") -Encoding ascii -NoNewline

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
    "--title", "193开发 - S8手动补数兜底",
    "--description", "Source: jy_tr_kaifa_193. 新增手动补数兜底：所有行情源失败或数据不可靠时允许人工填写 open/close，仍校验历史衔接；网页新增手动补数表单；云同步配置改为仓库 .deploy/execution-config.json；缓存 pos-mgr-v43。",
    "--type", "function-web", "--source-dir", $staging,
    "--execution-config", $cfgDst, "--app-tags", "123,234"
)
$created = Invoke-DeployCli -CliArgs $createArgs -OutFile (Join-Path $staging "create.txt")
$dep = $created.data.deployment_id
if (-not $dep) { throw "创建部署结果缺少 deployment_id" }
Write-Host "[deploy] deployment_id=$dep"

if (-not $NoWait) {
    $waited = Invoke-DeployCli -CliArgs @("deployments", "wait", "--deployment-id", $dep, "--timeout-seconds", "300") -OutFile (Join-Path $staging "wait.txt")
    $status = [string]$waited.data.deployment.status
    Write-Host "[deploy] status=$status  (9=成功)"
    if ($status -ne "9") { throw "部署未成功，详见 $staging\wait.txt" }
    Write-Host "[deploy] 完成 https://193kaif.traesite.cn  ($dep)"
}

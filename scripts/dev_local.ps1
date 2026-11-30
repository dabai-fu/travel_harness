<#
.SYNOPSIS
    PyTravel-Harness 本地开发一键启动脚本（Windows PowerShell）

.DESCRIPTION
    默认在本地启动：
      1. FastAPI 网关（含全部 OA / ERP / 途牛 / 天气 MCP 进程内直调，--reload 热重载）: http://127.0.0.1:8000
      2. Vite React 19 前端开发服务器（/api 自动代理到 :8000）: http://localhost:5173

    可选参数：
      -HttpMcp  同时额外启动 4 个本地独立 FastMCP Streamable HTTP 进程（:8021~8024），
                仅在本地 .env 配置 MCP_MODE=http 时需要。
#>
param(
    [switch]$HttpMcp
)

$ErrorActionPreference = "Stop"
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$FrontendDir = Join-Path $ProjectRoot "frontend"

if (-not (Test-Path $VenvPython)) {
    Write-Error "未找到本地虚拟环境 Python：$VenvPython，请先在项目根目录创建 .venv 并安装依赖。"
    exit 1
}

if (-not (Test-Path (Join-Path $ProjectRoot ".env"))) {
    Write-Warning "未检测到 .env 文件，请先参考 .env.local-hybrid.example 创建 .env。"
}

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  PyTravel-Harness 本地混合开发启动器" -ForegroundColor Cyan
Write-Host "  项目目录: $ProjectRoot" -ForegroundColor DarkGray
Write-Host "============================================================" -ForegroundColor Cyan

if ($HttpMcp) {
    Write-Host "[1/3] 正在独立窗口启动 4 个本地 FastMCP HTTP 服务 (8021~8024)..." -ForegroundColor Yellow
    $mcpSpecs = @(
        @{ Name = "tuniu-mcp (:8021)";       Module = "apps.mcp_servers.tuniu_mcp";       Port = "8021" },
        @{ Name = "oa-mcp (:8022)";          Module = "apps.mcp_servers.oa_mcp";          Port = "8022" },
        @{ Name = "erp-expense-mcp (:8023)"; Module = "apps.mcp_servers.erp_expense_mcp"; Port = "8023" },
        @{ Name = "weather-mcp (:8024)";     Module = "apps.mcp_servers.weather_mcp";     Port = "8024" }
    )
    foreach ($svc in $mcpSpecs) {
        $cmd = "Set-Location '$ProjectRoot'; `$env:MCP_PORT='$($svc.Port)'; & '$VenvPython' -m $($svc.Module)"
        Start-Process powershell -ArgumentList "-NoExit", "-Command", $cmd
    }
}

Write-Host "[Backend] 启动本地 FastAPI 网关（--reload 热重载，监听 127.0.0.1:8000）..." -ForegroundColor Green
$backendCmd = "Set-Location '$ProjectRoot'; & '$VenvPython' -m uvicorn apps.api_gateway.main:app --host 127.0.0.1 --port 8000 --reload"
Start-Process powershell -ArgumentList "-NoExit", "-Command", $backendCmd

Write-Host "[Frontend] 启动本地 Vite 前端开发服务（监听 localhost:5173）..." -ForegroundColor Green
$frontendCmd = "Set-Location '$FrontendDir'; npm run dev"
Start-Process powershell -ArgumentList "-NoExit", "-Command", $frontendCmd

Write-Host ""
Write-Host "启动完成！常用地址：" -ForegroundColor Cyan
Write-Host "  • 前端工作台 : http://localhost:5173" -ForegroundColor White
Write-Host "  • 后端健康检查: http://127.0.0.1:8000/health" -ForegroundColor White
Write-Host "  • Swagger 文档: http://127.0.0.1:8000/docs" -ForegroundColor White
Write-Host ""
Write-Host "提示：如需单步断点调试，关闭后端弹窗后直接在 IDE 按 F5 选「2. 宿主机直跑调试: FastAPI 网关 (uvicorn)」即可。" -ForegroundColor DarkGray

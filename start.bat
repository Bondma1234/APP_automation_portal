@echo off
chcp 65001 >nul
REM ============================================================
REM  JDO 车机自动化测试平台 一键启动
REM  默认仅监听本机；JDO_HOST / JDO_PORT 可由部署环境覆盖
REM ============================================================
cd /d %~dp0

if not defined JDO_HOST set "JDO_HOST=127.0.0.1"
if not defined JDO_PORT set "JDO_PORT=8770"

where python >nul 2>nul
if errorlevel 1 (
  echo [错误] 未找到 Python。请先安装 Python 3.10 或更高版本，并将其加入 PATH。
  echo [说明] 本脚本不会自动联网下载或安装任何依赖。
  pause
  exit /b 1
)

python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 (
  echo [错误] Python 版本过低。本项目需要 Python 3.10 或更高版本。
  echo [说明] 本脚本不会自动联网下载或安装任何依赖。
  pause
  exit /b 1
)

python -c "import fastapi, uvicorn, multipart, openpyxl" >nul 2>nul
if errorlevel 1 (
  echo [错误] 缺少平台启动所需的 Python 依赖。
  echo        请手动运行：python -m pip install -r backend\requirements.txt
  echo [说明] 本脚本不会自动联网下载或安装任何依赖。
  pause
  exit /b 1
)

python -c "import pytest, uiautomator2, adbutils, allure" >nul 2>nul
if errorlevel 1 (
  echo [提示] 真机执行依赖尚未完整安装；基础页面仍可启动。
  echo        如需真机执行，请手动运行：python -m pip install -r framework\requirements.txt
  echo.
)

echo [启动] http://%JDO_HOST%:%JDO_PORT%
python -m uvicorn app.main:app --app-dir backend --host "%JDO_HOST%" --port "%JDO_PORT%"
set "JDO_EXIT_CODE=%ERRORLEVEL%"
if not "%JDO_EXIT_CODE%"=="0" echo [错误] 服务异常退出，退出码 %JDO_EXIT_CODE%。
pause
exit /b %JDO_EXIT_CODE%

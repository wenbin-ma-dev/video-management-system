@echo off
setlocal
cd /d "%~dp0"

rem 检查 8000 端口上是否已有本系统在运行（curl 随 Windows 10/11 自带）
curl.exe -s -o NUL --max-time 2 "http://127.0.0.1:8000/api/health" >nul 2>nul
if not errorlevel 1 (
    echo 映集服务已在运行：http://127.0.0.1:8000/
    echo 正在打开浏览器，请稍候...
    start "" "http://127.0.0.1:8000/"
    exit /b 0
)

echo 正在启动 映集 · 视频数据管理系统 ...
echo 发现页: http://127.0.0.1:8000/
echo 后台:   http://127.0.0.1:8000/admin.html
echo 按 Ctrl+C 可停止服务
echo.
python main.py
if errorlevel 1 (
    echo.
    echo 启动失败。若 8000 端口被其他程序占用，请改用下面两条命令：
    echo   set PORT=8010
    echo   python main.py
    pause
)
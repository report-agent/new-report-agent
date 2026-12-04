@echo off
rem 启动 deer-flow 财经日报后端（含 prism 搜索 / 分享页 / 截图扩展）
cd /d %~dp0
set PYTHONPATH=.
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
rem 本机系统代理指向未运行的端口（127.0.0.1:10793），会让所有出站请求被拒（WinError 10061），后端进程内强制清空
set HTTP_PROXY=
set HTTPS_PROXY=
set http_proxy=
set https_proxy=
if not defined DEER_FLOW_HOME set DEER_FLOW_HOME=%CD%\.deer-flow
.venv\Scripts\python.exe -m uvicorn prism_ext.server:app --host 127.0.0.1 --port 8001

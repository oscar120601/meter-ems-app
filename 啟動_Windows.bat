@echo off
rem 電表 EMS：Windows 啟動檔（雙擊執行）。有 sites\site.yaml 就正式收集，沒有就進試用模式。
title 電表 EMS
cd /d "%~dp0"
set PY=
for %%V in (3.13 3.12 3.11) do if not defined PY ( py -%%V -c "import sys" >nul 2>&1 && set PY=py -%%V )
if not defined PY ( python -c "import sys; sys.exit(sys.version_info<(3,11))" >nul 2>&1 && set PY=python )
if not defined PY goto nopython
if exist ".venv\ready" goto run
echo 第一次啟動，正在下載需要的元件（要連網路，約 1 分鐘）...
%PY% -m venv .venv || goto failed
".venv\Scripts\python.exe" -m pip install -q -r requirements.txt || goto failed
echo ok> ".venv\ready"

:run
echo 使用期間請不要關閉這個視窗，關掉就會停止收集。
".venv\Scripts\python.exe" -m meter_ems start --open
pause
exit /b

:nopython
echo 還沒有安裝 Python。請安裝 64 位元版本並勾選 Add python.exe to PATH，再雙擊本檔一次。
start "" "https://www.python.org/downloads/"
pause
exit /b 1

:failed
echo 元件安裝失敗，請確認網路後再雙擊一次。
pause
exit /b 1

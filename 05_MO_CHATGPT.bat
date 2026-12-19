@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
rem Mo Chrome ChatGPT tren PC (giu dang nhap) va noi no len VPS qua duong ham SSH.
rem VPS chi thay cong 19211 tren 127.0.0.1 cua chinh no; khong mo cong ra internet.
set "PORT=19211"
set "PROFILE=%USERPROFILE%\muse2api-profiles\chatgpt"
set "CHROME=C:\Program Files\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME%" set "CHROME=C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME%" (
  echo Khong tim thay Google Chrome.
  pause
  exit /b 1
)
set "VPS="
if exist "chatgpt_vps.txt" set /p VPS=<chatgpt_vps.txt
if "%VPS%"=="" (
  set /p VPS=Nhap tai khoan SSH cua VPS, vi du root@1.2.3.4: 
)
if "%VPS%"=="" exit /b 1
> chatgpt_vps.txt echo %VPS%
start "" "%CHROME%" --remote-debugging-port=%PORT% --remote-allow-origins=* --user-data-dir="%PROFILE%" --no-first-run --no-default-browser-check https://chatgpt.com/
echo Dang noi Chrome ChatGPT len %VPS% (cong %PORT%). Giu cua so nay mo khi chay Cover.
:loop
ssh -N -o ServerAliveInterval=30 -o ExitOnForwardFailure=yes -R %PORT%:127.0.0.1:%PORT% %VPS%
echo Mat ket noi, thu lai sau 5 giay... (Ctrl+C de dung)
timeout /t 5 >nul
goto loop

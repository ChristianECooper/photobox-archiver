@echo off
setlocal
cd /d "%~dp0"
if not defined PHOTOBOX_ARCHIVE set "PHOTOBOX_ARCHIVE=%USERPROFILE%\PhotoboxArchive"
set "PY=.venv\Scripts\python.exe"
if /i "%~1"=="setup" goto setup
if /i "%~1"=="test" goto test
if not exist "%PY%" goto setup
echo Inventory only in "%PHOTOBOX_ARCHIVE%"
if not defined PHOTOBOX_PHOTOS set /p "PHOTOBOX_PHOTOS=How many photos does your account report? "
if not defined PHOTOBOX_ALBUMS set /p "PHOTOBOX_ALBUMS=How many albums does your account report? "
"%PY%" photobox.py inventory "%PHOTOBOX_ARCHIVE%" --photos %PHOTOBOX_PHOTOS% --albums %PHOTOBOX_ALBUMS% || goto failed
pause
exit /b 0
:setup
if not exist ".venv\Scripts\python.exe" (
    py -3.11 -m venv .venv || goto failed
)
set "PY=.venv\Scripts\python.exe"
"%PY%" -m pip install -r requirements.txt || goto failed
if not exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" if not exist "%LocalAppData%\Google\Chrome\Application\chrome.exe" (
    "%PY%" -m playwright install chromium || goto failed
)
echo Setup complete. Run Inventory.cmd to start.
exit /b 0
:test
"%PY%" -m pytest -q
exit /b %errorlevel%
:failed
echo Inventory stopped. Check messages above.
pause
exit /b 1

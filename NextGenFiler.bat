@echo off
cd /d "%~dp0"

rem ============================================================
rem  NextGenFiler launcher
rem  - Distribution (python\python.exe exists): use embedded Python
rem  - Source / git clone (no embedded Python): use system Python + .venv
rem ============================================================

if exist "python\python.exe" goto :dist
goto :dev

rem ---------------- Distribution ----------------
:dist
if not exist "main.py" (
    echo [ERROR] main.py was not found. Please extract the whole ZIP and try again.
    pause
    exit /b 1
)

rem Decide whether setup is needed by comparing the requirements hash.
rem python\.setup_done stores the SHA-256 of the requirements file used
rem for the last successful setup, so dependency updates are applied
rem automatically on the next launch.
set "REQFILE=requirements.txt"
set "REQARGS=-r requirements.txt"
if not exist "requirements-locked.txt" goto :dist_hash
set "REQFILE=requirements-locked.txt"
set "REQARGS=--require-hashes -r requirements-locked.txt"

:dist_hash
call :compute_reqhash
set "SAVEDHASH="
if exist "python\.setup_done" set /p SAVEDHASH=<"python\.setup_done"
if not defined REQHASH goto :dist_setup
if "%SAVEDHASH%"=="%REQHASH%" goto :dist_run

:dist_setup
echo ========================================================
if exist "python\.setup_done" echo  Updating NextGenFiler libraries...
if not exist "python\.setup_done" echo  Setting up NextGenFiler for the first time...
echo  Please wait a few minutes. Do not close this window.
echo ========================================================
echo.

"python\python.exe" -m pip --version >nul 2>&1
if not errorlevel 1 goto :dist_install
echo [1/2] Installing pip...
"python\python.exe" "python\get-pip.py" --no-warn-script-location
if not errorlevel 1 goto :dist_install
echo.
echo [ERROR] pip installation failed.
pause
exit /b 1

:dist_install
echo [2/2] Installing required libraries...
"python\python.exe" -m pip install %REQARGS% --no-warn-script-location
if not errorlevel 1 goto :dist_done
echo.
echo [ERROR] Setup failed. Please check your internet connection and try again.
echo If it keeps failing, please report the error messages above.
pause
exit /b 1

:dist_done
rem Record the requirements hash (no trailing newline, so set /p reads it cleanly)
if defined REQHASH <nul set /p "=%REQHASH%">"python\.setup_done"
if not defined REQHASH <nul set /p "=done">"python\.setup_done"
echo.
echo Setup completed! Starting NextGenFiler...

:dist_run
if not exist "python\pythonw.exe" (
    echo [ERROR] python\pythonw.exe was not found. Please extract the whole ZIP and try again.
    pause
    exit /b 1
)
start "" "python\pythonw.exe" "main.py"
exit /b 0

rem ---------------- Source / development ----------------
:dev
echo ========================================================
echo  Embedded Python was not found. Running in SOURCE mode.
echo  System Python and a .venv will be used instead.
echo ========================================================
echo.

set "PYEXE="
where py >nul 2>&1
if not errorlevel 1 set "PYEXE=py -3"
if defined PYEXE goto :dev_venv_setup
where python >nul 2>&1
if not errorlevel 1 set "PYEXE=python"
if defined PYEXE goto :dev_venv_setup

echo [ERROR] Python was not found on this PC.
echo Please install Python 3.12 or later from https://www.python.org/
echo (check "Add python.exe to PATH" during installation), then try again.
pause
exit /b 1

:dev_venv_setup
rem Decide setup need by requirements hash, same as distribution mode.
rem .venv\.setup_done stores the SHA-256 of the requirements file used
rem for the last successful install. A .venv whose install failed (or
rem whose requirements changed) is detected and repaired on next launch
rem instead of silently starting with broken libraries.
set "REQFILE=requirements.txt"
set "REQARGS=-r requirements.txt"
if not exist "requirements-locked.txt" goto :dev_venv
set "REQFILE=requirements-locked.txt"
set "REQARGS=--require-hashes -r requirements-locked.txt"

:dev_venv
if exist ".venv\Scripts\python.exe" goto :dev_check

echo [1/2] Creating virtual environment (.venv)...
%PYEXE% -m venv .venv
if not errorlevel 1 goto :dev_install
echo.
echo [ERROR] Failed to create the virtual environment.
pause
exit /b 1

:dev_check
call :compute_reqhash
set "SAVEDHASH="
if exist ".venv\.setup_done" set /p SAVEDHASH=<".venv\.setup_done"
if not defined REQHASH goto :dev_install
if "%SAVEDHASH%"=="%REQHASH%" goto :dev_run
echo Libraries need to be installed or updated. Setting up...

:dev_install
if not exist ".venv\Scripts\python.exe" (
    echo.
    echo [ERROR] .venv is broken ^(python.exe is missing^).
    echo Please delete the .venv folder and run this file again.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m pip --version >nul 2>&1
if not errorlevel 1 goto :dev_pip_install
echo Installing pip into .venv...
".venv\Scripts\python.exe" -m ensurepip --upgrade
if not errorlevel 1 goto :dev_pip_install
echo.
echo [ERROR] pip could not be installed into .venv. The .venv may be broken.
echo Please delete the .venv folder and run this file again.
pause
exit /b 1

:dev_pip_install
echo Installing required libraries...
".venv\Scripts\python.exe" -m pip install %REQARGS%
if not errorlevel 1 goto :dev_done
echo.
echo [ERROR] Setup failed. Please check your internet connection and try again.
echo Setup will be retried automatically on the next launch.
pause
exit /b 1

:dev_done
rem Record the requirements hash only after a successful install
call :compute_reqhash
if defined REQHASH <nul set /p "=%REQHASH%">".venv\.setup_done"
if not defined REQHASH <nul set /p "=done">".venv\.setup_done"
echo Setup completed! Starting NextGenFiler...

:dev_run
if not exist ".venv\Scripts\pythonw.exe" (
    echo.
    echo [ERROR] .venv\Scripts\pythonw.exe was not found. The .venv may be broken.
    echo Please delete the .venv folder and run this file again.
    pause
    exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" "main.py"
exit /b 0

rem ---------------- Subroutines ----------------
:compute_reqhash
rem Sets REQHASH to the SHA-256 of %REQFILE%, or clears it on failure.
rem A valid SHA-256 hex string is exactly 64 characters; anything else
rem means the hash could not be obtained.
set "REQHASH="
for /f "skip=1 delims=" %%H in ('certutil -hashfile "%REQFILE%" SHA256 2^>nul') do if not defined REQHASH set "REQHASH=%%H"
if defined REQHASH set "REQHASH=%REQHASH: =%"
if defined REQHASH if "%REQHASH:~63,1%"=="" set "REQHASH="
if defined REQHASH if not "%REQHASH:~64,1%"=="" set "REQHASH="
goto :eof

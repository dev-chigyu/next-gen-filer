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
rem Fail closed: without the hash-locked requirements we must not
rem silently fall back to unverified installs.
if exist "requirements-locked.txt" goto :dist_locked_ok
echo [ERROR] requirements-locked.txt was not found.
echo Please extract the whole ZIP again. Setup was aborted for safety.
pause
exit /b 1
:dist_locked_ok
set "REQFILE=requirements-locked.txt"
set "REQARGS=--require-hashes -r requirements-locked.txt"

call :compute_reqhash
if not defined REQHASH goto :hash_error
call :sanitize_savedhash "python\.setup_done"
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
if exist "python\get-pip.py" goto :dist_run_getpip
echo.
echo [ERROR] python\get-pip.py was not found.
echo Please extract the whole ZIP again. Setup was aborted.
pause
exit /b 1
:dist_run_getpip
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
rem Record the requirements hash (no trailing newline, so set /p reads it cleanly).
rem Never write a placeholder such as "done": without a real hash the next
rem launch cannot tell setup is complete and would reinstall every time.
if not defined REQHASH goto :hash_error
<nul set /p "=%REQHASH%">"python\.setup_done"
echo.
echo Setup completed! Starting NextGenFiler...

:dist_run
if not exist "python\pythonw.exe" (
    echo [ERROR] python\pythonw.exe was not found. Please extract the whole ZIP and try again.
    pause
    exit /b 1
)
rem Catch syntax / startup errors visibly instead of pythonw vanishing.
"python\python.exe" -m py_compile "main.py" >nul 2>"startup_error.log"
if not errorlevel 1 goto :dist_launch
echo [ERROR] NextGenFiler could not start. Details:
type "startup_error.log"
pause
exit /b 1
:dist_launch
start "" "python\pythonw.exe" "main.py"
exit /b 0

rem ---------------- Source / development ----------------
:dev
echo ========================================================
echo  Embedded Python was not found. Running in SOURCE mode.
echo  System Python and a .venv will be used instead.
echo ========================================================
echo.

rem Source mode uses the hash-locked requirements built for CPython 3.12,
rem so Python 3.12 is required here (the distribution ZIP bundles its own
rem Python and does not need a system Python at all).
set "PYEXE="
py -3.12 --version >nul 2>&1
if not errorlevel 1 set "PYEXE=py -3.12"
if defined PYEXE goto :dev_check_python
where py >nul 2>&1
if not errorlevel 1 set "PYEXE=py -3"
if defined PYEXE goto :dev_check_python
where python >nul 2>&1
if not errorlevel 1 set "PYEXE=python"
if defined PYEXE goto :dev_check_python

echo [ERROR] Python 3.12 was not found on this PC.
echo Source mode requires Python 3.12. Please install it from https://www.python.org/
echo (check "Add python.exe to PATH" during installation), then try again.
echo Or use the distribution ZIP, which bundles Python and needs no install.
pause
exit /b 1

:dev_check_python
%PYEXE% -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3, 12) else 1)" >nul 2>&1
if not errorlevel 1 goto :dev_venv_setup
echo [ERROR] Source mode requires Python 3.12, but a different version was found.
echo Please install Python 3.12 from https://www.python.org/ and try again.
echo Or use the distribution ZIP, which bundles Python and needs no install.
pause
exit /b 1

:dev_venv_setup
rem Decide setup need by requirements hash, same as distribution mode.
rem .venv\.setup_done stores the SHA-256 of the requirements file used
rem for the last successful install. A .venv whose install failed (or
rem whose requirements changed) is detected and repaired on next launch
rem instead of silently starting with broken libraries.
rem Fail closed: without the hash-locked requirements we must not
rem silently fall back to unverified installs.
if exist "requirements-locked.txt" goto :dev_locked_ok
echo [ERROR] requirements-locked.txt was not found.
echo Please restore it from the repository. Setup was aborted for safety.
pause
exit /b 1
:dev_locked_ok
set "REQFILE=requirements-locked.txt"
set "REQARGS=--require-hashes -r requirements-locked.txt"
call :compute_reqhash
if not defined REQHASH goto :hash_error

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
if not defined REQHASH goto :hash_error
call :sanitize_savedhash ".venv\.setup_done"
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
rem Record the requirements hash only after a successful install.
rem Never write a placeholder such as "done" (see :dist_done).
call :compute_reqhash
if not defined REQHASH goto :hash_error
<nul set /p "=%REQHASH%">".venv\.setup_done"
echo Setup completed! Starting NextGenFiler...

:dev_run
if not exist ".venv\Scripts\pythonw.exe" (
    echo.
    echo [ERROR] .venv\Scripts\pythonw.exe was not found. The .venv may be broken.
    echo Please delete the .venv folder and run this file again.
    pause
    exit /b 1
)
rem Catch syntax / startup errors visibly instead of pythonw vanishing.
".venv\Scripts\python.exe" -m py_compile "main.py" >nul 2>"startup_error.log"
if not errorlevel 1 goto :dev_launch
echo [ERROR] NextGenFiler could not start. Details:
type "startup_error.log"
echo If this keeps happening, delete the .venv folder and run this file again.
pause
exit /b 1
:dev_launch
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
rem Reject non-hex output (e.g. a certutil error line) as well: saving it
rem would fail validation on the next launch and reinstall every time.
rem FOR /F with hex delimiters yields a token only if a non-hex
rem character is present.
if defined REQHASH for /f "delims=0123456789abcdefABCDEF" %%C in ("%REQHASH%") do set "REQHASH="
goto :eof

:sanitize_savedhash
rem Usage: call :sanitize_savedhash "path\to\.setup_done"
rem A corrupted .setup_done must not break the comparison syntax or
rem inject batch commands. The file content is validated with FINDSTR
rem BEFORE it is read into a variable, so untrusted text is never
rem expanded by the batch parser. Only an exact 64-digit hex hash is
rem kept; anything else is treated as "setup needed".
set "SAVEDHASH="
if "%~1"=="" goto :eof
if not exist "%~1" goto :eof
rem Reject the file if ANY line contains a non-hex character
rem (FINDSTR /V finds such a line). Only then is it safe to read the
rem first line into a variable and check its length.
findstr /v /r /x /c:"[0-9a-fA-F]*" "%~1" >nul 2>&1
if errorlevel 2 goto :eof
if not errorlevel 1 goto :eof
set /p SAVEDHASH=<"%~1"
if not defined SAVEDHASH goto :eof
if "%SAVEDHASH:~63,1%"=="" set "SAVEDHASH="
if defined SAVEDHASH if not "%SAVEDHASH:~64,1%"=="" set "SAVEDHASH="
goto :eof

:hash_error
rem certutil could not produce the requirements hash. Do not install
rem anything and do not write a placeholder marker: that would either
rem hide the failure or reinstall the libraries on every launch.
echo.
echo [ERROR] Could not compute the SHA-256 hash of requirements-locked.txt
echo ^(certutil failed^). Setup was aborted and NextGenFiler was not started.
echo Please extract the whole ZIP again, check that certutil.exe is
echo available, and try again.
pause
exit /b 1

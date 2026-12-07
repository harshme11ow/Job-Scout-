@echo off
setlocal
cd /d "%~dp0" || exit /b 1

if exist ".venv\Scripts\python.exe" (
    call :find_python ".venv\Scripts\python.exe" && goto launch
)
call :find_python py.exe -3 && goto launch
for /d %%D in ("%~dp0..\.scout-python\cpython-*") do (
    if exist "%%~fD\python.exe" (
        call :find_python "%%~fD\python.exe" && goto launch
    )
)
for /f "delims=" %%P in ('where.exe python.exe 2^>nul') do (
    call :find_python "%%P" && goto launch
)

echo Job Scout could not find a working Python 3.11 or newer.
echo Install Python from https://www.python.org/downloads/windows/
echo Then follow the Windows quick start in README.md and run this launcher again.
pause
exit /b 1

:launch
"%scout_python%" %scout_python_args% -m job_scout dashboard --live --open
set "scout_exit=%errorlevel%"
if not "%scout_exit%"=="0" pause
exit /b %scout_exit%

:find_python
%* -I -c "import sys; sys.exit(sys.version_info[:2] < (3, 11))" >nul 2>&1
if errorlevel 1 exit /b 1
set "scout_python=%~1"
set "scout_python_args=%~2"
exit /b 0

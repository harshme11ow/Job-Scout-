@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m job_scout dashboard --live --open
    goto done
)
where py >nul 2>&1
if not errorlevel 1 (
    py -3 -m job_scout dashboard --live --open
    goto done
)
for /d %%D in ("%~dp0..\.scout-python\cpython-*") do (
    if exist "%%~fD\python.exe" (
        "%%~fD\python.exe" -m job_scout dashboard --live --open
        goto done
    )
)
python -m job_scout dashboard --live --open
:done
if errorlevel 1 pause

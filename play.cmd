@echo off
setlocal
set "project_dir=%~dp0"
if not exist "%project_dir%.venv\Scripts\python.exe" (
  >&2 echo Python environment is missing. Run py -3.12 setup.py.
  exit /b 1
)
"%project_dir%.venv\Scripts\python.exe" "%project_dir%launch.py" %*
exit /b %ERRORLEVEL%

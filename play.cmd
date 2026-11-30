@echo off
setlocal
set "project_dir=%~dp0"
if not exist "%project_dir%.venv\Scripts\python.exe" (
  >&2 echo Python environment is missing. Follow the installation instructions in README.md.
  exit /b 1
)
"%project_dir%.venv\Scripts\python.exe" "%project_dir%launch.py" %*
exit /b %ERRORLEVEL%

@echo off
setlocal
title ACL - Enable stable updates
cd /d "%~dp0"

set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo ERROR: ACL virtual environment is missing. Run install_acl.bat first.
    pause
    exit /b 1
)

call :git_fetch_origin_main_noprompt
if errorlevel 1 (
    echo ERROR: could not fetch the promoted channel origin/main.
    pause
    exit /b 1
)

"%PY%" scripts\acl_update_gate.py --candidate origin/main --enroll
if errorlevel 1 (
    echo.
    echo Stable updates were NOT enabled. This checkout is not the promoted release.
    pause
    exit /b 1
)

if not exist "%LOCALAPPDATA%\ACL" mkdir "%LOCALAPPDATA%\ACL"
type nul > "%LOCALAPPDATA%\ACL\auto_update"
echo.
echo Stable updates enabled for origin/main.
echo Disable by deleting: %LOCALAPPDATA%\ACL\auto_update
pause
exit /b 0

REM The project repository is private: on a machine without a stored GitHub
REM login the fetch is refused. It must fail at once, never open a login window
REM or wait on the console (ACL-3211, same rules as scripts\acl_update_gate.py
REM and the dashboard's release badge). setlocal keeps these settings off the
REM rest of the launcher: GIT_TERMINAL_PROMPT=0 closes the console prompt,
REM GCM_INTERACTIVE keeps Git Credential Manager to stored logins, the askpass
REM programs are dropped and core.askPass emptied, and ssh runs in BatchMode.
REM The user's own ssh command is kept, picked the way git picks it
REM (GIT_SSH_COMMAND, then core.sshCommand); a bare GIT_SSH (plink) is left
REM alone. Delayed expansion keeps & | < > in an ssh command from being parsed.
:git_fetch_origin_main_noprompt
setlocal
set "GIT_ASKPASS="
set "SSH_ASKPASS="
set "GIT_TERMINAL_PROMPT=0"
set "GCM_INTERACTIVE=never"
set "SSH_CMD="
for /f "delims=" %%c in ('git config --get core.sshCommand 2^>nul') do set "SSH_CMD=%%c"
setlocal EnableDelayedExpansion
if defined GIT_SSH_COMMAND set "SSH_CMD=!GIT_SSH_COMMAND!"
if not defined SSH_CMD if not defined GIT_SSH set "SSH_CMD=ssh"
if defined SSH_CMD set "GIT_SSH_COMMAND=!SSH_CMD! -o BatchMode=yes"
REM The fetch has a time limit (ACL-3222): git itself would wait for ever.
.venv\Scripts\python.exe scripts\acl_git_fetch.py -c core.askPass= fetch --quiet origin main --tags
exit /b !errorlevel!

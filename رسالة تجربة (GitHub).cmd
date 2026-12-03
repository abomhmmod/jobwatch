@echo off
rem JobWatch: ask GitHub to send a Telegram test message only (no scan).
setlocal
set REPO=abomhmmod/jobwatch
set WF=jobwatch.yml
title JobWatch - test message via GitHub
where gh >nul 2>&1 || (
  echo GitHub CLI ^(gh^) is not installed. Get it from https://cli.github.com then run:  gh auth login
  pause & exit /b 1
)
echo Requesting a test message from GitHub (%REPO%) ...
gh workflow run %WF% -R %REPO% -f test_notify=true || (
  echo Request failed. If gh is not signed in, run:  gh auth login
  pause & exit /b 1
)
echo Waiting for GitHub to start the run ...
timeout /t 10 /nobreak >nul
set RUN=
for /f "usebackq delims=" %%i in (`gh run list -R %REPO% -w %WF% -L 1 --json databaseId -q ".[0].databaseId"`) do set RUN=%%i
if not defined RUN (
  echo Could not find the run. Open https://github.com/%REPO%/actions
  pause & exit /b 1
)
echo Run %RUN%:  https://github.com/%REPO%/actions/runs/%RUN%
echo.
:loop
set ST=
for /f "usebackq delims=" %%s in (`gh run view %RUN% -R %REPO% --json jobs -q ".jobs[0].status"`) do set ST=%%s
echo   %time:~0,8%   job: %ST%
if "%ST%"=="completed" goto done
timeout /t 10 /nobreak >nul
goto loop
:done
set RES=
for /f "usebackq delims=" %%c in (`gh run view %RUN% -R %REPO% --json jobs -q ".jobs[0].conclusion"`) do set RES=%%c
echo.
if "%RES%"=="success" (
  echo Done. Check Telegram for the test message.
) else (
  echo Ended with: %RES%  -  open the link above and read the red line.
)
pause

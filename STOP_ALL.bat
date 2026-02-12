@echo off
echo Stopping arb bots...

taskkill /FI "WINDOWTITLE eq ARB_MASTER" /T /F >nul 2>&1
taskkill /FI "WINDOWTITLE eq L1_PROBE" /T /F >nul 2>&1

echo Bots stopped.
pause
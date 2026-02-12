@echo off
cd /d C:\Users\shared\arb_bot

call venv\Scripts\activate

REM Start arb master
start "ARB_MASTER" cmd /k python -u arb_master_auto.py

REM Start L1 probe
start "L1_PROBE" cmd /k python -u l1_probe.py

echo Started: ARB_MASTER and L1_PROBE
echo Close the opened windows to stop, or press Ctrl+C inside them.
pause
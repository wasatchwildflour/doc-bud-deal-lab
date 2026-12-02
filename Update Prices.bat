@echo off
cd /d "%~dp0"
py thc_prices.py && start "" "thc-prices.html"
pause

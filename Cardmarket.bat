@echo off
chcp 65001 >nul
title Cockpit cartes
cd /d "%~dp0"
set "PY=python"
set "PYW=pythonw"
python -c "" >nul 2>&1 || (set "PY=py" & set "PYW=pyw")
%PY% -c "import bs4, lxml, openpyxl, numpy, scipy, pandas" >nul 2>&1
if errorlevel 1 (
  echo Python ou un module manque. Installe Python puis tape :
  echo   python -m pip install beautifulsoup4 lxml openpyxl numpy scipy pandas
  pause
  exit /b 1
)
rem Sans console : le cockpit s'arrete avec son bouton Quitter. Menu de secours : python 1_scrap_listings.py
start "" %PYW% cockpit.py %*

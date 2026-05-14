@echo off
setlocal

cd /d "%~dp0"

echo [1/3] Installing npm dependencies...
npm install
if %errorlevel% neq 0 (
    echo ERROR: npm install failed
    pause
    exit /b 1
)

echo.
echo [2/3] Verifying Python dependencies...
python -c "import fastapi, uvicorn, win32com.client, sqlite3; print('All Python deps OK')"
if %errorlevel% neq 0 (
    echo ERROR: Missing Python dependencies. Run: pip install fastapi uvicorn pywin32
    pause
    exit /b 1
)

echo.
echo [3/3] Installing Claude Code hooks...
node hooks/install.js
if %errorlevel% neq 0 (
    echo WARNING: Hook install had issues (non-fatal, Claude Code hooks may need manual setup)
)

echo.
echo ============================================
echo  Installation complete!
echo  Run start.bat to launch the desktop pet.
echo ============================================
pause

endlocal

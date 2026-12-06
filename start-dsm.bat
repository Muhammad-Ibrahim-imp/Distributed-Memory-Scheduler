@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title MARS - Memory-Aware Resource Scheduler

:menu
cls
echo ==============================================
echo       MARS - Memory-Aware Resource Scheduler
echo ==============================================
echo 1. Set up this laptop as coordinator + node
echo 2. Create a remote node key/certificate package
echo 3. Start a node from an installed package
echo 4. Create a client key/certificate package
echo 5. Configure a client from an installed package
echo 6. Exit
echo.
set "choice="
set /p "choice=Choose an option: "
if "%choice%"=="1" goto coordinator
if "%choice%"=="2" goto make_node_package
if "%choice%"=="3" goto node
if "%choice%"=="4" goto make_client_package
if "%choice%"=="5" goto client
if "%choice%"=="6" exit /b 0
goto menu

:prepare_python
where py >nul 2>nul
if errorlevel 1 (
  echo Python launcher "py" was not found. Install Python 3.12 and try again.
  exit /b 1
)
if not exist ".venv-lan\Scripts\python.exe" (
  echo Creating Python environment...
  py -3.12 -m venv .venv-lan
  if errorlevel 1 exit /b 1
)
echo Checking project dependencies...
".venv-lan\Scripts\python.exe" -m pip install -r requirements.txt pywin32
if errorlevel 1 exit /b 1
exit /b 0

:experiment_worker_settings
set "DSM_WINDOWS_NODE_LIMIT_2GIB=1"
set "NODE_CAPACITY_BYTES=1610612736"
set "NODE_COMPUTE_SLOTS=1"
set "NODE_COMPUTE_MEMORY_BYTES=67108864"
set "OPENBLAS_NUM_THREADS=1"
set "OMP_NUM_THREADS=1"
set "MKL_NUM_THREADS=1"
exit /b 0

:coordinator
call :prepare_python
if errorlevel 1 goto failed
if not exist "certs\ca.key" (
  echo Creating local TLS certificates...
  ".venv-lan\Scripts\python.exe" scripts\gen_certs.py
  if errorlevel 1 goto failed
)
if not exist "certs\nodes\node-1.pem" (
  ".venv-lan\Scripts\python.exe" scripts\gen_certs.py --issue-node node-1
  if errorlevel 1 goto failed
)
if not exist ".dsm-local.env" goto generate_credentials
for /f "usebackq tokens=1,* delims==" %%A in (".dsm-local.env") do set "%%A=%%B"
if not defined DSM_NODE_ENROLLMENT_SECRET goto generate_credentials
if not defined DSM_CLIENT_ENROLLMENT_SECRET goto generate_credentials
if not defined DSM_TOKEN_KEY goto generate_credentials
call .venv-lan\Scripts\python.exe -c "from cryptography.fernet import Fernet; import os; Fernet(os.environ['DSM_TOKEN_KEY'].encode())" 2>nul
if errorlevel 1 goto generate_credentials
goto credentials_ready

:generate_credentials
echo Generating private enrollment credentials...
for /f %%S in ('call .venv-lan\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))"') do set "NODE_SECRET=%%S"
for /f %%S in ('call .venv-lan\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))"') do set "CLIENT_SECRET=%%S"
for /f %%S in ('call .venv-lan\Scripts\python.exe -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"') do set "TOKEN_KEY=%%S"
>".dsm-local.env" echo DSM_NODE_ENROLLMENT_SECRET=%NODE_SECRET%
>>".dsm-local.env" echo DSM_CLIENT_ENROLLMENT_SECRET=%CLIENT_SECRET%
>>".dsm-local.env" echo DSM_TOKEN_KEY=%TOKEN_KEY%
for /f "usebackq tokens=1,* delims==" %%A in (".dsm-local.env") do set "%%A=%%B"

:credentials_ready
if not defined DSM_NODE_ENROLLMENT_SECRET goto failed
if not defined DSM_CLIENT_ENROLLMENT_SECRET goto failed
if not defined DSM_TOKEN_KEY goto failed

echo.
echo Opening inbound TCP port 8443 in Windows Firewall...
net session >nul 2>nul
if errorlevel 1 (
  powershell -NoProfile -Command "Start-Process -FilePath 'netsh.exe' -ArgumentList 'advfirewall firewall add rule name=DSM-Coordinator-TCP-8443 dir=in action=allow protocol=TCP localport=8443 profile=private' -Verb RunAs -Wait"
) else (
  netsh advfirewall firewall add rule name="DSM-Coordinator-TCP-8443" dir=in action=allow protocol=TCP localport=8443 profile=private
)
netsh advfirewall firewall show rule name="DSM-Coordinator-TCP-8443" >nul 2>nul
if errorlevel 1 goto firewallfailed
echo.
echo Starting coordinator and this laptop's node in separate windows...
set "DSM_CERT_DIR=certs"
set "SECURITY_PORT=8443"
set "SECURITY_HOST=0.0.0.0"
start "DSM Coordinator" /D "%~dp0" cmd /k ".venv-lan\Scripts\python.exe scripts\coordinator_main.py"
set "SECURITY_HOST=127.0.0.1"
set "DSM_TLS_SERVER_NAME=coordinator"
set "NODE_ID=node-1"
set "DSM_NODE_CERT_FILE=certs\nodes\node-1.pem"
set "DSM_NODE_KEY_FILE=certs\nodes\node-1.key"
call :experiment_worker_settings
start "DSM Local Node" /D "%~dp0" cmd /k ".venv-lan\Scripts\python.exe scripts\node_main.py"
echo.
echo Coordinator setup is running. Keep both windows open.
echo Private credentials are in .dsm-local.env. Share the node enrollment secret
echo only with trusted node machines, and the client secret only with clients.
pause
goto menu

:node
call :prepare_python
if errorlevel 1 goto failed
echo.
set "PACKAGE="
set /p "PACKAGE=Path to installed node package folder: "
if not defined PACKAGE goto failed
if not exist "%PACKAGE%\.dsm-local.env" goto missingpackage
for /f "usebackq tokens=1,* delims==" %%A in ("%PACKAGE%\.dsm-local.env") do set "%%A=%%B"
if not defined NODE_ID goto missingpackage
if not defined DSM_NODE_ENROLLMENT_SECRET goto missingpackage
if not exist "%PACKAGE%\certs\ca.pem" goto missingpackage
if not exist "%PACKAGE%\certs\nodes\%NODE_ID%.pem" goto missingpackage
if not exist "%PACKAGE%\certs\nodes\%NODE_ID%.key" goto missingpackage
if not exist "certs" mkdir certs
xcopy "%PACKAGE%\certs\*" "certs\" /e /i /y >nul
set "COORDINATOR_HOST="
set /p "COORDINATOR_HOST=Coordinator IP or host name: "
echo This laptop will register as %NODE_ID%.
if not defined COORDINATOR_HOST goto failed
if not exist "certs\ca.pem" goto missingcert
if not exist "certs\nodes\%NODE_ID%.pem" goto missingcert
if not exist "certs\nodes\%NODE_ID%.key" goto missingcert
echo Starting node %NODE_ID%...
set "DSM_CERT_DIR=certs"
set "SECURITY_HOST=%COORDINATOR_HOST%"
set "SECURITY_PORT=8443"
set "DSM_TLS_SERVER_NAME=coordinator"
set "NODE_ID=%NODE_ID%"
set "DSM_NODE_CERT_FILE=certs\nodes\%NODE_ID%.pem"
set "DSM_NODE_KEY_FILE=certs\nodes\%NODE_ID%.key"
call :experiment_worker_settings
".venv-lan\Scripts\python.exe" scripts\node_main.py
pause
goto menu

:client
call :prepare_python
if errorlevel 1 goto failed
echo.
set "PACKAGE="
set /p "PACKAGE=Path to installed client package folder: "
if not defined PACKAGE goto failed
if not exist "%PACKAGE%\.dsm-local.env" goto missingpackage
for /f "usebackq tokens=1,* delims==" %%A in ("%PACKAGE%\.dsm-local.env") do set "%%A=%%B"
if not defined DSM_CLIENT_ENROLLMENT_SECRET goto missingpackage
if not exist "%PACKAGE%\certs\ca.pem" goto missingpackage
if not exist "%PACKAGE%\certs\client.pem" goto missingpackage
if not exist "%PACKAGE%\certs\client.key" goto missingpackage
if not exist "certs" mkdir certs
xcopy "%PACKAGE%\certs\*" "certs\" /e /i /y >nul
if not exist "certs\ca.pem" goto missingclientcert
if not exist "certs\client.pem" goto missingclientcert
if not exist "certs\client.key" goto missingclientcert
set "DSM_CERT_DIR=certs"
set "DSM_TLS_SERVER_NAME=coordinator"
set "OPENBLAS_NUM_THREADS=1"
set "OMP_NUM_THREADS=1"
set "MKL_NUM_THREADS=1"
echo Client environment configured for this command window.
echo Run your DSM client or benchmark here. Coordinator port is TCP 8443.
cmd /k "call .venv-lan\Scripts\activate.bat"
goto menu

:make_node_package
call :prepare_python
if errorlevel 1 goto failed
if not exist ".dsm-local.env" goto coordinatorfirst
for /f "usebackq tokens=1,* delims==" %%A in (".dsm-local.env") do set "%%A=%%B"
if not defined DSM_NODE_ENROLLMENT_SECRET goto coordinatorfirst
if not exist "certs\ca.key" goto coordinatorfirst
set "NODE_ID=node-%RANDOM%-%RANDOM%"
".venv-lan\Scripts\python.exe" scripts\gen_certs.py --issue-node %NODE_ID%
if errorlevel 1 goto failed
mkdir "setup-packages\%NODE_ID%\certs\nodes" 2>nul
copy /y "certs\ca.pem" "setup-packages\%NODE_ID%\certs\ca.pem" >nul
copy /y "certs\nodes\%NODE_ID%.pem" "setup-packages\%NODE_ID%\certs\nodes\%NODE_ID%.pem" >nul
copy /y "certs\nodes\%NODE_ID%.key" "setup-packages\%NODE_ID%\certs\nodes\%NODE_ID%.key" >nul
>"setup-packages\%NODE_ID%\.dsm-local.env" echo NODE_ID=%NODE_ID%
>>"setup-packages\%NODE_ID%\.dsm-local.env" echo DSM_NODE_ENROLLMENT_SECRET=%DSM_NODE_ENROLLMENT_SECRET%
echo.
echo Node package created: setup-packages\%NODE_ID%
echo Copy that folder securely to the node laptop, then choose option 3 there.
pause
goto menu

:make_client_package
call :prepare_python
if errorlevel 1 goto failed
if not exist ".dsm-local.env" goto coordinatorfirst
for /f "usebackq tokens=1,* delims==" %%A in (".dsm-local.env") do set "%%A=%%B"
if not defined DSM_CLIENT_ENROLLMENT_SECRET goto coordinatorfirst
if not exist "certs\client.key" goto coordinatorfirst
mkdir "setup-packages\client\certs" 2>nul
copy /y "certs\ca.pem" "setup-packages\client\certs\ca.pem" >nul
copy /y "certs\client.pem" "setup-packages\client\certs\client.pem" >nul
copy /y "certs\client.key" "setup-packages\client\certs\client.key" >nul
>"setup-packages\client\.dsm-local.env" echo DSM_CLIENT_ENROLLMENT_SECRET=%DSM_CLIENT_ENROLLMENT_SECRET%
echo.
echo Client package created: setup-packages\client
echo Copy that folder securely to the client laptop, then choose option 5 there.
pause
goto menu

:coordinatorfirst
echo Run option 1 on the coordinator first to create its CA, certificates, and secrets.
pause
goto menu

:missingpackage
echo Package is incomplete or its .dsm-local.env is missing. Copy the complete
echo package folder created by the coordinator, then try again.
pause
goto menu

:firewallfailed
echo Windows did not create the TCP 8443 firewall rule. Run this file as
echo administrator and allow the firewall change, then try coordinator setup again.
pause
goto menu

:missingcert
echo Missing node certificates. Ask the coordinator operator to issue a unique
echo certificate with: python scripts\gen_certs.py --issue-node %NODE_ID%
echo Then securely copy that node's .pem and .key plus certs\ca.pem into this repo's certs folder.
pause
goto menu

:missingclientcert
echo Missing client certificates. Securely copy certs\ca.pem, certs\client.pem,
echo and certs\client.key from the coordinator setup into this repo's certs folder.
pause
goto menu

:failed
echo Setup failed. Check the error above, then try again.
pause
goto menu

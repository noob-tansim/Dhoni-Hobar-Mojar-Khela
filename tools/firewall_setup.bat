@echo off
rem ===========================================================================
rem  tools\firewall_setup.bat - open the game ports in Windows Defender Firewall
rem
rem  Usage (right-click -> "Run as administrator", or from an elevated prompt):
rem     firewall_setup.bat            add the rules: TCP 5050 (game) + UDP 5051 (discovery)
rem     firewall_setup.bat remove     delete the rules again
rem     firewall_setup.bat show       list the rules and the network profile (no admin needed)
rem
rem  Only the SERVER laptop needs this. The rules apply to the PRIVATE network
rem  profile, so also set the Wi-Fi / hotspot network to "Private":
rem  Settings -> Network and internet -> Wi-Fi -> (your network) -> Private.
rem  A server started with another --port needs its own rule (edit the ports below).
rem ===========================================================================
setlocal
set "TCP_PORT=5050"
set "UDP_PORT=5051"
set "RULE_TCP=Dhoni Hobar TCP 5050"
set "RULE_UDP=Dhoni Hobar UDP 5051"
set "RC=0"
set "ACTION=%~1"
if "%ACTION%"=="" set "ACTION=add"

if /i "%ACTION%"=="show" goto :show
if /i "%ACTION%"=="add" goto :checkadmin
if /i "%ACTION%"=="remove" goto :checkadmin
goto :usage

:checkadmin
rem "net session" succeeds only in an elevated (Administrator) prompt
net session >nul 2>&1
if errorlevel 1 goto :notadmin
if /i "%ACTION%"=="remove" goto :remove

echo Adding Windows Firewall rules for the PRIVATE profile ...
rem delete first, so running the script twice never creates duplicate rules
netsh advfirewall firewall delete rule name="%RULE_TCP%" >nul 2>&1
netsh advfirewall firewall delete rule name="%RULE_UDP%" >nul 2>&1
netsh advfirewall firewall add rule name="%RULE_TCP%" dir=in action=allow protocol=TCP localport=%TCP_PORT% profile=private description="Dhoni Hobar Mojar Khela - game server"
if errorlevel 1 goto :failed
netsh advfirewall firewall add rule name="%RULE_UDP%" dir=in action=allow protocol=UDP localport=%UDP_PORT% profile=private description="Dhoni Hobar Mojar Khela - LAN discovery"
if errorlevel 1 goto :failed
echo.
echo Done: incoming TCP %TCP_PORT% and UDP %UDP_PORT% are allowed on PRIVATE networks.
echo Next: make sure the network profile below says Private, then run  python server.py
goto :profile

:remove
echo Removing the Dhoni firewall rules ...
netsh advfirewall firewall delete rule name="%RULE_TCP%"
netsh advfirewall firewall delete rule name="%RULE_UDP%"
echo Done.
goto :end

:show
echo Firewall rules:
netsh advfirewall firewall show rule name="%RULE_TCP%"
netsh advfirewall firewall show rule name="%RULE_UDP%"
goto :profile

:profile
echo.
echo Network profile of each adapter (the server PC should be Private):
powershell -NoProfile -Command "Get-NetConnectionProfile | Format-Table -AutoSize InterfaceAlias,Name,NetworkCategory"
goto :end

:notadmin
echo.
echo  [!] Administrator rights are needed to change the firewall.
echo      Right-click firewall_setup.bat and choose "Run as administrator",
echo      or open "Terminal (Admin)" and run:  tools\firewall_setup.bat %ACTION%
echo.
echo      Without admin rights: when Windows asks the first time you run
echo      "python server.py", tick "Private networks" and click "Allow access".
echo      Check the current state with:  tools\firewall_setup.bat show
set "RC=1"
goto :end

:failed
echo.
echo  [!] netsh failed - see its message above.
set "RC=2"
goto :end

:usage
echo Usage: firewall_setup.bat [add ^| remove ^| show]
echo    add     (default) allow TCP %TCP_PORT% and UDP %UDP_PORT% on Private networks - needs Administrator
echo    remove  delete those rules - needs Administrator
echo    show    list the rules and the network profile
set "RC=3"
goto :end

:end
rem keep the window open when the script was started by double-click / "Run as administrator"
echo %cmdcmdline% | find /i "%~nx0" >nul && pause
endlocal & exit /b %RC%

@echo off
rem Builds EchoEventLog.dll (the network-message logger) and copies it to ..\app\plugins.
rem Needs: Visual Studio 2022 Build Tools with the C++ workload (set VCVARS if it is installed elsewhere).
rem Detours (Microsoft, MIT licence) is in ..\third_party\detours.
setlocal
set HERE=%~dp0
if "%VCVARS%"=="" set VCVARS=C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat
call "%VCVARS%" >nul
if errorlevel 1 (echo Could not find the Visual Studio C++ tools - set VCVARS to vcvars64.bat & exit /b 1)
pushd "%HERE%event_log"
cl /nologo /O2 /EHsc /LD /MT /std:c++17 /I"%HERE%..\third_party\detours\include" echo_event_log.cpp /link /DEF:echo_event_log.def /OUT:EchoEventLog.dll "%HERE%..\third_party\detours\lib\x64\detours.lib" user32.lib
if errorlevel 1 (popd & exit /b 1)
copy /y EchoEventLog.dll "%HERE%..\app\plugins\EchoEventLog.dll" >nul
echo Built and copied to app\plugins\EchoEventLog.dll
del /q EchoEventLog.exp EchoEventLog.lib echo_event_log.obj 2>nul
popd

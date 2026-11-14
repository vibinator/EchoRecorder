@echo off
rem Builds EchoCombatSessionStats.dll (adds per-player combat stats to the game's /session API) and copies it to ..\app\plugins.
rem Needs: Visual Studio 2022 Build Tools with the C++ workload (set VCVARS if it is installed elsewhere).
rem Detours (Microsoft, MIT licence) is in ..\third_party\detours.
rem Written 2026-11-14 on the same pattern as build_event_log.bat; not yet run (no C++ tools on the PC it was written on).
setlocal
set HERE=%~dp0
if "%VCVARS%"=="" set VCVARS=C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat
call "%VCVARS%" >nul
if errorlevel 1 (echo Could not find the Visual Studio C++ tools - set VCVARS to vcvars64.bat & exit /b 1)
pushd "%HERE%combat_api_stats_dll"
cl /nologo /O2 /EHsc /LD /MT /std:c++17 /I"%HERE%..\third_party\detours\include" combat_session_stats.cpp /link /DEF:EchoCombatSessionStats.def /OUT:EchoCombatSessionStats.dll "%HERE%..\third_party\detours\lib\x64\detours.lib" user32.lib
if errorlevel 1 (popd & exit /b 1)
copy /y EchoCombatSessionStats.dll "%HERE%..\app\plugins\EchoCombatSessionStats.dll" >nul
echo Built and copied to app\plugins\EchoCombatSessionStats.dll
del /q EchoCombatSessionStats.exp EchoCombatSessionStats.lib combat_session_stats.obj 2>nul
popd

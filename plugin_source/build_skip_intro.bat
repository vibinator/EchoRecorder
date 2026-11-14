@echo off
rem Builds SkipIntro.dll (plays the start-up logos 40x faster) and copies it to ..\app\plugins.
rem Needs: Visual Studio 2022 Build Tools (or newer) with the C++ workload (set VCVARS if it is installed elsewhere).
rem Detours (Microsoft, MIT licence) is in ..\third_party\detours. Add /DECHOCOMBAT_LOG to the cl line for a build that
rem writes <game>\_local\echoCombatBetaLogs\SkipIntro.log (the shipped DLL is built without it).
rem Written 2026-11-14; not yet run (no C++ tools on the PC it was written on).
setlocal
set HERE=%~dp0
if "%VCVARS%"=="" set VCVARS=C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat
call "%VCVARS%" >nul
if errorlevel 1 (echo Could not find the Visual Studio C++ tools - set VCVARS to vcvars64.bat & exit /b 1)
pushd "%HERE%skip_intro"
cl /nologo /O2 /EHsc /LD /MT /std:c++17 /I"%HERE%..\third_party\detours\include" skipintro.cpp /link /OUT:SkipIntro.dll "%HERE%..\third_party\detours\lib\x64\detours.lib"
if errorlevel 1 (popd & exit /b 1)
copy /y SkipIntro.dll "%HERE%..\app\plugins\SkipIntro.dll" >nul
echo Built and copied to app\plugins\SkipIntro.dll
del /q SkipIntro.exp SkipIntro.lib skipintro.obj 2>nul
popd

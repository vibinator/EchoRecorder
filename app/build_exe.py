"""Builds the standalone Windows program:  python build_exe.py   ->  dist/APICaptureGUI.exe

Needs (on the build PC only):  pip install pyinstaller psutil requests simpleobsws
The .exe carries its own Python, tkinter, psutil, requests, simpleobsws, combat_stream_service.py, the plugin DLLs, the
helper script, the decoder and the reference lists. Nothing has to be installed on the PC that runs it: double-click it.
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)  # outputs go to <project>/dist
subprocess.run([sys.executable, os.path.join(HERE, "build_bundle.py")], check=True)  # dist/APICaptureGUI.py
work = os.path.join(PROJECT, "build", "exe")
subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--onefile", "--windowed", "--name", "APICaptureGUI",
                "--distpath", os.path.join(PROJECT, "dist"), "--workpath", work, "--specpath", work,
                os.path.join(PROJECT, "dist", "APICaptureGUI.py")], check=True)
print("built", os.path.join(PROJECT, "dist", "APICaptureGUI.exe"))

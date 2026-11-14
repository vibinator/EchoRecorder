"""Diagnostic: start the game suspended, queue LoadLibraryW APCs for the given DLLs, resume. Prints the pid.
usage: python inject_test.py <port> <dll> [<dll> ...]   (no match is joined)"""
import ctypes
import os
import sys
from ctypes import wintypes

EXE = r"C:\Program Files\Meta Horizon\Software\Software\pc-latest\ready-at-dawn-echo-arena\bin\win10\echovr.exe"
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.VirtualAllocEx.restype = ctypes.c_void_p
k32.VirtualAllocEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD, wintypes.DWORD]
k32.WriteProcessMemory.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
                                   ctypes.POINTER(ctypes.c_size_t)]
k32.GetProcAddress.restype = ctypes.c_void_p
k32.GetProcAddress.argtypes = [wintypes.HMODULE, ctypes.c_char_p]
k32.GetModuleHandleW.restype = wintypes.HMODULE
k32.QueueUserAPC.argtypes = [ctypes.c_void_p, wintypes.HANDLE, ctypes.c_size_t]


class SI(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD)] + [(f"p{i}", ctypes.c_void_p) for i in range(17)]


class PI(ctypes.Structure):
    _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE), ("pid", wintypes.DWORD),
                ("tid", wintypes.DWORD)]


port, dlls = sys.argv[1], sys.argv[2:]
si, pi = SI(), PI()
si.cb = ctypes.sizeof(si)
cmd = ctypes.create_unicode_buffer(f'"{EXE}" -spectatorstream echo_combat -noovr -httpport {port}')
assert k32.CreateProcessW(EXE, cmd, None, None, False, 0x4, None, os.path.dirname(EXE), ctypes.byref(si), ctypes.byref(pi))
ll = k32.GetProcAddress(k32.GetModuleHandleW("kernel32.dll"), b"LoadLibraryW")
for d in dlls:
    b = (d + "\0").encode("utf-16-le")
    r = k32.VirtualAllocEx(pi.hProcess, None, len(b), 0x3000, 4)
    n = ctypes.c_size_t()
    assert k32.WriteProcessMemory(pi.hProcess, r, b, len(b), ctypes.byref(n))
    assert k32.QueueUserAPC(ll, pi.hThread, r)
k32.ResumeThread(pi.hThread)
print(pi.pid)

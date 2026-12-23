"""Time a Windows PyInstaller one-file build without modifying the executable.

Usage: .venv313/Scripts/python.exe tools/benchmark_startup.py dist/OttiskPhoto.exe
All columns are milliseconds from Popen. Child creation includes extraction and
security scanning. WM_NULL is a responsiveness proxy, not a paint completion event.
"""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import win32con
import win32gui
import win32process


class ProcessEntry(ctypes.Structure):
    _fields_ = [
        ('size', wintypes.DWORD), ('usage', wintypes.DWORD), ('pid', wintypes.DWORD),
        ('heap', ctypes.c_size_t), ('module', wintypes.DWORD), ('threads', wintypes.DWORD),
        ('parent', wintypes.DWORD), ('priority', wintypes.LONG), ('flags', wintypes.DWORD),
        ('name', wintypes.WCHAR * 260),
    ]


kernel = ctypes.WinDLL('kernel32', use_last_error=True)
kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE


def child_pid(parent, filename):
    handle = wintypes.HANDLE(kernel.CreateToolhelp32Snapshot(2, 0))
    if handle.value == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    entry = ProcessEntry(ctypes.sizeof(ProcessEntry))
    try:
        ok = kernel.Process32FirstW(handle, ctypes.byref(entry))
        while ok:
            if entry.parent == parent and entry.name.casefold() == filename.casefold():
                return entry.pid
            ok = kernel.Process32NextW(handle, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(handle)


def measure(exe, folder):
    env = dict(os.environ, OTTISK_PHOTO_PREFERENCES=str(folder / 'prefs.json'))
    env.pop('OTTISK_PHOTO_SESSION', None)
    start = time.perf_counter()
    process = subprocess.Popen([exe], env=env)

    def elapsed():
        return round((time.perf_counter() - start) * 1000)

    while not (pid := child_pid(process.pid, exe.name)):
        if elapsed() > 60000 or process.poll() is not None:
            raise TimeoutError('No PyInstaller child process')
        time.sleep(.01)
    unpack = elapsed()
    windows = []

    def check(hwnd, _):
        if (win32gui.IsWindowVisible(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1] == pid
                and win32gui.GetClassName(hwnd) == 'TkTopLevel' and win32gui.GetWindowText(hwnd)):
            windows.append(hwnd)

    while not windows:
        if elapsed() > 90000 or process.poll() is not None:
            raise TimeoutError('No visible Tk window')
        win32gui.EnumWindows(check, None)
        if not windows:
            time.sleep(.005)
    visible = elapsed()
    hwnd = windows[0]
    try:
        win32gui.SendMessageTimeout(hwnd, win32con.WM_NULL, 0, 0, win32con.SMTO_ABORTIFHUNG, 10000)
        responsive = elapsed()
        time.sleep(2)
    finally:
        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        process.wait(30)
    if process.returncode or not (folder / 'prefs.session.json').exists():
        raise RuntimeError('Application did not close cleanly')
    return unpack, visible, responsive


if __name__ == '__main__':
    executable = Path(sys.argv[1]).resolve(strict=True)
    print('run profile child_ms visible_ms responsive_ms')
    for index in range(3):
        with tempfile.TemporaryDirectory() as directory:
            for phase in ('clean', 'repeat'):
                print(index + 1, phase, *measure(executable, Path(directory)), flush=True)

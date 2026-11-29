"""Reliable file leases for output jobs, independent of projects and Tk.

Windows denies writes/deletion until the last reader finishes. The same source
path/cache key is reused, so queued copies do not allocate full image copies.
"""
import os
from pathlib import Path


class OutputCancelled(Exception):
    pass


def check_output_cancelled(event):
    if event is not None and event.is_set(): raise OutputCancelled()


def background_priority():
    """Active Tk/preview work keeps normal scheduling priority on Windows."""
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        api=ctypes.WinDLL('kernel32',use_last_error=True)
        api.GetCurrentThread.restype=wintypes.HANDLE
        api.SetThreadPriority.argtypes=[wintypes.HANDLE,ctypes.c_int]
        api.SetThreadPriority(api.GetCurrentThread(),-1)


class SourceLease:
    def __init__(self, photos, paths=()):
        self.handles = []
        self.identities = {}
        try:
            for path in dict.fromkeys([*(p.path.resolve() for p in photos),*(Path(p).resolve() for p in paths)]):
                if os.name == 'nt':
                    import win32file, win32con
                    handle = win32file.CreateFile(str(path), win32con.GENERIC_READ,
                        win32con.FILE_SHARE_READ, None, win32con.OPEN_EXISTING,
                        win32con.FILE_ATTRIBUTE_NORMAL, None)
                else:
                    handle = path.open('rb')
                self.handles.append(handle)
                stat = path.stat()
                self.identities[path] = (stat.st_size, stat.st_mtime_ns, stat.st_ino)
        except Exception:
            self.close()
            raise

    def verify(self):
        for path, expected in self.identities.items():
            stat = path.stat()
            if (stat.st_size, stat.st_mtime_ns, stat.st_ino) != expected:
                raise OSError('Исходный файл изменён / Source file changed: ' + str(path))

    def close(self):
        for handle in self.handles:
            handle.Close() if hasattr(handle, 'Close') else handle.close()
        self.handles.clear()

    def __enter__(self): return self
    def __exit__(self, *_): self.close()

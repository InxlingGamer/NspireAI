"""OS-owned advisory lock: released even if the bridge crashes.

Keep the file in place: unlinking a locked file permits two Unix owners.
"""
import os
from pathlib import Path

USB_MUTEX_NAME = r"Global\NspireAI-USB"
USB_BUSY = "Another NspireAI is using the calculator"
ERROR_ACCESS_DENIED = 5
WAIT_OBJECT_0 = 0
WAIT_ABANDONED = 0x80
WAIT_TIMEOUT = 0x102


class UsbMutex:
    """Windows USB ownership shared by all profiles and sessions."""

    def __init__(self, kernel=None):
        self.handle = None
        if kernel is None and os.name != "nt":
            return
        import ctypes
        from ctypes import wintypes

        self.kernel = kernel if kernel is not None else ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
        self.kernel.CreateMutexW.restype = wintypes.HANDLE
        self.kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        self.kernel.WaitForSingleObject.restype = wintypes.DWORD
        self.kernel.ReleaseMutex.argtypes = self.kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        self.kernel.ReleaseMutex.restype = self.kernel.CloseHandle.restype = wintypes.BOOL
        handle = self.kernel.CreateMutexW(None, False, USB_MUTEX_NAME)
        if not handle:
            error = ctypes.get_last_error()
            if error == ERROR_ACCESS_DENIED:
                raise BlockingIOError(USB_BUSY)
            raise ctypes.WinError(error)
        result = self.kernel.WaitForSingleObject(handle, 0)
        if result == WAIT_TIMEOUT:
            self.kernel.CloseHandle(handle)
            raise BlockingIOError(USB_BUSY)
        if result not in (WAIT_OBJECT_0, WAIT_ABANDONED):
            error = ctypes.get_last_error()
            self.kernel.CloseHandle(handle)
            raise ctypes.WinError(error)
        self.handle = handle

    def __enter__(self):
        return self

    def __exit__(self, *args):
        if self.handle is not None:
            self.kernel.ReleaseMutex(self.handle)
            self.kernel.CloseHandle(self.handle)
            self.handle = None


class InstanceLock:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = path.open("a+b")
        self.handle.seek(0, 2)
        if self.handle.tell() == 0:
            self.handle.write(b"0")
            self.handle.flush()
        self.handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.handle.close()
            raise BlockingIOError("another bridge already owns the USB session") from exc

    def close(self):
        if not self.handle.closed:
            self.handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
            self.handle.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

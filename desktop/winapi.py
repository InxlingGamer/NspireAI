"""Small Win32 helpers (ctypes): who owns a listening port, wait for a process.

Nothing here terminates a process: the app never kills the bridge.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import socket
import struct

SYNCHRONIZE = 0x00100000
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
WAIT_OBJECT_0 = 0
STILL_ACTIVE = 259
TCP_TABLE_OWNER_PID_LISTENER = 3
MIB_TCP_STATE_LISTEN = 2

if os.name == "nt":
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    iphlpapi.GetExtendedTcpTable.argtypes = (ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL,
                                             wintypes.ULONG, ctypes.c_int, wintypes.ULONG)
    iphlpapi.GetExtendedTcpTable.restype = wintypes.DWORD


def listening_pid(port: int) -> int | None:
    """The process that listens on 127.0.0.1/0.0.0.0:<port> (IPv4), or None."""
    size = wintypes.DWORD(0)
    iphlpapi.GetExtendedTcpTable(None, ctypes.byref(size), False, socket.AF_INET,
                                 TCP_TABLE_OWNER_PID_LISTENER, 0)
    for _ in range(3):
        buffer = ctypes.create_string_buffer(size.value + 4096)
        size = wintypes.DWORD(len(buffer))
        result = iphlpapi.GetExtendedTcpTable(buffer, ctypes.byref(size), False, socket.AF_INET,
                                              TCP_TABLE_OWNER_PID_LISTENER, 0)
        if result == 0:
            break
        if result != 122:  # ERROR_INSUFFICIENT_BUFFER: the table grew, retry
            return None
    else:
        return None
    raw = buffer.raw
    (count,) = struct.unpack_from("<I", raw, 0)
    for i in range(count):
        # MIB_TCPROW_OWNER_PID: state, local addr, local port, remote addr, remote port, pid
        state, _laddr, lport, _raddr, _rport, pid = struct.unpack_from("<IIIIII", raw, 4 + 24 * i)
        if state == MIB_TCP_STATE_LISTEN and socket.ntohs(lport & 0xFFFF) == port:
            return pid
    return None


class ProcessHandle:
    """A held handle: the pid cannot be reused while we hold it."""

    def __init__(self, pid: int):
        self.pid = pid
        self.handle = kernel32.OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not self.handle:
            raise OSError(ctypes.get_last_error(), f"cannot open process {pid}")

    def wait(self, seconds: float) -> bool:
        """True when the process has exited within the time."""
        return kernel32.WaitForSingleObject(self.handle, int(seconds * 1000)) == WAIT_OBJECT_0

    def alive(self) -> bool:
        return not self.wait(0)

    def creation_time(self) -> int:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel32.GetProcessTimes(self.handle, *map(ctypes.byref, times)):
            return 0
        return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime

    def close(self):
        if self.handle:
            kernel32.CloseHandle(self.handle)
            self.handle = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def __del__(self):
        self.close()


def process_alive(pid: int, created: int | None = None) -> bool:
    """Is <pid> running, and (if given) is it the same process (creation time)?"""
    try:
        with ProcessHandle(pid) as process:
            return process.alive() and (created is None or process.creation_time() == created)
    except OSError:
        return False


def process_names() -> list[str]:
    """Executable names of all running processes (Toolhelp snapshot)."""
    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_void_p), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]
    TH32CS_SNAPPROCESS = 2
    ERROR_NO_MORE_FILES = 18
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    for name in ("Process32FirstW", "Process32NextW"):
        getattr(kernel32, name).argtypes = (wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
        getattr(kernel32, name).restype = wintypes.BOOL
    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot in (None, 0, ctypes.c_void_p(-1).value):
        raise OSError(ctypes.get_last_error(), "process snapshot failed")
    names = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            names.append(entry.szExeFile)
            ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        # The list must be complete (the Student Software check relies on it).
        if ctypes.get_last_error() != ERROR_NO_MORE_FILES or not names:
            raise OSError(ctypes.get_last_error(), "process list incomplete")
    finally:
        kernel32.CloseHandle(snapshot)
    return names


def recycle(path: str) -> bool:
    """Move a file or folder to the Recycle Bin (no dialogs). True on success."""
    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]
    FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 3, 4, 0x10, 0x40, 0x400
    operation = SHFILEOPSTRUCTW(None, FO_DELETE, os.path.abspath(path) + "\0", None,
                                FOF_SILENT | FOF_NOCONFIRMATION | FOF_ALLOWUNDO | FOF_NOERRORUI, False, None, None)
    result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(operation))
    return result == 0 and not operation.fAnyOperationsAborted

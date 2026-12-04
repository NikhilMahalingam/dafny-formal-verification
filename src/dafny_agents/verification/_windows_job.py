"""Use a Windows job object to stop Dafny and its solver children together."""

import ctypes
from ctypes import wintypes


_kernel = ctypes.WinDLL("kernel32", use_last_error=True)


def _bind(name, return_type, *argument_types):
    function = getattr(_kernel, name)
    function.restype = return_type
    function.argtypes = argument_types
    return function


_create_job = _bind("CreateJobObjectW", wintypes.HANDLE, ctypes.c_void_p, wintypes.LPCWSTR)
_open_process = _bind("OpenProcess", wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_assign = _bind("AssignProcessToJobObject", wintypes.BOOL, wintypes.HANDLE, wintypes.HANDLE)
_terminate = _bind("TerminateJobObject", wintypes.BOOL, wintypes.HANDLE, wintypes.UINT)
_close = _bind("CloseHandle", wintypes.BOOL, wintypes.HANDLE)

_PROCESS_TERMINATE = 0x0001
_PROCESS_SET_QUOTA = 0x0100


class WindowsJob:
    def __init__(self, pid: int) -> None:
        self._handle = _create_job(None, None)
        if not self._handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            process = _open_process(_PROCESS_TERMINATE | _PROCESS_SET_QUOTA, False, pid)
            if not process:
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                if not _assign(self._handle, process):
                    raise ctypes.WinError(ctypes.get_last_error())
            finally:
                _close(process)
        except BaseException:
            self.close()
            raise

    def terminate(self) -> None:
        if not _terminate(self._handle, 1):
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self) -> None:
        _close(self._handle)

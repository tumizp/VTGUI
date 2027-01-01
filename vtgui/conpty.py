"""Windows pseudo console wrapper backed by pywinpty (ConPTY backend)."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import subprocess
import threading

WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 0x102
INFINITE = 0xFFFFFFFF
PROCESS_ALL_ACCESS = 0x001FFFFF


def available() -> bool:
    if os.name != "nt":
        return False
    try:
        import winpty  # noqa: F401
        return True
    except (ImportError, OSError):
        return False


class ConPtyProcess:
    """Popen-like handle around winpty's ConPTY process."""

    _kernel = None

    @classmethod
    def _k32(cls):
        if cls._kernel is None:
            api = ctypes.WinDLL("kernel32", use_last_error=True)
            api.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            api.OpenProcess.restype = wintypes.HANDLE
            api.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            api.WaitForSingleObject.restype = wintypes.DWORD
            api.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            api.GetExitCodeProcess.restype = wintypes.BOOL
            api.CloseHandle.argtypes = [wintypes.HANDLE]
            api.CloseHandle.restype = wintypes.BOOL
            cls._kernel = api
        return cls._kernel

    def __init__(self, appname: str, cmdline: str, cwd: str, env: dict[str, str],
                 cols: int = 120, rows: int = 30, group=None):
        from winpty import Backend, PTY, PtyProcess

        self._closed = False
        self._wait_lock = threading.Lock()
        self._input_lock = threading.Lock()
        self._returncode = None
        self._handle = None
        self._popen = None
        self.pid = 0
        self._argv0 = appname
        self.args = cmdline
        cols, rows = max(20, int(cols)), max(5, int(rows))
        pty = PTY(cols, rows, backend=Backend.ConPTY)
        env_block = "\0".join(f"{key}={value}" for key, value in env.items()) + "\0"
        if not pty.spawn(appname, cwd=cwd, env=env_block, cmdline=cmdline):
            raise OSError(f"无法启动伪终端进程：{appname}")
        self._pty = pty
        self._proc = PtyProcess(pty)
        self.pid = int(self._proc.pid or pty.pid or 0)
        if self.pid:
            try:
                self._handle = self._k32().OpenProcess(PROCESS_ALL_ACCESS, False, self.pid)
            except OSError:
                self._handle = None
        if group is not None:
            if not self._handle:
                raise OSError("无法打开子进程句柄以加入任务组。")
            try:
                group.assign(self)
            except Exception:
                self.close()
                raise

    def poll(self):
        with self._wait_lock:
            if self._returncode is not None:
                return self._returncode
            if self._handle:
                api = self._k32()
                if api.WaitForSingleObject(self._handle, 0) != WAIT_OBJECT_0:
                    return None
                code = wintypes.DWORD(0)
                if api.GetExitCodeProcess(self._handle, ctypes.byref(code)):
                    self._returncode = int(code.value)
                    return self._returncode
            if self._proc is not None:
                try:
                    if self._proc.isalive():
                        return None
                    self._returncode = self._proc.exitstatus
                    if self._returncode is None:
                        self._returncode = 0
                    return self._returncode
                except Exception:
                    return self._returncode
            return self._returncode

    def wait(self, timeout=None):
        if timeout is not None and timeout <= 0:
            code = self.poll()
            if code is None:
                raise subprocess.TimeoutExpired(self.args, timeout)
            return code
        if self._handle:
            api = self._k32()
            milliseconds = INFINITE if timeout is None else max(0, int(timeout * 1000))
            result = api.WaitForSingleObject(self._handle, milliseconds)
            if result == WAIT_TIMEOUT:
                raise subprocess.TimeoutExpired(self.args, timeout)
            if result == WAIT_OBJECT_0:
                with self._wait_lock:
                    if self._returncode is None:
                        code = wintypes.DWORD(0)
                        if api.GetExitCodeProcess(self._handle, ctypes.byref(code)):
                            self._returncode = int(code.value)
                return self.poll()
        # Fallback polling loop.
        import time
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            code = self.poll()
            if code is not None:
                return code
            if deadline is not None and time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(self.args, timeout)
            time.sleep(0.05)

    def read(self, size: int = 8192) -> bytes:
        try:
            data = self._proc.read(size)
        except EOFError:
            return b""
        if not data:
            return b""
        return data.encode("utf-8", errors="replace")

    def write_input(self, text: str):
        with self._input_lock:
            if self._closed or not self._proc:
                raise OSError("伪终端输入已关闭。")
            self._proc.write(text)

    def resize(self, cols: int, rows: int):
        if self._closed or not self._proc:
            return
        try:
            self._proc.setwinsize(max(5, int(rows)), max(20, int(cols)))
        except Exception:
            pass

    def close_pty(self):
        # pywinpty releases its pseudo console when the process handle/object closes.
        pass

    def close(self):
        if self._closed:
            return
        self._closed = True
        proc, self._proc = self._proc, None
        if proc is not None:
            try:
                proc.close(force=True)
            except Exception:
                pass
        with self._wait_lock:
            handle, self._handle = self._handle, None
            if handle:
                try:
                    self._k32().CloseHandle(handle)
                except Exception:
                    pass

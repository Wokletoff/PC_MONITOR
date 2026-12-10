"""Доступ к событиям Present активного окна X11."""
import ctypes
from pathlib import Path


class Frame(ctypes.Structure):
    _fields_ = [("time", ctypes.c_uint64), ("duration", ctypes.c_uint64)]


class Batch(ctypes.Structure):
    _fields_ = [("event", ctypes.c_uint32), ("pid", ctypes.c_uint32), ("count", ctypes.c_uint32),
                ("title", ctypes.c_char * 516), ("frames", Frame * 128)]


class X11Present:
    def __init__(self):
        path = Path(__file__).resolve().parent / "build" / "pcmonitor-frames" / "libpcmonitor_x11.so"
        if not path.is_file():
            raise OSError("соберите модуль через bash setup_linux.sh --fps")
        library = ctypes.CDLL(str(path))
        open_connection = library.pcmonitor_x11_open
        open_connection.argtypes = [ctypes.POINTER(ctypes.c_int)]
        open_connection.restype = ctypes.c_void_p
        self._poll = library.pcmonitor_x11_poll
        self._poll.argtypes = [ctypes.c_void_p, ctypes.POINTER(Batch)]
        self._poll.restype = ctypes.c_int
        self._close = library.pcmonitor_x11_close
        self._close.argtypes = [ctypes.c_void_p]
        self._close.restype = None
        self._batch = Batch()
        fd = ctypes.c_int()
        self._connection = open_connection(ctypes.byref(fd))
        if not self._connection:
            raise OSError("сервер X11 не предоставил доступ к Present")
        self.fd = fd.value

    def close(self):
        self._close(self._connection)

    @property
    def event_id(self):
        return self._batch.event

    @property
    def pid(self):
        return self._batch.pid

    @property
    def title(self):
        title = self._batch.title.decode("utf-8", errors="replace")
        return " ".join(title.split())[:80] or "Окно X11"

    def poll(self):
        pending = self._poll(self._connection, ctypes.byref(self._batch))
        if pending < 0:
            raise OSError("соединение с X11 закрыто")
        samples = [(frame.time, frame.duration) for frame in self._batch.frames[:self._batch.count]]
        return samples, bool(pending)

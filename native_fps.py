"""Получатель покадровых замеров от графических библиотек PCMonitor."""
import heapq
import os
import select
import socket
import struct
import threading
import time
from collections import deque
from contextlib import ExitStack
from pathlib import Path

PACKET_TAG = b"PCMON001"
SAMPLE = struct.Struct("=QQQ")  # monotonic ns, drawable ID, frame duration ns
CREDENTIALS = struct.Struct("=iII")
MAX_PACKET_SIZE = len(PACKET_TAG) + 32 * SAMPLE.size
MAX_STREAMS = 24
MAX_SAMPLES = 131072
SECOND = 1_000_000_000
STREAM_TIMEOUT = 2 * SECOND


class NativeFrames:
    def __init__(self, *, x11=False):
        self.uid = os.getuid()
        self._socket = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
            self._socket.bind(f"\0pcmonitor-frames-v1-{self.uid}")
            self._socket.setblocking(False)
            self._wake, self._stop = socket.socketpair()
        except OSError:
            self._socket.close()
            raise
        self._lock = threading.Lock()
        self._streams = {}
        self._active = None
        self._process = ""
        self._history_ns = 30 * SECOND
        self._watch_x11 = x11
        self._x11_frames = deque(maxlen=MAX_SAMPLES)
        self._x11_event = self._x11_pid = 0
        self._x11_title = self._x11_status = ""
        self._worker = threading.Thread(target=self._listen, name="pcmonitor-frames", daemon=True)
        self._worker.start()

    def close(self):
        try:
            self._stop.send(b"x")
        except OSError:
            pass
        self._worker.join()
        self._stop.close()

    def _listen(self):
        data = bytearray(MAX_PACKET_SIZE)
        control_size = socket.CMSG_SPACE(CREDENTIALS.size)
        with self._socket, self._wake, ExitStack() as cleanup:
            watcher = None
            if self._watch_x11:
                try:
                    from x11_present import X11Present
                    watcher = X11Present()
                except (ImportError, OSError) as error:
                    self._x11_status = f"X11 Present недоступен ({error})."
                else:
                    cleanup.callback(watcher.close)
                    self._x11_status = "X11 Present: ожидание кадров активного окна."
            while True:
                sources, pending = (self._wake, self._socket), False
                if watcher is not None:
                    try:
                        frames, pending = watcher.poll()
                    except OSError:
                        with self._lock:
                            self._x11_frames.clear()
                            self._x11_status = "Соединение с X11 Present закрыто."
                        watcher = None
                    else:
                        sources += (watcher.fd,)
                        if frames or self._x11_event != watcher.event_id:
                            self._record_x11(watcher, frames)
                ready, _, _ = select.select(sources, (), (), 0 if pending else None)
                if self._wake in ready:
                    return
                if self._socket not in ready:
                    continue
                try:
                    length, ancillary, flags, _ = self._socket.recvmsg_into((data,), control_size)
                except BlockingIOError:
                    continue
                if flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC) or not data.startswith(PACKET_TAG):
                    continue
                size = length - len(PACKET_TAG)
                if size <= 0 or size % SAMPLE.size:
                    continue
                for level, kind, payload in ancillary:
                    if level != socket.SOL_SOCKET or kind != socket.SCM_CREDENTIALS or len(payload) < CREDENTIALS.size:
                        continue
                    pid, uid, _ = CREDENTIALS.unpack_from(payload)
                    if pid > 0 and uid == self.uid:
                        self._record(pid, memoryview(data)[len(PACKET_TAG):length])
                    break

    def _record_x11(self, watcher, frames):
        with self._lock:
            if self._x11_event != watcher.event_id:
                self._x11_frames.clear()
                self._x11_event, self._x11_pid, self._x11_title = watcher.event_id, watcher.pid, watcher.title
            self._x11_frames.extend(frames)
            if frames:
                newest = frames[-1][0]
                while newest - self._x11_frames[0][0] > self._history_ns:
                    self._x11_frames.popleft()

    def _record(self, pid, packet):
        now = time.monotonic_ns()
        with self._lock:
            self._drop_idle(now)
            for timestamp, stream, duration in SAMPLE.iter_unpack(packet):
                if not now - STREAM_TIMEOUT <= timestamp <= now or not 0 < duration <= STREAM_TIMEOUT:
                    continue
                key = pid, stream
                if key not in self._streams:
                    if len(self._streams) == MAX_STREAMS:
                        continue
                    self._streams[key] = deque(maxlen=MAX_SAMPLES)
                frames = self._streams[key]
                if frames and timestamp <= frames[-1][0]:
                    continue
                frames.append((timestamp, duration))
                while timestamp - frames[0][0] > self._history_ns:
                    frames.popleft()

    def _drop_idle(self, now):
        idle = [key for key, frames in self._streams.items() if now - frames[-1][0] > STREAM_TIMEOUT]
        for key in idle:
            del self._streams[key]

    def read(self, stats_seconds, graph_seconds, waiting_status, *, average=True, low1=True, low01=True):
        stats_ns = max(SECOND, stats_seconds * SECOND)
        graph_ns = max(0, graph_seconds * SECOND)
        now = time.monotonic_ns()
        with self._lock:
            self._history_ns = max(stats_ns, graph_ns)
            self._drop_idle(now)
            if self._x11_frames and now - self._x11_frames[-1][0] > STREAM_TIMEOUT:
                self._x11_frames.clear()
            focused = max((key for key in self._streams if key[0] == self._x11_pid),
                          key=lambda key: self._streams[key][-1][0], default=None) if self._x11_pid else None
            active = focused or self._active
            if active not in self._streams:
                active = max(self._streams, key=lambda key: self._streams[key][-1][0], default=None)
            if active != self._active:
                self._active = active
                if self._active is not None:
                    pid = self._active[0]
                    try:
                        self._process = Path(f"/proc/{pid}/comm").read_text(encoding="utf-8", errors="replace").strip()
                    except OSError:
                        self._process = f"PID {pid}"
            if len(self._x11_frames) >= 3 and focused is None:
                frames, process = self._x11_frames, self._x11_title
                status = "поступают кадры активного окна через X11 Present"
            elif self._active is not None:
                frames, process = self._streams[self._active], self._process
                status = "покадровый сбор PCMonitor активен"
            else:
                return {"status": f"{self._x11_status} {waiting_status}".strip()}
            end = frames[-1][0]
            recent = []
            for timestamp, duration in reversed(frames):
                age = end - timestamp
                if age > self._history_ns:
                    break
                recent.append((age, duration))

        last_count = last_duration = window_count = window_duration = 0
        window, graph = [], []
        for age, ns in recent:
            if age <= SECOND:
                last_count += 1
                last_duration += ns
            if age <= stats_ns:
                if average:
                    window_count += 1
                    window_duration += ns
                if low1 or low01:
                    window.append(ns)
            if graph_ns and age <= graph_ns:
                graph.append(ns / 1_000_000)
        graph.reverse()
        low1_count = len(window) // 100 if low1 else 0
        low01_count = len(window) // 1000 if low01 else 0
        slowest = heapq.nlargest(max(low1_count, low01_count), window)
        return {"status": status, "process": process,
                "fps": SECOND * last_count / last_duration,
                "avg": SECOND * window_count / window_duration if window_duration else None,
                "low1": SECOND / slowest[low1_count - 1] if low1_count else None,
                "low01": SECOND / slowest[low01_count - 1] if low01_count else None,
                "frametimes": graph}

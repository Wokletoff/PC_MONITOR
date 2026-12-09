"""Жизненный цикл фонового опроса, общий для Windows и Linux."""
import threading

import psutil


class PollingSensorHub(threading.Thread):
    def __init__(self, get_interval_ms):
        super().__init__(daemon=True)
        self.get_interval_ms = get_interval_ms
        self._polling = threading.Condition()
        self._polling_active = False
        self._polling_generation = 0
        self._stopping = False
        self.snapshot = {}
        self.usage = {}
        self.notes = []
        self._proc = psutil.Process()
        self._cpu_count = psutil.cpu_count() or 1

    def set_polling(self, active):
        with self._polling:
            if active == self._polling_active:
                return
            self._polling_active = active
            self._polling_generation += 1
            if not active:
                self.snapshot = {}
                self.usage = {}
            self._polling.notify()

    def polling_cycles(self):
        previous = None
        while True:
            with self._polling:
                self._polling.wait_for(lambda: self._stopping or self._polling_active)
                if self._stopping:
                    return
                generation = self._polling_generation
            yield generation, generation != previous
            previous = generation
            with self._polling:
                self._polling.wait_for(lambda: self._stopping or self._polling_generation != generation,
                                       max(100, self.get_interval_ms()) / 1000)

    def publish(self, generation, *, snapshot=None, usage=None):
        with self._polling:
            if self._stopping or self._polling_generation != generation:
                return
            if snapshot is not None:
                self.snapshot = snapshot
            if usage is not None:
                self.usage = usage

    def get(self, cfg):
        with self._polling:
            return dict(self.snapshot)

    def note(self, text):
        """Ошибки без повторов для страницы диагностики."""
        with self._polling:
            if text not in self.notes:
                self.notes.append(text)
                del self.notes[:-20]

    def _measure_self(self):
        return {"cpu": self._proc.cpu_percent(None) / self._cpu_count,
                "ram": self._proc.memory_info().rss}

    def stop(self):
        with self._polling:
            self._stopping = True
            self._polling.notify()

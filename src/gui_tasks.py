"""One queue and cooperative cancellation token per Tk tool window."""
import queue
import threading


class WindowTasks:
    def __init__(self, window):
        self.window = window
        self.events = queue.Queue()
        self.stop = threading.Event()
        self.closed = False
        self.timer = None
        window.bind('<Destroy>', self._destroy, add='+')

    def _destroy(self, event):
        if event.widget is not self.window:
            return
        self.closed = True
        self.stop.set()
        if self.timer is not None:
            self.window.after_cancel(self.timer)
            self.timer = None

    def start(self, worker):
        def run():
            try:
                worker()
            except Exception as exc:
                self.events.put(('error', str(exc)))
        if not self.closed:
            threading.Thread(target=run, daemon=True).start()

    def listen(self, handle, tick=None):
        def poll():
            self.timer = None
            try:
                # Yield to Tk even when workers continuously produce progress.
                for _ in range(100):
                    if self.closed:
                        return
                    try:
                        item = self.events.get_nowait()
                    except queue.Empty:
                        break
                    handle(*item)
                if tick and not self.closed:
                    tick()
            finally:
                if not self.closed:
                    self.timer = self.window.after(100 if self.events.empty() else 1, poll)
        poll()

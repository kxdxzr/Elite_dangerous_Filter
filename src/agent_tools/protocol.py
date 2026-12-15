"""Wire format, deadline and output projection for all CLI entries."""
import math
import threading

INTERFACE_VERSION = '1'
DEFAULT_RETURN_ROWS = 200
MAX_RETURN_ROWS = 10000


class _Deadline:
    """Set a threading.Event once, from a timer thread; callers poll it."""

    def __init__(self, seconds):
        self.event = threading.Event()
        self._timer = None
        if seconds is not None:
            if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) \
                    or not 0 < seconds <= 86400:
                raise ValueError('limits.deadline_seconds must be a number from 0 (exclusive) to 86400')
            self._timer = threading.Timer(seconds, self.event.set)
            self._timer.daemon = True
            self._timer.start()

    def cancel(self):
        if self._timer is not None:
            self._timer.cancel()


def _clean(value):
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {str(key): _clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(item) for item in value]
    return value


COMPACT = object()


def _rows(rows, want, fields):
    truncated = len(rows) > want
    rows = rows[:want]
    if fields is COMPACT:
        rows = [{key: value for key, value in row.items()
                 if not isinstance(value, (dict, list, tuple))} for row in rows]
    elif fields is not None:
        rows = [{key: row.get(key) for key in fields} for row in rows]
    return _clean(rows), truncated

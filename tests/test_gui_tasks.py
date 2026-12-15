from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from gui_tasks import WindowTasks


class WindowTaskTests(unittest.TestCase):
    def test_destroy_during_dispatch_drops_late_events_and_does_not_reschedule(self):
        win = Mock()
        tasks = WindowTasks(win)
        destroy = win.bind.call_args.args[1]
        handled = []

        def handle(kind, data):
            handled.append(kind)
            destroy(SimpleNamespace(widget=win))

        tasks.events.put(('progress', 1))
        tasks.events.put(('done', 2))
        tasks.listen(handle)
        self.assertEqual(handled, ['progress'])
        self.assertTrue(tasks.stop.is_set())
        win.after.assert_not_called()

    def test_busy_queue_yields_and_child_destruction_does_not_cancel(self):
        win = Mock()
        tasks = WindowTasks(win)
        destroy = win.bind.call_args.args[1]
        for index in range(250):
            tasks.events.put(('progress', index))
        handled = []
        tasks.listen(lambda kind, data: handled.append(data))
        self.assertTrue(0 < len(handled) < 250)
        destroy(SimpleNamespace(widget=object()))
        self.assertFalse(tasks.stop.is_set())
        destroy(SimpleNamespace(widget=win))
        win.after_cancel.assert_called_once_with(win.after.return_value)

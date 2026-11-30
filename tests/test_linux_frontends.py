"""Linux dashboard regressions, with optional real GTK widgets."""
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from linux_monitor import LinuxMonitor, pin_display, read_sensors

PINS = ((1, 12), (2, 12), (3, 12), (8.56, 12), (5, 12), (6, 12))
DEVICE = Path("/sys/i2c-4/4-002b")


class LinuxMonitoringTests(unittest.TestCase):
    def test_preview_starts_no_workers(self):
        with patch("linux_monitor.threading.Thread") as worker:
            LinuxMonitor(preview=True).start()
        worker.assert_not_called()

    def test_pin_read_failure_clears_all_values(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            chip = root / "hwmon0"
            chip.mkdir()
            (chip / "name").write_text("astral12vhpwr\n")
            for number, (current, voltage) in enumerate(PINS, 1):
                for channel, kind, value in ((f"curr{number}", "Current", current),
                                              (f"in{number - 1}", "Voltage", voltage)):
                    (chip / f"{channel}_label").write_text(f"12VHPWR Pin{number} {kind}")
                    (chip / f"{channel}_input").write_text(str(round(value * 1000)))
            _, pins, failure = read_sensors(root)[0]
            self.assertEqual(pins, PINS)
            self.assertIsNone(failure)
            (chip / "curr4_input").unlink()
            _, pins, failure = read_sensors(root)[0]
            headline, _, warning, readings = pin_display((pins, failure), 10, None, False, True, 10)
            self.assertEqual(headline, "Sensor read failed")
            self.assertTrue(warning)
            self.assertEqual(readings, ["— A"] * 6)

    def test_live_full_compact_and_stale(self):
        headline, _, _, full = pin_display((PINS, None), 10, None, False, False, 11)
        self.assertEqual(headline, "Pin 4 · 8.56 A")
        self.assertEqual(full[3], "8.56 A\n12.00 V")
        _, _, _, compact = pin_display((PINS, None), 10, None, False, True, 11)
        self.assertEqual(compact[3], "8.56 A")
        headline, _, warning, stale = pin_display((PINS, None), 10, None, False, False, 14)
        self.assertEqual(headline, "Sensor feed lost")
        self.assertTrue(warning)
        self.assertEqual(stale, ["— A\n— V"] * 6)

    def test_partial_sample_is_never_shown_as_live(self):
        headline, _, warning, readings = pin_display((PINS[:5], None), 10, None, False, True, 10)
        self.assertEqual(headline, "Sensor read failed")
        self.assertTrue(warning)
        self.assertEqual(readings, ["— A"] * 6)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux launcher behavior")
    def test_help_with_gtk_and_tk_imports_blocked(self):
        launcher = Path(__file__).resolve().parents[1] / "guard_tk.py"
        script = """
import runpy
import sys

sys.modules['gi'] = None
sys.modules['tkinter'] = None
sys.argv = [sys.argv[1], '--help']
runpy.run_path(sys.argv[0], run_name='__main__')
"""
        result = subprocess.run([sys.executable, "-c", script, str(launcher)], cwd=launcher.parent,
                                capture_output=True, text=True, check=True)
        self.assertIn("{ttk,tk,gtk}", result.stdout)


class TkDashboardTests(unittest.TestCase):
    def test_both_tk_styles_still_open_in_preview(self):
        try:
            import tkinter as tk
        except ImportError as error:
            self.skipTest(str(error))
        from linux_monitor import LinuxDashboard

        for classic in (False, True):
            with self.subTest(classic=classic):
                try:
                    root = tk.Tk()
                except tk.TclError as error:
                    self.skipTest(str(error))
                try:
                    with patch("linux_monitor.threading.Thread") as worker:
                        dashboard = LinuxDashboard(root, preview=True, classic=classic)
                    root.update_idletasks()
                    worker.assert_not_called()
                    self.assertEqual(dashboard.headline.cget("text"), "Preview")
                    self.assertEqual(dashboard.pin_labels[0].cget("text"), "— A\n— V")
                    dashboard.close()
                finally:
                    if tk._default_root is root:
                        root.destroy()


class GtkDashboardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import gi
            gi.require_version("Gtk", "3.0")
            from gi.repository import GLib, Gtk
        except (ImportError, ValueError) as error:
            raise unittest.SkipTest(f"Optional GTK 3 unavailable: {error}") from error
        ready, _args = Gtk.init_check([])
        if not ready:
            raise unittest.SkipTest("GTK 3 display unavailable")
        cls.gtk, cls.glib = Gtk, GLib

    def test_preview_widget_and_sensor_transitions(self):
        from gtk_monitor import GtkDashboard

        with patch("linux_monitor.threading.Thread") as worker:
            dashboard = GtkDashboard(self.gtk, self.glib, preview=True, compact=True)
        self.addCleanup(dashboard.window.destroy)
        worker.assert_not_called()
        self.assertIsNone(dashboard.timer)
        self.assertEqual(dashboard.headline.get_text(), "Preview")
        self.assertFalse(dashboard.board.get_visible())

        # Inject snapshots without starting a worker or accessing real hardware.
        dashboard.monitor.preview = False
        dashboard.monitor.snapshot = (time.monotonic(), [(DEVICE, PINS, None)], None)
        dashboard.refresh()
        self.assertEqual(dashboard.headline.get_text(), "Pin 4 · 8.56 A")
        self.assertEqual(dashboard.pin_labels[3].get_text(), "8.56 A")
        dashboard.compact.set_active(False)
        self.assertTrue(dashboard.board.get_visible())
        self.assertEqual(dashboard.pin_labels[3].get_text(), "8.56 A\n12.00 V")

        dashboard.monitor.snapshot = (None, [], "I/O error")
        dashboard.refresh()
        self.assertEqual(dashboard.headline.get_text(), "Sensor read failed")
        self.assertTrue(all(label.get_text() == "— A\n— V" for label in dashboard.pin_labels))

    def test_switching_connectors_refreshes_immediately(self):
        from gtk_monitor import GtkDashboard

        dashboard = GtkDashboard(self.gtk, self.glib, preview=True)
        self.addCleanup(dashboard.window.destroy)
        dashboard.monitor.preview = False
        other = Path("/sys/i2c-8/8-002b")
        dashboard.monitor.snapshot = (time.monotonic(), [
            (DEVICE, PINS, None),
            (other, (), "Device read failed"),
        ], None)
        dashboard.refresh()
        dashboard.selector.set_active_id("i2c-8/8-002b")
        self.assertEqual(dashboard.headline.get_text(), "Sensor read failed")
        self.assertEqual(dashboard.pin_labels[3].get_text(), "— A\n— V")
        dashboard.selector.set_active_id("i2c-4/4-002b")
        self.assertEqual(dashboard.headline.get_text(), "Pin 4 · 8.56 A")

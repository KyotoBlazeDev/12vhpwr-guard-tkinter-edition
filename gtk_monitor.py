"""Optional native GTK 3 frontend for the read-only Linux monitor."""
import time

from linux_monitor import LinuxMonitor, PIN_COUNT, board_display, pin_display


class GtkDashboard:
    def __init__(self, gtk, glib, preview=False, compact=False):
        self.gtk = gtk
        self.glib = glib
        self.monitor = LinuxMonitor(preview)
        self.devices = ()
        self.timer = None
        self.window = gtk.Window(title="12VHPWR Guard | Linux monitor")
        self.window.set_border_width(16)
        panel = gtk.Box(orientation=gtk.Orientation.VERTICAL, spacing=10)
        self.window.add(panel)

        header = gtk.Box(spacing=12)
        panel.pack_start(header, False, False, 0)
        header.pack_start(gtk.Label(label="Read-only monitoring · Protection unavailable"), False, False, 0)
        self.compact = gtk.CheckButton(label="Compact")
        self.compact.set_active(compact)
        header.pack_end(self.compact, False, False, 0)

        self.headline = gtk.Label(xalign=0)
        panel.pack_start(self.headline, False, False, 0)
        self.status = gtk.Label(xalign=0, wrap=True, max_width_chars=62)
        panel.pack_start(self.status, False, False, 0)
        self.selector = gtk.ComboBoxText()
        self.selector.set_halign(gtk.Align.START)
        self.selector.get_accessible().set_name("Connector sensor")
        self.selection_handler = self.selector.connect("changed", self.selection_changed)
        panel.pack_start(self.selector, False, False, 0)

        pins = gtk.Box(homogeneous=True, spacing=6)
        panel.pack_start(pins, False, False, 0)
        self.pin_labels = []
        for pin in range(1, PIN_COUNT + 1):
            frame = gtk.Frame(label=f"Pin {pin}")
            pins.pack_start(frame, True, True, 0)
            label = gtk.Label(margin=8, width_chars=8)
            frame.add(label)
            self.pin_labels.append(label)
        self.board = gtk.Label(xalign=0, wrap=True, max_width_chars=62)
        panel.pack_start(self.board, False, False, 0)

        self.compact.connect("toggled", self.update_layout)
        self.window.connect("destroy", self.close)
        self.board.set_no_show_all(True)
        self.update_layout()
        self.window.show_all()
        if not preview:
            self.monitor.start()
            self.timer = glib.timeout_add(250, self.refresh)

    def selection_changed(self, _selector):
        self.refresh()

    def update_layout(self, *_args):
        self.board.set_visible(not self.compact.get_active())
        self.refresh()
        # Shrink to the compact content height while preserving the user's width.
        if self.compact.get_active() and self.window.get_mapped():
            width, _height = self.window.get_size()
            self.window.resize(width, 1)

    def refresh(self):
        now = time.monotonic()
        stamp, devices, error = self.monitor.sensor_snapshot()
        selected = self.selector.get_active_id()
        if tuple(devices) != self.devices:
            # Model changes emit "changed"; update selection once after rebuilding.
            with self.selector.handler_block(self.selection_handler):
                self.selector.remove_all()
                for name in devices:
                    self.selector.append(name, name)
                selected = selected if selected in devices else next(iter(devices), None)
                if selected is not None:
                    self.selector.set_active_id(selected)
            self.devices = tuple(devices)
        self.selector.set_sensitive(bool(devices))

        headline, status, warning, readings = pin_display(
            devices.get(selected, ((), None)), stamp, error, self.monitor.preview,
            self.compact.get_active(), now)
        self.headline.set_markup(f'<span size="large" weight="bold">{self.glib.markup_escape_text(headline)}</span>')
        self.status.set_text(status)
        context = self.status.get_style_context()
        if warning:
            context.add_class("warning")
        else:
            context.remove_class("warning")
        for label, reading in zip(self.pin_labels, readings):
            label.set_text(reading)
        if self.board.get_visible():
            self.board.set_text(board_display(self.monitor.gpu.snapshot(), self.monitor.preview, now))
        return True

    def close(self, _window):
        self.monitor.stop.set()
        if self.timer is not None:
            self.glib.source_remove(self.timer)
            self.timer = None
        if self.gtk.main_level():
            self.gtk.main_quit()


def run(preview=False, compact=False):
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import GLib, Gtk

    ready, _args = Gtk.init_check([])
    if not ready:
        raise RuntimeError("Cannot open GTK 3 display. Launch from a graphical desktop session.")
    GtkDashboard(Gtk, GLib, preview, compact)
    Gtk.main()

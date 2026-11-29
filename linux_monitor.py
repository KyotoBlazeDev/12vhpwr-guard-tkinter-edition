"""Read-only Linux dashboard for the astral-hwmon connector sensor."""
import argparse
from pathlib import Path
import re
import threading
import time

from gpu_telemetry import GpuMonitor, fresh_devices

HWMON = Path("/sys/class/hwmon")
PIN_LABEL = re.compile(r"12VHPWR Pin([1-6]) (Current|Voltage)")
PIN_COUNT = 6


def read_sensor(device):
    """Return the six currents and voltages in pin order, in A and V."""
    values = {"Current": {}, "Voltage": {}}
    for label in (*device.glob("curr*_label"), *device.glob("in*_label")):
        match = PIN_LABEL.fullmatch(label.read_text().strip())
        if not match:
            continue
        pin, kind = match.groups()
        if pin in values[kind]:
            raise ValueError(f"Duplicate {kind.lower()} label for pin {pin}")
        input_path = label.with_name(label.name.removesuffix("_label") + "_input")
        values[kind][pin] = int(input_path.read_text()) / 1000
    if any(len(channels) != PIN_COUNT for channels in values.values()):
        raise ValueError("Incomplete pin data")
    return tuple((values["Current"][str(pin)], values["Voltage"][str(pin)])
                 for pin in range(1, PIN_COUNT + 1))


def read_sensors(root=HWMON):
    devices = []
    for device in sorted(root.glob("hwmon*")):
        try:
            if (device / "name").read_text().strip() != "astral12vhpwr":
                continue
        except (FileNotFoundError, NotADirectoryError):
            continue
        identity = device.resolve().parent
        try:
            devices.append((identity, read_sensor(device), None))
        except (OSError, ValueError) as error:
            devices.append((identity, (), str(error)))
    return devices


class LinuxMonitor:
    """Own the same read-only workers for either desktop toolkit."""

    def __init__(self, preview):
        self.preview = preview
        self.stop = threading.Event()
        self.snapshot = (None, [], None)
        self.gpu = GpuMonitor()

    def start(self):
        if not self.preview:
            threading.Thread(target=self.poll_sensors, daemon=True).start()
            threading.Thread(target=self.gpu.run, args=(self.stop, self.stop.is_set), daemon=True).start()

    def sensor_snapshot(self):
        stamp, devices, error = self.snapshot
        return stamp, {f"{path.parent.name}/{path.name}": (pins, failure)
                       for path, pins, failure in devices}, error

    def poll_sensors(self):
        while not self.stop.is_set():
            try:
                devices = read_sensors()
                self.snapshot = (time.monotonic(), devices, None)
            except (OSError, ValueError) as error:
                self.snapshot = (None, [], str(error))
            self.stop.wait(1)


def pin_display(device, stamp, error, preview, compact, now):
    pins, failure = device
    live = False
    warning = False
    if preview:
        headline, status = "Preview", "Sensor reads disabled"
    elif error or failure:
        headline, status = "Sensor read failed", error or failure
        warning = True
    elif stamp is None:
        headline, status = "Waiting for sensor", "Looking for astral-hwmon"
    elif now - stamp > 3:
        headline, status = "Sensor feed lost", "Sensor polling has stopped updating"
        warning = True
    elif pins and len(pins) != PIN_COUNT:
        headline, status = "Sensor read failed", "Incomplete pin data"
        warning = True
    elif pins:
        peak = max(range(len(pins)), key=lambda index: pins[index][0])
        headline = f"Pin {peak + 1} · {pins[peak][0]:.2f} A"
        status = f"Highest current · LIVE · astral-hwmon · {now - stamp:.1f}s ago"
        live = True
    else:
        headline, status = "Sensor unavailable", "No astral-hwmon sensor found"
        warning = True
    readings = []
    for index in range(PIN_COUNT):
        current, voltage = pins[index] if live else (None, None)
        reading = f"{current:.2f} A" if live else "— A"
        if not compact:
            reading += f"\n{voltage:.2f} V" if live else "\n— V"
        readings.append(reading)
    return headline, status, warning, readings


def board_display(snapshot, preview, now):
    boards = []
    for device in fresh_devices(snapshot, active=not preview, now=now):
        metrics = device["metrics"]
        fields = [f"{metrics[key]:g} {unit}" for key, unit in
                  (("power", "W board power"), ("temperature", "°C GPU temperature"))
                  if metrics.get(key) is not None]
        boards.append(f'{device["name"]} [{device["bus"]}] · ' + (" · ".join(fields) or "Unavailable"))
    return "\n".join(boards) or (
        "GPU board telemetry disabled in preview." if preview else "GPU board telemetry unavailable.")


class LinuxDashboard:
    def __init__(self, root, preview, classic, compact=False):
        self.root = root
        import tkinter as tk
        from tkinter import ttk
        from ui_widgets import Widgets

        self.monitor = LinuxMonitor(preview)
        self.combobox_type = ttk.Combobox
        self.preview = preview
        self.devices = {}
        self.selection = tk.StringVar(root)
        self.compact = tk.BooleanVar(root, value=compact)
        self.ui = Widgets(classic=classic)

        root.title("12VHPWR Guard | Linux monitor")
        panel = self.ui.Frame(root, padding=16)
        panel.pack(fill="both", expand=True)
        header = self.ui.Frame(panel)
        header.pack(fill="x")
        self.ui.Label(header, text="Read-only monitoring · Protection unavailable").pack(side="left")
        self.ui.Checkbutton(header, text="Compact", variable=self.compact,
                            command=self.update_layout).pack(side="right", padx=(12, 0))
        self.headline = self.ui.Label(panel, font=("TkDefaultFont", 20, "bold"))
        self.headline.pack(anchor="w", pady=(12, 0))
        self.status = self.ui.Label(panel, text="Waiting for sensor readings…", wraplength=520)
        self.normal_foreground = self.status.cget("foreground")
        self.status.pack(anchor="w", pady=(8, 4))
        if classic:
            self.selector = tk.OptionMenu(panel, self.selection, "")
        else:
            self.selector = ttk.Combobox(panel, textvariable=self.selection, state="readonly", width=34)
        self.selector.pack(anchor="w")
        pins = self.ui.Frame(panel)
        pins.pack(fill="x", pady=12)
        self.pin_labels = []
        for pin in range(1, PIN_COUNT + 1):
            card = self.ui.LabelFrame(pins, text=f"Pin {pin}", padding=8)
            card.pack(side="left", expand=True, fill="x")
            label = self.ui.Label(card, text="— A\n— V", width=8)
            label.pack()
            self.pin_labels.append(label)
        self.board = self.ui.Label(panel, text="", wraplength=520)
        self.update_layout()

        self.monitor.start()
        self.refresh()
        root.protocol("WM_DELETE_WINDOW", self.close)

    def update_layout(self):
        if self.compact.get():
            self.board.pack_forget()
        else:
            self.board.pack(anchor="w")

    def refresh(self):
        now = time.monotonic()
        stamp, names, error = self.monitor.sensor_snapshot()
        if names.keys() != self.devices.keys():
            if isinstance(self.selector, self.combobox_type):
                self.selector.configure(values=list(names))
            else:
                menu = self.selector["menu"]
                menu.delete(0, "end")
                for name in names:
                    menu.add_command(label=name, command=lambda name=name: self.selection.set(name))
            if self.selection.get() not in names:
                self.selection.set(next(iter(names), ""))
        self.devices = names

        headline, status, warning, readings = pin_display(
            names.get(self.selection.get(), ((), None)), stamp, error,
            self.preview, self.compact.get(), now)
        self.headline.configure(text=headline)
        self.status.configure(text=status, foreground="#b45309" if warning else self.normal_foreground)
        for label, reading in zip(self.pin_labels, readings):
            label.configure(text=reading)
        self.board.configure(text=board_display(self.monitor.gpu.snapshot(), self.preview, now))
        self.refresh_id = self.root.after(250, self.refresh)

    def close(self):
        self.monitor.stop.set()
        self.root.after_cancel(self.refresh_id)
        self.root.destroy()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preview", action="store_true", help="Open the dashboard without reading sensors")
    parser.add_argument("--ui", choices=("ttk", "tk", "gtk"), default="ttk", help="Choose the dashboard widget style")
    parser.add_argument("--compact", action="store_true", help="Start with only connector currents visible")
    args = parser.parse_args()
    if args.ui == "gtk":
        from gtk_monitor import run

        try:
            run(args.preview, args.compact)
        except (ImportError, ValueError) as error:
            parser.exit(1, f"GTK 3 unavailable: {error}\n"
                        "On Debian, install python3-gi and gir1.2-gtk-3.0, then use /usr/bin/python3.\n")
        except RuntimeError as error:
            parser.exit(1, f"{error}\n")
        return

    try:
        import tkinter as tk
    except ImportError as error:
        parser.exit(1, f"Tkinter unavailable: {error}\n")
    try:
        root = tk.Tk()
    except tk.TclError as error:
        parser.exit(1, f"Cannot open Tk display: {error}\n")
    LinuxDashboard(root, preview=args.preview, classic=args.ui == "tk", compact=args.compact)
    root.mainloop()


if __name__ == "__main__":
    main()

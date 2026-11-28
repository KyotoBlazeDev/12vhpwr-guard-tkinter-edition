"""Read-only Linux dashboard for the astral-hwmon connector sensor."""
import argparse
from pathlib import Path
import re
import threading
import time
import tkinter as tk
from tkinter import ttk

from gpu_telemetry import GpuMonitor, fresh_devices
from ui_widgets import Widgets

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


class LinuxDashboard:
    def __init__(self, root, preview, classic):
        self.root = root
        self.stop = threading.Event()
        self.snapshot = (None, [], None)
        self.gpu = GpuMonitor()
        self.preview = preview
        self.devices = {}
        self.selection = tk.StringVar(root)
        self.ui = Widgets(classic=classic)

        root.title("12VHPWR Guard | Linux monitor")
        panel = self.ui.Frame(root, padding=16)
        panel.pack(fill="both", expand=True)
        self.ui.Label(panel, text="Read-only monitoring · Protection unavailable").pack(anchor="w")
        self.status = self.ui.Label(panel, text="Waiting for sensor readings…", wraplength=520)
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
        self.board.pack(anchor="w")

        if not preview:
            threading.Thread(target=self.poll_sensors, daemon=True).start()
            threading.Thread(target=self.gpu.run, args=(self.stop, self.stop.is_set), daemon=True).start()
        self.refresh()
        root.protocol("WM_DELETE_WINDOW", self.close)

    def poll_sensors(self):
        while not self.stop.is_set():
            try:
                self.snapshot = (time.monotonic(), read_sensors(), None)
            except (OSError, ValueError) as error:
                self.snapshot = (None, [], str(error))
            self.stop.wait(1)

    def refresh(self):
        now = time.monotonic()
        stamp, devices, error = self.snapshot
        names = {str(path.parent.name + "/" + path.name): (pins, failure)
                 for path, pins, failure in devices}
        if names.keys() != self.devices.keys():
            if isinstance(self.selector, ttk.Combobox):
                self.selector.configure(values=list(names))
            else:
                menu = self.selector["menu"]
                menu.delete(0, "end")
                for name in names:
                    menu.add_command(label=name, command=lambda name=name: self.selection.set(name))
            if self.selection.get() not in names:
                self.selection.set(next(iter(names), ""))
        self.devices = names

        pins, failure = names.get(self.selection.get(), ((), None))
        if self.preview:
            status = "PREVIEW · Sensor reads disabled"
        elif error or failure:
            status = f"ERROR · {error or failure}"
        elif stamp is None:
            status = "WAITING · Looking for astral-hwmon"
        elif now - stamp > 3:
            status = "STALE · Sensor polling has stopped updating"
        elif pins:
            status = f"LIVE · astral-hwmon · {now - stamp:.1f}s ago"
        else:
            status = "UNAVAILABLE · No astral-hwmon sensor found"
        self.status.configure(text=status)
        for index, label in enumerate(self.pin_labels):
            text = "— A\n— V"
            if status.startswith("LIVE"):
                current, voltage = pins[index]
                text = f"{current:.2f} A\n{voltage:.2f} V"
            label.configure(text=text)

        boards = []
        gpu_snapshot = self.gpu.snapshot()
        for device in fresh_devices(gpu_snapshot, active=not self.preview, now=now):
            metrics = device["metrics"]
            fields = [f"{metrics[key]:g} {unit}" for key, unit in
                      (("power", "W board power"), ("temperature", "°C GPU temperature"))
                      if metrics.get(key) is not None]
            boards.append(f'{device["name"]} [{device["bus"]}] · ' + (" · ".join(fields) or "Unavailable"))
        self.board.configure(text="\n".join(boards) or (
            "GPU board telemetry disabled in preview." if self.preview else "GPU board telemetry unavailable."))
        self.refresh_id = self.root.after(250, self.refresh)

    def close(self):
        self.stop.set()
        self.root.after_cancel(self.refresh_id)
        self.root.destroy()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preview", action="store_true", help="Open the dashboard without reading sensors")
    parser.add_argument("--ui", choices=("ttk", "tk"), default="ttk", help="Choose the dashboard widget style")
    args = parser.parse_args()
    try:
        root = tk.Tk()
    except tk.TclError as error:
        parser.exit(1, f"Cannot open Tk display: {error}\n")
    LinuxDashboard(root, preview=args.preview, classic=args.ui == "tk")
    root.mainloop()


if __name__ == "__main__":
    main()

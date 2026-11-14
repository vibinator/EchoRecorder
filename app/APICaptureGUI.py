"""Window for APICapture.py: start/stop recording and watch every public Echo Combat match being captured.

Run:   python APICaptureGUI.py            (add --start to begin recording straight away, --light / --dark)
       Rename it to APICaptureGUI.pyw to open it without a console window.
The game folder, replay folder, max games, OBS streaming, restart times ("Restart times...") and
dark/light mode are set in the window and saved to APICapture.settings.json (they become the defaults).
Other timeouts live at the top of APICapture.py.
"""
import ctypes
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from datetime import datetime, timezone
from tkinter import filedialog, font as tkfont, messagebox, ttk

import psutil

try:
    import APICapture as A
    _loadError = None
except Exception as e:  # e.g. an older APICapture.py whose own imports fail, or psutil / requests missing
    A, _loadError = None, e

# This window needs the APICapture.py that came with it; an older one (e.g. the previous capture script)
# lacks what the window uses. Say so plainly instead of failing with a traceback.
if A is None or not all(hasattr(A, name) for name in ("LOG_LISTENERS", "setup", "run_capture", "load_settings",
                                                      "save_settings", "MAX_VIEWS", "STATS", "TIMING_SETTINGS",
                                                      "timing_defaults", "apply_timings", "OBS_ENABLED", "set_secret", "secret_is_stored",
                                                      "POST_MATCH_HOLD", "SCREEN_ERRORS_ENABLED",
                                                      "COMBAT_STATS_DIR", "save_match_stats")):
    if A is None:
        _message = (f"APICapture.py couldn't be loaded:\n{type(_loadError).__name__}: {_loadError}\n\n"
                    "Put the new APICapture.py (from the same place you got APICaptureGUI.py) next to it, "
                    "and make sure Python has psutil and requests (pip install psutil requests).")
    else:
        _message = ("The APICapture.py next to APICaptureGUI.py is an older version:\n"
                    f"{getattr(A, '__file__', 'APICapture.py')}\n\n"
                    "Copy the new APICapture.py (from the same place you got APICaptureGUI.py) into this folder, "
                    "replacing the old one, then start APICaptureGUI.py again.")
    try:
        _root = tk.Tk()
        _root.withdraw()
        messagebox.showerror("APICapture.py is out of date", _message)
    except Exception:
        pass
    sys.exit(_message)

# Echo VR's own settings file. The capture games read its "graphics" section - and so does your own game.
ECHO_SETTINGS = os.path.join(os.environ.get("LOCALAPPDATA", ""), "RAD", "loneecho", "settings_mp_v2.json")
GRAPHICS_SECTIONS = (("graphics", "Game window (capture games use this)"),
                     ("graphics_capture", "Capture camera (not used by the capture games: only with -capturevp2)"))
# key -> (label, hint); "quality.x" are inside the "quality" block. Keys not listed still show, under their own name.
GRAPHICS_FIELDS = {
    "resolutionscale": ("Resolution scale", "1.0 = window size. Above 1 renders bigger: sharper, much more GPU"),
    "temporalaa": ("Temporal anti-aliasing", ""),
    "msaa": ("MSAA", "0 = off"),
    "sharpening": ("Sharpening", ""),
    "adaptiveresolution": ("Adaptive resolution", "drops resolution to hold the target frame rate"),
    "adaptiverestargetframerate": ("Adaptive target FPS", ""),
    "adaptiveresminscale": ("Adaptive min scale", ""),
    "adaptiveresmaxscale": ("Adaptive max scale", ""),
    "adaptiveresheadroom": ("Adaptive headroom", ""),
    "multires": ("Multi-res shading", ""),
    "qualitylevel": ("Quality level", ""),
    "fullscreen": ("Fullscreen", "leave off: a capture game in full screen covers the whole desktop"),
    "display": ("Display number", ""),
    "gamma": ("Gamma", ""),
    "capturefov": ("Capture FOV", ""),
    "quality.textures": ("Textures", ""),
    "quality.meshes": ("Meshes", ""),
    "quality.lights": ("Lights", ""),
    "quality.fx": ("Effects", ""),
    "quality.anims": ("Animations", ""),
    "quality.shadows": ("Shadows", ""),
    "quality.shadowresolution": ("Shadow resolution", ""),
    "quality.shadowmsaa": ("Shadow MSAA", ""),
    "quality.shadowfilterscale": ("Shadow filter scale", ""),
    "quality.cascaderesolution": ("Cascade resolution", ""),
    "quality.cascadedistance": ("Cascade distance", ""),
    "quality.staggerfarcascades": ("Stagger far cascades", ""),
    "quality.bloom": ("Bloom", ""),
    "quality.volumetrics": ("Volumetric lighting", ""),
}
GRAPHICS_CHOICES = {"msaa": (0, 2, 4, 8), "quality.shadowmsaa": (0, 2, 4),
                    "quality.shadowresolution": (256, 512, 768, 1024, 2048, 4096),
                    "quality.cascaderesolution": (512, 1024, 2048, 4096)}

REFRESH_MS = 500
MAX_LOG_LINES = 4000
# The "Spectator camera" check list: (key, what the box says). "fixed" and "war_rooms" are parts of "director".
CAMERA_BOXES = (("director", "Follow the action"),
                ("behind", "Stay behind the player"),
                ("fixed", "Fixed cameras for crowd fights"),
                ("war_rooms", "War rooms before / between rounds"),
                ("war_own", "Steady camera in the war rooms"),
                ("room", "Celebration room scoreboard"))
# Sizes for a screen at 100 % scaling (they are multiplied by the screen's scaling where they are used):
MIN_WINDOW = (560, 470)   # the smallest the window can be made (it was 980 x 620 when its controls could not wrap)
CARD_MIN_WIDTH = 150      # a number card is not made narrower than this: the cards go on to a second row instead
TABLES_MIN = 300          # the height the tables and the log are kept when the window is small, see App.fit
# Log lines containing one of these are listed under "Errors" (ERROR / Traceback in red, the rest in orange)
WARNING_MARKERS = ("WARNING", "Lost ", "Could not", "Failed", "Unexpected", "Did not get", "died",
                   "survived kill", "unavailable", "Giving up", "gave up")
# --- Updating without losing anything -----------------------------------------------------------------------------
# Put the new build next to the running .exe as "<exe name>.update.exe" (e.g. APICaptureGUI.update.exe). The window
# notices it, and installs it only when nothing is being recorded, resumed or saved and that has stayed so for
# UPDATE_IDLE_SECONDS (new matches are not started meanwhile). It then stops, swaps the files (the old build is kept as
# <exe name>.prev.exe) and starts the new build, which carries on recording if the old one was. Never mid-match.
UPDATE_CHECK_MS = 10_000
UPDATE_IDLE_SECONDS = 45
UPDATE_MIN_SIZE = 1_000_000     # anything smaller is not a complete build
UPDATE_SETTLE_SECONDS = 15      # a file this young may still be being copied
EPOCH = datetime.min.replace(tzinfo=timezone.utc)
TROUBLE_STATES = ("stalled", "in lobby", "in another match")

THEMES = {
    "dark": dict(bg="#1e1f22", panel="#2b2d31", raised="#3a3c42", hover="#4a4d55", border="#3f4147",
                 text="#e3e5e8", muted="#9aa0a6", field="#232428", select="#35373c",
                 green="#3fb950", blue="#58a6ff", orange="#e3a23b", red="#f85149", idle="#7d8590"),
    "light": dict(bg="#f3f3f3", panel="#ffffff", raised="#e6e6e6", hover="#d9d9d9", border="#cfcfcf",
                  text="#1f2328", muted="#57606a", field="#ffffff", select="#dbe9f9",
                  green="#1a7f37", blue="#0b5cad", orange="#b35900", red="#c62828", idle="#8c959f"),
}


def short(sid):
    return sid[:8] if sid else ""


def ps_quote(text):
    """A PowerShell single-quoted string literal."""
    return "'" + str(text).replace("'", "''") + "'"


def friendly_map(level):
    return A.MAP_FOLDERS.get(level, level).title() if level else ""


def ago(seconds):
    s = int(max(0, seconds))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60:02d}s"
    return f"{s // 3600}h {s % 3600 // 60:02d}m"


def set_title_bar_dark(root, dark):
    """Windows 10/11: dark window frame to match (ignored elsewhere)."""
    try:
        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
        value = ctypes.c_int(1 if dark else 0)
        for attribute in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (19 on older Windows 10 builds)
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attribute, ctypes.byref(value),
                                                          ctypes.sizeof(value)) == 0:
                break
        # repaint the frame now: SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED
        ctypes.windll.user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x1 | 0x2 | 0x4 | 0x10 | 0x20)
    except Exception:
        pass


def echo_games_running():
    """Names of running Echo VR games (echovr*.exe - not the launcher)."""
    names = []
    for p in psutil.process_iter(["name"]):
        name = (p.info["name"] or "").lower()
        if name.startswith("echovr") and name.endswith(".exe") and "launcher" not in name:
            names.append(p.info["name"])
    return names


def flatten(block, prefix=""):
    """{"msaa": 0, "quality": {"fx": 2}} -> [("msaa", 0), ("quality.fx", 2)] (numbers / booleans only)."""
    out = []
    for key, value in block.items():
        if isinstance(value, dict):
            out += flatten(value, f"{prefix}{key}.")
        elif isinstance(value, (bool, int, float)):
            out.append((prefix + key, value))
    return out


class GraphicsWindow:
    """Edits the graphics sections of Echo VR's own settings file (settings_mp_v2.json)."""

    def __init__(self, app):
        self.app = app
        self.win = tk.Toplevel(app.root)
        self.win.title("Echo VR graphics settings")
        self.win.geometry("900x660")
        scale = app.root.winfo_fpixels("1i") / 96.0
        self.win.minsize(int(520 * scale), int(300 * scale))  # (its buttons stay in sight down to this)
        self.win.transient(app.root)
        self.vars = {}  # (section, key path) -> (variable, type, original value, text first shown)
        self.build()
        self.load()
        self.theme()

    @staticmethod
    def backup_path():
        return ECHO_SETTINGS + ".apicapture-backup"

    def theme(self):
        self.win.configure(background=self.app.c["bg"])
        set_title_bar_dark(self.win, self.app.dark)

    def build(self):
        head = ttk.Frame(self.win, padding=(12, 10, 12, 4))
        head.pack(fill="x")
        ttk.Label(head, text=ECHO_SETTINGS, style="Caption.TLabel").pack(anchor="w")
        ttk.Label(head, style="Caption.TLabel", wraplength=860,
                  text="These are Echo VR's own settings: every Echo VR game on this PC uses them, your own game "
                       "included. Games read them when they start, so changes apply to games started afterwards."
                  ).pack(anchor="w")
        # The buttons first, at the bottom: what is packed first keeps its room, so they stay in sight however small
        # the window is made (packed after the settings they were the first thing to go).
        foot = ttk.Frame(self.win, padding=(12, 4, 12, 10))
        foot.pack(side="bottom", fill="x")
        ttk.Button(foot, text="Save", command=self.save).pack(side="left")
        ttk.Button(foot, text="Reload", command=self.load).pack(side="left", padx=6)
        self.restoreBtn = ttk.Button(foot, text="Restore original", command=self.restore)
        self.restoreBtn.pack(side="left")
        ttk.Button(foot, text="Close", command=self.win.destroy).pack(side="right")
        self.status = ttk.Label(foot, text="", style="Caption.TLabel")
        self.status.pack(side="left", padx=12)
        self.notebook = ttk.Notebook(self.win)
        self.notebook.pack(fill="both", expand=True, padx=12, pady=6)
        self.tabs = {}
        for section, title in GRAPHICS_SECTIONS:
            frame = ttk.Frame(self.notebook, padding=10)
            self.notebook.add(frame, text=title)
            self.tabs[section] = frame

    def load(self):
        try:
            with open(ECHO_SETTINGS, encoding="utf-8-sig") as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            self.status.configure(text=f"Can't read the settings file: {e}")
            return
        self.vars.clear()
        order = {key: i for i, key in enumerate(GRAPHICS_FIELDS)}
        for section, frame in self.tabs.items():
            for child in frame.winfo_children():
                child.destroy()
            block = data.get(section)
            if not isinstance(block, dict):
                ttk.Label(frame, text="(this section isn't in the file)").grid(row=0, column=0, sticky="w")
                continue
            fields = sorted(flatten(block), key=lambda kv: order.get(kv[0], len(order)))
            half = (len(fields) + 1) // 2
            for i, (path, value) in enumerate(fields):
                self.add_field(frame, section, path, value, row=i % half, col=0 if i < half else 3)
            frame.columnconfigure(2, weight=1)
            frame.columnconfigure(5, weight=1)
        self.restoreBtn.state(["!disabled"] if os.path.exists(self.backup_path()) else ["disabled"])
        stamp = datetime.fromtimestamp(os.path.getmtime(ECHO_SETTINGS)).strftime("%Y-%m-%d %H:%M")
        self.status.configure(text=f"Loaded (file last saved {stamp})")

    def add_field(self, frame, section, path, value, row, col):
        label, hint = GRAPHICS_FIELDS.get(path, (path, ""))
        ttk.Label(frame, text=label).grid(row=row, column=col, sticky="w", padx=(0, 8), pady=2)
        if isinstance(value, bool):
            var = tk.BooleanVar(value=value)
            widget = ttk.Checkbutton(frame, variable=var)
            shown = value
        else:
            shown = str(value) if isinstance(value, int) else f"{value:g}"  # 1.3999996 shows as 1.4
            var = tk.StringVar(value=shown)
            if path in GRAPHICS_CHOICES:
                choices = sorted(set(GRAPHICS_CHOICES[path]) | {value})
                widget = ttk.Combobox(frame, textvariable=var, values=[str(c) for c in choices], width=8,
                                      state="readonly")
            elif isinstance(value, int):
                widget = ttk.Spinbox(frame, from_=0, to=100000, increment=1, textvariable=var, width=8)
            else:
                widget = ttk.Spinbox(frame, from_=0.0, to=1000.0, increment=0.05, textvariable=var, width=8)
        widget.grid(row=row, column=col + 1, sticky="w", pady=2)
        if hint:
            ttk.Label(frame, text=hint, style="Caption.TLabel", wraplength=240).grid(
                row=row, column=col + 2, sticky="w", padx=(6, 14))
        self.vars[(section, path)] = (var, type(value), value, shown)

    def changes(self):
        """{(section, path): new value} for every field that was changed; None if a value isn't a number."""
        out = {}
        for (section, path), (var, kind, original, shown) in self.vars.items():
            if kind is bool:
                if var.get() != original:
                    out[(section, path)] = bool(var.get())
                continue
            text = var.get().strip()
            if text == shown:
                continue  # untouched: keep the exact original value
            try:
                out[(section, path)] = int(float(text)) if kind is int else float(text)
            except ValueError:
                messagebox.showerror("Not a number", f"{GRAPHICS_FIELDS.get(path, (path,))[0]}: '{text}' isn't a "
                                                     "number.", parent=self.win)
                return None
        return out

    def confirm_no_games(self):
        running = echo_games_running()
        if not running:
            return True
        return messagebox.askyesno(
            "Echo VR is running",
            f"{len(running)} Echo VR game(s) are running ({', '.join(sorted(set(running)))}).\n\n"
            "Echo VR writes this file back when it closes, which would undo the change. "
            "Stop recording and close Echo VR first.\n\nSave anyway?", parent=self.win)

    def write(self, data):
        if not os.path.exists(self.backup_path()):
            shutil.copy2(ECHO_SETTINGS, self.backup_path())  # the original, before this app ever changed it
        tmp = ECHO_SETTINGS + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, indent=4)  # the same layout Echo VR writes
        os.replace(tmp, ECHO_SETTINGS)

    def save(self):
        changes = self.changes()
        if changes is None:
            return
        if not changes:
            self.status.configure(text="Nothing changed")
            return
        if not self.confirm_no_games():
            return
        try:
            with open(ECHO_SETTINGS, encoding="utf-8-sig") as f:
                data = json.load(f)  # fresh copy, so nothing else in the file is lost
            for (section, path), value in changes.items():
                block = data.setdefault(section, {})
                *parents, key = path.split(".")
                for parent in parents:
                    block = block.setdefault(parent, {})
                block[key] = value
            self.write(data)
        except (OSError, ValueError) as e:
            messagebox.showerror("Couldn't save", str(e), parent=self.win)
            return
        A.log("Echo VR graphics changed: " + ", ".join(f"{s}.{p}={v}" for (s, p), v in changes.items()))
        self.load()
        self.status.configure(text=f"Saved {len(changes)} change(s) - games started from now on use them")

    def restore(self):
        if not messagebox.askyesno("Restore original", "Put the graphics settings back to how they were before "
                                   "this app first changed them?", parent=self.win):
            return
        if not self.confirm_no_games():
            return
        try:
            with open(self.backup_path(), encoding="utf-8-sig") as f:
                original = json.load(f)
            with open(ECHO_SETTINGS, encoding="utf-8-sig") as f:
                data = json.load(f)
            for section, _ in GRAPHICS_SECTIONS:  # only the graphics sections - keep everything else as it is now
                if section in original:
                    data[section] = original[section]
            self.write(data)
        except (OSError, ValueError) as e:
            messagebox.showerror("Couldn't restore", str(e), parent=self.win)
            return
        A.log("Echo VR graphics settings restored to the original")
        self.load()
        self.status.configure(text="Restored the original graphics settings")


class TimingsWindow:
    """Edits the restart / recovery times (seconds). Saved as defaults and applied at once, even while recording."""

    def __init__(self, app):
        self.app = app
        self.win = tk.Toplevel(app.root)
        self.win.title("Restart times")
        self.win.transient(app.root)
        self.win.resizable(False, False)
        self.vars = {}
        body = ttk.Frame(self.win, padding=(14, 12, 14, 6))
        body.pack(fill="both", expand=True)
        ttk.Label(body, style="Caption.TLabel", wraplength=560,
                  text="How long APICapture waits before it closes and restarts a spectator view, and how long it "
                       "waits before launching again. All values are in seconds and apply immediately."
                  ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 8))
        for row, (name, label, tip, minimum) in enumerate(A.TIMING_SETTINGS, start=1):
            var = tk.IntVar(value=getattr(A, name))
            self.vars[name] = var
            ttk.Label(body, text=label + ":").grid(row=row, column=0, sticky="w", pady=3)
            ttk.Spinbox(body, from_=minimum, to=3600, increment=5, width=7, textvariable=var
                        ).grid(row=row, column=1, padx=8, pady=3)
            ttk.Label(body, text=tip, style="Caption.TLabel", wraplength=380).grid(row=row, column=2, sticky="w")
        foot = ttk.Frame(self.win, padding=(14, 4, 14, 12))
        foot.pack(fill="x")
        ttk.Button(foot, text="Save", command=self.save).pack(side="left")
        ttk.Button(foot, text="Defaults", command=self.defaults).pack(side="left", padx=6)
        ttk.Button(foot, text="Close", command=self.win.destroy).pack(side="right")
        self.status = ttk.Label(foot, text="", style="Caption.TLabel")
        self.status.pack(side="left", padx=10)
        self.theme()

    def theme(self):
        self.win.configure(background=self.app.c["bg"])
        set_title_bar_dark(self.win, self.app.dark)

    def defaults(self):
        for name, value in A.timing_defaults().items():
            self.vars[name].set(value)
        self.status.configure(text="Defaults shown - press Save to keep them")

    def save(self):
        values = {}
        for name, var in self.vars.items():
            try:
                values[name] = int(var.get())
            except (tk.TclError, ValueError):
                self.status.configure(text=f"'{name}' must be a whole number of seconds")
                return
        A.apply_timings(values)  # clamps to each minimum
        for name, var in self.vars.items():
            var.set(getattr(A, name))
        A.save_settings(timings={name: getattr(A, name) for name in self.vars})
        A.log("Restart times saved: " + ", ".join(f"{n}={getattr(A, n)}s" for n in self.vars))
        self.status.configure(text="Saved")


class ObsSettingsWindow:
    """OBS port, WebSocket password and Twitch stream key. The two secrets are stored encrypted (Windows DPAPI: only
    this Windows user on this PC can read them back) and are never displayed again; they apply immediately."""

    LABELS = (("OBS_PASSWORD", "OBS WebSocket password:"), ("TWITCH_STREAM_KEY", "Twitch stream key:"))

    def __init__(self, app):
        self.app = app
        self.win = tk.Toplevel(app.root)
        self.win.title("OBS settings")
        self.win.transient(app.root)
        self.win.resizable(False, False)
        body = ttk.Frame(self.win, padding=(14, 12, 14, 6))
        body.pack(fill="both", expand=True)
        ttk.Label(body, style="Caption.TLabel", wraplength=560,
                  text="Used by 'Stream to OBS'. The password and stream key are saved encrypted for your Windows "
                       "account and are never shown again - type a new value to replace one, or press Clear. "
                       "Leave the stream key empty to stream to whatever service OBS already has set up."
                  ).grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 8))
        self.port = tk.StringVar(value=str(A.OBS_PORT))
        ttk.Label(body, text="OBS WebSocket port:").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(body, textvariable=self.port, width=8).grid(row=1, column=1, sticky="w", padx=8)
        self.fields = {}
        for row, (name, label) in enumerate(self.LABELS, start=2):
            var = tk.StringVar()
            entry = ttk.Entry(body, textvariable=var, width=34, show="•")
            ttk.Label(body, text=label).grid(row=row, column=0, sticky="w", pady=4)
            entry.grid(row=row, column=1, padx=8)
            state = ttk.Label(body, style="Caption.TLabel")
            state.grid(row=row, column=2, sticky="w")
            ttk.Button(body, text="Clear", width=6, command=lambda n=name: self.clear(n)).grid(row=row, column=3, padx=(6, 0))
            self.fields[name] = (var, entry, state)
        self.showVar = tk.BooleanVar(value=False)
        ttk.Checkbutton(body, text="Show what I type", variable=self.showVar, command=self.toggle_show
                        ).grid(row=4, column=1, sticky="w", padx=8, pady=(4, 0))
        foot = ttk.Frame(self.win, padding=(14, 6, 14, 12))
        foot.pack(fill="x")
        ttk.Button(foot, text="Save", command=self.save).pack(side="left")
        ttk.Button(foot, text="Close", command=self.win.destroy).pack(side="right")
        self.status = ttk.Label(foot, text="", style="Caption.TLabel")
        self.status.pack(side="left", padx=10)
        self.refresh()
        self.theme()

    def theme(self):
        self.win.configure(background=self.app.c["bg"])
        set_title_bar_dark(self.win, self.app.dark)

    def toggle_show(self):
        for _var, entry, _state in self.fields.values():
            entry.configure(show="" if self.showVar.get() else "•")

    def refresh(self):
        for name, (var, entry, state) in self.fields.items():
            if A.secret_is_stored(name):
                state.configure(text="● saved (encrypted)")
            elif getattr(A, name, None):
                state.configure(text="using the environment variable")
            else:
                state.configure(text="not set")

    def clear(self, name):
        try:
            A.set_secret(name, "")
        except OSError as e:
            self.status.configure(text=f"Couldn't clear it: {e}")
            return
        self.fields[name][0].set("")
        self.refresh()
        self.status.configure(text="Cleared")

    def save(self):
        port = self.port.get().strip()
        if not port.isdigit() or not 1 <= int(port) <= 65535:
            self.status.configure(text="The port must be a number from 1 to 65535")
            return
        A.OBS_PORT = str(int(port))
        A.save_settings(obs_port=A.OBS_PORT)
        for name, (var, entry, state) in self.fields.items():
            value = var.get().strip()
            if value:
                try:
                    A.set_secret(name, value)
                except OSError as e:
                    self.status.configure(text=f"Couldn't encrypt it: {e}")
                    return
                var.set("")  # never keep a secret in the window once it's saved
        self.refresh()
        self.status.configure(text="Saved - applies immediately")


class CombineWindow:
    """'Combine replays...': merges the replay files of a match (or of every known match) into one file each, by hand,
    for cases the automatic pass at start-up / save time did not cover. Never touches a match being recorded."""

    def __init__(self, app):
        self.app = app
        self.win = tk.Toplevel(app.root)
        self.win.title("Combine replay files")
        self.win.transient(app.root)
        self.win.resizable(False, False)
        self.thread = None
        body = ttk.Frame(self.win, padding=(14, 12, 14, 6))
        body.pack(fill="both", expand=True)
        ttk.Label(body, style="Caption.TLabel", wraplength=600,
                  text="A match that ended up as several .echoreplay files (a restart mid match, a relaunch) is combined into "
                       "ONE file: frames in time order, duplicates dropped, a blank line at each gap. The superseded files are "
                       "moved to Replays\\_merged_parts, never deleted, and the match report is rebuilt. This normally happens "
                       "by itself at every save and at start-up; use this when it did not."
                  ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 8))
        ttk.Label(body, text="Match id:").grid(row=1, column=0, sticky="w", pady=4)
        self.sidVar = tk.StringVar()
        ttk.Entry(body, textvariable=self.sidVar, width=40).grid(row=1, column=1, sticky="w", padx=8)
        ttk.Label(body, style="Caption.TLabel", text="blank = every match that has a report and more than one file"
                  ).grid(row=1, column=2, sticky="w")
        self.forceVar = tk.BooleanVar(value=True)
        ttk.Checkbutton(body, variable=self.forceVar, text="Force: also files written in the last 10 minutes and plain copies "
                        "of one capture (a match being recorded right now is still skipped)"
                        ).grid(row=2, column=0, columnspan=3, sticky="w", pady=(6, 0))
        foot = ttk.Frame(self.win, padding=(14, 6, 14, 12))
        foot.pack(fill="x")
        self.runBtn = ttk.Button(foot, text="Combine", command=self.run)
        self.runBtn.pack(side="left")
        ttk.Button(foot, text="Close", command=self.win.destroy).pack(side="right")
        self.status = ttk.Label(foot, text="", style="Caption.TLabel")
        self.status.pack(side="left", padx=10)
        self.win.configure(background=self.app.c["bg"])
        set_title_bar_dark(self.win, self.app.dark)

    def run(self):
        if self.thread is not None and self.thread.is_alive():
            return
        sid = self.sidVar.get().strip().upper()
        if sid and not A.SESSION_DIR_RE.match(sid):
            self.status.configure(text="That is not a match id (36 characters, like 49F3A4DC-8304-468A-9313-3115969FF410)")
            return
        if self.app.upgradeLock.locked():
            self.status.configure(text="The start-up maintenance is still combining - wait for it to finish")
            return
        self.runBtn.state(["disabled"])
        self.status.configure(text="Combining… (see the Log tab)")
        sessions, force = ([sid] if sid else None), bool(self.forceVar.get())
        A.log(f"Combine replays: {'match ' + sid if sid else 'every known match'}{' (forced)' if force else ''}")

        def work():
            try:
                n, skipped = A.combine_split_replays(sessions, force=force, busy=self.app.recording_now())
                text = f"Combined {n} match(es)" + (f", {skipped} skipped (being recorded)" if skipped else "")
                if sid and not n and not skipped:
                    text = "Nothing to combine: that match has one replay file (or none)"
            except Exception as e:
                A.log_error("combining replay files by hand")
                text = f"Failed: {e}"
            A.log("Combine replays: " + text)
            self.win.after(0, lambda: self.done(text))

        self.thread = threading.Thread(target=work, daemon=True, name="combine-replays")
        self.thread.start()

    def done(self, text):
        if self.win.winfo_exists():
            self.status.configure(text=text)
            self.runBtn.state(["!disabled"])


class Engine:
    """Runs the capture (APICapture.setup + run_capture) on a background thread."""

    def __init__(self):
        self.thread = None
        self.dispatcher = None
        self.state = "stopped"  # stopped -> starting -> running -> stopping -> stopped

    def start(self, instances):
        if self.thread is not None and self.thread.is_alive():
            return
        A.MAX_INSTANCES = instances
        A.stopEvent.clear()
        self.state = "starting"
        self.thread = threading.Thread(target=self._run, name="capture", daemon=False)
        self.thread.start()

    def _run(self):
        try:
            dispatcher = A.setup()
            if dispatcher is None:
                return
            self.dispatcher = dispatcher
            if not A.stopEvent.is_set():
                self.state = "running"
            A.run_capture(dispatcher)
        except Exception:
            A.log_error("running the capture")
        finally:
            self.state = "stopped"

    def stop(self):
        if self.state in ("starting", "running"):
            self.state = "stopping"
            A.stopEvent.set()


class FlowFrame(ttk.Frame):
    """A row of widgets that goes on to a second and a third row when the window is too narrow for one - like the
    words of a paragraph - so that nothing is ever out of sight in a small window (a plain row loses whatever does
    not fit: in a window 980 px wide half of the buttons were gone).

    Widgets are made with this frame as their parent and handed to add(), in the order they should stand. Those
    added with right=True stand at the right-hand end of the last row when there is room for all of them there,
    and start a row of their own when there is not. A widget can be taken out and put back with show(). `pad` is
    the room left around the whole (left, top, right, bottom)."""

    def __init__(self, parent, pad=(0, 0, 0, 0), gap=6, rowgap=6):
        super().__init__(parent)
        self.pad, self.gap, self.rowgap = pad, gap, rowgap
        self.items = []       # (widget, room before it when it is not the first of its row, right)
        self.hidden = set()   # the widgets that are not shown for now
        self.laid = None      # what the last arrangement was worked out for: (width, sizes, hidden)
        self.pending = False
        self.bind("<Configure>", self.changed)

    def add(self, widget, gap=None, right=False, shown=True):
        self.items.append((widget, self.gap if gap is None else gap, right))
        if not shown:
            self.hidden.add(widget)
        widget.bind("<Configure>", self.changed, add="+")  # (its text may change: "Stopped" -> "Stopping - saving ...")
        self.changed()
        return widget

    def show(self, widget, shown=True):
        """Take `widget` out of the row, or put it back where it was added."""
        if shown == (widget not in self.hidden):
            return
        if shown:
            self.hidden.discard(widget)
        else:
            self.hidden.add(widget)
            widget.place_forget()
        self.changed()

    def changed(self, event=None):
        if not self.pending:
            self.pending = True
            self.after_idle(self.arrange)

    def sizes(self):
        return [(w.winfo_reqwidth(), w.winfo_reqheight()) for w, _, _ in self.items]

    def rows_for(self, room, sizes, hidden):
        """Which widget stands where in a row `room` wide: a list of rows, each a list of (index, x)."""
        rows = []

        def flow(indices):
            row, x = [], 0
            for i in indices:
                gap = self.items[i][1] if row else 0
                if row and x + gap + sizes[i][0] > room:
                    rows.append(row)
                    row, x, gap = [], 0, 0
                row.append((i, x + gap))
                x += gap + sizes[i][0]
            if row:
                rows.append(row)
            return x

        def width(indices):
            return sum(sizes[i][0] for i in indices) + sum(self.items[i][1] for i in indices[1:])

        lefts = [i for i, item in enumerate(self.items) if not item[2] and item[0] not in hidden]
        rights = [i for i, item in enumerate(self.items) if item[2] and item[0] not in hidden]
        used = flow(lefts)  # (how much of the last row the left-hand ones take)
        if rights and used + (3 * self.gap if lefts else 0) + width(rights) <= room:
            if not rows:
                rows.append([])
            x = room - width(rights)
            for n, i in enumerate(rights):
                x += self.items[i][1] if n else 0
                rows[-1].append((i, x))
                x += sizes[i][0]
        else:
            flow(rights)
        return rows

    def height_for(self, width, hidden=None):
        """How high this row would be in a window `width` wide, with those widgets taken out."""
        left, top, right, bottom = self.pad
        sizes = self.sizes()
        rows = self.rows_for(max(1, width - left - right), sizes, self.hidden if hidden is None else hidden)
        return top + bottom + sum(max(sizes[i][1] for i, _ in row) for row in rows) + self.rowgap * max(0, len(rows) - 1)

    def arrange(self):
        self.pending = False
        if not self.winfo_exists():
            return
        width = self.winfo_width()
        if width <= 1:
            return  # (not on the screen yet)
        sizes = self.sizes()
        if (width, sizes, set(self.hidden)) == self.laid:
            return
        self.laid = (width, sizes, set(self.hidden))
        left, top, right, bottom = self.pad
        y = top
        for row in self.rows_for(max(1, width - left - right), sizes, self.hidden):
            height = max(sizes[i][1] for i, _ in row)
            for i, x in row:
                self.items[i][0].place(x=left + x, y=y + (height - sizes[i][1]) // 2)
            y += height + self.rowgap
        self.configure(height=max(top, y - self.rowgap) + bottom)


class Both:
    """Two labels that show the same thing (a number card and its small form): configure() goes to both."""

    def __init__(self, *labels):
        self.labels = labels

    def configure(self, **options):
        for label in self.labels:
            label.configure(**options)


class App:
    def __init__(self, root, dark=None):
        self.root = root
        self.engine = Engine()
        self.lines = queue.Queue()
        A.LOG_LISTENERS.append(self.lines.put)
        self.problems = 0
        self.fps = {}           # slot -> (match, frames, time, fps)
        self.closing = False
        self.updatePending = None   # path of a new build waiting to be installed (see UPDATE_CHECK_MS)
        self.updateIdleSince = None
        self.updateWarm = None      # the update's own --selftest run (Popen) before it may be installed
        self.updateWarmSince = 0.0
        self.installing = None      # (update path, restart recording afterwards) once the stop for it was requested
        self.upgradeLock = threading.Lock()
        self.settings = A.load_settings()  # folders / options saved last time override APICapture.py's defaults
        self.graphicsWin = None
        self.timingsWin = None
        self.obsWin = None
        self.dark = bool(self.settings.get("dark_mode", True)) if dark is None else dark
        self.c = THEMES["dark" if self.dark else "light"]
        root.title("ECRanked API Capture")
        root.geometry("1220x800")
        scale = root.winfo_fpixels("1i") / 96.0
        # (the rows of controls wrap and fold away as the window gets smaller: nothing is lost when it is small)
        root.minsize(int(MIN_WINDOW[0] * scale), int(MIN_WINDOW[1] * scale))
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.style = ttk.Style(root)
        self.style.theme_use("clam")  # the one built-in ttk theme that can be fully recoloured
        self.build()
        self.apply_theme()
        # Keep the list of ongoing games fresh while not recording too
        threading.Thread(target=self.poll_matches, daemon=True).start()
        self.refresh()
        root.after(800, self.setup_plugins)
        root.after(UPDATE_CHECK_MS, self.check_update)

    # ----------------------------------------------------------------- layout

    def build(self):
        # The controls. A row that wraps (FlowFrame): in a wide window everything is on one line with the folder and
        # tool buttons at the right; in a narrow one they go on to further lines instead of out of sight.
        self.level, self.fitPending = 0, False  # how much is folded away for want of room, see fit()
        self.top = top = FlowFrame(self.root, pad=(12, 10, 12, 4))
        top.pack(fill="x")
        self.startBtn = top.add(ttk.Button(top, text="▶  Start recording", command=self.start), gap=0)
        self.stopBtn = top.add(ttk.Button(top, text="■  Stop", command=self.stop))
        self.stateLabel = top.add(ttk.Label(top, text="● Stopped", style="State.TLabel"), gap=14)
        views = ttk.Frame(top)  # (a label and its box stay together when the row wraps)
        ttk.Label(views, text="Max spectator views:").pack(side="left")
        self.maxVar = tk.IntVar(value=A.MAX_INSTANCES)
        self.maxSpin = ttk.Spinbox(views, from_=1, to=A.MAX_VIEWS, width=4, textvariable=self.maxVar,
                                   command=self.limit_changed)  # can be changed while recording
        self.maxSpin.bind("<Return>", lambda e: self.limit_changed())
        self.maxSpin.bind("<FocusOut>", lambda e: self.limit_changed())
        self.maxSpin.pack(side="left", padx=(4, 0))
        top.add(views, gap=18)
        # OBS / Twitch streaming (merged from combat_stream_service.py); needs the simpleobsws package
        obs = ttk.Frame(top)
        self.obsVar = tk.BooleanVar(value=bool(A.OBS_ENABLED))
        self.obsCheck = ttk.Checkbutton(obs, text="Stream to OBS", variable=self.obsVar, command=self.obs_changed)
        self.obsCheck.pack(side="left")
        ttk.Button(obs, text="OBS settings…", command=self.open_obs_settings).pack(side="left", padx=(4, 0))
        top.add(obs, gap=14)
        self.scVar = tk.BooleanVar(value=bool(A.SCREEN_ERRORS_ENABLED))
        top.add(ttk.Checkbutton(top, text="Close on error screens", variable=self.scVar,
                                command=self.screen_errors_changed), gap=10)
        if A.simpleobsws is None:
            # This build can't stream. A saved "on" must not stay on: combat_stream_service.py stands by while it is,
            # so nothing would stream at all. With it off, the service controls OBS.
            if A.OBS_ENABLED:
                A.OBS_ENABLED = False
                A.save_settings(obs_stream=False)
            self.obsVar.set(False)
            self.obsCheck.configure(text="Stream to OBS (not in this build - use combat_stream_service.py)", state="disabled")
        self.updateLabel = top.add(ttk.Label(top, text="", style="Caption.TLabel"), gap=10)
        # The tools: a button each - or, in a window too small for that and the tables, one "Tools" button with
        # the same things in its menu (fit() decides).
        self.toolsMenu = tk.Menu(top, tearoff=False)
        self.toolButtons = []
        for text, command in (("Restart times…", self.open_timings), ("Game graphics…", self.open_graphics),
                              ("Hex lookup…", self.open_lookup), ("Combine replays…", self.open_combine),
                              ("Open stats folder", self.open_stats), ("Open replays folder", self.open_replays),
                              ("Open log file", self.open_log)):
            self.toolButtons.append(top.add(ttk.Button(top, text=text, command=command), right=True))
            self.toolsMenu.add_command(label=text, command=command)
        self.themeBtn = top.add(ttk.Button(top, command=self.toggle_theme, width=13), right=True)
        self.toolButtons.append(self.themeBtn)
        self.toolsMenu.add_separator()
        self.toolsMenu.add_command(label="", command=self.toggle_theme)  # (named in apply_theme)
        self.toolsBtn = top.add(ttk.Menubutton(top, text="Tools", menu=self.toolsMenu), right=True, shown=False)

        # Folders - saved as the new defaults; can only be changed while stopped
        self.pathsFrame = paths = ttk.Frame(self.root, padding=(12, 2, 12, 4))
        paths.pack(fill="x")
        paths.columnconfigure(1, weight=1)
        self.pathWidgets = []
        self.gameVar = tk.StringVar(value=os.path.normpath(A.GAME_DIR))
        self.replayVar = tk.StringVar(value=os.path.normpath(A.REPLAY_ROOT))
        self.gameCheck = self.path_row(paths, 0, f"Game folder ({A.SOURCE_EXE}):", self.gameVar, self.browse_game)
        self.replayCheck = self.path_row(paths, 1, "Replay folder:", self.replayVar, self.browse_replays)
        for var in (self.gameVar, self.replayVar):
            var.trace_add("write", lambda *args: self.check_paths())

        # What the spectator games show (README "Camera"): a check list. Each box is saved and used at once - the
        # recorder looks at these settings again every few seconds, so a change also reaches a match that is being
        # recorded. With nothing ticked the game's own camera is left alone.
        self.cameraRow = camera = FlowFrame(self.root, pad=(12, 0, 12, 4), gap=10)
        camera.pack(fill="x")
        camera.add(ttk.Label(camera, text="Spectator camera:"), gap=0)
        self.camVars, self.camBoxes = {}, {}
        for key, text in CAMERA_BOXES:
            self.camVars[key] = tk.BooleanVar()
            self.camBoxes[key] = camera.add(ttk.Checkbutton(camera, text=text, variable=self.camVars[key],
                                                            command=self.camera_changed))
        self.camNote = camera.add(ttk.Label(camera, text="", style="Caption.TLabel"), gap=14)
        self.camShown = None
        self.camera_show()

        # The five numbers. As cards: side by side, in two or three rows when the window is too narrow for that. In
        # a window too low for the cards and the tables: as one line of small numbers (cardStrip; fit() decides).
        self.cardsFrame = ttk.Frame(self.root, padding=(8, 4))
        self.cardsFrame.pack(fill="x")
        self.cardStrip = FlowFrame(self.root, pad=(14, 2, 12, 4), gap=20)
        self.cards, self.cardBoxes, self.cardCols = {}, [], 0
        for key, caption, short in (("games", "Ongoing combat games", "games on"), ("recording", "Recording now", "recording"),
                                    ("frames", "Frames captured", "frames"), ("saved", "Replays saved", "saved"),
                                    ("problems", "Errors / warnings", "errors")):
            box = ttk.Frame(self.cardsFrame, padding=(14, 8), style="Card.TFrame")
            value = ttk.Label(box, text="–", style="CardValue.TLabel")
            value.pack(anchor="w")
            ttk.Label(box, text=caption, style="CardCaption.TLabel").pack(anchor="w")
            small = ttk.Frame(self.cardStrip)
            smallValue = ttk.Label(small, text="–", style="StripValue.TLabel")
            smallValue.pack(side="left")
            ttk.Label(small, text=short, style="Caption.TLabel").pack(side="left", padx=(5, 0))
            self.cardStrip.add(small, gap=0 if not self.cardBoxes else None)
            self.cards[key] = Both(value, smallValue)
            self.cardBoxes.append(box)
        self.cardsFrame.bind("<Configure>", lambda e: self.arrange_cards())
        self.arrange_cards()

        self.panes = panes = ttk.PanedWindow(self.root, orient="vertical")
        panes.pack(fill="both", expand=True, padx=12, pady=(6, 4))

        box = ttk.LabelFrame(panes, text="Game instances", padding=6)
        self.slotTree = self.make_tree(box, (
            ("slot", "#", 36), ("exe", "Game exe", 95), ("port", "Port", 55), ("state", "State", 120),
            ("for", "For", 70), ("match", "Match", 95), ("map", "Map", 95), ("frames", "Frames", 85),
            ("fps", "FPS", 55), ("attempt", "Attempt", 65)))
        panes.add(box, weight=2)

        box = ttk.LabelFrame(panes, text="Ongoing public Echo Combat games", padding=6)
        self.gameTree = self.make_tree(box, (
            ("match", "Match", 95), ("map", "Map", 95), ("status", "Status", 110), ("players", "Players", 65),
            ("age", "Running for", 90), ("rec", "Recorded by", 110)))
        panes.add(box, weight=2)

        self.notebook = ttk.Notebook(panes)
        self.problemText = self.make_text(self.notebook)
        self.logText = self.make_text(self.notebook)
        self.notebook.add(self.problemText.master, text="Errors (0)")
        self.notebook.add(self.logText.master, text="Log")
        # A hidden tab can't scroll, so jump to the newest line when it is shown
        self.notebook.bind("<<NotebookTabChanged>>", lambda e: self.root.after_idle(self.scroll_to_end))
        panes.add(self.notebook, weight=3)
        ttk.Frame(self.root, height=8).pack(fill="x")
        self.root.bind("<Configure>", self.fit, add="+")
        for row in (self.top, self.cameraRow):  # (a row that got higher or lower: what it says has changed - a note
            row.bind("<Configure>", lambda e: self.fit(), add="+")  # about an update, say - and so has the room left)

    # How the window makes do with little room. Its rows of controls wrap (FlowFrame) and the cards re-stack, so
    # nothing is ever out of sight; but in a small window that would leave no room for the tables and the log. So
    # fit() folds things away, as little as will do: 0 nothing, 1 the number cards become one line of small numbers,
    # 2 the tool buttons become one "Tools" button with a menu as well. It is worked out afresh from the window's
    # size alone every time that changes, so it cannot flip to and fro.

    def fit(self, event=None):
        if event is not None and event.widget is not self.root:
            return  # (the window's own <Configure>, not those of everything in it)
        if not self.fitPending:
            self.fitPending = True
            self.root.after_idle(self.fit_now)

    def card_columns(self, width):
        """The number cards in as many columns as there is room for (5, 3, 2 or 1: four would leave one alone)."""
        least = CARD_MIN_WIDTH * self.root.winfo_fpixels("1i") / 96.0
        cols = 5 if width <= 1 else max(1, min(5, int((width - 16) // least)))
        return 3 if cols == 4 else cols

    def fit_now(self):
        self.fitPending = False
        width, height = self.root.winfo_width(), self.root.winfo_height()
        if width <= 1:
            return
        scale = self.root.winfo_fpixels("1i") / 96.0  # (the sizes below are for a screen at 100 %)
        tools = set(self.toolButtons)
        other = self.pathsFrame.winfo_reqheight() + self.cameraRow.height_for(width) + 30 * scale
        cardHeight = max(box.winfo_reqheight() for box in self.cardBoxes) + 4
        level = 2
        for trial in (0, 1, 2):
            top = self.top.height_for(width, {self.toolsBtn} if trial < 2 else tools)
            cards = (8 + -(-len(self.cardBoxes) // self.card_columns(width)) * cardHeight if trial == 0
                     else self.cardStrip.height_for(width))
            if height - top - other - cards >= TABLES_MIN * scale:
                level = trial
                break
        if level != self.level:
            self.level = level
            for button in self.toolButtons:
                self.top.show(button, level < 2)
            self.top.show(self.toolsBtn, level == 2)
            if level == 0:
                self.cardStrip.pack_forget()
                self.cardsFrame.pack(fill="x", before=self.panes)
            else:
                self.cardsFrame.pack_forget()
                self.cardStrip.pack(fill="x", before=self.panes)

    def arrange_cards(self):
        cols = self.card_columns(self.cardsFrame.winfo_width())
        if cols == self.cardCols:
            return
        self.cardCols = cols
        for i, box in enumerate(self.cardBoxes):
            box.grid(row=i // cols, column=i % cols, sticky="ew", padx=4, pady=2)
        for c in range(5):
            self.cardsFrame.columnconfigure(c, weight=1 if c < cols else 0, uniform="cards" if c < cols else "")

    def path_row(self, parent, row, label, var, browse):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8), pady=2)
        entry = ttk.Entry(parent, textvariable=var)
        entry.grid(row=row, column=1, sticky="ew", pady=2)
        entry.bind("<Return>", lambda e: self.save_paths())
        entry.bind("<FocusOut>", lambda e: self.save_paths())
        button = ttk.Button(parent, text="Browse…", command=browse)
        button.grid(row=row, column=2, padx=(6, 10), pady=2)
        check = ttk.Label(parent, text="")  # (as wide as what it says: in a small window the folder box gets the room)
        check.grid(row=row, column=3, sticky="w")
        self.pathWidgets += [entry, button]
        return check

    def make_tree(self, parent, cols):
        """A table: (key, heading, width at 100 % screen scaling) for each column. The columns share whatever width
        the table has - all a little wider in a wide window, all a little narrower in a narrow one - but none is made
        narrower than its heading, so in a small window every column is still there and can be told from the others
        (they were fixed numbers of pixels: at 125 % the last heading was cut off in a narrow window)."""
        tree = ttk.Treeview(parent, columns=[c[0] for c in cols], show="headings", height=4, selectmode="none")
        scale = self.root.winfo_fpixels("1i") / 96.0
        heading = tkfont.nametofont("TkHeadingFont")
        for key, title, width in cols:
            tree.heading(key, text=title, anchor="w")
            tree.column(key, width=int(width * scale), minwidth=heading.measure(title) + int(14 * scale), anchor="w",
                        stretch=True)
        tree.pack(fill="both", expand=True)
        return tree

    def make_text(self, parent):
        frame = ttk.Frame(parent)
        text = tk.Text(frame, wrap="none", font=("Consolas", 9), height=10, state="disabled",
                       relief="flat", borderwidth=0, highlightthickness=0, padx=6, pady=4)
        ys = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
        xs = ttk.Scrollbar(frame, orient="horizontal", command=text.xview)
        text.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        text.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        return text

    def apply_theme(self):
        c, s = self.c, self.style
        self.root.configure(background=c["bg"])
        s.configure(".", background=c["bg"], foreground=c["text"], fieldbackground=c["field"],
                    bordercolor=c["border"], lightcolor=c["border"], darkcolor=c["border"],
                    troughcolor=c["bg"], selectbackground=c["select"], selectforeground=c["text"],
                    insertcolor=c["text"], arrowcolor=c["text"], focuscolor=c["border"])
        s.configure("TFrame", background=c["bg"])
        s.configure("TLabel", background=c["bg"], foreground=c["text"])
        s.configure("Caption.TLabel", background=c["bg"], foreground=c["muted"], font=("Segoe UI", 9))
        s.configure("State.TLabel", background=c["bg"], font=("Segoe UI", 12, "bold"))
        s.configure("Card.TFrame", background=c["panel"], relief="solid", borderwidth=1)
        s.configure("CardValue.TLabel", background=c["panel"], foreground=c["text"], font=("Segoe UI", 20, "bold"))
        s.configure("CardCaption.TLabel", background=c["panel"], foreground=c["muted"], font=("Segoe UI", 9))
        s.configure("StripValue.TLabel", background=c["bg"], foreground=c["text"], font=("Segoe UI", 11, "bold"))
        s.configure("TButton", background=c["raised"], foreground=c["text"], padding=(10, 4), relief="flat")
        s.map("TButton", background=[("disabled", c["panel"]), ("pressed", c["border"]), ("active", c["hover"])],
              foreground=[("disabled", c["idle"])])
        s.configure("TMenubutton", background=c["raised"], foreground=c["text"], padding=(10, 4), relief="flat",
                    arrowcolor=c["text"])
        s.map("TMenubutton", background=[("pressed", c["border"]), ("active", c["hover"])])
        self.toolsMenu.configure(background=c["panel"], foreground=c["text"], activebackground=c["hover"],
                                 activeforeground=c["text"], borderwidth=0)
        self.toolsMenu.entryconfigure(self.toolsMenu.index("end"), label="Light mode" if self.dark else "Dark mode")
        s.configure("TSpinbox", fieldbackground=c["field"], foreground=c["text"], background=c["raised"])
        s.map("TSpinbox", fieldbackground=[("disabled", c["panel"])], foreground=[("disabled", c["idle"])])
        s.configure("TCheckbutton", background=c["bg"], foreground=c["text"], indicatorbackground=c["field"],
                    indicatorforeground=c["text"])
        s.map("TCheckbutton", background=[("active", c["bg"])], foreground=[("disabled", c["idle"])],
              indicatorbackground=[("disabled", c["panel"]), ("pressed", c["raised"])])
        s.configure("TCombobox", fieldbackground=c["field"], foreground=c["text"], background=c["raised"],
                    arrowcolor=c["text"])
        s.map("TCombobox", fieldbackground=[("readonly", c["field"])], foreground=[("readonly", c["text"])],
              selectbackground=[("readonly", c["field"])], selectforeground=[("readonly", c["text"])])
        for option, colour in (("background", "field"), ("foreground", "text"), ("selectBackground", "select"),
                               ("selectForeground", "text")):
            self.root.option_add(f"*TCombobox*Listbox.{option}", c[colour])  # the drop-down list
        s.configure("TEntry", fieldbackground=c["field"], foreground=c["text"], insertcolor=c["text"], padding=3)
        s.map("TEntry", fieldbackground=[("disabled", c["panel"])], foreground=[("disabled", c["idle"])])
        s.configure("TLabelframe", background=c["bg"])
        s.configure("TLabelframe.Label", background=c["bg"], foreground=c["muted"])
        s.configure("Treeview", background=c["panel"], fieldbackground=c["panel"], foreground=c["text"],
                    rowheight=24, borderwidth=0)
        s.configure("Treeview.Heading", background=c["raised"], foreground=c["text"], relief="flat")
        s.map("Treeview.Heading", background=[("active", c["hover"])])
        s.configure("TNotebook", background=c["bg"], borderwidth=0)
        s.configure("TNotebook.Tab", background=c["panel"], foreground=c["muted"], padding=(12, 4))
        s.map("TNotebook.Tab", background=[("selected", c["raised"])], foreground=[("selected", c["text"])])
        s.configure("TScrollbar", background=c["raised"], troughcolor=c["bg"])
        s.map("TScrollbar", background=[("active", c["hover"])])
        s.configure("TPanedwindow", background=c["bg"])
        s.configure("Sash", background=c["bg"], sashthickness=6, gripcount=0)
        for tree in (self.slotTree, self.gameTree):
            tree.tag_configure("recording", foreground=c["green"])
            tree.tag_configure("busy", foreground=c["blue"])
            tree.tag_configure("trouble", foreground=c["orange"])
            tree.tag_configure("idle", foreground=c["idle"])
        for text in (self.problemText, self.logText):
            text.configure(background=c["field"], foreground=c["text"], insertbackground=c["text"],
                           selectbackground=c["select"], selectforeground=c["text"])
            text.tag_configure("error", foreground=c["red"])
            text.tag_configure("warn", foreground=c["orange"])
        self.themeBtn.configure(text="☀  Light mode" if self.dark else "☾  Dark mode")
        self.check_paths()
        set_title_bar_dark(self.root, self.dark)
        if self.graphicsWin is not None and self.graphicsWin.win.winfo_exists():
            self.graphicsWin.theme()
        if self.timingsWin is not None and self.timingsWin.win.winfo_exists():
            self.timingsWin.theme()
        if self.obsWin is not None and self.obsWin.win.winfo_exists():
            self.obsWin.theme()

    def toggle_theme(self):
        self.dark = not self.dark
        self.c = THEMES["dark" if self.dark else "light"]
        A.save_settings(dark_mode=self.dark)
        self.apply_theme()
        self.update_state()
        self.update_tables()

    # ---------------------------------------------------------------- folders

    def check_paths(self):
        """Show whether the two folders are usable; True when recording can start."""
        game = self.gameVar.get().strip()
        gameOK = bool(game) and os.path.isfile(os.path.join(game, A.SOURCE_EXE))
        self.gameCheck.configure(text=f"✓ {A.SOURCE_EXE} found" if gameOK else f"✗ no {A.SOURCE_EXE} in this folder",
                                 foreground=self.c["green" if gameOK else "red"])
        replay = self.replayVar.get().strip()
        drive = os.path.splitdrive(replay)[0]
        if not replay:
            text, colour = "✗ choose a folder", "red"
        elif drive and not os.path.exists(drive + os.sep):
            text, colour = f"⚠ {drive} not there - saves to the fallback folder", "orange"
        else:
            text, colour = ("✓ folder exists" if os.path.isdir(replay) else "✓ will be created"), "green"
        self.replayCheck.configure(text=text, foreground=self.c[colour])
        return gameOK and bool(replay)

    def save_paths(self):
        if self.engine.state != "stopped":
            return
        game, replay = self.gameVar.get().strip(), self.replayVar.get().strip()
        if (game or A.GAME_DIR) == A.GAME_DIR and (replay or A.REPLAY_ROOT) == A.REPLAY_ROOT:
            return  # nothing changed: don't rewrite the settings file on every focus change
        if game:
            A.GAME_DIR = game
        if replay:
            A.REPLAY_ROOT = replay
        A.save_settings(game_dir=A.GAME_DIR, replay_dir=A.REPLAY_ROOT)

    def browse_game(self):
        path = filedialog.askdirectory(parent=self.root, title=f"Folder that contains {A.SOURCE_EXE}",
                                       initialdir=self.gameVar.get() or None, mustexist=True)
        if path:
            self.gameVar.set(os.path.normpath(path))
            self.save_paths()

    def browse_replays(self):
        path = filedialog.askdirectory(parent=self.root, title="Folder to save replays in",
                                       initialdir=self.replayVar.get() or None)
        if path:
            self.replayVar.set(os.path.normpath(path))
            self.save_paths()

    # ---------------------------------------------------------------- actions

    def limit_changed(self):
        """'Max spectator views' changed: saved as the default, and applied at once if recording."""
        try:
            n = int(self.maxVar.get())
        except (tk.TclError, ValueError):
            return
        n = max(1, min(A.MAX_VIEWS, n))
        if n != self.maxVar.get():
            self.maxVar.set(n)
        A.save_settings(max_instances=n)
        d = self.engine.dispatcher
        if self.engine.state == "running" and d is not None:
            d.set_user_limit(n)
        else:
            A.MAX_INSTANCES = n

    def camera_show(self):
        """Set the 'Spectator camera' check list to what the recorder is using (also after the settings file was
        changed by hand: the recorder reads it again every few seconds)."""
        state = (A.CAMERA, A.CAMERA_ROOM, A.CAMERA_FIXED, A.CAMERA_WAR_ROOMS, A.camera_director is not None, A.CAMERA_BEHIND,
                 A.CAMERA_WAR_OWN)
        if state == self.camShown:
            return
        self.camShown = state
        director = A.CAMERA == "director" and A.camera_director is not None
        self.camVars["director"].set(director)
        self.camVars["behind"].set(director and A.CAMERA_BEHIND)
        self.camVars["fixed"].set(director and A.CAMERA_FIXED)
        self.camVars["war_rooms"].set(director and A.CAMERA_WAR_ROOMS)
        self.camVars["war_own"].set(director and A.CAMERA_WAR_ROOMS and A.CAMERA_WAR_OWN)
        self.camVars["room"].set(A.CAMERA != "game" and A.CAMERA_ROOM)
        for key in ("behind", "fixed", "war_rooms"):  # parts of following the action
            self.camBoxes[key].state(["!disabled"] if director else ["disabled"])
        self.camBoxes["war_own"].state(["!disabled"] if director and A.CAMERA_WAR_ROOMS else ["disabled"])  # (a part of the war rooms)
        if A.camera_director is None:
            self.camBoxes["director"].state(["disabled"])
            note = "(following the action is not in this build)"
        elif A.CAMERA == "game" or (A.CAMERA == "room" and not A.CAMERA_ROOM):
            note = "off - the game's own camera"
        else:
            note = ""  # (a change is used within 5 s, also by a match being recorded: README "Camera")
        self.camNote.configure(text=note)

    def camera_changed(self):
        """A box of the 'Spectator camera' check list was ticked or cleared: saved as the default and used at once,
        also by a match that is being recorded (a game whose camera the recorder has taken goes to the game's own
        follow view when everything is switched off: the game never takes its camera back by itself)."""
        was = self.camShown
        director, room = bool(self.camVars["director"].get()), bool(self.camVars["room"].get())
        if was is not None and was[0] == "director":  # (their boxes are greyed out otherwise and keep what was saved)
            A.CAMERA_FIXED, A.CAMERA_WAR_ROOMS = bool(self.camVars["fixed"].get()), bool(self.camVars["war_rooms"].get())
            A.CAMERA_BEHIND = bool(self.camVars["behind"].get())
            if was[3]:  # (the war rooms were on: its box was not greyed out)
                A.CAMERA_WAR_OWN = bool(self.camVars["war_own"].get())
        A.CAMERA = "director" if director else "room" if room else "game"
        A.CAMERA_ROOM = room
        A.save_settings(camera=A.CAMERA, camera_room=A.CAMERA_ROOM, camera_fixed=A.CAMERA_FIXED,
                        camera_war_rooms=A.CAMERA_WAR_ROOMS, camera_war_own=A.CAMERA_WAR_OWN, camera_behind=A.CAMERA_BEHIND)
        parts = [text for key, text in CAMERA_BOXES
                 if (key == "director" and director) or (key == "room" and room)
                 or (director and ((key == "fixed" and A.CAMERA_FIXED) or (key == "war_rooms" and A.CAMERA_WAR_ROOMS)
                                   or (key == "war_own" and A.CAMERA_WAR_ROOMS and A.CAMERA_WAR_OWN)
                                   or (key == "behind" and A.CAMERA_BEHIND)))]
        A.log("Spectator camera: " + ("; ".join(parts).lower() if parts else "off - the game's own camera"))
        self.camera_show()

    def screen_errors_changed(self):
        """'Close on error screens' toggled: saved as the default and applied at once."""
        A.SCREEN_ERRORS_ENABLED = bool(self.scVar.get())
        A.save_settings(screen_errors=A.SCREEN_ERRORS_ENABLED)

    def obs_changed(self):
        """'Stream to OBS' toggled: saved as the default, used the next time recording starts."""
        A.OBS_ENABLED = bool(self.obsVar.get())
        A.save_settings(obs_stream=A.OBS_ENABLED)
        if self.engine.state == "running":
            A.log("Stream to OBS " + ("enabled" if A.OBS_ENABLED else "disabled")
                  + " - takes effect the next time recording is started")

    def setup_plugins(self):
        """Unpack the bundled combat stats plugin DLLs (nothing to do when running from source)."""
        for note in A.ensure_stats_plugins() if A.BUNDLED_FILES else ():
            A.log("Stats plugins: " + note)
        if self.upgradeLock.acquire(blocking=False):  # already running (Start pressed during a scan): don't overlap it
            threading.Thread(target=self.upgrade_data_files, daemon=True, name="upgrade-formats").start()
        supported, text = A.echovr_build_supported()
        if supported is not True:
            A.log(("WARNING: " if supported is False else "") + "Stats plugins: " + text)

    def upgrade_data_files(self):
        """Older JSON files -> current format. The first run reads every data file, which can take minutes: never run on the UI thread."""
        try:
            import upgrade_formats
            upgrade_formats.main()
        except Exception as e:
            A.log(f"Could not upgrade older data files: {e}")
        try:
            # matches an earlier version left as several replay files (a restart mid match) are combined into one
            n, skipped = A.combine_split_replays(busy=self.recording_now())
            if n or skipped:
                A.log(f"Combined the split replay files of {n} match(es) into one file each"
                      + (f"; {skipped} left for later (files still changing or being recorded)" if skipped else ""))
        except Exception:
            A.log_error("combining split replays")
        finally:
            self.upgradeLock.release()

    def recording_now(self):
        """Match ids the views are busy with right now (never to be touched by maintenance)."""
        d = self.engine.dispatcher
        if d is None:
            return set()
        with d.lock:
            return {s.sessionId for s in d.slots if s.sessionId}

    def open_combine(self):
        if getattr(self, "combineWin", None) is not None and self.combineWin.win.winfo_exists():
            self.combineWin.win.lift()
            return
        self.combineWin = CombineWindow(self)

    # --------------------------------------------------------------- updating the program itself

    @staticmethod
    def update_file():
        """The waiting new build (<exe>.update.exe next to the running .exe), or None. Only for the standalone .exe."""
        if not getattr(sys, "frozen", False):
            return None
        path = os.path.splitext(sys.executable)[0] + ".update.exe"
        return path if os.path.isfile(path) else None

    def check_update(self):
        try:
            self.poll_update()
        except Exception:
            A.log_error("checking for an update")
        self.root.after(UPDATE_CHECK_MS, self.check_update)

    def set_hold(self, hold):
        d = self.engine.dispatcher
        if d is not None and d.hold != hold:
            d.hold = hold
            A.log("Update waiting: no new matches are started until it is installed" if hold
                  else "Update on hold: recording new matches again")

    def poll_update(self):
        path = self.update_file()
        if path is None:
            if self.updatePending:
                A.log("The waiting update file is gone - nothing to install")
            self.updatePending = self.updateIdleSince = self.installing = self.updateWarm = None
            self.updateLabel.configure(text="")
            self.set_hold(False)
            return
        if self.installing:
            if self.engine.state == "stopped":
                self.install_update(*self.installing)
            return
        try:
            age, size = time.time() - os.path.getmtime(path), os.path.getsize(path)
            with open(path, "rb") as f:
                head = f.read(2)
        except OSError:
            return  # still being written
        if age < UPDATE_SETTLE_SECONDS:
            return
        if size < UPDATE_MIN_SIZE or head != b"MZ":
            bad = path + ".bad"
            try:
                os.replace(path, bad)
            except OSError:
                pass
            A.log(f"WARNING: {os.path.basename(path)} is not a complete program ({size} bytes) - renamed to "
                  f"{os.path.basename(bad)}, not installed")
            return
        if self.updatePending != path:
            self.updatePending, self.updateIdleSince = path, None
            A.log(f"Update found: {os.path.basename(path)} ({size / 1e6:.1f} MB). It is installed as soon as no match "
                  f"is being recorded or saved for {UPDATE_IDLE_SECONDS}s - never during a match.")
            # Run the new build once now (--selftest: no window, exits at once) while this one keeps recording. The first
            # launch of a new program can be held up for minutes by the system's checks: that must not happen after the swap.
            try:
                self.updateWarm = subprocess.Popen([path, "--selftest"], cwd=os.path.dirname(path), close_fds=True,
                                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.updateWarmSince = time.time()
            except OSError as e:
                A.log(f"WARNING: the update could not be started for its self-test ({e}) - not installed")
                self.updateWarm = None
                self.updatePending = None
                return
        warm = getattr(self, "updateWarm", None)
        if warm is not None and warm.poll() is None:
            if time.time() - self.updateWarmSince > 1800:
                A.log("WARNING: the update's self-test has not finished after 30 minutes - giving up on it")
                warm.kill()
                self.updateWarm, self.updatePending = None, None
                return
            self.updateLabel.configure(text="⬆ Update found - checking it (self-test)…", foreground=self.c["orange"])
            return
        if warm is not None and warm.returncode != 0:
            bad = path + ".bad"
            try:
                os.replace(path, bad)
            except OSError:
                pass
            A.log(f"WARNING: the update failed its self-test (exit code {warm.returncode}) - renamed to {os.path.basename(bad)}, not installed")
            self.updateWarm, self.updatePending = None, None
            return
        state, d = self.engine.state, self.engine.dispatcher
        if self.upgradeLock.locked():  # the start-up maintenance (format upgrade, combining split replays) is still at work
            idle, why = False, "waiting for the data maintenance to finish"
        elif state == "stopped":
            idle, why = True, ""
        elif state == "running" and d is not None:
            idle = d.idle()
            why = "" if idle else "waiting for the current match / save to finish"
            self.set_hold(idle)  # once idle, don't start new matches while the idle period runs out
        else:
            idle, why = False, f"waiting ({state})"
        if not idle:
            self.updateIdleSince = None
            self.updateLabel.configure(text=f"⬆ Update ready - {why}", foreground=self.c["orange"])
            return
        self.updateIdleSince = self.updateIdleSince or time.time()
        left = UPDATE_IDLE_SECONDS - (time.time() - self.updateIdleSince)
        if left > 0:
            self.updateLabel.configure(text=f"⬆ Update ready - installing in {int(left) + 1}s unless a match starts",
                                       foreground=self.c["orange"])
            return
        restart = state != "stopped"
        self.installing = (path, restart)
        self.updateLabel.configure(text="⬆ Installing the update…", foreground=self.c["orange"])
        if restart:
            A.log("Installing the update now: nothing is being recorded or saved")
            self.engine.stop()  # quick: nothing to save; the install happens once the engine reports stopped
        else:
            self.install_update(path, restart)

    def install_update(self, path, restart):
        """Swap the .exe for the update and start the new build. Done by a small helper that waits for this process to
        exit first (a running .exe cannot always be moved); the old build stays as <exe>.prev.exe."""
        exe = sys.executable
        folder = os.path.dirname(exe)
        stem = os.path.splitext(exe)[0]
        prev, script, logFile = stem + ".prev.exe", stem + ".update.ps1", os.path.join(folder, "update.log")
        args = ["--updated-from", str(os.getpid())] + (["--start"] if restart else [])
        ps = f'''$ErrorActionPreference = 'Continue'
$exe = {ps_quote(exe)}; $new = {ps_quote(path)}; $prev = {ps_quote(prev)}; $log = {ps_quote(logFile)}
function Say($m) {{ "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $m" | Out-File -FilePath $log -Append -Encoding utf8 }}
Say "update helper started, waiting for process {os.getpid()} to exit"
try {{ Wait-Process -Id {os.getpid()} -Timeout 300 -ErrorAction SilentlyContinue }} catch {{}}
$ok = $false
for ($i = 0; $i -lt 60 -and -not $ok; $i++) {{
  try {{
    if (Test-Path $prev) {{ Remove-Item $prev -Force -ErrorAction Stop }}
    Move-Item $exe $prev -Force -ErrorAction Stop
    try {{ Move-Item $new $exe -Force -ErrorAction Stop }} catch {{ Move-Item $prev $exe -Force; throw }}
    $ok = $true
  }} catch {{ Say "attempt $i failed: $($_.Exception.Message)"; Start-Sleep -Seconds 2 }}
}}
function Launch($path, $argString) {{
  # not Start-Process: through the shell it has blocked for up to 10 minutes on this exe (seen 2026-11-09).
  # (Windows PowerShell 5.1 / .NET Framework: a plain Arguments string, ArgumentList does not exist there.)
  $psi = New-Object System.Diagnostics.ProcessStartInfo
  $psi.FileName = $path; $psi.WorkingDirectory = {ps_quote(folder)}; $psi.UseShellExecute = $false; $psi.Arguments = $argString
  foreach ($k in @($psi.EnvironmentVariables.Keys)) {{ if ($k -match '^_(PYI|MEI)') {{ $psi.EnvironmentVariables.Remove($k) }} }}  # see install_update
  return [System.Diagnostics.Process]::Start($psi)
}}
function Alive($p, $since) {{
  # A onefile exe is up once its child process exists; the launcher alone, for minutes, means it is stuck at start
  # (seen 2026-11-09 10:10: a freshly installed build sat 5 min with one thread and no log line). A new recorder log
  # line counts too.
  if ($p.HasExited) {{ return $false }}
  if (@(Get-CimInstance Win32_Process -Filter "ParentProcessId = $($p.Id)" -ErrorAction SilentlyContinue).Count -gt 0) {{ return $true }}
  $recLog = Join-Path (Split-Path -Parent $exe) 'APICapture.log'
  return ((Test-Path $recLog) -and ((Get-Item $recLog).LastWriteTime -gt $since))
}}
function StartChecked($path, $argString, $what) {{
  for ($try = 1; $try -le 3; $try++) {{
    $since = Get-Date
    $p = Launch $path $argString
    Say "started $what (pid $($p.Id), try $try)"
    for ($w = 0; $w -lt 45; $w++) {{
      Start-Sleep -Seconds 2
      if (Alive $p $since) {{ Say "$what is running (pid $($p.Id))"; return $true }}
      if ($p.HasExited) {{ break }}
    }}
    if ($p.HasExited) {{ Say "$what exited at once (code $($p.ExitCode))"; return $false }}
    Say "$what did not come up within 90 s (pid $($p.Id) stuck at launch) - closing it and trying again"
    try {{ Stop-Process -Id $p.Id -Force -ErrorAction Stop }} catch {{}}
    Start-Sleep -Seconds 2
  }}
  return $false
}}
if (-not $ok) {{ Say "could not swap the files - starting the old build again"; StartChecked $exe {ps_quote("--start" if restart else "")} 'the old build' | Out-Null; exit 1 }}
Say "installed $new as $exe (old build kept as $prev)"
if (StartChecked $exe {ps_quote(subprocess.list2cmdline(args))} 'the new build') {{ exit 0 }}
Say "the new build could not be started - going back to the previous build (the new one is kept as .failed.exe)"
try {{
  Move-Item $exe ($exe -replace '\\.exe$', '.failed.exe') -Force -ErrorAction Stop
  Move-Item $prev $exe -Force -ErrorAction Stop
}} catch {{ Say "rollback failed: $($_.Exception.Message)" }}
StartChecked $exe {ps_quote("--start" if restart else "")} 'the previous build' | Out-Null
exit 2
'''
        try:
            with open(script, "w", encoding="utf-8-sig") as f:
                f.write(ps)
            # Own process group + no window. NEVER add DETACHED_PROCESS (0x8): with it PowerShell exits 0 at once without
            # running the script (2026-11-09: the recorder stayed down after the swap because of exactly that).
            # The helper must not hand this program's own start-up variables (_PYI_..., set by the onefile launcher) to
            # the build it starts: with them a build at the same path takes itself for a child of this, closed, copy and
            # exits at once (2026-11-10: the new build AND the rollback both "exited at once (code -1)"; the recorder
            # stayed down until it was started by hand. Reproduced with --selftest; a clean environment starts fine).
            env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("_PYI", "_MEI"))}
            subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", script],
                             cwd=folder, close_fds=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             env=env,
                             creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as e:
            A.log(f"ERROR: could not start the update helper ({e}) - the update stays where it is")
            self.installing = None
            self.set_hold(False)
            return
        A.log(f"Closing to install the update ({os.path.basename(path)}); the previous build is kept as {os.path.basename(prev)}"
              + (" - recording resumes in the new build" if restart else ""))
        self.closing = True
        self.root.after(200, self.root.destroy)

    def start(self):
        self.setup_plugins()
        if not self.check_paths():
            messagebox.showerror("Can't start yet",
                                 f"Choose the folder that contains {A.SOURCE_EXE} and a replay folder first.")
            return
        try:
            n = int(self.maxVar.get())
        except (tk.TclError, ValueError):
            n = A.MAX_INSTANCES
        n = max(1, min(A.MAX_VIEWS, n))
        self.maxVar.set(n)
        self.save_paths()
        A.save_settings(max_instances=n)
        self.fps.clear()
        self.engine.start(n)

    def stop(self):
        self.engine.stop()

    def open_replays(self):
        path = A.replay_root()
        try:
            os.makedirs(path, exist_ok=True)
            os.startfile(path)
        except OSError as e:
            messagebox.showerror("Can't open the replay folder", str(e))

    def open_lookup(self):
        """Window for looking up any hex value / address / name collected from Echo VR (see reference_lookup.py)."""
        if getattr(self, "lookupWin", None) is not None and self.lookupWin.winfo_exists():
            self.lookupWin.lift()
            return
        try:
            import reference_lookup
        except ImportError:
            messagebox.showerror("Hex lookup", "reference_lookup.py is missing next to this program.")
            return
        win = self.lookupWin = tk.Toplevel(self.root)
        win.title("Hex lookup - Echo VR reference")
        win.geometry("980x520")
        scale = self.root.winfo_fpixels("1i") / 96.0
        win.minsize(int(480 * scale), int(220 * scale))  # (smaller, the box to type in would have no room)
        win.configure(background=self.c["bg"])
        set_title_bar_dark(win, self.dark)
        bar = ttk.Frame(win, padding=(12, 10, 12, 4))
        bar.pack(fill="x")
        ttk.Label(bar, text="Hex value, code address, offset or name:").pack(side="left")
        query = tk.StringVar()
        lookBtn = ttk.Button(bar, text="Look up")
        lookBtn.pack(side="right")  # (before the box it belongs to: the box gives way in a narrow window, not the button)
        entry = ttk.Entry(bar, textvariable=query, width=44)
        entry.pack(side="left", padx=8, fill="x", expand=True)
        box = self.make_text(win)
        box.master.pack(fill="both", expand=True, padx=12, pady=(4, 12))
        box.configure(wrap="word", background=self.c["field"], foreground=self.c["text"])

        def run(*_):
            box.configure(state="normal")
            box.delete("1.0", "end")
            box.insert("end", "\n\n".join(reference_lookup.lookup(query.get())))
            box.configure(state="disabled")

        lookBtn.configure(command=run)
        entry.bind("<Return>", run)
        entry.focus_set()
        query.set("0xe32dc7c8d08948b5")
        run()

    def open_stats(self):
        try:
            os.makedirs(A.COMBAT_STATS_DIR, exist_ok=True)
            os.startfile(A.COMBAT_STATS_DIR)
        except OSError as e:
            messagebox.showerror("Can't open the stats folder", str(e))

    def open_graphics(self):
        if self.graphicsWin is not None and self.graphicsWin.win.winfo_exists():
            self.graphicsWin.win.lift()
            return
        if not os.path.isfile(ECHO_SETTINGS):
            messagebox.showerror("Settings file not found", f"Echo VR's settings file isn't here:\n{ECHO_SETTINGS}")
            return
        self.graphicsWin = GraphicsWindow(self)

    def open_obs_settings(self):
        if self.obsWin is not None and self.obsWin.win.winfo_exists():
            self.obsWin.win.lift()
            return
        self.obsWin = ObsSettingsWindow(self)

    def open_timings(self):
        if self.timingsWin is not None and self.timingsWin.win.winfo_exists():
            self.timingsWin.win.lift()
            return
        self.timingsWin = TimingsWindow(self)

    def open_log(self):
        if A.LOG_FILE and os.path.isfile(A.LOG_FILE):
            os.startfile(A.LOG_FILE)
        else:
            messagebox.showinfo("No log yet", "Nothing has been logged yet.")

    def on_close(self):
        if self.engine.state != "stopped":
            if not messagebox.askyesno("Stop recording?",
                                       "Recording is running.\n\nStop it, save what was captured and close?"):
                return
            self.engine.stop()
            self.closing = True  # the window closes once everything is saved
            return
        self.root.destroy()

    def poll_matches(self):
        failing = False
        while True:
            if self.engine.state == "stopped":
                try:
                    A.matchList.refresh()
                    if failing:
                        A.log("Match list is available again")
                    failing = False
                except Exception as e:
                    if not failing:  # say it once, not every poll
                        A.log(f"WARNING: could not refresh the match list: {type(e).__name__}: {e}")
                    failing = True
            time.sleep(A.MATCHES_POLL)

    # --------------------------------------------------------------- updating

    def refresh(self):
        try:
            self.drain_log()
            self.update_state()
            self.update_tables()
            A.camera_setting(time.time())  # (the settings file may have been changed by hand - also while stopped)
            self.camera_show()
        except Exception:
            A.log_error("updating the window")
        if self.closing and self.engine.state == "stopped":
            self.root.destroy()
            return
        self.root.after(REFRESH_MS, self.refresh)

    def scroll_to_end(self):
        for text in (self.problemText, self.logText):
            if text.winfo_ismapped():
                text.see("end")

    def append(self, text, line, tag=None):
        atEnd = text.yview()[1] >= 0.999
        text.configure(state="normal")
        text.insert("end", line + "\n", tag or ())
        count = int(text.index("end-1c").split(".")[0])
        if count > MAX_LOG_LINES:
            text.delete("1.0", f"{count - MAX_LOG_LINES}.0")
        text.configure(state="disabled")
        if atEnd:
            text.see("end")

    def drain_log(self):
        for _ in range(500):
            try:
                line = self.lines.get_nowait()
            except queue.Empty:
                break
            if "ERROR" in line or "Traceback" in line:
                tag = "error"
            elif any(m in line for m in WARNING_MARKERS):
                tag = "warn"
            else:
                tag = None
            self.append(self.logText, line, tag)
            if tag:
                self.problems += 1
                self.append(self.problemText, line, tag)
        self.notebook.tab(0, text=f"Errors ({self.problems})")

    def update_state(self):
        state = self.engine.state
        text, colour = {"stopped": ("● Stopped", "idle"),
                        "starting": ("● Starting…", "orange"),
                        "running": ("● Recording", "green"),
                        "stopping": ("● Stopping – saving replays…", "orange")}[state]
        self.stateLabel.configure(text=text, foreground=self.c[colour])
        self.startBtn.state(["!disabled"] if state == "stopped" and not self.closing else ["disabled"])
        self.stopBtn.state(["!disabled"] if state in ("starting", "running") else ["disabled"])
        for widget in self.pathWidgets:
            widget.state(["!disabled"] if state == "stopped" else ["disabled"])

    def fps_for(self, s, now):
        prev = self.fps.get(s["slot"])
        fps = 0.0
        if prev and prev[0] == s["sid"] and now > prev[2]:
            rate = (s["frames"] - prev[1]) / (now - prev[2])
            fps = rate if prev[3] is None else 0.6 * prev[3] + 0.4 * rate
            self.fps[s["slot"]] = (s["sid"], s["frames"], now, fps)
        else:
            self.fps[s["slot"]] = (s["sid"], s["frames"], now, None)
        return fps

    def update_tables(self):
        now = time.time()
        d = self.engine.dispatcher
        snap = d.snapshot() if d else None
        slots = snap["slots"] if snap else []
        matches, updated = A.matchList.snapshot()
        recordedBy = {s["sid"]: s["slot"] for s in slots if s["sid"]}

        rows = {}
        for s in slots:
            state, busy = s["status"], bool(s["sid"])
            fps = self.fps_for(s, now)
            tag = ("recording" if state == "recording" else "idle" if state == "idle"
                   else "trouble" if state in TROUBLE_STATES else "busy")
            rows[str(s["slot"])] = ((s["slot"], s["exe"], s["port"], state,
                                     ago(now - s["since"]) if state != "idle" else "",
                                     short(s["sid"]), friendly_map(s["map"]),
                                     f"{s['frames']:,}" if busy else "",
                                     f"{fps:.1f}" if state == "recording" else "",
                                     f"{s['attempt']}/{A.MAX_ATTEMPTS}" if busy else ""), tag)
        self.sync(self.slotTree, rows)

        rows = {}
        nowUtc = datetime.now(timezone.utc)
        for m in sorted(matches, key=lambda m: m["created"] or EPOCH, reverse=True):
            age = ago((nowUtc - m["created"]).total_seconds()) if m["created"] else ""
            recorded = m["sid"] in recordedBy
            rows[m["sid"]] = ((short(m["sid"]), friendly_map(m["level"]), m["status"].replace("_", " "),
                               m["players"], age, f"slot {recordedBy[m['sid']]}" if recorded else "—"),
                              "recording" if recorded else "idle")
        self.sync(self.gameTree, rows)

        fresh = updated and now - updated <= A.MATCHES_POLL * 6
        recording = sum(1 for s in slots if s["status"] == "recording")
        ongoing = sum(1 for m in matches if m["status"] not in A.SKIP_STATUSES)  # finished games don't count
        self.cards["games"].configure(text=str(ongoing) if fresh else "–")
        self.cards["recording"].configure(text=f"{recording} / {snap['limit']}" if snap else "0")
        self.cards["frames"].configure(text=f"{sum(s['framesTotal'] for s in slots):,}")
        self.cards["saved"].configure(text=str(A.STATS["saved"]))
        self.cards["problems"].configure(text=str(self.problems),
                                         foreground=self.c["red"] if self.problems else self.c["text"])

    @staticmethod
    def sync(tree, rows):
        """Update a table in place (no flicker): rows = {row id: (values, tag)}."""
        existing = set(tree.get_children())
        for iid in existing - set(rows):
            tree.delete(iid)
        for i, (iid, (values, tag)) in enumerate(rows.items()):
            if iid in existing:
                tree.item(iid, values=values, tags=(tag,))
            else:
                tree.insert("", "end", iid=iid, values=values, tags=(tag,))
            tree.move(iid, "", i)


def main():
    if "--selftest" in sys.argv:  # prints what this copy contains, without opening a window
        lines = [f"APICapture module: {getattr(A, '__file__', '?')}",
                 f"bundled files: { {k: len(v) for k, v in A.BUNDLED_FILES.items()} }",
                 f"echovr build: {A.echovr_build_supported()}",
                 f"frozen exe: {getattr(sys, 'frozen', False)}", f"data root: {os.environ.get('ECRANKED_DIR') or 'default'}"]
        director = getattr(A, "camera_director", None)
        geometry = getattr(director, "map_geometry", None)
        lines.append(f"camera: {getattr(A, 'CAMERA', '?')} (celebration room {getattr(A, 'CAMERA_ROOM', '?')}, fixed "
                     f"cameras {getattr(A, 'CAMERA_FIXED', '?')}, war rooms {getattr(A, 'CAMERA_WAR_ROOMS', '?')}), "
                     f"director {'loaded' if director else 'MISSING'}, walls for {len(geometry.GRIDS) if geometry else 0} "
                     f"map(s), {sum(len(c) for c in geometry.STATIC_CAMERAS.values()) if geometry else 0} fixed cameras")
        text = "\n".join(lines) + "\n"
        print(text)
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(A.__file__)), "selftest.txt"), "w", encoding="utf-8") as f:
                f.write(text)
        except OSError:
            pass
        return
    if getattr(sys, "frozen", False):
        # The windowed .exe has nowhere to print to. Don't keep whatever stdout/stderr it inherited from the program
        # that launched it (e.g. a terminal's pipe, which breaks once that terminal closes - see A.log).
        try:
            sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")
        except OSError:
            pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # sharp text on high-DPI screens
    except Exception:
        pass
    if "--updated-from" in sys.argv:  # started by the update helper: the old build may still be closing
        try:
            old = int(sys.argv[sys.argv.index("--updated-from") + 1])
            for _ in range(60):
                if not psutil.pid_exists(old):
                    break
                time.sleep(0.5)
        except (ValueError, IndexError):
            pass
    root = tk.Tk()
    app = App(root, dark=False if "--light" in sys.argv else True if "--dark" in sys.argv else None)
    if "--updated-from" in sys.argv:
        A.log(f"Update installed: now running {os.path.basename(sys.executable)} built "
              f"{datetime.fromtimestamp(os.path.getmtime(sys.executable)):%Y-%m-%d %H:%M}")
    if "--start" in sys.argv:
        root.after(300, app.start)
    if app.settings.get("stream_service", True):  # combat_stream_service.py, on a background thread
        root.after(500, A.start_stream_service)
    root.mainloop()
    A.stop_stream_service()


if __name__ == "__main__":
    main()

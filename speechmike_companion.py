#!/usr/bin/env python3
"""
SpeechMike Companion — floating toggle-mode STT for terminal Claude Code

  Record button — press once to start recording, once again to stop & inject text
  Play button   — press to send Enter (submit the injected text to Claude)

Setup:
  1. Run this companion (floats above all windows)
  2. Open a terminal running `claude` in the background
  3. Click "Learn rec" — the terminal comes to front automatically — press the
     SpeechMike record button
  4. Click "Learn play" — same — press the play button
  5. Press record to dictate, press record again to stop and inject, then play to submit

Permissions needed (System Settings → Privacy & Security):
  • Accessibility  — for injecting keystrokes / clipboard
"""

import json
import os
import queue
import subprocess
import tempfile
import threading
import time
import warnings
import wave

warnings.filterwarnings("ignore", category=RuntimeWarning)

import numpy as np
import sounddevice as sd
import tkinter as tk
from tkinter import ttk

# ── Config ─────────────────────────────────────────────────────────────────────

CONFIG_PATH = os.path.expanduser("~/.openclaw/voice/speechmike_config.json")

DEFAULTS: dict = {
    "trigger_keycode":   -1,         # macOS key code for record button (-1 = not set)
    "play_keycode":      -1,         # macOS key code for play button  (-1 = not set)
    "trigger_label":     "",         # display string for record key
    "play_label":        "",         # display string for play key
    "pass_through_apps": ["Claude"], # frontmost apps where we do NOT act
    "mic_device_index":  None,
    "whisper_model":     "small",
    "whisper_device":    "cpu",
    "whisper_compute":   "int8",
    "max_record_secs":   60,
}

KNOWN_TERMINALS = ["iTerm2", "iTerm", "Terminal", "Warp", "Alacritty", "Hyper"]


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH) as f:
                saved = json.load(f)
            # Migrate old string-key config to keycode-based config
            if "trigger_key" in saved and "trigger_keycode" not in saved:
                saved.pop("trigger_key", None)
                saved.pop("play_key", None)
            cfg.update(saved)
        except Exception:
            pass
    return cfg


def save_config(cfg: dict) -> None:
    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    with open(CONFIG_PATH, "w") as f:
        json.dump(cfg, f, indent=2)


# ── OS helpers ─────────────────────────────────────────────────────────────────

def get_frontmost_app() -> str:
    try:
        from AppKit import NSWorkspace
        return NSWorkspace.sharedWorkspace().frontmostApplication().localizedName() or ""
    except Exception:
        return ""


def activate_app(name: str) -> bool:
    r = subprocess.run(
        ["osascript", "-e",
         f'tell application "System Events" to return exists process "{name}"'],
        capture_output=True, text=True,
    )
    if "true" in r.stdout.lower():
        subprocess.run(
            ["osascript", "-e", f'tell application "{name}" to activate'],
            capture_output=True,
        )
        return True
    return False


def activate_terminal() -> None:
    """Bring the first running terminal app to the front."""
    for name in KNOWN_TERMINALS:
        if activate_app(name):
            return
    # Fallback: Finder (always running)
    subprocess.run(["osascript", "-e", 'tell application "Finder" to activate'],
                   capture_output=True)


def inject_text(text: str, target_app: str = "") -> None:
    """Paste text via clipboard into target_app (re-activating it if needed)."""
    try:
        if target_app:
            current = get_frontmost_app()
            if target_app.lower() not in current.lower():
                activate_app(target_app)
                time.sleep(0.12)
        old = subprocess.run(["pbpaste"], capture_output=True, text=True).stdout
        subprocess.run(["pbcopy"], input=text.encode(), check=True)
        time.sleep(0.05)
        subprocess.run(
            ["osascript", "-e",
             'tell application "System Events" to keystroke "v" using {command down}'],
            check=False, capture_output=True,
        )
        def _restore():
            time.sleep(0.4)
            subprocess.run(["pbcopy"], input=old.encode(), check=False)
        threading.Thread(target=_restore, daemon=True).start()
    except Exception as e:
        print(f"[SpeechMike] inject_text error: {e}")


def inject_enter(target_app: str = "") -> None:
    """Send Return to target_app."""
    try:
        if target_app:
            current = get_frontmost_app()
            if target_app.lower() not in current.lower():
                activate_app(target_app)
                time.sleep(0.12)
        time.sleep(0.05)
        subprocess.run(
            ["osascript", "-e",
             'tell application "System Events" to key code 36'],
            check=False, capture_output=True,
        )
    except Exception as e:
        print(f"[SpeechMike] inject_enter error: {e}")


def inject_backspace(target_app: str = "") -> None:
    """Delete one character — cleans up a stray trigger-key char in the terminal."""
    try:
        if target_app:
            current = get_frontmost_app()
            if target_app.lower() not in current.lower():
                activate_app(target_app)
                time.sleep(0.12)
        time.sleep(0.05)
        subprocess.run(
            ["osascript", "-e",
             'tell application "System Events" to key code 51'],   # 51 = Backspace
            check=False, capture_output=True,
        )
    except Exception as e:
        print(f"[SpeechMike] inject_backspace error: {e}")


# ── Recorder ───────────────────────────────────────────────────────────────────

SAMPLE_RATE = 16000
FRAME_LEN   = 512


class Recorder:
    def __init__(self, mic_index):
        self._mic = mic_index
        self._frames: list = []
        self._stream = None
        self._lock = threading.Lock()

    def start(self) -> None:
        self._frames = []
        self._stream = sd.InputStream(
            samplerate=SAMPLE_RATE, channels=1, dtype="int16",
            device=self._mic, blocksize=FRAME_LEN, callback=self._cb,
        )
        self._stream.start()

    def _cb(self, indata, frames, time_info, status):
        with self._lock:
            self._frames.append(indata.copy())

    def stop(self) -> np.ndarray:
        if self._stream:
            self._stream.stop()
            self._stream.close()
            self._stream = None
        with self._lock:
            return np.concatenate(self._frames) if self._frames else np.array([], dtype=np.int16)


def _resolve_mic(cfg: dict):
    v = cfg.get("mic_device_index")
    if v is None or str(v) in ("", "None"):
        try:
            idx = sd.default.device[0]
            if idx >= 0:
                return idx
        except Exception:
            pass
        try:
            for i, d in enumerate(sd.query_devices()):
                if d["max_input_channels"] > 0:
                    return i
        except Exception:
            pass
        return None
    try:
        return int(v)
    except (ValueError, TypeError):
        return None


# ── NSEvent listener ───────────────────────────────────────────────────────────

def start_nsevent_monitor(event_queue: queue.Queue, cfg_ref: list) -> None:
    """
    Run an NSEvent global monitor in a background thread with its own NSRunLoop.
    cfg_ref is a one-element list holding the live config dict so the callback
    always sees the latest values without needing to restart the thread.
    """
    import AppKit

    NSKeyDownMask       = 1 << 10   # NSEventMaskKeyDown
    NSSystemDefinedMask = 1 << 14   # NSEventMaskSystemDefined (media keys)
    MASK = NSKeyDownMask | NSSystemDefinedMask

    def _parse_event(event):
        """
        Return (key_code, label, is_char) or None if the event should be ignored.
        key_code is a unique int that identifies the button.
        Media keys use 0x8000 | media_keycode to avoid colliding with normal keycodes.
        """
        ev_type = int(event.type())

        if ev_type == 10:   # NSEventTypeKeyDown — standard keyboard key
            kc    = int(event.keyCode())
            chars = str(event.characters() or "")
            is_char = bool(chars and chars.isprintable() and not chars.isspace())
            label   = chars if is_char else f"kc{kc}"
            return kc, label, is_char

        if ev_type == 14:   # NSEventTypeSystemDefined — media / aux keys
            data1    = int(event.data1())
            subtype  = int(event.subtype())
            if subtype != 8:        # 8 = NX_SUBTYPE_AUX_CONTROL_BUTTONS
                return None
            media_kc  = (data1 & 0xFFFF0000) >> 16
            key_flags = data1 & 0x0000FFFF
            key_down  = not bool(key_flags & 0x0100)   # 0x0100 set → key-up
            if not key_down:
                return None
            unique_kc = 0x8000 | media_kc
            label     = f"media:{media_kc}"
            return unique_kc, label, False

        return None

    def handler(event):
        try:
            parsed = _parse_event(event)
            if parsed is None:
                return
            key_code, label, is_char = parsed

            cfg = cfg_ref[0]

            # ── learn mode ──────────────────────────────────────────────────
            learn_target = cfg.get("_learn_target", "")
            if learn_target:
                event_queue.put({
                    "kind":    "learned",
                    "target":  learn_target,
                    "keycode": key_code,
                    "label":   label,
                    "is_char": is_char,
                })
                return

            # ── normal operation ─────────────────────────────────────────────
            app = get_frontmost_app()
            pass_throughs = cfg.get("pass_through_apps", ["Claude"])
            if any(p.lower() in app.lower() for p in pass_throughs):
                return

            trig = int(cfg.get("trigger_keycode", -1))
            play = int(cfg.get("play_keycode",    -1))

            if trig >= 0 and key_code == trig:
                event_queue.put({"kind": "toggle", "app": app, "is_char": is_char})
            elif play >= 0 and key_code == play:
                event_queue.put({"kind": "enter",  "app": app, "is_char": is_char})

        except Exception as e:
            print(f"[SpeechMike] NSEvent handler error: {e}")

    def run():
        pool = AppKit.NSAutoreleasePool.alloc().init()
        AppKit.NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(MASK, handler)
        AppKit.NSRunLoop.currentRunLoop().run()
        del pool

    t = threading.Thread(target=run, daemon=True, name="NSEventMonitor")
    t.start()


# ── HID monitor (for buttons that never reach NSEvent, e.g. SpeechMike play) ──

PHILIPS_VID   = 0x0911
SETTLE_COUNT  = 5   # identical idle reports needed to lock in baseline


def start_hid_monitor(event_queue: queue.Queue, cfg_ref: list) -> None:
    """
    Open every Philips HID interface and watch for button-state changes.
    Idle baseline is established from the first N identical consecutive reports.
    A press is detected on the transition away from baseline.
    """
    import hid as _hid

    def monitor_device(path, vid, pid):
        try:
            h = _hid.device()
            h.open_path(path)
            h.set_nonblocking(False)
        except Exception as e:
            _ = e  # interface not openable — expected for audio/exclusive interfaces
            return

        # Button reports are 9 bytes, first byte == 0x80 (report ID).
        # 4-byte reports are accelerometer/gyro — ignore them.
        # Idle/release state is [0x80, 0, 0, 0, 0, 0, 0, 0, 0].
        IDLE = [128, 0, 0, 0, 0, 0, 0, 0, 0]

        try:
            while True:
                data = h.read(64, timeout_ms=500)
                if not data:
                    continue

                report = list(data)

                # Only care about 9-byte button reports
                if len(report) != 9 or report[0] != 0x80:
                    continue
                # Skip idle / button-release
                if report == IDLE:
                    continue

                cfg          = cfg_ref[0]
                learn_target = cfg.get("_learn_target", "")

                if learn_target:
                    # Show which bytes differ from idle for the label
                    diff_bytes = [report[i] for i in range(9) if report[i] != IDLE[i]]
                    label = "hid:" + ",".join(str(b) for b in diff_bytes)
                    event_queue.put({
                        "kind":          "learned",
                        "target":        learn_target,
                        "keycode":       0x20000 | report[8],
                        "label":         label,
                        "is_char":       False,
                        "hid_signature": report,
                        "hid_vid":       vid,
                        "hid_pid":       pid,
                    })

                else:
                    stored = cfg.get("play_hid_signature")
                    if stored is not None and report == stored:
                        app          = get_frontmost_app()
                        pass_through = cfg.get("pass_through_apps", ["Claude"])
                        if not any(p.lower() in app.lower() for p in pass_through):
                            event_queue.put({"kind": "enter", "app": app,
                                             "is_char": False})

        except Exception as e:
            print(f"[SpeechMike] HID error ({hex(vid)}:{hex(pid)}): {e}")
        finally:
            try:
                h.close()
            except Exception:
                pass

    def run():
        try:
            import hid as _hid
        except ImportError:
            print("[SpeechMike] hidapi not installed — play button unavailable")
            return
        devices = [d for d in _hid.enumerate() if d["vendor_id"] == PHILIPS_VID]
        if not devices:
            return  # no Philips device connected
        for dev in devices:
            threading.Thread(
                target=monitor_device,
                args=(dev["path"], dev["vendor_id"], dev["product_id"]),
                daemon=True,
            ).start()

    threading.Thread(target=run, daemon=True, name="HIDMonitor").start()


# ── App ────────────────────────────────────────────────────────────────────────

class SpeechMikeCompanion(tk.Tk):

    STATE_LOADING    = "loading"
    STATE_READY      = "ready"
    STATE_RECORDING  = "recording"
    STATE_PROCESSING = "processing"
    STATE_LEARNING   = "learning"

    DOT_COLOURS = {
        "loading":    "#aaaaaa",
        "ready":      "#34a853",
        "recording":  "#ea4335",
        "processing": "#4285f4",
        "learning":   "#fbbc04",
    }

    STATE_LABELS = {
        "loading":    "Loading…",
        "ready":      "Ready",
        "recording":  "Recording…",
        "processing": "Transcribing…",
        "learning":   "Press button…",
    }

    def __init__(self):
        super().__init__()
        self._cfg = load_config()
        # Shared mutable reference so the NSEvent thread always sees live config
        self._cfg_ref: list = [self._cfg]

        self._q: queue.Queue = queue.Queue()
        self._state = self.STATE_LOADING
        self._whisper = None
        self._recorder: Recorder | None = None
        self._target_app = ""
        self._safety_timer: threading.Timer | None = None

        self.title("SpeechMike")
        self.geometry("250x158")
        self.resizable(False, False)
        self.wm_attributes("-topmost", True)

        self._build_ui()
        self._poll()

        threading.Thread(target=self._load_whisper, daemon=True).start()
        start_nsevent_monitor(self._q, self._cfg_ref)
        start_hid_monitor(self._q, self._cfg_ref)

        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ── UI ─────────────────────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        top = ttk.Frame(self, padding=(14, 10, 14, 4))
        top.pack(fill=tk.X)

        self._dot_canvas = tk.Canvas(
            top, width=14, height=14, highlightthickness=0, bg=self.cget("bg"),
        )
        self._oval = self._dot_canvas.create_oval(2, 2, 12, 12, fill="#aaaaaa", outline="")
        self._dot_canvas.pack(side=tk.LEFT, padx=(0, 8))

        self._state_lbl = ttk.Label(top, text="Loading…", font=("Helvetica Neue", 13, "bold"))
        self._state_lbl.pack(side=tk.LEFT)

        mid = ttk.Frame(self, padding=(14, 0, 14, 4))
        mid.pack(fill=tk.X)
        self._last_lbl = ttk.Label(
            mid, text="", foreground="#888888",
            font=("Helvetica Neue", 10), wraplength=222, justify=tk.LEFT,
        )
        self._last_lbl.pack(anchor=tk.W)

        # Row: record key
        rec_row = ttk.Frame(self, padding=(14, 2, 14, 0))
        rec_row.pack(fill=tk.X)
        self._learn_rec_btn = ttk.Button(
            rec_row, text="Learn rec", width=10,
            command=lambda: self._enter_learn("rec"),
        )
        self._learn_rec_btn.pack(side=tk.LEFT)
        rec_label = self._cfg.get("trigger_label", "—")
        self._rec_key_lbl = ttk.Label(
            rec_row, text=f"rec: {rec_label or '—'}", foreground="#555555",
            font=("Helvetica Neue", 10),
        )
        self._rec_key_lbl.pack(side=tk.LEFT, padx=(8, 0))

        # Row: play key
        play_row = ttk.Frame(self, padding=(14, 2, 14, 8))
        play_row.pack(fill=tk.X)
        self._learn_play_btn = ttk.Button(
            play_row, text="Learn play", width=10,
            command=lambda: self._enter_learn("play"),
        )
        self._learn_play_btn.pack(side=tk.LEFT)
        play_label = self._cfg.get("play_label", "—")
        self._play_key_lbl = ttk.Label(
            play_row, text=f"play: {play_label or '—'}", foreground="#555555",
            font=("Helvetica Neue", 10),
        )
        self._play_key_lbl.pack(side=tk.LEFT, padx=(8, 0))

    def _set_state(self, state: str, subtitle: str = "") -> None:
        self._state = state
        self._dot_canvas.itemconfig(self._oval, fill=self.DOT_COLOURS.get(state, "#888"))
        self._state_lbl.configure(text=self.STATE_LABELS.get(state, state))
        if subtitle:
            short = subtitle[:55] + ("…" if len(subtitle) > 55 else "")
            self._last_lbl.configure(text=short)

    # ── Whisper ────────────────────────────────────────────────────────────────

    def _load_whisper(self) -> None:
        from faster_whisper import WhisperModel
        self._whisper = WhisperModel(
            self._cfg["whisper_model"],
            device=self._cfg["whisper_device"],
            compute_type=self._cfg["whisper_compute"],
        )
        self._q.put({"kind": "ready"})

    def _transcribe(self, audio: np.ndarray) -> str:
        if len(audio) == 0:
            return ""
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            with wave.open(f.name, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(SAMPLE_RATE)
                wf.writeframes(audio.tobytes())
            segs, _ = self._whisper.transcribe(f.name, language="en")
            return " ".join(s.text for s in segs).strip()

    # ── Learn mode ─────────────────────────────────────────────────────────────

    def _enter_learn(self, target: str) -> None:
        label = "rec" if target == "rec" else "play"
        self._set_state(self.STATE_LEARNING,
                        f"Switching to terminal — press the {label} button…")
        self._learn_rec_btn.configure(state=tk.DISABLED)
        self._learn_play_btn.configure(state=tk.DISABLED)
        # Signal the NSEvent handler that we're in learn mode
        self._cfg["_learn_target"] = target
        # Bring the terminal to front so the global monitor can see the key press
        threading.Timer(0.15, activate_terminal).start()

    # ── Recording ──────────────────────────────────────────────────────────────

    def _toggle(self, app: str, is_char: bool = False) -> None:
        if self._state == self.STATE_RECORDING:
            self._stop_recording()
        elif self._state == self.STATE_READY:
            self._target_app = app
            self._start_recording(cleanup_char=is_char)

    def _start_recording(self, cleanup_char: bool = False) -> None:
        mic = _resolve_mic(self._cfg)
        self._recorder = Recorder(mic)
        self._recorder.start()
        self._set_state(self.STATE_RECORDING)
        if cleanup_char:
            threading.Timer(0.08, lambda: inject_backspace(self._target_app)).start()
        max_secs = int(self._cfg.get("max_record_secs", 60))
        self._safety_timer = threading.Timer(
            max_secs,
            lambda: self._q.put({"kind": "toggle", "app": self._target_app, "is_char": False}),
        )
        self._safety_timer.daemon = True
        self._safety_timer.start()

    def _stop_recording(self) -> None:
        if self._safety_timer:
            self._safety_timer.cancel()
            self._safety_timer = None
        self._set_state(self.STATE_PROCESSING)
        audio = self._recorder.stop()
        threading.Thread(target=self._finish, args=(audio,), daemon=True).start()

    def _finish(self, audio: np.ndarray) -> None:
        text = self._transcribe(audio)
        self._q.put({"kind": "done", "text": text})

    # ── Queue polling ──────────────────────────────────────────────────────────

    def _poll(self) -> None:
        try:
            while True:
                msg = self._q.get_nowait()
                kind = msg["kind"]

                if kind == "ready":
                    self._set_state(self.STATE_READY)
                    self._last_lbl.configure(text="Whisper loaded. Learn your keys to begin.")

                elif kind == "toggle":
                    if self._whisper:
                        self._toggle(msg["app"], msg.get("is_char", False))

                elif kind == "enter":
                    app = msg["app"] or self._target_app
                    is_char = msg.get("is_char", False)
                    def _send(app=app, is_char=is_char):
                        if is_char:
                            inject_backspace(app)
                            time.sleep(0.1)
                        inject_enter(app)
                    threading.Thread(target=_send, daemon=True).start()
                    self._set_state(self.STATE_READY, "↵ submitted")

                elif kind == "done":
                    text = msg["text"]
                    if text:
                        inject_text(text, self._target_app)
                        self._set_state(self.STATE_READY, text)
                    else:
                        self._set_state(self.STATE_READY, "(nothing heard)")

                elif kind == "learned":
                    target   = msg["target"]
                    keycode  = msg["keycode"]
                    label    = msg["label"]

                    if target == "rec":
                        self._cfg["trigger_keycode"] = keycode
                        self._cfg["trigger_label"]   = label
                        self._rec_key_lbl.configure(text=f"rec: {label}")
                    else:
                        self._cfg["play_keycode"] = keycode
                        self._cfg["play_label"]   = label
                        self._play_key_lbl.configure(text=f"play: {label}")
                        # Persist HID signature if this came from the HID monitor
                        if "hid_signature" in msg:
                            self._cfg["play_hid_signature"] = msg["hid_signature"]
                            self._cfg["play_hid_vid"]       = msg.get("hid_vid")
                            self._cfg["play_hid_pid"]       = msg.get("hid_pid")

                    self._cfg.pop("_learn_target", None)   # exit learn mode
                    save_config({k: v for k, v in self._cfg.items()
                                 if not k.startswith("_")})
                    self._set_state(self.STATE_READY, f"Saved {target}: {label}")
                    self._learn_rec_btn.configure(state=tk.NORMAL)
                    self._learn_play_btn.configure(state=tk.NORMAL)

        except queue.Empty:
            pass
        self.after(80, self._poll)

    # ── Lifecycle ──────────────────────────────────────────────────────────────

    def _on_close(self) -> None:
        save_config({k: v for k, v in self._cfg.items() if not k.startswith("_")})
        if self._recorder:
            self._recorder.stop()
        self.destroy()


# ── Entry point ────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    app = SpeechMikeCompanion()
    app.mainloop()

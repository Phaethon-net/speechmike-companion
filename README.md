# SpeechMike Companion

A small floating macOS panel that gives a **Philips SpeechMike** proper toggle-mode dictation when working in a terminal running [Claude Code](https://claude.ai/code).

The Claude Code **desktop app** already handles the SpeechMike natively — click record to start, click again to stop. The **terminal app** does not; it requires holding a key for the duration of dictation. This companion bridges that gap, and the two coexist without interfering with each other.

```
SpeechMike record → Whisper STT → clipboard paste into terminal
SpeechMike play   → Enter keystroke → Claude submits
```

---

## How it works

- **Floating panel** — always on top, does not steal keyboard focus from the terminal
- **Record button** — press once to start recording, press again to stop and inject the transcribed text into the active terminal window
- **Play button** — sends Enter to submit the text to Claude
- **App-aware** — when the Claude desktop app is frontmost, both buttons pass through untouched so the desktop app handles them normally; companion only acts when a terminal is active

---

## Architecture

The record and play buttons on the SpeechMike reach the OS via different mechanisms, requiring two separate monitors:

| Button | Mechanism | Why |
|---|---|---|
| Record | `NSEvent` global monitor (PyObjC) | Surfaces as a standard `NSKeyDown` event |
| Play | Raw HID report polling (hidapi) | Pure HID Consumer Control event — never reaches `NSEvent` |

Both monitors run in background threads and post to a `queue.Queue` polled by the tkinter main loop every 80 ms.

Text is injected via clipboard paste (`pbcopy` + `Cmd+V` via AppleScript) with automatic clipboard restore. Enter is sent via AppleScript `key code 36`.

### SpeechMike III button map (VID `0x0911`, PID `0x0c1c`)

| Button | Report format | Identifying byte |
|---|---|---|
| Record | 9-byte, prefix `0x80` | byte 7 = `0x20` |
| Play | 9-byte, prefix `0x80` | byte 8 = `0x04` |
| Idle / release | 9-byte, prefix `0x80` | all zero |

4-byte reports from the same USB device are accelerometer data and are ignored.

> Other SpeechMike models should work — the Learn buttons detect the actual report signature from your device.

---

## Requirements

- macOS (tested on Sequoia 15.x, Apple Silicon)
- Python 3.11+ (tested with 3.14 via Homebrew)
- Philips SpeechMike (tested with SpeechMike III)

### Python packages

```bash
pip3 install faster-whisper sounddevice numpy pyobjc-framework-Cocoa hidapi
```

If you also need tkinter (not included in Homebrew Python by default):

```bash
brew install python-tk@3.14   # adjust version to match your Python
```

### macOS permission

**System Settings → Privacy & Security → Accessibility** — add your terminal app (Terminal.app, iTerm2, etc.). Required for AppleScript keystroke injection.

> If macOS Dictation is mapped to the same key as your record button, disable it:
> **System Settings → Keyboard → Dictation → Off**
> This does not affect the Claude desktop app.

---

## Setup

```bash
python3 speechmike_companion.py
```

On first run:

1. Click **Learn rec** — the companion activates your terminal automatically — press the SpeechMike record button
2. Click **Learn play** — same — press the play button
3. Settings are saved to `~/.openclaw/voice/speechmike_config.json`

Then open a terminal running `claude` and you're ready.

---

## Workflow

1. Terminal with `claude` running in the background
2. Companion panel floating above it
3. **Record** → speak → **Record** — transcribed text appears in the terminal
4. Review the text
5. **Play** → Enter sent → Claude responds

---

## Config reference

Config is saved to `~/.openclaw/voice/speechmike_config.json`. See [`speechmike_config.example.json`](speechmike_config.example.json) for a blank template.

| Key | Description |
|---|---|
| `trigger_keycode` | NSEvent keyCode for the record button (set by Learn rec) |
| `play_keycode` | NSEvent keyCode for the play button (set by Learn play) |
| `trigger_label` / `play_label` | Display labels shown in the panel |
| `play_hid_signature` | Raw 9-byte HID report identifying the play button press |
| `play_hid_vid` / `play_hid_pid` | USB vendor/product IDs of the detected device |
| `pass_through_apps` | Frontmost app names where both buttons are ignored (default: `["Claude"]`) |
| `mic_device_index` | sounddevice input index, or `null` for system default |
| `whisper_model` | `tiny` `base` `small` `medium` `large` — `small` recommended |
| `whisper_device` | `cpu` (Apple Silicon) or `cuda` |
| `whisper_compute` | `int8` fastest on Apple Silicon CPU |
| `max_record_secs` | Safety cut-off for a single recording (default: 60 s) |

---

## Licence

MIT

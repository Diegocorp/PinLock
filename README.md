# Mullvad Locker

A small Windows launcher that asks for a PIN before opening
[Mullvad Browser](https://mullvad.net/browser), and locks it again when you
step away.

It runs entirely on your computer: no network access, no telemetry, no
accounts. Your PIN is never stored, only a slow salted hash of it.

> **Read [Limitations](#limitations) before relying on it.** Mullvad Locker
> is a deterrent against casual snooping by someone using your Windows
> session. It is not encryption and it does not stop a determined person.

## What it does

- **PIN before launch.** Starting Mullvad Locker asks for your PIN, then opens
  Mullvad Browser.
- **Locks again** when:
  - you are idle (no keyboard or mouse input) for a set time (default 5 minutes);
  - you press the lock hotkey (default **Ctrl+Alt+L**);
  - you click **Lock now** in the tray menu;
  - you minimize a Mullvad window (see [Minimizing](#minimizing)).
- **Two lock actions** (chosen at setup, changeable in Settings):
  - **Close** (default): Mullvad Browser is closed. The session ends and open
    tabs are gone, and Mullvad Locker exits too; start it again to reopen
    Mullvad. This is the safer choice. (If Mullvad cannot be closed, the
    screen is covered instead, as in cover mode.)
  - **Cover**: Mullvad's windows are hidden and every monitor is covered with
    a black screen and a PIN box.
    **Warning:** cover only hides the screen. Mullvad keeps running
    underneath, so your open tabs, logged-in sites and page contents stay in
    memory, and anyone who can get around the cover (see Limitations) sees
    them as you left them.
- **Wrong-PIN delays.** You get 3 tries without waiting. The 3rd wrong PIN
  starts a 30 s wait, the 4th 2 minutes, and every later one 10 minutes. The counter
  is saved, so restarting the launcher does not reset it.
- **Tray icon** (a blue padlock) with **Show Mullvad…**, **Lock now**,
  **Settings…** and **Quit Mullvad Locker…**. Settings and Quit need the PIN.

## Setup

### Option A: the .exe

1. Build it (see [Building](#building)), or use a `MullvadLocker.exe`
   you built earlier.
2. Put `MullvadLocker.exe` somewhere permanent, e.g.
   `%LOCALAPPDATA%\Programs\MullvadLocker\`.
3. Run it. The first run opens the setup window.

### Option B: from source

Requires Python 3.11 or newer.

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\pythonw.exe MullvadLocker.pyw
```

### First-run setup

- **PIN**: a numeric PIN (4–8 digits) or a password (8–256 characters, no
  spaces at the start or end).
- **Mullvad Browser**: path to `mullvadbrowser.exe`. It is found
  automatically in the usual install locations; use **Browse…** otherwise.
- **Lock after idle**: minutes without input before locking (0 = never).
- **Lock hotkey**: e.g. `Ctrl+Alt+L`. It must include Ctrl, Alt or Win.
- **When locked**: close Mullvad or cover the screen (see above).

Settings are saved in `%APPDATA%\MullvadLocker\config.json`.

### Make it the way you open Mullvad

The locker only helps if Mullvad is opened through it:

1. Create a shortcut to `MullvadLocker.exe` and pin it to the Start menu or
   taskbar.
2. **Unpin and delete the original Mullvad Browser shortcuts** (desktop, Start
   menu, taskbar), so the browser is not opened directly by habit.
3. Do not set Mullvad Browser as your default browser. Links opened from
   other apps start Mullvad directly, without the PIN.

## Usage

- **Open Mullvad:** start Mullvad Locker and enter your PIN.
- **Lock:** press the hotkey, click **Lock now** in the tray, or just walk
  away until the idle timer runs out.
- **Unlock (cover mode):** type the PIN on the cover screen. The **Close
  Mullvad** button there ends the session instead.
- **Quit the locker:** close Mullvad Browser, and the launcher exits by itself
  a few seconds later. Or use **Quit Mullvad Locker…** in the tray (PIN
  needed), which leaves Mullvad open and unprotected.
- **Starting Mullvad Locker again** while it is running does not start a second
  copy. It brings up the PIN prompt for any hidden Mullvad windows.
- **If Mullvad is already running** when you start the locker, the locker
  locks it first (closes it in close mode, hides it in cover mode) and then
  asks for the PIN. In cover mode, **cancelling that PIN prompt closes
  Mullvad**. (Not on the very first run: right after setup, a running Mullvad
  is left as it is.)

### Minimizing

- **Close mode:** a minimized Mullvad window stays on the taskbar but is
  locked. Restoring it hides it and asks for the PIN. The right PIN shows it
  again with your tabs; **a wrong PIN or Cancel closes Mullvad.** The same
  one-try rule applies to Settings and Quit in the tray while a window is
  locked this way.
- **Cover mode:** a minimized Mullvad window is hidden completely (no taskbar
  button). Bring it back with **Show Mullvad…** in the tray, or by starting
  Mullvad Locker again, and enter your PIN. A wrong PIN here does not close
  Mullvad; the normal delays apply.
- In close mode each minimized window is locked separately: unlocking one
  does not unlock the others that are still minimized. In cover mode one PIN
  shows all hidden windows.

### Settings

Tray → **Settings…** → PIN. Leave the PIN fields empty to keep your current
PIN; switching between numeric PIN and password needs a new PIN. Changes take
effect immediately, except a new Mullvad Browser path, which is used the next
time the locker starts.

## Limitations

Please be realistic about what this protects against.

- **It is a deterrent, not security.** Anyone using your Windows account can:
  - open `mullvadbrowser.exe` directly from its folder (or via any shortcut
    or file association you did not remove), with no PIN at all;
  - end Mullvad Locker in Task Manager. Mullvad then stays open and
    unlocked. Windows the locker had hidden (all locked windows in cover
    mode; in close mode, a window waiting for its PIN after a restore) stay
    hidden. Starting the locker again asks for the PIN to show them in cover
    mode, and closes Mullvad in close mode; restarting Mullvad also ends
    them.
  - edit or delete `config.json`, which resets the wrong-PIN counter or
    the whole setup (and thereby the PIN). The PIN itself cannot be read
    back from the file.
- **Not protected against an administrator or physical access to the disk.**
  An admin account, another OS booted from USB, or anyone with your disk can
  read Mullvad's profile folder directly and bypass the locker completely.
  Mullvad Browser does not keep history by default, but anything you save
  (bookmarks, downloads, saved files) is on disk unencrypted unless you use
  BitLocker or similar.
- **Cover mode leaves Mullvad running.** Its memory, network connections and
  logged-in sessions are live underneath the cover. Close mode is the safer
  setting.
- **Restoring a minimized window can flash.** Windows does not let one program
  stop another program's window from restoring, so in close mode the page
  can be visible for a split second before it is hidden again.
- **Taskbar previews.** In close mode, hovering over a locked, minimized
  Mullvad window's taskbar button can show a thumbnail of the page.
- **Win+D ("show desktop") is not a minimize** and does not lock.
- **The PIN prompt may need a click.** Windows sometimes refuses to give
  keyboard focus to a background program; if typing does nothing, click the
  prompt first.
- **The hotkey can be taken.** If another program already uses it, you get a
  warning and should choose another one in Settings; idle locking still works.
- **Links from other apps** open Mullvad directly if it is your default
  browser. If a hidden (cover mode) Mullvad window comes back to show a
  link, the locker hides it again and asks for the PIN.

### Better protection

For real separation, combine this with Windows features:

- Use a **separate Windows account** (with a password) for private browsing,
  and lock Windows with **Win+L** whenever you leave the computer. Other
  people then cannot reach your session at all.
- Turn on **BitLocker** (or Device Encryption) so the disk cannot be read
  without your sign-in.
- Set Windows to lock itself after a few minutes of inactivity
  (Settings → Accounts → Sign-in options → *If you've been away*).

## Files

All in `%APPDATA%\MullvadLocker\`:

| File | Contents |
| --- | --- |
| `config.json` | Settings, the PIN hash (Argon2id, 64 MiB, 3 passes, random 16-byte salt) and the wrong-PIN counter. |
| `hidden_windows.json` | Windows the locker hid, so they can be recovered if it was killed. Deleted when they are shown again. |
| `error.log` | Unexpected errors, if any. Contains no PINs. |

**Forgot your PIN?** Quit the locker (close Mullvad Browser), delete
`config.json` and start the locker again to run setup. This is exactly the
bypass described in Limitations: the file is protected only by your Windows
account.

**Uninstall:** quit the locker, delete `MullvadLocker.exe` and the
`%APPDATA%\MullvadLocker` folder, and recreate a normal Mullvad Browser
shortcut if you want one.

## Building

```powershell
powershell -ExecutionPolicy Bypass -File .\build.ps1
```

This creates `.venv` if needed, installs `requirements-dev.txt`, runs the
tests, draws the icon, builds a single windowless `dist\MullvadLocker.exe`
with PyInstaller and runs the exe's self-test (`MullvadLocker.exe
--self-test [report.txt]`, which checks the bundle without opening any window
or touching Mullvad or your settings; on failure the error is written to
`build\self-test.txt`). Add `-SkipTests` to skip the test run.

Some antivirus products are suspicious of unsigned PyInstaller one-file
executables. If yours quarantines the exe, run from source instead or add an
exception for your own build.

## Development

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
```

Code layout (`mullvad_locker/`):

| Module | Role |
| --- | --- |
| `crypto.py` | PIN hashing/verification (Argon2id, constant-time compare) and the wrong-PIN lockout. |
| `config.py` | Settings file: load, validate, atomic save; hotkey parsing; finding Mullvad. |
| `watcher.py` | Win32 via ctypes: processes, windows, idle time, monitors, hotkey and minimize hooks. |
| `ui.py` | tkinter windows (PIN prompt, cover, setup/settings) and the tray icon. |
| `main.py` | Startup, single instance, and the background app that ties it together. |

Dependencies: `argon2-cffi` (PIN hashing), `pystray` and `Pillow` (tray icon).
Everything else is the Python standard library.

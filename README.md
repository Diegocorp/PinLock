<p align="center">
  <img src="assets/banner.png" alt="PinLock: put any Windows app behind a PIN" width="100%">
</p>

# PinLock

PinLock puts the Windows apps you choose behind a PIN. It sits in the tray,
and whenever a protected app opens — from its shortcut, a link, Explorer or
anywhere else — PinLock hides it and asks for the PIN first. It locks
everything again when you press a hotkey, step away, or lock Windows.

It runs entirely on your computer: no network access, no telemetry, no
accounts. Your PIN is never stored, only a slow salted hash of it.

> **Read [Limitations](#limitations) before relying on it.** PinLock is a
> deterrent against casual snooping by someone using your Windows session.
> It is not encryption, and it does not stop a determined person.

## Install

1. Run **`PinLock-Setup-<version>.exe`** (see [Building](#building) to make it).
   It installs for your Windows user only, with no administrator prompt, into
   `%LOCALAPPDATA%\Programs\PinLock`, and adds PinLock to the Start menu.
2. On a fresh install, keep **"Start PinLock when I sign in to Windows"**
   ticked: PinLock only protects your apps while it is running. (An upgrade
   keeps your current choice; you can change it any time in Settings.)
3. On the first start, choose your PIN and the apps to protect.

To uninstall, use **Settings → Apps** (or Control Panel). If PinLock is
running, quit it first from its tray icon. At the end you are asked whether to
delete your settings too (protected apps and PIN, and an old
`%APPDATA%\MullvadLocker` folder if there is one); the default keeps them for
a later reinstall.

You can also run it without installing: `dist\PinLock.exe` from a build, or
from source (see [Development](#development)).

## First setup

- **PIN:** a numeric PIN (4–8 digits) or a password (8–256 characters, no
  spaces at the start or end). A password, or a long PIN you don't use
  anywhere else, is much safer (see Limitations).
- **Apps to protect:** click **Add…** and pick an app:
  - **Start menu** — your installed apps;
  - **Running apps** — whatever has a window open right now (best for apps
    that start through a launcher or updater);
  - **Browse for a file…** — an `.exe`, or a shortcut (`.lnk`), whose options
    are then used to start the app.

  For each app choose what happens when it locks: **Close it** (safer; ends
  its session, unsaved work in it can be lost) or **Cover the screen** (it
  keeps running behind a black screen — see the warning below). PinLock warns
  about apps it may not be able to protect: Microsoft Store apps, apps running
  as administrator, updater stubs, Windows tools and console programs.
  Windows' own components (Explorer, Settings, …) cannot be added.
- **Lock after idle:** minutes without keyboard or mouse input before
  everything locks (default 5; 0 = never).
- **Lock hotkey:** default **Ctrl+Alt+L**; it must include Ctrl, Alt or Win.
- **Also lock when Windows locks (Win+L):** on by default.
- **Start PinLock when I sign in to Windows.**

Settings are saved in `%APPDATA%\PinLock\config.json`.

PinLock looks like a Windows 11 app and follows Windows: light or dark mode
and your accent colour (Settings → Personalization → Colors), switching
along while it runs.

## Everyday use

- **Opening a protected app:** open it however you like. Its window is hidden
  as soon as it appears and PinLock asks for the PIN; the right PIN shows it.
  The app then stays unlocked until the next lock, or until it no longer has
  an open window: closing it (even if it keeps running in the tray, like
  Discord or Telegram) or minimizing its last window locks it again after a
  second or two, so the next window it shows asks for the PIN.
- **Several apps at once:** if more apps open while locked, the same prompt
  lists them all, and one PIN unlocks them all.
- **Locking everything:** press the hotkey, click **Lock now** in the tray,
  leave the computer idle, or lock Windows. Then:
  - apps set to **Close it** are closed (asked politely, then forced after
    3 seconds);
  - apps set to **Cover the screen** that were open are hidden, and every
    monitor is covered with a black screen that asks for the PIN. Its button
    closes those apps instead.
- **Wrong PIN or Cancel:** for a *close* app whose windows are waiting
  behind the prompt you get **one try** — a wrong PIN or Cancel closes it. For
  a *cover* app the windows simply stay hidden and you can try again.
- **Wrong-PIN delays:** you get 3 tries without waiting. The 3rd wrong PIN
  starts a 30 s wait, the 4th 2 minutes, and every later one 10 minutes. The
  counter is saved, so restarting PinLock does not reset it.
- **Minimizing** a window locks it:
  - *close* apps: the window stays on the taskbar; restoring it hides it and
    asks for the PIN (one try: a wrong PIN or Cancel closes the app);
  - *cover* apps: the window is hidden completely; bring it back with
    **Unlock…** in the tray.

  Other windows of the app that are still open stay usable. Once no open
  window is left, the whole app locks (see above).
- **Tray menu** (padlock icon in the notification area):
  - **Unlock…** (also a left-click) — asks for the PIN for anything hidden;
  - **Open ▸** — starts one of your apps; PinLock asks for the PIN first,
    so it opens already unlocked;
  - **Lock now**;
  - **Settings…** — needs the PIN; changes apply immediately;
  - **Quit PinLock…** — needs the PIN; gives back every hidden window. Your
    apps are not protected until PinLock runs again.

  While a *close* app has windows locked, the PIN for Settings and Quit also
  gets one try — a wrong PIN, or **Close apps** (Cancel), closes those apps —
  so the tray cannot be used to keep guessing. While the cover screen or an
  unlock prompt is showing, answer it first: Open, Settings and Quit only
  bring it forward.
- **On the cover screen** the one-try rule does not apply (it is a full
  lock, not a single app); only the wrong-PIN delays do. A correct PIN there
  also unlocks any apps that opened meanwhile.
- **Starting PinLock again** while it runs does not start a second copy; it
  brings up the PIN prompt for anything hidden.
- **Ending PinLock in Task Manager** does not unlock anything. PinLock runs
  as three processes that watch each other: the main one and two watchdogs
  (each appears twice in Task Manager, so you see `PinLock.exe` six times).
  If the main one is ended or frozen (for example with "Suspend process" in
  Resource Monitor), the watchdogs hide every window of your protected apps
  at once, unlocked ones included, hide any window they open meanwhile,
  and start PinLock again, which asks for the PIN and shows a notification.
  If a watchdog is ended or frozen, PinLock replaces it. Only **Quit
  PinLock…** with the PIN stops them. If PinLock is ended over and over, it
  waits 30 seconds between restarts; your apps stay hidden meanwhile.

> **Cover mode leaves the app running.** Its memory, network connections and
> logged-in sessions stay live behind the cover, and anyone who gets around
> the cover (see Limitations) sees them as you left them. *Close it* is the
> safer choice.

## Limitations

Please be realistic about what this protects against.

- **It is a deterrent, not security.** Anyone using your Windows account can:
  - stop PinLock by ending or freezing all three of its processes at the
    same moment (for example `taskkill /F /IM PinLock.exe`, or a script).
    Ending or freezing them one at a time in Task Manager or Resource Monitor
    is undone within about a second, but all at once is not. Windows it had
    hidden stay hidden until PinLock runs again or the app is restarted, but
    apps opened afterwards are not protected;
  - disable its start at sign-in (Task Manager → Startup apps);
  - edit or delete `config.json`, which resets the wrong-PIN counter or the
    whole setup and thereby the PIN (or brings back the old Mullvad Locker
    settings, if that folder still exists);
  - run a copy of a protected program from another folder: only the chosen
    program file is locked;
  - open the apps' own files (browser profile, downloads, chat history)
    directly: PinLock only hides windows.
- **A short numeric PIN can be guessed offline.** The file stores only a slow
  hash of the PIN, but anyone who can read `config.json` can try all 10,000
  four-digit PINs on their own computer, where the wrong-PIN delays do not
  apply, in well under an hour. Use a password or a long PIN, and never reuse
  your phone or bank PIN.
- **Not protected against an administrator or physical access to the disk.**
  An administrator account, another OS booted from USB, or anyone with your
  disk can read the apps' data directly and bypass PinLock completely.
- **Apps running as administrator** cannot be hidden or closed by PinLock
  (Windows does not allow it). When such an app is locked, PinLock covers the
  screen after a second or two and tells you; minimizing or restoring its
  windows is not protected. Don't run protected apps as administrator, or run
  PinLock as administrator too.
- **Microsoft Store apps and console programs** usually cannot be protected:
  their windows belong to shared Windows processes (or to the terminal).
- **A brief flash is possible.** Windows does not let one program stop
  another from showing a window, so a locked app's window can be visible for
  a moment before PinLock hides it — usually tens of milliseconds,
  occasionally up to half a second for windows that appear in unusual ways.
  In close mode, restoring a locked minimized window can likewise flash, and
  hovering over its taskbar button can show a thumbnail of it.
- **Notifications and tray menus.** A locked app that is still running (cover
  mode, or waiting at the prompt) can still show Windows notifications —
  including message previews — and its tray-icon menu.
- **Splash screens** that an app hides on its own may reappear briefly after
  you unlock it.
- **Win+D ("show desktop") is not a minimize** and does not lock anything.
- **The PIN prompt may need a click.** Windows sometimes refuses to give
  keyboard focus to a background program; if typing does nothing, click the
  prompt first.
- **The hotkey can be taken.** If another program already uses it you get a
  warning; choose another one in Settings. Idle locking still works.
- **Full-screen games** can sit above the cover screen.

### Better protection

For real separation, combine PinLock with Windows features:

- Use a **separate Windows account** (with a password) for private apps, and
  lock Windows with **Win+L** whenever you leave the computer.
- Turn on **BitLocker** (or Device Encryption) so the disk cannot be read
  without your sign-in.
- Set Windows to lock itself after a few minutes of inactivity
  (Settings → Accounts → Sign-in options → *If you've been away*).

## Files

All in `%APPDATA%\PinLock\`:

| File | Contents |
| --- | --- |
| `config.json` | Protected apps, settings, the PIN hash (Argon2id, 64 MiB, 3 passes, random 16-byte salt) and the wrong-PIN counter. |
| `hidden_windows.json` | Windows PinLock hid, so they stay hidden (and can be given back) if PinLock was killed. Deleted when nothing is hidden. |
| `error.log` | Unexpected errors, if any. Contains no PINs. |
| `quit` | Written when you quit PinLock with the PIN, so a watchdog that is just starting does not start it again. Deleted at the next start. |

Start at sign-in is the value `PinLock` under
`HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Run`.

**Coming from Mullvad Locker?** Its settings, PIN and wrong-PIN counter are
converted on PinLock's first start (Mullvad Browser becomes the first
protected app). The old `%APPDATA%\MullvadLocker` folder is left as it was;
you can delete it.

**Forgot your PIN?** Delete `%APPDATA%\PinLock\config.json` (and
`%APPDATA%\MullvadLocker` if it exists), then end PinLock in Task Manager:
it starts again with the first setup, where you choose a new PIN (restarting
Windows does the same). This is exactly the bypass described in Limitations:
the file is protected only by your Windows account.

## Building

```powershell
powershell -ExecutionPolicy Bypass -File .\build.ps1
```

This creates `.venv` if needed, installs `requirements-dev.txt`, runs the
tests, draws the icon, builds a single windowless `PinLock.exe` with
PyInstaller and runs its self-test (`PinLock.exe --self-test [report.txt]`,
which checks the bundle without opening any window or touching any app or
setting). It then builds the installer `dist\PinLock-Setup-<version>.exe`
with Inno Setup 6, installing Inno Setup for your user with winget if it is
missing. Options: `-SkipTests`, `-SkipInstaller`.

The exe is built in `build\out` and copied to `dist\PinLock.exe`; if a
PinLock is running from `dist`, that copy is left alone and the build still
succeeds.

Some antivirus products are suspicious of unsigned PyInstaller executables.
If yours quarantines PinLock, run it from source or add an exception for your
own build.

## Development

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\pythonw.exe PinLock.pyw
```

Requires Python 3.11 or newer on Windows 10/11. The tests mock every call
that would hide, show or close real windows, and never touch the real
start-at-sign-in registry entry.

Code layout (`pinlock/`):

| Module | Role |
| --- | --- |
| `crypto.py` | PIN hashing/verification (Argon2id, constant-time compare) and the wrong-PIN lockout. |
| `config.py` | Settings file (load, validate, atomic save, Mullvad Locker migration), hotkey parsing, start at sign-in. |
| `apps.py` | Finding apps: `.lnk` shortcuts, the Start menu, running programs, friendly names, warnings. |
| `watcher.py` | Win32 via ctypes: processes, windows, idle time, Windows lock state, monitors, hotkey and window hooks. |
| `ui.py` | tkinter windows (PIN prompt, cover screen, setup/settings, app picker) and the tray icon. |
| `main.py` | Startup, single instance, and the always-on guard that ties it together. |
| `watchdog.py` | The two watchdog processes (heartbeats in shared memory) that hide the apps and restart the guard if it is ended or frozen, and that the guard keeps running in turn. |

Dependencies: `argon2-cffi` (PIN hashing), `pystray` and `Pillow` (tray
icon). Everything else is the Python standard library. The installer script
is `installer/PinLock.iss`.

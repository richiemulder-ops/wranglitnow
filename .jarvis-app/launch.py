"""Start Halo (if it isn't already running) and open it in the browser. The desktop shortcut runs this.

    launch.py          start if needed, then open the page
    launch.py --stop   stop the running server
    launch.py --restart  wait for the old server to stop (after an update), then start it again
    launch.py --ensure   keep-alive: start the server only if it is down (run at login and every 2 minutes)
"""
import os
import subprocess
import sys
import time
import urllib.request
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
URL = "http://localhost:%s/" % (os.environ.get("JARVIS_PORT") or 4700)
PID_FILE = os.path.join(HERE, "data", "server.pid")


def running():
    try:
        with urllib.request.urlopen(URL, timeout=2) as r:
            return r.status == 200
    except OSError:
        return False


def python_exe():
    """The console Python (not pythonw): the server's helper scripts talk over stdin/stdout."""
    exe = sys.executable
    if os.path.basename(exe).lower() == "pythonw.exe":
        exe = os.path.join(os.path.dirname(exe), "python.exe")
    return exe


def spawn():
    """launch.py --spawn: start the server, record its process id, and exit straight away.

    The server must outlive whatever started Halo: the desktop shortcut, the updater, or a Claude
    Code session running the install, whose processes are cleaned up (the whole tree under its
    shell) when the session closes. Started from this short-lived helper, the server has no living
    parent within moments, so a clean-up of the caller's tree can't reach it, even while the server
    is still loading. Flags (Windows):
      CREATE_NO_WINDOW: no black box on screen, and a console of its own, apart from the caller's.
      CREATE_NEW_PROCESS_GROUP: the caller's Ctrl+C or console closing doesn't reach it.
      CREATE_BREAKAWAY_FROM_JOB: out of the caller's job object, where that job allows it."""
    os.makedirs(os.path.join(HERE, "data"), exist_ok=True)
    log = open(os.path.join(HERE, "data", "server.log"), "a", encoding="utf-8")
    base = (0x08000000 | 0x00000200) if os.name == "nt" else 0
    cmd = [python_exe(), os.path.join(HERE, "server.py")]
    try:
        p = subprocess.Popen(cmd, cwd=HERE, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             creationflags=base | (0x01000000 if os.name == "nt" else 0), close_fds=True,
                             start_new_session=os.name != "nt")
    except OSError:   # the caller's job forbids breaking away: start it without that
        p = subprocess.Popen(cmd, cwd=HERE, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             creationflags=base, close_fds=True, start_new_session=os.name != "nt")
    with open(PID_FILE, "w") as f:
        f.write(str(p.pid))


def alive(pid):
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes   # os.kill(pid, 0) would stop the process on Windows, so ask for its exit code
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    code = ctypes.c_ulong()
    k.GetExitCodeProcess(h, ctypes.byref(code))
    k.CloseHandle(h)
    return code.value == 259   # STILL_ACTIVE


def start():
    flags = 0x08000000 if os.name == "nt" else 0   # the helper is gone in a moment; no window for it either
    subprocess.run([python_exe(), os.path.abspath(__file__), "--spawn"], cwd=HERE, creationflags=flags,
                   stdin=subprocess.DEVNULL, timeout=60)
    try:
        pid = int(open(PID_FILE).read().strip())
    except (OSError, ValueError):
        return False
    for _ in range(60):
        if running():
            return True
        if not alive(pid):
            return False
        time.sleep(0.5)
    return running()


def stop():
    try:
        pid = int(open(PID_FILE).read().strip())
    except (OSError, ValueError):
        print("Halo isn't running (no record of it).")
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    else:
        os.kill(pid, 15)
    os.remove(PID_FILE)
    print("Halo stopped.")


def recorded_pid():
    try:
        return int(open(PID_FILE).read().strip())
    except (OSError, ValueError):
        return None


def note(msg):
    """Its own file: on Windows the running server's output overwrites lines others add to server.log."""
    os.makedirs(os.path.join(HERE, "data"), exist_ok=True)
    with open(os.path.join(HERE, "data", "keepalive.log"), "a", encoding="utf-8") as log:
        log.write("[keep-alive %s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))


def ensure():
    """launch.py --ensure: the keep-alive check, run at login and every 2 minutes (a scheduled task
    on Windows, a LaunchAgent on Mac), so Halo comes back by itself after a restart or shutdown.
    No server process alive: start straight away. One alive but not answering: give it ~10 s (busy),
    leave it if it started in the last 5 minutes (still loading), else stop it and start afresh."""
    if running():
        return
    pid = recorded_pid()
    if pid and alive(pid):
        for _ in range(4):
            if running():
                return
            time.sleep(3)
        try:
            if time.time() - os.path.getmtime(PID_FILE) < 300:
                return
        except OSError:
            pass
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        else:
            try:
                os.kill(pid, 9)
            except OSError:
                pass
    began = time.time()
    note("Halo was down; starting it")
    ok = start()
    note("Halo %s after %d s" % ("answering" if ok else "still loading", time.time() - began))


TASK = "Halo keep-alive"
MAC_AGENT = os.path.join(os.path.expanduser("~"), "Library", "LaunchAgents", "com.carbonhalo.halo.keepalive.plist")
AUTOSTART_MARK = os.path.join(HERE, "data", "autostart.json")


def install_autostart():
    """Start Halo by itself after a restart or shutdown: run `launch.py --ensure` at login and every
    2 minutes. Windows: a scheduled task for this user. Mac: a LaunchAgent. Neither needs admin
    rights or a password, and neither opens the browser; Halo is simply there when it's next opened."""
    me = os.path.abspath(__file__)
    if os.name == "nt":
        w = os.path.join(os.path.dirname(python_exe()), "pythonw.exe")   # pythonw: no window every 2 minutes
        ps = r"""
$a = New-ScheduledTaskAction -Execute $env:H_PY -Argument ('"' + $env:H_LAUNCH + '" --ensure') -WorkingDirectory $env:H_APP
$t1 = New-ScheduledTaskTrigger -AtLogOn -User ([Security.Principal.WindowsIdentity]::GetCurrent().Name)
$t2 = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 2)
$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -MultipleInstances IgnoreNew
$p = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $env:H_TASK -Action $a -Trigger $t1,$t2 -Settings $s -Principal $p -Description 'Starts Halo after a restart, and again if it stops.' -Force | Out-Null
"""
        env = dict(os.environ, H_PY=w if os.path.isfile(w) else python_exe(), H_LAUNCH=me, H_APP=HERE, H_TASK=TASK)
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps], env=env,
                       check=True, capture_output=True, creationflags=0x08000000, timeout=60)
    elif sys.platform == "darwin":
        import plistlib
        os.makedirs(os.path.dirname(MAC_AGENT), exist_ok=True)
        home = os.path.expanduser("~")
        with open(MAC_AGENT, "wb") as f:
            plistlib.dump({
                "Label": "com.carbonhalo.halo.keepalive",
                "ProgramArguments": [sys.executable, me, "--ensure"],
                "WorkingDirectory": HERE,
                "RunAtLoad": True,           # at login (and straight away now)
                "StartInterval": 120,        # then every 2 minutes
                "AbandonProcessGroup": True,  # the server it starts must outlive this check
                # launchd starts jobs with a bare PATH; Halo needs the claude CLI
                "EnvironmentVariables": {"PATH": home + "/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"},
                "StandardOutPath": "/dev/null", "StandardErrorPath": "/dev/null",
            }, f)
        dom = "gui/%d" % os.getuid()
        subprocess.run(["launchctl", "bootout", dom, MAC_AGENT], capture_output=True, timeout=30)   # re-register cleanly
        subprocess.run(["launchctl", "bootstrap", dom, MAC_AGENT], check=True, capture_output=True, timeout=30)
    else:
        return False
    import json
    os.makedirs(os.path.dirname(AUTOSTART_MARK), exist_ok=True)
    with open(AUTOSTART_MARK, "w", encoding="utf-8") as f:
        json.dump({"launch": me, "at": time.strftime("%Y-%m-%d %H:%M:%S")}, f)
    return True


def autostart_once():
    """Register the auto-start the first time this copy of Halo runs (installs and updates alike).
    Never stops Halo from opening if it can't."""
    import json
    try:
        with open(AUTOSTART_MARK, encoding="utf-8") as f:
            if json.load(f).get("launch") == os.path.abspath(__file__):
                return
    except (OSError, ValueError, AttributeError):
        pass
    try:
        install_autostart()
    except Exception as e:
        note("couldn't set up start-after-restart: %s" % e)


def main():
    if "--spawn" in sys.argv:   # internal: see spawn()
        return spawn()
    if "--ensure" in sys.argv:
        return ensure()
    if "--autostart" in sys.argv:   # setup.py: (re)register start-after-restart
        print("Halo will start by itself after a restart." if install_autostart() else "No auto-start on this system.")
        return
    if "--stop" in sys.argv:
        return stop()
    if "--restart" in sys.argv:   # the page reloads itself, so no new browser tab
        for _ in range(40):
            if not running():
                break
            time.sleep(0.5)
        start()
        autostart_once()   # an "Update now" brings the auto-start to installs made before it existed
        return
    if not running() and not start():
        msg = "Halo didn't start. Details are in " + os.path.join(HERE, "data", "server.log")
        print(msg)
        if os.name == "nt":
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, msg, "Halo", 0x10)
        elif sys.platform == "darwin":   # started from Halo.app there is no terminal to print to
            text = msg.replace("\\", "\\\\").replace('"', '\\"')
            subprocess.run(["osascript", "-e", f'display alert "Halo" message "{text}" as critical'],
                           capture_output=True, timeout=120)
        sys.exit(1)
    webbrowser.open(URL)
    autostart_once()


if __name__ == "__main__":
    main()

"""Command line: run, open the dashboard, and install as a background service on Linux (systemd user unit) or
Windows (Task Scheduler task at log-on)."""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import urllib.request
import webbrowser
from pathlib import Path

SERVICE = "fauxx-py"
DEFAULT_PORT = 8765


def default_data_dir() -> Path:
    if os.environ.get("FAUXX_DATA"):
        return Path(os.environ["FAUXX_DATA"])
    if platform.system() == "Windows":
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / SERVICE
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / SERVICE


def cmd_run(a) -> None:
    import uvicorn

    from .web import create_app
    print(f"fauxx-py dashboard: http://{a.host if a.host != '0.0.0.0' else '127.0.0.1'}:{a.port}/  (data: {a.data})", flush=True)
    uvicorn.run(create_app(Path(a.data), headless=not a.headed), host=a.host, port=a.port, log_level="warning")


def cmd_install_browser(_a) -> None:
    sys.exit(subprocess.call([sys.executable, "-m", "playwright", "install", "chromium"]))


def _run_args(a) -> list[str]:
    return ["-m", "fauxx_py", "run", "--data", str(a.data), "--port", str(a.port)]


def cmd_install_service(a) -> None:
    system = platform.system()
    if system == "Linux":
        unit_dir = Path.home() / ".config" / "systemd" / "user"
        unit_dir.mkdir(parents=True, exist_ok=True)
        cmd = " ".join([sys.executable, *_run_args(a)])
        (unit_dir / f"{SERVICE}.service").write_text(
            "[Unit]\nDescription=fauxx-py decoy activity\nAfter=network-online.target\n\n"
            f"[Service]\nExecStart={cmd}\nRestart=on-failure\nRestartSec=30\n\n[Install]\nWantedBy=default.target\n",
            encoding="utf-8", newline="\n")
        subprocess.check_call(["systemctl", "--user", "daemon-reload"])
        subprocess.check_call(["systemctl", "--user", "enable", "--now", f"{SERVICE}.service"])
        print("Installed. To keep it running while you are logged out: sudo loginctl enable-linger $USER")
    elif system == "Windows":
        pyw = Path(sys.executable).with_name("pythonw.exe")
        exe = pyw if pyw.exists() else Path(sys.executable)
        tr = f'"{exe}" ' + " ".join(f'"{x}"' if " " in x else x for x in _run_args(a))
        subprocess.check_call(["schtasks", "/Create", "/TN", SERVICE, "/SC", "ONLOGON", "/RL", "LIMITED", "/TR", tr, "/F"])
        subprocess.check_call(["schtasks", "/Run", "/TN", SERVICE])
        print("Installed as a Task Scheduler task that starts at log-on.")
    else:
        sys.exit("Service install supports Linux (systemd) and Windows. Run 'fauxx-py run' yourself elsewhere.")
    print(f"Dashboard: http://127.0.0.1:{a.port}/")
    if not a.no_open:
        webbrowser.open(f"http://127.0.0.1:{a.port}/")


def cmd_uninstall_service(_a) -> None:
    system = platform.system()
    if system == "Linux":
        subprocess.call(["systemctl", "--user", "disable", "--now", f"{SERVICE}.service"])
        (Path.home() / ".config" / "systemd" / "user" / f"{SERVICE}.service").unlink(missing_ok=True)
        subprocess.call(["systemctl", "--user", "daemon-reload"])
    elif system == "Windows":
        subprocess.call(["schtasks", "/End", "/TN", SERVICE])
        subprocess.call(["schtasks", "/Delete", "/TN", SERVICE, "/F"])
    print("Removed. Your data stays in", default_data_dir())


def cmd_open(a) -> None:
    webbrowser.open(f"http://127.0.0.1:{a.port}/")


def cmd_status(a) -> None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{a.port}/api/status", timeout=5) as r:
            s = json.load(r)
    except OSError as e:
        sys.exit(f"not running on port {a.port}: {e}")
    e = s["engine"]
    print(json.dumps({"state": e["state"], "rate": e["rate"], "budget": e["budget"], "persona": (e["persona"] or {}).get("archetype"),
                      "today": s["today"]["by_type"], "holds": e["holds"]}, indent=2))


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog=SERVICE, description="Decoy searches, page visits and DNS lookups that blur your "
                                "tracking profile (Python port of Fauxx).")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp, data=True):
        sp.add_argument("--port", type=int, default=int(os.environ.get("FAUXX_PORT", DEFAULT_PORT)))
        if data:
            sp.add_argument("--data", default=str(default_data_dir()), help="where the database and browser profiles live")

    r = sub.add_parser("run", help="run the engine and the dashboard in the foreground")
    common(r)
    r.add_argument("--host", default=os.environ.get("FAUXX_HOST", "127.0.0.1"),
                   help="listen address (default 127.0.0.1: only this computer can open the dashboard)")
    r.add_argument("--headed", action="store_true", help="show the browser window (debugging)")
    r.set_defaults(func=cmd_run)
    sub.add_parser("install-browser", help="download Playwright's Chromium").set_defaults(func=cmd_install_browser)
    i = sub.add_parser("install-service", help="start automatically (systemd user unit / Windows log-on task)")
    common(i)
    i.add_argument("--no-open", action="store_true")
    i.set_defaults(func=cmd_install_service)
    sub.add_parser("uninstall-service").set_defaults(func=cmd_uninstall_service)
    o = sub.add_parser("open", help="open the dashboard in your browser")
    common(o, data=False)
    o.set_defaults(func=cmd_open)
    s = sub.add_parser("status", help="print the running engine's status")
    common(s, data=False)
    s.set_defaults(func=cmd_status)
    a = p.parse_args(argv)
    a.func(a)


if __name__ == "__main__":
    main()

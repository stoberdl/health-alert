#!/usr/bin/env python3
"""Checks this laptop's services and DMs the owner on Discord when one breaks or comes back.

Run every 2 minutes by health-alert.timer (systemd --user). No token is kept here.
- If the DM cannot be sent (VM or internet down) it is retried every run, so it arrives late, not never.
- While away mode is on, what it stops on purpose is not checked. Lives on the ext4 disk on purpose: D: failing to mount is one of the things it reports.
  health_alert.py            one normal run        health_alert.py --show   print every check, send nothing
"""
import json, os, re, shutil, socket, subprocess, sys, time, urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

STATE = Path(os.environ.get("HEALTH_STATE", Path(__file__).with_name("state.json")))
AWAY = Path("/var/lib/away-mode/on")
HOME_IP = "192.168.1.69"
STRIKES, GRACE_S, LOOP_RESTARTS = 3, 600, 2
SENDER = os.environ.get("HEALTH_SENDER", "ssh -o BatchMode=yes -o ConnectTimeout=8 ubuntu-vm .local/bin/owner-dm").split()
web = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def run(*cmd, timeout=12):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout.strip()
    except Exception:
        return ""


def http(url, any_reply=False):
    try:
        with web.open(url, timeout=8) as r:
            return r.status < 400
    except urllib.error.HTTPError as e:
        return any_reply and e.code < 500
    except Exception:
        return False


def tcp(host, port):
    try:
        socket.create_connection((host, port), timeout=5).close()
        return True
    except OSError:
        return False


def mounted(path):
    o = run("findmnt", "-no", "OPTIONS", path)
    return bool(o) and "ro" not in o.split(",")


def active(unit):
    return run("systemctl", "is-active", unit) == "active"


def free_gb(path):
    return shutil.disk_usage(path).free / 1e9


def tailscale_ip():
    return (run("tailscale", "ip", "-4").splitlines() or [""])[0]


def jellyfin(home):
    ips = [HOME_IP] if home else []
    ips.append(tailscale_ip())
    return any(ip and http(f"http://{ip}:8096/health") for ip in ips)


def at_home():
    return f" {HOME_IP}/" in run("ip", "-4", "-br", "addr").replace("\t", " ")


def claude_signin_ok():
    """Warn 4 days early."""
    try:
        d = json.loads((Path.home() / ".claude/.credentials.json").read_text())["claudeAiOauth"]
        return d["refreshTokenExpiresAt"] / 1000 - time.time() > 4 * 86400
    except (OSError, ValueError, KeyError, TypeError):
        return False


def checks(away, home):
    c = {
        "The laptop's Claude sign-in (runs out within 4 days, or is missing: sign in again)": claude_signin_ok,
        "The D: drive (media, lights and bot files)": lambda: mounted("/mnt/d"),
        "Jellyfin": lambda: jellyfin(home),
        "Tailscale": lambda: '"BackendState": "Running"' in run("tailscale", "status", "--json"),
        "The Discord bot": lambda: run("ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "ubuntu-vm",
                                       "systemctl is-active gamer-bot", timeout=20) == "active",
        "The bot's link to the laptop (food log, health)": lambda: tcp("192.168.1.86", 8791),
        "The lights dashboard": lambda: http("http://127.0.0.1:8790/api/config"),
        "Laptop disk space (under 8 GB left)": lambda: free_gb("/") > 8,
        "D: disk space (under 15 GB left)": lambda: not os.path.ismount("/mnt/d") or free_gb("/mnt/d") > 15,
    }
    if not away:
        c.update({
            "The home network connection": at_home,
            "The light controller (lightd)": lambda: http("http://127.0.0.1:8787/healthz"),
            "DogCam": lambda: active("dogcam"),
            "Home Assistant": lambda: http("http://" + Path("/mnt/d/lightd/data/ha.host").read_text().strip() + "/", True),
            "The downloader": lambda: http("http://127.0.0.1:8080/", True),
            "The automatic restarter (apartment-watchdog)": lambda: active("apartment-watchdog.timer"),
        })
    return c


def failed_units():
    """Units systemd gave up on. Named one by one, so a second failure is news even while a first is known."""
    out = {}
    for scope in ([], ["--user"]):
        for line in run("systemctl", *scope, "--failed", "--plain", "--no-legend").splitlines():
            out[f"Background job {re.sub(r'[.]service$', '', line.split()[0])}"] = False
    return out


def looping(old):
    """Services restarting over and over look 'active' in between, so count restarts instead."""
    now, bad = {}, {}
    for scope in ([], ["--user"]):
        text = run("systemctl", *scope, "show", "*.service", "-p", "Id", "-p", "NRestarts")
        for block in text.split("\n\n"):
            kv = dict(l.split("=", 1) for l in block.splitlines() if "=" in l)
            n = int(kv.get("NRestarts") or 0)
            if n:
                now[kv["Id"]] = n
                if kv["Id"] in old and n - old[kv["Id"]] >= LOOP_RESTARTS:
                    bad[f"{kv['Id'].removesuffix('.service')} (keeps restarting)"] = False
    return now, bad


def mins(s):
    m = max(1, round(s / 60))
    return f"{m} min" if m < 90 else f"{round(m / 60)} h" if m < 2880 else f"{round(m / 1440)} days"


def step(st, results, now):
    """Pure bookkeeping: takes this run's results, returns the lines to send. st is changed in place."""
    items = st.setdefault("items", {})
    for name, ok in results.items():
        it = items.setdefault(name, {"n": 0})
        if ok:
            if it["n"] >= STRIKES:
                gone = mins(now - it["since"])
                st.setdefault("back", []).append(f"🟢 Back: {name}, down {gone}" if it.get("told")
                                                 else f"🟡 {name} was down {gone}, back now")
            items.pop(name)
        else:
            it["n"] += 1
            it.setdefault("since", now)
    for name in [n for n in items if n not in results]:        # not checked any more, e.g. away mode came on
        items.pop(name)
    down = [n for n, it in items.items() if it["n"] >= STRIKES and not it.get("told")]
    return [f"🔴 Down: {n}" for n in down] + st.get("back", []), down


def send(lines):
    try:
        r = subprocess.run(SENDER, input="\n".join(lines), capture_output=True, text=True, timeout=45)
        if r.returncode:
            print("DM not sent, will retry:", r.stderr.strip()[-200:])
        return r.returncode == 0
    except Exception as e:
        print("DM not sent, will retry:", type(e).__name__)
        return False


def main():
    show = "--show" in sys.argv
    try:
        st = json.loads(STATE.read_text())
    except (OSError, ValueError):
        st = {}
    now, away = time.time(), AWAY.exists()
    if st.get("away") != away:
        st.update(away=away, changed=now if "away" in st else 0)
    home = at_home()

    def safe(fn):
        try:
            return bool(fn())
        except Exception:
            return False
    todo = checks(away, home)
    with ThreadPoolExecutor(6) as pool:
        results = dict(zip(todo, pool.map(safe, todo.values())))
    st["restarts"], loops = looping(st.get("restarts", {}))
    if away:
        loops = {k: v for k, v in loops.items() if not k.startswith("share-drop")}      # waits for the home address
    results.update(failed_units()); results.update(loops)
    for name in st.get("items", {}):            # a failed unit or loop that is no longer listed has recovered
        if name.startswith("Background job ") or name.endswith("(keeps restarting)"):
            results.setdefault(name, True)
    if show:
        for k, v in results.items():
            print("ok  " if v else "DOWN", k)
        print("away mode:", away, "| at home:", home)
        return
    if now - st.get("changed", 0) < GRACE_S:
        results = {k: True for k in results if k not in st.get("items", {})}      # services are being stopped or started
    lines, down = step(st, results, now)
    if lines and send(lines):
        for n in down:
            st["items"][n]["told"] = True
        st["back"] = []
        print("sent:", " / ".join(lines))
    st["last_run"] = now
    tmp = STATE.with_suffix(".tmp"); tmp.write_text(json.dumps(st, indent=1)); tmp.replace(STATE)


if __name__ == "__main__":
    main()

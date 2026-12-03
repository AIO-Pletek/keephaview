#!/usr/bin/env python3
"""
KeephaView — self-contained HAProxy + Keepalived web monitoring.

Data sources (all local to the host it runs on):
  - HAProxy stats socket (unix or tcp): `show stat`, `show info`, `show server state`
  - /etc/haproxy/haproxy.cfg          (config parameter viewer)
  - /etc/keepalived/keepalived.conf   (VRRP instance parsing)
  - `ip -o addr`                      (VIP ownership detection)
  - logs: /var/log/haproxy.log or journalctl -u haproxy
          /var/log/keepalived.log or journalctl -u keepalived

History is stored in SQLite (ring window, pruned by retention).
Run:  .venv/bin/python app.py   (or uvicorn app:app)
"""
import csv
import glob
import io
import json
import os
import queue as queue_mod
import re
import shlex
import shutil
import socket
import sqlite3
import subprocess
import threading
import time
from collections import deque
from datetime import datetime, timezone

from fastapi import FastAPI, Query
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

BASE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(BASE, "static")

# ---------------------------------------------------------------------------
# Config (env overridable)
# ---------------------------------------------------------------------------
class Cfg:
    port            = int(os.environ.get("HA_PORT", "8710"))
    host            = os.environ.get("HA_BIND", "0.0.0.0")
    interval        = int(os.environ.get("HA_INTERVAL", "5"))          # collector period, seconds
    retention_days  = int(os.environ.get("HA_RETENTION_DAYS", "7"))
    db_path         = os.environ.get("HA_DB", os.path.join(BASE, "ha_monitor.db"))
    haproxy_cfg     = os.environ.get("HAPROXY_CFG", "/etc/haproxy/haproxy.cfg")
    keepalived_cfg  = os.environ.get("KEEPALIVED_CFG", "/etc/keepalived/keepalived.conf")
    haproxy_log     = os.environ.get("HAPROXY_LOG_FILE", "/var/log/haproxy.log")
    keepalive_log   = os.environ.get("KEEPALIVED_LOG_FILE", "/var/log/keepalived.log")
    log_history     = int(os.environ.get("HA_LOG_HISTORY", "300"))     # initial lines per source
    stats_socket    = os.environ.get("HAPROXY_STATS_SOCKET", "")      # e.g. /run/haproxy/admin.sock or 127.0.0.1:9000

def detect_stats_socket():
    """Find the stats socket: env > haproxy.cfg `stats socket` line > common paths."""
    if Cfg.stats_socket:
        return Cfg.stats_socket
    text = read_text(Cfg.haproxy_cfg)
    if text:
        m = re.search(r"^\s*stats\s+socket\s+(\S+)(?:\s+mode\s+(\S+))?", text, re.M)
        if m:
            path = m.group(1)
            if not path.startswith("/"):
                # rare: "stats socket 127.0.0.1:9000"
                return path
            return path
    for p in ("/run/haproxy/admin.sock", "/run/haproxy/stats.sock",
              "/var/run/haproxy/admin.sock", "/var/run/haproxy/stats.sock"):
        if os.path.exists(p):
            return p
    return "/run/haproxy/admin.sock"


def read_text(path):
    try:
        with open(path, "r", errors="replace") as f:
            return f.read()
    except Exception:
        return ""


def shell(*args, timeout=10):
    """Run a shell command, return (ok, stdout)."""
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return p.returncode == 0, (p.stdout or "").strip()
    except Exception:
        return False, ""


# ---------------------------------------------------------------------------
# HAProxy stats socket client
# ---------------------------------------------------------------------------
def haproxy_query(cmd, sockspec, timeout=5.0):
    """Send a raw stats command, return full response text.

    `show stat` / `show info` terminate with a blank line.
    `show server state` returns a JSON array (also blank-line terminated in recent versions).
    """
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) if sockspec.startswith("/") else socket.socket()
    try:
        if sockspec.startswith("/"):
            s.connect(sockspec)
        else:
            host, port = sockspec.rsplit(":", 1)
            s.settimeout(timeout)
            s.connect((host, int(port)))
        s.settimeout(timeout)
        s.sendall((cmd + "\n").encode())
        buf = b""
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                chunk = s.recv(65536)
            except socket.timeout:
                break
            if not chunk:
                break
            buf += chunk
            if buf.endswith(b"\n\n"):
                break
        return buf.decode(errors="replace")
    finally:
        s.close()


def parse_stat_csv(text):
    """Parse `show stat` CSV (with header row) into (headers, rows[dict])."""
    rows = []
    if not text:
        return [], rows
    rdr = csv.reader(io.StringIO(text))
    data = [r for r in rdr if r and any(x.strip() for x in r)]
    if not data:
        return [], rows
    hdr = [h.strip() for h in data[0]]
    for r in data[1:]:
        if len(r) < 10:
            continue
        d = dict(zip(hdr, r))
        d["_raw"] = r
        rows.append(d)
    return hdr, rows


def _i(v, default=0):
    try:
        return int(float(v))
    except Exception:
        return default


def parse_info_csv(text):
    out = {}
    for r in csv.reader(io.StringIO(text)):
        if len(r) >= 2:
            out[r[0].strip()] = r[1].strip()
    return out


def haproxy_snapshot(sockspec):
    """One polling cycle. Returns dict of info / proxies / servers / health."""
    info_text = haproxy_query("show info", sockspec)
    stat_text = haproxy_query("show stat", sockspec)
    srv_text = haproxy_query("show server state", sockspec)

    info = parse_info_csv(info_text)
    headers, rows = parse_stat_csv(stat_text)

    # server state JSON (healthcheck detail)
    srv_state = {}
    try:
        m = re.search(r"^\s*\[.*\]\s*$", srv_text, re.S)
        if m:
            for s in json.loads(m.group(0)):
                srv_state[s.get("name", "?")] = s
    except Exception:
        pass

    frontends, backends, servers = {}, {}, {}
    for d in rows:
        px, sv = d.get("pxname", ""), d.get("svname", "")
        if sv == "FRONTEND":
            frontends[px] = norm_counters(d, "frontend")
        elif sv == "BACKEND":
            backends[px] = norm_counters(d, "backend")
        elif px and px in frontends or px in backends:
            servers.setdefault(px, []).append(norm_counters(d, "server"))

    health = {}
    for name, s in srv_state.items():
        health[name] = {
            "status":        s.get("status", ""),
            "state":         s.get("state", ""),
            "check_status":  s.get("check_status", ""),
            "check_health":  s.get("check_health", ""),
            "check_result":  s.get("check_result", ""),
            "check_duration": _i(s.get("check_duration")),
            "conn_cur":      _i(s.get("conn_cur")),
            "conn_limit":    _i(s.get("conn_limit")),
            "weight":        _i(s.get("weight")),
        }

    return {
        "ts": time.time(),
        "info": info,
        "frontends": frontends,
        "backends": backends,
        "servers": servers,
        "health": health,
        "raw_headers": headers,
    }


def norm_counters(d, kind):
    """Normalize the show-stat row into numeric counters."""
    o = {
        "name": d.get("svname", d.get("pxname", "")),
        "pxname": d.get("pxname", ""),
        "kind": kind,
        "status": d.get("status", ""),
        "qcur": _i(d.get("qcur")), "qmax": _i(d.get("qmax")),
        "scur": _i(d.get("scur")), "slam": _i(d.get("slam")),
        "stot": _i(d.get("stot")),
        "bin": _i(d.get("bin")), "bout": _i(d.get("bout")),
        "tot": _i(d.get("tot")),
        "ulim": _i(d.get("ulim")),
        "weight": _i(d.get("weight")),
        "act": _i(d.get("act")), "bck": _i(d.get("bck")),
        "chkfail": _i(d.get("chkfail")), "chkdown": _i(d.get("chkdown")),
        "chkhttpfail": _i(d.get("chkhttpfail")),
        "lastcheck": d.get("lastcheck", "").strip(),
        "openreq": _i(d.get("openreq")),
        "dreq": _i(d.get("dreq")), "dresp": _i(d.get("dresp")),
        "ereq": _i(d.get("ereq")), "econ": _i(d.get("econ")),
        "eresp": _i(d.get("eresp")), "eint": _i(d.get("eint")),
        "econn": _i(d.get("econn")),
        "err_rate": _i(d.get("err_rate")),
        "agob": _i(d.get("agob")),
        "qtime": _i(d.get("qtime")), "ctime": _i(d.get("ctime")),
        "rtime": _i(d.get("rtime")), "ttime": _i(d.get("ttime")),
        "lbtot": _i(d.get("lbtot")),
        "conn_rate": _i(d.get("actconn_rate")),
        "feat": d.get("feat", ""), "bfail": d.get("bfail", ""),
        "cfail": d.get("cfail", ""),
    }
    return o


# ---------------------------------------------------------------------------
# SQLite metrics store
# ---------------------------------------------------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
  ts INTEGER PRIMARY KEY,
  requests_per_s REAL, in_bps REAL, out_bps REAL,
  scur INTEGER, qcur INTEGER,
  err_per_s REAL, econ_ps REAL, eresp_ps REAL, eint_ps REAL, econn_ps REAL,
  backends_up INTEGER, backends_total INTEGER,
  servers_up INTEGER, servers_total INTEGER,
  rtime_ms REAL, ttime_ms REAL,
  haproxy_up INTEGER
);
CREATE INDEX IF NOT EXISTS idx_samples_ts ON samples(ts);
"""

def db_init(path):
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.executescript(SCHEMA)
    conn.commit()
    return conn


def db_prune(conn, now, retention_days):
    cutoff = int(now - retention_days * 86400)
    cur = conn.execute("DELETE FROM samples WHERE ts < ?", (cutoff,))
    if cur.rowcount:
        conn.commit()


def db_range(conn, now, minutes, bucket_s=0):
    """Return [(ts, rowdict...)] for the last `minutes`; optional 60s bucketing for long ranges."""
    start = int(now - minutes * 60)
    if bucket_s and minutes > 240:
        # bucket by minute for 4h+
        q = f"""
        SELECT CAST(ts / {bucket_s} AS INTEGER) * {bucket_s} AS b,
               AVG(requests_per_s) requests_per_s, AVG(in_bps) in_bps, AVG(out_bps) out_bps,
               AVG(scur) scur, AVG(qcur) qcur, AVG(err_per_s) err_per_s,
               AVG(econ_ps) econ_ps, AVG(eresp_ps) eresp_ps, AVG(eint_ps) eint_ps, AVG(econn_ps) econn_ps,
               AVG(backends_up) backends_up, MAX(backends_total) backends_total,
               AVG(servers_up) servers_up, MAX(servers_total) servers_total,
               AVG(rtime_ms) rtime_ms, AVG(ttime_ms) ttime_ms,
               MIN(haproxy_up) haproxy_up
        FROM samples WHERE ts >= ? GROUP BY b ORDER BY b"""
        rows = conn.execute(q, (start,)).fetchall()
        cols = ["ts","requests_per_s","in_bps","out_bps","scur","qcur","err_per_s",
                "econ_ps","eresp_ps","eint_ps","econn_ps","backends_up","backends_total",
                "servers_up","servers_total","rtime_ms","ttime_ms","haproxy_up"]
        return [dict(zip(cols, r)) for r in rows]
    q = """SELECT ts, requests_per_s, in_bps, out_bps, scur, qcur, err_per_s,
                  econ_ps, eresp_ps, eint_ps, econn_ps, backends_up, backends_total,
                  servers_up, servers_total, rtime_ms, ttime_ms, haproxy_up
           FROM samples WHERE ts >= ? ORDER BY ts""", (start,)
    rows = conn.execute(*q).fetchall() if isinstance(q, tuple) else conn.execute(q[0], q[1]).fetchall()
    cols = ["ts","requests_per_s","in_bps","out_bps","scur","qcur","err_per_s",
            "econ_ps","eresp_ps","eint_ps","econn_ps","backends_up","backends_total",
            "servers_up","servers_total","rtime_ms","ttime_ms","haproxy_up"]
    return [dict(zip(cols, r)) for r in rows]


# ---------------------------------------------------------------------------
# Keepalived monitor
# ---------------------------------------------------------------------------
def parse_keepalived_conf(path):
    """Extract vrrp_instance blocks: name, state, interface, priority, advert_int, vips, preempt."""
    text = read_text(path)
    out = {"path": path, "exists": bool(text), "instances": [], "global": {}}
    if not text:
        return out
    gd = re.search(r"global_defs\s*{(.*?)}\s*$", text, re.S | re.M)
    if gd:
        blk = gd.group(1)
        for key in ("router_id", "syslogfacility"):
            m = re.search(rf"{key}\s+(\S+)", blk)
            if m:
                out["global"][key] = m.group(1)
    # strip comments
    clean = re.sub(r"#[^\n]*", "", text)
    for m in re.finditer(r"vrrp_instance\s+(\S+)\s*\{", clean):
        # brace-matching: blocks nest (authentication{}, virtual_ipaddress{}, track_script{})
        i = clean.index("{", m.start())
        depth, blk = 0, ""
        for j in range(i, len(clean)):
            if clean[j] == "{":
                depth += 1
            elif clean[j] == "}":
                depth -= 1
                if depth == 0:
                    blk = clean[i + 1:j]
                    break
        name = m.group(1)
        inst = {"name": name, "state": "", "interface": "", "priority": None,
                "advert_int": None, "preempt": None, "vips": []}
        ms = re.search(r"^\s*state\s+(\S+)", blk, re.M)
        if ms: inst["state"] = ms.group(1).upper()
        mi = re.search(r"^\s*interface\s+(\S+)", blk, re.M)
        if mi: inst["interface"] = mi.group(1)
        mp = re.search(r"^\s*priority\s+(\d+)", blk, re.M)
        if mp: inst["priority"] = int(mp.group(1))
        ma = re.search(r"^\s*advert_int\s+(\d+)", blk, re.M)
        if ma: inst["advert_int"] = int(ma.group(1))
        vm = re.search(r"virtual_ipaddress\s*{(.*?)}", blk, re.S)
        if vm:
            for ip in re.findall(r"(\d{1,3}(?:\.\d{1,3}){3}(?:/\d+)?|[\da-fA-F:]+)", vm.group(1)):
                inst["vips"].append(ip)
        if re.search(r"^\s*preempt_delay", blk, re.M) or "preempt_mode" in blk or re.search(r"^\s*preempt\s", blk, re.M):
            inst["preempt"] = True
        out["instances"].append(inst)
    return out


def keepalived_status(cfg_path):
    """Process state + VIP ownership via `ip addr`."""
    st = {
        "running": False, "active": False, "version": "",
        "instances": [], "checked": time.time(),
    }
    conf = parse_keepalived_conf(cfg_path)
    st["conf"] = conf
    ok, out = shell("systemctl", "is-active", "keepalived", timeout=5)
    st["running"] = (out == "active")
    if not st["running"]:
        ok2, out2 = shell("pgrep", "-x", "keepalived", timeout=5)
        st["running"] = ok2 and bool(out2)
    ok, out = shell("keepalived", "--version", timeout=5)
    if ok and out:
        m = re.match(r"(\S+)", out)
        st["version"] = m.group(1) if m else out.splitlines()[0][:40]

    ip_out = ""
    ok, ip_out = shell("ip", "-o", "addr", timeout=5)
    ifaces = {}
    for line in ip_out.splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[2] in ("inet", "inet6"):
            ifaces.setdefault(parts[1], []).append(parts[3].split("/")[0])
    for inst in conf["instances"]:
        iface = inst["interface"]
        ips = ifaces.get(iface, [])
        held = [v for v in inst["vips"] if v.split("/")[0] in ips]
        inst["vip_held"] = held
        inst["iface_ips"] = ips
        if not st["running"]:
            inst["live_state"] = "DOWN"
        elif held and inst["state"] == "MASTER":
            inst["live_state"] = "MASTER"
        elif held and inst["state"] == "BACKUP":
            inst["live_state"] = "MASTER (failover)"
        elif not held and inst["state"] == "MASTER":
            inst["live_state"] = "DEMOTED"
        else:
            inst["live_state"] = "BACKUP"
        st["instances"].append(inst)
    return st


# ---------------------------------------------------------------------------
# Host info
# ---------------------------------------------------------------------------
def host_info():
    d = {"hostname": socket.gethostname(), "load": [], "mem": {}, "ip": ""}
    try:
        d["load"] = [round(x, 2) for x in os.getloadavg()]
    except Exception:
        pass
    try:
        with open("/proc/meminfo") as f:
            mm = {}
            for line in f:
                k, v = line.split(":", 1)
                mm[k.strip()] = int(v.strip().split()[0])  # kB
            tot = mm.get("MemTotal", 0)
            avail = mm.get("MemAvailable", 0)
            d["mem"] = {"total_mb": tot // 1024, "used_pct": round(100 * (tot - avail) / tot, 1) if tot else 0}
    except Exception:
        pass
    ok, ip = shell("hostname", "-I", timeout=5)
    if ok and ip:
        d["ip"] = ip.split()[0]
    return d


# ---------------------------------------------------------------------------
# Log hub: tail files or journalctl, fan out to SSE subscribers
# ---------------------------------------------------------------------------
class LogHub:
    def __init__(self):
        self.sources = {}        # name -> {"cmd": [...], "proc": Popen, "buf": deque, "subs": set}
        self.lock = threading.Lock()
        self._started = False

    def _detect(self, name, file_hint):
        """Return argv for a live-tailing command."""
        if os.path.exists(file_hint):
            return ["tail", "-n", "0", "-F", file_hint], "file", file_hint
        if shutil.which("journalctl"):
            unit = {"haproxy": "haproxy", "keepalived": "keepalived"}[name]
            ok, out = shell("systemctl", "cat", unit, timeout=5)
            if ok and out:
                return ["journalctl", "-u", unit, "-f", "-n", "0", "--no-pager", "--output=short-iso"], "journal", unit
        # last resort: rsyslog messages file
        for cand in ("/var/log/messages", "/var/log/syslog"):
            if os.path.exists(cand):
                return ["tail", "-n", "0", "-F", cand], "file", cand + f" (filtered: {name})"
        return None, "none", None

    def start(self):
        if self._started:
            return
        for name, hint in (("haproxy", Cfg.haproxy_log), ("keepalived", Cfg.keepalive_log)):
            cmd, kind, target = self._detect(name, hint)
            src = {"cmd": cmd, "kind": kind, "target": target, "subs": set(),
                   "buf": deque(maxlen=2000), "err": None}
            if cmd:
                p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
                src["proc"] = p
                threading.Thread(target=self._pump, args=(name, p, src), daemon=True).start()
            else:
                src["err"] = "no log source found (no file, no journal unit)"
            self.sources[name] = src
        self._started = True

    def _pump(self, name, proc, src):
        for line in proc.stdout:
            line = line.rstrip("\n")
            if not line:
                continue
            if src["kind"] == "file" and "filtered" in (src["target"] or ""):
                if name.lower() not in line.lower():
                    continue
            src["buf"].append(line)
            with self.lock:
                dead = set()
                for q in list(src["subs"]):
                    try:
                        if q.full():
                            try:
                                q.get_nowait()
                            except queue_mod.Empty:
                                pass
                        q.put_nowait(line)
                    except Exception:
                        dead.add(q)
                for q in dead:
                    src["subs"].discard(q)

    def subscribe(self, name, maxlen=500):
        self.start()
        src = self.sources.get(name)
        q = queue_mod.Queue(maxsize=maxlen)
        if src:
            with self.lock:
                src["subs"].add(q)
        return q, src

    def history(self, name, n):
        self.start()
        src = self.sources.get(name)
        if not src:
            return []
        if src["kind"] == "file" and src["target"] and os.path.exists(src["target"]):
            try:
                # tail-read: cap at 8MB so huge log files don't stall the request
                size = os.path.getsize(src["target"])
                cap = 8 * 1024 * 1024
                with open(src["target"], "rb") as f:
                    if size > cap:
                        f.seek(size - cap)
                        f.readline()
                    data = f.read()
                lines = data.decode("utf-8", "replace").splitlines()
                return lines[-n:]
            except Exception:
                pass
        return list(src["buf"])[-n:]

    def source_info(self, name):
        self.start()
        src = self.sources.get(name, {})
        return {"kind": src.get("kind"), "target": src.get("target"), "err": src.get("err")}


log_hub = LogHub()


# ---------------------------------------------------------------------------
# Collector thread (HAProxy metrics + keepalived)
# ---------------------------------------------------------------------------
class Collector:
    def __init__(self):
        self.db = db_init(Cfg.db_path)
        self.snap = None          # latest haproxy snapshot
        self.prev = None
        self.kv = None            # latest keepalived status
        self.sockspec = detect_stats_socket()
        self.last_ok = None
        self.last_err = None
        self.started_at = time.time()
        self._stop = threading.Event()

    def stop(self):
        self._stop.set()

    def poll(self):
        now = time.time()
        haproxy_up = 0
        if not self._stop.is_set():
            try:
                snap = haproxy_snapshot(self.sockspec)
                self.prev, self.snap = self.snap, snap
                info = snap["info"]
                if info.get("process_state", "").upper() in ("R", "RUNNING") or info.get("process_name"):
                    haproxy_up = 1
                self.last_ok, self.last_err = now, None
            except Exception as e:
                self.last_err = str(e)
                if self.snap:
                    haproxy_up = 0
                    snap, self.prev = self.prev, self.snap
                else:
                    snap = None
        row = self._metrics_row(now, haproxy_up)
        if row:
            self.db.execute(
                "INSERT OR REPLACE INTO samples VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row)
            self.db.commit()
        db_prune(self.db, now, Cfg.retention_days)

    def _metrics_row(self, now, haproxy_up):
        if not self.snap:
            return None
        s, p = self.snap, self.prev
        dt = max(now - (p["ts"] if p else now), 1)
        if p:
            def dcur(name):
                # total counters across frontends
                t_now = sum(f["stot"] for f in s["frontends"].values())
                t_prev = sum(f["stot"] for f in p["frontends"].values())
                return max(t_now - t_prev, 0) / dt
            bin_now = sum(f["bin"] for f in s["frontends"].values())
            bin_prev = sum(f["bin"] for f in p["frontends"].values())
            bout_now = sum(f["bout"] for f in s["frontends"].values())
            bout_prev = sum(f["bout"] for f in p["frontends"].values())
            econ_n = sum(f["econ"] for f in s["frontends"].values())
            econ_p = sum(f["econ"] for f in p["frontends"].values())
            eresp_n = sum(f["eresp"] for f in s["frontends"].values())
            eresp_p = sum(f["eresp"] for f in p["frontends"].values())
            eint_n = sum(f["eint"] for f in s["frontends"].values())
            eint_p = sum(f["eint"] for f in p["frontends"].values())
            econn_n = sum(f["econn"] for f in s["frontends"].values())
            econn_p = sum(f["econn"] for f in p["frontends"].values())
            rps = dcur("stot")
            in_bps = max(bin_now - bin_prev, 0) / dt
            out_bps = max(bout_now - bout_prev, 0) / dt
            err_ps = max(econ_n - econ_p, 0) / dt + max(eresp_n - eresp_p, 0) / dt + max(eint_n - eint_p, 0) / dt
            econ_ps = max(econ_n - econ_p, 0) / dt
            eresp_ps = max(eresp_n - eresp_p, 0) / dt
            eint_ps = max(eint_n - eint_p, 0) / dt
            econn_ps = max(econn_n - econn_p, 0) / dt
        else:
            rps = in_bps = out_bps = err_ps = econ_ps = eresp_ps = eint_ps = econn_ps = 0.0

        scur = sum(f["scur"] for f in s["frontends"].values())
        qcur = sum(f["qcur"] for f in s["frontends"].values())
        be = list(s["backends"].values())
        be_total = len(be)
        be_up = sum(1 for b in be if b.get("status", "").startswith(("UP", "L", "U")))
        all_srv = [x for v in s["servers"].values() for x in v]
        srv_total = len(all_srv)
        srv_up = sum(1 for x in all_srv if x["status"].startswith(("UP", "L", "U")))
        # weighted avg latency (rtime is ms*1000)
        rtime = (sum(f["rtime"] for f in s["frontends"].values()) / len(s["frontends"]) / 1000.0
                 if s["frontends"] else 0)
        ttime = (sum(f["ttime"] for f in s["frontends"].values()) / len(s["frontends"]) / 1000.0
                 if s["frontends"] else 0)
        return (int(now), round(rps, 3), round(in_bps, 1), round(out_bps, 1),
                scur, qcur, round(err_ps, 3), round(econ_ps, 3), round(eresp_ps, 3),
                round(eint_ps, 3), round(econn_ps, 3), be_up, be_total, srv_up, srv_total,
                round(rtime, 3), round(ttime, 3), haproxy_up)

    def loop(self):
        while not self._stop.is_set():
            t0 = time.time()
            self.poll()
            try:
                self.kv = keepalived_status(Cfg.keepalived_cfg)
            except Exception as e:
                self.last_err_kv = str(e)
            sleep_for = max(0.5, Cfg.interval - (time.time() - t0))
            self._stop.wait(sleep_for)


collector = Collector()
threading.Thread(target=collector.loop, daemon=True).start()


# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------
app = FastAPI(title="KeephaView", version="1.0")

# static assets (vendor js, css) — served read-only
app.mount("/vendor", StaticFiles(directory=os.path.join(STATIC, "vendor")), name="vendor")


@app.get("/", response_class=HTMLResponse)
def index():
    with open(os.path.join(STATIC, "index.html")) as f:
        return f.read()


@app.get("/api/status")
def api_status():
    s = collector.snap
    info = s["info"] if s else {}
    kv = collector.kv or {}
    return {
        "host": host_info(),
        "haproxy": {
            "up": bool(info),
            "version": info.get("haproxy_version", ""),
            "state": info.get("process_state", ""),
            "uptime_s": int(info.get("uptime", 0)),
            "mem_mb": round(int(info.get("mem", 0)) / 1048576, 1) if info.get("mem") else None,
            "fd": f"{info.get('fd_used', '?')}/{info.get('fd_limit', '?')}",
            "tasks": info.get("tasks", ""),
            "pid": info.get("pid", ""),
            "stats_socket": collector.sockspec,
            "last_err": collector.last_err,
            "collector_uptime_s": int(time.time() - collector.started_at),
        },
        "keepalived": kv or {"running": False, "instances": [], "err": collector.last_err_kv if hasattr(collector, "last_err_kv") else None},
        "meta": {"interval": Cfg.interval, "retention_days": Cfg.retention_days,
                 "generated": time.time()},
    }


def live_view():
    s = collector.snap
    if not s:
        return {"available": False, "error": collector.last_err or "no data yet"}
    out = {"available": True, "ts": s["ts"], "frontends": {}, "backends": {}, "servers": {},
           "health": s["health"]}
    for px, f in s["frontends"].items():
        out["frontends"][px] = f
    for px, b in s["backends"].items():
        out["backends"][px] = b
    for px, lst in s["servers"].items():
        out["servers"][px] = lst
    return out


@app.get("/api/live")
def api_live():
    return live_view()


@app.get("/api/metrics")
def api_metrics(range: str = Query("15m")):
    m = {"15m": 15, "1h": 60, "6h": 360, "24h": 1440, "7d": 10080}.get(range, 15)
    now = time.time()
    rows = db_range(collector.db, now, m, bucket_s=60 if m > 240 else 0)
    return {"range": range, "points": rows}


@app.get("/api/keepalived")
def api_keepalived():
    return keepalived_status(Cfg.keepalived_cfg)


@app.get("/api/config")
def api_config():
    htext = read_text(Cfg.haproxy_cfg)
    h = {"path": Cfg.haproxy_cfg, "exists": bool(htext), "defaults": {}, "frontends": {}, "backends": {}}
    if htext:
        clean = re.sub(r"#[^\n]*", "", htext)
        dm = re.search(r"^defaults\s*(.*?)(?=^(?:frontend|backend|listen|listen|peers|resolvers|mailers|userlist|http\-chk|tcp\-chk|program|ring|cache|applet|fcgi\-app|http\-server|crt\-store|pgp|peers)\s|^\s*$\n\s*#|\Z)", clean, re.M | re.S)
        # simpler: walk sections
        section = None
        for line in clean.splitlines():
            ls = line.strip()
            if not ls:
                continue
            if ls.startswith("frontend "):
                section = ("frontend", ls.split()[1])
                h["frontends"].setdefault(section[1], {"binds": [], "defaults": {}})
            elif ls.startswith("backend "):
                section = ("backend", ls.split()[1])
                h["backends"].setdefault(section[1], {"balance": None, "servers": [], "defaults": {}})
            elif ls.startswith("defaults"):
                section = ("defaults", None)
            elif section:
                kind, name = section
                if kind == "defaults":
                    m2 = re.match(r"(\S+)\s+(.*)", ls)
                    if m2 and m2.group(1) in ("mode", "timeout", "errorfile", "maxconn", "retries", "option", "log"):
                        h["defaults"].setdefault(m2.group(1), []).append(m2.group(2))
                elif kind == "frontend" and ls.startswith("bind "):
                    h["frontends"][name]["binds"].append(ls[5:])
                elif kind == "backend":
                    if ls.startswith("balance "):
                        h["backends"][name]["balance"] = ls[8:]
                    elif ls.startswith("server "):
                        parts = ls.split()
                        h["backends"][name]["servers"].append(
                            {"name": parts[1], "addr": parts[2] if len(parts) > 2 else "",
                             "check": any(x in ls for x in ("check", "check-ssl")),
                             "chk_params": [x for x in parts[3:] if x in
                                            ("check", "inter", "fall", "rise", "slowstart", "downinter", "alt", "observe")]})
                    elif re.match(r"(httpchk|http-check|option|timeout|default-server|retries|maxconn|cookie|stick-table|server-template)", ls):
                        m2 = re.match(r"(\S+)(?:\s+(.*))?", ls)
                        h["backends"][name]["defaults"].setdefault(m2.group(1), []).append(m2.group(2) or "")
    k = keepalived_status(Cfg.keepalived_cfg)
    return {"haproxy": h, "keepalived": k}


@app.get("/api/logs")
def api_logs(source: str = "haproxy", lines: int = 200, q: str = ""):
    if source not in ("haproxy", "keepalived"):
        return JSONResponse({"error": "source must be haproxy|keepalived"}, 400)
    lines = min(max(lines, 20), 2000)
    rows = log_hub.history(source, lines)
    if q:
        rows = [r for r in rows if q.lower() in r.lower()]
    return {"source": source, "info": log_hub.source_info(source), "lines": [r.rstrip() for r in rows]}


@app.get("/api/logs/stream")
def api_logs_stream(source: str = "haproxy"):
    if source not in ("haproxy", "keepalived"):
        return JSONResponse({"error": "bad source"}, 400)
    q, src = log_hub.subscribe(source)

    async def gen():
        yield f"data: {json.dumps({'type': 'init', 'info': log_hub.source_info(source)})}\n\n"
        last_ping = time.time()
        while True:
            while True:
                try:
                    line = q.get_nowait()
                except queue_mod.Empty:
                    break
                yield f"data: {json.dumps({'type': 'line', 'line': line})}\n\n"
                last_ping = time.time()
            if time.time() - last_ping > 5:
                yield ": ping\n\n"
                last_ping = time.time()
            await asyncio.sleep(0.25)

    return StreamingResponse(gen(), media_type="text/event-stream")


# asyncio import kept near its usage site for clarity
import asyncio  # noqa: E402


if __name__ == "__main__":
    import uvicorn
    print(f"KeephaView starting on {Cfg.host}:{Cfg.port} "
          f"(haproxy socket: {collector.sockspec}, keepalived: {Cfg.keepalived_cfg})")
    uvicorn.run(app, host=Cfg.host, port=Cfg.port, log_level="warning")

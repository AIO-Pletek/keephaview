#!/usr/bin/env python3
"""Fake HAProxy stats socket for testing KeephaView.

Serves `show stat`, `show info`, `show server state` on a unix socket
with simulated traffic (counters advance every second).
"""
import json
import os
import socket
import threading
import time

SOCK = os.environ.get("FAKE_HAPROXY_SOCK", "/tmp/fake-haproxy.sock")

# mutable counters
t0 = time.time()
state = {
    # frontend-level: stot (total reqs), bin/bout bytes, econ/eresp/eint errors, scur/qcur
    "fe_web":  dict(stot=120000, bin=900_000_000, bout=2_400_000_000, econ=12, eresp=3, eint=1, scur=84, qcur=0, rtime=125000, ttime=165000),
    "fe_api":  dict(stot=45000,  bin=300_000_000, bout=1_100_000_000, econ=2,  eresp=1, eint=0, scur=37, qcur=2, rtime=85000, ttime=121000),
    # backend/server
    "api1": dict(stot=30000, bin=200_000_000, bout=740_000_000, scur=24, econ=0, eresp=0, status="UP", chkfail=0, chkdown=0, lastcheck="L7OK"),
    "api2": dict(stot=15000, bin=100_000_000, bout=360_000_000, scur=13, econ=2, eresp=1, status="L7OKDOWN", chkfail=1, chkdown=1, lastcheck="Layer7 check failed '503 Service Unavailable'"),
    "static1": dict(stot=110000, bin=700_000_000, bout=1700_000_000, scur=51, econ=0, eresp=0, status="UP", chkfail=0, chkdown=0, lastcheck="L4OK"),
    "static2": dict(stot=10000, bin=200_000_000, bout=700_000_000, scur=33, econ=0, eresp=0, status="UP", chkfail=0, chkdown=0, lastcheck="L4OK"),
    "cache1": dict(stot=5000, bin=100_000_000, bout=150_000_000, scur=9, econ=0, eresp=0, status="DOWN", chkfail=3, chkdown=2, lastcheck="Connection refused"),
}

HDR = ("pxname,svname,qcur,qmax,scur,slam,stot,bin,bout,tot,dtot,ulim,status,weight,act,bck,"
       "chkfail,chkdown,lastcheck,chkhttpfail,openreq,feat,bfail,cfail,dreq,dresp,ereq,econ,eresp,"
       "eint,econn,err_rate,actconn,actconn_rate,totconn_rate,agob,qtime,ctime,rtime,ttime,lbtot")


def tick():
    """Advance counters each second."""
    w = state["fe_web"]
    w["stot"] += 250; w["bin"] += 1_600_000; w["bout"] += 4_100_000
    w["scur"] = 80 + (int(time.time()) % 7)
    a = state["fe_api"]
    a["stot"] += 95; a["bin"] += 540_000; a["bout"] += 1_900_000
    a["scur"] = 34 + (int(time.time()) % 5)
    a["qcur"] = max(0, (int(time.time()) % 11) - 7)
    s1, s2 = state["api1"], state["api2"]
    s1["stot"] += 60; s1["bin"] += 300_000; s1["bout"] += 1_100_000
    s2["stot"] += 30; s2["bin"] += 200_000; s2["bout"] += 800_000
    st1, st2 = state["static1"], state["static2"]
    st1["stot"] += 170; st1["bin"] += 1_300_000; st1["bout"] += 2_900_000
    st2["stot"] += 80;  st2["bin"] += 300_000;  st2["bout"] += 1_200_000
    state["cache1"]["stot"] += 4
    # occasional error spike
    if int(time.time()) % 23 == 0:
        w["econ"] += 1
    if int(time.time()) % 31 == 0:
        a["eresp"] += 1


def stat_row(px, sv, qcur=0, scur=0, stot=0, binb=0, boutb=0, status="", weight=1, act=1, bck=0,
             chkfail=0, chkdown=0, lastcheck="", econ=0, eresp=0, eint=0, rtime=0, ttime=0, agob=3600):
    tot = stot + econ + eresp + eint
    return [px, sv, qcur, 0, scur, 500, stot, binb, boutb, tot, 0, 2000, status, weight,
            act, bck, chkfail, chkdown, lastcheck, 0, 3, "-", "-", "-", 0, 0, 0, econ, eresp,
            eint, econ, 0, scur, 20, 90, agob, 0, 0, rtime, ttime, stot]


def show_stat_lines():
    w, a = state["fe_web"], state["fe_api"]
    s1, s2, st1, st2, c1 = state["api1"], state["api2"], state["static1"], state["static2"], state["cache1"]
    rows = [
        [HDR],
        stat_row("web","FRONTEND",qcur=0,scur=w["scur"],stot=w["stot"],binb=w["bin"],boutb=w["bout"],
                 status="OPEN",econ=w["econ"],eresp=w["eresp"],eint=w["eint"],rtime=w["rtime"],ttime=w["ttime"]),
        stat_row("api","FRONTEND",qcur=a["qcur"],scur=a["scur"],stot=a["stot"],binb=a["bin"],boutb=a["bout"],
                 status="OPEN",econ=a["econ"],eresp=a["eresp"],eint=a["eint"],rtime=a["rtime"],ttime=a["ttime"]),
        stat_row("web","BACKEND",scur=st1["scur"]+st2["scur"],stot=st1["stot"]+st2["stot"],
                 binb=st1["bin"]+st2["bin"],boutb=st1["bout"]+st2["bout"],status="UP",
                 econ=st1["econ"]+st2["econ"],eresp=st1["eresp"]+st2["eresp"],
                 lastcheck="2 active, 1 backup, chkdir OK"),
        stat_row("api","BACKEND",scur=s1["scur"]+s2["scur"],stot=s1["stot"]+s2["stot"],
                 binb=s1["bin"]+s2["bin"],boutb=s1["bout"]+s2["bout"],status="OPEN",
                 econ=s1["econ"]+s2["econ"],eresp=s1["eresp"]+s2["eresp"],
                 lastcheck="check failed, 1 server down"),
        stat_row("cache","BACKEND",scur=c1["scur"],stot=c1["stot"],binb=c1["bin"],boutb=c1["bout"],
                 status="DOWN",lastcheck="check failed"),
        stat_row("web","static1",scur=st1["scur"],stot=st1["stot"],binb=st1["bin"],boutb=st1["bout"],
                 status="UP",weight=1,chkfail=0,chkdown=0,lastcheck="L4OK",econ=st1["econ"]),
        stat_row("web","static2",scur=st2["scur"],stot=st2["stot"],binb=st2["bin"],boutb=st2["bout"],
                 status="UP",weight=1,chkfail=0,chkdown=0,lastcheck="L4OK",econ=st2["econ"]),
        stat_row("api","api1",scur=s1["scur"],stot=s1["stot"],binb=s1["bin"],boutb=s1["bout"],
                 status="UP",weight=1,chkfail=0,chkdown=0,lastcheck="L7OK",econ=s1["econ"],eresp=s1["eresp"]),
        stat_row("api","api2",scur=s2["scur"],stot=s2["stot"],binb=s2["bin"],boutb=s2["bout"],
                 status="DOWN",weight=0,chkfail=1,chkdown=1,lastcheck=s2["lastcheck"],econ=s2["econ"],eresp=s2["eresp"]),
        stat_row("cache","cache1",scur=c1["scur"],stot=c1["stot"],binb=c1["bin"],boutb=c1["bout"],
                 status="DOWN",weight=0,chkfail=3,chkdown=2,lastcheck="Connection refused"),
    ]
    return "\n".join(",".join(map(str, r)) for r in rows) + "\n\n"


def show_info():
    up = int(time.time() - t0) + 86400
    mem = 24_000_000 + (int(time.time()) % 50) * 1024
    kv = [
        ("haproxy_version", "2.8.12-1.gcp.1"),
        ("process_name", "cp0"),
        ("version", "2.8.12-1.gcp.1"),
        ("state", "R"),
        ("uptime", str(up)),
        ("mem", str(mem)),
        ("cpu", "2,1,97"),
        ("fd", "482/8192"),
        ("conn", f"{state['fe_web']['scur']+state['fe_api']['scur']}/4096"),
        ("tasks", "1"),
        ("pid", "4821"),
        ("fd_used", "482"),
        ("fd_limit", "8192"),
    ]
    return "\n".join(f"{k},{v}," for k, v in kv) + "\n\n"


def show_server_state():
    out = [
        {"name": "static1", "addr": "10.0.1.11", "port": 80, "status": "READY", "state": "S_RUN",
         "check_status": "L4OK", "check_health": "3/3 up",
         "check_result": "Layer4 check passed 'open() succeeded'", "check_duration": 4,
         "conn_cur": state["static1"]["scur"], "conn_limit": 2000, "weight": 1},
        {"name": "static2", "addr": "10.0.1.12", "port": 80, "status": "READY", "state": "S_RUN",
         "check_status": "L4OK", "check_health": "3/3 up",
         "check_result": "Layer4 check passed 'open() succeeded'", "check_duration": 3,
         "conn_cur": state["static2"]["scur"], "conn_limit": 2000, "weight": 1},
        {"name": "api1", "addr": "10.0.2.21", "port": 8080, "status": "READY", "state": "S_RUN",
         "check_status": "L7OK", "check_health": "2/3 up",
         "check_result": "Layer7 check passed '200 OK'", "check_duration": 12,
         "conn_cur": state["api1"]["scur"], "conn_limit": 1000, "weight": 1},
        {"name": "api2", "addr": "10.0.2.22", "port": 8080, "status": "READY", "state": "S_STOP",
         "check_status": "L7TOUT", "check_health": "2/3 up",
         "check_result": "Layer7 check failed 'timeout after 2000 ms'", "check_duration": 2000,
         "conn_cur": state["api2"]["scur"], "conn_limit": 1000, "weight": 0},
        {"name": "cache1", "addr": "10.0.3.31", "port": 6379, "status": "READY", "state": "S_STOP",
         "check_status": "L4CON", "check_health": "3/3 down",
         "check_result": "Layer4 check failed 'connection refused (111)'", "check_duration": 15,
         "conn_cur": 0, "conn_limit": 500, "weight": 0},
    ]
    return json.dumps(out) + "\n\n"


def handle(conn):
    try:
        while True:
            data = conn.recv(1024)
            if not data:
                break
            line = data.decode(errors="replace").strip()
            if line == "show stat":
                conn.sendall(show_stat_lines().encode())
            elif line == "show info":
                conn.sendall(show_info().encode())
            elif line == "show server state":
                conn.sendall(show_server_state().encode())
            elif line == "quit":
                break
            else:
                conn.sendall(b"unknown command\n\n")
    except Exception:
        pass
    finally:
        conn.close()


def main():
    if os.path.exists(SOCK):
        os.unlink(SOCK)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(SOCK)
    srv.listen(8)
    print(f"fake haproxy stats socket on {SOCK}", flush=True)
    def ticker():
        while True:
            time.sleep(1)
            tick()
    threading.Thread(target=ticker, daemon=True).start()
    while True:
        c, _ = srv.accept()
        threading.Thread(target=handle, args=(c,), daemon=True).start()


if __name__ == "__main__":
    main()

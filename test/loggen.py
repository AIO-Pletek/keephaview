#!/usr/bin/env python3
"""Append realistic haproxy + keepalived log lines to test log files (one line /2s)."""
import os
import random
import time
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
HP = os.path.join(BASE, "..", "logs", "haproxy.log")
KV = os.path.join(BASE, "..", "logs", "keepalived.log")

HP_TPL = [
    "Dec  2 {h}:{m}:{s} web1 haproxy[4821]: 103.24.5.9:52314 web/static1 200 12 - ---( 1/1/12) \"GET /index.html HTTP/1.1\" 2048",
    "Dec  2 {h}:{m}:{s} web1 haproxy[4821]: 103.24.5.9:52314 web/static1 200 8 - ---( 0/0/8) \"GET /css/app.css HTTP/1.1\" 45230",
    "Dec  2 {h}:{m}:{s} web1 haproxy[4821]: 10.0.0.7:40211 api/api1 200 23 - ---( 2/3/23) \"GET /api/v1/status HTTP/1.1\" 245",
    "Dec  2 {h}:{m}:{s} web1 haproxy[4821]: 10.0.0.7:40211 api/api1 200 9 - ---( 1/2/9) \"GET /api/v1/metrics HTTP/1.1\" 18932",
    "Dec  2 {h}:{m}:{s} web1 haproxy[4821]: 10.0.0.9:33120 api/api2 503 0 - ---( 0/0/2001) \"GET /api/v1/orders HTTP/1.1\" 0",
    "Dec  2 {h}:{m}:{s} web1 haproxy[4821]: Warning: Connection to server api2[3] is down: 1 active connection(s) on server.",
    "Dec  2 {h}:{m}:{s} web1 haproxy[4821]: Server api/api2 is DOWN, reason: Layer7 check failed, info: \"timeout after 2000 ms\", check duration: 2000.000. Remaining: 1 (50%).",
    "Dec  2 {h}:{m}:{s} web1 haproxy[4821]: Server api/api2 changed state to READY",
    "Dec  2 {h}:{m}:{s} web1 haproxy[4821]: Server cache/cache1 is DOWN, reason: Layer4 connection problem, info: \"connection refused\", check duration: 15. Active: 0 (0%).",
    "Dec  2 {h}:{m}:{s} web1 haproxy[4821]: Proxy 'web' has 2 backend server(s) available.",
]

KV_TPL = [
    "Dec  2 {h}:{m}:{s} web1 Keepalived[2144]: VRRP_Instance(VI_1) Sending broadcast sync VRRP packet",
    "Dec  2 {h}:{m}:{s} web1 Keepalived[2144]: VRRP_Instance(VI_1) Received broadcast sync VRRP packet",
    "Dec  2 {h}:{m}:{s} web1 Keepalived[2144]: VRRP_Script(chk_haproxy) succeeded",
    "Dec  2 {h}:{m}:{s} web1 Keepalived[2144]: VRRP_Instance(VI_1) transition to MASTER state",
    "Dec  2 {h}:{m}:{s} web1 Keepalived[2144]: VRRP_Instance(VI_1) Entering MASTER STATE",
    "Dec  2 {h}:{m}:{s} web1 Keepalived[2144]: VRRP_Instance(VI_1) setting VIPs",
    "Dec  2 {h}:{m}:{s} web1 Keepalived[2144]: VRRP_Instance(VI_1) Sending/switching ip to 103.24.13.139",
    "Dec  2 {h}:{m}:{s} web1 Keepalived[2144]: VRRP_Instance(VI_1) Received a VRRP V3 advertisement from 103.24.13.138, priority 101, interval 1s",
    "Dec  2 {h}:{m}:{s} web1 Keepalived[2144]: VRRP_Instance(VI_1) Going to BACKUP STATE (advertisment received)",
    "Dec  2 {h}:{m}:{s} web1 Keepalived[2144]: VRRP_Script(chk_haproxy) failed",
    "Dec  2 {h}:{m}:{s} web1 Keepalived[2144]: VRRP_Instance(VI_1) error(No usable VRRP script)",
    "Dec  2 {h}:{m}:{s} web1 Keepalived[2144]: Stopping Keepalived",
    "Dec  2 {h}:{m}:{s} web1 Keepalived[2144]: Starting Keepalived v2.2.8",
    "Dec  2 {h}:{m}:{s} web1 Keepalived[2144]: Registering File engine with healthchecker",
]


def stamp():
    d = datetime.now()
    return {"h": f"{d.hour:02d}", "m": f"{d.minute:02d}", "s": f"{d.second:02d}"}


def main():
    os.makedirs(os.path.dirname(HP), exist_ok=True)
    # seed a little history
    for i in range(40):
        with open(HP, "a") as f:
            f.write(random.choice(HP_TPL).format(**stamp()) + "\n")
        with open(KV, "a") as f:
            f.write(random.choice(KV_TPL).format(**stamp()) + "\n")
    i = 0
    while True:
        with open(HP, "a") as f:
            f.write(random.choice(HP_TPL).format(**stamp()) + "\n")
        if i % 3 == 0:
            with open(KV, "a") as f:
                f.write(random.choice(KV_TPL).format(**stamp()) + "\n")
        i += 1
        time.sleep(random.uniform(1.2, 2.5))


if __name__ == "__main__":
    main()

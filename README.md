# KeephaView

Web-based monitor untuk **HAProxy + Keepalived**: grafik trafik/RPS/sesi/latensi,
health + detail healthcheck per server, live log (HAProxy & Keepalived) dengan
filter & severity coloring, dan config inspector. Dark glassmorphism, ECharts,
zero CDN (jalan offline), tanpa auth — data tidak keluar dari host.

## Fitur

| Panel | Yang dipantau |
|---|---|
| Cluster status | Versi & uptime haproxy, state proses; Keepalived MASTER/BACKUP/DEMOTED, pemilik VIP, IP per-interface |
| KPI cards | RPS, traffic in/out, sesi aktif, backend up, server up, error rate, avg latency |
| Grafik (15m/1h/6h/24h/7d) | Traffic, RPS, sessions, health backend/server, latency, error breakdown (400/408/500/503/timeout) |
| Live servers | Status, check_status, check_health, check_result (mis. `Layer7 response is invalid`), check_duration, koneksi |
| Healthcheck detail | `show server state` + cfg: `inter/fall/rise/downinter/alt/observe`, `httpchk`, expected status |
| Live log | HAProxy & Keepalived via SSE: filter teks, severity coloring (ALM/CRIT/ERR merah, WARN oranye), pause/clear |
| Config inspector | defaults, frontends (binds), backends (balance + servers + parameter healthcheck), instance keepalived (prio, VIP, advert_int) |

**Sumber data (semua lokal di host tempat app ini jalan):**
- HAProxy stats socket (unix atau TCP): `show stat`, `show info`, `show server state`
- `keepalived.conf` (vrrp_instance, prio, VIP) + deteksi pemilik VIP via `ip addr`
- `haproxy.cfg` (defaults, sections, parameter healthcheck)
- Log: auto-detect file → journal → `/var/log/messages`

Polling tiap 5 detik, riwayat metric di SQLite (default 7 hari, prune otomatis).

## Quick start

```bash
# sebagai root di host haproxy:
scp keephaview-1.0.0.tar.gz root@<host>:/tmp/
ssh root@<host>
tar xzf /tmp/keephaview-1.0.0.tar.gz -C /tmp && cd /tmp/keephaview
./install.sh
# edit /opt/keephaview/keephaview.env kalau perlu, lalu:
systemctl restart keephaview
# buka http://<host>:8080
```

Detail instalasi: [docs/INSTALL.md](docs/INSTALL.md)
Panduan penggunaan dashboard: [docs/USAGE.md](docs/USAGE.md)
Masalah & solusi: [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md)

## Prasyarat haproxy.cfg

KeephaView butuh stats socket **level admin** supaya detail healthcheck
(`show server state`) terbaca:

```
global
    stats socket /run/haproxy/admin.sock mode 600 level admin
```

Kalau pakai `level user`, dashboard tetap jalan (show stat) tapi panel
healthcheck detail per server tidak tersedia.

## Konfigurasi (env)

Semua lewat `/opt/keephaview/keephaview.env` (dibuat `install.sh`):

| Var | Default | Keterangan |
|---|---|---|
| `HA_HOST` | `0.0.0.0` | bind address |
| `HA_PORT` | `8080` | port web |
| `HA_DB` | `/var/lib/keephaview/history.db` | SQLite history |
| `HAPROXY_STATS_SOCKET` | *(auto)* | unix socket; kosong = auto-detect dari baris `stats socket` di haproxy.cfg, fallback path umum |
| `HAPROXY_STATS_HOST` | `127.0.0.1` | untuk stats socket TCP |
| `HAPROXY_STATS_PORT` | `8404` | untuk stats socket TCP |
| `HAPROXY_STATS_LEVEL` | `admin` | level socket (harus sesuai haproxy.cfg) |
| `HAPROXY_CFG` | `/etc/haproxy/haproxy.cfg` | path config haproxy |
| `KEEPALIVED_CFG` | `/etc/keepalived/keepalived.conf` | path config keepalived |
| `HAPROXY_LOG_FILE` | *(auto)* | kosong = auto-detect file/journal |
| `KEEPALIVED_LOG_FILE` | *(auto)* | kosong = auto-detect file/journal |
| `KEEPALIVED_UNIT` | `keepalived` | nama unit journal |
| `HA_INTERVAL` | `5` | interval polling detik |
| `HA_RETENTION_DAYS` | `7` | retention history |

## API (untuk integrasi)

| Endpoint | Deskripsi |
|---|---|
| `GET /` | dashboard |
| `GET /api/status` | status cluster ringkas (haproxy up/versi, kv instances, VIP) |
| `GET /api/live` | snapshot live: frontends, backends, servers, detail healthcheck |
| `GET /api/metrics?range=15m\|1h\|6h\|24h\|7d` | riwayat metrik (untuk grafik/scripting) |
| `GET /api/logs?source=haproxy\|keepalived&lines=200&q=DOWN` | log + filter |
| `GET /api/logs/stream?source=...` | SSE live log |
| `GET /api/config` | parsed haproxy.cfg + keepalived.conf |

## Keamanan

Tanpa auth by design (monitor internal). Proteksi:
- Firewall: `ufw allow 8080 from 10.0.0.0/8`
- Atau pasang di belakang reverse proxy (nginx/caddy) dengan basic auth/SSO.

## Test / dev (tanpa haproxy beneran)

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install fastapi 'uvicorn[standard]'
python3 test/fake_haproxy.py &    # fake stats socket di /tmp/fake-haproxy.sock
python3 test/loggen.py &          # generator log haproxy/keepalived
HAPROXY_STATS_SOCKET=/tmp/fake-haproxy.sock HAPROXY_STATS_LEVEL=admin \
HAPROXY_CFG=test/haproxy.cfg KEEPALIVED_CFG=test/keepalived.conf \
HAPROXY_LOG_FILE=logs/haproxy.log KEEPALIVED_LOG_FILE=logs/keepalived.log \
HA_DB=/tmp/kv-test.db .venv/bin/python -m uvicorn app:app --port 8710
# buka http://127.0.0.1:8710
```

## Lisensi

MIT

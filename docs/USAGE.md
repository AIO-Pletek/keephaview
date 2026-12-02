# Panduan Penggunaan Dashboard

Buka `http://<host>:8080`. Semua data dipoll tiap 5 detik dari host lokal;
grafik otomatis menyegarkan diri sendiri.

## 1. Baris status cluster (atas)

- **HAProxy** — badge UP/DOWN, versi, uptime proses, jumlah frontend/backend/server.
  Kalau DOWN: stats socket tidak reachable (lihat troubleshooting).
- **Keepalived** — badge per `vrrp_instance` (MASTER/BACKUP/DEMOTED),
  versi keepalived, dan **pemilik VIP** — IP VIP dibandingkan dengan IP lokal
  via `ip addr`: kalau VIP ada di host ini → "VIP aktif di host ini".
- **VIP** — daftar VIP dari config, dengan indikator aktif/tidak di host ini.

Catatan: state MASTER/BACKUP dibaca dari `state` di `keepalived.conf` host
ini; deteksi failover ditunjukkan lewat kepemilikan VIP.

## 2. KPI cards

| Card | Arti |
|---|---|
| Requests /s | RPS aggregate semua frontend |
| In / Out | traffic masuk/keluar (B/s, auto KB/MB) |
| Sessions aktif | session yang sedang hidup |
| Backends up | backend yang statusnya OPEN (ada server available) |
| Servers up | server UP / total |
| Errors /s | rate error HTTP + timeout |
| Latency rata | rata-rata `rtime`/`ttime` per request (ms) |

## 3. Grafik

Pilih rentang: **15m / 1h / 6h / 24h / 7d** (history di SQLite, default 7 hari).

- **Traffic** — in/out per waktu.
- **Requests /s** — RPS.
- **Sessions** — sesi aktif.
- **Backend health** — % backend UP dan jumlah server UP (garis 0-100%).
  Drop ke 0 = seluruh backend down.
- **Latency** — avg rtime & ttime (ms).
- **Error breakdown** — stacked: HTTP 400/408/500/503 + timeout (econ/eresp/eint).

## 4. Tabel Live servers

Per server (semua backend):
- **Status** — UP / DOWN / DRAIN / OPEN dsb.
- **Check status / health** — status & hasil healthcheck haproxy.
- **Check result** — pesan detail, mis. `Layer7 response is invalid`
  (HTTP check gagal), `1234 is DOWN`, `No check attempted`.
- **Check duration** — durasi check terakhir.
- **Kon** — koneksi saat ini.

Baris merah = server down. Ini cara tercepat lihat server mana yang bermasalah.

## 5. Healthcheck detail

Panel ini menggabungkan dua sumber:

1. **`show server state`** (runtime) — check_status, check_health,
   check_result, check_duration, conn_cur/conn_limit, server_state,
   admin_state.
2. **`haproxy.cfg`** (config) — parameter check per server:
   `inter` (interval), `fall` (berapa check gagal sebelum DOWN),
   `rise` (berapa check sukses sebelum UP), `downinter`, `alt`, `observe`,
   plus `httpchk` (HTTP check method/path) dan expected status,
   `retries`, `maxconn`.

Cara baca saat insiden:
- server DOWN + `check_result` = `Layer7 ... invalid` → app balik bukan 200
  → cek endpoint health app di server itu.
- DOWN + `... is DOWN` (TCP) → port tidak listen → cek process app.
- DOWN + `No check attempted` / `check disabled` → check dimatikan di config
  (`check` tanpa `inter`), atau admin disable.
- Latency check membengkak → server overloaded.

## 6. Live log

Dua tab: **HAProxy** dan **Keepalived**.

- Log mengalir real-time (Server-Sent Events) dari sumber auto-detect:
  file log → journal → `/var/log/messages`.
- **Filter**: ketik teks (mis. `DOWN`, `L7`, `VRRP`) — case-insensitive.
- **Severity coloring**: ALM/CRIT/ERR merah, WARN oranye, INFO netral.
- **Pause** menghentikan streaming sementara (tanpa reset posisi),
  **Clear** mengosongkan tampilan (streaming lanjut).
- Jumlah log di buffer: 2000 per source (di server).

Pola yang perlu dipantau:
- haproxy: `Server ... is DOWN`, `... is BACK`, `Transferred ... bytes`,
  `Closing ... because of ...`
- keepalived: `VRRP_Instance(VI_1) Entering BACKUP STATE`,
  `Entering MASTER STATE`, `Received lower prio advert`,
  `Preempting`, `track script ... status change`.

## 7. Config inspector

Read-only parse dari `haproxy.cfg` + `keepalived.conf`:

- **defaults** — mode, timeout, retries, maxconn, option.
- **Frontends** — nama + baris `bind`.
- **Backends** — `balance`, `option`/`httpchk`/`http-check`,
  `default-server` (parameter healthcheck global backend), dan per-server:
  nama, address, weight, parameter check yang tersisa di cfg.
- **Keepalived** — per instance: state config, priority, advert_int,
  interface, VIP.

Pakai ini untuk memverifikasi parameter healthcheck yang aktif tanpa
buka file config — cocok saat cross-check dengan panel healthcheck detail.

## 8. Integrasi / scripting (API)

```bash
# status ringkas
curl -s http://<host>:8080/api/status | python3 -m json.tool

# snapshot live (termasuk detail healthcheck)
curl -s http://<host>:8080/api/live | python3 -m json.tool

# riwayat metrik 1 jam terakhir (1 sample per polling)
curl -s "http://<host>:8080/api/metrics?range=1h" | python3 -m json.tool

# log terakhir + filter
curl -s "http://<host>:8080/api/logs?source=haproxy&lines=50&q=DOWN"

# SSE live log (contoh: tee ke file)
curl -sN "http://<host>:8080/api/logs/stream?source=keepalived"
```

Contoh alert sederhana (cron): alert kalau ada server down.

```bash
# /etc/cron.d/keephaview-alert  (setiap menit)
* * * * * root curl -s http://127.0.0.1:8080/api/live | python3 -c '
import json,sys
d=json.load(sys.stdin)
down=[s["name"] for s in d["servers"] if s["status"].upper() in ("DOWN","DRAIN")]
if down: print(f"[keephaview] servers down: {\", \".join(down)}")'
```

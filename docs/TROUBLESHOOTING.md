# Troubleshooting

## `haproxy.up: false` (badge HAProxy DOWN)

Stats socket tidak bisa dihubungi. Cek berurutan:

1. **Socket ada?**
   ```bash
   ls -la /run/haproxy/admin.sock
   ss -lx | grep admin.sock
   ```
2. **Level socket cukup?**
   ```bash
   grep "stats socket" /etc/haproxy/haproxy.cfg
   # harus: level admin
   echo "show info" | socat stdio /run/haproxy/admin.sock | head -3
   ```
   Kalau `level user` → ganti ke `admin`, `systemctl reload haproxy`.
3. **Path di env sesuai?**
   ```bash
   grep HAPROXY_STATS /opt/keephaview/keephaview.env
   # path di env harus persis seperti di haproxy.cfg
   systemctl restart keephaview
   ```
4. **Stats socket TCP?** Isi `HAPROXY_STATS_HOST`/`HAPROXY_STATS_PORT`,
   kosongkan `HAPROXY_STATS_SOCKET`.
5. **Hak akses socket** — app jalan sebagai root, jadi mode 600 root:root aman.
   Kalau haproxy jalan sebagai user lain dan socket milik user itu,
   `systemctl edit haproxy` → tambah `SupplementaryGroups=<group haproxy>`
   atau set socket `mode 660` + group.

Log detail collector: `journalctl -u keephaview -f` (baris `haproxy:`).

## Panel healthcheck detail kosong

- Butuh `level admin` (lihat atas). `show server state` hanya di level admin.
- Cek `/api/live` → field `health`: kalau object kosong, socket level kurang.

## Keepalived: state tidak tampil / `instances: []`

1. `KEEPALIVED_CFG` di env harus pointing ke file config yang benar:
   ```bash
   ls -la /etc/keepalived/keepalived.conf
   grep -n "vrrp_instance" /etc/keepalived/keepalived.conf
   ```
2. Format harus `vrrp_instance NAME { ... }` (brace matching). Block
   `vrrp_script` tidak dihitung sebagai instance — itu normal.
3. Kalau pakai include (`!include /etc/keepalived/vrrp.d/*.conf`),
   instance ada di file lain — KeephaView membaca satu file;
   arahkan `KEEPALIVED_CFG` ke file yang berisi instance,
   atau gabungkan ke satu file.

## Log tidak muncul

- Cek sumber yang terdeteksi: `curl -s :8080/api/logs?source=haproxy` →
  field `info`/`source` menunjukkan path file/journal yang dipakai.
- haproxy log ke remote (rsyslog syslog-ng ke host lain)? File lokal kosong —
  arahkan `HAPROXY_LOG_FILE` ke file yang benar, atau log juga ke lokal.
- Journal: unit haproxy harus bernama `haproxy` (default). Kalau custom
  (mis. `haproxy-frontend`), set via config haproxy yang sesuai atau
  pakai file log.
- Pastikan baris log punya timestamp yang bisa di-parse (format rsyslog
  default didukung).

## Grafik kosong / titik-titik jarang

- History terisi mulai app jalan; setelah restart, grafik baru terisi
  setelah beberapa polling (5 detik/sampel).
- Rentang `7d` kosong di awal = history belum terisi 7 hari.
- Cek DB: `sqlite3 /var/lib/keephaview/history.db 'select count(*) from metrics;'`

## Port 8080 tidak bisa diakses dari jaringan

- `ss -ltnp | grep 8080` — service listen?
- Firewall host (lihat INSTALL.md §5).
- Security group cloud (GCP/AWS) — buka port ke sumber yang diizinkan.
- `HA_HOST` di env: `0.0.0.0` = semua interface; `127.0.0.1` = lokal saja
  (cukup kalau pakai reverse proxy / SSH tunnel).

SSH tunnel dari laptop:
```bash
ssh -L 8080:127.0.0.1:8080 root@<host>
# buka http://127.0.0.1:8080 di browser lokal
```

## `service keephaview failed`

```bash
systemctl status keephaview -l
journalctl -u keephaview -n 50 --no-pager
```

Umum:
- `ModuleNotFoundError: fastapi` → venv rusak (python host beda).
  Solusi: `rm -rf /opt/keephaview/.venv && systemctl start keephaview`
  (installer akan rebuild) atau install manual sesuai INSTALL.md §6.
- `address already in use` → port 8080 dipakai app lain;
  ganti `HA_PORT` di env.
- `No such file` di `EnvironmentFile` → hapus/recreate:
  `cp /tmp/keephaview/... ` atau jalankan ulang bagian env installer;
  simplest: `./install.sh` ulang (idempotent).

## Data "stuck" (grafik datar padahal traffic berubah)

- Collector error terus-menerus: `journalctl -u keephaview` → cari
  `haproxy:`/`error`. Biasanya socket terputus (haproxy reload tanpa
  socket persist, atau `maxconn` socket kecil).
- Haproxy reload/rotate socket: KeephaView connect ulang tiap polling,
  jadi self-healing — cek lagi setelah 1-2 menit.

## Performa host

- Overhead kecil: 1 polling/5s + SQLite write + 1-2 `ip addr`/`systemctl`
  per cycle. Negligible untuk server normal.
- `HA_INTERVAL=10` untuk kurangi overhead lagi.
- Retention 7 hari ≈ beberapa MB saja.

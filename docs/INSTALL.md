# Instalasi KeephaView

## 1. Persiapan host

KeephaView jalan **di host yang sama** dengan HAProxy (dan idealnya keepalived),
karena semua sumber datanya lokal (stats socket, config, log).

Prasyarat:
- Python 3.10+ (3.12 disarankan)
- HAProxy running dengan stats socket `level admin`
- Keepalived running (opsional — panel keepalived tetap tampil dari config)
- root access untuk `install.sh`

Cek dulu stats socket haproxy kamu:

```bash
grep -n "stats socket" /etc/haproxy/haproxy.cfg
# contoh yang benar:
# stats socket /run/haproxy/admin.sock mode 600 level admin
echo "show info" | socat stdio /run/haproxy/admin.sock | head -5
```

Kalau belum ada, tambahkan di section `global`:

```
global
    stats socket /run/haproxy/admin.sock mode 600 level admin
```

lalu `systemctl reload haproxy`.

> `level admin` diperlukan untuk `show server state` (detail healthcheck).
> `level user` tetap bisa untuk `show stat`, tapi panel detail healthcheck
> tidak lengkap.

## 2. Instalasi cepat (installer)

```bash
# salin tarball ke host (contoh dari mesin lain):
scp keephaview-1.0.0.tar.gz root@<host>:/tmp/

# di host:
tar xzf /tmp/keephaview-1.0.0.tar.gz -C /tmp
cd /tmp/keephaview
./install.sh
```

Installer melakukan:
1. copy file app → `/opt/keephaview`
2. venv: pakai venv yang dibundel (kalau python host kompatibel);
   kalau tidak → rebuild venv dari system `python3`, install dari
   `wheels/` yang dibundel (offline), fallback ke pip online
3. tulis `/opt/keephaview/keephaview.env` (template config)
4. buat `/var/lib/keephaview/` (history DB)
5. pasang `/etc/systemd/system/keephaview.service`, enable + start
6. tampilkan status service

Hasil: service `keephaview` jalan di port 8080.

## 3. Konfigurasi

Edit env file, lalu restart:

```bash
vim /opt/keephaview/keephaview.env
systemctl restart keephaview
```

Reference lengkap semua variable ada di [README.md](../README.md#konfigurasi-env).
Yang paling sering perlu diset:

```
HAPROXY_STATS_SOCKET=/run/haproxy/admin.sock   # kalau auto-detect meleset
HA_PORT=8080                                    # port web
HAPROXY_CFG=/etc/haproxy/haproxy.cfg            # path config
KEEPALIVED_CFG=/etc/keepalived/keepalived.conf  # path config
```

> `HAPROXY_STATS_SOCKET` kosong = auto-detect dari baris `stats socket`
> di haproxy.cfg, fallback ke path umum. Isi manual kalau config lo
> pakai path aneh atau stats socket TCP.

## 4. Verifikasi

```bash
systemctl status keephaview
curl -s http://127.0.0.1:8080/api/status | python3 -m json.tool
```

`haproxy.up` harus `true` dan `version` terisi. Kalau `false`, cek
[troubleshooting](TROUBLESHOOTING.md).

Buka `http://<host>:8080` di browser.

## 5. Firewall

```bash
# hanya dari subnet management (sesuaikan):
ufw allow from 10.0.0.0/8 to any port 8080 proto tcp
# atau
firewall-cmd --permanent --add-rich-rule='rule family=ipv4 source address=10.0.0.0/8 port port=8080 protocol=tcp accept'
firewall-cmd --reload
```

## 6. Instalasi manual (tanpa installer)

```bash
mkdir -p /opt/keephaview && cp -r app.py static docs /opt/keephaview/
cd /opt/keephaview
python3 -m venv .venv
.venv/bin/pip install -q fastapi 'uvicorn[standard]'
# (offline: .venv/bin/pip install -q --no-index --find-links /tmp/keephaview/wheels fastapi 'uvicorn[standard]')

cp keephaview.service /etc/systemd/system/keephaview.service
mkdir -p /var/lib/keephaview
# buat /opt/keephaview/keephaview.env (template ada di installer / README)
systemctl daemon-reload
systemctl enable --now keephaview
```

## 7. Upgrade

```bash
systemctl stop keephaview
tar xzf /tmp/keephaview-X.Y.Z.tar.gz -C /tmp
cp -r /tmp/keephaview/{app.py,static,docs} /opt/keephaview/
# venv & DB tidak disentuh — history tetap ada
systemctl start keephaview
```

## 8. Uninstall

```bash
systemctl disable --now keephaview
rm /etc/systemd/system/keephaview.service
systemctl daemon-reload
rm -rf /opt/keephaview /var/lib/keephaview
```

## 9. Stats socket TCP (bukan unix)

Kalau haproxy lo pakai stats socket TCP:

```
# haproxy.cfg
stats socket 127.0.0.1:8404 level admin
```

```
# keephaview.env
HAPROXY_STATS_SOCKET=          # kosongkan
HAPROXY_STATS_HOST=127.0.0.1
HAPROXY_STATS_PORT=8404
```

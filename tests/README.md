# Regression Feature Checks

`feature_checks.py` is a zero-dependency Python 3 `unittest` suite that validates core `ESPZWApplianceT2` runtime features over HTTP (and optionally UART boot logs via `serial_monitor.py`).

## Prerequisites

- Python 3.8+ (standard library only; no `pip` installs required)
- Reachable `ESPZWApplianceT2` device on the network (already provisioned in STA mode)
- Optional: `serial_monitor.py` running against the board's serial port for RTC/crash/boot-health assertions during reboot and OTA tests

## Quick HTTP Check (Non-Destructive)

Runs discovery, static/gzip/ETag/keep-alive HTTP, config validation & round-trip (auto-restored), provisioning state, storage capability + 1 MiB `user` dump, WebDAV CRUD inside `/.fs/storage/_zw_selftest` (auto-deleted), and non-destructive OTA/reboot guards:

```powershell
python tests/feature_checks.py --host <BOARD_IP> -v
```

Useful flags:

- `--skip-webdav` — skip WebDAV CRUD suite (also auto-skips if `OPTIONS /.fs/` returns `404`)
- `--skip-storage-dump` — skip the 1 MiB `GET /!sys/storage?type=user` download
- `--include-wifi-scan` — enable `GET /!sys/prov/sta.aplist` (triggers an active Wi-Fi scan)
- Standard `unittest` flags (`-v`, `-k <pattern>`, `-f`) are forwarded automatically

## Full Hardware-in-the-Loop (HIL) Check

Exercises warm reboot + persisted config + salted RTC integrity check, active Wi-Fi scan, serial crash/health assertions, and full dual-slot Web-OTA upload & reboot:

```powershell
$py  = "C:\Users\adam\scoop\persist\uv\tools\versions\platformio\Scripts\python.exe"
$mon = "$HOME\.gemini\config\plugins\serial-monitor\tools\serial_monitor.py"
$port = "rfc2217://192.168.56.40:3030?ign_set_control"

& $py $mon ensure --port $port
& $py tests/feature_checks.py `
  --host <BOARD_IP> `
  --allow-reboot `
  --include-wifi-scan `
  --serial-port $port `
  --ota-bin .pio/build/esp01_4m/firmware.bin `
  -v
```

## Covered Test Groups

| Class | Coverage |
| :--- | :--- |
| `TestDiscoveryAndSysFunc` | `/!sys/boot_serial`, `/!sys/discover` schema & methods, `/!sys` error handling |
| `TestFileServingAndHttp` | `/`, `/config/`, MIME types, `ETag` / `If-None-Match` (`304`), `._serve_as_.gz` gzip, `404`, HTTP/1.1 keep-alive |
| `TestConfigAPI` | Strict hostname/location validation, `identity` & `time` round-trip with restore |
| `TestProvisioningAPI` | `/!sys/prov/sta.state`, `/!sys/prov/sta.config` validation, optional active scan (`sta.aplist`) |
| `TestStorageAPI` | Boot serial / type guards, capability list, non-aligned `PUT` rejection, 1 MiB `user` dump |
| `TestWebDAV` | `OPTIONS`, `MKCOL`, `PUT`, `HEAD`, `GET`, `PROPFIND` (`0`/`1`/`infinity`), `PROPPATCH`, `COPY` (incl. `Depth: 0` overwrite), `MOVE`, `DELETE`, traversal rejection |
| `TestOTAAndReboot` | `/!sys/ota/state`, toggle/payload/boot-serial guards, optional warm reboot + RTC integrity check, optional full Web-OTA upload & slot switch |

## State-Safety Guarantees

- Every mutating test (`identity`, `time`, and WebDAV) snapshots original state or isolates files under `/.fs/storage/_zw_selftest` and restores/cleans up via `unittest` `addCleanup`.
- All HTTP requests send `Connection: close` by default (except the explicit keep-alive test) so ESP8266 lwIP sockets are released promptly.
- `--ota-bin` flashes only the inactive OTA slot and switches boot slot cleanly; `/storage` and `nvs` partitions are never erased.

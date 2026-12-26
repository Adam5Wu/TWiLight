#!/usr/bin/env python3
"""Regression feature checks for ESPZWApplianceT2 appliances.

Pure Python 3 standard-library unittest suite covering discovery/sysfunc,
static file serving (ETag, gzip, keep-alive), config API, provisioning API,
storage API, WebDAV CRUD, and optional reboot / RTC / serial / Web-OTA checks.
"""

from __future__ import annotations

import argparse
import gzip
import http.client
import json
import os
import re
import subprocess
import sys
import time
import unittest
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


HEX8_RE = re.compile(r"^[0-9A-F]{8}$")
MAC_RE = re.compile(r"^[0-9A-F]{2}(:[0-9A-F]{2}){5}$")
STORAGE_DISPOSITION_RE = re.compile(
    r'attachment;\s*filename="[^"]+_\d+\.littlefs"'
)
CRASH_PATTERNS = (
    "Guru Meditation",
    "LoadStoreError",
    "LoadStoreAlignment",
    "LoadProhibited",
    "StoreProhibited",
    "IllegalInstruction",
    "WDT reset",
    "Soft WDT",
    "Task watchdog",
    "assert failed",
    "abort() was called",
    "Appliance initialization failed!",
)
WEBDAV_METHODS = (
    "COPY",
    "DELETE",
    "GET",
    "HEAD",
    "MKCOL",
    "MOVE",
    "OPTIONS",
    "PROPFIND",
    "PROPPATCH",
    "PUT",
)
WEBDAV_TEST_ROOT = "/.fs/storage/_zw_selftest"


@dataclass
class Config:
    host: str
    port: int = 80
    timeout: float = 10.0
    serial_port: Optional[str] = None
    serial_monitor_py: str = ""
    allow_reboot: bool = False
    include_wifi_scan: bool = False
    ota_bin: Optional[str] = None
    skip_webdav: bool = False
    skip_storage_dump: bool = False

    @property
    def host_header(self) -> str:
        return self.host if self.port == 80 else f"{self.host}:{self.port}"

    @property
    def reboot_enabled(self) -> bool:
        return self.allow_reboot or bool(self.ota_bin)


CFG: Config = Config(host="")


def http_request(
    method: str,
    path: str,
    body: Optional[bytes | str] = None,
    headers: Optional[Dict[str, str]] = None,
    conn: Optional[http.client.HTTPConnection] = None,
    timeout: Optional[float] = None,
) -> Tuple[int, str, Dict[str, str], bytes]:
    """Send an HTTP request and return (status, reason, headers_lower, body).

    Uses Connection: close when conn is None so ESP8266 lwIP sockets are freed
    immediately.
    """
    req_headers: Dict[str, str] = {"Host": CFG.host_header}
    if headers:
        req_headers.update(headers)
    if conn is None and not any(k.lower() == "connection" for k in req_headers):
        req_headers["Connection"] = "close"

    payload: Optional[bytes]
    if body is None:
        payload = None
    elif isinstance(body, str):
        payload = body.encode("utf-8")
    else:
        payload = body

    owns_conn = conn is None
    if owns_conn:
        conn = http.client.HTTPConnection(
            CFG.host, CFG.port, timeout=timeout or CFG.timeout
        )
    assert conn is not None

    try:
        conn.request(method, path, body=payload, headers=req_headers)
        resp = conn.getresponse()
        data = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp.reason, resp_headers, data
    finally:
        if owns_conn:
            conn.close()


def http_json(
    method: str,
    path: str,
    obj: Any = None,
    headers: Optional[Dict[str, str]] = None,
) -> Tuple[int, Dict[str, str], Any]:
    req_headers = dict(headers or {})
    body: Optional[bytes] = None
    if obj is not None:
        body = json.dumps(obj).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    status, _reason, resp_headers, data = http_request(
        method, path, body=body, headers=req_headers
    )
    is_json = "application/json" in resp_headers.get("content-type", "").lower()
    parsed = json.loads(data.decode("utf-8")) if data and (status < 400 or is_json) else None
    return status, resp_headers, parsed


def get_boot_serial() -> str:
    status, _reason, _headers, data = http_request("GET", "/!sys/boot_serial")
    if status != 200:
        raise AssertionError(f"GET /!sys/boot_serial returned HTTP {status}")
    bs = data.decode("ascii", errors="strict").strip()
    if not HEX8_RE.match(bs):
        raise AssertionError(f"Invalid boot_serial format: {bs!r}")
    return bs


def wait_for_device(
    timeout: float = 35.0, old_boot_serial: Optional[str] = None
) -> Dict[str, Any]:
    deadline = time.monotonic() + timeout
    last_err: Optional[Exception] = None
    while time.monotonic() < deadline:
        try:
            status, _headers, data = http_json("GET", "/!sys/discover")
            if status == 200 and isinstance(data, dict):
                if old_boot_serial is None or data.get("boot_serial") != old_boot_serial:
                    return data
        except Exception as exc:  # noqa: BLE001
            last_err = exc
        time.sleep(0.5)
    raise AssertionError(
        f"Timed out waiting for device {CFG.host}:{CFG.port} after {timeout:.1f}s "
        f"(last error: {last_err})"
    )


def _run_serial_monitor(*args: str) -> Optional[str]:
    if not CFG.serial_port:
        return None
    if not CFG.serial_monitor_py or not os.path.isfile(CFG.serial_monitor_py):
        raise FileNotFoundError(
            f"serial_monitor.py not found at {CFG.serial_monitor_py!r}"
        )
    cmd = [sys.executable, CFG.serial_monitor_py, *args, "--port", CFG.serial_port]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    if proc.returncode != 0:
        raise RuntimeError(
            f"serial_monitor.py {' '.join(args)} failed ({proc.returncode}): "
            f"{proc.stderr.strip() or proc.stdout.strip()}"
        )
    return proc.stdout


def serial_mark(label: str) -> None:
    _run_serial_monitor("mark", label)


def serial_tail_since(label: str) -> str:
    out = _run_serial_monitor("tail", "--since-mark", label)
    return out or ""


def assert_clean_serial_log(testcase: unittest.TestCase, log_text: str) -> None:
    for pat in CRASH_PATTERNS:
        testcase.assertNotIn(
            pat, log_text, f"Found crash/fatal pattern {pat!r} in serial log"
        )
    testcase.assertIn(
        "sta ip:", log_text, "Serial boot log missing STA IP assignment ('sta ip:')"
    )
    testcase.assertIn(
        "HTTPD", log_text, "Serial boot log missing HTTPD startup message"
    )


def dav_dest(path: str) -> str:
    if not path.startswith("/"):
        path = "/" + path
    return f"http://{CFG.host_header}{path}"


def dav_cleanup_root() -> None:
    """Best-effort recursive cleanup of WEBDAV_TEST_ROOT."""
    status, _r, _h, _d = http_request("DELETE", WEBDAV_TEST_ROOT)
    if status not in (204, 404):
        raise AssertionError(
            f"Unexpected status cleaning up {WEBDAV_TEST_ROOT}: HTTP {status}"
        )


def _normalize_identity(data: Dict[str, Any]) -> Dict[str, str]:
    # AppConfig omits empty strings when marshaling against an empty base.
    return {
        "hostname": str(data.get("hostname", "")),
        "location": str(data.get("location", "")),
    }


def _normalize_time(data: Dict[str, Any]) -> Dict[str, str]:
    return {
        "baseline": str(data.get("baseline", "")),
        "timezone": str(data.get("timezone", "")),
        "ntp_server": str(data.get("ntp_server", "")),
    }


class TestDiscoveryAndSysFunc(unittest.TestCase):
    def test_boot_serial(self) -> None:
        status, _r, _h, data = http_request("GET", "/!sys/boot_serial")
        self.assertEqual(status, 200)
        bs = data.decode("ascii").strip()
        self.assertRegex(bs, HEX8_RE)

        status_bad, _r, _h, _d = http_request("GET", "/!sys/boot_serial/extra")
        self.assertEqual(status_bad, 400)

    def test_discover_schema_and_methods(self) -> None:
        bs = get_boot_serial()
        status, headers, data = http_json("GET", "/!sys/discover")
        self.assertEqual(status, 200)
        self.assertIn("application/json", headers.get("content-type", ""))
        self.assertIsInstance(data, dict)
        self.assertEqual(data.get("boot_serial"), bs)

        identity = data.get("identity")
        self.assertIsInstance(identity, dict)
        self.assertRegex(identity.get("mac", ""), MAC_RE)
        self.assertTrue(identity.get("hostname"))
        self.assertIsInstance(identity.get("location"), str)

        firmware = data.get("firmware")
        self.assertIsInstance(firmware, dict)
        self.assertTrue(firmware.get("name"))
        self.assertTrue(firmware.get("version"))
        self.assertTrue(firmware.get("build_time"))

        status_post, _r, _h, _d = http_request("POST", "/!sys/discover")
        self.assertEqual(status_post, 405)

        status_q, _r, _h, _d = http_request("GET", "/!sys/discover?foo=1")
        self.assertEqual(status_q, 400)

    def test_sysfunc_malformed_and_unknown(self) -> None:
        status_root, _r, _h, _d = http_request("GET", "/!sys")
        self.assertEqual(status_root, 400)

        status_404, _r, _h, _d = http_request("GET", "/!sys/nonexistent")
        self.assertEqual(status_404, 404)


class TestFileServingAndHttp(unittest.TestCase):
    def test_root_and_etag_revalidation(self) -> None:
        status, _r, headers, data = http_request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("content-type", ""))
        self.assertIn("cache-control", headers)
        etag = headers.get("etag")
        self.assertTrue(etag)
        self.assertTrue(len(data) > 0)

        # Exact ETag match -> 304 Not Modified with empty body
        status_304, _r, _h, body_304 = http_request(
            "GET", "/", headers={"If-None-Match": etag}
        )
        self.assertEqual(status_304, 304)
        self.assertEqual(body_304, b"")

        # Mismatched ETag -> 200 OK
        status_200, _r, _h, body_200 = http_request(
            "GET", "/", headers={"If-None-Match": "000000:00000000"}
        )
        self.assertEqual(status_200, 200)
        self.assertEqual(body_200, data)

    def test_config_index_and_mime_types(self) -> None:
        status, _r, headers, data = http_request("GET", "/config/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("content-type", ""))
        self.assertTrue(data)

        status_css, _r, headers_css, _d = http_request(
            "GET", "/config/css/zw_base.css"
        )
        self.assertEqual(status_css, 200)
        self.assertIn("text/css", headers_css.get("content-type", ""))

        status_js, _r, headers_js, _d = http_request(
            "GET", "/config/js/zw_base.js"
        )
        self.assertEqual(status_js, 200)
        self.assertIn("text/javascript", headers_js.get("content-type", ""))

    def test_serve_as_gz_transparent_gzip(self) -> None:
        status, _r, headers, data = http_request(
            "GET", "/config/js/lodash-4.17.21.min.js"
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("content-encoding", "").lower(), "gzip")
        self.assertIn("text/javascript", headers.get("content-type", ""))
        decompressed = gzip.decompress(data)
        self.assertGreater(len(decompressed), len(data))

    def test_not_found(self) -> None:
        status, _r, _h, _d = http_request("GET", "/__does_not_exist__.html")
        self.assertEqual(status, 404)

    def test_keep_alive_connection_reuse(self) -> None:
        conn = http.client.HTTPConnection(CFG.host, CFG.port, timeout=CFG.timeout)
        try:
            for _ in range(3):
                status, _r, _h, data = http_request(
                    "GET",
                    "/!sys/boot_serial",
                    headers={"Connection": "keep-alive"},
                    conn=conn,
                )
                self.assertEqual(status, 200)
                self.assertRegex(data.decode("ascii").strip(), HEX8_RE)
        finally:
            conn.close()


class TestConfigAPI(unittest.TestCase):
    def test_config_errors_and_methods(self) -> None:
        status_missing, _r, _h, _d = http_request("GET", "/!sys/config")
        self.assertEqual(status_missing, 400)

        status_unknown, _r, _h, _d = http_request(
            "GET", "/!sys/config?section=nonexistent"
        )
        self.assertEqual(status_unknown, 404)

        status_post, _r, _h, _d = http_request(
            "POST", "/!sys/config?section=identity", body="{}"
        )
        self.assertEqual(status_post, 405)

        status_bad_json, _r, _h, _d = http_request(
            "PUT",
            "/!sys/config?section=identity",
            body="{invalid json",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status_bad_json, 400)

    def test_identity_validation_rejects_invalid_values(self) -> None:
        for bad_host in ("-bad", "12345", "bad host"):
            status, _h, _d = http_json(
                "PUT", "/!sys/config?section=identity", {"hostname": bad_host}
            )
            self.assertEqual(status, 400, f"Expected 400 for hostname {bad_host!r}")

        for bad_loc in ("bad\x07loc", "a" * 65):
            status, _h, _d = http_json(
                "PUT", "/!sys/config?section=identity", {"location": bad_loc}
            )
            self.assertEqual(status, 400, f"Expected 400 for location len={len(bad_loc)}")

    def test_identity_roundtrip_and_restore(self) -> None:
        status, _h, raw = http_json("GET", "/!sys/config?section=identity")
        self.assertEqual(status, 200)
        original = _normalize_identity(raw or {})

        def restore() -> None:
            r_status, _rh, _rd = http_json(
                "PUT", "/!sys/config?section=identity", original
            )
            self.assertEqual(r_status, 204)

        self.addCleanup(restore)

        test_hostname = "ZWTestHost1"
        test_location = "Regression Test Bench"
        put_status, _h, _d = http_json(
            "PUT",
            "/!sys/config?section=identity",
            {"hostname": test_hostname, "location": test_location},
        )
        self.assertEqual(put_status, 204)

        get_status, _h, updated = http_json("GET", "/!sys/config?section=identity")
        self.assertEqual(get_status, 200)
        self.assertEqual(updated.get("hostname"), test_hostname)
        self.assertEqual(updated.get("location"), test_location)

        disc_status, _h, disc = http_json("GET", "/!sys/discover")
        self.assertEqual(disc_status, 200)
        self.assertEqual(disc["identity"]["hostname"], test_hostname)
        self.assertEqual(disc["identity"]["location"], test_location)

    def test_time_roundtrip_and_restore(self) -> None:
        status, _h, raw = http_json("GET", "/!sys/config?section=time")
        self.assertEqual(status, 200)
        original = _normalize_time(raw or {})

        def restore() -> None:
            r_status, _rh, _rd = http_json(
                "PUT", "/!sys/config?section=time", original
            )
            self.assertEqual(r_status, 204)

        self.addCleanup(restore)

        test_tz = "UTC0"
        put_status, _h, _d = http_json(
            "PUT", "/!sys/config?section=time", {"timezone": test_tz}
        )
        self.assertEqual(put_status, 204)

        get_status, _h, updated = http_json("GET", "/!sys/config?section=time")
        self.assertEqual(get_status, 200)
        self.assertEqual(updated.get("timezone"), test_tz)


class TestProvisioningAPI(unittest.TestCase):
    def test_sta_state(self) -> None:
        status, _h, data = http_json("GET", "/!sys/prov/sta.state")
        self.assertEqual(status, 200)
        self.assertIsInstance(data, dict)
        self.assertIn("config", data)
        self.assertIn("connection", data)

        cfg = data["config"]
        self.assertIn("ssid", cfg)
        self.assertIn("password", cfg)

        conn = data["connection"]
        if conn:
            self.assertTrue(conn.get("ssid"))
            self.assertIsInstance(conn.get("channel"), int)

    def test_sta_config_validation_and_unknown_path(self) -> None:
        oversized = json.dumps({"ssid": "x" * 60, "password": "y" * 60})
        status_413, _r, _h, _d = http_request(
            "PUT",
            "/!sys/prov/sta.config",
            body=oversized,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status_413, 413)

        bs_before = get_boot_serial()
        status_400, _r, _h, _d = http_request(
            "PUT",
            "/!sys/prov/sta.config",
            body="{bad",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status_400, 400)
        # Guard against regression where receive_json() returned ESP_OK and triggered reboot.
        time.sleep(1.0)
        self.assertEqual(get_boot_serial(), bs_before)

        status_404, _r, _h, _d = http_request("GET", "/!sys/prov/unknown")
        self.assertEqual(status_404, 404)

    def test_sta_aplist_scan(self) -> None:
        if not CFG.include_wifi_scan:
            self.skipTest("Wi-Fi active scan disabled (pass --include-wifi-scan)")
        status, _h, data = http_json("GET", "/!sys/prov/sta.aplist")
        self.assertEqual(status, 200)
        self.assertIsInstance(data, list)
        self.assertGreater(len(data), 0)
        for entry in data:
            self.assertIn("ssid", entry)
            self.assertIsInstance(entry.get("channel"), int)
            self.assertIsInstance(entry.get("rssi"), int)
            self.assertIsInstance(entry.get("open"), bool)


class TestStorageAPI(unittest.TestCase):
    def test_storage_validation_and_capability(self) -> None:
        bs = get_boot_serial()

        status_no_bs, _r, _h, _d = http_request(
            "GET", "/!sys/storage?type=%3F"
        )
        self.assertEqual(status_no_bs, 400)

        status_bad_bs, _r, _h, _d = http_request(
            "GET", "/!sys/storage?bs=00000000&type=%3F"
        )
        self.assertEqual(status_bad_bs, 400)

        status_no_type, _r, _h, _d = http_request(
            "GET", f"/!sys/storage?bs={bs}"
        )
        self.assertEqual(status_no_type, 400)

        status_cap, _h, caps = http_json(
            "GET", f"/!sys/storage?bs={bs}&type=%3F"
        )
        self.assertEqual(status_cap, 200)
        self.assertEqual(caps, ["user", "system"])

        status_sys_get, _r, _h, _d = http_request(
            "GET", f"/!sys/storage?bs={bs}&type=system"
        )
        self.assertEqual(status_sys_get, 400)

        status_bogus, _r, _h, _d = http_request(
            "GET", f"/!sys/storage?bs={bs}&type=bogus"
        )
        self.assertEqual(status_bogus, 400)

        status_unaligned, _r, _h, _d = http_request(
            "PUT",
            f"/!sys/storage?bs={bs}&type=user",
            body=b"\x00" * 100,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(status_unaligned, 400)

    def test_storage_user_dump(self) -> None:
        if CFG.skip_storage_dump:
            self.skipTest("Storage dump skipped (--skip-storage-dump)")
        bs = get_boot_serial()
        status, _r, headers, data = http_request(
            "GET",
            f"/!sys/storage?bs={bs}&type=user",
            timeout=max(CFG.timeout, 30.0),
        )
        self.assertEqual(status, 200)
        self.assertIn(
            "application/octet-stream", headers.get("content-type", "")
        )
        self.assertRegex(
            headers.get("content-disposition", ""), STORAGE_DISPOSITION_RE
        )
        content_len = int(headers.get("content-length", "0"))
        self.assertEqual(content_len, 1024 * 1024)
        self.assertEqual(len(data), content_len)
        self.assertEqual(len(data) % 4096, 0)


class TestWebDAV(unittest.TestCase):
    def setUp(self) -> None:
        if CFG.skip_webdav:
            self.skipTest("WebDAV tests skipped (--skip-webdav)")
        status, _r, _h, _d = http_request("OPTIONS", "/.fs/")
        if status == 404:
            self.skipTest("WebDAV disabled on device (OPTIONS /.fs/ -> 404)")
        self.assertEqual(status, 204)
        dav_cleanup_root()
        self.addCleanup(dav_cleanup_root)

    def test_options_and_path_traversal(self) -> None:
        status, _r, headers, _d = http_request("OPTIONS", "/.fs/")
        self.assertEqual(status, 204)
        self.assertEqual(headers.get("dav"), "1")
        self.assertEqual(headers.get("accept-ranges"), "none")
        allow = headers.get("allow", "")
        for method in WEBDAV_METHODS:
            self.assertIn(method, allow, f"Allow header missing {method}: {allow!r}")

        # Unmounted root path returns ENOTCONN (500) on ESP-IDF VFS; confirm rejection.
        status_trav, _r, _h, _d = http_request("GET", "/.fs/../etc/passwd")
        self.assertIn(status_trav, (400, 404, 500))

        # Normalized traversal within a mounted LittleFS partition returns 404.
        status_norm, _r, _h, _d = http_request(
            "GET", "/.fs/storage/../storage/_zw_nonexistent"
        )
        self.assertEqual(status_norm, 404)

    def test_mkcol_put_head_get_propfind_copy_move_delete(self) -> None:
        root = WEBDAV_TEST_ROOT
        # MKCOL errors and creation
        st, _r, _h, _d = http_request("MKCOL", f"{root}/no_parent/child")
        self.assertEqual(st, 409)
        st, _r, _h, _d = http_request("MKCOL", root, body=b"unexpected")
        self.assertEqual(st, 415)
        st, _r, _h, _d = http_request("MKCOL", root)
        self.assertEqual(st, 201)
        st, _r, _h, _d = http_request("MKCOL", root)
        self.assertEqual(st, 409)

        # PUT create (201) and overwrite (204)
        file_a = f"{root}/alpha.txt"
        body1 = b"hello oss webdav\n"
        body2 = b"updated oss webdav payload 0123456789\n"
        st, _r, _h, _d = http_request("PUT", file_a, body=body1)
        self.assertEqual(st, 201)
        st, _r, _h, _d = http_request("PUT", file_a, body=body2)
        self.assertEqual(st, 204)

        # HEAD file
        st, _r, headers, data = http_request("HEAD", file_a)
        self.assertEqual(st, 200)
        self.assertEqual(data, b"")
        self.assertEqual(headers.get("content-length"), str(len(body2)))
        self.assertTrue(headers.get("etag"))
        self.assertTrue(headers.get("last-modified"))

        # GET file exact content
        st, _r, _h, data = http_request("GET", file_a)
        self.assertEqual(st, 200)
        self.assertEqual(data, body2)

        # GET dir redirect without slash, HTML listing with slash
        st, _r, headers, _d = http_request("GET", root)
        self.assertEqual(st, 302)
        self.assertEqual(headers.get("location"), f"{root}/")
        st, _r, headers, data = http_request("GET", f"{root}/")
        self.assertEqual(st, 200)
        self.assertIn("text/html", headers.get("content-type", ""))
        self.assertIn(b"alpha.txt", data)

        # PROPFIND Depth: 0, 1, infinity, missing
        st, _r, _h, _d = http_request("PROPFIND", root)
        self.assertEqual(st, 400)
        st, _r, _h, data_inf = http_request(
            "PROPFIND", root, headers={"Depth": "infinity"}
        )
        self.assertEqual(st, 403)
        self.assertIn(b"propfind-finite-depth", data_inf)

        st, _r, headers, xml0 = http_request(
            "PROPFIND", root, headers={"Depth": "0"}
        )
        self.assertEqual(st, 207)
        self.assertIn("application/xml", headers.get("content-type", ""))
        parsed0 = ET.fromstring(xml0)
        self.assertEqual(len(parsed0.findall("{DAV:}response")), 1)

        st, _r, _h, xml1 = http_request(
            "PROPFIND", root, headers={"Depth": "1"}
        )
        self.assertEqual(st, 207)
        parsed1 = ET.fromstring(xml1)
        self.assertGreaterEqual(len(parsed1.findall("{DAV:}response")), 2)

        # PROPPATCH disallowed
        st, _r, _h, _d = http_request("PROPPATCH", file_a)
        self.assertEqual(st, 403)

        # File COPY (201, Overwrite: F -> 412, Overwrite: T -> 204)
        file_b = f"{root}/beta.txt"
        st, _r, _h, _d = http_request(
            "COPY", file_a, headers={"Destination": dav_dest(file_b)}
        )
        self.assertEqual(st, 201)
        st, _r, _h, _d = http_request(
            "COPY",
            file_a,
            headers={"Destination": dav_dest(file_b), "Overwrite": "F"},
        )
        self.assertEqual(st, 412)
        st, _r, _h, _d = http_request(
            "COPY",
            file_a,
            headers={"Destination": dav_dest(file_b), "Overwrite": "T"},
        )
        self.assertEqual(st, 204)

        # File MOVE (201, source gone -> 404)
        file_c = f"{root}/gamma.txt"
        st, _r, _h, _d = http_request(
            "MOVE", file_b, headers={"Destination": dav_dest(file_c)}
        )
        self.assertEqual(st, 201)
        st, _r, _h, _d = http_request("GET", file_b)
        self.assertEqual(st, 404)
        st, _r, _h, data = http_request("GET", file_c)
        self.assertEqual(st, 200)
        self.assertEqual(data, body2)

        # Directory COPY: Depth 0 (201 new, 204 overwrite existing — guards 2bdbe36)
        dir_src = f"{root}/src_dir"
        dir_d0 = f"{root}/dst_d0"
        dir_rec = f"{root}/dst_rec"
        dir_mv = f"{root}/dst_mv"
        st, _r, _h, _d = http_request("MKCOL", dir_src)
        self.assertEqual(st, 201)
        st, _r, _h, _d = http_request("PUT", f"{dir_src}/nested.txt", body=b"nested")
        self.assertEqual(st, 201)

        st, _r, _h, _d = http_request(
            "COPY",
            dir_src,
            headers={"Destination": dav_dest(dir_d0), "Depth": "0"},
        )
        self.assertEqual(st, 201)
        st, _r, _h, _d = http_request(
            "COPY",
            dir_src,
            headers={
                "Destination": dav_dest(dir_d0),
                "Depth": "0",
                "Overwrite": "T",
            },
        )
        self.assertEqual(st, 204)
        # Depth 0 should not copy child file
        st, _r, _h, _d = http_request("GET", f"{dir_d0}/nested.txt")
        self.assertEqual(st, 404)

        # Self/descendant COPY -> 403
        st, _r, _h, _d = http_request(
            "COPY",
            dir_src,
            headers={"Destination": dav_dest(f"{dir_src}/sub")},
        )
        self.assertEqual(st, 403)

        # Recursive COPY
        st, _r, _h, _d = http_request(
            "COPY",
            dir_src,
            headers={"Destination": dav_dest(dir_rec), "Depth": "infinity"},
        )
        self.assertEqual(st, 201)
        st, _r, _h, data = http_request("GET", f"{dir_rec}/nested.txt")
        self.assertEqual(st, 200)
        self.assertEqual(data, b"nested")

        # Directory MOVE
        st, _r, _h, _d = http_request(
            "MOVE", dir_rec, headers={"Destination": dav_dest(dir_mv)}
        )
        self.assertEqual(st, 201)
        st, _r, _h, _d = http_request("GET", f"{dir_rec}/nested.txt")
        self.assertEqual(st, 404)
        st, _r, _h, data = http_request("GET", f"{dir_mv}/nested.txt")
        self.assertEqual(st, 200)
        self.assertEqual(data, b"nested")

        # DELETE file (204), dir Depth: 0 (400), dir recursive (204)
        st, _r, _h, _d = http_request("DELETE", file_c)
        self.assertEqual(st, 204)
        st, _r, _h, _d = http_request("DELETE", dir_mv, headers={"Depth": "0"})
        self.assertEqual(st, 400)
        st, _r, _h, _d = http_request("DELETE", dir_mv)
        self.assertEqual(st, 204)


class TestOTAAndReboot(unittest.TestCase):
    def test_ota_state_and_non_destructive_guards(self) -> None:
        status, _h, slots = http_json("GET", "/!sys/ota/state")
        self.assertEqual(status, 200)
        self.assertIsInstance(slots, list)
        self.assertEqual(len(slots), 2)

        running = slots[0]
        self.assertIn(running.get("index"), (0, 1))
        self.assertTrue(running.get("image_name"))
        self.assertTrue(running.get("image_ver"))
        self.assertTrue(running.get("build_time"))
        self.assertTrue(running.get("idf_ver"))

        next_slots = [s for s in slots if s.get("next") is True]
        self.assertEqual(len(next_slots), 1)
        already_next_idx = next_slots[0]["index"]

        # Toggle validation
        st, _r, _h, _d = http_request("GET", "/!sys/ota/toggle")
        self.assertEqual(st, 400)
        st, _r, _h, _d = http_request("GET", "/!sys/ota/toggle?index=9")
        self.assertEqual(st, 400)
        st, _r, _h, _d = http_request(
            "GET", f"/!sys/ota/toggle?index={already_next_idx}"
        )
        self.assertEqual(st, 409)

        # Tiny OTA payload rejected
        st, _r, _h, _d = http_request(
            "POST",
            "/!sys/ota/data",
            body=b"\x00" * 16,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(st, 400)

        # Reboot missing / wrong boot_serial rejected
        st, _r, _h, _d = http_request("GET", "/!sys/reboot")
        self.assertEqual(st, 400)
        st, _r, _h, _d = http_request("GET", "/!sys/reboot?bs=00000000")
        self.assertEqual(st, 400)

    def test_warm_reboot_persistence_and_rtc(self) -> None:
        if not CFG.reboot_enabled:
            self.skipTest("Reboot test disabled (pass --allow-reboot)")

        st, _h, raw_id = http_json("GET", "/!sys/config?section=identity")
        self.assertEqual(st, 200)
        orig_id = _normalize_identity(raw_id or {})

        def restore_identity() -> None:
            r_st, _rh, _rd = http_json(
                "PUT", "/!sys/config?section=identity", orig_id
            )
            self.assertEqual(r_st, 204)

        self.addCleanup(restore_identity)

        marker_loc = f"HIL-{int(time.time()) % 100000}"
        updated_id = dict(orig_id, location=marker_loc)
        st, _h, _d = http_json("PUT", "/!sys/config?section=identity", updated_id)
        self.assertEqual(st, 204)

        old_bs = get_boot_serial()
        mark_label = "hil-warm-reboot"
        if CFG.serial_port:
            serial_mark(mark_label)

        st, _r, _h, _d = http_request("GET", f"/!sys/reboot?bs={old_bs}")
        self.assertEqual(st, 204)

        disc = wait_for_device(timeout=40.0, old_boot_serial=old_bs)
        self.assertNotEqual(disc.get("boot_serial"), old_bs)
        self.assertEqual(disc["identity"]["location"], marker_loc)

        if CFG.serial_port:
            time.sleep(0.5)
            log_text = serial_tail_since(mark_label)
            assert_clean_serial_log(self, log_text)
            self.assertIn(
                "Integrity check passed",
                log_text,
                "Expected salted RTC memory integrity check to pass across warm reboot",
            )

    def test_web_ota_upload_and_slot_switch(self) -> None:
        if not CFG.ota_bin:
            self.skipTest("OTA upload test disabled (pass --ota-bin <firmware.bin>)")
        ota_path = Path(CFG.ota_bin)
        if not ota_path.is_file():
            self.fail(f"OTA firmware binary not found: {ota_path}")
        fw_bytes = ota_path.read_bytes()

        st, _h, slots_before = http_json("GET", "/!sys/ota/state")
        self.assertEqual(st, 200)
        old_running = slots_before[0]["index"]
        expected_new = slots_before[1]["index"]
        self.assertNotEqual(old_running, expected_new)

        st, _r, _h, _d = http_request(
            "POST",
            "/!sys/ota/data",
            body=fw_bytes,
            headers={"Content-Type": "application/octet-stream"},
            timeout=max(CFG.timeout, 90.0),
        )
        self.assertEqual(st, 204)

        st, _h, slots_after = http_json("GET", "/!sys/ota/state")
        self.assertEqual(st, 200)
        next_slots = [s for s in slots_after if s.get("next") is True]
        self.assertEqual(len(next_slots), 1)
        self.assertEqual(next_slots[0]["index"], expected_new)

        old_bs = get_boot_serial()
        mark_label = "hil-ota-reboot"
        if CFG.serial_port:
            serial_mark(mark_label)

        st, _r, _h, _d = http_request("GET", f"/!sys/reboot?bs={old_bs}")
        self.assertEqual(st, 204)

        wait_for_device(timeout=45.0, old_boot_serial=old_bs)

        st, _h, slots_booted = http_json("GET", "/!sys/ota/state")
        self.assertEqual(st, 200)
        self.assertEqual(slots_booted[0]["index"], expected_new)

        if CFG.serial_port:
            time.sleep(0.5)
            log_text = serial_tail_since(mark_label)
            assert_clean_serial_log(self, log_text)


def parse_args(argv: List[str]) -> Tuple[Config, List[str]]:
    default_mon = str(
        Path.home()
        / ".gemini"
        / "config"
        / "plugins"
        / "serial-monitor"
        / "tools"
        / "serial_monitor.py"
    )
    parser = argparse.ArgumentParser(
        description="ESPZWApplianceT2 HTTP & HIL regression feature checks."
    )
    parser.add_argument("--host", required=True, help="Device IP or hostname")
    parser.add_argument("--port", type=int, default=80, help="HTTP port (default: 80)")
    parser.add_argument(
        "--timeout", type=float, default=10.0, help="HTTP timeout in seconds (default: 10)"
    )
    parser.add_argument(
        "--serial-port",
        default=None,
        help="Optional RFC2217/serial port URL for boot log health assertions",
    )
    parser.add_argument(
        "--serial-monitor-py",
        default=default_mon,
        help="Path to serial_monitor.py helper",
    )
    parser.add_argument(
        "--allow-reboot",
        action="store_true",
        help="Enable /!sys/reboot, config persistence, and RTC integrity checks",
    )
    parser.add_argument(
        "--include-wifi-scan",
        action="store_true",
        help="Enable blocking active Wi-Fi scan check (GET /!sys/prov/sta.aplist)",
    )
    parser.add_argument(
        "--ota-bin",
        default=None,
        help="Path to firmware.bin to exercise full Web-OTA upload + slot switch (implies reboot)",
    )
    parser.add_argument(
        "--skip-webdav", action="store_true", help="Skip WebDAV CRUD tests"
    )
    parser.add_argument(
        "--skip-storage-dump",
        action="store_true",
        help="Skip 1 MiB /!sys/storage?type=user download test",
    )
    args, unittest_args = parser.parse_known_args(argv)
    cfg = Config(
        host=args.host,
        port=args.port,
        timeout=args.timeout,
        serial_port=args.serial_port,
        serial_monitor_py=args.serial_monitor_py,
        allow_reboot=args.allow_reboot,
        include_wifi_scan=args.include_wifi_scan,
        ota_bin=args.ota_bin,
        skip_webdav=args.skip_webdav,
        skip_storage_dump=args.skip_storage_dump,
    )
    return cfg, unittest_args


def main(argv: Optional[List[str]] = None) -> None:
    global CFG
    CFG, unittest_args = parse_args(sys.argv[1:] if argv is None else argv)
    unittest.main(argv=[sys.argv[0], *unittest_args])


if __name__ == "__main__":
    main()

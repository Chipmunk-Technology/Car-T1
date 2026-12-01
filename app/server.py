"""HTTP cockpit for the WLtoys 6405C."""

from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from app.autopilot import decide, heading_drift, straight_hold
from app.protocol import (
    CAR_IP,
    CONTROL_PORT,
    GEAR_SPEEDS,
    RTSP_PATH,
    build_drive_packet,
    build_light_packet,
    geared_throttle,
    limited_throttle,
    pulse_throttle,
)
from app.stream import JpegStream, find_ffmpeg
from app.voice import (
    answer as voice_answer,
    ask_cursor,
    cursor_models,
    listen as voice_listen,
    save_cursor_key,
    speak_later,
    stop_listen,
)

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
CAPTURES = ROOT.parent / "captures"
HOST = "127.0.0.1"
PORT = 8765


def route_source(ip: str) -> str | None:
    """Return the local address the OS would use to reach the car. UDP connect does not transmit."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect((ip, CONTROL_PORT))
        return sock.getsockname()[0]
    except OSError:
        return None
    finally:
        sock.close()


def same_lan(local: str | None, remote: str) -> bool:
    if not local or not remote:
        return False
    return local.rsplit(".", 1)[0] == remote.rsplit(".", 1)[0]


def _netsh(args: list[str], timeout: float = 8) -> str:
    creation = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        completed = subprocess.run(
            ["netsh", *args],
            capture_output=True,
            timeout=timeout,
            creationflags=creation,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return (completed.stdout or b"").decode("utf-8", "replace")


def _current_ssid() -> str:
    for line in _netsh(["wlan", "show", "interfaces"]).splitlines():
        text = line.strip()
        if text.startswith("SSID") and not text.startswith("BSSID") and ":" in text:
            return text.split(":", 1)[1].strip()
    return ""


def _force_scan() -> None:
    """Ask Windows for a new scan. A disconnected radio otherwise reuses a stale list."""
    try:
        import ctypes
        from ctypes import wintypes

        wlan = ctypes.WinDLL("wlanapi")
        handle = wintypes.HANDLE()
        negotiated = wintypes.DWORD()
        if wlan.WlanOpenHandle(2, None, ctypes.byref(negotiated), ctypes.byref(handle)) != 0:
            return

        class Guid(ctypes.Structure):
            _fields_ = [
                ("d1", wintypes.DWORD),
                ("d2", wintypes.WORD),
                ("d3", wintypes.WORD),
                ("d4", ctypes.c_ubyte * 8),
            ]

        class Iface(ctypes.Structure):
            _fields_ = [("guid", Guid), ("desc", wintypes.WCHAR * 256), ("state", wintypes.DWORD)]

        class IfaceList(ctypes.Structure):
            _fields_ = [("count", wintypes.DWORD), ("index", wintypes.DWORD), ("ifaces", Iface * 8)]

        listing = ctypes.POINTER(IfaceList)()
        if wlan.WlanEnumInterfaces(handle, None, ctypes.byref(listing)) == 0 and listing:
            count = min(int(listing.contents.count), 8)
            for index in range(count):
                wlan.WlanScan(handle, ctypes.byref(listing.contents.ifaces[index].guid), None, None, None)
        wlan.WlanCloseHandle(handle, None)
    except Exception:
        return


CAR_BSSID = "02:00:11:22:84:88"


def _car_networks() -> list[tuple[str, int]]:
    """Read the cached network list. Do not use mode=bssid; that scan makes Windows leave the car."""
    found: dict[str, int] = {}
    for line in _netsh(["wlan", "show", "networks"], timeout=6).splitlines():
        stripped = line.strip()
        if stripped.startswith("SSID") and ":" in stripped:
            name = stripped.split(":", 1)[1].strip()
            if _is_car_ssid(name):
                found[name] = 1
    return sorted(found.items())


def _profile_names() -> list[str]:
    names: list[str] = []
    for line in _netsh(["wlan", "show", "profiles"]).splitlines():
        if ":" not in line:
            continue
        label, value = line.split(":", 1)
        if "Profile" in label or "配置文件" in label:
            name = value.strip()
            if name and name not in {"<None>", "无"}:
                names.append(name)
    return names


def _set_roaming(level: int) -> str | None:
    """Set Intel roaming aggressiveness. Returns the previous registry value."""
    creation = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    script = (
        "$p = Get-NetAdapterAdvancedProperty -Name WLAN "
        "-RegistryKeyword RoamAggressiveness -ErrorAction SilentlyContinue; "
        "if (-not $p) { exit 0 }; "
        "Write-Output $p.RegistryValue; "
        f"Set-NetAdapterAdvancedProperty -Name WLAN -RegistryKeyword RoamAggressiveness "
        f"-RegistryValue {level} -ErrorAction SilentlyContinue"
    )
    try:
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True,
            timeout=8,
            creationflags=creation,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = (completed.stdout or b"").decode("utf-8", "replace").strip()
    return text or None


def _remembered_ssid() -> str:
    path = CAPTURES / "car-ssid.txt"
    try:
        saved = path.read_text(encoding="utf-8").strip()
    except OSError:
        saved = ""
    return saved if _is_car_ssid(saved) else "WL_FPV_CAR_99278472"


def _remember_ssid(ssid: str) -> None:
    CAPTURES.mkdir(parents=True, exist_ok=True)
    (CAPTURES / "car-ssid.txt").write_text(ssid, encoding="utf-8")


def _install_car_profile(ssid: str, secured: bool) -> None:
    safe_name = ssid.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    if secured:
        security = f"""<authEncryption>
      <authentication>WPA2PSK</authentication>
      <encryption>AES</encryption>
      <useOneX>false</useOneX>
    </authEncryption>
    <sharedKey>
      <keyType>passPhrase</keyType>
      <protected>false</protected>
      <keyMaterial>{ssid[-8:]}</keyMaterial>
    </sharedKey>"""
    else:
        security = """<authEncryption>
      <authentication>open</authentication>
      <encryption>none</encryption>
      <useOneX>false</useOneX>
    </authEncryption>"""
    profile = f"""<?xml version="1.0"?>
<WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">
  <name>{safe_name}</name>
  <SSIDConfig>
    <SSID><name>{safe_name}</name></SSID>
    <nonBroadcast>true</nonBroadcast>
  </SSIDConfig>
  <connectionType>ESS</connectionType>
  <connectionMode>auto</connectionMode>
  <MSM><security>
    {security}
  </security></MSM>
</WLANProfile>
"""
    CAPTURES.mkdir(parents=True, exist_ok=True)
    path = CAPTURES / "car-wifi.xml"
    path.write_text(profile, encoding="utf-8")
    _netsh(["wlan", "add", "profile", f"filename={path}", "user=all"])


def _is_car_ssid(name: str) -> bool:
    folded = name.upper().replace(" ", "").replace("_", "")
    return folded.startswith("WLFPV")


def _join_wifi(ssid: str, password: str | None = None) -> bool:
    if password and _is_car_ssid(ssid):
        _install_car_profile(ssid, secured=True)
    elif password:
        return False
    result = _netsh(["wlan", "connect", f"name={ssid}", "interface=WLAN"])
    folded = result.lower()
    return "completed successfully" in folded or "请求已成功" in result or result == "" or "success" in folded


def probe_rtsp(ip: str, timeout: float = 0.8) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect((ip, 554))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def _bluetooth_car(address: str, name: str, rssi: int) -> dict | None:
    """A nearby Bluetooth car. M5-PC is not a car."""
    folded = name.strip().lower()
    if not folded or folded in {"m5-pc"}:
        return None
    if not any(word in folded for word in ("car", "rc", "wltoy", "fpv", "buggy", "truck")):
        return None
    return {
        "id": "bt-" + address.lower(),
        "name": name.strip(),
        "link": "bluetooth",
        "detail": f"Bluetooth · {rssi} dBm",
        "drivable": True,
        "address": address,
    }


def _frame_checksum(body: bytes) -> int:
    value = 0xE9
    for byte in body[:0x12]:
        value ^= byte
    return value & 0xFF


def _pairing_packet(machine: bytes = b"\x00\x00\x00") -> bytes:
    """19-byte duima advert the car's phone app broadcasts before the light stops flashing."""
    body = bytearray(19)
    body[0] = 4
    body[1] = 6
    body[5:8] = bytes(machine[:3]).ljust(3, b"\x00")
    body[18] = _frame_checksum(body)
    return bytes(body)


def _stick_command(steer: float, throttle: float, gear: int, stopped: bool, seq: int = 1) -> bytes:
    """10-byte stick block shared by GATT writes and broadcast frames."""
    direction = 0
    extra = 0
    speed = 0
    if not stopped:
        power = max(-1.0, min(1.0, float(throttle)))
        turn = max(-1.0, min(1.0, float(steer)))
        if power > 0.06:
            direction |= 0x01
            extra |= 0x01
        elif power < -0.06:
            direction |= 0x02
        if turn < -0.12:
            direction |= 0x04
        elif turn > 0.12:
            direction |= 0x08
        if direction:
            # Stick mode sends a 0..100 magnitude both ways; the direction lives in byte 0.
            # The app's +0x80 reverse codes belong to its cruise mode, which this never sends.
            codes = (0x28, 0x37, 0x46, 0x55, 0x64)
            step = {1: 1, 2: 3, 3: 4}.get(int(gear) if int(gear) in {1, 2, 3} else 1, 1)
            if abs(power) > 0.5:
                step = 4
            speed = codes[step]
    if seq < 1 or seq > 250:
        seq = 1
    return bytes((direction, speed, extra, 0x64, 0, 0, seq, 0, 0, 0))


def _carbroad_packet(car_id: bytes, stick: bytes, machine: bytes = b"\x00\x00\x00") -> bytes:
    """19-byte motion advert the app keeps on the air after the car answers pairing."""
    frame = bytearray(19)
    frame[0] = 4
    frame[1] = 7
    frame[2:5] = bytes(car_id[:3]).ljust(3, b"\x00")
    frame[5:8] = bytes(machine[:3]).ljust(3, b"\x00")
    frame[8:18] = bytes(stick[:10]).ljust(10, b"\x00")
    frame[18] = _frame_checksum(frame)
    return bytes(frame)


def _auth_packet() -> bytes:
    """Six zeros the app writes to FFF4 on the GATT path."""
    return bytes(6)


def _bluetooth_drive(steer: float, throttle: float, gear: int, lights: bool, stopped: bool, seq: int = 1) -> bytes:
    """10-byte stick command written to FFF2 over GATT."""
    return _stick_command(steer, throttle, gear, stopped, seq)


def _ble_buffer(payload: bytes):
    from winsdk.windows.storage.streams import DataWriter

    writer = DataWriter()
    writer.write_bytes(bytearray(payload))
    return writer.detach_buffer()


def _reply_record(company: int, data: bytes) -> bytes:
    """Raw scan record the app checks. Windows strips the length and type bytes, so put them back."""
    return bytes(((len(data) + 3) & 0xFF, 0xFF)) + int(company).to_bytes(2, "little") + bytes(data)


def _reply_payload(args) -> bytes | None:
    for item in args.advertisement.manufacturer_data:
        record = _reply_record(item.company_id, bytes(item.data))
        if len(record) >= 12 and record[0] == 0x16:
            return record
    return None


def _valid_pair_reply(payload: bytes) -> bool:
    return (
        len(payload) >= 12
        and payload[0] == 0x16
        and payload[4] == 4
        and payload[5] == 0x0A
        and payload[9] == 0
        and payload[10] == 0
        and payload[11] == 0
    )


async def _start_vendor_adverts(machine: bytes = b"\x00\x00\x00"):
    """Keep the pairing frame on the air beside a connectable advert.

    This radio rejects every explicit flag value. A connectable GATT advert is
    the packet Windows itself flags. The 19-byte pairing frame rides a second
    advert because the connectable one only has room for 18 of those bytes.
    """
    import uuid

    from winsdk.windows.devices.bluetooth.advertisement import (
        BluetoothLEAdvertisementPublisher,
        BluetoothLEManufacturerData,
    )
    from winsdk.windows.devices.bluetooth.genericattributeprofile import (
        GattServiceProvider,
        GattServiceProviderAdvertisingParameters,
    )

    packet = _pairing_packet(machine)
    provider_result = await GattServiceProvider.create_async(uuid.UUID("0000fff0-0000-1000-8000-00805f9b34fb"))
    provider = None if provider_result is None else provider_result.service_provider
    if provider is not None:
        parameters = GattServiceProviderAdvertisingParameters()
        parameters.is_connectable = True
        parameters.is_discoverable = True
        # 18 bytes is the largest payload this connectable advert will actually send.
        parameters.service_data = _ble_buffer(packet[:18])
        try:
            provider.start_advertising(parameters)
        except Exception:
            provider = None
    publisher = BluetoothLEAdvertisementPublisher()
    try:
        publisher.use_extended_advertisement = False
    except Exception:
        pass
    publisher.advertisement.manufacturer_data.append(BluetoothLEManufacturerData(0, _ble_buffer(packet)))
    started = asyncio.Event()

    def on_status(_sender, args) -> None:
        if int(args.status) in {2, 4, 5}:
            started.set()

    publisher.add_status_changed(on_status)
    try:
        publisher.start()
        await asyncio.wait_for(started.wait(), 1.0)
    except Exception:
        try:
            publisher.stop()
        except Exception:
            pass
        publisher = None
    if publisher is not None and int(publisher.status) == 5:
        try:
            publisher.stop()
        except Exception:
            pass
        publisher = None
    return provider, publisher


async def _stop_vendor_adverts(provider, publisher) -> None:
    if publisher is not None:
        try:
            publisher.stop()
        except Exception:
            pass
    if provider is not None:
        try:
            provider.stop_advertising()
        except Exception:
            pass


async def _publish_ble(payload: bytes, seconds: float) -> bool:
    """Broadcast one manufacturer record the way the phone app does (company id 0)."""
    from winsdk.windows.devices.bluetooth.advertisement import (
        BluetoothLEAdvertisementPublisher,
        BluetoothLEManufacturerData,
    )

    publisher = BluetoothLEAdvertisementPublisher()
    try:
        publisher.preferred_transmit_power_level_in_d_bm = 20
    except Exception:
        pass
    publisher.advertisement.manufacturer_data.append(BluetoothLEManufacturerData(0, _ble_buffer(payload)))
    started = asyncio.Event()

    def on_status(_sender, args) -> None:
        if int(args.status) in {2, 4, 5}:
            started.set()

    publisher.add_status_changed(on_status)
    publisher.start()
    try:
        await asyncio.wait_for(started.wait(), 1.0)
    except asyncio.TimeoutError:
        try:
            publisher.stop()
        except Exception:
            pass
        return False
    if int(publisher.status) == 5:
        try:
            publisher.stop()
        except Exception:
            pass
        return False
    await asyncio.sleep(seconds)
    try:
        publisher.stop()
    except Exception:
        pass
    return True


async def _pair_by_advertisement(address: int, seconds: float = 5.0) -> bytes | None:
    """Phone AdvConnect: advertise duima while scanning for the car's 0x16 reply.

    This radio can publish and scan together; alternating never catches the reply.
    """
    from winsdk.windows.devices.bluetooth.advertisement import (
        BluetoothLEAdvertisementPublisher,
        BluetoothLEAdvertisementWatcher,
        BluetoothLEManufacturerData,
        BluetoothLEScanningMode,
    )

    packet = _pairing_packet()
    publisher = BluetoothLEAdvertisementPublisher()
    try:
        publisher.preferred_transmit_power_level_in_d_bm = 20
    except Exception:
        pass
    publisher.advertisement.manufacturer_data.append(BluetoothLEManufacturerData(0, _ble_buffer(packet)))
    started = asyncio.Event()

    def on_status(_sender, args) -> None:
        if int(args.status) in {2, 4, 5}:
            started.set()

    publisher.add_status_changed(on_status)
    publisher.start()
    try:
        await asyncio.wait_for(started.wait(), 1.0)
    except asyncio.TimeoutError:
        try:
            publisher.stop()
        except Exception:
            pass
        return None
    if int(publisher.status) == 5:
        try:
            publisher.stop()
        except Exception:
            pass
        return None

    hits: list[bytes] = []
    watcher = BluetoothLEAdvertisementWatcher()
    watcher.scanning_mode = BluetoothLEScanningMode.ACTIVE

    def on_rx(_sender, args, sink=hits) -> None:
        # Phone AdvConnect does not filter by the car's GAP address; it accepts any
        # advert that matches calDataIsTrue (type 0x16 / duima 0x0A / our machine id).
        payload = _reply_payload(args)
        if payload is not None and _valid_pair_reply(payload):
            sink.append(payload)

    token = watcher.add_received(on_rx)
    watcher.start()
    deadline = time.monotonic() + max(1.0, float(seconds))
    while time.monotonic() < deadline and not hits:
        await asyncio.sleep(0.2)
    watcher.stop()
    watcher.remove_received(token)
    try:
        publisher.stop()
    except Exception:
        pass
    if hits:
        # App copies three bytes starting at bleuseNumber() == 6.
        return hits[0][6:9]
    return None


async def _settle_link_interval(device, previous=None):
    """Request 20–40 ms and wait until Windows reports a live interval in range."""
    if previous is not None:
        try:
            previous.close()
        except Exception:
            pass
    preset = _car_link_preset()
    if preset is None:
        return 0, None
    request = device.request_preferred_connection_parameters(preset)
    interval = 0
    stable = 0
    for _ in range(20):
        params = device.get_connection_parameters()
        current = 0 if params is None else int(params.connection_interval)
        if 16 <= current <= 32:
            stable = stable + 1 if current == interval else 1
            interval = current
            if stable >= 2:
                return interval, request
        else:
            stable = 0
            interval = current
        await asyncio.sleep(0.25)
    return interval, request


async def _broadcast_pairing(seconds: float = 6.0) -> bool:
    """Fallback continuous pairing advert when the alternating handshake is skipped."""
    return await _publish_ble(_pairing_packet(), seconds)


def _car_link_preset():
    """Return the one connection preset Windows will actually apply, retuned to 20–40 ms.

    A fresh parameter object is ignored and the default stays at 15 ms. The power
    preset is applied, but it is stored as 180 ms, which this car also rejects.
    Each access builds a new object, so the caller must request this same instance
    and keep the request open.
    """
    import ctypes

    try:
        from winsdk.windows.devices.bluetooth import BluetoothLEPreferredConnectionParameters
    except ImportError:
        return None

    preset = BluetoothLEPreferredConnectionParameters.power_optimized
    native = (ctypes.c_uint64 * 8).from_address(id(preset))[3]
    timeout = ctypes.c_uint32.from_address(native + 0x48)
    minimum = ctypes.c_uint16.from_address(native + 0x4C)
    maximum = ctypes.c_uint16.from_address(native + 0x4E)
    if (timeout.value, minimum.value, maximum.value) != (600, 72, 144):
        return None
    timeout.value = 300
    minimum.value = 16
    maximum.value = 32
    seen = (
        int(preset.link_timeout),
        int(preset.min_connection_interval),
        int(preset.max_connection_interval),
    )
    if seen != (300, 16, 32):
        return None
    return preset


class Cockpit:
    def __init__(self) -> None:
        self.ip = CAR_IP
        self.transport = "tcp"
        self._selected_id = "wltoys-6405c"
        self._selected_name = "WLtoys 6405C"
        self._cars_cache: dict | None = None
        self._cars_at = 0.0
        self._bt_cars: list[dict] = []
        self._bt_seen: dict[str, tuple[dict, float]] = {}
        self._bt_scan_lock = threading.Lock()
        self._bt_device = None
        self._bt_session = None
        self._bt_link_request = None
        self._bt_command = _bluetooth_drive(0, 0, 1, False, True, 1)
        self._bt_seq = 1
        self._bt_stop = False
        self._manual_until = 0.0
        self._pxn_gas = 0.0
        self._bt_ready = threading.Event()
        self._bt_error = ""
        self._bt_thread: threading.Thread | None = None
        self.gear = 1
        self.drive_mode = "N"
        self.unit = "km/h"
        self._speed_residual = 0.0
        self.estop = False
        self.lights_on = False
        self.steer = 0.0
        self.throttle = 0.0
        self.deadzone = 0.06
        self.linked = False
        self._link_kind = ""
        self.on_car = False
        self.car_off = False
        self.local_ip: str | None = None
        self.reason = "Press Connect car. This computer will join the car Wi-Fi."
        self._home_wifi = ""
        self._car_ssid = ""
        self._stay_on_car = False
        self._wifi_misses = 0
        self._watch_until = 0.0
        self._watching = False
        self._rejoin_after = 0.0
        self._radio_held = False
        self._auto_profiles: list[str] = []
        self._roam_previous: str | None = None
        self._connect_lock = threading.Lock()
        self.packets = 0
        self.last_input = 0.0
        self.recording = False
        self.record_path: str | None = None
        self._record: subprocess.Popen | None = None
        self._record_run = False
        self._record_pause = False
        self._record_elapsed = 0.0
        self._record_mark = 0.0
        self.autopilot = False
        self.auto_note = ""
        self.smart = False
        self._smart_bias = 0.0
        self._smart_trim = 0.0
        self._smart_heading = 0.0
        self._smart_ref: list[int] | None = None
        self._smart_centered = 0
        self.smart_note = ""
        self._picture_after = 0.0
        self._pxn = False
        self._pxn_buttons = 0
        self._pxn_clicks = 0
        self._pxn_lt = 0
        self._pxn_left = 0
        self._pxn_right = 0
        self._pxn_up = 0
        self._pxn_down = 0
        self._pxn_lb = 0
        self._pxn_rb = 0
        self._pxn_start = 0
        self._pxn_button = ""
        self._pxn_button_seq = 0
        self._temperature: str | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.stream = JpegStream()
        self.ffmpeg = find_ffmpeg()
        self._udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        threading.Thread(target=self._send_loop, daemon=True).start()
        threading.Thread(target=self._link_watch_loop, daemon=True).start()
        threading.Thread(target=self._autopilot_loop, daemon=True).start()
        threading.Thread(target=self._smart_loop, daemon=True).start()
        threading.Thread(target=self._pxn_loop, daemon=True).start()
        threading.Thread(target=self._weather_loop, daemon=True).start()
        threading.Thread(target=self._bluetooth_watch_loop, daemon=True).start()

    def close(self) -> None:
        self._stop.set()
        self.stream.stop()
        self._stop_record()
        self._udp.close()

    def _weather_loop(self) -> None:
        """Keep the outdoor temperature. The car itself does not report one."""
        import re
        import urllib.request

        while not self._stop.is_set():
            got = False
            try:
                request = urllib.request.Request(
                    "https://wttr.in/?format=%t&m",
                    headers={"User-Agent": "car-cockpit"},
                )
                with urllib.request.urlopen(request, timeout=5) as response:
                    raw = response.read().decode("utf-8", "replace")
                match = re.search(r"-?\d+", raw)
                if match:
                    with self._lock:
                        self._temperature = f"{match.group(0)}°"
                    got = True
            except Exception:
                got = False
            self._stop.wait(600 if got else 60)

    def rtsp_url(self) -> str:
        return f"rtsp://{self.ip}{RTSP_PATH}"

    def status(self) -> dict:
        with self._lock:
            selected_bt = self._selected_id.startswith("bt-")
            matches = (selected_bt and self._link_kind == "bluetooth") or (
                not selected_bt and self._link_kind == "wifi"
            )
            shown_linked = bool(self.linked and matches)
            video = "idle" if selected_bt or not shown_linked else self._video_state_locked()
            reason = self.reason
            if selected_bt and not shown_linked:
                if not reason or reason.startswith("Press Connect car"):
                    reason = f"Press Connect car. The page will drive {self._selected_name} over Bluetooth."
            elif not selected_bt and not shown_linked and not self.car_off:
                if not reason or reason.startswith("Press Connect car"):
                    reason = "Press Connect car. This computer will join the car Wi-Fi."
            elif video == "live" and shown_linked and not selected_bt:
                reason = "Camera is on."
            return {
                "model": self._selected_name,
                "carId": self._selected_id,
                "hasCamera": not selected_bt,
                "carIp": self.ip,
                "localIp": self.local_ip,
                "linked": shown_linked,
                "onCarNetwork": False if selected_bt else self.on_car,
                "carOff": False if selected_bt else self.car_off,
                "video": video,
                "videoDetail": self.stream.error_text,
                "gear": self.gear,
                "driveMode": self.drive_mode,
                "gearSpeed": GEAR_SPEEDS[self.gear],
                "unit": self.unit,
                "estop": self.estop,
                "lights": self.lights_on,
                "steer": self.steer,
                "throttle": self.throttle,
                "packets": self.packets,
                "frames": self.stream.seq,
                "udpPackets": self.stream.udp_packets,
                "videoPackets": self.stream.video_packets,
                "fedFrames": self.stream._fed,
                "recording": self.recording,
                "paused": self._record_pause,
                "recordFile": self.record_path,
                "recordSeconds": round(self._record_elapsed, 1),
                "rtsp": self.rtsp_url(),
                "reason": reason,
                "ffmpeg": bool(self.ffmpeg),
                "transport": self.transport,
                "autopilot": self.autopilot,
                "smart": self.smart,
                "smartNote": self.smart_note,
                "autoNote": self.auto_note,
                "pxn": self._pxn,
                "pxnClicks": self._pxn_clicks,
                "pxnLt": self._pxn_lt,
                "pxnLeft": self._pxn_left,
                "pxnRight": self._pxn_right,
                "pxnUp": self._pxn_up,
                "pxnDown": self._pxn_down,
                "pxnLb": self._pxn_lb,
                "pxnRb": self._pxn_rb,
                "pxnStart": self._pxn_start,
                "pxnButton": self._pxn_button,
                "pxnButtonSeq": self._pxn_button_seq,
                "pxnHorn": bool(self._pxn_buttons & 0x2000),
                "temperature": self._temperature,
                "capturesPath": str(CAPTURES),
            }

    def _video_state_locked(self) -> str:
        # A switched-off car must not keep the page on "Camera on".
        # A single Wi-Fi poll miss must not hide a picture that is still arriving.
        if self.car_off or not self.linked:
            return "idle"
        if self.stream.picture_fresh():
            return "live"
        if not self.stream.started:
            return "idle"
        if not self.stream.running:
            return "error"
        return "starting"

    def connect(self, ip: str, transport: str, car_id: str = "") -> dict:
        if car_id:
            self._remember_selection(car_id)
        if self._selected_id.startswith("bt-"):
            return self._connect_bluetooth()
        if not self._connect_lock.acquire(blocking=False):
            return self.status()
        try:
            return self._connect_locked(ip, transport)
        finally:
            self._connect_lock.release()

    def _remember_selection(self, car_id: str) -> None:
        chosen = next((car for car in self._known_cars() if car["id"] == car_id), None)
        if chosen is None and car_id.startswith("bt-") and len(car_id) > 3:
            chosen = {"id": car_id, "name": "RCCar"}
        if chosen is None:
            return
        with self._lock:
            self._selected_id = chosen["id"]
            self._selected_name = chosen["name"]

    def _known_cars(self) -> list[dict]:
        cars = list(self.detected_cars()["cars"])
        known = {car["id"] for car in cars}
        for car in self._bt_cars:
            if car["id"] not in known:
                cars.append(car)
        return cars

    def _connect_bluetooth(self) -> dict:
        name = self._selected_name or "Bluetooth car"
        try:
            int(self._selected_id[3:], 16)
        except ValueError:
            with self._lock:
                self.linked = False
                self.reason = f"{name} has no Bluetooth address. Scan again."
            return self.status()
        self._bt_stop = True
        thread = self._bt_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2)
        self._bt_stop = False
        self._bt_error = ""
        self._bt_command = _bluetooth_drive(0, 0, 1, False, True)
        self._bt_ready.clear()
        with self._lock:
            self.linked = False
            self.reason = f"Looking for {name}..."
        held = self._bt_scan_lock.acquire(timeout=4)
        self._bt_thread = threading.Thread(target=self._bluetooth_loop, daemon=True)
        self._bt_thread.start()
        try:
            self._bt_ready.wait(40)
        finally:
            if held:
                self._bt_scan_lock.release()
        return self.status()

    def _bluetooth_loop(self) -> None:
        import asyncio

        try:
            asyncio.run(self._bluetooth_session())
        except Exception as exc:
            with self._lock:
                self.linked = False
                self._bt_error = str(exc)
                self.reason = f"Could not reach {self._selected_name} over Bluetooth: {exc}"
        finally:
            self._bt_ready.set()

    async def _bluetooth_broadcast_session(self, name: str, car_id: bytes) -> None:
        """Drive by advertising carbroad frames after the car answers the pairing advert."""
        with self._lock:
            self.linked = True
            self._link_kind = "bluetooth"
            self.on_car = False
            self.car_off = False
            self._stay_on_car = False
            self.throttle = 1.0
            self.steer = 0.0
            self.estop = False
            self.drive_mode = "D"
            self.last_input = time.monotonic()
            self.reason = f"{name} answered pairing. Moving it forward for a moment."
        self._bt_ready.set()
        for index in range(10):
            stick = _stick_command(0, 1, 3, False, (index % 250) + 1)
            packet = _carbroad_packet(car_id, stick)
            self._bt_command = stick
            await _publish_ble(packet, 0.12)
            if self._bt_stop or self._stop.is_set():
                break
        for index in range(4):
            stick = _stick_command(0, 0, 1, True, (index % 250) + 1)
            packet = _carbroad_packet(car_id, stick)
            self._bt_command = stick
            await _publish_ble(packet, 0.12)
        with self._lock:
            self.throttle = 0.0
            self.steer = 0.0
            self.estop = False
            self.drive_mode = "D"
            self.reason = f"{name} is paired over Bluetooth advert. Hold W or the right trigger to drive."
            self.last_input = time.monotonic()
        while not self._bt_stop and not self._stop.is_set() and self._selected_id.startswith("bt-"):
            stick = bytes(self._bt_command[:10]).ljust(10, b"\x00")
            packet = _carbroad_packet(car_id, stick)
            ok = await _publish_ble(packet, 0.08)
            if not ok:
                with self._lock:
                    self.linked = False
                    self.reason = f"{name} stopped accepting the Bluetooth drive signal."
                return
            await asyncio.sleep(0.02)
        await _publish_ble(_carbroad_packet(car_id, _stick_command(0, 0, 1, True)), 0.2)
        with self._lock:
            if self._link_kind == "bluetooth" and not self._selected_id.startswith("bt-"):
                self.linked = False
                self._link_kind = ""

    async def _bluetooth_session(self) -> None:
        """Connect to RCCar over GATT, hold the 20-40 ms link it asks for, and stream stick frames.

        The car acknowledges every write at any link interval and gives no sign of whether it
        obeyed, so there is nothing to verify here beyond the unlock write succeeding.
        """
        from winsdk.windows.devices.bluetooth import BluetoothCacheMode, BluetoothLEDevice
        from winsdk.windows.devices.bluetooth.genericattributeprofile import GattSession, GattWriteOption
        from winsdk.windows.devices.bluetooth.advertisement import (
            BluetoothLEAdvertisementWatcher,
            BluetoothLEScanningMode,
        )
        from winsdk.windows.storage.streams import DataWriter

        name = self._selected_name or "Bluetooth car"
        address = int(self._selected_id[3:], 16)
        last_heard = [0.0]

        def on_received(_sender, args) -> None:
            if args.bluetooth_address == address:
                last_heard[0] = time.monotonic()

        watcher = BluetoothLEAdvertisementWatcher()
        watcher.scanning_mode = BluetoothLEScanningMode.ACTIVE
        token = watcher.add_received(on_received)
        watcher.start()

        def stopping() -> bool:
            return self._bt_stop or self._stop.is_set() or not self._selected_id.startswith("bt-")

        def say(text: str, linked: bool = False) -> None:
            with self._lock:
                self.linked = linked
                self.reason = text

        async def put(char, payload: bytes) -> int:
            writer = DataWriter()
            writer.write_bytes(bytearray(payload))
            # FFF2 and FFF4 advertise Write (with response), property 0x08.
            return int(await char.write_value_async(writer.detach_buffer(), GattWriteOption.WRITE_WITH_RESPONSE))

        def release(device, session) -> None:
            # A leaked session keeps the Windows link up, and a linked car stays silent.
            for closer in (session, device):
                if closer is None:
                    continue
                try:
                    if closer is session:
                        session.maintain_connection = False
                    closer.close()
                except Exception:
                    pass
            request = self._bt_link_request
            self._bt_link_request = None
            if request is not None:
                try:
                    request.close()
                except Exception:
                    pass
            self._bt_session = None
            self._bt_device = None

        async def open_link():
            """Connect, settle the link interval, and unlock."""
            device = await BluetoothLEDevice.from_bluetooth_address_async(address)
            if device is None:
                return None, None, None, False
            session = await GattSession.from_device_id_async(device.bluetooth_device_id)
            self._bt_session = session
            self._bt_device = device
            if session is not None and session.can_maintain_connection:
                session.maintain_connection = True
            began = time.monotonic()

            async def find(service, short: str):
                found = await service.get_characteristics_for_uuid_async(
                    uuid.UUID(f"0000{short}-0000-1000-8000-00805f9b34fb"), BluetoothCacheMode.UNCACHED
                )
                chars = list(found.characteristics or []) if int(found.status) == 0 else []
                return chars[0] if chars else None

            control = cipher = None
            for _ in range(25):
                if stopping():
                    break
                # Ask only for FFF0 and its two write characteristics, uncached. For several
                # seconds after power-on the car answers discovery with nothing, so keep asking.
                services = await device.get_gatt_services_for_uuid_async(
                    uuid.UUID("0000fff0-0000-1000-8000-00805f9b34fb"), BluetoothCacheMode.UNCACHED
                )
                for service in list(services.services or []) if int(services.status) == 0 else []:
                    cipher = await find(service, "fff4")
                    control = await find(service, "fff2")
                if control is not None and cipher is not None:
                    break
                await asyncio.sleep(0.35)
            if control is None or cipher is None:
                print(f"bluetooth: {name} had no drive control after {time.monotonic() - began:.1f} s", flush=True)
                return device, session, None, False
            # Windows opens the link at 15 ms. The car asks for 20-40 ms, and the only time its
            # wheels were seen to move was on a link held in that range.
            interval, self._bt_link_request = await _settle_link_interval(device)
            try:
                authed = await put(cipher, _auth_packet()) == 0
            except Exception:
                authed = False
            print(
                f"bluetooth: {name} unlock {'ok' if authed else 'failed'} on a {interval * 1.25:g} ms link, "
                f"{time.monotonic() - began:.1f} s after it appeared",
                flush=True,
            )
            return device, session, control, authed

        device = session = control = None
        try:
            while not stopping():
                waited = time.monotonic()
                say(f"Looking for {name}. Switch it on.")
                while not stopping() and time.monotonic() - last_heard[0] > 1.0:
                    if time.monotonic() - waited > 8 and not self._bt_ready.is_set():
                        say(f"{name} is not advertising. Switch it on and this page will connect by itself.")
                        self._bt_ready.set()
                    await asyncio.sleep(0.05)
                if stopping():
                    break
                say(f"Connecting to {name}.")
                device, session, control, authed = await open_link()
                if authed:
                    break
                problem = "did not accept the unlock write" if control is not None else "gave no drive control"
                release(device, session)
                device = session = control = None
                say(f"{name} connected, but {problem}. Switch it off and on, then press Connect car.")
                self._bt_ready.set()
                return
            if control is None or stopping():
                return
            with self._lock:
                self.linked = True
                self._link_kind = "bluetooth"
                self.on_car = False
                self.car_off = False
                self._stay_on_car = False
                self.throttle = 0.0
                self.steer = 0.0
                self.estop = False
                self.drive_mode = "D"
                self.last_input = time.monotonic()
                self.reason = f"{name} is connected. Hold W or the right trigger to drive."
            self._bt_ready.set()
            misses = 0
            while not stopping():
                if int(device.connection_status) != 1:
                    misses += 1
                    if misses >= 8:
                        say(f"{name} stopped answering over Bluetooth.")
                        break
                    await asyncio.sleep(0.2)
                    continue
                try:
                    status = await put(control, bytes(self._bt_command))
                except Exception:
                    status = 1
                if status != 0:
                    misses += 1
                    if misses >= 15:
                        say(f"{name} stopped answering over Bluetooth.")
                        break
                else:
                    misses = 0
                await asyncio.sleep(0.12)
            try:
                await put(control, _bluetooth_drive(0, 0, 1, False, True))
            except Exception:
                pass
            with self._lock:
                if self._link_kind == "bluetooth" and not self._selected_id.startswith("bt-"):
                    self.linked = False
                    self._link_kind = ""
        finally:
            watcher.stop()
            watcher.remove_received(token)
            release(device, session)

    def _connect_locked(self, ip: str, transport: str) -> dict:
        ip = ip.strip() or CAR_IP
        if transport not in {"tcp", "udp"}:
            transport = "tcp"
        joined, join_message = self._ensure_car_wifi()
        if not joined:
            with self._lock:
                self.linked = False
                self.on_car = False
                self.reason = join_message
            return self.status()
        local = route_source(ip)
        on_car = same_lan(local, ip)
        with self._lock:
            self.ip = ip
            self.transport = transport
            self.local_ip = local
            self.on_car = on_car
            self.linked = on_car
            self._link_kind = "wifi" if on_car else ""
            if on_car:
                self.car_off = False
            if not on_car:
                self.reason = join_message or (
                    "Joined the car Wi-Fi, but the camera did not answer yet. "
                    "Wait for the green light, then press Connect car again."
                )
            elif not self.ffmpeg:
                self.reason = "Control link is up. Video needs ffmpeg, which was not found."
            else:
                self.reason = "Opening the camera."
        if on_car and self.ffmpeg:
            self.stream.start_fpv(self.ffmpeg, ip)
        else:
            self.stream.stop()
        self._burst_neutral()
        if on_car:
            self._burst_light()
        return self.status()

    def _note_car(self, ssid: str) -> None:
        self._car_ssid = ssid
        self._stay_on_car = True
        self._wifi_misses = 0
        _remember_ssid(ssid)
        self._hold_radio(ssid)

    def _hold_radio(self, ssid: str) -> None:
        """Stay on the car. Office networks are stronger, and a scan makes Windows roam to them."""
        if self._radio_held:
            return
        self._radio_held = True
        self._roam_previous = _set_roaming(0)
        held: list[str] = []
        for name in _profile_names():
            if _is_car_ssid(name):
                _netsh(["wlan", "set", "profileparameter", f"name={name}", "connectionmode=auto"])
                continue
            detail = _netsh(["wlan", "show", "profile", f"name={name}"])
            folded = detail.lower()
            if "automatically" in folded or "自动" in detail:
                _netsh(["wlan", "set", "profileparameter", f"name={name}", "connectionmode=manual"])
                held.append(name)
        self._auto_profiles = held

    def _release_radio(self) -> None:
        if not self._radio_held:
            return
        for name in self._auto_profiles:
            _netsh(["wlan", "set", "profileparameter", f"name={name}", "connectionmode=auto"])
        self._auto_profiles = []
        previous = self._roam_previous
        self._roam_previous = None
        self._radio_held = False
        if previous and previous.strip("{}") not in {"", "0"}:
            digits = "".join(ch for ch in previous if ch.isdigit())
            if digits:
                _set_roaming(int(digits))

    def _wait_for_car(self, ssid: str, seconds: float) -> bool:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            current = _current_ssid()
            if _is_car_ssid(current) and same_lan(route_source(CAR_IP), CAR_IP):
                return True
            if current == ssid:
                time.sleep(0.4)
                continue
            time.sleep(0.5)
        current = _current_ssid()
        return _is_car_ssid(current) and same_lan(route_source(CAR_IP), CAR_IP)

    def _ensure_car_wifi(self) -> tuple[bool, str]:
        current = _current_ssid()
        if _is_car_ssid(current) and same_lan(route_source(CAR_IP), CAR_IP):
            self._note_car(current)
            return True, current
        if current and not _is_car_ssid(current):
            self._home_wifi = current
        # The roof camera can take a few seconds to broadcast after the green light starts.
        ssid = ""
        deadline = time.monotonic() + 6
        while True:
            _force_scan()
            networks = _car_networks()
            if networks:
                ssid = networks[0][0]
                break
            if time.monotonic() >= deadline:
                break
            time.sleep(1)
        visible = bool(ssid)
        if not ssid:
            self._arm_watch()
            return False, "Fail to connect the car due to the car is not switched on"
        # This car associates as an open network. A password profile will not join it.
        _install_car_profile(ssid, secured=False)
        _join_wifi(ssid)
        if self._wait_for_car(ssid, 8):
            self._note_car(_current_ssid() or ssid)
            self._watching = False
            return True, _current_ssid() or ssid
        if visible:
            _install_car_profile(ssid, secured=True)
            _join_wifi(ssid)
            if self._wait_for_car(ssid, 6):
                self._note_car(_current_ssid() or ssid)
                self._watching = False
                return True, _current_ssid() or ssid
            _install_car_profile(ssid, secured=False)
        self._arm_watch()
        return False, f"Fail to connect the car. This computer could not switch to {ssid}."

    def _arm_watch(self) -> None:
        self._watching = True
        if getattr(self, "_watch_thread", None) and self._watch_thread.is_alive():
            return
        self._watch_thread = threading.Thread(target=self._watch_car, daemon=True)
        self._watch_thread.start()

    def _watch_car(self) -> None:
        while self._watching and not self._stop.is_set():
            if _is_car_ssid(_current_ssid()):
                if self.linked and self.on_car:
                    if self.stream.started and not self.stream.running:
                        self._schedule_relink("The picture stopped. Starting the camera again.")
                    else:
                        self._watching = False
                        return
                time.sleep(1)
                continue
            _force_scan()
            if _car_networks():
                self.connect(CAR_IP, "tcp")
                if self.linked and _is_car_ssid(_current_ssid()):
                    self._watching = False
                    return
            elif not self.linked and self._watching:
                pass
            time.sleep(8)

    def _car_still_on(self) -> bool:
        """True when this computer is still joined to the car's own Wi-Fi."""
        return _is_car_ssid(_current_ssid())

    def _mark_car_off(self) -> None:
        """The car network is gone. Stop the session and return the page to its start."""
        self._wifi_misses = 0
        self._watching = False
        self._stay_on_car = False
        self.stream.stop()
        self._stop_record()
        with self._lock:
            self.linked = False
            self.on_car = False
            self.local_ip = None
            self.car_off = True
            self.steer = 0.0
            self.throttle = 0.0
            self.gear = 1
            self._speed_residual = 0.0
            self.estop = False
            self.lights_on = False
            self.autopilot = False
            self._smart_bias = 0.0
            self._smart_trim = 0.0
            self._smart_heading = 0.0
            self._smart_ref = None
            self._smart_centered = 0
            self.smart_note = ""
            self.auto_note = ""
            self.reason = "The car is switched off."
        self._release_radio()

    def _schedule_relink(self, reason: str) -> None:
        now = time.monotonic()
        if now < self._rejoin_after:
            return
        self._rejoin_after = now + 8
        with self._lock:
            self.reason = reason
        threading.Thread(target=self._relink, daemon=True).start()

    def _restart_picture(self, ip: str) -> None:
        if not self.ffmpeg:
            return
        now = time.monotonic()
        if now < self._picture_after:
            return
        self._picture_after = now + 3
        self.stream.start_fpv(self.ffmpeg, ip)
        with self._lock:
            self.reason = "Opening the camera."

    def _relink(self) -> None:
        if not self._connect_lock.acquire(blocking=False):
            return
        try:
            ssid = self._car_ssid or _remembered_ssid()
            if not _is_car_ssid(_current_ssid()):
                _join_wifi(ssid)
                if not self._wait_for_car(ssid, 10):
                    _force_scan()
                    if not _car_networks():
                        self._mark_car_off()
                        return
                    with self._lock:
                        self.linked = False
                        self.on_car = False
                        self.reason = (
                            "The car Wi-Fi dropped. Switch the car on, wait for the flashing green light, "
                            "and this page will join it again."
                        )
                    self._arm_watch()
                    return
            local = route_source(CAR_IP)
            name = _current_ssid() or ssid
            with self._lock:
                self.linked = True
                self._link_kind = "wifi"
                self.on_car = True
                self.local_ip = local
                self._note_car(name)
                self.reason = "Back on the car Wi-Fi. Starting the camera."
            if not (self.stream.started and self.stream.running):
                self._restart_picture(CAR_IP)
        finally:
            self._connect_lock.release()

    def _picture_fallback(self, ip: str) -> None:
        """If the RTSP picture stays blank, use the camera's direct UDP stream."""
        time.sleep(4)
        with self._lock:
            if not self.linked or self.ip != ip or self.stream.seq > 0:
                return
        self.stream.start(self.ffmpeg, self.rtsp_url(), "udp")
        time.sleep(4)
        with self._lock:
            if not self.linked or self.ip != ip or self.stream.seq > 0:
                return
            self.reason = "Trying the camera's direct picture link."
        self.stream.start_fpv(self.ffmpeg, ip)

    def disconnect(self) -> dict:
        self._bt_stop = True
        self._burst_neutral()
        self.stream.stop()
        self._stop_record()
        with self._lock:
            self.linked = False
            self.on_car = False
            self.reason = "Disconnected. The last command was neutral."
            self._stay_on_car = False
            self._car_ssid = ""
            self._watching = False
            self._watch_until = 0
        self._release_radio()
        home = self._home_wifi
        if home and not _is_car_ssid(_current_ssid()):
            return self.status()
        if home:
            _join_wifi(home)
        return self.status()

    def drive(self, steer: float, throttle: float, gear: int, estop: bool, mode: str = "", source: str = "") -> dict:
        gear = gear if gear in GEAR_SPEEDS else 1
        steer = max(-1.0, min(1.0, float(steer)))
        throttle = max(-1.0, min(1.0, float(throttle)))
        chosen = str(mode).upper()
        if chosen not in {"P", "R", "N", "D"}:
            chosen = self.drive_mode
        if estop:
            chosen = "P"
        with self._lock:
            keyboard = source == "keys" or (abs(throttle) > 0.06 and not self._pxn)
            if keyboard and chosen in {"N", "P"} and throttle > 0.06:
                chosen = "D"
                estop = False
            elif keyboard and chosen in {"N", "P"} and throttle < -0.06:
                chosen = "R"
                estop = False
            elif self._pxn and self._pxn_gas > 0.06 and chosen in {"N", "P"}:
                chosen = "D"
                estop = False
            self.drive_mode = chosen
            if keyboard:
                self._manual_until = time.monotonic() + 0.4
                self.gear = gear
                self.estop = chosen == "P"
                self.steer = 0.0 if chosen == "P" else steer
                self.throttle = 0.0 if chosen in {"P", "N"} else throttle
                self.last_input = time.monotonic()
            elif self._pxn:
                self.gear = gear
                if time.monotonic() < self._manual_until:
                    pass
                elif chosen == "P" and self._pxn_gas <= 0.06:
                    self.estop = True
                    self.throttle = 0.0
                else:
                    self.estop = False
            else:
                if estop:
                    self.autopilot = False
                    self.auto_note = "Autopilot off. Car parked."
                if self.autopilot and not estop:
                    self.last_input = time.monotonic()
                    self.estop = False
                else:
                    self.gear = gear
                    self.estop = chosen == "P"
                    self.steer = steer
                    self.throttle = 0.0 if chosen in {"P", "N"} else throttle
                    self.last_input = time.monotonic()
        return self.status()

    def _pxn_loop(self) -> None:
        """Read the PXN wheel on this computer. The page follows that reading."""
        import ctypes
        from ctypes import wintypes

        xinput = None
        try:
            xinput = ctypes.WinDLL("xinput1_4")
        except OSError:
            xinput = None
        winmm = ctypes.WinDLL("winmm")

        class Pad(ctypes.Structure):
            _fields_ = [
                ("buttons", wintypes.WORD),
                ("left", ctypes.c_ubyte),
                ("right", ctypes.c_ubyte),
                ("lx", ctypes.c_short),
                ("ly", ctypes.c_short),
                ("rx", ctypes.c_short),
                ("ry", ctypes.c_short),
            ]

        class State(ctypes.Structure):
            _fields_ = [("packet", wintypes.DWORD), ("pad", Pad)]

        class Joy(ctypes.Structure):
            _fields_ = [
                ("size", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("x", wintypes.DWORD),
                ("y", wintypes.DWORD),
                ("z", wintypes.DWORD),
                ("r", wintypes.DWORD),
                ("u", wintypes.DWORD),
                ("v", wintypes.DWORD),
                ("buttons", wintypes.DWORD),
                ("button_count", wintypes.DWORD),
                ("pov", wintypes.DWORD),
                ("reserved1", wintypes.DWORD),
                ("reserved2", wintypes.DWORD),
            ]

        class Caps(ctypes.Structure):
            _fields_ = [
                ("mid", wintypes.WORD),
                ("pid", wintypes.WORD),
                ("name", ctypes.c_wchar * 32),
                ("xmin", wintypes.UINT),
                ("xmax", wintypes.UINT),
                ("ymin", wintypes.UINT),
                ("ymax", wintypes.UINT),
                ("zmin", wintypes.UINT),
                ("zmax", wintypes.UINT),
                ("buttons", wintypes.UINT),
                ("period_min", wintypes.UINT),
                ("period_max", wintypes.UINT),
                ("rmin", wintypes.UINT),
                ("rmax", wintypes.UINT),
                ("umin", wintypes.UINT),
                ("umax", wintypes.UINT),
                ("vmin", wintypes.UINT),
                ("vmax", wintypes.UINT),
                ("caps", wintypes.UINT),
                ("max_axes", wintypes.UINT),
                ("num_axes", wintypes.UINT),
                ("max_buttons", wintypes.UINT),
                ("reg_key", ctypes.c_wchar * 32),
                ("oem", ctypes.c_wchar * 260),
            ]

        def wheel_slot(index: int) -> bool:
            caps = Caps()
            if winmm.joyGetDevCapsW(index, ctypes.byref(caps), ctypes.sizeof(caps)) != 0:
                return False
            name = f"{caps.name} {caps.reg_key} {caps.oem}".lower()
            if any(word in name for word in ("pxn", "xbox", "0079", "controller", "wheel", "v9", "v10", "游戏杆", "joystick")):
                return True
            # The PXN in PC mode shows up under the generic Windows joystick driver.
            return caps.num_axes >= 1 and (caps.xmax - caps.xmin) >= 1000

        # The direction pad and shoulder buttons move the on-screen panels.
        shift_mask = 0
        rest: dict[str, int] | None = None
        rest_samples = 0
        rt_down = False
        rt_at = 0.0
        lt_down = False
        lt_at = 0.0

        def axis_press(value: int, origin: int) -> float:
            return max(0.0, min(1.0, abs(value - origin) / 52000.0))

        wheel_index = -1
        wheel_scan = 0.0

        def current_wheel() -> int:
            nonlocal wheel_index, wheel_scan
            now = time.monotonic()
            if wheel_index >= 0 and now - wheel_scan < 1.0:
                return wheel_index
            wheel_scan = now
            wheel_index = -1
            count = max(1, int(winmm.joyGetNumDevs()))
            for slot in range(min(count, 16)):
                if wheel_slot(slot):
                    wheel_index = slot
                    break
            return wheel_index

        while not self._stop.is_set():
            xi_steer = 0.0
            di_steer = 0.0
            gas_amount = 0.0
            brake_amount = 0.0
            buttons = 0
            found = False
            rt_click = False
            lt_click = False
            rt_press = False
            lt_press = False
            xinput_found = False
            if xinput is not None:
                for index in range(4):
                    state = State()
                    if xinput.XInputGetState(index, ctypes.byref(state)) == 0:
                        found = True
                        xinput_found = True
                        xi_steer = state.pad.lx / 32767.0
                        rt = state.pad.right / 255.0
                        now = time.monotonic()
                        was_down = rt_down
                        held = (now - rt_at) if was_down else 0.0
                        down = rt > 0.18
                        rt_press = down and not was_down
                        if down and not was_down:
                            rt_at = now
                            held = 0.0
                        rt_click = was_down and not down and held <= 0.35
                        rt_down = down
                        gas = rt if down and (now - rt_at) >= 0.2 else 0.0
                        lt = state.pad.left / 255.0
                        was_lt = lt_down
                        lt_held = (now - lt_at) if was_lt else 0.0
                        lt_is_down = lt > 0.18
                        lt_press = lt_is_down and not was_lt
                        if lt_is_down and not was_lt:
                            lt_at = now
                            lt_held = 0.0
                        lt_click = was_lt and not lt_is_down and lt_held <= 0.35
                        lt_down = lt_is_down
                        brake = lt if lt_is_down and (now - lt_at) >= 0.2 else 0.0
                        gas_amount = gas
                        brake_amount = brake
                        buttons = state.pad.buttons
                        break
            # The wheel angle is often on the DirectInput X axis, even when an
            # Xbox slot is present and its left stick stays centered.
            slot = current_wheel()
            if slot >= 0:
                joy = Joy()
                joy.size = ctypes.sizeof(Joy)
                joy.flags = 0xFF
                if winmm.joyGetPosEx(slot, ctypes.byref(joy)) == 0:
                    found = True
                    di_steer = (joy.x - 32767) / 32767.0
                    if rest is None or rest_samples < 8:
                        rest = {"y": joy.y, "z": joy.z, "r": joy.r, "u": joy.u, "v": joy.v}
                        rest_samples += 1
                    else:
                        gas_amount = max(gas_amount, axis_press(joy.z, rest["z"]), axis_press(joy.u, rest["u"]))
                        brake_amount = max(brake_amount, axis_press(joy.r, rest["r"]), axis_press(joy.v, rest["v"]))
                    # DirectInput button bits are not Xbox buttons. Mixing them
                    # latches L1 and the direction pad so later presses never count.
                    if not xinput_found and not buttons:
                        buttons = joy.buttons
            raw_steer = xi_steer if abs(xi_steer) >= abs(di_steer) else di_steer
            steer = 0.0 if abs(raw_steer) < 0.08 else max(-1.0, min(1.0, raw_steer))
            if not found:
                rest = None
                rest_samples = 0
                rt_down = False
                lt_down = False
                with self._lock:
                    self._pxn = False
                    self._pxn_buttons = 0
                self._stop.wait(0.2)
                continue
            edges = buttons & ~self._pxn_buttons
            self._pxn_buttons = buttons
            names = {
                0x0001: "D-pad Up",
                0x0002: "D-pad Down",
                0x0004: "D-pad Left",
                0x0008: "D-pad Right",
                0x0010: "Start",
                0x0020: "Back",
                0x0040: "Left stick click",
                0x0080: "Right stick click",
                0x0100: "LB / L1",
                0x0200: "RB / R1",
                0x1000: "A",
                0x2000: "B",
                0x4000: "X",
                0x8000: "Y",
            }
            pressed = [name for bit, name in names.items() if edges & bit]
            if lt_press:
                pressed.append("LT / L2")
            if rt_press:
                pressed.append("RT / R2")
            with self._lock:
                self._pxn = True
                self._pxn_gas = gas_amount
                manual = time.monotonic() < self._manual_until
                if not manual:
                    self.steer = steer
                    mode = self.drive_mode
                    if gas_amount > 0.06 and mode in {"P", "N"}:
                        mode = "D"
                        self.drive_mode = "D"
                    if mode == "P":
                        self.estop = True
                        self.throttle = 0.0
                    else:
                        self.estop = False
                        self.throttle = geared_throttle(mode, gas_amount, brake_amount)
                if rt_click:
                    self._pxn_clicks += 1
                if lt_click:
                    self._pxn_lt += 1
                if edges & 0x0001:
                    self._pxn_up += 1
                if edges & 0x0002:
                    self._pxn_down += 1
                if edges & 0x0004:
                    self._pxn_left += 1
                if edges & 0x0008:
                    self._pxn_right += 1
                if edges & 0x0100:
                    self._pxn_lb += 1
                if edges & 0x0200:
                    self._pxn_rb += 1
                if edges & 0x0010:
                    self._pxn_start += 1
                if pressed:
                    self._pxn_button = " + ".join(pressed)
                    self._pxn_button_seq += 1
                if edges & shift_mask:
                    self.gear = {1: 2, 2: 3, 3: 1}.get(self.gear, 1)
                self.last_input = time.monotonic()
            self._stop.wait(0.02)

    def set_autopilot(self, on: bool) -> dict:
        if not on:
            with self._lock:
                self.autopilot = False
                self.steer = 0.0
                self.throttle = 0.0
                self.auto_note = "Autopilot off."
            return self.status()
        self.connect(self.ip, self.transport)
        with self._lock:
            if not self.linked:
                self.autopilot = False
                self.auto_note = "Join the car Wi-Fi first. Autopilot needs the live camera."
            else:
                self.autopilot = True
                self.estop = False
                self.gear = 1
                self.auto_note = "Autopilot on. Turning the camera on."
        return self.status()

    def snapshot(self) -> tuple[bytes | None, str | None]:
        frame, _seq = self.stream.latest()
        if not frame:
            return None, None
        CAPTURES.mkdir(parents=True, exist_ok=True)
        name = time.strftime("snapshot-%Y%m%d-%H%M%S.jpg")
        path = CAPTURES / name
        path.write_bytes(frame)
        return frame, name

    def delete_snapshot(self, name: str) -> dict:
        safe = Path(str(name)).name
        if not safe.startswith("snapshot-") or not safe.lower().endswith(".jpg"):
            return {"ok": False}
        path = CAPTURES / safe
        if path.is_file():
            path.unlink()
        return {"ok": True, "file": safe}

    def toggle_record(self) -> dict:
        with self._lock:
            recording = self.recording
            linked = self.linked
            ffmpeg = self.ffmpeg
            ip = self.ip
            transport = self.transport
        if recording:
            self._stop_record()
        elif linked and ffmpeg:
            self._start_record(ip, transport)
        return self.status()

    def scan_wifi(self) -> dict:
        creation = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            completed = subprocess.run(
                ["netsh", "wlan", "show", "networks"],
                capture_output=True,
                timeout=6,
                creationflags=creation,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {"matches": [], "networks": 0, "error": "The Wi-Fi search took too long. Try again."}
        except OSError as exc:
            return {"matches": [], "networks": 0, "error": str(exc)}
        matches: list[str] = []
        seen = 0
        text = (completed.stdout or b"").decode("utf-8", "replace")
        for raw in text.splitlines():
            line = raw.strip()
            if not line.startswith("SSID ") or ":" not in line:
                continue
            name = line.split(":", 1)[1].strip()
            if not name:
                continue
            seen += 1
            folded = name.upper().replace(" ", "").replace("_", "")
            if "WLFPV" in folded or folded.startswith("WL") or "FPV" in folded:
                matches.append(name)
        return {"matches": matches, "networks": seen}

    def _start_record(self, ip: str, transport: str) -> None:
        CAPTURES.mkdir(parents=True, exist_ok=True)
        name = time.strftime("fpv-%Y%m%d-%H%M%S.mp4")
        path = CAPTURES / name
        cmd = [
            self.ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "mjpeg",
            "-framerate",
            "10",
            "-probesize",
            "32768",
            "-i",
            "pipe:0",
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-tune",
            "zerolatency",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            "-f",
            "mp4",
            str(path),
        ]
        creation = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creation,
        )
        with self._lock:
            self._record = proc
            self.recording = True
            self.record_path = name
            self._record_run = True
            self._record_pause = False
            self._record_elapsed = 0.0
            self._record_mark = time.monotonic()
        threading.Thread(target=self._feed_record, args=(proc,), daemon=True).start()

    def record_action(self, action: str) -> dict:
        if action in {"start", "toggle"} and not self.recording:
            if not (self.stream.started and self.stream.running and self.stream.seq > 0):
                with self._lock:
                    self.reason = "The camera must be on before recording."
                return self.status()
            self.toggle_record()
        elif action == "pause" and self.recording:
            self._record_pause = True
        elif action == "resume" and self.recording:
            self._record_mark = time.monotonic()
            self._record_pause = False
        elif action == "stop":
            self._stop_record()
        elif action == "toggle" and self.recording:
            self._stop_record()
        return self.status()

    def playable_clip(self, name: str) -> dict:
        """Browser players cannot decode the older MPEG-1 clips. Hand them an MP4."""
        safe = Path(str(name)).name
        if not safe.startswith("fpv-"):
            return {"ok": False, "error": "Unknown clip."}
        src = CAPTURES / safe
        if not src.is_file():
            return {"ok": False, "error": "Clip not found."}
        if safe.lower().endswith(".mp4"):
            return {"ok": True, "file": safe}
        dest = src.with_suffix(".mp4")
        if not dest.is_file() or dest.stat().st_mtime < src.stat().st_mtime or dest.stat().st_size == 0:
            cmd = [
                self.ffmpeg,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(src),
                "-an",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                str(dest),
            ]
            creation = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            completed = subprocess.run(cmd, capture_output=True, timeout=90, check=False, creationflags=creation)
            if completed.returncode != 0 or not dest.is_file() or dest.stat().st_size == 0:
                return {"ok": False, "error": "Could not prepare the video for playback."}
        return {"ok": True, "file": dest.name}

    def _feed_record(self, proc: subprocess.Popen) -> None:
        last = -1
        last_write = 0.0
        while self._record_run and proc.poll() is None:
            if self._record_pause:
                self._record_mark = time.monotonic()
                time.sleep(0.05)
                continue
            now = time.monotonic()
            self._record_elapsed += now - self._record_mark
            self._record_mark = now
            if self._record_elapsed >= 30:
                self._stop_record()
                return
            # 10 fps matches the recorder. Copy the frame so a slow encode
            # cannot stall the live camera.
            frame, seq = self.stream.latest()
            if seq < last:
                last = -1
            if frame and proc.stdin and (seq != last or self._record_elapsed - last_write >= 0.1):
                try:
                    proc.stdin.write(bytes(frame))
                    proc.stdin.flush()
                except OSError:
                    return
                last = seq
                last_write = self._record_elapsed
            time.sleep(0.05)
        if self._record is proc:
            self._stop_record()

    def _stop_record(self) -> None:
        with self._lock:
            proc = self._record
            self._record = None
            self.recording = False
            self._record_run = False
            self._record_pause = False
        if proc is None or proc.poll() is not None:
            return
        if proc.stdin:
            try:
                proc.stdin.close()
            except OSError:
                pass
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.terminate()

    def set_lights(self, on: bool) -> dict:
        with self._lock:
            self.lights_on = bool(on)
        sent = self._burst_light()
        status = self.status()
        status["sent"] = sent
        return status

    def _burst_light(self) -> int:
        if not self.linked:
            return 0
        packet = build_light_packet(self.lights_on)
        sent = 0
        for _ in range(12):
            try:
                self._udp.sendto(packet, (self.ip, CONTROL_PORT))
            except OSError:
                break
            sent += 1
            time.sleep(0.02)
        return sent

    def _burst_neutral(self) -> None:
        if self._selected_id.startswith("bt-"):
            self._bt_command = _bluetooth_drive(0, 0, 1, False, True)
            return
        packet = build_drive_packet(0, 0, estop=True)
        with self._lock:
            linked = self.linked
            ip = self.ip
        if not linked:
            return
        for _ in range(8):
            try:
                self._udp.sendto(packet, (ip, CONTROL_PORT))
            except OSError:
                return
            time.sleep(0.02)

    def _link_watch_loop(self) -> None:
        """Watch the car Wi-Fi away from the drive loop. netsh must not stall steering."""
        while not self._stop.is_set():
            with self._lock:
                stay = self._stay_on_car
                car_ssid = self._car_ssid
                linked = self.linked
                started = self.stream.started
                running = self.stream.running
                ip = self.ip
            if stay and car_ssid:
                if self._car_still_on():
                    self._wifi_misses = 0
                    with self._lock:
                        if self.linked:
                            self.on_car = True
                    if linked and started and not running:
                        self._restart_picture(ip)
                else:
                    # Pictures still arriving means the car is on, even if Windows
                    # briefly forgets the network name.
                    if self.stream.picture_fresh(4.0):
                        self._wifi_misses = 0
                    else:
                        self._wifi_misses += 1
                    # About 10 seconds away from the car Wi-Fi. A blink is ignored.
                    # Rejoin the known network. Scanning from the drive loop makes
                    # this computer drop the car Wi-Fi and freezes the page.
                    if self._wifi_misses >= 5:
                        self._wifi_misses = 0
                        self._schedule_relink("The car Wi-Fi dropped. Joining it again.")
            self._stop.wait(2.0)

    def _send_loop(self) -> None:
        while not self._stop.is_set():
            with self._lock:
                linked = self.linked
                ip = self.ip
                stale = (time.monotonic() - self.last_input) > 0.4
                steer = self.steer
                smart_hold = (
                    self.smart
                    and not self.autopilot
                    and not (self.estop or stale)
                    and abs(self.throttle) > 0.1
                )
                if smart_hold:
                    # Near center, the correction replaces the wheel so a small
                    # resting angle cannot cancel the straight-line steer.
                    if abs(self.steer) < 0.5:
                        steer = self._smart_bias
                    else:
                        steer = self.steer
                stopped = self.estop or stale
                # A straight-line correction must not be zeroed by the deadzone.
                steer_zone = 0.0 if smart_hold else self.deadzone
                if stopped or self.unit != "m/m":
                    self._speed_residual = 0.0
                    packet = build_drive_packet(
                        steer,
                        self.throttle,
                        gear=self.gear,
                        deadzone=steer_zone,
                        estop=stopped,
                    )
                else:
                    # Same 1.7 / 2.5 / 3 limits, read as meters per minute.
                    target = limited_throttle(self.throttle, self.gear, "m/m", self.deadzone)
                    pulse, self._speed_residual = pulse_throttle(target, self._speed_residual)
                    if not smart_hold and abs(steer) < self.deadzone:
                        steer = 0.0
                    packet = build_drive_packet(steer, pulse, gear=3, deadzone=0, estop=False)
            drives_bluetooth = linked and self._link_kind == "bluetooth" and self._selected_id.startswith("bt-")
            drives_wifi = linked and self._link_kind == "wifi" and self._selected_id == "wltoys-6405c"
            if drives_bluetooth:
                seq = self._bt_seq
                self._bt_seq = 1 if seq >= 250 else seq + 1
                self._bt_command = _bluetooth_drive(
                    steer, self.throttle, self.gear, self.lights_on, stopped, seq
                )
                self.packets += 1
            elif drives_wifi:
                try:
                    self._udp.sendto(packet, (ip, CONTROL_PORT))
                    with self._lock:
                        self.packets += 1
                        lamps = self.lights_on
                except OSError as exc:
                    with self._lock:
                        self.reason = f"Drive socket failed: {exc}"
                        lamps = self.lights_on
                # The drive command is sent first. The lamp command goes last so
                # the car keeps the same lights as the virtual setting.
                try:
                    self._udp.sendto(build_light_packet(lamps), (ip, CONTROL_PORT))
                except OSError:
                    pass
            self._stop.wait(0.05)

    def detected_cars(self) -> dict:
        now = time.monotonic()
        cached = self._cars_cache
        if cached and now - self._cars_at < 20:
            cars = [car for car in cached["cars"] if car.get("link") != "bluetooth"]
            cars.extend(self._bt_cars)
            cached["cars"] = cars
            cached["selected"] = self._selected_id
            return cached
        cars = [
            {
                "id": "wltoys-6405c",
                "name": "WLtoys 6405C",
                "link": "wifi",
                "detail": "Camera Wi-Fi",
                "drivable": True,
            }
        ]
        usb_note = "USB does not show a second car. The USB device is the steering controller."
        creation = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        script = (
            "Get-PnpDevice -PresentOnly | "
            "Where-Object { $_.FriendlyName -and $_.InstanceId -match '^(USB|BTH)' } | "
            "ForEach-Object { '{0}|{1}|{2}' -f $_.Class, ($_.FriendlyName -replace '\\|',' '), $_.InstanceId }"
        )
        try:
            completed = subprocess.run(
                ["powershell", "-NoProfile", "-Command", script],
                capture_output=True,
                timeout=12,
                creationflags=creation,
                check=False,
            )
            text = (completed.stdout or b"").decode("utf-8", "replace")
        except (OSError, subprocess.TimeoutExpired):
            text = ""
        for line in text.splitlines():
            parts = line.strip().split("|", 2)
            if len(parts) != 3:
                continue
            _kind, _name, instance = parts
            if "VID_0079" in instance.upper():
                usb_note = "USB shows the steering controller, not a second car."
        for car in self._bt_cars:
            if car["id"] not in {item["id"] for item in cars}:
                cars.append(car)
        found = {"cars": cars, "selected": self._selected_id, "usbNote": usb_note}
        self._cars_cache = found
        self._cars_at = now
        return found

    def _note_bluetooth_advert(self, heard: list[tuple[str, str, int]]) -> None:
        now = time.monotonic()
        for address, name, rssi in heard:
            car = _bluetooth_car(address, name, rssi)
            if car is not None:
                self._bt_seen[car["id"]] = (car, now)
        # Keep every car found this session. A connected car stops advertising,
        # and dropping it made the menu show only the Wi-Fi car.
        self._bt_cars = [car for car, _seen in self._bt_seen.values()]

    def _bluetooth_watch_loop(self) -> None:
        """Keep the car list current. The dropdown shows a Bluetooth car as soon as it advertises."""
        import asyncio

        try:
            from winsdk.windows.devices.bluetooth.advertisement import (
                BluetoothLEAdvertisementWatcher,
                BluetoothLEScanningMode,
            )
        except ImportError:
            self._stop.wait()
            return

        async def listen() -> list[tuple[str, str, int]]:
            watcher = BluetoothLEAdvertisementWatcher()
            watcher.scanning_mode = BluetoothLEScanningMode.ACTIVE
            found: dict[str, tuple[str, int]] = {}

            def on_received(_sender, args) -> None:
                name = (args.advertisement.local_name or "").strip()
                address = f"{args.bluetooth_address:012X}"
                rssi = int(args.raw_signal_strength_in_d_bm)
                previous = found.get(address)
                if previous is None or (name and not previous[0]):
                    found[address] = (name, rssi)

            token = watcher.add_received(on_received)
            watcher.start()
            try:
                await asyncio.sleep(2.5)
            finally:
                watcher.stop()
                watcher.remove_received(token)
            return [(address, name, rssi) for address, (name, rssi) in found.items()]

        while not self._stop.is_set():
            if self.linked and self._link_kind == "bluetooth" and str(self._selected_id).startswith("bt-"):
                now = time.monotonic()
                current = self._bt_seen.get(self._selected_id)
                if current is None:
                    self._bt_seen[self._selected_id] = (
                        {
                            "id": self._selected_id,
                            "name": self._selected_name or "RCCar",
                            "link": "bluetooth",
                            "detail": "Bluetooth",
                            "drivable": True,
                            "address": self._selected_id[3:],
                        },
                        now,
                    )
                else:
                    self._bt_seen[self._selected_id] = (current[0], now)
                self._bt_cars = [car for car, _seen in self._bt_seen.values()]
                self._stop.wait(1)
                continue
            if not self._bt_scan_lock.acquire(blocking=False):
                self._stop.wait(0.2)
                continue
            try:
                heard = asyncio.run(listen())
            except Exception:
                heard = []
            finally:
                self._bt_scan_lock.release()
            self._note_bluetooth_advert(heard)
            self._stop.wait(1)

    def scan_bluetooth(self) -> dict:
        """Listen for a car advertising over Bluetooth. M5-PC is not a car."""
        import asyncio

        from winsdk.windows.devices.bluetooth.advertisement import (
            BluetoothLEAdvertisementWatcher,
            BluetoothLEScanningMode,
        )

        async def listen() -> list[tuple[str, str, int]]:
            watcher = BluetoothLEAdvertisementWatcher()
            watcher.scanning_mode = BluetoothLEScanningMode.ACTIVE
            found: dict[str, tuple[str, int]] = {}

            def on_received(_sender, args) -> None:
                name = (args.advertisement.local_name or "").strip()
                address = f"{args.bluetooth_address:012X}"
                rssi = int(args.raw_signal_strength_in_d_bm)
                previous = found.get(address)
                if previous is None or (name and not previous[0]):
                    found[address] = (name, rssi)

            token = watcher.add_received(on_received)
            watcher.start()
            try:
                await asyncio.sleep(5)
            finally:
                watcher.stop()
                watcher.remove_received(token)
            return [(address, name, rssi) for address, (name, rssi) in found.items()]

        try:
            heard = asyncio.run(listen())
        except Exception as exc:
            with self._lock:
                self.reason = f"Bluetooth scan failed: {exc}"
            result = self.detected_cars()
            result["bluetooth"] = []
            return result
        cars = [
            {
                "id": "wltoys-6405c",
                "name": "WLtoys 6405C",
                "link": "wifi",
                "detail": "Camera Wi-Fi",
                "drivable": True,
            }
        ]
        bluetooth = []
        for address, name, rssi in sorted(heard, key=lambda item: item[2], reverse=True):
            car = _bluetooth_car(address, name, rssi)
            if car is None:
                continue
            cars.append(car)
            bluetooth.append(car)
        self._note_bluetooth_advert(heard)
        note = self.detected_cars().get("usbNote", "")
        found = {"cars": cars, "selected": self._selected_id, "usbNote": note, "bluetooth": bluetooth}
        self._bt_cars = bluetooth
        self._cars_cache = {key: found[key] for key in ("cars", "selected", "usbNote")}
        self._cars_at = time.monotonic()
        if bluetooth:
            with self._lock:
                self.reason = "Found " + ", ".join(car["name"] for car in bluetooth) + " on Bluetooth."
        else:
            with self._lock:
                self.reason = "No Bluetooth car is advertising. M5-PC is not a car."
        found["reason"] = self.reason
        return found

    def select_car(self, car_id: str) -> dict:
        chosen = next((car for car in self.detected_cars()["cars"] if car["id"] == car_id), None)
        if chosen is None:
            with self._lock:
                self.reason = "That car is not connected."
            return self.status()
        if self._selected_id == "wltoys-6405c" and car_id != "wltoys-6405c":
            self._burst_neutral()
        with self._lock:
            self._selected_id = chosen["id"]
            self._selected_name = chosen["name"]
            bluetooth = chosen.get("link") == "bluetooth"
            if bluetooth and self.linked and self._link_kind == "bluetooth":
                self.reason = f"{chosen['name']} is connected. Hold W or the right trigger to drive."
            elif bluetooth:
                self.reason = f"Press Connect car. The page will drive {chosen['name']} over Bluetooth."
            elif self.linked and self._link_kind == "wifi":
                self.reason = "Camera is on." if self.stream.picture_fresh() else "Opening the camera."
            else:
                self.reason = "Press Connect car. This computer will join the car Wi-Fi."
        found = self.detected_cars()
        found["selected"] = chosen["id"]
        status = self.status()
        status["cars"] = found["cars"]
        status["usbNote"] = found["usbNote"]
        return status

    def set_unit(self, unit: str) -> dict:
        chosen = "m/m" if str(unit) in {"m/m", "m/min", "m/h"} else "km/h"
        with self._lock:
            if chosen != self.unit:
                self._speed_residual = 0.0
            self.unit = chosen
        return self.status()

    def set_smart(self, on: bool) -> dict:
        with self._lock:
            self.smart = bool(on)
            if not self.smart:
                self._smart_bias = 0.0
                self._smart_trim = 0.0
                self._smart_heading = 0.0
                self._smart_ref = None
                self._smart_centered = 0
                self.smart_note = "Smart Mode off."
            else:
                self.smart_note = "Smart Mode on. It holds a straight line forward and back."
        return self.status()

    def _smart_loop(self) -> None:
        """Follow SMART_PROMPT. The learned steer offset stays until Smart Mode is turned off."""
        while not self._stop.is_set():
            time.sleep(0.08)
            with self._lock:
                enabled = self.smart and self.linked and not self.autopilot and not self.estop
                throttle = self.throttle
                driver = self.steer
                stale = (time.monotonic() - self.last_input) > 0.4
                trim = self._smart_trim
                heading = self._smart_heading
                reference = self._smart_ref
            if not self.smart or not self.linked:
                with self._lock:
                    self._smart_bias = 0.0
                    self._smart_trim = 0.0
                    self._smart_heading = 0.0
                    self._smart_ref = None
                    self._smart_centered = 0
                    self.smart_note = "Smart Mode off." if not self.smart else "Smart Mode is waiting for the car."
                continue
            if not enabled:
                with self._lock:
                    self.smart_note = "Smart Mode is paused."
                continue
            rolling = (not stale) and abs(throttle) > 0.1
            turning = abs(driver) >= 0.5
            shift = 0.0
            lost = True
            pixels: list[int] | None = None
            if rolling and not turning:
                frame, _seq = self.stream.latest()
                if frame:
                    try:
                        shift, pixels, lost = heading_drift(frame, reference)
                    except Exception:
                        lost = True
                        pixels = None
            result = straight_hold(
                trim,
                heading,
                shift=0.0 if lost else shift,
                lost=lost,
                rolling=rolling,
                reversing=throttle < 0,
                driver_steer=driver,
            )
            with self._lock:
                if not self.smart:
                    continue
                self._smart_trim = result["trim"]
                self._smart_heading = result["heading"]
                self._smart_bias = result["bias"]
                self.smart_note = result["note"]
                # The first frame has no reference, so it is "lost" and must still
                # be kept. Otherwise every later frame is lost too and the car
                # never steers back to the line.
                if rolling and not turning and pixels is not None:
                    self._smart_ref = pixels
                elif not rolling:
                    self._smart_ref = None

    def _autopilot_loop(self) -> None:
        last_seq = -1
        quiet_since = time.monotonic()
        while not self._stop.is_set():
            time.sleep(0.2)
            with self._lock:
                enabled = self.autopilot
                linked = self.linked
            if not enabled:
                continue
            if not linked:
                with self._lock:
                    self.steer = 0.0
                    self.throttle = 0.0
                    self.auto_note = "Autopilot is waiting for the car Wi-Fi."
                continue
            frame, seq = self.stream.latest()
            now = time.monotonic()
            if frame and seq != last_seq:
                last_seq = seq
                quiet_since = now
            if not frame or now - quiet_since > 1.5:
                with self._lock:
                    self.steer = 0.0
                    self.throttle = 0.0
                    self.gear = 1
                    self.estop = False
                    self.last_input = now
                    self.auto_note = "Autopilot is waiting for a camera picture."
                continue
            try:
                steer, throttle, note = decide(frame)
            except Exception as exc:
                with self._lock:
                    self.steer = 0.0
                    self.throttle = 0.0
                    self.auto_note = f"Autopilot cannot read the picture: {exc}"
                continue
            with self._lock:
                self.steer = steer
                self.throttle = throttle
                self.gear = 1
                self.estop = False
                self.last_input = time.monotonic()
                self.auto_note = note


COCKPIT = Cockpit()


_CLIENT_GONE = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, ConnectionError)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    # Preview tabs and status polls abort keep-alive sockets constantly on Windows.
    # That must not look like a server crash, and must not unwind into handle_error spam.
    def handle(self) -> None:
        try:
            super().handle()
        except _CLIENT_GONE:
            pass

    def handle_one_request(self) -> None:
        try:
            super().handle_one_request()
        except _CLIENT_GONE:
            self.close_connection = True

    def finish(self) -> None:
        try:
            super().finish()
        except _CLIENT_GONE:
            pass

    def log_message(self, fmt: str, *args) -> None:
        if args and str(args[1]).startswith("2"):
            return
        super().log_message(fmt, *args)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if path.startswith("/assets/"):
            asset = (ROOT.parent / "assets" / Path(path).name).resolve()
            if asset.is_file():
                self._bytes(asset.read_bytes(), "image/svg+xml")
                return
            self._json({"error": "Not found."}, 404)
            return
        if path == "/api/status":
            self._json(COCKPIT.status())
            return
        if path == "/api/wifi":
            self._json(COCKPIT.scan_wifi())
            return
        if path == "/api/cars":
            self._json(COCKPIT.detected_cars())
            return
        if path == "/api/voice/models":
            self._json(cursor_models())
            return
        if path == "/video.mjpg":
            self._video()
            return
        if path == "/video.jpg":
            frame, _seq = COCKPIT.stream.latest()
            if not frame:
                self.send_response(204)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
            self._bytes(frame, "image/jpeg")
            return
        if path.startswith("/captures/"):
            self._capture(path[len("/captures/") :])
            return
        if path == "/":
            path = "/index.html"
        self._static(path)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length > 8192:
            self._json({"error": "Request is too large."}, 413)
            return
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            self._json({"error": "Expected JSON."}, 400)
            return
        path = parsed.path
        if path == "/api/voice/listen":
            try:
                seconds = int(body.get("seconds", 8))
            except (TypeError, ValueError):
                seconds = 8
            culture = str(body.get("culture", "zh-CN"))
            try:
                heard = voice_listen(culture, seconds)
            except RuntimeError as exc:
                self._json({"error": str(exc)}, 500)
                return
            if heard is None:
                self._json({"text": "", "stopped": True})
                return
            missed = "I didn't hear anything. Press Talk and speak."
            if not heard:
                speak_later(missed, culture)
            self._json({"text": heard, "say": "" if heard else missed})
            return
        if path == "/api/voice/stop":
            stop_listen()
            self._json({"ok": True})
            return
        if path == "/api/voice/key":
            save_cursor_key(str(body.get("key", "")))
            info = cursor_models()
            rejected = "rejected that key" in info.get("reason", "")
            if str(body.get("key", "")).strip() and rejected:
                save_cursor_key("")
            self._json(info)
            return
        if path == "/api/voice":
            status = COCKPIT.status()
            reply = voice_answer(str(body.get("text", "")), status)
            model = str(body.get("model", "cockpit") or "cockpit")
            if reply["skill"] == "unknown" and model != "cockpit":
                try:
                    reply = {
                        "skill": "cursor",
                        "say": ask_cursor(model, str(body.get("text", "")), status, body.get("params") or []),
                        "act": False,
                    }
                except Exception as exc:
                    reply = {"skill": "cursor", "say": str(exc), "act": False}
            speak_later(reply["say"], str(body.get("culture", "zh-CN")))
            reply["spoken"] = True
            self._json(reply)
            return
        if path == "/api/connect":
            self._json(
                COCKPIT.connect(
                    str(body.get("ip", CAR_IP)),
                    str(body.get("transport", "tcp")),
                    str(body.get("carId", "")),
                )
            )
            return
        if path == "/api/disconnect":
            self._json(COCKPIT.disconnect())
            return
        if path == "/api/drive":
            try:
                    status = COCKPIT.drive(
                    float(body.get("steer", 0)),
                    float(body.get("throttle", 0)),
                    int(body.get("gear", 1)),
                    bool(body.get("estop", False)),
                    str(body.get("mode", "")),
                    str(body.get("source", "")),
                )
            except (TypeError, ValueError):
                self._json({"error": "Steer, throttle, and gear must be numbers."}, 400)
                return
            self._json(status)
            return
        if path == "/api/lights":
            self._json(COCKPIT.set_lights(bool(body.get("on"))))
            return
        if path == "/api/snapshot":
            frame, name = COCKPIT.snapshot()
            if frame is None or name is None:
                self._json({"error": "No camera frame yet."}, 409)
                return
            self._json({"ok": True, "file": name, "href": f"/captures/{name}"})
            return
        if path == "/api/snapshot/delete":
            self._json(COCKPIT.delete_snapshot(str(body.get("file", ""))))
            return
        if path == "/api/autopilot":
            self._json(COCKPIT.set_autopilot(bool(body.get("on"))))
            return
        if path == "/api/smart":
            self._json(COCKPIT.set_smart(bool(body.get("on"))))
            return
        if path == "/api/unit":
            self._json(COCKPIT.set_unit(str(body.get("unit", "km/h"))))
            return
        if path == "/api/bluetooth/scan":
            self._json(COCKPIT.scan_bluetooth())
            return
        if path == "/api/car":
            self._json(COCKPIT.select_car(str(body.get("id", ""))))
            return
        if path == "/api/record":
            self._json(COCKPIT.record_action(str(body.get("action", "toggle"))))
            return
        if path == "/api/clip/playable":
            self._json(COCKPIT.playable_clip(str(body.get("file", ""))))
            return
        self._json({"error": "Unknown request."}, 404)

    def _video(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.send_header("Cache-Control", "no-store, no-cache")
        self.end_headers()
        try:
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        last = -1
        try:
            while not COCKPIT._stop.is_set():
                with COCKPIT._lock:
                    online = COCKPIT.linked and not COCKPIT.car_off
                if not online:
                    break
                frame, seq = COCKPIT.stream.wait_next(last, 1.0)
                if not frame or seq == last:
                    continue
                last = seq
                self.wfile.write(
                    b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                    + str(len(frame)).encode("ascii")
                    + b"\r\n\r\n"
                )
                self.wfile.write(frame)
                self.wfile.write(b"\r\n")
                self.wfile.flush()
        except (*_CLIENT_GONE, OSError):
            return

    def _capture(self, name: str) -> None:
        safe = Path(name).name
        path = CAPTURES / safe
        if not path.is_file():
            self._json({"error": "File not found."}, 404)
            return
        data = path.read_bytes()
        if safe.endswith(".jpg"):
            kind = "image/jpeg"
        elif safe.endswith(".mpg"):
            kind = "video/mpeg"
        else:
            kind = "video/mp4"
        self._bytes(data, kind)

    def _static(self, path: str) -> None:
        rel = path.lstrip("/")
        file = (STATIC / rel).resolve()
        if STATIC not in file.parents and file != STATIC:
            self._json({"error": "Not found."}, 404)
            return
        if not file.is_file():
            self._json({"error": "Not found."}, 404)
            return
        kind = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "text/javascript; charset=utf-8",
            ".svg": "image/svg+xml",
        }.get(file.suffix, "application/octet-stream")
        self._bytes(file.read_bytes(), kind)

    def _json(self, payload: dict, code: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self._bytes(body, "application/json; charset=utf-8", code)

    def _bytes(self, body: bytes, content_type: str, code: int = 200) -> None:
        try:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except _CLIENT_GONE:
            self.close_connection = True


class CockpitServer(ThreadingHTTPServer):
    # Request threads must not keep the process wedged after shutdown.
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, _CLIENT_GONE):
            return
        super().handle_error(request, client_address)


def main() -> None:
    CAPTURES.mkdir(parents=True, exist_ok=True)
    server = CockpitServer((HOST, PORT), Handler)
    print(f"6405C Drive  http://{HOST}:{PORT}", flush=True)
    print(f"ffmpeg        {COCKPIT.ffmpeg or 'not found'}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping.")
    finally:
        COCKPIT.close()
        server.server_close()


if __name__ == "__main__":
    main()

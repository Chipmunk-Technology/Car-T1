"""HTTP cockpit for the WLtoys 6405C."""

from __future__ import annotations

import json
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from app.autopilot import decide
from app.protocol import (
    CAR_IP,
    CONTROL_PORT,
    GEAR_SPEEDS,
    RTSP_PATH,
    build_drive_packet,
    build_light_packet,
)
from app.stream import JpegStream, find_ffmpeg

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


class Cockpit:
    def __init__(self) -> None:
        self.ip = CAR_IP
        self.transport = "tcp"
        self.gear = 1
        self.estop = False
        self.lights_on = False
        self.steer = 0.0
        self.throttle = 0.0
        self.deadzone = 0.06
        self.linked = False
        self.on_car = False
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
        self._pxn = False
        self._pxn_buttons = 0
        self._pxn_clicks = 0
        self._temperature: str | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.stream = JpegStream()
        self.ffmpeg = find_ffmpeg()
        self._udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        threading.Thread(target=self._send_loop, daemon=True).start()
        threading.Thread(target=self._autopilot_loop, daemon=True).start()
        threading.Thread(target=self._pxn_loop, daemon=True).start()
        threading.Thread(target=self._weather_loop, daemon=True).start()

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
            video = self._video_state_locked()
            reason = "Camera is on." if video == "live" and self.linked else self.reason
            return {
                "model": "WLtoys 6405C",
                "carIp": self.ip,
                "localIp": self.local_ip,
                "linked": self.linked,
                "onCarNetwork": self.on_car,
                "video": video,
                "videoDetail": self.stream.error_text,
                "gear": self.gear,
                "gearSpeed": GEAR_SPEEDS[self.gear],
                "estop": self.estop,
                "steer": self.steer,
                "throttle": self.throttle,
                "packets": self.packets,
                "frames": self.stream.seq,
                "udpPackets": self.stream.udp_packets,
                "recording": self.recording,
                "paused": self._record_pause,
                "recordFile": self.record_path,
                "recordSeconds": round(self._record_elapsed, 1),
                "rtsp": self.rtsp_url(),
                "reason": reason,
                "ffmpeg": bool(self.ffmpeg),
                "transport": self.transport,
                "autopilot": self.autopilot,
                "autoNote": self.auto_note,
                "pxn": self._pxn,
                "pxnClicks": self._pxn_clicks,
                "temperature": self._temperature,
            }

    def _video_state_locked(self) -> str:
        if not self.stream.started:
            return "idle"
        if self.stream.seq > 0 and self.stream.running:
            return "live"
        if not self.stream.running:
            return "error"
        return "starting"

    def connect(self, ip: str, transport: str) -> dict:
        if not self._connect_lock.acquire(blocking=False):
            return self.status()
        try:
            return self._connect_locked(ip, transport)
        finally:
            self._connect_lock.release()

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
        rtsp_open = probe_rtsp(ip) if on_car else False
        with self._lock:
            self.ip = ip
            self.transport = transport
            self.local_ip = local
            self.on_car = on_car
            self.linked = on_car
            if not on_car:
                self.reason = join_message or (
                    "Joined the car Wi-Fi, but the camera did not answer yet. "
                    "Wait for the green light, then press Connect car again."
                )
            elif not self.ffmpeg:
                self.reason = "Control link is up. Video needs ffmpeg, which was not found."
            elif rtsp_open:
                self.reason = "Opening the camera."
            else:
                self.reason = "On the 6405C network. Asking the roof camera to start."
        if on_car and self.ffmpeg:
            if rtsp_open:
                self.stream.start(self.ffmpeg, self.rtsp_url(), "tcp")
                threading.Thread(target=self._picture_fallback, args=(ip,), daemon=True).start()
            else:
                self.stream.start_fpv(self.ffmpeg, ip)
        else:
            self.stream.stop()
        self._burst_neutral()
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
            return False, (
                "No signal from WL_FPV_CAR_99278472. Other Wi-Fi is visible, so this computer's radio is working. "
                "Turn the car off and on, wait for the flashing green light, and leave the USB cable unplugged. "
                "This page will join the car as soon as that network appears."
            )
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
        return False, (
            f"Saw {ssid}, but Windows did not finish joining it. "
            "This page will keep trying while the green camera light is flashing."
        )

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
                with self._lock:
                    self.reason = (
                        "Still watching for WL_FPV_CAR_99278472. "
                        "Turn the car off and on, and wait for the flashing green light."
                    )
            time.sleep(8)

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
        detail = self.stream.error_text.lower()
        rtsp_failed = "rtsp" in detail or "10054" in detail
        if rtsp_failed or not probe_rtsp(ip):
            self.stream.start_fpv(self.ffmpeg, ip)
            with self._lock:
                self.reason = "On the 6405C network. Asking the roof camera to start."
            return
        self.stream.start(self.ffmpeg, self.rtsp_url(), "tcp")
        threading.Thread(target=self._picture_fallback, args=(ip,), daemon=True).start()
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

    def drive(self, steer: float, throttle: float, gear: int, estop: bool) -> dict:
        gear = gear if gear in GEAR_SPEEDS else 1
        steer = max(-1.0, min(1.0, float(steer)))
        throttle = max(-1.0, min(1.0, float(throttle)))
        with self._lock:
            if self._pxn:
                if estop:
                    self.estop = True
                    self.throttle = 0.0
            else:
                if estop:
                    self.autopilot = False
                    self.auto_note = "Autopilot off. Car parked."
                if self.autopilot and not estop:
                    self.last_input = time.monotonic()
                    self.estop = False
                else:
                    self.gear = gear
                    self.estop = bool(estop)
                    self.steer = 0.0 if estop else steer
                    self.throttle = 0.0 if estop else throttle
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
            return any(word in name for word in ("pxn", "xbox", "0079", "controller", "wheel", "v9", "v10"))

        shift_mask = 0x0001 | 0x0002 | 0x0004 | 0x0008 | 0x0100 | 0x0200
        rest: dict[str, int] | None = None
        rest_samples = 0
        rt_down = False
        rt_at = 0.0

        def axis_press(value: int, origin: int) -> float:
            return max(0.0, min(1.0, abs(value - origin) / 52000.0))

        while not self._stop.is_set():
            steer = 0.0
            throttle = 0.0
            buttons = 0
            found = False
            rt_click = False
            if xinput is not None:
                for index in range(4):
                    state = State()
                    if xinput.XInputGetState(index, ctypes.byref(state)) == 0:
                        found = True
                        raw = state.pad.lx / 32767.0
                        steer = 0.0 if abs(raw) < 0.08 else max(-1.0, min(1.0, raw))
                        rt = state.pad.right / 255.0
                        now = time.monotonic()
                        was_down = rt_down
                        held = (now - rt_at) if was_down else 0.0
                        down = rt > 0.45
                        if down and not was_down:
                            rt_at = now
                            held = 0.0
                        rt_click = was_down and not down and held <= 0.45
                        rt_down = down
                        gas = rt if down and (now - rt_at) >= 0.45 else 0.0
                        brake = state.pad.left / 255.0
                        throttle = -brake if brake > gas else gas
                        buttons = state.pad.buttons
                        break
            if not found:
                joy = Joy()
                joy.size = ctypes.sizeof(Joy)
                joy.flags = 0xFF
                slots = max(1, int(winmm.joyGetNumDevs()))
                for index in range(min(slots, 16)):
                    if not wheel_slot(index):
                        continue
                    if winmm.joyGetPosEx(index, ctypes.byref(joy)) == 0:
                        found = True
                        raw = (joy.x - 32767) / 32767.0
                        steer = 0.0 if abs(raw) < 0.08 else max(-1.0, min(1.0, raw))
                        if rest is None or rest_samples < 8:
                            rest = {"y": joy.y, "z": joy.z, "r": joy.r, "u": joy.u, "v": joy.v}
                            rest_samples += 1
                            throttle = 0.0
                        else:
                            gas = max(axis_press(joy.z, rest["z"]), axis_press(joy.u, rest["u"]))
                            brake = max(axis_press(joy.r, rest["r"]), axis_press(joy.v, rest["v"]))
                            throttle = -brake if brake > gas else gas
                        buttons = joy.buttons
                        break
            if not found:
                rest = None
                rest_samples = 0
                rt_down = False
                with self._lock:
                    self._pxn = False
                self._stop.wait(0.2)
                continue
            edges = buttons & ~self._pxn_buttons
            self._pxn_buttons = buttons
            with self._lock:
                self._pxn = True
                self.steer = steer
                if abs(throttle) > 0.06:
                    self.estop = False
                self.throttle = 0.0 if self.estop else throttle
                if rt_click:
                    self._pxn_clicks += 1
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
        name = time.strftime("fpv-%Y%m%d-%H%M%S.mpg")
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
            "15",
            "-i",
            "pipe:0",
            "-an",
            "-c:v",
            "mpeg1video",
            "-q:v",
            "4",
            "-f",
            "mpeg",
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

    def _feed_record(self, proc: subprocess.Popen) -> None:
        last = -1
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
            frame, seq = self.stream.latest()
            if frame and seq != last and proc.stdin:
                try:
                    proc.stdin.write(frame)
                    proc.stdin.flush()
                except OSError:
                    return
                last = seq
            time.sleep(0.1)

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
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.terminate()

    def set_lights(self, on: bool) -> dict:
        self.lights_on = bool(on)
        sent = self._burst_light()
        return {"ok": True, "lights": self.lights_on, "linked": self.linked, "sent": sent}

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

    def _send_loop(self) -> None:
        checks = 0
        while not self._stop.is_set():
            checks += 1
            if checks % 40 == 0:
                if self.linked:
                    try:
                        self._udp.sendto(build_light_packet(self.lights_on), (self.ip, CONTROL_PORT))
                    except OSError:
                        pass
                with self._lock:
                    stay = self._stay_on_car
                    car_ssid = self._car_ssid
                    ip = self.ip
                if stay and car_ssid:
                    current = _current_ssid()
                    if _is_car_ssid(current):
                        self._wifi_misses = 0
                        if not self.linked and same_lan(route_source(CAR_IP), CAR_IP):
                            with self._lock:
                                self.linked = True
                                self.on_car = True
                                self.local_ip = route_source(CAR_IP)
                                self.reason = "Back on the car Wi-Fi."
                        if self.linked and self.stream.started and not self.stream.running:
                            self._schedule_relink("The picture stopped. Starting the camera again.")
                    else:
                        self._wifi_misses += 1
                        # About 16 seconds. A short blink must not tear the session down.
                        if self._wifi_misses >= 8:
                            self._wifi_misses = 0
                            with self._lock:
                                self.linked = False
                                self.on_car = False
                                self.reason = "The car Wi-Fi dropped. Joining it again."
                            self._schedule_relink("The car Wi-Fi dropped. Joining it again.")
            with self._lock:
                linked = self.linked
                ip = self.ip
                stale = (time.monotonic() - self.last_input) > 0.4
                packet = build_drive_packet(
                    self.steer,
                    self.throttle,
                    gear=self.gear,
                    deadzone=self.deadzone,
                    estop=self.estop or stale,
                )
            if linked:
                try:
                    self._udp.sendto(packet, (ip, CONTROL_PORT))
                    with self._lock:
                        self.packets += 1
                except OSError as exc:
                    with self._lock:
                        self.reason = f"Drive socket failed: {exc}"
            self._stop.wait(0.05)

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


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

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
        if path == "/video.mjpg":
            self._video()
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
        if path == "/api/connect":
            self._json(COCKPIT.connect(str(body.get("ip", CAR_IP)), str(body.get("transport", "tcp"))))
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
        if path == "/api/record":
            self._json(COCKPIT.record_action(str(body.get("action", "toggle"))))
            return
        self._json({"error": "Unknown request."}, 404)

    def _video(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        last = -1
        try:
            while not COCKPIT._stop.is_set():
                frame, seq = COCKPIT.stream.wait_next(last, 1.5)
                if not frame or seq == last:
                    continue
                last = seq
                self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n\r\n")
                self.wfile.write(frame)
                self.wfile.write(b"\r\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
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
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    CAPTURES.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer((HOST, PORT), Handler)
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

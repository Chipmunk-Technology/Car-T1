"""Pull the 6405C roof camera and publish JPEG frames for the browser."""

from __future__ import annotations

import queue
import select
import shutil
import socket
import struct
import subprocess
import threading
import time
from typing import Optional

VIDEO_PORT = 1234
HANDSHAKE_PORT = 23459
WAKE = bytes.fromhex("A88A210006000000010000000000")
START_VIDEO = bytes.fromhex("A88A200008000000010002000000D204")
FRAME_MAGIC = 0x5AA56CC6
# Parameter sets from the 6405C camera. Without them the decoder reports
# "non-existing PPS" and never emits a picture.
SPS_PPS = bytes.fromhex("000000016742001f963540a00b74dc040404080000000168ce31b2")


def h264_jpeg_cmd(ffmpeg: str) -> list[str]:
    """Decode the camera's raw H.264 pipe into JPEGs that flush while it stays open.

    A tiny probesize makes this ffmpeg build decode in memory and write nothing
    until the pipe closes, so the page sits on "Starting" with packets flowing.
    64KB is enough to see the first keyframe and still release pictures live.
    """
    return [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-flags",
        "low_delay",
        "-fflags",
        "discardcorrupt",
        "-probesize",
        "65536",
        "-analyzeduration",
        "0",
        # Raw H.264 has no timestamps. Without a frame rate every picture is
        # stamped at time 0 and the scale filter drops it, so the page stays blank.
        "-framerate",
        "20",
        "-f",
        "h264",
        "-i",
        "pipe:0",
        "-an",
        "-vf",
        "scale=640:-2",
        "-q:v",
        "12",
        "-fps_mode",
        "passthrough",
        "-flush_packets",
        "1",
        "-f",
        "mjpeg",
        "pipe:1",
    ]


def find_ffmpeg() -> Optional[str]:
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
    except ImportError:
        return None
    try:
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


class JpegStream:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cv = threading.Condition(self._lock)
        self._frame: Optional[bytes] = None
        self._seq = 0
        self._proc: Optional[subprocess.Popen] = None
        self._stderr: list[str] = []
        self.running = False
        self.started = False
        self._sock: Optional[socket.socket] = None
        self._handshake: Optional[socket.socket] = None
        self.udp_packets = 0
        self.video_packets = 0
        self._seen_key = False
        self._need_key = False
        self._sent_sps = False
        self._fed = 0
        self._last_jpeg = 0.0
        self._ffmpeg = ""
        self._restart_at = 0.0
        self.started_at = 0.0

    @property
    def seq(self) -> int:
        with self._lock:
            return self._seq

    @property
    def error_text(self) -> str:
        with self._lock:
            return " ".join(self._stderr[-6:]).strip()

    def _reset_frames(self) -> None:
        with self._cv:
            self._frame = None
            self._seq = 0
            self._stderr.clear()
            self._seen_key = False
            self._need_key = False
            self._sent_sps = False
            self._fed = 0
            self._cv.notify_all()

    def start(self, ffmpeg: str, rtsp_url: str, transport: str) -> None:
        self.stop()
        self._reset_frames()
        if transport not in {"tcp", "udp"}:
            transport = "tcp"
        cmd = [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-rtsp_transport",
            transport,
            "-fflags",
            "nobuffer",
            "-flags",
            "low_delay",
            "-analyzeduration",
            "200000",
            "-probesize",
            "200000",
            "-i",
            rtsp_url,
            "-an",
            "-vf",
            "scale=640:-2",
            "-q:v",
            "12",
            "-f",
            "mjpeg",
            "pipe:1",
        ]
        creation = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            creationflags=creation,
        )
        self.running = True
        self.started = True
        threading.Thread(target=self._read_stdout, args=(self._proc,), daemon=True).start()
        threading.Thread(target=self._read_stderr, args=(self._proc,), daemon=True).start()

    def start_fpv(self, ffmpeg: str, ip: str) -> None:
        """Ask the 6405C camera to send H.264 over UDP, then turn it into JPEG."""
        self.stop()
        self._reset_frames()
        self._ffmpeg = ffmpeg
        self._last_jpeg = time.monotonic()
        cmd = h264_jpeg_cmd(ffmpeg)
        creation = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            creationflags=creation,
        )
        listen = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        listen.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listen.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
        listen.bind(("0.0.0.0", VIDEO_PORT))
        listen.setblocking(False)
        handshake = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        handshake.setblocking(False)
        self._sock = listen
        self._handshake = handshake
        self.udp_packets = 0
        self.video_packets = 0
        self.started_at = time.monotonic()
        # A short queue drops the keyframe while ffmpeg is still probing,
        # and the following pictures cannot be decoded.
        self._feed = queue.Queue(maxsize=45)
        self.running = True
        self.started = True
        threading.Thread(target=self._read_stdout, args=(self._proc,), daemon=True).start()
        threading.Thread(target=self._read_stderr, args=(self._proc,), daemon=True).start()
        threading.Thread(target=self._write_ffmpeg, args=(self._proc,), daemon=True).start()
        threading.Thread(target=self._read_fpv, args=(self._proc, listen, handshake, ip), daemon=True).start()

    def stop(self) -> None:
        proc = self._proc
        sock = self._sock
        handshake = self._handshake
        self.running = False
        self.started = False
        self._reset_frames()
        self._proc = None
        self._sock = None
        self._handshake = None
        for item in (sock, handshake):
            if item is not None:
                item.close()
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()

    def picture_fresh(self, seconds: float = 2.5) -> bool:
        """True only while new pictures are still arriving."""
        with self._lock:
            return self.running and self._seq > 0 and (time.monotonic() - self._last_jpeg) <= seconds

    def latest(self) -> tuple[Optional[bytes], int]:
        with self._lock:
            return self._frame, self._seq

    def wait_next(self, seq: int, timeout: float) -> tuple[Optional[bytes], int]:
        with self._cv:
            if self._frame is None or self._seq <= seq:
                self._cv.wait(timeout)
            return self._frame, self._seq

    def _read_fpv(
        self,
        proc: subprocess.Popen,
        listen: socket.socket,
        handshake: socket.socket,
        ip: str,
    ) -> None:
        pending: dict[int, dict] = {}
        newest = -1
        # WAKE stops the camera. Ask it to stream first. Only send WAKE if
        # video never arrives, or video arrives and still never becomes a picture.
        next_start = 0.0
        try:
            self._read_fpv_packets(proc, listen, handshake, ip, pending, newest)
        finally:
            # This reader died while it was still the active one. Let the
            # cockpit start the picture again instead of sitting on "Starting".
            if self._sock is listen:
                self.running = False

    def _read_fpv_packets(self, proc, listen, handshake, ip, pending, newest) -> None:
        next_start = 0.0
        while self._sock is listen:
            now = time.monotonic()
            if (
                self._fed > 0
                and now - self._last_jpeg > 8.0
                and now - self._restart_at > 8
            ):
                self._restart_decoder()
                self._restart_at = now
                next_start = now
            if now >= next_start:
                try:
                    handshake.sendto(START_VIDEO, (ip, HANDSHAKE_PORT))
                except OSError:
                    return
                next_start = now + 1.0
            try:
                ready, _, _ = select.select([listen, handshake], [], [], 0.2)
            except OSError:
                return
            for sock in ready:
                while self._sock is listen:
                    try:
                        packet, _addr = sock.recvfrom(65535)
                    except BlockingIOError:
                        break
                    except OSError:
                        return
                    self.udp_packets += 1
                    # The camera often sends the picture back to the handshake
                    # port, not only to 1234. Either socket can carry a frame.
                    if len(packet) >= 4 and int.from_bytes(packet[:4], "little") == FRAME_MAGIC:
                        self.video_packets += 1
                        newest = self._take_fragment(proc, pending, packet, newest)

    def _take_fragment(
        self,
        proc: subprocess.Popen,
        pending: dict[int, dict],
        packet: bytes,
        newest: int,
    ) -> int:
        if len(packet) < 32:
            return newest
        magic, frame_size, seq_num, _ts, _pad, total, index, _offset, data_len = struct.unpack_from(
            "<5I2H2I", packet
        )
        if magic != FRAME_MAGIC or total == 0 or frame_size <= 0 or frame_size > 2_000_000:
            return newest
        if newest >= 0 and seq_num + 3 < newest:
            return newest
        newest = max(newest, seq_num)
        for old in [key for key in pending if key + 3 < newest]:
            pending.pop(old, None)
        payload = packet[32 : 32 + data_len]
        if not payload:
            return newest
        bucket = pending.setdefault(seq_num, {"total": total, "size": frame_size, "parts": {}})
        bucket["parts"][index] = (_offset, payload)
        if len(bucket["parts"]) < bucket["total"]:
            return newest
        frame = _join_fragments(bucket["parts"], bucket["size"])
        del pending[seq_num]
        if frame is None:
            return newest
        # Keep a sequence header on the pipe until the camera sends its own.
        # Marking that done after one frame left ffmpeg with no picture at all.
        has_sps = b"\x00\x00\x00\x01\x67" in frame or b"\x00\x00\x01\x67" in frame
        if has_sps:
            self._sent_sps = True
        elif not self._sent_sps:
            frame = SPS_PPS + frame
        if _is_keyframe(frame):
            self._seen_key = True
            self._need_key = False
        self._offer_frame(frame)
        return newest

    def _offer_frame(self, frame: bytes) -> None:
        """Keep the UDP reader moving. Drop old frames, but keep feeding the decoder."""
        feed = getattr(self, "_feed", None)
        if feed is None:
            return
        if feed.full():
            try:
                feed.get_nowait()
            except queue.Empty:
                pass
        self._fed += 1
        try:
            feed.put_nowait(frame)
        except queue.Full:
            pass

    def _write_ffmpeg(self, proc: subprocess.Popen) -> None:
        feed = self._feed
        while self._proc is proc and proc.stdin is not None:
            try:
                frame = feed.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                proc.stdin.write(frame)
                proc.stdin.flush()
            except OSError:
                return

    def _publish(self, frame: bytes) -> None:
        self._last_jpeg = time.monotonic()
        with self._cv:
            self._frame = frame
            self._seq += 1
            self._cv.notify_all()

    def _restart_decoder(self) -> None:
        """Replace a stuck decoder. The camera stream itself keeps running."""
        ffmpeg = self._ffmpeg
        if not ffmpeg:
            return
        cmd = h264_jpeg_cmd(ffmpeg)
        creation = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            creationflags=creation,
        )
        old = self._proc
        self._proc = proc
        # Keep feeding. Waiting for a detected keyframe here dropped every
        # following frame and the preview never moved again.
        self._need_key = False
        self._seen_key = False
        self._sent_sps = False
        feed = getattr(self, "_feed", None)
        if feed is not None:
            try:
                while True:
                    feed.get_nowait()
            except queue.Empty:
                pass
        threading.Thread(target=self._read_stdout, args=(proc,), daemon=True).start()
        threading.Thread(target=self._read_stderr, args=(proc,), daemon=True).start()
        threading.Thread(target=self._write_ffmpeg, args=(proc,), daemon=True).start()
        if old is not None and old.poll() is None:
            try:
                old.kill()
            except OSError:
                pass

    def _read_stdout(self, proc: subprocess.Popen) -> None:
        buf = bytearray()
        stream = proc.stdout
        while self._proc is proc and stream is not None:
            chunk = stream.read(16384)
            if not chunk:
                break
            buf.extend(chunk)
            while True:
                start = buf.find(b"\xff\xd8")
                if start < 0:
                    if len(buf) > 2_000_000:
                        del buf[:-4]
                    break
                end = buf.find(b"\xff\xd9", start + 2)
                if end < 0:
                    if start:
                        del buf[:start]
                    if len(buf) > 4_000_000:
                        buf.clear()
                    break
                frame = bytes(buf[start : end + 2])
                del buf[: end + 2]
                self._publish(frame)
        if self._proc is proc:
            self.running = False

    def _read_stderr(self, proc: subprocess.Popen) -> None:
        stream = proc.stderr
        if stream is None:
            return
        while self._proc is proc:
            line = stream.readline()
            if not line:
                break
            text = line.decode("utf-8", "replace").strip()
            if not text:
                continue
            with self._lock:
                self._stderr.append(text)
                del self._stderr[:-12]
        if self._proc is proc:
            self.running = False


def _join_fragments(parts: dict[int, tuple[int, bytes]], frame_size: int) -> bytes | None:
    """Place each piece at its offset. Index order alone splits frames on this camera."""
    if frame_size <= 0 or frame_size > 2_000_000:
        return None
    buf = bytearray(frame_size)
    filled = 0
    for offset, payload in parts.values():
        if offset < 0 or offset >= frame_size or not payload:
            continue
        end = min(frame_size, offset + len(payload))
        buf[offset:end] = payload[: end - offset]
        filled += end - offset
    if filled < frame_size // 2:
        ordered = [payload for _index, (_offset, payload) in sorted(parts.items())]
        return b"".join(ordered) if ordered else None
    return bytes(buf)


def assemble_parts(parts: dict[int, bytes], total: int) -> bytes | None:
    """Join one camera frame. Some firmware numbers the pieces from 0, some from 1."""
    if total <= 0 or len(parts) < total:
        return None
    if all(i in parts for i in range(total)):
        order = range(total)
    elif all(i in parts for i in range(1, total + 1)):
        order = range(1, total + 1)
    else:
        return None
    return b"".join(parts[i] for i in order)


def _is_keyframe(data: bytes) -> bool:
    """True for an IDR picture or a sequence header, with either start-code length."""
    if _has_idr(data):
        return True
    for start in (b"\x00\x00\x00\x01", b"\x00\x00\x01"):
        if start + b"\x67" in data or start + b"\x65" in data:
            return True
    return False


def _has_idr(data: bytes) -> bool:
    for start in (b"\x00\x00\x00\x01", b"\x00\x00\x01"):
        pos = 0
        while True:
            found = data.find(start, pos)
            if found < 0:
                break
            nal = found + len(start)
            if nal < len(data) and (data[nal] & 0x1F) == 5:
                return True
            pos = nal
    return False

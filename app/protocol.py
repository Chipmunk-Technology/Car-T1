"""Drive packets for the WLtoys 6405C Wi-Fi camera car.

The car listens on UDP 172.16.11.1:23458. A 16-byte packet is repeated about
20 times a second. If the packets stop, the car returns to neutral.
"""

from __future__ import annotations

CAR_IP = "172.16.11.1"
CONTROL_PORT = 23458
RTSP_PATH = "/live/ch00_1"

# Published top speeds for the three driving limits.
# km/h uses these numbers as kilometers per hour.
GEAR_SPEEDS = {1: 1.7, 2: 2.5, 3: 3.0}
TOP_SPEED = GEAR_SPEEDS[3]
# One count away from the neutral byte, as a fraction of full throttle.
BYTE_STEP = 1.0 / 127.0
# A true 1.7 m/min command lands inside the car's neutral deadband, so the
# wheels never start. m/m is a crawl band above that point. Full pedal in
# Fast is still slower than full pedal in Slow on km/h.
MM_START = 0.12
MM_CAP = {1: 0.18, 2: 0.28, 3: 0.40}


def geared_throttle(mode: str, gas: float, brake: float) -> float:
    """Turn the pedals into a throttle for the selected gear.

    P and N send nothing. D uses the gas pedal to go forward. R uses that
    same pedal to go backward. The brake pedal releases the throttle. It
    does not drive the opposite way.
    """
    if mode in {"P", "N"}:
        return 0.0
    if gas <= 0.06 or brake > gas:
        return 0.0
    return -gas if mode == "R" else gas


def axis_byte(value: float) -> int:
    """Map -1..1 onto 0..255. Zero lands on 128, which is neutral."""
    value = max(-1.0, min(1.0, float(value)))
    return int(round((value + 1.0) / 2.0 * 255.0))


def build_drive_packet(
    steer: float,
    throttle: float,
    *,
    gear: int = 3,
    deadzone: float = 0.06,
    estop: bool = False,
) -> bytes:
    """Build one 16-byte drive packet.

    steer: -1 full left, +1 full right.
    throttle: -1 full reverse, +1 full forward.
    gear: 1, 2, or 3. It scales throttle to the car's published speed limits.
    """
    if estop:
        steer = 0.0
        throttle = 0.0
    else:
        if abs(steer) < deadzone:
            steer = 0.0
        if abs(throttle) < deadzone:
            throttle = 0.0
        limit = GEAR_SPEEDS[gear] / TOP_SPEED
        throttle = max(-1.0, min(1.0, throttle)) * limit

    steer_b = axis_byte(steer)
    throttle_b = axis_byte(throttle)
    trim = 0x80
    checksum = steer_b ^ throttle_b ^ trim
    return bytes(
        (
            0xCA,
            0x47,
            0xD5,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x66,
            steer_b,
            throttle_b,
            trim,
            0x00,
            0x00,
            checksum,
            0x99,
        )
    )


def build_light_packet(on: bool) -> bytes:
    """16-byte lamp packet. Command 0x67, byte 9 is 1 for on and 0 for off.

    The car keeps the last lamp command. The end checksum on this command is 0x00.
    """
    lamp = 0x01 if on else 0x00
    return bytes(
        (
            0xCA,
            0x47,
            0xD5,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x67,
            lamp,
            0x80,
            0x80,
            0x00,
            0x00,
            0x00,
            0x99,
        )
    )


def limited_throttle(throttle: float, gear: int, unit: str = "km/h", deadzone: float = 0.06) -> float:
    """Throttle fraction after the gear limit and the selected unit."""
    if abs(throttle) < deadzone:
        return 0.0
    gear = gear if gear in GEAR_SPEEDS else 1
    sign = 1.0 if throttle > 0 else -1.0
    stick = min(1.0, abs(throttle))
    if unit == "m/m":
        cap = MM_CAP[gear]
        # A light push still clears the motor. Full push reaches that gear's cap.
        amount = MM_START + (cap - MM_START) * stick
        return sign * amount
    limit = GEAR_SPEEDS[gear] / TOP_SPEED
    return sign * stick * limit


def throttle_for_byte(byte: int) -> float:
    """Throttle fraction that lands back on this drive byte."""
    return max(-1.0, min(1.0, byte / 255.0 * 2.0 - 1.0))


def pulse_throttle(target: float, residual: float) -> tuple[float, float]:
    """Send whole throttle steps whose average equals the asked speed.

    Anything the motor can follow is sent on every packet. Dropping a crawl
    back to neutral, even for one packet, makes the car stop.
    """
    if target == 0.0 or abs(target) >= MM_START:
        return target, 0.0
    residual += target
    if abs(residual) < BYTE_STEP:
        return 0.0, residual
    sign = 1 if residual > 0 else -1
    steps = int(abs(residual) / BYTE_STEP)
    steps = max(1, min(steps, 6))
    residual -= sign * steps * BYTE_STEP
    return throttle_for_byte(128 + sign * steps), residual


def commanded_speed(throttle: float, gear: int, deadzone: float = 0.06) -> float:
    """Speed implied by the throttle stick and the selected limit, in the current unit."""
    if abs(throttle) < deadzone:
        return 0.0
    magnitude = min(1.0, abs(throttle))
    gear = gear if gear in GEAR_SPEEDS else 1
    return round(magnitude * GEAR_SPEEDS[gear], 2)

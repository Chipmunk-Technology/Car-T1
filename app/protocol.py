"""Drive packets for the WLtoys 6405C Wi-Fi camera car.

The car listens on UDP 172.16.11.1:23458. A 16-byte packet is repeated about
20 times a second. If the packets stop, the car returns to neutral.
"""

from __future__ import annotations

CAR_IP = "172.16.11.1"
CONTROL_PORT = 23458
RTSP_PATH = "/live/ch00_1"

# Published top speeds for the three driving limits, in km/h.
GEAR_SPEEDS = {1: 1.7, 2: 2.5, 3: 3.0}
TOP_SPEED = GEAR_SPEEDS[3]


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
    """16-byte lamp packet. Same frame as drive, command 0x67.

    Byte 9 is 1 for on and 0 for off. The checksum is byte 9 XOR byte 10 XOR byte 11,
    the same rule the car uses on drive packets.
    """
    lamp = 0x01 if on else 0x00
    trim = 0x80
    checksum = lamp ^ trim ^ trim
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
            trim,
            trim,
            0x00,
            0x00,
            checksum,
            0x99,
        )
    )


def commanded_speed(throttle: float, gear: int, deadzone: float = 0.06) -> float:
    """Speed implied by the throttle stick and the selected limit, in km/h."""
    if abs(throttle) < deadzone:
        return 0.0
    magnitude = min(1.0, abs(throttle))
    return round(magnitude * GEAR_SPEEDS[gear], 2)

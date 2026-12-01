import unittest

from app.protocol import (
    BYTE_STEP,
    GEAR_SPEEDS,
    TOP_SPEED,
    axis_byte,
    build_drive_packet,
    build_light_packet,
    commanded_speed,
    geared_throttle,
    limited_throttle,
    pulse_throttle,
)


class PacketTests(unittest.TestCase):
    def test_neutral_matches_the_documented_idle_packet(self):
        packet = build_drive_packet(0, 0)
        self.assertEqual(packet.hex(), "ca47d500000000006680808000008099")
        self.assertEqual(len(packet), 16)
        self.assertEqual(packet[14], packet[9] ^ packet[10] ^ packet[11])

    def test_axes_and_checksum(self):
        packet = build_drive_packet(1, 1, gear=3, deadzone=0)
        self.assertEqual(packet[9], 255)
        self.assertEqual(packet[10], 255)
        self.assertEqual(packet[14], 255 ^ 255 ^ 0x80)
        self.assertEqual(packet[15], 0x99)

    def test_deadzone_and_estop_are_neutral(self):
        self.assertEqual(build_drive_packet(0.05, -0.05), build_drive_packet(0, 0))
        self.assertEqual(build_drive_packet(1, 1, estop=True), build_drive_packet(0, 0))

    def test_low_gear_reduces_full_throttle(self):
        low = build_drive_packet(0, 1, gear=1, deadzone=0)
        high = build_drive_packet(0, 1, gear=3, deadzone=0)
        self.assertLess(low[10], high[10])
        self.assertEqual(high[10], 255)
        expected = axis_byte(GEAR_SPEEDS[1] / TOP_SPEED)
        self.assertEqual(low[10], expected)

    def test_commanded_speed_uses_the_published_limits(self):
        self.assertEqual(commanded_speed(1, 1), 1.7)
        self.assertEqual(commanded_speed(0.5, 2), 1.25)
        self.assertEqual(commanded_speed(0.02, 3), 0.0)

    def test_light_packet_turns_the_lamps_on_and_off(self):
        on = build_light_packet(True)
        off = build_light_packet(False)
        self.assertEqual(on.hex(), "ca47d500000000006701808000000099")
        self.assertEqual(off.hex(), "ca47d500000000006700808000000099")
        self.assertEqual(on[8], 0x67)
        self.assertEqual(on[9], 0x01)
        self.assertEqual(off[9], 0x00)

    def test_center_byte_is_128(self):
        self.assertEqual(axis_byte(0), 128)
        self.assertEqual(axis_byte(-1), 0)
        self.assertEqual(axis_byte(1), 255)

    def test_meters_per_minute_move_from_slow_to_fast(self):
        slow = limited_throttle(1, 1, "m/m", deadzone=0)
        cruise = limited_throttle(1, 2, "m/m", deadzone=0)
        fast = limited_throttle(1, 3, "m/m", deadzone=0)
        kmh_slow = limited_throttle(1, 1, "km/h", deadzone=0)
        self.assertLess(slow, cruise)
        self.assertLess(cruise, fast)
        self.assertLess(fast, kmh_slow)
        packets = [
            build_drive_packet(0, speed, gear=3, deadzone=0)[10]
            for speed in (slow, cruise, fast)
        ]
        self.assertLess(128, packets[0])
        self.assertLess(packets[0], packets[1])
        self.assertLess(packets[1], packets[2])
        self.assertLess(packets[2], build_drive_packet(0, kmh_slow, gear=3, deadzone=0)[10])
        # A light pedal still clears neutral, and the three caps stay in order.
        light = [limited_throttle(0.2, gear, "m/m", deadzone=0) for gear in (1, 2, 3)]
        self.assertGreater(build_drive_packet(0, light[0], gear=3, deadzone=0)[10], 128)
        self.assertLess(light[0], light[1])
        self.assertLess(light[1], light[2])

    def test_minute_commands_are_not_rounded_back_to_neutral(self):
        for gear in (1, 2, 3):
            target = limited_throttle(1, gear, "m/m", deadzone=0)
            pulse, residual = pulse_throttle(target, 0.0)
            self.assertEqual(residual, 0.0)
            self.assertAlmostEqual(pulse, target)
            packet = build_drive_packet(0, pulse, gear=3, deadzone=0)
            self.assertGreater(packet[10], 128)


class GearTests(unittest.TestCase):
    def test_park_and_neutral_do_not_move(self):
        self.assertEqual(geared_throttle("P", 1, 0), 0.0)
        self.assertEqual(geared_throttle("N", 1, 0), 0.0)

    def test_drive_uses_the_gas_pedal_forward_only(self):
        self.assertAlmostEqual(geared_throttle("D", 0.6, 0.1), 0.6)
        self.assertEqual(geared_throttle("D", 0.2, 0.8), 0.0)

    def test_reverse_uses_the_same_pedal_backward(self):
        self.assertAlmostEqual(geared_throttle("R", 0.6, 0.1), -0.6)
        self.assertEqual(geared_throttle("R", 0.2, 0.8), 0.0)


if __name__ == "__main__":
    unittest.main()

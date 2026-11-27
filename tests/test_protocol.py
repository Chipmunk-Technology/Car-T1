import unittest

from app.protocol import (
    GEAR_SPEEDS,
    TOP_SPEED,
    axis_byte,
    build_drive_packet,
    build_light_packet,
    commanded_speed,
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

    def test_light_packet_uses_the_drive_checksum(self):
        on = build_light_packet(True)
        off = build_light_packet(False)
        self.assertEqual(on.hex(), "ca47d500000000006701808000000199")
        self.assertEqual(off.hex(), "ca47d500000000006700808000000099")
        self.assertEqual(on[14], on[9] ^ on[10] ^ on[11])
        self.assertEqual(off[14], off[9] ^ off[10] ^ off[11])

    def test_center_byte_is_128(self):
        self.assertEqual(axis_byte(0), 128)
        self.assertEqual(axis_byte(-1), 0)
        self.assertEqual(axis_byte(1), 255)


if __name__ == "__main__":
    unittest.main()

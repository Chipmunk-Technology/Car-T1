import unittest

from app.server import (
    _auth_packet,
    _bluetooth_drive,
    _carbroad_packet,
    _car_link_preset,
    _pairing_packet,
    _reply_record,
    _valid_pair_reply,
)

try:
    import winsdk  # noqa: F401
except ImportError:
    winsdk = None


@unittest.skipUnless(winsdk is not None, "winsdk is Windows-only")
class CarLinkPresetTests(unittest.TestCase):
    def test_power_preset_is_rewritten_to_the_cars_interval(self):
        preset = _car_link_preset()
        self.assertIsNotNone(preset)
        self.assertEqual(int(preset.min_connection_interval), 16)
        self.assertEqual(int(preset.max_connection_interval), 32)
        self.assertEqual(int(preset.link_timeout), 300)

    def test_each_request_gets_its_own_preset(self):
        first = _car_link_preset()
        second = _car_link_preset()
        self.assertIsNot(first, second)
        self.assertEqual(int(second.min_connection_interval), 16)
        self.assertEqual(int(second.max_connection_interval), 32)


class GattPacketTests(unittest.TestCase):
    def test_auth_is_six_zeros(self):
        self.assertEqual(_auth_packet(), bytes(6))

    def test_drive_is_ten_bytes_on_fff2(self):
        packet = _bluetooth_drive(0, 1, 3, False, False, 7)
        self.assertEqual(len(packet), 10)
        self.assertEqual(packet[0], 0x01)
        self.assertEqual(packet[1], 0x64)
        self.assertEqual(packet[2], 0x01)
        self.assertEqual(packet[3], 0x64)
        self.assertEqual(packet[6], 7)

    def test_stop_packet_is_neutral(self):
        packet = _bluetooth_drive(0, 0, 1, False, True, 1)
        self.assertEqual(packet, bytes((0, 0, 0, 0x64, 0, 0, 1, 0, 0, 0)))

    def test_pairing_checksum(self):
        packet = _pairing_packet()
        self.assertEqual(len(packet), 19)
        self.assertEqual(packet[:2], b"\x04\x06")
        self.assertEqual(packet[18], 0xEB)

    def test_carbroad_embeds_stick_and_car_id(self):
        stick = _bluetooth_drive(0, 1, 3, False, False, 9)
        packet = _carbroad_packet(b"\x11\x22\x33", stick)
        self.assertEqual(packet[:2], b"\x04\x07")
        self.assertEqual(packet[2:5], b"\x11\x22\x33")
        self.assertEqual(packet[8:18], stick)

    def test_pair_reply_shape(self):
        good = bytearray(12)
        good[0] = 0x16
        good[4] = 4
        good[5] = 0x0A
        self.assertTrue(_valid_pair_reply(bytes(good)))
        self.assertFalse(_valid_pair_reply(b"\x00" * 12))

    def test_reply_record_restores_the_bytes_windows_strips(self):
        # Car answers with company id 0 and a 19-byte frame: 04 0A, car id, machine id.
        frame = bytes((4, 0x0A, 0x11, 0x22, 0x33)) + bytes(14)
        record = _reply_record(0, frame)
        self.assertEqual(record[0], 0x16)
        self.assertTrue(_valid_pair_reply(record))
        self.assertEqual(record[6:9], b"\x11\x22\x33")

    def test_reverse_uses_the_same_speed_range_as_forward(self):
        packet = _bluetooth_drive(0, -1, 3, False, False, 1)
        self.assertEqual(packet[0], 0x02)
        self.assertEqual(packet[1], 0x64)
        self.assertEqual(packet[2], 0x00)

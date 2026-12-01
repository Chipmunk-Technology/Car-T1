import unittest

from app.stream import _is_keyframe, assemble_parts, h264_jpeg_cmd


class StreamTests(unittest.TestCase):
    def test_parts_numbered_from_zero_or_one(self):
        self.assertEqual(assemble_parts({0: b"aa", 1: b"bb"}, 2), b"aabb")
        self.assertEqual(assemble_parts({1: b"aa", 2: b"bb"}, 2), b"aabb")
        self.assertIsNone(assemble_parts({1: b"aa"}, 2))

    def test_decoder_probes_enough_of_a_live_pipe(self):
        cmd = h264_jpeg_cmd("ffmpeg")
        probesize = int(cmd[cmd.index("-probesize") + 1])
        self.assertGreaterEqual(probesize, 65536)
        self.assertEqual(cmd[cmd.index("-framerate") + 1], "20")
        self.assertEqual(cmd[cmd.index("-fps_mode") + 1], "passthrough")
        self.assertLess(cmd.index("-i"), cmd.index("-flush_packets"))

    def test_keyframe_accepts_short_and_long_start_codes(self):
        self.assertTrue(_is_keyframe(b"\x00\x00\x00\x01\x65\x88"))
        self.assertTrue(_is_keyframe(b"\x00\x00\x01\x67\x42"))
        self.assertFalse(_is_keyframe(b"\x00\x00\x00\x01\x41\x9a"))


if __name__ == "__main__":
    unittest.main()

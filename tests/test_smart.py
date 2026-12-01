import unittest
from io import BytesIO

from PIL import Image

from app.autopilot import heading_drift, straight_hold


def _jpeg(offset: int) -> bytes:
    width, height = 64, 36
    pixels = []
    for _y in range(height):
        for x in range(width):
            pixels.append(240 if ((x + offset) // 4) % 2 == 0 else 20)
    image = Image.new("L", (width, height))
    image.putdata(pixels)
    buffer = BytesIO()
    image.save(buffer, format="JPEG", quality=95)
    return buffer.getvalue()


class StraightLineTests(unittest.TestCase):
    def test_identical_view_is_centered(self):
        frame = _jpeg(0)
        _shift, pixels, lost = heading_drift(frame, None)
        shift, _pixels, lost = heading_drift(frame, pixels)
        self.assertFalse(lost)
        self.assertLess(abs(shift), 0.06)

    def test_picture_sliding_right_is_a_positive_shift(self):
        _shift, reference, _lost = heading_drift(_jpeg(0), None)
        shift, _pixels, lost = heading_drift(_jpeg(4), reference)
        self.assertFalse(lost)
        self.assertGreater(shift, 0.3)

    def test_forward_drift_steers_back_and_remembers_the_pull(self):
        result = straight_hold(0.0, 0.0, shift=0.4, lost=False, rolling=True, reversing=False, driver_steer=0.0)
        self.assertGreater(result["bias"], 0.2)
        self.assertGreater(result["heading"], 0.3)
        self.assertGreater(result["trim"], 0.0)
        self.assertIn("right", result["note"])

    def test_reverse_uses_the_opposite_correction(self):
        result = straight_hold(0.0, 0.0, shift=0.4, lost=False, rolling=True, reversing=True, driver_steer=0.0)
        self.assertLess(result["bias"], -0.2)
        self.assertGreater(result["heading"], 0.3)
        self.assertIn("left", result["note"])

    def test_a_continued_slide_builds_a_stronger_correction(self):
        trim = 0.0
        heading = 0.0
        result = None
        for _ in range(6):
            result = straight_hold(
                trim, heading, shift=0.15, lost=False, rolling=True, reversing=False, driver_steer=0.0,
            )
            trim = result["trim"]
            heading = result["heading"]
        self.assertGreater(heading, 0.8)
        self.assertGreater(result["bias"], 0.5)

    def test_a_stop_keeps_the_offset_and_does_not_steer(self):
        result = straight_hold(0.31, 0.4, shift=0.8, lost=False, rolling=False, reversing=False, driver_steer=0.0)
        self.assertAlmostEqual(result["trim"], 0.31)
        self.assertAlmostEqual(result["heading"], 0.4)
        self.assertEqual(result["bias"], 0.0)
        self.assertIn("as soon as you move", result["note"])

    def test_a_deliberate_turn_does_not_change_the_offset(self):
        result = straight_hold(0.25, 0.0, shift=0.9, lost=False, rolling=True, reversing=False, driver_steer=0.6)
        self.assertAlmostEqual(result["trim"], 0.25)
        self.assertAlmostEqual(result["heading"], 0.0)
        self.assertAlmostEqual(result["bias"], 0.25)
        self.assertIn("wheel centers", result["note"])

    def test_a_lost_picture_holds_the_offset(self):
        result = straight_hold(0.22, 0.0, shift=1.0, lost=True, rolling=True, reversing=False, driver_steer=0.0)
        self.assertAlmostEqual(result["trim"], 0.22)
        self.assertAlmostEqual(result["heading"], 0.0)
        self.assertAlmostEqual(result["bias"], 0.22)
        self.assertFalse(result["refresh"])

    def test_a_straight_view_keeps_the_offset(self):
        trim = 0.18
        heading = 0.0
        result = None
        for _ in range(4):
            result = straight_hold(
                trim, heading, shift=0.0, lost=False, rolling=True, reversing=False, driver_steer=0.0,
            )
            trim = result["trim"]
            heading = result["heading"]
        self.assertIsNotNone(result)
        self.assertAlmostEqual(trim, 0.18)
        self.assertAlmostEqual(heading, 0.0)
        self.assertIn("Straight line", result["note"])


if __name__ == "__main__":
    unittest.main()

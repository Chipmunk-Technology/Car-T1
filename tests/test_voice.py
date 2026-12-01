import unittest

from app.voice import answer, skill_for


class VoiceSkillTests(unittest.TestCase):
    def test_drive_words_map_to_skills(self):
        self.assertEqual(skill_for("please go forward"), "forward")
        self.assertEqual(skill_for("前进"), "forward")
        self.assertEqual(skill_for("stop the car"), "stop")
        self.assertEqual(skill_for("turn left"), "left")
        self.assertEqual(skill_for("lights off"), "lights-off")

    def test_stop_wins_over_go(self):
        self.assertEqual(skill_for("stop going"), "stop")

    def test_unlinked_drive_is_spoken_and_not_acted(self):
        reply = answer("go forward", {"model": "RCCar", "linked": False, "reason": "Press Connect car."})
        self.assertEqual(reply["skill"], "forward")
        self.assertFalse(reply["act"])
        self.assertIn("not connected", reply["say"])

    def test_status_uses_the_live_reason(self):
        reply = answer("status", {"model": "RCCar", "linked": True, "reason": "Hold W to drive."})
        self.assertEqual(reply["skill"], "status")
        self.assertIn("connected", reply["say"])
        self.assertIn("Hold W", reply["say"])

    def test_cursor_models_stay_empty_without_a_key(self):
        from app import voice

        if voice.cursor_key():
            self.skipTest("a Cursor key is already configured")
        info = voice.cursor_models()
        self.assertFalse(info["connected"])
        self.assertEqual(info["models"], [])

    def test_unknown_offers_the_skill_list(self):
        reply = answer("tell me a joke", {"model": "RCCar", "linked": True})
        self.assertEqual(reply["skill"], "unknown")
        self.assertIn("drive", reply["say"])

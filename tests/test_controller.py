import unittest
from unittest.mock import patch
from halo_web import Controller


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.ctrl = Controller()

    def test_commands_require_connection(self):
        with self.assertRaisesRegex(ValueError, "Connect"):
            self.ctrl.action({"action": "state", "state": "BUSY"})

    def test_port_validation(self):
        with patch("halo_web.p.ports", return_value=["/dev/cu.usbmodem123"]):
            with self.assertRaisesRegex(ValueError, "detected"):
                self.ctrl.action({"action": "connect", "port": "/dev/cu.unknown"})

    def test_custom_config_then_state(self):
        self.ctrl.connected = True
        self.ctrl.action({"action": "effect", "state": "BUSY", "effect": "solid",
                          "color": "#0066ff", "speed": "medium"})
        config, state = self.ctrl.commands.get_nowait()
        self.assertEqual(state, "BUSY")
        self.assertIn("LC:1,1,0,102,255,0,0,0;", config)
        self.assertEqual(config.count("LC:"), 6)
        self.assertEqual(self.ctrl.snapshot()["effects"]["BUSY"][0], "solid")

    def test_invalid_command_not_queued(self):
        self.ctrl.connected = True
        with self.assertRaises(ValueError):
            self.ctrl.action({"action": "state", "state": "FIRMWARE_UPDATE"})
        self.assertTrue(self.ctrl.commands.empty())

    def test_card_stages_include_lighting_and_distinct_sounds(self):
        self.ctrl.connected = True
        cases = [
            ("ready", "IDLE", "SOUND:OFF:once"),
            ("reading", "BUSY", "SOUND:OFF:once"),
            ("success", "SUCCESS", "SOUND:OK:once"),
            ("failed", "ERROR", "SOUND:ALERT:once"),
        ]
        for stage, state, sound in cases:
            with self.subTest(stage=stage):
                self.ctrl.action({"action": "card", "stage": stage})
                batch = self.ctrl.commands.get_nowait()
                self.assertIn("LC:0,1,0,102,255,0,0,0;", batch[0])
                self.assertIn("LC:1,2,255,212,0,400,200,200;", batch[0])
                self.assertIn("LC:2,1,0,255,0,0,0,0;", batch[0])
                self.assertIn("LC:4,2,255,0,0,400,200,200;", batch[0])
                if stage in ("success", "failed"):
                    self.assertEqual(batch[1:], ["BUZZER:ON", state, sound])
                else:
                    self.assertEqual(batch[1:], [sound, state])
                self.assertEqual(self.ctrl.snapshot()["card_stage"], stage)

    def test_card_demo_preserves_and_restores_normal_profile(self):
        self.ctrl.connected = True
        self.ctrl.effects["BUSY"] = ("breathe", "#abcdef", "slow")
        original = dict(self.ctrl.effects)
        self.ctrl.action({"action": "card", "stage": "reading"})
        self.ctrl.commands.get_nowait()
        self.assertEqual(self.ctrl.effects, original)
        self.ctrl.action({"action": "state", "state": "BUSY"})
        config, state = self.ctrl.commands.get_nowait()
        self.assertIn("LC:1,3,171,205,239,4000,0,0;", config)
        self.assertEqual(state, "BUSY")
        self.assertIsNone(self.ctrl.snapshot()["card_stage"])

    def test_card_invalid_or_disconnected(self):
        with self.assertRaisesRegex(ValueError, "Connect"):
            self.ctrl.action({"action": "card", "stage": "ready"})
        self.ctrl.connected = True
        with self.assertRaisesRegex(ValueError, "Invalid"):
            self.ctrl.action({"action": "card", "stage": "invalid"})
        self.assertTrue(self.ctrl.commands.empty())

    @patch("halo_web.time.monotonic")
    def test_failed_card_auto_resets_after_five_seconds(self, clock):
        self.ctrl.connected = True
        clock.return_value = 100
        self.ctrl.action({"action": "card", "stage": "failed"})
        self.ctrl.commands.get_nowait()
        clock.return_value = 104.99
        self.ctrl._reset_failed_card_if_due()
        self.assertTrue(self.ctrl.commands.empty())
        clock.return_value = 105
        self.ctrl._reset_failed_card_if_due()
        self.assertEqual(self.ctrl.commands.get_nowait()[1:], ["SOUND:OFF:once", "IDLE"])
        self.assertEqual(self.ctrl.snapshot()["card_stage"], "ready")
        self.ctrl._reset_failed_card_if_due()
        self.assertTrue(self.ctrl.commands.empty())

    @patch("halo_web.time.monotonic")
    def test_failed_card_reset_cancels_when_new_stage_selected(self, clock):
        self.ctrl.connected = True
        clock.return_value = 10
        self.ctrl.action({"action": "card", "stage": "failed"})
        self.ctrl.commands.get_nowait()
        clock.return_value = 12
        self.ctrl.action({"action": "card", "stage": "reading"})
        self.ctrl.commands.get_nowait()
        clock.return_value = 16
        self.ctrl._reset_failed_card_if_due()
        self.assertTrue(self.ctrl.commands.empty())
        self.assertEqual(self.ctrl.snapshot()["card_stage"], "reading")

    @patch("halo_web.time.monotonic")
    def test_repeated_failure_restarts_delay(self, clock):
        self.ctrl.connected = True
        clock.return_value = 20
        self.ctrl.action({"action": "card", "stage": "failed"})
        self.ctrl.commands.get_nowait()
        clock.return_value = 23
        self.ctrl.action({"action": "card", "stage": "failed"})
        self.ctrl.commands.get_nowait()
        clock.return_value = 25
        self.ctrl._reset_failed_card_if_due()
        self.assertTrue(self.ctrl.commands.empty())
        clock.return_value = 28
        self.ctrl._reset_failed_card_if_due()
        self.assertEqual(self.ctrl.commands.get_nowait()[-1], "IDLE")

    @patch("halo_web.time.monotonic")
    def test_ordinary_state_cancels_failed_reset(self, clock):
        self.ctrl.connected = True
        clock.return_value = 0
        self.ctrl.action({"action": "card", "stage": "failed"})
        self.ctrl.commands.get_nowait()
        self.ctrl.action({"action": "state", "state": "OFF"})
        self.ctrl.commands.get_nowait()
        clock.return_value = 10
        self.ctrl._reset_failed_card_if_due()
        self.assertTrue(self.ctrl.commands.empty())
        self.assertIsNone(self.ctrl.snapshot()["card_stage"])

    def test_settings_log(self):
        self.ctrl.record("RX", "SETTINGS:BUZZER:ON,BUZZER_VOLUME:50")
        self.assertEqual(self.ctrl.snapshot()["settings"]["BUZZER_VOLUME"], "50")


if __name__ == "__main__":
    unittest.main()

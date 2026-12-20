import unittest
import halo_protocol as p


class FakePort:
    def __init__(self, chunks=()):
        self.chunks = list(chunks)
        self.writes = []

    def write(self, data):
        self.writes.append(data)

    def read(self):
        return self.chunks.pop(0) if self.chunks else b""


class ProtocolTests(unittest.TestCase):
    def test_default_profile(self):
        self.assertEqual(p.light_config(p.default_effects()),
                         "LC:0,0,0,255,0,0,0,0;LC:1,0,255,212,0,0,0,0;"
                         "LC:2,0,0,255,0,0,0,0;LC:3,0,255,212,0,0,0,0;"
                         "LC:4,0,255,0,0,0,0,0;LC:5,0,0,0,0,0,0,0;")

    def test_custom_profile(self):
        effects = p.default_effects()
        effects["BUSY"] = ("blink", "#123456", "fast")
        effects["SUCCESS"] = ("breathe", "#abcdef", "slow")
        effects["WAIT_CONFIRM"] = ("solid", "#0000FF", "medium")
        effects["ERROR"] = ("off", "#FF0000", "medium")
        line = p.light_config(effects)
        self.assertIn("LC:1,2,18,52,86,400,200,200;", line)
        self.assertIn("LC:2,3,171,205,239,4000,0,0;", line)
        self.assertIn("LC:3,1,0,0,255,0,0,0;", line)
        self.assertIn("LC:4,4,255,0,0,0,0,0;", line)
        self.assertTrue(line.endswith(";"))

    def test_validation(self):
        with self.assertRaises(ValueError):
            p.light_config({})
        with self.assertRaises(ValueError):
            p.brightness(301)
        with self.assertRaises(ValueError):
            p.volume(-1)
        with self.assertRaises(ValueError):
            p.sound("UNKNOWN")
        with self.assertRaises(ValueError):
            p.encode("HELLO\nOFF")

    def test_wire_commands(self):
        self.assertEqual(p.encode(p.brightness(300)), b"BRIGHTNESS_LEVEL:300\n")
        self.assertEqual(p.encode(p.volume(50)), b"BUZZER_VOLUME:50\n")
        self.assertEqual(p.encode(p.sound("UP")), b"SOUND:UP:once\n")
        self.assertEqual(p.encode("BUSY"), b"BUSY\n")

    def test_split_response(self):
        port = FakePort([b"HEL", b"LO:OK\r\nSTATUS:BUSY\nSET", b"TINGS:BUZZER:ON\n"])
        log = []
        halo = p.Halo(port, lambda *args: log.append(args))
        halo.handshake(settle=0)
        self.assertEqual(port.writes, [b"HELLO\n"])
        self.assertEqual(halo.poll(), ["SETTINGS:BUZZER:ON"])
        self.assertIn(("RX", "STATUS:BUSY"), log)

    def test_no_handshake(self):
        halo = p.Halo(FakePort([b"unrelated\n"]))
        with self.assertRaises(TimeoutError):
            halo.handshake(timeout=.05, settle=0)

    def test_settings(self):
        self.assertEqual(p.parse_settings("SETTINGS:BRIGHTNESS_LEVEL:90,BUZZER:ON,BUZZER_VOLUME:60"),
                         {"BRIGHTNESS_LEVEL": "90", "BUZZER": "ON", "BUZZER_VOLUME": "60"})
        self.assertEqual(p.parse_settings("STATUS:BUSY"), {})


if __name__ == "__main__":
    unittest.main()

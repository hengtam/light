"""Standalone AgentCore Halo v2.5.2 USB CDC / Bluetooth SPP protocol and serial transport."""
import glob
import os
import re
import time

STATES = ("IDLE", "BUSY", "SUCCESS", "WAIT_CONFIRM", "ERROR", "OFF")
EFFECTS = ("default", "solid", "blink", "breathe", "off")
SPEEDS = ("slow", "medium", "fast")
COLORS = ("#00FF00", "#FFD400", "#00FF00", "#FFD400", "#FF0000", "#000000")
SOUNDS = ("OFF", "CLASSIC", "UP", "DOWN", "OK", "ALERT", "SOFT", "CHIME", "POP", "DONE",
          "MELODY_RISE", "MELODY_HAPPY", "MELODY_CALM", "MELODY_READY", "MELODY_ODE",
          "MELODY_FRERE", "MELODY_ARCADE", "MELODY_LEVELUP", "MELODY_COIN",
          "MELODY_FANFARE", "MELODY_TWINKLE", "MELODY_SCALE", "MELODY_MINUET",
          "MELODY_TURKISH", "MELODY_FUR_ELISE", "MELODY_ARCADE2", "MELODY_JUMP",
          "MELODY_STAGE", "MELODY_BONUS", "MELODY_GAMEOVER", "MELODY_PUZZLE", "MELODY_CHIPTUNE")
BLINK = dict(zip(SPEEDS, (1000, 500, 200)))
BREATHE = dict(zip(SPEEDS, (4000, 2400, 1200)))


def default_effects():
    return {state: ("default", color, "medium") for state, color in zip(STATES, COLORS)}


def light_config(effects):
    """Encode all six states in one LC line (including trailing semicolon)."""
    if set(effects) != set(STATES):
        raise ValueError("All six state configurations are required")
    parts = []
    for idx, state in enumerate(STATES):
        effect, color, speed = effects[state]
        if effect not in EFFECTS or speed not in SPEEDS or not re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
            raise ValueError("Invalid effect, speed or RGB color")
        r, g, b = (int(color[i:i+2], 16) for i in (1, 3, 5))
        on = off = BLINK[speed] if effect == "blink" else 0
        period = on + off if effect == "blink" else BREATHE[speed] if effect == "breathe" else 0
        parts.append(f"LC:{idx},{EFFECTS.index(effect)},{r},{g},{b},{period},{on},{off};")
    return "".join(parts)


def brightness(level):
    if not isinstance(level, int) or not 0 <= level <= 300:
        raise ValueError("Brightness level must be 0–300")
    return f"BRIGHTNESS_LEVEL:{level}"


def volume(percent):
    if not isinstance(percent, int) or not 0 <= percent <= 100:
        raise ValueError("Volume must be 0–100")
    return f"BUZZER_VOLUME:{percent}"


def sound(name, mode="once"):
    if name not in SOUNDS or mode not in ("once", "loop"):
        raise ValueError("Invalid sound or mode")
    return f"SOUND:{name}:{mode}"


def encode(line):
    if not line or "\n" in line or "\r" in line:
        raise ValueError("Expected a single nonempty command")
    return (line + "\n").encode("ascii")


def parse_settings(line):
    if not line.startswith("SETTINGS:"):
        return {}
    return {k.strip().upper(): v.strip() for field in line[9:].split(",")
            for k, sep, v in [field.partition(":")] if sep}


BLUETOOTH_NAME_HINTS = ("agentcore", "halo")


def _darwin_ports():
    """USB CDC ports plus paired Bluetooth SPP serial devices on macOS."""
    patterns = ("/dev/cu.usbmodem*", "/dev/cu.usbserial*", "/dev/cu.wchusbserial*",
                "/dev/cu.SLAB_USBtoUART*")
    found = {path for pattern in patterns for path in glob.glob(pattern)}
    # macOS exposes paired Bluetooth serial devices as /dev/cu.<device-name>.
    # The light defaults to AgentCore-Halo; also match common renames.
    found.update(path for path in glob.glob("/dev/cu.*")
                 if any(hint in os.path.basename(path).lower()
                        for hint in BLUETOOTH_NAME_HINTS))
    return sorted(found)


def _linux_ports():
    """USB CDC ports plus BlueZ RFCOMM Bluetooth serial devices on Linux."""
    patterns = ("/dev/ttyACM*", "/dev/ttyUSB*", "/dev/rfcomm*")
    return sorted({path for pattern in patterns for path in glob.glob(pattern)})


def _windows_port_candidate(port):
    """True for USB serial ports and Bluetooth SPP virtual COM ports."""
    if getattr(port, "vid", None) is not None:
        return True
    hwid = str(getattr(port, "hwid", "") or "").upper()
    description = str(getattr(port, "description", "") or "").upper()
    return "BTHENUM" in hwid or "BLUETOOTH" in description


def is_bluetooth_port(path):
    name = os.path.basename(path).lower()
    if name.startswith("rfcomm"):
        return True
    return any(hint in name for hint in BLUETOOTH_NAME_HINTS)


def open_port(path):
    """Open a USB serial or Bluetooth SPP port."""
    if os.name != "nt" and os.uname().sysname == "Darwin" and is_bluetooth_port(path):
        from halo_mac_bt import MacBluetoothPort
        return MacBluetoothPort(path)
    return SerialPort(path)


def ports():
    """Detect USB and Bluetooth serial ports; never open or probe devices during scanning."""
    if os.name == "nt":
        try:
            from serial.tools import list_ports
        except ImportError as exc:
            raise RuntimeError("Windows requires pyserial: python -m pip install pyserial") from exc
        return [port.device for port in list_ports.comports()
                if _windows_port_candidate(port)]
    if os.uname().sysname == "Darwin":
        return _darwin_ports()
    return _linux_ports()


class SerialPort:
    """No third-party package on macOS/Linux; pyserial fallback on Windows."""
    def __init__(self, path):
        self.fd = None
        self.serial = None
        if os.name == "nt":
            import serial
            self.serial = serial.Serial(path, 115200, timeout=0, write_timeout=2)
            try:
                self.serial.dtr = True
                self.serial.rts = False
            except Exception:
                self.close()
                raise
            return
        import fcntl
        import struct
        import termios
        import tty
        fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        self.fd = fd
        try:
            fcntl.ioctl(fd, termios.TIOCEXCL)
            tty.setraw(fd)
            attrs = termios.tcgetattr(fd)
            attrs[4] = attrs[5] = termios.B115200
            attrs[2] &= ~(termios.CSIZE | termios.PARENB | termios.CSTOPB |
                          getattr(termios, "CRTSCTS", 0))
            attrs[2] |= termios.CS8 | termios.CLOCAL | termios.CREAD
            termios.tcsetattr(fd, termios.TCSANOW, attrs)
            for op, bit in ((termios.TIOCMBIS, termios.TIOCM_DTR),
                            (termios.TIOCMBIC, termios.TIOCM_RTS)):
                try:
                    fcntl.ioctl(fd, op, struct.pack("i", bit))
                except OSError:
                    pass  # Some CDC adapters do not implement modem control.
        except BaseException:
            self.close()
            raise

    def write(self, data):
        if self.serial is not None:
            if self.serial.write(data) != len(data):
                raise OSError("Incomplete serial write")
            return
        import select
        deadline = time.monotonic() + 2
        while data:
            if not select.select([], [self.fd], [], max(0, deadline-time.monotonic()))[1]:
                raise TimeoutError("Serial write timed out")
            try:
                data = data[os.write(self.fd, data):]
            except BlockingIOError:
                pass
            if data and time.monotonic() >= deadline:
                raise TimeoutError("Serial write timed out")

    def read(self):
        if self.serial is not None:
            return self.serial.read(4096)
        import select
        if not select.select([self.fd], [], [], 0)[0]:
            return b""
        try:
            data = os.read(self.fd, 4096)
        except BlockingIOError:
            return b""
        if not data:
            raise OSError("USB device disconnected")
        return data

    def close(self):
        if self.serial is not None:
            self.serial.close()
            self.serial = None
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


class Halo:
    def __init__(self, port, log=lambda direction, line: None):
        self.port = port
        self.log = log
        self.buffer = b""

    def send(self, line):
        self.port.write(encode(line))
        self.log("TX", line)

    def poll(self):
        self.buffer += self.port.read()
        lines = []
        while b"\n" in self.buffer:
            raw, self.buffer = self.buffer.split(b"\n", 1)
            line = raw.decode("utf-8", "replace").strip()
            if line:
                self.log("RX", line)
                lines.append(line)
        if len(self.buffer) > 16384:
            self.buffer = b""
            raise OSError("Unexpected non-line serial response")
        return lines

    def handshake(self, timeout=3.0, settle=1.5):
        time.sleep(settle)
        self.send("HELLO")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if any("HELLO:OK" in line for line in self.poll()):
                return
            time.sleep(0.03)
        raise TimeoutError("No HELLO:OK received; check USB cable, device and selected port")

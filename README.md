# Halo USB Light — standalone Python control panel

Control the AgentCore Halo RGB status light directly over USB, without running or installing AgentCoreHalo, a background service, AI hooks or Rosetta. The supplied `util/` directory was examined statically and has not been modified.

## Run on macOS

Plug in the light with a **data-capable** USB cable, switch it to USB mode if necessary, and close any other serial utility. In Terminal:

```sh
cd /Users/hengtam/work/light
python3 halo_panel.py
```

Select the USB port and click **Connect**. On the inspected Mac the matching device was `/dev/cu.usbmodem1201` (Jieli Technology, VID/PID 4C4A:4155). The port name can change after unplugging.

No pip packages are needed on macOS/Linux. The panel opens in your default browser and runs a local-only HTTP server. No Tkinter is required. Press Ctrl+C in Terminal to stop the panel. Linux may require serial-device permissions. Windows additionally requires `python -m pip install pyserial`.

## Card reader simulation

The **Card reader simulation** section is designed for a live demonstration to a user. Connect Halo, then click each event manually:

| Button | USB light | Sound |
|---|---|---|
| Ready / Reset | Blue steady | Stop sound |
| Place card / Reading | Yellow fast blink | Stop sound |
| Read successful | Green steady | OK (confirmation tone), once |
| Read failed | Red fast blink | ALERT (warning tone), once |

A result enables the buzzer and uses the current device volume (set volume above zero). The firmware normally returns SUCCESS to IDLE after five seconds; the on-screen indicator records the **last simulated event**, not a continuously verified device state. Failed reads reset automatically after five seconds: the Python serial worker stops the sound, sends IDLE (blue), and updates the panel to Ready. Selecting another card stage or ordinary light state cancels the pending reset; selecting Failed again restarts the five-second timer. Ready / Reset can be clicked at any time to start the next demonstration. This is a manual simulation, not an integration with an actual card reader. Demo light effects use a separate profile; ordinary state and custom-light actions restore the usual profile.

## Controls

- **Device states:** send the six firmware states directly. The UI does not emulate firmware animations.
- **Custom effect:** choose a state, RGB color, effect and speed; click Apply & show. The panel sends a full six-state RAM profile (other states start with defaults; edits are retained while the panel is open). Restore default effects resets that profile. BUSY is suitable for a continuous custom display; SUCCESS normally reverts to IDLE after five seconds, and IDLE may auto-off after ten minutes.
- **Brightness & sound:** read the current device preferences at connection, change the 0–300 brightness level, 0–100 volume, enable/disable buzzer, and preview or stop a sound. These hardware settings may persist on the device; nothing is changed automatically upon connection.
- **USB traffic:** inspect outgoing commands and incoming firmware messages. Read settings/status is a non-mutating query.
- Disconnect only releases the serial port; use OFF first if you want the light turned off. The firmware may have its own behavior on disconnect.

## Read-only diagnostics (no GUI)

```sh
python3 halo_panel.py --list
python3 halo_panel.py --query --port /dev/cu.usbmodem1201
python3 -m unittest discover -s tests -v
```

Connection requires `HELLO:OK`; the panel will not send lighting or audio commands before this confirmation. If the device does not answer, check the cable, selected port and competing software. The panel intentionally does not implement firmware updates, Bluetooth, AI hooks or device name changes.

## Protocol analysis

Sources: [Quick start](https://abc.buildfpga.com/halo/index.html), [Advanced guide](https://abc.buildfpga.com/halo/advanced-guide.html), and local macOS v2.5.2 executable under `util/AgentCoreHalo-mac-v2.5.2/AgentCoreHalo.app/Contents/MacOS/AgentCoreHalo`. That binary contains a PyInstaller archive (Python 3.8). Its embedded PYZ table and marshalled code objects were examined without executing vendor code. The relevant module is `service.agentcore_serial_service`; specific symbols include `open_serial_port`, `write_line_to_esp32`, `serial_worker`, `build_light_config_line`, `parse_device_hardware_settings`, and `SharedState.queue_sound_for_state`. The implementation is independent, using only the recovered protocol, not vendor application code or UI assets.

**Transport:** USB CDC serial, baud 115200, 8N1, DTR asserted, RTS deasserted, no flow control, 1.5s settle delay. UTF-8/ASCII commands with LF terminators, no binary framing or checksum observed. Read replies by line and tolerate CRLF and packet fragmentation.

| Command (append LF) | Meaning |
|---|---|
| HELLO | Handshake; expects HELLO:OK |
| STATUS | Request device state and firmware version |
| GET_SETTINGS | Request hardware settings |
| IDLE / BUSY / SUCCESS / WAIT_CONFIRM / ERROR / OFF | Set firmware state |
| BRIGHTNESS_LEVEL:90 | Brightness level 0–300 (legacy BRIGHTNESS:30 corresponds to level 90) |
| BUZZER:ON / BUZZER:OFF | Enable/disable buzzer |
| BUZZER_VOLUME:50 | Volume 0–100 |
| SOUND:UP:once | Play sound once (vendor also supports loop) |
| SOUND:OFF:once | Stop sound |
| LC:...;LC:...; | Complete custom lighting profile |

State index mapping: 0 IDLE, 1 BUSY, 2 SUCCESS, 3 WAIT_CONFIRM, 4 ERROR, 5 OFF.
Effect codes: 0 default, 1 solid, 2 blink, 3 breathe, 4 off.

Each LC segment is `LC:<state>,<effect>,<r>,<g>,<b>,<period_ms>,<on_ms>,<off_ms>;`. RGB channels are integers 0–255. Six segments are joined without spaces and terminated by one LF. Example segment for blue solid BUSY: `LC:1,1,0,102,255,0,0,0;`. Use the full profile generated by `halo_protocol.light_config()`, not the isolated example, if replicating vendor behavior. Blink times per phase are 1000/500/200 ms, so period = 2000/1000/400 ms. Breathe periods are 4000/2400/1200 ms.

The vendor service also implements low-battery alert, device renaming and other internal operations; they are intentionally outside this panel's scope.

## Reuse the protocol from Python

```python
from halo_protocol import Halo, SerialPort, default_effects, light_config

port = SerialPort("/dev/cu.usbmodem1201")
try:
    light = Halo(port, lambda direction, line: print(direction, line))
    light.handshake()
    profile = default_effects()
    profile["BUSY"] = ("solid", "#0066FF", "medium")
    light.send(light_config(profile))
    light.send("BUSY")
finally:
    port.close()
```

## Verification

Nineteen protocol/controller unit tests passed, along with a real POSIX pseudoterminal handshake. Python compilation and JavaScript syntax checks passed. The restricted environment also denied binding a local HTTP socket, so the browser interface could not be launched here. The USB device was detected, but the restricted development environment denied opening the physical serial port (Operation not permitted). No physical lamp behavior or firmware acknowledgement has been verified; run the read-only diagnostic locally to verify before testing light effects.

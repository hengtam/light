"""Loopback-only, dependency-free browser control panel."""
import json
import os
import queue
import secrets
import threading
import time
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import halo_protocol as p


# Keep the card-reader profile separate from the ordinary custom-light settings.
CARD_FAILURE_RESET_SECONDS = 5.0
CARD_STAGES = {
    "ready": ("IDLE", "OFF"),
    "reading": ("BUSY", "OFF"),
    "success": ("SUCCESS", "OK"),
    "failed": ("ERROR", "ALERT"),
}
CARD_EFFECTS = {
    "IDLE": ("solid", "#0066FF", "medium"),
    "BUSY": ("blink", "#FFD400", "fast"),
    "SUCCESS": ("solid", "#00FF00", "medium"),
    "ERROR": ("blink", "#FF0000", "fast"),
}


class Controller:
    def __init__(self):
        self.lock = threading.RLock()
        self.state = "Disconnected"
        self.connected = False
        self.worker = None
        self.commands = queue.Queue()
        self.log = deque(maxlen=200)
        self.settings = {}
        self.effects = p.default_effects()
        self.card_stage = None
        self.card_reset_at = None
        self.card_profile_active = False

    def record(self, direction, line):
        with self.lock:
            self.log.append(f"{direction}  {line}")
            if direction == "RX":
                self.settings.update(p.parse_settings(line))

    def connect(self, port):
        with self.lock:
            if self.worker is not None:
                raise ValueError("Already connected or connecting")
            if port not in p.ports():
                raise ValueError("Select a detected USB or Bluetooth serial port")
            self.commands = queue.Queue()
            self.settings = {}
            self.card_stage = None
            self.card_reset_at = None
            mac_bluetooth = (os.name != "nt" and os.uname().sysname == "Darwin"
                             and p.is_bluetooth_port(port))
            self.state = ("Connecting… (allow Bluetooth if macOS prompts)"
                          if mac_bluetooth else "Connecting…")
            self.worker = threading.Thread(target=self._run, args=(port,), daemon=True)
            self.worker.start()

    def _run(self, path):
        port = None
        try:
            port = p.open_port(path)
            halo = p.Halo(port, self.record)
            halo.handshake()
            halo.send("GET_SETTINGS")
            halo.send("STATUS")
            with self.lock:
                if self.state == "Disconnecting…":
                    return
                self.connected = True
                self.state = "Connected · " + path
            while True:
                try:
                    batch = self.commands.get(timeout=.05)
                    if batch is None:
                        break
                    for line in batch:
                        halo.send(line)
                except queue.Empty:
                    pass
                halo.poll()
                self._reset_failed_card_if_due()
        except Exception as exc:
            self.record("ERROR", str(exc))
            with self.lock:
                self.state = "Error · " + str(exc)
        finally:
            if port:
                try:
                    port.close()
                except Exception:
                    pass
            with self.lock:
                self.connected = False
                self.card_stage = None
                self.card_reset_at = None
                self.worker = None
                if not self.state.startswith("Error"):
                    self.state = "Disconnected"

    def disconnect(self):
        with self.lock:
            if self.worker and self.state != "Disconnecting…":
                self.connected = False
                self.card_reset_at = None
                self.state = "Disconnecting…"
                self.commands.put(None)

    def _reset_failed_card_if_due(self):
        """Run on the serial worker, so auto-reset also works with the browser closed."""
        with self.lock:
            if (self.connected and self.card_stage == "failed"
                    and self.card_reset_at is not None
                    and time.monotonic() >= self.card_reset_at):
                self.action({"action": "card", "stage": "ready"})

    def snapshot(self):
        with self.lock:
            return dict(status=self.state, connected=self.connected, active=self.worker is not None,
                        settings=dict(self.settings), effects=dict(self.effects),
                        card_stage=self.card_stage, log=list(self.log))

    def action(self, data):
        action = data.get("action")
        with self.lock:
            if action == "connect":
                self.connect(data["port"])
                return
            if action == "disconnect":
                self.disconnect()
                return
            if not self.connected:
                raise ValueError("Connect to the light first")
            if action == "card":
                stage = data.get("stage")
                if stage not in CARD_STAGES:
                    raise ValueError("Invalid card-reader stage")
                state, cue = CARD_STAGES[stage]
                profile = dict(self.effects)
                profile.update(CARD_EFFECTS)
                batch = [p.light_config(profile)]
                if cue != "OFF":
                    batch.append("BUZZER:ON")
                else:
                    batch.append(p.sound("OFF"))
                batch.append(state)
                if cue != "OFF":
                    batch.append(p.sound(cue))
                self.card_stage = stage
                self.card_reset_at = (time.monotonic() + CARD_FAILURE_RESET_SECONDS
                                      if stage == "failed" else None)
                self.card_profile_active = True
            elif action == "state":
                state = data["state"]
                if state not in p.STATES:
                    raise ValueError("Invalid state")
                batch = ([p.light_config(self.effects)] if self.card_profile_active else []) + [state]
                self.card_stage = None
                self.card_reset_at = None
                self.card_profile_active = False
            elif action == "effect":
                state = data["state"]
                if state not in p.STATES:
                    raise ValueError("Invalid state")
                new = dict(self.effects)
                new[state] = (data["effect"], data["color"], data["speed"])
                batch = [p.light_config(new), state]
                self.effects = new
                self.card_stage = None
                self.card_reset_at = None
                self.card_profile_active = False
            elif action == "reset":
                self.effects = p.default_effects()
                batch = [p.light_config(self.effects)]
                self.card_stage = None
                self.card_reset_at = None
                self.card_profile_active = False
            elif action == "brightness":
                batch = [p.brightness(data["value"])]
            elif action == "volume":
                batch = [p.volume(data["value"])]
            elif action == "buzzer":
                if not isinstance(data["value"], bool):
                    raise ValueError("Expected true/false")
                batch = ["BUZZER:ON" if data["value"] else "BUZZER:OFF"]
            elif action == "sound":
                batch = [p.sound(data["name"])]
            elif action == "query":
                batch = ["GET_SETTINGS", "STATUS"]
            else:
                raise ValueError("Unknown action")
            self.commands.put(batch)


def run(initial_port=None):
    controller = Controller()
    token = secrets.token_urlsafe(32)
    html = Path(__file__).with_name("halo_panel.html").read_text(encoding="utf-8")
    html = html.replace("__TOKEN__", token).replace("__INITIAL_PORT__", json.dumps(initial_port).replace("<", "\\u003c"))
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, code, payload, content_type="application/json"):
            body = payload.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", content_type + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(body)

        def result(self, code, payload):
            self.reply(code, json.dumps(payload))

        def local(self):
            host = f"127.0.0.1:{self.server.server_port}"
            return self.headers.get("Host") == host and self.headers.get("Origin", "http://" + host) == "http://" + host

        def do_GET(self):
            if not self.local():
                self.result(403, {"error": "Local requests only"})
            elif self.path == "/":
                self.reply(200, html, "text/html")
            elif self.path in ("/api/status", "/api/ports") and self.headers.get("X-Halo-Token") == token:
                try:
                    self.result(200, controller.snapshot() if self.path == "/api/status" else p.ports())
                except Exception as exc:
                    self.result(400, {"error": str(exc)})
            else:
                self.result(404, {"error": "Not found"})

        def do_POST(self):
            if not self.local() or self.headers.get("X-Halo-Token") != token:
                self.result(403, {"error": "Local requests only"})
                return
            if self.path != "/api/action":
                self.result(404, {"error": "Not found"})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 1 <= size <= 4096:
                    raise ValueError("Invalid request size")
                controller.action(json.loads(self.rfile.read(size)))
                self.result(200, {"ok": True})
            except Exception as exc:
                self.result(400, {"error": str(exc)})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"Halo panel: {url}\nPress Ctrl+C to stop.", flush=True)
    webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        controller.disconnect()
        worker = controller.worker
        if worker:
            worker.join(timeout=8)
        server.server_close()

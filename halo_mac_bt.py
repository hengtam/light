"""macOS Bluetooth SPP transport using the system IOBluetooth framework.

The /dev/cu.<device> node created for paired Bluetooth serial devices can stop
working after a disconnect on recent macOS versions. This module talks to the
paired device through IOBluetooth's RFCOMM API directly (via ctypes, with no
third-party packages and no vendor helper binaries).

IOBluetooth delivers RFCOMM events on the main thread's run loop, so the
connection runs in a small child process (this same file in --bridge mode) and
exchanges raw bytes over stdin/stdout with the panel.

macOS asks for Bluetooth permission the first time a terminal/Python process
uses the framework; allow it when prompted.
"""
import ctypes
import os
import re
import select
import subprocess
import sys
import threading
import time

SPP_UUID = 0x1101  # Standard Bluetooth Serial Port Profile service class
FALLBACK_SPP_CHANNEL = 2  # AgentCore Halo RFCOMM channel observed on macOS
BRIDGE_READY_TIMEOUT = 120.0  # Includes time for the user to allow a TCC prompt

_lock = threading.RLock()
_loaded = False
_keepalive = []
_delegate_ports = {}
_delegate_class = None
_libobjc = None


def _load():
    global _loaded, _libobjc
    if _loaded:
        return
    with _lock:
        if _loaded:
            return
        _libobjc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
        _libobjc.objc_getClass.restype = ctypes.c_void_p
        _libobjc.objc_getClass.argtypes = [ctypes.c_char_p]
        _libobjc.sel_registerName.restype = ctypes.c_void_p
        _libobjc.sel_registerName.argtypes = [ctypes.c_char_p]
        _libobjc.objc_allocateClassPair.restype = ctypes.c_void_p
        _libobjc.objc_allocateClassPair.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]
        _libobjc.objc_registerClassPair.argtypes = [ctypes.c_void_p]
        _libobjc.class_addMethod.restype = ctypes.c_bool
        _libobjc.class_addMethod.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p]
        ctypes.CDLL("/System/Library/Frameworks/Foundation.framework/Foundation")
        ctypes.CDLL("/System/Library/Frameworks/IOBluetooth.framework/IOBluetooth")
        _register_delegate_class()
        _loaded = True


def _class(name):
    return _libobjc.objc_getClass(name)


def _sel(name):
    return _libobjc.sel_registerName(name)


def _send(restype, obj, sel, argtypes=(), *args):
    proto = ctypes.CFUNCTYPE(restype, ctypes.c_void_p, ctypes.c_void_p, *argtypes)
    fn = proto(ctypes.cast(_libobjc.objc_msgSend, ctypes.c_void_p).value)
    return fn(obj, _sel(sel), *args)


def _to_string(ns):
    if not ns:
        return ""
    value = _send(ctypes.c_char_p, ns, b"UTF8String")
    return value.decode("utf-8", "replace") if value else ""


def _array_item(array, index):
    return _send(ctypes.c_void_p, array, b"objectAtIndex:", (ctypes.c_ulong,), index)


def _port_for(delegate):
    with _lock:
        return _delegate_ports.get(delegate)


def _delegate_data(self, _cmd, channel, data, length):
    port = _port_for(self)
    if port is not None and data and length:
        port._on_data(ctypes.string_at(data, length))


def _delegate_closed(self, _cmd, channel):
    port = _port_for(self)
    if port is not None:
        port._closed = True


def _delegate_open_complete(self, _cmd, channel, status):
    port = _port_for(self)
    if port is not None:
        port._open_status = status
        port._open_done = True


def _delegate_sdp_complete(self, _cmd, device, status):
    port = _port_for(self)
    if port is not None:
        port._sdp_status = status
        port._sdp_done = True


def _register_delegate_class():
    global _delegate_class
    data_imp = ctypes.CFUNCTYPE(
        None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_ulong)(_delegate_data)
    closed_imp = ctypes.CFUNCTYPE(
        None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(_delegate_closed)
    open_imp = ctypes.CFUNCTYPE(
        None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int32)(
            _delegate_open_complete)
    sdp_imp = ctypes.CFUNCTYPE(
        None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int32)(
            _delegate_sdp_complete)
    _keepalive.extend((data_imp, closed_imp, open_imp, sdp_imp))
    superclass = _class(b"NSObject")
    name = f"AgentCoreHaloRFCOMMDelegate_{os.getpid()}".encode()
    cls = _libobjc.objc_allocateClassPair(superclass, name, 0)
    _libobjc.class_addMethod(cls, _sel(b"rfcommChannelData:data:length:"),
                             ctypes.cast(data_imp, ctypes.c_void_p), b"v@:@@Q")
    _libobjc.class_addMethod(cls, _sel(b"rfcommChannelClosed:"),
                             ctypes.cast(closed_imp, ctypes.c_void_p), b"v@:@")
    _libobjc.class_addMethod(cls, _sel(b"rfcommChannelOpenComplete:status:"),
                             ctypes.cast(open_imp, ctypes.c_void_p), b"v@:@i")
    _libobjc.class_addMethod(cls, _sel(b"sdpQueryComplete:status:"),
                             ctypes.cast(sdp_imp, ctypes.c_void_p), b"v@:@i")
    _libobjc.objc_registerClassPair(cls)
    _delegate_class = cls


def _normalize_name(name):
    return re.sub(r"[^a-z0-9]", "", name.casefold())


def _select_paired_device(path):
    """Match /dev/cu.<device-name> against the system's paired devices."""
    devices = _send(ctypes.c_void_p, _class(b"IOBluetoothDevice"), b"pairedDevices")
    if not devices:
        raise ValueError(
            "No paired Bluetooth devices found. Pair AgentCore-Halo in macOS "
            "Bluetooth settings and allow Bluetooth access if macOS prompts.")
    count = int(_send(ctypes.c_ulong, devices, b"count"))
    entries = []
    for index in range(count):
        device = _array_item(devices, index)
        if not device:
            continue
        name = _to_string(_send(ctypes.c_void_p, device, b"name"))
        address = _to_string(_send(ctypes.c_void_p, device, b"addressString"))
        entries.append((device, name, address))
    if entries and not any(name for _device, name, _address in entries):
        raise PermissionError(
            "Bluetooth access was not granted. Allow Bluetooth for your terminal/Python "
            "in System Settings > Privacy & Security > Bluetooth, then reconnect.")
    node = os.path.basename(path)
    for prefix in ("cu.", "tty."):
        if node.startswith(prefix):
            node = node[len(prefix):]
            break
    wanted = _normalize_name(node)
    for device, name, _address in entries:
        if wanted and _normalize_name(name) == wanted:
            return device, name
    # Fall back to the usual AgentCore-Halo naming if the node name differs.
    for device, name, _address in entries:
        normalized = _normalize_name(name)
        if "agentcore" in normalized or "halo" in normalized:
            return device, name
    raise ValueError(f"Paired Bluetooth device for {path} was not found")


def _channel_id(port, device, delegate):
    uuid_class = _class(b"IOBluetoothSDPUUID")
    uuid = _send(ctypes.c_void_p, uuid_class, b"uuid16:", (ctypes.c_uint16,), SPP_UUID)
    record = _send(ctypes.c_void_p, device, b"getServiceRecordForUUID:",
                   (ctypes.c_void_p,), uuid)
    channel_id = ctypes.c_uint8(0)
    if record:
        result = _send(ctypes.c_int32, record, b"getRFCOMMChannelID:",
                       (ctypes.POINTER(ctypes.c_uint8),), ctypes.byref(channel_id))
        if result == 0 and channel_id.value:
            return channel_id.value
    # Service records are only cached after an SDP query on macOS.
    array = _send(ctypes.c_void_p, _class(b"NSArray"), b"arrayWithObject:",
                  (ctypes.c_void_p,), uuid)
    if array:
        port._sdp_done = False
        port._sdp_status = None
        status = _send(ctypes.c_int32, device, b"performSDPQuery:uuids:",
                       (ctypes.c_void_p, ctypes.c_void_p), delegate, array)
        if status == 0:
            deadline = time.monotonic() + 3.0
            while not port._sdp_done and time.monotonic() < deadline:
                port._pump(0.05)
            record = _send(ctypes.c_void_p, device, b"getServiceRecordForUUID:",
                           (ctypes.c_void_p,), uuid)
            if record:
                result = _send(ctypes.c_int32, record, b"getRFCOMMChannelID:",
                               (ctypes.POINTER(ctypes.c_uint8),), ctypes.byref(channel_id))
                if result == 0 and channel_id.value:
                    return channel_id.value
    return FALLBACK_SPP_CHANNEL


class _RFCOMMChannelPort:
    """IOBluetooth RFCOMM channel. Must be used on the main thread of the bridge."""

    def __init__(self, path, timeout=10.0):
        _load()
        self.path = path
        self._channel = None
        self._delegate = None
        self._runloop = None
        self._rx = bytearray()
        self._closed = False
        self._open_done = False
        self._open_status = None
        self._sdp_done = False
        self._sdp_status = None
        self._runloop = _send(ctypes.c_void_p, _class(b"NSRunLoop"), b"currentRunLoop")
        try:
            device, name = _select_paired_device(path)
            self._delegate = _send(ctypes.c_void_p,
                                   _send(ctypes.c_void_p, _delegate_class, b"alloc"),
                                   b"init")
            with _lock:
                _delegate_ports[self._delegate] = self
            channel_id = _channel_id(self, device, self._delegate)
            channel_ptr = ctypes.c_void_p()
            result = _send(
                ctypes.c_int32, device,
                b"openRFCOMMChannelAsync:withChannelID:delegate:",
                (ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint8, ctypes.c_void_p),
                ctypes.byref(channel_ptr), channel_id, self._delegate)
            if result != 0 or not channel_ptr.value:
                raise OSError(
                    f"Cannot open Bluetooth SPP channel to {name or path} "
                    f"(IOBluetooth error {result})")
            self._channel = channel_ptr.value
            deadline = time.monotonic() + timeout
            while not self._open_done and not self._closed and time.monotonic() < deadline:
                self._pump(0.05)
            if not self._open_done:
                self.close()
                raise TimeoutError(
                    f"Timed out opening Bluetooth SPP channel to {name or path}")
            if self._open_status != 0:
                self.close()
                raise OSError(
                    f"Bluetooth SPP connection to {name or path} failed "
                    f"(error {self._open_status})")
        except Exception:
            self.close()
            raise

    def _on_data(self, data):
        with _lock:
            self._rx.extend(data)

    def _take_rx(self):
        with _lock:
            if not self._rx:
                return b""
            data = bytes(self._rx)
            self._rx.clear()
            return data

    def _pump(self, seconds):
        if not self._runloop:
            return
        date = _send(ctypes.c_void_p, _class(b"NSDate"),
                     b"dateWithTimeIntervalSinceNow:", (ctypes.c_double,), seconds)
        _send(None, self._runloop, b"runUntilDate:", (ctypes.c_void_p,), date)

    def write(self, data):
        if not self._channel or self._closed:
            raise OSError("Bluetooth device disconnected")
        mtu = int(_send(ctypes.c_uint16, self._channel, b"getMTU")) or 672
        chunk_size = max(1, min(mtu, 65535))
        for offset in range(0, len(data), chunk_size):
            chunk = data[offset:offset + chunk_size]
            buf = ctypes.create_string_buffer(chunk, len(chunk))
            result = _send(ctypes.c_int32, self._channel, b"writeSync:length:",
                           (ctypes.c_void_p, ctypes.c_uint16),
                           ctypes.cast(buf, ctypes.c_void_p), len(chunk))
            if result != 0:
                raise OSError(f"Bluetooth write failed (error {result})")

    def close(self):
        channel, delegate = self._channel, self._delegate
        self._channel = None
        self._delegate = None
        self._closed = True
        if delegate:
            with _lock:
                _delegate_ports.pop(delegate, None)
        if channel:
            try:
                _send(ctypes.c_int32, channel, b"closeChannel")
                self._pump(0.05)
            except Exception:
                pass


def _bridge_main(path):
    """Child process: open RFCOMM and relay raw bytes between stdout/stdin."""
    port = None
    ready = False
    try:
        port = _RFCOMMChannelPort(path)
        sys.stdout.buffer.write(b"READY\n")
        sys.stdout.buffer.flush()
        ready = True
        stdin_fd = sys.stdin.fileno()
        out = sys.stdout.buffer
        while not port._closed:
            readable = select.select([stdin_fd], [], [], 0.01)[0]
            if readable:
                data = os.read(stdin_fd, 4096)
                if not data:
                    break
                port.write(data)
            port._pump(0.01)
            data = port._take_rx()
            if data:
                out.write(data)
                out.flush()
    except Exception as exc:
        if ready:
            sys.stderr.write(f"{exc}\n")
            sys.stderr.flush()
            return 1
        try:
            sys.stdout.buffer.write(f"ERROR: {exc}\n".encode("utf-8", "replace"))
            sys.stdout.buffer.flush()
        except Exception:
            pass
        return 1
    finally:
        if port is not None:
            port.close()
    return 0


class MacBluetoothPort:
    """Serial-like port backed by the RFCOMM bridge child process."""

    def __init__(self, path, timeout=BRIDGE_READY_TIMEOUT):
        self.path = path
        self._closed = False
        self._proc = subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), "--bridge", path],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            bufsize=0)
        try:
            self._wait_ready(timeout)
        except Exception:
            self.close()
            raise

    def _wait_ready(self, timeout):
        fd = self._proc.stdout.fileno()
        deadline = time.monotonic() + timeout
        line = bytearray()
        while b"\n" not in line:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    "Timed out waiting for Bluetooth permission or device response; "
                    "allow Bluetooth access if macOS prompted.")
            if not select.select([fd], [], [], min(remaining, 0.2))[0]:
                continue
            chunk = os.read(fd, 1)
            if not chunk:
                self._proc.wait(timeout=2)
                stderr = self._proc.stderr.read().decode("utf-8", "replace").strip()
                raise OSError(stderr or "Bluetooth bridge exited before connecting")
            line.extend(chunk)
            if len(line) > 4096:
                raise OSError("Unexpected Bluetooth bridge response")
        text = bytes(line).decode("utf-8", "replace").strip()
        if text == "READY":
            return
        if text.startswith("ERROR:"):
            raise OSError(text[6:].strip() or "Bluetooth connection failed")
        raise OSError(f"Unexpected Bluetooth bridge response: {text!r}")

    def write(self, data):
        if self._closed or not self._proc.stdin:
            raise OSError("Bluetooth device disconnected")
        try:
            self._proc.stdin.write(data)
            self._proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise OSError("Bluetooth device disconnected") from exc

    def read(self):
        if self._closed:
            raise OSError("Bluetooth device disconnected")
        fd = self._proc.stdout.fileno()
        if not select.select([fd], [], [], 0)[0]:
            return b""
        data = os.read(fd, 4096)
        if not data:
            raise OSError(self._stderr_message() or "Bluetooth device disconnected")
        return data

    def _stderr_message(self):
        try:
            self._proc.wait(timeout=1)
            return self._proc.stderr.read().decode("utf-8", "replace").strip()
        except Exception:
            return ""

    def close(self):
        if self._closed:
            return
        self._closed = True
        proc = self._proc
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is None:
                continue
            try:
                stream.close()
            except Exception:
                pass
        try:
            proc.wait(timeout=1)
        except Exception:
            try:
                proc.terminate()
                proc.wait(timeout=1)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--bridge":
        sys.exit(_bridge_main(sys.argv[2]))
    print("Usage: halo_mac_bt.py --bridge <serial-port-path>", file=sys.stderr)
    sys.exit(2)

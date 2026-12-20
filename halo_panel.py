#!/usr/bin/env python3
"""A standalone local browser panel for AgentCore Halo lights (USB or Bluetooth)."""
import argparse
import time
import halo_protocol as p


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", action="store_true", help="List candidate USB and Bluetooth serial ports")
    parser.add_argument("--port", help="USB or Bluetooth serial port to select")
    parser.add_argument("--query", action="store_true", help="Read status/settings without changing them")
    args = parser.parse_args()
    if args.list:
        print("\n".join(p.ports()))
        return
    if args.query:
        candidates = p.ports()
        path = args.port or (candidates[0] if len(candidates) == 1 else None)
        if not path:
            parser.error("Specify --port (use --list to find candidates)")
        port = p.open_port(path)
        try:
            halo = p.Halo(port, lambda direction, line: print(direction, line))
            halo.handshake()
            halo.send("STATUS")
            halo.send("GET_SETTINGS")
            until = time.monotonic() + 2
            while time.monotonic() < until:
                halo.poll()
                time.sleep(.05)
        finally:
            port.close()
        return
    from halo_web import run
    run(args.port)



if __name__ == '__main__':
    main()

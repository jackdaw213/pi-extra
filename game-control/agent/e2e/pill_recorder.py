#!/usr/bin/env python3
"""Stands in for the overlay in the end-to-end check: binds pill.sock and writes every datagram as a JSON line.

Usage: pill_recorder.py <pill.sock> <out.jsonl>. It stops on SIGTERM and removes its socket.
It draws nothing and touches no display.
"""

import json
import os
import signal
import socket
import sys

running = {"on": True}


def stop(_signum, _frame):
    running["on"] = False


def main() -> int:
    path, out = sys.argv[1], sys.argv[2]
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    sock.bind(path)
    sock.settimeout(0.2)
    with open(out, "a", encoding="utf-8") as handle:
        while running["on"]:
            try:
                data = sock.recv(65536)
            except socket.timeout:
                continue
            handle.write(data.decode("utf-8", "replace") + "\n")
            handle.flush()
    sock.close()
    try:
        os.unlink(path)
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())

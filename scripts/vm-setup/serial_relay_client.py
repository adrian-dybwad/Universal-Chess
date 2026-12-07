#!/usr/bin/env python3
"""Serial Port Relay Client
Runs on VM, creates virtual serial port and forwards to Pi server.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import signal
import socket
import subprocess  # nosec B404  # rewritten from os.system to shell-free subprocess calls below
import sys
import threading
import time
from typing import TYPE_CHECKING

import serial

if TYPE_CHECKING:
    from types import FrameType

# Configuration
VIRTUAL_SERIAL_PORT = "/tmp/vm_serial"  # noqa: S108  # nosec B108  # fixed, well-known path the /dev/serial0 symlink and centaur must agree on; not a tempfile
RELAY_PORT = 8888
SERIAL0 = "/dev/serial0"
SERIAL0_BACKUP = f"{SERIAL0}.backup"
SOCAT_STOP_SECONDS = 2


def link_serial0(virtual_port, run=subprocess.run):
    """Point ``/dev/serial0`` at ``virtual_port``, moving any existing node aside.

    Returns whether the link was created. Without it the Centaur software opens
    no relay at all, so a failure must stop the client, not be reported as done.
    """
    if os.path.lexists(SERIAL0):
        run(["sudo", "mv", SERIAL0, SERIAL0_BACKUP], stderr=subprocess.DEVNULL, check=False)
    result = run(
        ["sudo", "ln", "-sf", virtual_port, SERIAL0],
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        print(f"ERROR: Could not link {SERIAL0} to {virtual_port}: {result.stderr.strip()}")
        return False
    print(f"Linked {SERIAL0} -> {virtual_port}")
    return True


def restore_serial0(virtual_port, run=subprocess.run):
    """Undo ``link_serial0``.

    Moves the original node back, or, when there was none, removes the link
    only if it still points at ``virtual_port``. Any other ``/dev/serial0`` is
    left alone: this runs as root, and deleting a real device link is worse
    than leaving a stale one.
    """
    if os.path.lexists(SERIAL0_BACKUP):
        run(["sudo", "mv", "-f", SERIAL0_BACKUP, SERIAL0], check=False)
    elif os.path.islink(SERIAL0) and os.readlink(SERIAL0) == virtual_port:
        run(["sudo", "rm", "-f", SERIAL0], check=False)


def stop_socat(process):
    """Terminate ``process``, killing it if it outlives ``SOCAT_STOP_SECONDS``."""
    process.terminate()
    try:
        process.wait(timeout=SOCAT_STOP_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


class RelayClient:
    """One run of the relay: its connections, its socat, and whether it moved ``/dev/serial0``.

    The signal handler, the relay threads and the shutdown all read this state,
    so it lives on one object that ``main`` creates.
    """

    def __init__(self) -> None:
        """Start running, with nothing opened, started or linked yet."""
        self.running = True
        self.server_socket = None
        self.serial_conn = None
        self.serial0_touched = False
        self.socat_process = None

    def handle_signal(self, _sig: int, _frame: FrameType | None) -> None:
        """Stop the relay loop, so ``run`` reaches ``shutdown``.

        Exiting here would skip the shutdown, leaving socat running and
        ``/dev/serial0`` pointing at a dead PTY.
        """
        print("\nShutting down serial relay client...")
        self.running = False

    def shutdown(self, virtual_port: str, run=subprocess.run) -> None:
        """Close the connections, stop this run's socat, and restore ``/dev/serial0``.

        Only the recorded socat process is stopped; matching by command line would
        also stop any other relay on the VM.
        """
        for conn in (self.server_socket, self.serial_conn):
            if conn:
                with contextlib.suppress(OSError):
                    conn.close()
        if self.socat_process:
            stop_socat(self.socat_process)
            self.socat_process = None
        if self.serial0_touched:
            restore_serial0(virtual_port, run=run)

    def setup_virtual_serial(self) -> str | None:
        """Start socat on the virtual serial PTY pair and return the client's end.

        The process is recorded in ``socat_process`` for ``shutdown``. If the PTY
        never appears, socat is stopped here and None is returned, because ``run``
        returns without a shutdown in that case.
        """
        # A socat left by an earlier run that did not shut down holds the PTY
        # links; no PID from that run survives, so it can only be found by pattern.
        subprocess.run(["pkill", "-f", "socat.*vm_serial"], stderr=subprocess.DEVNULL, check=False)  # noqa: S607  # nosec B603 B607
        time.sleep(0.5)

        self.socat_process = subprocess.Popen(  # noqa: S603  # nosec B603 B607
            [  # noqa: S607
                "socat",
                "-d",
                "-d",
                f"pty,raw,echo=0,link={VIRTUAL_SERIAL_PORT}",
                "pty,raw,echo=0,link=/tmp/vm_serial_monitor",
            ]
        )
        time.sleep(2)

        if not os.path.exists(VIRTUAL_SERIAL_PORT):
            print(f"ERROR: Failed to create virtual port {VIRTUAL_SERIAL_PORT}")
            stop_socat(self.socat_process)
            self.socat_process = None
            return None

        return VIRTUAL_SERIAL_PORT

    def relay_serial_to_server(self) -> None:
        """Relay data from virtual serial to server"""
        while self.running:
            try:
                data = self.serial_conn.read(1000)
                if data and self.server_socket:
                    try:
                        self.server_socket.sendall(data)
                    except Exception as e:
                        print(f"Error sending to server: {e}")
                        break
                time.sleep(0.001)
            except Exception as e:
                if self.running:
                    print(f"Error reading from serial: {e}")
                break

    def relay_server_to_serial(self) -> None:
        """Relay data from server to virtual serial"""
        while self.running:
            try:
                if self.server_socket:
                    data = self.server_socket.recv(1000)
                    if data:
                        self.serial_conn.write(data)
                        self.serial_conn.flush()
                time.sleep(0.001)
            except Exception as e:
                if self.running:
                    print(f"Error receiving from server: {e}")
                break

    def run(self, server_ip: str, port: int) -> int:
        """Relay until stopped, then shut down; return the process exit code."""
        # Setup virtual serial port
        print("Setting up virtual serial port...")
        virtual_port = self.setup_virtual_serial()
        if not virtual_port:
            return 1

        print(f"Virtual serial port: {virtual_port}")

        # Open virtual serial port
        try:
            self.serial_conn = serial.Serial(virtual_port, baudrate=1000000, timeout=0.2)
            print(f"Opened {virtual_port}")
        except Exception as e:
            print(f"Failed to open virtual serial port: {e}")
            self.shutdown(virtual_port)
            return 1

        # Connect to server
        try:
            self.server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.server_socket.connect((server_ip, port))
            print(f"Connected to server at {server_ip}:{port}")
        except Exception as e:
            print(f"Failed to connect to server: {e}")
            self.shutdown(virtual_port)
            return 1

        self.serial0_touched = True
        if not link_serial0(virtual_port):
            self.shutdown(virtual_port)
            return 1

        # Start relay threads
        threading.Thread(target=self.relay_serial_to_server, daemon=True).start()
        threading.Thread(target=self.relay_server_to_serial, daemon=True).start()

        print("Serial relay active. Press Ctrl+C to stop.")

        # Keep running until interrupted
        try:
            while self.running:
                time.sleep(0.1)
        except KeyboardInterrupt:
            print("Interrupted; shutting down.")

        self.running = False
        self.shutdown(virtual_port)

        print("Serial relay client stopped.")
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Serial relay client for VM")
    parser.add_argument("--server-ip", required=True, help="IP address of Pi running server")
    parser.add_argument(
        "--port", type=int, default=RELAY_PORT, help=f"Server port (default: {RELAY_PORT})"
    )
    args = parser.parse_args()

    relay = RelayClient()
    signal.signal(signal.SIGINT, relay.handle_signal)
    signal.signal(signal.SIGTERM, relay.handle_signal)
    return relay.run(args.server_ip, args.port)


if __name__ == "__main__":
    sys.exit(main())

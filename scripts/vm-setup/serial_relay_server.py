#!/usr/bin/env python3
"""Serial Port Relay Server
Runs on Raspberry Pi, forwards serial data between hardware and VM client.
"""

import contextlib
import os
import signal
import socket
import sys
import threading
import time
from types import FrameType

import serial

# Configuration
REAL_SERIAL_PORT = "/dev/ttyS0"
RELAY_PORT = 8888


def _primary_lan_ip() -> str:
    """Return this host's primary LAN IPv4 for use as the bind address.

    The relay binds to this concrete interface address rather than the
    ``0.0.0.0`` wildcard so it does not also listen on unrelated interfaces
    (loopback, a VPN, a second NIC). The UDP ``connect`` only selects the
    egress interface for the default route -- no packets are sent -- and
    ``getsockname`` then yields this host's IP on that interface. The VM-guest
    client dials the Pi's LAN IP, which is exactly this address, so binding
    here does not change reachability for the documented setup.

    Raises RuntimeError when no default route exists (cannot auto-detect an
    address); set RELAY_BIND_ADDRESS explicitly in that case. Failing loudly is
    preferred over silently binding the wildcard, which both re-opens the
    bind-all finding and listens far more broadly than intended.
    """
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("8.8.8.8", 80))
        return probe.getsockname()[0]
    except OSError as exc:
        raise RuntimeError(
            "Could not auto-detect a LAN IP to bind to; "
            "set RELAY_BIND_ADDRESS to this host's LAN address."
        ) from exc
    finally:
        probe.close()


# Bind to the auto-detected primary LAN IP (override via RELAY_BIND_ADDRESS for
# multi-NIC hosts where the guest connects over a non-default interface).
BIND_ADDRESS = os.environ.get("RELAY_BIND_ADDRESS") or _primary_lan_ip()
BAUDRATE = 1000000


class RelayServer:
    """One run of the relay: the running flag, the VM client's socket, and the serial port.

    The signal handler, the relay threads and the main loop all read this
    state, so it lives on one object that ``main`` creates.
    """

    def __init__(self) -> None:
        """Start running, with no client connected and the serial port not yet open."""
        self.running = True
        self.client_socket = None
        self.serial_conn = None

    def handle_signal(self, _sig: int, _frame: FrameType | None) -> None:
        """Close the connections and exit.

        Exits from the handler because the main thread may be blocked in
        ``accept``, where ``running`` is never checked.
        """
        print("\nShutting down serial relay server...")
        self.running = False
        if self.client_socket:
            with contextlib.suppress(OSError):
                self.client_socket.close()
        if self.serial_conn:
            with contextlib.suppress(OSError):
                self.serial_conn.close()
        sys.exit(0)

    def relay_serial_to_client(self) -> None:
        """Relay data from hardware serial to VM client"""
        while self.running:
            try:
                data = self.serial_conn.read(1000)
                if data and self.client_socket:
                    try:
                        self.client_socket.sendall(data)
                    except Exception as e:
                        print(f"Error sending to client: {e}")
                        break
                time.sleep(0.001)
            except Exception as e:
                if self.running:
                    print(f"Error reading from serial: {e}")
                break

    def relay_client_to_serial(self) -> None:
        """Relay data from VM client to hardware serial"""
        while self.running:
            try:
                if self.client_socket:
                    data = self.client_socket.recv(1000)
                    if data:
                        self.serial_conn.write(data)
                        self.serial_conn.flush()
                time.sleep(0.001)
            except Exception as e:
                if self.running:
                    print(f"Error receiving from client: {e}")
                break

    def run(self) -> int:
        """Accept one VM client and relay until it leaves or a signal arrives."""
        # Open hardware serial port
        try:
            self.serial_conn = serial.Serial(REAL_SERIAL_PORT, baudrate=BAUDRATE, timeout=0.2)
            print(f"Opened {REAL_SERIAL_PORT} at {BAUDRATE} baud")
        except Exception as e:
            print(f"Failed to open serial port: {e}")
            return 1

        # Create TCP server socket
        server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

        try:
            server_socket.bind((BIND_ADDRESS, RELAY_PORT))
            server_socket.listen(1)
            print(f"Serial relay server listening on port {RELAY_PORT}")
            print("Waiting for VM client to connect...")
        except Exception as e:
            print(f"Failed to bind server socket: {e}")
            self.serial_conn.close()
            return 1

        # Accept client connection
        try:
            self.client_socket, client_addr = server_socket.accept()
            print(f"VM client connected from {client_addr}")
        except Exception as e:
            print(f"Failed to accept client: {e}")
            self.serial_conn.close()
            server_socket.close()
            return 1

        # Start relay threads
        threading.Thread(target=self.relay_serial_to_client, daemon=True).start()
        threading.Thread(target=self.relay_client_to_serial, daemon=True).start()

        print("Serial relay active. Press Ctrl+C to stop.")

        # Keep running until interrupted
        try:
            while self.running:
                time.sleep(0.1)
                # Check if client is still connected
                if self.client_socket:
                    try:
                        self.client_socket.send(b"")  # Test connection
                    except OSError:
                        print("Client disconnected")
                        break
        except KeyboardInterrupt:
            print("Interrupted; shutting down.")

        # Cleanup
        self.running = False
        if self.client_socket:
            self.client_socket.close()
        if self.serial_conn:
            self.serial_conn.close()
        server_socket.close()

        print("Serial relay server stopped.")
        return 0


def main() -> int:
    relay = RelayServer()
    signal.signal(signal.SIGINT, relay.handle_signal)
    signal.signal(signal.SIGTERM, relay.handle_signal)
    return relay.run()


if __name__ == "__main__":
    sys.exit(main())

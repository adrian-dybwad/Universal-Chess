#!/usr/bin/env python3
"""Serial Port Relay Client
Runs on VM, creates virtual serial port and forwards to Pi server.
"""

import contextlib
import serial
import socket
import subprocess  # nosec B404  # rewritten from os.system to shell-free subprocess calls below
import threading
import time
import sys
import signal
import argparse
import os

# Configuration
VIRTUAL_SERIAL_PORT = "/tmp/vm_serial"  # noqa: S108  # nosec B108  # fixed, well-known path the /dev/serial0 symlink and centaur must agree on; not a tempfile
RELAY_PORT = 8888
SERIAL0 = "/dev/serial0"
SERIAL0_BACKUP = f"{SERIAL0}.backup"
SOCAT_STOP_SECONDS = 2

running = True
server_socket = None
serial_conn = None
serial0_touched = False
socat_process = None


def signal_handler(sig, frame):
    """Stop the relay loop, so ``main`` reaches ``shutdown``.

    Exiting here would skip the shutdown, leaving socat running and
    ``/dev/serial0`` pointing at a dead PTY.
    """
    global running
    print("\nShutting down serial relay client...")
    running = False


def link_serial0(virtual_port, run=subprocess.run):
    """Point ``/dev/serial0`` at ``virtual_port``, moving any existing node aside.

    Returns whether the link was created. Without it the Centaur software opens
    no relay at all, so a failure must stop the client, not be reported as done.
    """
    if os.path.lexists(SERIAL0):
        run(["sudo", "mv", SERIAL0, SERIAL0_BACKUP], stderr=subprocess.DEVNULL, check=False)  # noqa: S607  # nosec B603 B607
    result = run(  # noqa: S603  # nosec B603 B607
        ["sudo", "ln", "-sf", virtual_port, SERIAL0],  # noqa: S607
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
        run(["sudo", "mv", "-f", SERIAL0_BACKUP, SERIAL0], check=False)  # noqa: S607  # nosec B603 B607
    elif os.path.islink(SERIAL0) and os.readlink(SERIAL0) == virtual_port:
        run(["sudo", "rm", "-f", SERIAL0], check=False)  # noqa: S607  # nosec B603 B607


def stop_socat(process):
    """Terminate ``process``, killing it if it outlives ``SOCAT_STOP_SECONDS``."""
    process.terminate()
    try:
        process.wait(timeout=SOCAT_STOP_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def shutdown(virtual_port, run=subprocess.run):
    """Close the connections, stop this run's socat, and restore ``/dev/serial0``.

    Only the recorded socat process is stopped; matching by command line would
    also stop any other relay on the VM.
    """
    global socat_process
    for conn in (server_socket, serial_conn):
        if conn:
            with contextlib.suppress(OSError):
                conn.close()
    if socat_process:
        stop_socat(socat_process)
        socat_process = None
    if serial0_touched:
        restore_serial0(virtual_port, run=run)


def setup_virtual_serial():
    """Start socat on the virtual serial PTY pair and return the client's end.

    The process is recorded in ``socat_process`` for ``shutdown``. If the PTY
    never appears, socat is stopped here and None is returned, because ``main``
    returns without a shutdown in that case.
    """
    global socat_process
    # A socat left by an earlier run that did not shut down holds the PTY
    # links; no PID from that run survives, so it can only be found by pattern.
    subprocess.run(["pkill", "-f", "socat.*vm_serial"], stderr=subprocess.DEVNULL, check=False)  # noqa: S607  # nosec B603 B607
    time.sleep(0.5)

    socat_process = subprocess.Popen(  # noqa: S603  # nosec B603 B607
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
        stop_socat(socat_process)
        socat_process = None
        return None

    return VIRTUAL_SERIAL_PORT


def relay_serial_to_server(ser, sock):
    """Relay data from virtual serial to server"""
    global running
    while running:
        try:
            data = ser.read(1000)
            if data and sock:
                try:
                    sock.sendall(data)
                except Exception as e:
                    print(f"Error sending to server: {e}")
                    break
            time.sleep(0.001)
        except Exception as e:
            if running:
                print(f"Error reading from serial: {e}")
            break


def relay_server_to_serial(sock, ser):
    """Relay data from server to virtual serial"""
    global running
    while running:
        try:
            if sock:
                data = sock.recv(1000)
                if data:
                    ser.write(data)
                    ser.flush()
            time.sleep(0.001)
        except Exception as e:
            if running:
                print(f"Error receiving from server: {e}")
            break


def main():
    global running, server_socket, serial_conn, serial0_touched

    parser = argparse.ArgumentParser(description="Serial relay client for VM")
    parser.add_argument("--server-ip", required=True, help="IP address of Pi running server")
    parser.add_argument(
        "--port", type=int, default=RELAY_PORT, help=f"Server port (default: {RELAY_PORT})"
    )
    args = parser.parse_args()

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    # Setup virtual serial port
    print("Setting up virtual serial port...")
    virtual_port = setup_virtual_serial()
    if not virtual_port:
        return 1

    print(f"Virtual serial port: {virtual_port}")

    # Open virtual serial port
    try:
        serial_conn = serial.Serial(virtual_port, baudrate=1000000, timeout=0.2)
        print(f"Opened {virtual_port}")
    except Exception as e:
        print(f"Failed to open virtual serial port: {e}")
        shutdown(virtual_port)
        return 1

    # Connect to server
    try:
        server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server_socket.connect((args.server_ip, args.port))
        print(f"Connected to server at {args.server_ip}:{args.port}")
    except Exception as e:
        print(f"Failed to connect to server: {e}")
        shutdown(virtual_port)
        return 1

    serial0_touched = True
    if not link_serial0(virtual_port):
        shutdown(virtual_port)
        return 1

    # Start relay threads
    thread1 = threading.Thread(
        target=relay_serial_to_server, args=(serial_conn, server_socket), daemon=True
    )
    thread2 = threading.Thread(
        target=relay_server_to_serial, args=(server_socket, serial_conn), daemon=True
    )
    thread1.start()
    thread2.start()

    print("Serial relay active. Press Ctrl+C to stop.")

    # Keep running until interrupted
    try:
        while running:
            time.sleep(0.1)
    except KeyboardInterrupt:
        print("Interrupted; shutting down.")

    running = False
    shutdown(virtual_port)

    print("Serial relay client stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

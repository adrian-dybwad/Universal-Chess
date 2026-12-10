#!/usr/bin/env python3
# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Serial port proxy using PTY and threading.

Proxies /dev/ttyS0 through a PTY to /dev/ttyS0.real, allowing monitoring
and interception of serial traffic.

Useful to monitor traffic to and from the real centaur software.

Example:
1) In one ssh session, start this script:
    cd tools/dev-tools/proxies
    python centaur.py
2) In another ssh session, as the same user or with sudo, start the real centaur software:
    cd ~/centaur # or wherever the centaur binary is
    ./centaur
   The proxy's PTY belongs to the user running the proxy, so another non-root
   user cannot open it.
3) Monitor the traffic logs in the ssh proxy session as you play the game.

4) To stop the proxy, press Ctrl-C in the ssh proxy session. This will restore the serial ports.

5) To stop the centaur software, you need to kill the process or it will instead shutdown the pi.
To do this, use the kill command in a separate ssh session as follows:
    sudo pkill centaur



NOTE: If the ttyS0 port is not restored correctly on exiting this proxy script,
running the centaur software on its own will not work and you may also have
trouble using Universal Chess as well.

To restore the ttyS0 port, do the following:
    a) See if a port exists with the name /dev/ttyS0.real:
        ls -l /dev/ttyS0*
    b) If, and only if the /dev/ttyS0.real port exists, remove the ttyS0 symlink with:
        sudo rm -f /dev/ttyS0
    c) Restore the real device with:
        sudo mv /dev/ttyS0.real /dev/ttyS0
    d) While the proxy runs, the real device is owned by the proxy's user with
       mode 600. A reboot restores its usual owner and mode.

"""

import contextlib
import errno
import fcntl
import os
import pty
import signal
import stat
import subprocess  # nosec B404 - fixed sudo argv lists from this script only
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from types import FrameType

import serial

DEV = "/dev/ttyS0"
REAL = f"{DEV}.real"


def run_command(cmd, ignore_errors=False, capture_output=False):
    """Run a command given as an argv list (no shell).

    Args:
        cmd: Command to run, as an argv list
        ignore_errors: If True, a non-zero exit or a command that cannot be
            started (``OSError``) returns instead of raising
        capture_output: If True, capture and return stdout/stderr

    Returns:
        subprocess.CompletedProcess, or None when the command could not be started
        and ``ignore_errors`` is set

    """
    try:
        return subprocess.run(  # noqa: S603  # nosec B603 - callers pass fixed argv lists
            cmd,
            stdout=subprocess.PIPE if capture_output else None,
            stderr=subprocess.PIPE if capture_output else None,
            check=not ignore_errors,
        )
    except OSError as e:
        if not ignore_errors:
            raise
        print(f"Could not run {cmd}: {e}", file=sys.stderr)
        return None


def format_hex(data):
    """Format bytes as hex string."""
    return " ".join(f"{b:02x}" for b in data)


def log_message(direction, data, timestamp=None):
    """Log a serial message with timestamp."""
    if timestamp is None:
        timestamp = datetime.now().astimezone().strftime("%H:%M:%S.%f")[:-3]
    hex_str = format_hex(data)
    log_line = f"[{timestamp}] {direction}: {hex_str}"
    print(log_line)


@dataclass(frozen=True)
class DevicePermissions:
    """Owner, group and permission bits of a device node."""

    uid: int
    gid: int
    mode: int


def take_device(path):
    """Make ``path`` readable and writable by this process's user only.

    Returns the owner, group and mode the device had, for ``return_device``.
    Granting this user alone, not ``chmod 666``, keeps the UART closed to every
    other local user while the proxy holds it.
    """
    info = os.stat(path)
    original = DevicePermissions(info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode))
    run_command(["sudo", "chown", str(os.getuid()), path], ignore_errors=True)
    run_command(["sudo", "chmod", "600", path], ignore_errors=True)
    return original


def return_device(path, original):
    """Restore the owner, group and mode that ``take_device`` recorded."""
    run_command(["sudo", "chown", f"{original.uid}:{original.gid}", path], ignore_errors=True)
    run_command(["sudo", "chmod", f"{original.mode:o}", path], ignore_errors=True)


class SerialProxy:
    """One run of the proxy: the PTY pair, the real UART, and the permissions it had.

    The signal handler, the relay threads and ``cleanup`` all read this state,
    so it lives on one object that ``main`` creates.
    """

    def __init__(self) -> None:
        """Start running, with no PTY, no open device and no permissions recorded."""
        self.keep_running = True
        self.master_fd = None
        self.slave_fd = None
        self.real_ser = None
        self.real_permissions = None

    def relay_pty_to_real(self) -> None:
        """Relay data from PTY master to real device (client -> hardware).

        The proxy stops when this relay ends, however it ends: relaying one
        direction only would look like a running proxy while the board went deaf.
        """
        try:
            while self.keep_running:
                try:
                    data = os.read(self.master_fd, 4096)
                    if data:
                        log_message("CLIENT->REAL", data)
                        self.real_ser.write(data)
                        self.real_ser.flush()
                    time.sleep(0.001)  # Small delay to prevent CPU spinning
                except BlockingIOError:
                    time.sleep(0.001)
                except OSError as e:
                    # EIO is what reading the master gives once cleanup closed the PTY.
                    if self.keep_running and e.errno != errno.EIO:
                        print(f"Error in CLIENT->REAL relay: {e}", file=sys.stderr)
                    break
        finally:
            self.keep_running = False

    def relay_real_to_pty(self) -> None:
        """Relay data from real device to PTY master (hardware -> client).

        The proxy stops when this relay ends, however it ends (see
        ``relay_pty_to_real``).
        """
        try:
            while self.keep_running:
                try:
                    data = self.real_ser.read(1000)
                    if data:
                        log_message("REAL->CLIENT", data)
                        os.write(self.master_fd, data)
                    time.sleep(0.001)
                except OSError as e:
                    if self.keep_running:
                        print(f"Error in REAL->CLIENT relay: {e}", file=sys.stderr)
                    break
        finally:
            self.keep_running = False

    def cleanup(self) -> None:
        """Stop the relay, close everything, and put ``/dev/ttyS0`` back as it was."""
        self.keep_running = False

        # Close serial connection
        if self.real_ser is not None:
            with contextlib.suppress(Exception):
                self.real_ser.close()

        # Close file descriptors
        if self.master_fd is not None:
            with contextlib.suppress(Exception):
                os.close(self.master_fd)

        if self.slave_fd is not None:
            with contextlib.suppress(Exception):
                os.close(self.slave_fd)

        # Remove symlink if it exists
        if os.path.islink(DEV):
            run_command(["sudo", "rm", "-f", DEV], ignore_errors=True)

        # Restore real device if it exists
        if os.path.exists(REAL):
            run_command(["sudo", "mv", REAL, DEV], ignore_errors=True)
        if self.real_permissions is not None:
            return_device(DEV, self.real_permissions)

    def handle_signal(self, _signum: int, _frame: FrameType | None) -> None:
        """Handle shutdown signals."""
        print("\nShutting down...", file=sys.stderr)
        self.cleanup()
        sys.exit(0)

    def run(self) -> None:
        """Take the UART, relay through the PTY until stopped, then clean up."""
        # Stop getty (ignore errors if already stopped)
        dev_basename = os.path.basename(DEV)
        service_name = f"serial-getty@{dev_basename}.service"
        run_command(["sudo", "systemctl", "stop", service_name], ignore_errors=True)

        # Kill any processes using the device
        run_command(["sudo", "fuser", "-k", DEV], ignore_errors=True)
        run_command(["sudo", "fuser", "-k", REAL], ignore_errors=True)
        time.sleep(0.5)

        # If the "real" device doesn't exist yet, move the real one aside
        if not os.path.exists(REAL):
            result = run_command(["sudo", "mv", DEV, REAL], ignore_errors=False)
            if result is None or result.returncode != 0:
                print(f"Error moving {DEV} to {REAL}", file=sys.stderr)
                sys.exit(1)

        self.real_permissions = take_device(REAL)

        # Set baud rate explicitly to 1000000 (device requirement)
        run_command(["sudo", "stty", "-F", REAL, "1000000"], ignore_errors=True)

        try:
            # Create PTY pair
            self.master_fd, self.slave_fd = pty.openpty()
            slave_name = os.ttyname(self.slave_fd)
            print(f"Created PTY: master_fd={self.master_fd}, slave={slave_name}")

            # Set master to non-blocking mode
            flags = fcntl.fcntl(self.master_fd, fcntl.F_GETFL)
            fcntl.fcntl(self.master_fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)

            # Create symlink from /dev/ttyS0 to slave PTY
            run_command(["sudo", "ln", "-sf", slave_name, DEV], ignore_errors=False)
            print(f"Symlinked {DEV} -> {slave_name}")

            # Open real device
            self.real_ser = serial.Serial(REAL, baudrate=1000000, timeout=0.2)
            print(f"Opened real device: {REAL}")

            # Start relay threads
            print("\nStarting relay threads...")
            threading.Thread(target=self.relay_pty_to_real, daemon=True).start()
            threading.Thread(target=self.relay_real_to_pty, daemon=True).start()

            print(f"Proxy running. Forwarding between PTY slave (clients open {DEV}) and {REAL}")
            print("Logs will appear here with timestamps. Ctrl-C to stop and restore device node.")
            print("=" * 60)

            # Keep main thread alive
            try:
                while self.keep_running:
                    time.sleep(0.1)
            except KeyboardInterrupt:
                print("\nInterrupted by user")

        except KeyboardInterrupt:  # noqa: S110  # Ctrl-C is how the proxy is stopped
            pass
        finally:
            self.cleanup()


def main() -> None:
    """Main function."""
    serial_proxy = SerialProxy()
    signal.signal(signal.SIGINT, serial_proxy.handle_signal)
    signal.signal(signal.SIGTERM, serial_proxy.handle_signal)
    serial_proxy.run()


if __name__ == "__main__":
    main()

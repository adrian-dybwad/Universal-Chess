# VM Setup for Running Centaur Software on Mac

This setup allows you to run the original DGT Centaur software in a Debian Bullseye VM on your Mac, while relaying its serial communication to and from the board through the Raspberry Pi. The e-paper display is not proxied.

## Architecture

```
Raspberry Pi                    Mac VM (Bullseye)
┌─────────────────┐            ┌──────────────────┐
│                 │            │                  │
│ Serial Relay    │◄──TCP──►   │ Serial Relay     │
│ Server          │            │ Client           │
│                 │            │                  │
│ /dev/ttyS0      │            │ /dev/serial0     │
│ (real hardware) │            │ (virtual)        │
│                 │            │                  │
│                 │            │ Centaur Software │
│                 │            │ (runs in VM)     │
└─────────────────┘            └──────────────────┘
```

## Prerequisites

### On Mac:
- VirtualBox, VMware Fusion, or UTM (for ARM Macs)
- Network connectivity between Mac and Pi

### On Raspberry Pi:
- Python 3
- pyserial: `pip3 install pyserial`

## Setup Steps

### 1. Create Debian Bullseye VM

#### Using VirtualBox (Intel Mac):
```bash
# Download Debian 11 (Bullseye) ISO
# Create new VM with:
# - 2GB RAM minimum
# - 20GB disk
# - Network: Bridged or NAT with port forwarding
```

#### Using UTM (Apple Silicon Mac):
```bash
# Download Debian 11 (Bullseye) ARM64 ISO
# Create new VM in UTM
# - 2GB RAM minimum
# - 20GB disk
# - Network: Shared or Bridged
```

### 2. Install Centaur Software in VM

```bash
# In VM, copy centaur directory from Pi or install from original source
# Ensure ~/centaur/centaur exists and is executable
```

### 3. Start the Serial Relay

#### On Raspberry Pi (Server):
```bash
cd ~/Universal-Chess/scripts/vm-setup
./start_pi_servers.sh

# Or start it directly:
python3 serial_relay_server.py &
```

#### On Mac VM (Client):
```bash
cd ~/Universal-Chess/scripts/vm-setup
./start_vm_relays.sh <PI_IP_ADDRESS>

# Or start it directly:
python3 serial_relay_client.py --server-ip <PI_IP_ADDRESS> &
```

### 4. Run Centaur in VM

```bash
# In VM, with the serial relay client running
cd ~/centaur
sudo ./centaur
```

## Network Configuration

The serial relay uses TCP port 8888. Ensure the firewall allows it if needed.

## Important Notes

### Serial Port Permissions
On the VM, you may need to add your user to the `dialout` group or use `sudo` for serial port access:
```bash
sudo usermod -a -G dialout $USER
# Then log out and back in
```

## Troubleshooting

1. **Serial connection fails**: 
   - Check network connectivity: `ping <PI_IP>`
   - Verify firewall allows port 8888
   - Check serial port permissions on VM

2. **Centaur crashes**: 
   - Check VM has enough resources (2GB+ RAM recommended)
   - Verify Bullseye compatibility
   - Check serial relay is connected before starting centaur

3. **Virtual serial port not found**:
   - Ensure `socat` is installed: `sudo apt-get install socat`
   - Check `/tmp/vm_serial` exists after starting relay client

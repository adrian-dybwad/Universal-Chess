# Universal Chess Web Service Setup

## Overview
The web service runs Flask on 127.0.0.1:5000 (non-privileged, loopback only) and uses nginx to serve the network: HTTPS on port 443, and on port 80 only the certificate install page, which redirects everything else to HTTPS. Flask is not reachable from the network, so nothing is served over plain HTTP around nginx.

## Files Modified/Created

### 1. Service Configuration
- **File**: `packaging/deb-root/etc/systemd/system/universal-chess-web.service`
- **Changes**: Updated to run Flask on port 5000 instead of port 80

### 2. Nginx Configuration
- **File**: `packaging/deb-root/etc/nginx/sites-available/universal-chess-web`
- **Purpose**: Proxies requests from ports 443 and 80 to Flask on 127.0.0.1:5000

### 3. Setup Script
- **File**: `src/universalchess/scripts/enable-web-proxy.sh`
- **Purpose**: Enables the nginx site and reloads nginx

## Installation Steps

1. **Copy service file**:
   ```bash
   sudo cp packaging/deb-root/etc/systemd/system/universal-chess-web.service /etc/systemd/system/
   ```

2. **Copy nginx configuration**:
   ```bash
   sudo cp packaging/deb-root/etc/nginx/sites-available/universal-chess-web /etc/nginx/sites-available/
   ```

3. **Enable nginx site**:
   ```bash
   sudo chmod +x src/universalchess/scripts/enable-web-proxy.sh
   sudo ./src/universalchess/scripts/enable-web-proxy.sh
   ```

4. **Reload systemd and start services**:
   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable universal-chess-web.service
   sudo systemctl start universal-chess-web.service
   ```

## Benefits

- **No special privileges needed**: Flask runs on port 5000 as pi user
- **Standard port access**: Users reach the board on the standard HTTPS port
- **Better performance**: nginx handles static files and provides better performance
- **Easy debugging**: Separate logs for nginx and Flask
- **WebSocket support**: nginx configuration includes WebSocket proxy support

## Logs

- **Flask logs**: `/var/log/universal-chess-web.log`
- **Nginx logs**: `/var/log/nginx/access.log` and `/var/log/nginx/error.log`

## Service Management

```bash
# Check service status
sudo systemctl status universal-chess-web.service

# View Flask logs
sudo tail -f /var/log/universal-chess-web.log

# View nginx logs
sudo tail -f /var/log/nginx/access.log
sudo tail -f /var/log/nginx/error.log

# Restart services
sudo systemctl restart universal-chess-web.service
sudo systemctl restart nginx
```

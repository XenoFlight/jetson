#!/bin/bash
# ==============================================================================
# One-shot installer: wires up llama-server.service + mother.service so both
# start automatically on every boot (and restart automatically if they crash).
#
# Run this FROM THIS FOLDER (the self-contained Mother package) on the
# Jetson, after setup_jetson.sh has completed and you've confirmed the
# manual test run (llama-server + python3 mother.py in two terminals)
# actually works. This script does not build anything or download models -
# it only installs/enables the systemd services.
#
# Usage:
#   cd ~/Mother          # wherever you copied this folder to
#   ./install_services.sh
# ==============================================================================
set -e

if [ ! -f "mother.py" ]; then
    echo "ERROR: run this from inside the Mother folder (mother.py not found here)." >&2
    exit 1
fi

MOTHER_DIR="$(pwd)"
MOTHER_USER="$(whoami)"

echo "===================================================================="
echo "Installing systemd services for Mother"
echo "  User:      $MOTHER_USER"
echo "  Directory: $MOTHER_DIR"
echo "===================================================================="

if [ ! -x "$MOTHER_DIR/venv/bin/python3" ]; then
    echo "WARNING: $MOTHER_DIR/venv/bin/python3 not found - did setup_jetson.sh" >&2
    echo "         finish successfully? mother.service will fail to start" >&2
    echo "         without it." >&2
fi
if [ ! -x "$MOTHER_DIR/llama.cpp/build/bin/llama-server" ]; then
    echo "WARNING: llama-server binary not found at the expected path - did the" >&2
    echo "         llama.cpp build step in setup_jetson.sh finish successfully?" >&2
fi

# Fill in the __MOTHER_USER__ / __MOTHER_DIR__ placeholders from the template
# .service files sitting right here next to this script, and write the
# result to /etc/systemd/system/.
for svc in llama-server mother; do
    sed -e "s#__MOTHER_USER__#${MOTHER_USER}#g" \
        -e "s#__MOTHER_DIR__#${MOTHER_DIR}#g" \
        "${svc}.service" | sudo tee "/etc/systemd/system/${svc}.service" > /dev/null
    echo "  Installed /etc/systemd/system/${svc}.service"
done

echo ">> Reloading systemd, enabling + starting both services..."
sudo systemctl daemon-reload
sudo systemctl enable llama-server.service
sudo systemctl enable mother.service
sudo systemctl restart llama-server.service
sleep 2
sudo systemctl restart mother.service

echo ""
echo "===================================================================="
echo "Done. Both services are enabled and will auto-start on every boot,"
echo "and auto-restart if either one crashes."
echo ""
echo "Check status:"
echo "   sudo systemctl status llama-server.service"
echo "   sudo systemctl status mother.service"
echo "Watch live logs:"
echo "   sudo journalctl -u llama-server.service -f"
echo "   sudo journalctl -u mother.service -f"
echo "Reboot to confirm auto-start from cold boot:"
echo "   sudo reboot"
echo "===================================================================="

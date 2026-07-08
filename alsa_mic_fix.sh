#!/bin/bash
# ==============================================================================
# ALSA default soundcard lock script for USB audio/microphones on Nvidia Jetson.
# ==============================================================================

echo -e "\e[92m[ALSA Fix] Active Output Devices (aplay):\e[0m"
aplay -l || true

echo -e "\e[92m[ALSA Fix] Active Recording Devices (arecord):\e[0m"
arecord -l || true

echo -e "\e[92m[ALSA Fix] Writing custom /etc/asound.conf parameters...\e[0m"
# Configures playback on card 0, device 0, and recording capture on card 1, device 0 (typical for USB mic + HDMI playback)
sudo bash -c 'cat << EOF > /etc/asound.conf
pcm.!default {
    type asym
    playback.pcm {
        type plug
        slave.pcm "hw:0,0"
    }
    capture.pcm {
        type plug
        slave.pcm "hw:1,0"
    }
}

ctl.!default {
    type hw
    card 0
}
EOF'

echo -e "\e[92m[ALSA Fix] Reloading sound driver subsystems...\e[0m"
sudo alsa force-reload || true
echo -e "\e[92m[ALSA Fix] ALSA card routing configured successfully.\e[0m"

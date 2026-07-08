#!/bin/bash
# ==============================================================================
# LEGACY / SUPERSEDED (2026-07): setup_jetson.sh (project root) now does this
# venv + pip install step itself, plus system deps, the llama.cpp CUDA build,
# and model-weight instructions - all in one script. Use that instead; this
# file is kept only in case you want the bare venv/pip step in isolation.
# ==============================================================================

# Exit on any error
set -e

echo -e "\e[92m[Setup] Commencing linux system packages installation...\e[0m"
sudo apt-get update

# Install audio compile libraries and speech-recognition dependencies
sudo apt-get install -y \
    python3-pip \
    python3-venv \
    portaudio19-dev \
    libasound2-dev \
    flac \
    ffmpeg \
    libespeak1 \
    git

echo -e "\e[92m[Setup] Instantiating Python virtual environment (venv)...\e[0m"
python3 -m venv venv

# Activate venv
source venv/bin/activate

echo -e "\e[92m[Setup] Upgrading pip and setuptools for build compilation...\e[0m"
pip install --upgrade pip setuptools wheel

echo -e "\e[92m[Setup] Installing required python libraries from requirements.txt...\e[0m"
# Install pyaudio and scipy which compile from source or wheels under Jetson (Aarch64)
pip install -r requirements.txt

echo -e "\e[92m[Setup] Environmental convergence complete.\e[0m"
echo -e "\e[92m[Setup] Run 'source venv/bin/activate' and then 'python3 mother.py' to launch.\e[0m"

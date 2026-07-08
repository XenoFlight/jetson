#!/bin/bash
# ==============================================================================
# Mother - Setup Script for Jetson Orin Nano
#
# Current scope (2026-07): persona-only build - voice conversation + camera
# vision. All servo/arm and hive-networking code has been removed from the
# project (see README.md / EXPANSION_PLAN.md), so this script no longer
# touches serial ports or opens a hive networking port.
#
# Everything here installs into a venv at ./venv, matching what
# mother.service expects (venv/bin/python3) - run this once, then
# install_services.sh to wire up boot-time auto-start.
#
# Run this FROM INSIDE this folder once you've copied the whole thing to the
# Jetson (e.g. ~/Mother) - this folder is self-contained: it already has
# mother.py, voice/, hardware/, tools/, web/, and (if you ran
# populate_package.bat on the PC first) the model weights too.
# ==============================================================================
set -e

echo "===================================================================="
echo "Initializing Mother setup on Jetson Orin Nano..."
echo "===================================================================="

# 1. Update package list and install system audio + build dependencies
echo ">> Installing system, audio, and build dependencies..."
sudo apt-get update && sudo apt-get install -y \
    python3-pip python3-dev python3-venv build-essential cmake git \
    portaudio19-dev libasound2-dev ffmpeg v4l-utils

# 2. Virtual environment (mother.service runs venv/bin/python3 - keep this
#    the single source of truth for where Mother's Python deps live)
echo ">> Creating virtual environment at ./venv..."
if [ ! -d "venv" ]; then
    python3 -m venv venv
fi
source venv/bin/activate
pip install --upgrade pip setuptools wheel

# 3. Install python dependencies (see requirements.txt, right here)
echo ">> Installing python libraries (voice I/O, Kokoro TTS, faster-whisper)..."
pip install -r requirements.txt
pip install opencv-python speechbrain

# 4. Jetson PyTorch Installation Guide (needed for voice-print ID / speechbrain)
echo "===================================================================="
echo "NOTE ON PYTORCH INSTALLATION:"
echo "Jetson Orin Nano uses ARM64 architecture with NVIDIA CUDA."
echo "Do NOT run 'pip install torch' as it does not include CUDA acceleration."
echo ""
echo "NVIDIA provides official Jetson-compatible PyTorch wheels. With the"
echo "venv active, install the wheel matching your installed JetPack version:"
echo "   pip install --extra-index-url https://developer.download.nvidia.com/compute/redist/jp/v60 pytorch"
echo "(swap 'v60' for the index matching your installed JetPack release)"
echo "Or refer to the official guide:"
echo "   https://forums.developer.nvidia.com/t/pytorch-for-jetson/72048"
echo "===================================================================="

# 5. Build llama.cpp with CUDA support (runs Gemma 4 E2B - persona + vision,
#    one resident model, replaces the old Ollama text/vision split entirely)
echo "===================================================================="
echo ">> Building llama.cpp (CUDA backend) for Gemma 4 E2B..."
echo "===================================================================="
if [ ! -d "llama.cpp" ]; then
    git clone https://github.com/ggml-org/llama.cpp.git
fi
cmake -B llama.cpp/build -S llama.cpp -DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=87
cmake --build llama.cpp/build --config Release -j "$(nproc)"
echo "llama-server binary will be at: llama.cpp/build/bin/llama-server"
echo "NOTE: -DCMAKE_CUDA_ARCHITECTURES=87 targets Orin's Ampere SM. If the"
echo "      build fails on this flag, check the CUDA compute-capability value"
echo "      for your installed JetPack release before retrying."

# 6. Model weights: NOT pip packages - these are large binary files
echo "===================================================================="
echo ">> Model weights needed:"
echo "===================================================================="
mkdir -p models voice_profile
echo "  If you got this folder via populate_package.bat (PC-side) or already"
echo "  copied models/ + voice_profile/ over yourself, the weights should"
echo "  already be sitting right here - check with:"
echo "     ls -la models/ voice_profile/"
echo "  If they're missing, copy them from the PC build (fastest - they're"
echo "  just weight files, no rebuild needed cross-platform):"
echo "     scp models/gemma-4-E2B-it-Q4_K_M.gguf models/mmproj-F16.gguf \\"
echo "         <jetson-user>@<jetson-ip>:~/Mother/models/"
echo "     scp voice_profile/kokoro-v1.0.onnx voice_profile/voices-v1.0.bin \\"
echo "         <jetson-user>@<jetson-ip>:~/Mother/voice_profile/"
echo "  (also copy voice_profile/*.npy if you've already enrolled a voice/face"
echo "  print on the PC, so you don't have to re-enroll on the Jetson)"
echo ""
echo "  OR download fresh, if not already present:"
echo "  1. Gemma 4 E2B, GGUF + its mmproj file (image/audio projector)."
echo "     e.g. search Hugging Face for 'gemma-4-E2B-it-GGUF' - place both"
echo "     files in ./models/. Pick a quant (Q4_K_M is a reasonable start)"
echo "     that leaves headroom under the 8GB unified memory budget."
echo "  2. Kokoro TTS weights: kokoro-v1.0.onnx + voices-v1.0.bin"
echo "     (hexgrad/Kokoro-82M on Hugging Face) - place both in ./voice_profile/."
echo "     An int8 quant of the ONNX model is lighter and plenty for one voice."
echo ""
echo "  IMPORTANT: whatever filenames you end up with must match what's inside"
echo "  llama-server.service's ExecStart line - edit that file if your"
echo "  filenames differ from the defaults."

echo ""
echo "===================================================================="
echo "System setup complete."
echo ""
echo "Test it manually first (two terminals):"
echo "   source venv/bin/activate"
echo "   ./llama.cpp/build/bin/llama-server -m models/gemma-4-E2B-it-Q4_K_M.gguf \\"
echo "       --mmproj models/mmproj-F16.gguf --port 8080 -ngl 99"
echo "   # in the other terminal:"
echo "   source venv/bin/activate && python3 mother.py"
echo ""
echo "Once that works, run ./install_services.sh to make both processes"
echo "start automatically on every boot."
echo "===================================================================="

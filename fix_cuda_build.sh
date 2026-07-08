#!/bin/bash
# ==============================================================================
# Auto-detects an installed CUDA toolkit that isn't on PATH (the usual cause
# of llama.cpp's build failing with "CUDA toolkit not found" on a fresh
# Jetson/JetPack setup), wires it up, and retries the llama.cpp CUDA build.
#
# Run this FROM THIS FOLDER on the Jetson:
#   ./fix_cuda_build.sh
# ==============================================================================
set -e

echo "===================================================================="
echo "Searching for an installed CUDA toolkit under /usr/local ..."
echo "===================================================================="

CUDA_DIR=""
for d in /usr/local/cuda /usr/local/cuda-*; do
    if [ -x "$d/bin/nvcc" ]; then
        CUDA_DIR="$d"
        break
    fi
done

if [ -z "$CUDA_DIR" ]; then
    echo "No CUDA toolkit found. Installing nvidia-jetpack (this can take a while)..."
    sudo apt update
    sudo apt install -y nvidia-jetpack
    for d in /usr/local/cuda /usr/local/cuda-*; do
        if [ -x "$d/bin/nvcc" ]; then
            CUDA_DIR="$d"
            break
        fi
    done
fi

if [ -z "$CUDA_DIR" ]; then
    echo "ERROR: still no CUDA toolkit found after installing nvidia-jetpack." >&2
    echo "Check manually:  apt list --installed | grep cuda" >&2
    exit 1
fi

echo "Found CUDA at: $CUDA_DIR"

# Make sure the generic /usr/local/cuda symlink exists (some tools expect it)
if [ ! -e /usr/local/cuda ]; then
    sudo ln -s "$CUDA_DIR" /usr/local/cuda
    CUDA_DIR="/usr/local/cuda"
fi

# Persist PATH/LD_LIBRARY_PATH for future shells, and set them for THIS one
grep -q "cuda/bin" ~/.bashrc 2>/dev/null || echo 'export PATH=/usr/local/cuda/bin:$PATH' >> ~/.bashrc
grep -q "cuda/lib64" ~/.bashrc 2>/dev/null || echo 'export LD_LIBRARY_PATH=/usr/local/cuda/lib64:$LD_LIBRARY_PATH' >> ~/.bashrc
export PATH="/usr/local/cuda/bin:$PATH"
export LD_LIBRARY_PATH="/usr/local/cuda/lib64:$LD_LIBRARY_PATH"

echo ">> nvcc version:"
nvcc --version

echo "===================================================================="
echo "Rebuilding llama.cpp with CUDA (clearing any previous failed attempt)..."
echo "===================================================================="
cd "$(dirname "$0")"
rm -rf llama.cpp/build
cmake -B llama.cpp/build -S llama.cpp \
    -DGGML_CUDA=ON \
    -DCMAKE_CUDA_ARCHITECTURES=87 \
    -DCMAKE_CUDA_COMPILER="$CUDA_DIR/bin/nvcc"
cmake --build llama.cpp/build --config Release -j "$(nproc)"

echo "===================================================================="
echo "Build complete. llama-server binary: llama.cpp/build/bin/llama-server"
echo "===================================================================="

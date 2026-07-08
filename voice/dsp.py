import os
import sys
import math
import struct
import random

# ==============================================================================
# FFmpeg Dynamic Path Resolution (For Windows winget packages)
# ==============================================================================
# Add ffmpeg to PATH before importing pydub to suppress RuntimeWarning
ffmpeg_bin = r"C:\Users\altzx\AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe\ffmpeg-8.1.2-full_build\bin"
if os.path.exists(ffmpeg_bin):
    if ffmpeg_bin not in os.environ["PATH"]:
        os.environ["PATH"] += os.pathsep + ffmpeg_bin

import numpy as np
from pydub import AudioSegment
from scipy.signal import butter, sosfilt

if os.path.exists(ffmpeg_bin):
    AudioSegment.converter = os.path.join(ffmpeg_bin, "ffmpeg.exe")
    AudioSegment.ffprobe = os.path.join(ffmpeg_bin, "ffprobe.exe")

class MotherDSP:
    """XenoCorp Audio DSP Processing Engine for MU-TH-UR 6000.
    Integrates continuous spaceship environmental hums, mechanical keys,
    and a custom mathematical SciPy bandpass Butterworth filter and room reverb.
    """
    def __init__(self):
        self.sample_rate = 22050
        self.hum_path = "ship_hum.wav"
        self.click_path = "key_click.wav"
        
        # Pre-generate environmental sounds on initialization
        if not os.path.exists(self.hum_path):
            self.generate_ship_hum(self.hum_path, duration=15)
        if not os.path.exists(self.click_path):
            self.generate_key_click(self.click_path)

    def generate_ship_hum(self, filepath, duration=15):
        """Synthesize a looping 50Hz ship-hull drone with server harmonics."""
        num_samples = int(self.sample_rate * duration)
        data = []
        for i in range(num_samples):
            t = i / self.sample_rate
            # 50Hz primary drone + 100Hz & 150Hz server fan hums
            val = (
                0.6 * math.sin(2 * math.pi * 50 * t) +
                0.25 * math.sin(2 * math.pi * 100 * t) +
                0.15 * math.sin(2 * math.pi * 150 * t)
            )
            val += 0.03 * random.uniform(-1, 1) # air noise
            val = max(-1.0, min(1.0, val))
            data.append(int(val * 32767))
        self._write_wav(filepath, data)

    def generate_key_click(self, filepath):
        """Synthesize a mechanical keyboard key click."""
        duration = 0.08
        num_samples = int(self.sample_rate * duration)
        data = []
        for i in range(num_samples):
            t = i / self.sample_rate
            decay = math.exp(-t / 0.015)
            noise = random.uniform(-1, 1)
            pitch = math.sin(2 * math.pi * 3200 * t)
            val = 0.6 * (noise * 0.7 + pitch * 0.3) * decay
            data.append(int(val * 32767))
        self._write_wav(filepath, data)

    def pydub_to_ndarray(self, audio_segment):
        """Converts a pydub AudioSegment into a normalized numpy array."""
        samples = np.array(audio_segment.get_array_of_samples(), dtype=np.float32)
        if audio_segment.channels == 2:
            samples = samples.reshape((-1, 2))
        max_val = float(2 ** (8 * audio_segment.sample_width - 1))
        return samples / max_val

    def ndarray_to_pydub(self, ndarray, reference_segment):
        """Converts a normalized numpy array back into a pydub AudioSegment."""
        max_val = float(2 ** (8 * reference_segment.sample_width - 1)) - 1
        int_samples = (ndarray * max_val).astype(np.int16)
        return AudioSegment(
            int_samples.tobytes(),
            frame_rate=reference_segment.frame_rate,
            sample_width=reference_segment.sample_width,
            channels=reference_segment.channels
        )

    def apply_bandpass_filter(self, samples, lowcut, highcut, fs, order=4):
        """Applies a Butterworth bandpass filter using SciPy SOS filt."""
        nyq = 0.5 * fs
        low = lowcut / nyq
        high = highcut / nyq
        sos = butter(order, [low, high], btype='band', output='sos')
        filtered = sosfilt(sos, samples)
        return filtered

    def apply_pseudo_reverb(self, audio_segment, delay_ms=45, decay=0.4, reflections=4):
        """Creates a metallic room reverb effect using pydub overlays."""
        reverb_mix = audio_segment
        for i in range(1, reflections + 1):
            current_delay = delay_ms * i
            attenuation = abs(20 * np.log10(decay ** i))
            
            # Create delayed silence padding + sound
            padding = b'\x00' * int(audio_segment.frame_rate * (current_delay / 1000.0) * audio_segment.frame_width)
            reflection = audio_segment._spawn(padding) + audio_segment
            reflection = reflection - attenuation
            
            reverb_mix = reverb_mix.overlay(reflection)
        return reverb_mix

    def apply_nostromo_filter(self, input_path, output_path):
        """Process TTS audio with continuous metallic reverb and SciPy Butterworth bandpass filters."""
        original = AudioSegment.from_file(input_path)
        
        # 1. Apply Metallic Reverb
        spatial_audio = self.apply_pseudo_reverb(original, delay_ms=45, decay=0.4, reflections=4)
        
        # 2. Convert to NDArray for filtering
        fs = spatial_audio.frame_rate
        samples = self.pydub_to_ndarray(spatial_audio)
        
        # 3. Apply Butterworth Bandpass Filter (300Hz - 4000Hz)
        if spatial_audio.channels == 2:
            filtered_left = self.apply_bandpass_filter(samples[:, 0], 300, 4000, fs, order=4)
            filtered_right = self.apply_bandpass_filter(samples[:, 1], 300, 4000, fs, order=4)
            filtered_samples = np.vstack((filtered_left, filtered_right)).T
        else:
            filtered_samples = self.apply_bandpass_filter(samples, 300, 4000, fs, order=4)
            
        # 4. Convert back to AudioSegment and boost gain
        processed_audio = self.ndarray_to_pydub(filtered_samples, spatial_audio)
        processed_audio = processed_audio + 5.0
        
        # 5. Export as WAV
        processed_audio.export(output_path, format="wav")

    def _write_wav(self, filepath, data):
        import wave
        with wave.open(filepath, "wb") as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(self.sample_rate)
            packed_data = struct.pack(f"<{len(data)}h", *data)
            wav_file.writeframes(packed_data)

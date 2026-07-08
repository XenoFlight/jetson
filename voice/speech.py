import os
import re
import sys
import time
import uuid
import queue
import random
import hashlib
import threading
from voice.dsp import MotherDSP
from voice.identify import VoiceIdentifier

class SpeechInterface:
    """XenoCorp Speech Recognition and Text-to-Speech Engine for MOTHER.

    Speech cycle v2 (pipelined, non-blocking):
      speak(text) -> sentence chunks -> [synth worker] -> filtered WAV
                  -> [playback worker] -> pygame channel + typing effect

    - speak() returns immediately; utterances play in order in the background.
    - While one chunk is playing, the next is already being synthesized.
    - Filtered WAVs are cached in voice_cache/ keyed by voice+text hash, so
      repeated lines (boot diagnostics, standby quips) play instantly and
      work fully offline after first synthesis.
    - Unique temp filenames prevent collisions between overlapping requests.
    """

    # Local Kokoro-82M voice (ONNX, fully offline - replaces the old edge-tts
    # cloud voice). "bf_emma" is one of Kokoro's British-female voices; try the
    # other bf_* voices in the pack (bf_isabella, bf_alice, bf_lily) if you
    # want a different accent/timbre - the Nostromo DSP filter runs on top
    # of whichever one you pick, same as before.
    VOICE_NAME = "bf_emma"
    # Kokoro's own speed knob. 1.0 is default; nudged slightly up because
    # Kokoro tends to sound a bit plodding/mechanical at exactly 1.0 - a
    # touch faster reads as more natural speech rhythm. Tune to taste.
    KOKORO_SPEED = 1.05
    KOKORO_MODEL_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "voice_profile", "kokoro-v1.0.onnx")
    KOKORO_VOICES_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "voice_profile", "voices-v1.0.bin")
    HUM_VOLUME = 0.15   # Normal ambience level
    HUM_DUCKED = 0.03   # While the mic is capturing: near-silent so the
                        # energy threshold and capture conditions match

    def __init__(self, use_voice_out=True, use_voice_in=False):
        self.use_voice_out = use_voice_out
        self.use_voice_in = use_voice_in
        self.use_neural = False

        self.tts_engine = None
        self.recognizer = None
        self.microphone = None

        # Cache / temp directories (relative to Mother project root)
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.cache_dir = os.path.join(base_dir, "voice_cache")
        os.makedirs(self.cache_dir, exist_ok=True)

        # Initialize DSP Engine (Generates mathematical hum & clicks)
        self.dsp = MotherDSP()
        self.hum_sound = None
        self.click_sound = None

        # Speaker verification (owner vs guest). Keyboard input is always
        # treated as the owner; mic captures are verified when a voice
        # profile has been enrolled ('enroll voice' directive).
        self.identifier = VoiceIdentifier()
        self.last_speaker = "owner"   # "owner" | "guest"
        self.last_score = -1.0

        # --- Pipeline state ---
        self._synth_queue = queue.Queue()   # chunks waiting for TTS+DSP
        self._play_queue = queue.Queue()    # chunks ready for playback
        self._pending = 0                   # chunks queued but not finished playing
        self._pending_lock = threading.Lock()
        self._idle = threading.Event()
        self._idle.set()
        self._shutdown = False
        self._interrupt = False   # barge-in flag: cuts playback + queued speech
        self._playing = False     # True while Mother's voice is on the speakers
        self._last_play_end = 0.0 # When playback last finished (echo rejection)

        # Initialize Voice Output (TTS) and background audio
        if self.use_voice_out:
            try:
                import pygame
                pygame.mixer.init(frequency=22050, size=-16, channels=2, buffer=512)

                # Load sound objects
                self.hum_sound = pygame.mixer.Sound(self.dsp.hum_path)
                self.click_sound = pygame.mixer.Sound(self.dsp.click_path)

                # Prepare background ship hum on Channel 0. NOT started here:
                # boot is fully silent - the hum begins on wake (start_hum).
                # Volume kept low so it doesn't mask the microphone.
                self.hum_channel = pygame.mixer.Channel(0)
                self.hum_channel.set_volume(self.HUM_VOLUME)

                self.click_channel = pygame.mixer.Channel(1)
                self.click_channel.set_volume(0.12)  # Soft typing click

                # Check for local Kokoro TTS availability (model weights must
                # be downloaded once - see setup_jetson.sh / README)
                import kokoro_onnx  # noqa: F401
                if not (os.path.exists(self.KOKORO_MODEL_PATH) and os.path.exists(self.KOKORO_VOICES_PATH)):
                    raise FileNotFoundError(
                        f"Kokoro model files not found at {self.KOKORO_MODEL_PATH} / {self.KOKORO_VOICES_PATH}"
                    )
                self._kokoro = None  # lazy-loaded on first synthesis (slow-ish load)
                self.use_neural = True
                print("[MOTHER][SPEECH] Kokoro TTS (local, offline) and Nostromo DSP Engine Loaded (pipelined).")
            except Exception as e:
                print(f"[MOTHER][SPEECH] Neural/Audio setup failure: {e}. Falling back to standard offline TTS...")
                self._init_offline_tts()

        # Initialize Voice Input (STT)
        if self.use_voice_in:
            self._init_microphone()

        # Start pipeline workers
        self._synth_thread = threading.Thread(target=self._synth_worker, daemon=True)
        self._play_thread = threading.Thread(target=self._play_worker, daemon=True)
        self._synth_thread.start()
        self._play_thread.start()

    # ==========================================================================
    # Initialization helpers
    # ==========================================================================
    def _init_offline_tts(self):
        try:
            import pyttsx3
            self.tts_engine = pyttsx3.init()
            voices = self.tts_engine.getProperty('voices')
            for voice in voices:
                if "female" in voice.name.lower() or "zira" in voice.name.lower():
                    self.tts_engine.setProperty('voice', voice.id)
                    break
            self.tts_engine.setProperty('rate', 150)
        except Exception as ex:
            print(f"[MOTHER][SPEECH][WARN] Offline TTS failed: {ex}. Audio output disabled.")
            self.use_voice_out = False

    def _init_microphone(self):
        try:
            import speech_recognition as sr
        except ImportError:
            print("[MOTHER][SPEECH][WARN] Voice input unavailable: 'SpeechRecognition' not installed.")
            print("[MOTHER][SPEECH][WARN]   Fix:  pip install SpeechRecognition pyaudio")
            self.use_voice_in = False
            return
        try:
            self.recognizer = sr.Recognizer()
            self.recognizer.pause_threshold = 2.0            # Wait 2 seconds of silence before finishing phrase
            self.recognizer.dynamic_energy_threshold = False  # Fixed threshold to prevent drift cutoffs

            # List devices first so failures are diagnosable
            try:
                mic_names = sr.Microphone.list_microphone_names()
            except Exception as e:
                mic_names = None
                print(f"[MOTHER][SPEECH][WARN] Could not enumerate audio devices: {e}")
                print("[MOTHER][SPEECH][WARN]   'pyaudio' is likely missing. Fix:  pip install pyaudio")

            if mic_names is not None and len(mic_names) == 0:
                print("[MOTHER][SPEECH][WARN] No microphones detected by the OS.")
                print("[MOTHER][SPEECH][WARN]   Check: Windows Settings > Privacy & security > Microphone")
                print("[MOTHER][SPEECH][WARN]   -> 'Microphone access' ON and 'Let desktop apps access your microphone' ON.")
                self.use_voice_in = False
                return

            self.microphone = sr.Microphone()  # System default input device
            with self.microphone as source:
                self.recognizer.adjust_for_ambient_noise(source, duration=1.0)
            self.use_voice_in = True

            device_label = "system default"
            try:
                import pyaudio
                pa = pyaudio.PyAudio()
                device_label = pa.get_default_input_device_info().get("name", "system default")
                pa.terminate()
            except Exception:
                pass
            print(f"[MOTHER][SPEECH] Microphone ACTIVE (input device: {device_label}).")
        except Exception as e:
            print(f"[MOTHER][SPEECH][WARN] Microphone initialization failed: {e}. Voice input disabled.")
            print("[MOTHER][SPEECH][WARN]   Common causes:")
            print("[MOTHER][SPEECH][WARN]   1. pyaudio missing            ->  pip install pyaudio")
            print("[MOTHER][SPEECH][WARN]   2. Windows privacy blocking   ->  Settings > Privacy & security > Microphone > allow desktop apps")
            print("[MOTHER][SPEECH][WARN]   3. Wrong default input device ->  Settings > System > Sound > Input")
            self.use_voice_in = False

    def _set_hum(self, vol):
        """Adjust hum loudness (ducked to near-silence during mic capture)."""
        try:
            if hasattr(self, "hum_channel"):
                self.hum_channel.set_volume(vol)
        except Exception:
            pass

    def recalibrate_ambient(self, duration=0.6):
        """Re-measure ambient noise for the energy threshold. The hum is
        DUCKED during measurement - exactly like it is during capture - so
        the threshold always matches real capture conditions. (Calibrating
        WITH the hum sets the threshold above quiet speech = deaf Mother;
        calibrating in silence while the hum plays during capture means the
        phrase end is never detected. Ducking both fixes both.)"""
        if not self.recognizer or not self.microphone:
            return
        self._set_hum(self.HUM_DUCKED)
        try:
            with self.microphone as source:
                self.recognizer.adjust_for_ambient_noise(source, duration=duration)
            print(f"\033[2m[SYSTEM] Mic threshold recalibrated (ambient energy={self.recognizer.energy_threshold:.0f}).\033[0m")
        except Exception:
            pass  # Mic may be busy in the main listen loop - skip silently
        finally:
            self._set_hum(self.HUM_VOLUME)

    def set_mic(self, enabled):
        """Toggle microphone input without rebuilding the whole speech pipeline."""
        if enabled and not self.recognizer:
            self._init_microphone()
        else:
            self.use_voice_in = bool(enabled) and self.recognizer is not None
        return self.use_voice_in

    # ==========================================================================
    # Public speech API (non-blocking)
    # ==========================================================================
    def speak(self, text):
        """Queue text for speech. Returns immediately; playback is pipelined
        in the background in submission order."""
        chunks = self._split_sentences(text)
        if not chunks:
            return

        with self._pending_lock:
            self._pending += len(chunks)
            self._idle.clear()

        last = len(chunks) - 1
        for i, chunk in enumerate(chunks):
            self._synth_queue.put({
                "text": chunk,
                "prefix": i == 0,   # print "Mother: " before first chunk
                "end": i == last,   # newline after last chunk
            })

    def wait_until_idle(self, timeout=None):
        """Block until all queued speech has finished playing."""
        return self._idle.wait(timeout)

    def stop_speaking(self):
        """Barge-in: drop all queued speech and cut current playback NOW."""
        self._interrupt = True
        for q in (self._synth_queue, self._play_queue):
            try:
                while True:
                    q.get_nowait()
            except queue.Empty:
                pass
        try:
            import pygame
            pygame.mixer.Channel(2).stop()
        except Exception:
            pass
        with self._pending_lock:
            self._pending = 0
            self._idle.set()
        # Re-arm after current item unwinds so future speech works normally
        threading.Timer(0.3, self._clear_interrupt).start()

    def _clear_interrupt(self):
        self._interrupt = False

    @property
    def is_speaking(self):
        return not self._idle.is_set()

    # ==========================================================================
    # Pipeline stage 1: synthesis + DSP (runs ahead of playback)
    # ==========================================================================
    def _synth_worker(self):
        while not self._shutdown:
            try:
                item = self._synth_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            wav_path = None
            if self.use_voice_out and self.use_neural:
                try:
                    wav_path = self._get_or_synthesize(item["text"])
                except Exception:
                    wav_path = None
            item["wav"] = wav_path
            self._play_queue.put(item)

    def _cache_path(self, text):
        # Version tag bumped: speed + silence-trim changed, so any old raw_v1
        # cached clips (untrimmed, speed 1.0) must not be served stale.
        key = hashlib.md5(f"{self.VOICE_NAME}|raw_v2|{text}".encode("utf-8")).hexdigest()
        return os.path.join(self.cache_dir, f"{key}.wav")

    def _get_or_synthesize(self, text):
        """Return path to a WAV for this text, using the cache when possible.
        NOTE: the Nostromo DSP filter (bandpass+reverb voice effect) is
        skipped for now - this plays Kokoro's raw output directly so it's
        easier to judge voice/pipeline quality on its own. Re-enable by
        calling self.dsp.apply_nostromo_filter(tmp_raw, wav_path) instead
        of the plain rename below."""
        wav_path = self._cache_path(text)
        if os.path.exists(wav_path):
            return wav_path

        # Unique temp name so overlapping requests never collide
        tmp_id = uuid.uuid4().hex
        tmp_raw = os.path.join(self.cache_dir, f"tmp_{tmp_id}_raw.wav")
        try:
            # Synthesize raw Kokoro audio (local, offline) straight into the cache
            self._synthesize_kokoro(text, tmp_raw)
            os.replace(tmp_raw, wav_path)
            return wav_path
        finally:
            for p in (tmp_raw,):
                if os.path.exists(p):
                    try:
                        os.remove(p)
                    except OSError:
                        pass

    def _synthesize_kokoro(self, text, out_path):
        """Local, offline TTS via Kokoro-82M (ONNX). bf_emma is a British
        female voice - keeps Mother's accent close to the old edge-tts
        en-GB-SoniaNeural voice, but with zero network dependency."""
        import soundfile as sf
        import numpy as np
        if self._kokoro is None:
            from kokoro_onnx import Kokoro
            self._kokoro = Kokoro(self.KOKORO_MODEL_PATH, self.KOKORO_VOICES_PATH)
        samples, sample_rate = self._kokoro.create(text, voice=self.VOICE_NAME, speed=self.KOKORO_SPEED, lang="en-gb")
        samples = self._trim_silence(np.asarray(samples), sample_rate)
        sf.write(out_path, samples, sample_rate)

    @staticmethod
    def _trim_silence(samples, sample_rate, threshold=0.01, pad_ms=40):
        """Trim near-silent lead-in/lead-out from a synthesized clip, keeping
        a small pad. Kokoro tends to leave a bit of dead air at each edge;
        when several clips play back to back (long replies) that dead air
        stacks into an audible gap that reads as an unnatural pause."""
        if samples.size == 0:
            return samples
        mag = np.abs(samples)
        above = np.where(mag > threshold)[0]
        if above.size == 0:
            return samples
        pad = int(sample_rate * pad_ms / 1000)
        start = max(0, above[0] - pad)
        end = min(samples.size, above[-1] + pad)
        return samples[start:end]

    # ==========================================================================
    # Pipeline stage 2: playback + synchronized typing effect
    # ==========================================================================
    def _play_worker(self):
        while not self._shutdown:
            try:
                item = self._play_queue.get(timeout=0.5)
            except queue.Empty:
                continue

            if self._interrupt:
                # Barge-in: discard without playing
                with self._pending_lock:
                    self._pending = max(0, self._pending - 1)
                    if self._pending == 0:
                        self._idle.set()
                continue

            typer = threading.Thread(
                target=self._typer_print_with_sound,
                args=(item["text"], item["prefix"], item["end"]),
            )
            typer.start()

            if self.use_voice_out:
                # Mark playback window so listen() can reject captures that
                # overlap Mother's own voice (she must not hear herself)
                self._playing = True
                try:
                    if item.get("wav"):
                        self._play_wav(item["wav"])
                    else:
                        self._speak_offline(item["text"])
                finally:
                    self._playing = False
                    self._last_play_end = time.time()

            typer.join()
            with self._pending_lock:
                self._pending = max(0, self._pending - 1)
                if self._pending == 0:
                    self._idle.set()

    def _play_wav(self, wav_path):
        try:
            import pygame
            speech_sound = pygame.mixer.Sound(wav_path)
            speech_channel = pygame.mixer.Channel(2)
            speech_channel.play(speech_sound)
            while speech_channel.get_busy() and not self._shutdown and not self._interrupt:
                time.sleep(0.05)
            if self._interrupt:
                speech_channel.stop()
        except Exception:
            pass

    def _speak_offline(self, text):
        if self.tts_engine is None and not self.use_neural:
            return
        if self.tts_engine is None:
            return
        try:
            self.tts_engine.say(text)
            self.tts_engine.runAndWait()
        except Exception:
            pass

    # ==========================================================================
    # Sentence streaming
    # ==========================================================================
    @staticmethod
    def _split_sentences(text, min_len=180):
        """Split only genuinely long text into a few big chunks so very long
        replies can start playing before the whole thing is synthesized.
        Deliberately coarse: mother.py's query_llm already batches the LLM's
        streamed output into natural multi-sentence chunks before calling
        speak() (to avoid one-clip-per-sentence choppiness), so re-splitting
        here on small boundaries would undo that and bring the choppiness
        right back. Most spoken lines (single replies, greetings, status
        lines) are well under the threshold and stay as ONE chunk = ONE
        continuous Kokoro synthesis with natural prosody across it."""
        text = (text or "").strip()
        if not text:
            return []
        if len(text) <= 320:
            return [text]

        parts = re.findall(r'[^.!?\n]+[.!?]*\s*', text)
        chunks = []
        buf = ""
        for part in parts:
            buf += part
            if len(buf.strip()) >= min_len:
                chunks.append(buf.strip())
                buf = ""
        if buf.strip():
            if chunks and len(buf.strip()) < min_len:
                chunks[-1] = chunks[-1] + " " + buf.strip()
            else:
                chunks.append(buf.strip())
        return chunks if chunks else [text]

    # ==========================================================================
    # Voice input (STT)
    # ==========================================================================
    def listen(self, timeout=5.0):
        """Listen to the microphone and return transcribed text, falling back to keyboard if disabled.
        Sets self.last_speaker to "owner" or "guest" based on voice verification."""
        if not self.use_voice_in or not self.recognizer or not self.microphone:
            try:
                self.last_speaker = "owner"  # Typed console input = the owner
                self.last_score = -1.0
                return input("\033[92mMother> \033[0m").strip()
            except (KeyboardInterrupt, EOFError):
                return "exit"

        import speech_recognition as sr
        temp_wav = None
        try:
            # Duck the ambience while the mic is open: capture conditions now
            # match the (ducked) calibration, so phrase start AND end detect
            # reliably - this is what makes Mother actually hear you
            self._set_hum(self.HUM_DUCKED)
            capture_start = time.time()
            with self.microphone as source:
                # phrase_time_limit caps a single capture so background noise
                # (hum, TV, Mother's own voice) can never trap listen() forever
                audio = self.recognizer.listen(source, timeout=timeout, phrase_time_limit=12.0)

            # SELF-HEARING GUARD: if Mother's voice was playing at any point
            # during this capture window (dashboard command, streamed reply),
            # the mic almost certainly recorded HER - discard it entirely.
            if self._playing or self._last_play_end >= capture_start:
                print("\033[2m[SYSTEM] Discarded mic capture that overlapped Mother's own speech.\033[0m")
                return ""

            # Write capture once; reused for speaker ID and Whisper STT
            temp_wav = os.path.join(self.cache_dir, f"stt_{uuid.uuid4().hex}.wav")
            with open(temp_wav, "wb") as f:
                f.write(audio.get_wav_data())

            # --- Speaker verification (owner / named family / guest) ---
            name, score = self.identifier.identify(temp_wav)
            self.last_speaker = name if name else "guest"
            self.last_score = score
            if self.last_speaker == "owner":
                label = "You"
            elif self.last_speaker == "guest":
                label = "UNKNOWN VOICE"
                print(f"\033[2m[SYSTEM] Voice matched no enrolled profile (best score {score:.2f}, "
                      f"threshold {self.identifier.threshold:.2f}). To enroll yourself, TYPE 'enroll voice' "
                      f"- typed input always counts as the owner.\033[0m")
            else:
                label = self.last_speaker.upper()  # e.g. ZOEY

            # Local offline transcription (faster-whisper on GPU -> whisper tiny)
            text, engine = self._transcribe_wav(temp_wav)
            if text:
                print(f"\033[92m{label} (Voice - {engine}): {text}\033[0m")
                return text

            # Default online API fallback
            text = self.recognizer.recognize_google(audio)
            print(f"\033[92m{label} (Voice): {text}\033[0m")
            return text.strip()
        except sr.WaitTimeoutError:
            return ""
        except sr.UnknownValueError:
            return ""
        except Exception:
            try:
                self.last_speaker = "owner"
                self.last_score = -1.0
                return input("\033[92mMother> \033[0m").strip()
            except (KeyboardInterrupt, EOFError):
                return "exit"
        finally:
            self._set_hum(self.HUM_VOLUME)  # Restore ambience after capture
            if temp_wav and os.path.exists(temp_wav):
                try:
                    os.remove(temp_wav)
                except OSError:
                    pass

    def _transcribe_wav(self, temp_wav):
        """Offline STT ladder: faster-whisper 'base' (GPU, best) -> openai-whisper
        'tiny' (CPU) -> (None, None) so the caller can try the online API.
        Language pinned to English so noise doesn't get auto-detected as
        random languages."""
        # 1. faster-whisper (pip install faster-whisper). GPU first; if CUDA
        #    runtime libs (cuDNN/cuBLAS) are missing on Windows, transcription
        #    fails AFTER model build - so retry once on CPU int8 and say why.
        os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
        try:
            from faster_whisper import WhisperModel
            if not hasattr(self, "fw_model"):
                # Auto-register CUDA runtime DLLs shipped by nvidia pip wheels
                # (nvidia-cublas-cu12 / nvidia-cudnn-cu12) so GPU STT works
                # without manually editing PATH
                if hasattr(os, "add_dll_directory") and not hasattr(self, "_cuda_dlls_added"):
                    self._cuda_dlls_added = True
                    try:
                        import glob
                        import site
                        search_roots = list(site.getsitepackages()) + [site.getusersitepackages()]
                        for sp in search_roots:
                            for d in glob.glob(os.path.join(sp, "nvidia", "*", "bin")):
                                try:
                                    os.add_dll_directory(d)
                                except Exception:
                                    pass
                    except Exception:
                        pass
                self.fw_device = "cuda"
                print("\033[2m[SYSTEM] Loading faster-whisper 'base' STT engine (GPU)...\033[0m")
                try:
                    self.fw_model = WhisperModel("base", device="cuda", compute_type="float16")
                except Exception:
                    print("\033[2m[SYSTEM] CUDA unavailable for STT - using CPU int8.\033[0m")
                    self.fw_device = "cpu"
                    self.fw_model = WhisperModel("base", device="cpu", compute_type="int8")
            try:
                segments, _info = self.fw_model.transcribe(temp_wav, language="en", beam_size=3)
                text = " ".join(seg.text.strip() for seg in segments).strip()
            except Exception as e:
                if self.fw_device == "cuda":
                    # Typical cause: missing cuDNN/cuBLAS DLLs for CTranslate2.
                    print(f"\033[2m[SYSTEM] faster-whisper GPU run failed ({type(e).__name__}: {e})\033[0m")
                    print("\033[2m[SYSTEM] Falling back to CPU int8 (still fast). For GPU STT: pip install nvidia-cublas-cu12 nvidia-cudnn-cu12\033[0m")
                    self.fw_device = "cpu"
                    self.fw_model = WhisperModel("base", device="cpu", compute_type="int8")
                    segments, _info = self.fw_model.transcribe(temp_wav, language="en", beam_size=3)
                    text = " ".join(seg.text.strip() for seg in segments).strip()
                else:
                    raise
            if text:
                return text, "Faster-Whisper"
        except ImportError:
            pass
        except Exception as e:
            if not getattr(self, "_fw_error_reported", False):
                self._fw_error_reported = True
                print(f"\033[2m[SYSTEM] faster-whisper unavailable ({type(e).__name__}: {e}) - using fallback STT.\033[0m")

        # 2. openai-whisper tiny fallback
        try:
            import whisper
            if not hasattr(self, "whisper_model"):
                print("\033[2m[SYSTEM] Loading local offline Whisper STT engine (tiny model)...\033[0m")
                self.whisper_model = whisper.load_model("tiny")
            result = self.whisper_model.transcribe(temp_wav, fp16=False, language="en")
            text = result.get("text", "").strip()
            if text:
                return text, "Local Whisper"
        except ImportError:
            pass
        except Exception:
            pass
        return None, None

    def record_enrollment_sample(self, index, total):
        """Record one owner enrollment sample; returns saved WAV path or None."""
        if not self.use_voice_in or not self.recognizer or not self.microphone:
            return None
        import speech_recognition as sr
        try:
            print(f"\033[92m[ENROLL] Sample {index}/{total}: speak a LONG full sentence now...\033[0m")
            self._set_hum(self.HUM_DUCKED)
            with self.microphone as source:
                # Longer window: bigger samples build a much stronger voice print
                audio = self.recognizer.listen(source, timeout=15.0, phrase_time_limit=15.0)
            path = os.path.join(self.identifier.profile_dir, f"enroll_{index}.wav")
            with open(path, "wb") as f:
                f.write(audio.get_wav_data())
            print(f"\033[92m[ENROLL] Sample {index}/{total} captured.\033[0m")
            return path
        except sr.WaitTimeoutError:
            print("\033[92m[ENROLL] No speech detected for this sample.\033[0m")
            return None
        except Exception as e:
            print(f"\033[92m[ENROLL] Capture failed: {e}\033[0m")
            return None
        finally:
            self._set_hum(self.HUM_VOLUME)

    # ==========================================================================
    # Typing effect
    # ==========================================================================
    def _typer_print_with_sound(self, text, prefix=True, end=True):
        """Print Mother's text to the console. (Previously a char-by-char
        typewriter effect with a key-click sound per character - stripped
        for now so console output is instant and there's no click sound.)"""
        G = "\033[92m"
        W = "\033[0m"
        if prefix:
            sys.stdout.write(G + "Mother: ")
        else:
            sys.stdout.write(G)
        sys.stdout.write(text)
        sys.stdout.write(W + ("\n" if end else " "))
        sys.stdout.flush()

    # ==========================================================================
    # Shutdown
    # ==========================================================================
    def shutdown(self, timeout=30.0):
        """Flush remaining speech, then stop workers and background hum."""
        self.wait_until_idle(timeout)
        self._shutdown = True
        self.stop_hum()

    def start_hum(self):
        """Background ambient hum - disabled for now (was a themed sound
        effect). Left as a no-op so mother.py's existing wake()/sleep calls
        don't need to change; re-enable the two lines below to bring it back."""
        # if hasattr(self, 'hum_channel') and self.hum_sound:
        #     try:
        #         if not self.hum_channel.get_busy():
        #             self.hum_channel.play(self.hum_sound, loops=-1)
        #     except Exception:
        #         pass
        return

    def stop_hum(self):
        """Shutdown background hum channel."""
        if hasattr(self, 'hum_channel'):
            try:
                self.hum_channel.stop()
            except Exception:
                pass

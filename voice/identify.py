import os
import json
import threading

class VoiceIdentifier:
    """Speaker verification for MU-TH-UR 6000.

    Uses SpeechBrain's ECAPA-TDNN voice-print model (spkrec-ecapa-voxceleb)
    to compute a speaker embedding for each microphone capture and compare it
    against the enrolled owner profile with cosine similarity.

    - enroll(wav_paths): average the embeddings of several owner samples and
      persist the profile to voice_profile/owner.npy (+ meta.json).
    - identify(wav_path): returns (is_owner: bool, score: float).

    If speechbrain is not installed or no profile is enrolled, is_available /
    is_enrolled are False and callers should fall back to treating every voice
    as the owner (legacy behavior).
    """

    # ECAPA cosine similarity: same speaker typically > 0.4, different < 0.2.
    DEFAULT_THRESHOLD = 0.27

    def __init__(self):
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.profile_dir = os.path.join(base_dir, "voice_profile")
        os.makedirs(self.profile_dir, exist_ok=True)
        self.profile_path = os.path.join(self.profile_dir, "owner.npy")
        self.meta_path = os.path.join(self.profile_dir, "meta.json")

        self.threshold = self.DEFAULT_THRESHOLD
        self._encoder = None
        self._encoder_failed = False
        self._lock = threading.Lock()
        self._profiles = None  # {name: numpy embedding}, lazy-loaded

        # Load stored threshold override if present
        if os.path.exists(self.meta_path):
            try:
                with open(self.meta_path, "r", encoding="utf-8") as f:
                    self.threshold = float(json.load(f).get("threshold", self.threshold))
            except Exception:
                pass

    # --------------------------------------------------------------
    @property
    def is_available(self):
        """True if the speechbrain encoder can be loaded."""
        return self._get_encoder() is not None

    @property
    def is_enrolled(self):
        return os.path.exists(self.profile_path)

    # --------------------------------------------------------------
    def _get_encoder(self):
        if self._encoder is not None or self._encoder_failed:
            return self._encoder
        with self._lock:
            if self._encoder is not None or self._encoder_failed:
                return self._encoder
            os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
            try:
                # SpeechBrain moved inference classes between versions
                try:
                    from speechbrain.inference.speaker import EncoderClassifier
                except ImportError:
                    from speechbrain.pretrained import EncoderClassifier
                model_dir = os.path.join(self.profile_dir, "ecapa_model")

                # Windows: SpeechBrain's default SYMLINK fetching needs admin /
                # Developer Mode (WinError 1314). Force real file COPIES where
                # the installed version supports it.
                kwargs = {"source": "speechbrain/spkrec-ecapa-voxceleb", "savedir": model_dir}
                try:
                    from speechbrain.utils.fetching import LocalStrategy
                    kwargs["local_strategy"] = LocalStrategy.COPY
                except Exception:
                    pass

                try:
                    self._encoder = EncoderClassifier.from_hparams(**kwargs)
                except TypeError:
                    # Older speechbrain without the local_strategy kwarg
                    kwargs.pop("local_strategy", None)
                    self._encoder = EncoderClassifier.from_hparams(**kwargs)
                except OSError as e:
                    if getattr(e, "winerror", None) == 1314:
                        # Symlink privilege missing: copy the already-downloaded
                        # snapshot into the savedir by hand, then load from there
                        print("[MOTHER][VOICE-ID] Windows blocked symlinks - copying model files instead...")
                        self._encoder = self._load_encoder_via_copy(EncoderClassifier, model_dir)
                    else:
                        raise
            except Exception as e:
                print(f"[MOTHER][VOICE-ID][WARN] Speaker model failed to load: {type(e).__name__}: {e}")
                print("[MOTHER][VOICE-ID][WARN]   If speechbrain is missing:  pip install speechbrain")
                print("[MOTHER][VOICE-ID][WARN]   If symlink error persists: enable Windows Developer Mode (Settings > System > For developers)")
                self._encoder_failed = True
        return self._encoder

    @staticmethod
    def _load_encoder_via_copy(EncoderClassifier, model_dir):
        """Fallback for Windows symlink restrictions: hard-copy the HuggingFace
        snapshot into model_dir, then load with source == savedir so SpeechBrain
        finds every file locally and never tries to link anything."""
        import shutil
        from huggingface_hub import snapshot_download
        src = snapshot_download("speechbrain/spkrec-ecapa-voxceleb")
        os.makedirs(model_dir, exist_ok=True)
        for fname in os.listdir(src):
            s = os.path.join(src, fname)
            d = os.path.join(model_dir, fname)
            if os.path.isfile(s):
                # Remove any broken symlink/partial file left by earlier attempts
                if os.path.lexists(d) and not os.path.isfile(d):
                    try:
                        os.remove(d)
                    except OSError:
                        pass
                if not os.path.isfile(d):
                    shutil.copyfile(s, d)
        return EncoderClassifier.from_hparams(source=model_dir, savedir=model_dir)

    @staticmethod
    def _load_wav_tensor(wav_path):
        """Decode a PCM WAV with the Python standard library (no torchaudio IO -
        newer torchaudio delegates loading to the optional 'torchcodec' package,
        which breaks on machines without it). Returns (tensor[1, n], rate)."""
        import wave
        import numpy as np
        import torch
        with wave.open(wav_path, "rb") as wf:
            fs = wf.getframerate()
            ch = wf.getnchannels()
            sw = wf.getsampwidth()
            frames = wf.readframes(wf.getnframes())
        if sw == 2:
            data = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
        elif sw == 4:
            data = np.frombuffer(frames, dtype=np.int32).astype(np.float32) / 2147483648.0
        elif sw == 1:
            data = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
        else:
            return None, None
        if ch > 1:  # Downmix to mono
            data = data.reshape(-1, ch).mean(axis=1)
        return torch.from_numpy(data.copy()).unsqueeze(0), fs

    def _embed(self, wav_path):
        """Compute a normalized ECAPA embedding for a WAV file, or None."""
        encoder = self._get_encoder()
        if encoder is None:
            return None
        try:
            import numpy as np
            import torch
            signal, fs = self._load_wav_tensor(wav_path)
            if signal is None:
                print("[MOTHER][VOICE-ID][WARN] Unsupported WAV sample width.")
                return None
            if fs != 16000:  # ECAPA expects 16 kHz
                try:
                    import torchaudio
                    signal = torchaudio.functional.resample(signal, fs, 16000)
                except Exception:
                    # Pure-numpy linear resample fallback
                    x = signal.squeeze(0).numpy()
                    n_out = int(len(x) * 16000 / fs)
                    xi = np.interp(np.linspace(0, len(x) - 1, n_out),
                                   np.arange(len(x)), x).astype(np.float32)
                    signal = torch.from_numpy(xi).unsqueeze(0)
            with torch.no_grad():
                emb = encoder.encode_batch(signal).squeeze().cpu().numpy()
            norm = np.linalg.norm(emb)
            return emb / norm if norm > 0 else None
        except Exception as e:
            print(f"[MOTHER][VOICE-ID][WARN] Embedding failed: {e}")
            return None

    # --------------------------------------------------------------
    def enroll(self, wav_paths, name="owner"):
        """Build and persist a NAMED voice profile (owner, zoey, ...) from
        several WAV samples. Returns how many samples embedded successfully."""
        import numpy as np
        embeddings = [e for e in (self._embed(p) for p in wav_paths) if e is not None]
        if not embeddings:
            return 0
        profile = np.mean(np.stack(embeddings), axis=0)
        profile = profile / np.linalg.norm(profile)
        np.save(os.path.join(self.profile_dir, f"{name}.npy"), profile)
        # Fresh enrollment resets any stale stored threshold to the default
        self.threshold = self.DEFAULT_THRESHOLD
        with open(self.meta_path, "w", encoding="utf-8") as f:
            json.dump({"threshold": self.threshold}, f)
        self._profiles = None  # Force reload
        return len(embeddings)

    def _load_profiles(self):
        """Load all named voice profiles: voice_profile/<name>.npy"""
        if self._profiles is None:
            import glob
            import numpy as np
            profiles = {}
            for p in glob.glob(os.path.join(self.profile_dir, "*.npy")):
                name = os.path.splitext(os.path.basename(p))[0]
                if name == "owner_face":
                    continue
                try:
                    profiles[name] = np.load(p)
                except Exception:
                    pass
            self._profiles = profiles
        return self._profiles

    @property
    def enrolled_names(self):
        return sorted(self._load_profiles().keys())

    def identify(self, wav_path):
        """Match a capture against ALL enrolled voice profiles.
        Returns (name, score): the best-matching profile name ('owner',
        'zoey', ...) or None if nobody matches. If verification is impossible
        (no model / no profiles), returns ('owner', -1.0) - legacy behavior."""
        profiles = self._load_profiles()
        if not profiles:
            return "owner", -1.0
        emb = self._embed(wav_path)
        if emb is None:
            return "owner", -1.0
        import numpy as np
        best_name, best_score = None, -2.0
        for name, prof in profiles.items():
            score = float(np.dot(prof, emb))
            if score > best_score:
                best_name, best_score = name, score
        if best_score >= self.threshold:
            return best_name, best_score
        # Nobody matched. If the OWNER has no enrolled print yet, unmatched
        # voices stay 'owner' (legacy behavior) - enrolling a family member
        # first must never lock the operator out of his own system.
        if "owner" not in profiles:
            return "owner", best_score
        return None, best_score

    def reset(self):
        """Delete ALL enrolled voice profiles."""
        import glob
        for p in glob.glob(os.path.join(self.profile_dir, "*.npy")) + [self.meta_path]:
            if os.path.exists(p) and "owner_face" not in p:
                try:
                    os.remove(p)
                except OSError:
                    pass
        self._profiles = None

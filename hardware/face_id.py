import os
import json

class FaceIdentifier:
    """Optional face verification for MU-TH-UR 6000 (second factor next to
    the voice print). Uses the 'face_recognition' library (dlib) if installed.

    - enroll(jpeg_bytes_list): store the owner's face encoding
    - verify(jpeg_bytes): (is_owner, distance) against the enrolled encoding

    Everything degrades gracefully: if the library or an enrollment is
    missing, is_available / is_enrolled are False and callers skip face checks.
    """

    DEFAULT_TOLERANCE = 0.55  # face_recognition distance; lower = stricter

    def __init__(self):
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.profile_dir = os.path.join(base_dir, "voice_profile")  # shared identity dir
        os.makedirs(self.profile_dir, exist_ok=True)
        self.encoding_path = os.path.join(self.profile_dir, "owner_face.json")
        self.tolerance = self.DEFAULT_TOLERANCE
        self._lib_failed = False

    @property
    def is_available(self):
        if self._lib_failed:
            return False
        try:
            import face_recognition  # noqa: F401
            return True
        except Exception:
            self._lib_failed = True
            return False

    @property
    def is_enrolled(self):
        return os.path.exists(self.encoding_path)

    def _encode(self, jpeg_bytes):
        """Return the first face encoding found in a JPEG, or None."""
        if not self.is_available:
            return None
        try:
            import io
            import numpy as np
            import face_recognition
            from PIL import Image
            img = np.array(Image.open(io.BytesIO(jpeg_bytes)).convert("RGB"))
            encodings = face_recognition.face_encodings(img)
            return encodings[0] if encodings else None
        except Exception:
            return None

    def enroll(self, jpeg_frames):
        """Average encodings from several frames; returns #frames with a face."""
        import numpy as np
        encs = [e for e in (self._encode(f) for f in jpeg_frames) if e is not None]
        if not encs:
            return 0
        mean_enc = np.mean(np.stack(encs), axis=0)
        with open(self.encoding_path, "w", encoding="utf-8") as f:
            json.dump({"encoding": mean_enc.tolist(), "tolerance": self.tolerance}, f)
        return len(encs)

    def verify(self, jpeg_bytes):
        """Compare a frame against the enrolled owner face.
        Returns (is_owner, distance); (False, -1.0) if no face/enrollment."""
        if not self.is_enrolled or not self.is_available:
            return False, -1.0
        enc = self._encode(jpeg_bytes)
        if enc is None:
            return False, -1.0
        try:
            import numpy as np
            with open(self.encoding_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            owner = np.array(data["encoding"])
            tol = float(data.get("tolerance", self.tolerance))
            dist = float(np.linalg.norm(owner - enc))
            return dist <= tol, dist
        except Exception:
            return False, -1.0

    def reset(self):
        if os.path.exists(self.encoding_path):
            try:
                os.remove(self.encoding_path)
            except OSError:
                pass

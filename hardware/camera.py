import base64
import threading

class CameraInterface:
    """Visual sensor interface for MU-TH-UR 6000.

    Wraps an OpenCV UVC capture device (tested target: Insta360 Link webcam).
    The device is opened lazily on activation and released on deactivation so
    the webcam LED / gimbal only wakes while Mother is actually watching.

    capture_base64() returns a JPEG frame encoded as base64, ready to be
    attached to an Ollama /api/chat message's "images" list.
    """

    def __init__(self, device_index=0, max_width=896, jpeg_quality=85):
        self.device_index = device_index
        self.max_width = max_width          # Vision models downscale anyway; keep uploads small
        self.jpeg_quality = jpeg_quality
        self.cap = None
        self.is_active = False
        self.last_error = None
        self._lock = threading.Lock()       # Console + web threads may both capture

    def activate(self):
        """Open the camera device. Returns True on success."""
        with self._lock:
            if self.is_active:
                return True
            try:
                import cv2
            except ImportError:
                self.last_error = "opencv-python not installed (pip install opencv-python)"
                return False
            try:
                # CAP_DSHOW avoids the slow MSMF backend probe on Windows
                backend = getattr(cv2, "CAP_DSHOW", 0)
                import os
                if os.name != "nt":
                    backend = 0
                self.cap = cv2.VideoCapture(self.device_index, backend) if backend else cv2.VideoCapture(self.device_index)
                if not self.cap.isOpened():
                    self.last_error = f"No camera found at device index {self.device_index}"
                    self.cap = None
                    return False
                # Request a reasonable capture size (Insta360 Link supports up to 4K)
                self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
                self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
                self.is_active = True
                self.last_error = None
                return True
            except Exception as e:
                self.last_error = str(e)
                self.cap = None
                return False

    def deactivate(self):
        """Release the camera device (turns off the webcam LED)."""
        with self._lock:
            self.is_active = False
            if self.cap is not None:
                try:
                    self.cap.release()
                except Exception:
                    pass
                self.cap = None

    def capture_jpeg(self):
        """Grab a fresh frame and return raw JPEG bytes (for dashboard preview)."""
        b64 = self.capture_base64()
        if b64 is None:
            return None
        return base64.b64decode(b64)

    # ------------------------------------------------------------------
    # PTZ gimbal control (Insta360 Link responds to standard UVC pan/tilt
    # via DirectShow camera controls, exposed by OpenCV as CAP_PROP_PAN/TILT)
    # ------------------------------------------------------------------
    PAN_STEP = 10.0   # degrees per 'look left/right'
    TILT_STEP = 8.0   # degrees per 'look up/down'

    def move(self, direction):
        """Nudge the gimbal: 'left' | 'right' | 'up' | 'down' | 'center'.
        Returns True on success, False if PTZ is unsupported/camera off."""
        with self._lock:
            if not self.is_active or self.cap is None:
                self.last_error = "Camera not active"
                return False
            try:
                import cv2
                PAN = getattr(cv2, "CAP_PROP_PAN", 33)
                TILT = getattr(cv2, "CAP_PROP_TILT", 34)

                if direction == "center":
                    ok1 = self.cap.set(PAN, 0)
                    ok2 = self.cap.set(TILT, 0)
                    if not (ok1 or ok2):
                        self.last_error = "Gimbal did not accept UVC pan/tilt (try 'pip install duvc-ctl' route)"
                    return ok1 or ok2

                if direction in ("left", "right"):
                    cur = self.cap.get(PAN) or 0.0
                    delta = -self.PAN_STEP if direction == "left" else self.PAN_STEP
                    ok = self.cap.set(PAN, cur + delta)
                elif direction in ("up", "down"):
                    cur = self.cap.get(TILT) or 0.0
                    delta = self.TILT_STEP if direction == "up" else -self.TILT_STEP
                    ok = self.cap.set(TILT, cur + delta)
                else:
                    self.last_error = f"Unknown gimbal direction: {direction}"
                    return False

                if not ok:
                    self.last_error = "Gimbal rejected UVC pan/tilt command"
                return bool(ok)
            except Exception as e:
                self.last_error = str(e)
                return False

    def capture_base64(self):
        """Grab a fresh frame and return it as a base64 JPEG string, or None."""
        with self._lock:
            if not self.is_active or self.cap is None:
                return None
            try:
                import cv2
                # Flush a few buffered frames so we get a CURRENT image, not a stale one
                for _ in range(3):
                    self.cap.grab()
                ok, frame = self.cap.read()
                if not ok or frame is None:
                    self.last_error = "Frame capture failed"
                    return None

                # Downscale to max_width, preserving aspect ratio
                h, w = frame.shape[:2]
                if w > self.max_width:
                    scale = self.max_width / float(w)
                    frame = cv2.resize(frame, (self.max_width, int(h * scale)))

                ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), self.jpeg_quality])
                if not ok:
                    self.last_error = "JPEG encoding failed"
                    return None
                return base64.b64encode(buf.tobytes()).decode("ascii")
            except Exception as e:
                self.last_error = str(e)
                return None

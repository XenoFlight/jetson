import os
import sys
import time
import threading
import subprocess

class ToolBox:
    """Mother's action layer.

    Two tiers of capability:

      SAFE TOOLS (owner voice or keyboard, always available):
        time / date, countdown timers, system volume, open file/folder/url,
        read clipboard. These never modify anything dangerous.

      CODE EXECUTION (owner only, and LOCKED by default):
        Running arbitrary Python is powerful and risky - especially on a
        machine that might one day drive physical hardware near a child. So
        it is DISARMED until the owner speaks an arming phrase ('arm code
        execution', 'enable code execution'). Arming opens a timed window;
        code then runs in a separate subprocess with a hard timeout, in a
        scratch directory. Auto-disarms after ARM_WINDOW seconds or on
        'disarm'.

    Guests and children never reach any of this - the caller gates on speaker
    identity before invoking ToolBox.
    """

    ARM_WINDOW = 600.0  # seconds a single arming stays live (10 minutes)
    ARM_PHRASES = ("arm code execution", "enable code execution")
    DISARM_PHRASES = ("disarm", "abort operation", "lock it down",
                      "disable code execution", "safe mode")
    CODE_TIMEOUT = 20.0  # max seconds a single code run may take

    def __init__(self, project_dir):
        self.project_dir = project_dir
        self.scratch_dir = os.path.join(project_dir, "scratch")
        os.makedirs(self.scratch_dir, exist_ok=True)
        self._armed_until = 0.0
        self._timers = []

    # ==================================================================
    # Arming state (code execution gate)
    # ==================================================================
    @property
    def armed(self):
        return time.time() < self._armed_until

    def arm(self):
        self._armed_until = time.time() + self.ARM_WINDOW
        mins = int(self.ARM_WINDOW // 60)
        return f"Code execution armed for {mins} minutes. Say 'disarm' to lock it again."

    def disarm(self):
        was = self.armed
        self._armed_until = 0.0
        return "Code execution locked." if was else "Code execution is already locked."

    def arm_seconds_left(self):
        return max(0, int(self._armed_until - time.time()))

    # ==================================================================
    # Safe tools
    # ==================================================================
    def tell_time(self):
        import datetime
        now = datetime.datetime.now()
        return f"It's {now.strftime('%H:%M')} on {now.strftime('%A, %d %B %Y')}."

    def set_timer(self, seconds, label, on_fire):
        """Start a countdown; on_fire(label) is called when it elapses."""
        def _run():
            time.sleep(seconds)
            if t["alive"]:
                on_fire(label)
        t = {"alive": True, "label": label, "fires_at": time.time() + seconds}
        self._timers.append(t)
        threading.Thread(target=_run, daemon=True).start()
        mins = seconds / 60.0
        pretty = f"{int(seconds)} seconds" if seconds < 90 else f"{mins:.0f} minutes"
        return f"Timer set for {pretty}" + (f" - {label}." if label else ".")

    def list_timers(self):
        now = time.time()
        live = [t for t in self._timers if t["alive"] and t["fires_at"] > now]
        if not live:
            return "No active timers."
        parts = []
        for t in live:
            left = int(t["fires_at"] - now)
            parts.append(f"{left}s" + (f" ({t['label']})" if t["label"] else ""))
        return "Active timers: " + ", ".join(parts)

    def cancel_timers(self):
        n = 0
        for t in self._timers:
            if t["alive"]:
                t["alive"] = False
                n += 1
        return f"Cancelled {n} timer(s)." if n else "No timers to cancel."

    def set_volume(self, percent):
        """Set system volume 0-100 (best-effort, cross-platform)."""
        percent = max(0, min(100, int(percent)))
        try:
            if os.name == "nt":
                # Prefer pycaw if available; otherwise no-op with a note
                try:
                    from ctypes import cast, POINTER
                    from comtypes import CLSCTX_ALL
                    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
                    devices = AudioUtilities.GetSpeakers()
                    iface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
                    vol = cast(iface, POINTER(IAudioEndpointVolume))
                    vol.SetMasterVolumeLevelScalar(percent / 100.0, None)
                    return f"Volume set to {percent} percent."
                except Exception:
                    return "Volume control requires 'pip install pycaw comtypes'."
            else:
                # Linux (Jetson): amixer
                subprocess.run(["amixer", "-q", "sset", "Master", f"{percent}%"], check=False)
                return f"Volume set to {percent} percent."
        except Exception as e:
            return f"Volume control failed: {e}"

    def open_path(self, target):
        """Open a file, folder, or URL with the OS default handler."""
        target = target.strip()
        try:
            if target.startswith(("http://", "https://")):
                import webbrowser
                webbrowser.open(target)
                return f"Opening {target}."
            path = os.path.expanduser(target)
            if not os.path.exists(path):
                return f"Path not found: {target}."
            if os.name == "nt":
                os.startfile(path)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.run(["open", path], check=False)
            else:
                subprocess.run(["xdg-open", path], check=False)
            return f"Opening {os.path.basename(path) or target}."
        except Exception as e:
            return f"Could not open {target}: {e}"

    def read_clipboard(self):
        try:
            import pyperclip
            text = (pyperclip.paste() or "").strip()
            if not text:
                return "The clipboard is empty."
            preview = text if len(text) <= 300 else text[:300] + "..."
            return f"Clipboard contents: {preview}"
        except Exception:
            return "Clipboard access requires 'pip install pyperclip'."

    # ==================================================================
    # Code: write (always) and run (armed only)
    # ==================================================================
    def save_code(self, code, filename=None):
        """Write code to the scratch directory (safe - does not execute)."""
        import uuid
        if not filename:
            filename = f"snippet_{uuid.uuid4().hex[:8]}.py"
        filename = os.path.basename(filename)  # no path traversal
        path = os.path.join(self.scratch_dir, filename)
        with open(path, "w", encoding="utf-8") as f:
            f.write(code)
        return path

    def run_python(self, code):
        """Run Python in a separate process with a timeout, in the scratch dir.
        REQUIRES the toolbox to be armed. Returns (ok, output)."""
        if not self.armed:
            return False, ("Code execution is locked. Say the arming phrase first "
                           "(for example: 'arm code execution').")
        path = self.save_code(code, f"run_{int(time.time())}.py")
        try:
            proc = subprocess.run(
                [sys.executable, path],
                cwd=self.scratch_dir,
                capture_output=True,
                text=True,
                timeout=self.CODE_TIMEOUT,
            )
            out = (proc.stdout or "").strip()
            err = (proc.stderr or "").strip()
            if proc.returncode == 0:
                return True, (out if out else "Code executed. No output produced.")
            return False, f"Code exited with error:\n{err or out}"
        except subprocess.TimeoutExpired:
            return False, f"Code execution timed out after {int(self.CODE_TIMEOUT)} seconds."
        except Exception as e:
            return False, f"Execution failed: {e}"

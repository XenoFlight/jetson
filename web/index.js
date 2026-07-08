// ==============================================================================
// Mother Dashboard Logic (plain placeholder UI - redesign later)
// ==============================================================================

document.addEventListener("DOMContentLoaded", () => {
    initOscilloscope();
    initControls();
    startPolling();
});

let isSystemActive = false;
let lastLogIndex = 0;

// Simple audio-level waveform placeholder
function initOscilloscope() {
    const canvas = document.getElementById("osc-canvas");
    const ctx = canvas.getContext("2d");

    function resizeCanvas() {
        canvas.width = canvas.parentElement.clientWidth;
        canvas.height = canvas.parentElement.clientHeight;
    }
    resizeCanvas();
    window.addEventListener("resize", resizeCanvas);

    let offset = 0;
    function drawWave() {
        ctx.fillStyle = "#fafafa";
        ctx.fillRect(0, 0, canvas.width, canvas.height);

        ctx.beginPath();
        ctx.strokeStyle = "#2e7d32";
        ctx.lineWidth = 1.5;

        const midY = canvas.height / 2;
        const width = canvas.width;

        const amp = isSystemActive ? 20 : 4;
        const freq = isSystemActive ? 0.04 : 0.015;
        const speed = isSystemActive ? 0.15 : 0.03;

        ctx.moveTo(0, midY);
        for (let x = 0; x < width; x++) {
            let noise = isSystemActive ? (Math.random() - 0.5) * 2 : 0;
            let y = midY + Math.sin(x * freq + offset) * amp +
                          Math.sin(x * (freq * 2.2) - offset) * (amp * 0.35) + noise;
            ctx.lineTo(x, y);
        }
        ctx.stroke();

        offset += speed;
        requestAnimationFrame(drawWave);
    }
    drawWave();
}

// Bind override controls and CLI submit form
function initControls() {
    const sendCommand = (cmdText) => {
        fetch("/api/command", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: jsonPostString({"command": cmdText})
        }).catch(err => console.error("Error pushing command:", err));
    };

    // Helper helper to format JSON body safely
    function jsonPostString(obj) {
        return JSON.stringify(obj);
    }

    // Button Overrides
    document.getElementById("btn-toggle-wake").addEventListener("click", () => {
        if (isSystemActive) {
            sendCommand("standby");
        } else {
            sendCommand("wake up");
        }
    });

    document.getElementById("btn-stop").addEventListener("click", () => sendCommand("stop"));
    document.getElementById("btn-toggle-camera").addEventListener("click", () => sendCommand("toggle camera"));
    document.getElementById("btn-toggle-voice").addEventListener("click", () => sendCommand("toggle voice"));

    // CLI input submission
    const cliForm = document.getElementById("cli-form");
    const cliInput = document.getElementById("cli-input");
    const termLog = document.getElementById("terminal-log");

    cliForm.addEventListener("submit", (e) => {
        e.preventDefault();
        const cmdVal = cliInput.value.trim();
        if (!cmdVal) return;

        // Immediately append to local UI terminal log
        const entry = document.createElement("div");
        entry.className = "log-entry user-msg";
        entry.innerText = `You: ${cmdVal}`;
        termLog.appendChild(entry);
        termLog.scrollTop = termLog.scrollHeight;

        // Post command to server
        sendCommand(cmdVal);
        cliInput.value = "";
    });
}

// Periodic server polling
function startPolling() {
    setInterval(() => {
        fetch("/api/status")
            .then(res => {
                if (!res.ok) throw new Error("Offline");
                return res.json();
            })
            .then(data => updateUI(data))
            .catch(() => {
                document.getElementById("metric-link").innerText = "Disconnected";
                document.getElementById("metric-link").className = "value text-warning";
                document.getElementById("system-state-indicator").innerText = "Offline";
                document.getElementById("state-dot").className = "blinking-dot standby";
            });
    }, 400);
}

// Render server telemetry changes to the screen
function updateUI(data) {
    // 1. Connection indicators
    document.getElementById("metric-link").innerText = "Connected";
    document.getElementById("metric-link").className = "value text-glow text-success";

    const stateInd = document.getElementById("system-state-indicator");
    const stateDot = document.getElementById("state-dot");

    const state = (data.state || "").toLowerCase();
    stateInd.innerText = state.charAt(0).toUpperCase() + state.slice(1);
    isSystemActive = (state === "active");

    if (isSystemActive) {
        stateInd.style.color = "#2e7d32";
        stateDot.className = "blinking-dot";
    } else {
        stateInd.style.color = "#b06d00";
        stateDot.className = "blinking-dot standby";
    }

    // 2.5 Subsystem flags + live camera preview
    setFlag("flag-mic", data.mic);
    setFlag("flag-cam", data.camera);
    setFlag("flag-vp", data.voiceprint);
    setFlag("flag-speaking", data.speaking);
    updateCameraPreview(!!data.camera);

    // 4. Update dialogue terminal history logs
    const termLog = document.getElementById("terminal-log");
    if (data.logs && data.logs.length > lastLogIndex) {
        for (let i = lastLogIndex; i < data.logs.length; i++) {
            const logLine = data.logs[i];
            
            const entry = document.createElement("div");
            if (logLine.startsWith("Unknown voice:")) {
                // Speaker badge: unverified guest voices render distinctly
                entry.className = "log-entry guest-msg";
                entry.innerText = "⚠ " + logLine;
                termLog.appendChild(entry);
            } else if (logLine.startsWith("Zoey:")) {
                entry.className = "log-entry zoey-msg";
                entry.innerText = "☆ " + logLine;
                termLog.appendChild(entry);
            } else if (logLine.startsWith("You (Voice):") || logLine.startsWith("You:")) {
                entry.className = "log-entry user-msg";
                entry.innerText = logLine;
                termLog.appendChild(entry);
            } else if (logLine.startsWith("Mother:")) {
                entry.className = "log-entry mother-msg";
                entry.innerText = logLine;
                termLog.appendChild(entry);
            } else {
                entry.className = "log-entry system-msg";
                entry.innerText = logLine;
                termLog.appendChild(entry);
            }
        }
        lastLogIndex = data.logs.length;
        termLog.scrollTop = termLog.scrollHeight;
    }
}

// Toggle a subsystem flag chip on/off
function setFlag(id, on) {
    const el = document.getElementById(id);
    if (el) el.className = on ? "flag on" : "flag";
}

// Live camera preview: refresh /api/frame while the visual sensor is active
let camTimer = null;
function updateCameraPreview(active) {
    const container = document.getElementById("cam-container");
    const title = document.getElementById("cam-title");
    const img = document.getElementById("cam-preview");
    if (!container || !img) return;

    if (active && !camTimer) {
        container.style.display = "block";
        if (title) title.style.display = "block";
        camTimer = setInterval(() => {
            img.src = "/api/frame?ts=" + Date.now();
        }, 900);
    } else if (!active && camTimer) {
        clearInterval(camTimer);
        camTimer = null;
        container.style.display = "none";
        if (title) title.style.display = "none";
        img.src = "";
    }
}

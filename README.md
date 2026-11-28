# PitWatch AI 🏎️🎙️

**Edge-first multimodal radio, live telemetry, and competitor intent intelligence engine for Formula 1.**

PitWatch AI aggregates, processes, and correlates real-time Formula 1 timing, telemetry, weather, race control, and team communications into a unified low-latency REST & WebSocket API.

---

## 🎯 Architecture Overview

PitWatch AI acts as a unified ingestion and intelligence API integrating:
- **F1 Live Timing SignalR Core (`livef1`):** Real-time FIA timing, `Position.z` GPS coordinates (~4 Hz), `CarData.z` vehicle telemetry, `TimingStats`, `ExtrapolatedClock`, weather, and race control messages.
- **[OpenF1](https://openf1.org/):** Live and historical telemetry, lap intervals, sector times, and team radio feeds over REST/WebSockets.
- **[Jolpica-F1 (Ergast successor)](https://github.com/jolpica/jolpica-f1):** Historical race data, driver standings, results, and season records.
- **[FastF1](https://github.com/theOehrly/Fast-F1):** High-precision car telemetry (speed, throttle, brake, gear, DRS), micro-sector deltas, and client-side BYOK F1 TV authentication.

```
                  ┌──────────────────────────────────────────────┐
                  │            DUAL INGESTION LAYER              │
                  │  - Live: F1 SignalR Core / OpenF1 Feeds      │
                  │  - Historical: OpenF1, FastF1 & Jolpica-F1   │
                  └──────────────────────┬───────────────────────┘
                                         │
                                         ▼
                  ┌──────────────────────────────────────────────┐
                  │        STATE, SYNC & ACOUSTIC ENGINE         │
                  │  - LiveSessionState & Track Centerlines      │
                  │  - Optional 0–60s TV Broadcast Sync Buffer   │
                  │  - DeepFilterNet + Silero VAD + Whisper      │
                  └──────────────────────┬───────────────────────┘
                                         │
                                         ▼
                  ┌──────────────────────────────────────────────┐
                  │     TELEMETRY & STRATEGY CORRELATION         │
                  │  - Sector / lap deltas & tyre degradation    │
                  │  - Competitor bluff & threat matrix          │
                  └──────────────────────┬───────────────────────┘
                                         │
                                         ▼
                  ┌──────────────────────────────────────────────┐
                  │          DEVELOPER API & STREAMING           │
                  │  - WebSocket: /v1/stream/positions, /intents │
                  │  - REST: /v1/telemetry, /v1/weather, /delay  │
                  └──────────────────────────────────────────────┘
```

---

## 🚀 Key Capabilities

- **Live SignalR Core Ingestion (`--live --source livef1`):** Chronologically paced decoding of compressed FIA `Position.z` and `CarData.z` batches alongside live timing, personal/session best sectors, countdown clocks, weather, and race control events.
- **TV Broadcast Sync Delay Buffer (0–60 s):** Optional ring buffer that delays all live outputs (positions, timing tower, telemetry traces, weather, and race control) uniformly to match delayed TV/stream broadcasts. Defaults to `0s` (zero-overhead direct live pass-through) and can be disabled completely via `--no-delay-buffer` or `PITWATCH_DELAY_BUFFER=0`.
- **Historical Replay Engine:** Stream recorded sessions at configurable playback speeds (`--speed 1.0` to `10.0`), starting laps (`--lap`), and continuous looping (`--loop`) for development and off-session testing.
- **Acoustic & Tactical Intent Pipeline:** Noise suppression (DeepFilterNet), voice activity detection (Silero VAD), F1-prompted transcription (Faster-Whisper), and strategy correlation.

---

## 🛡️ Fair Use & BYOK Model

PitWatch AI adheres to a strict client-side **Bring-Your-Own-Key (BYOK)** model. The open-source engine never hosts, resells, or stores proprietary F1 TV broadcast media or credentials. It operates strictly as a local processing pipeline using public open APIs and your own local F1 TV session authentication for personal analytical and educational use.

---

## 🛠️ Getting Started (Fresh Workstation Setup)

### 1. Prerequisites
- **Python 3.11+** (recommended: 3.11 or 3.12)
- **Git**
- *(Optional)* **FFmpeg** — required only for audio stream processing
- *(Optional)* **NVIDIA GPU with CUDA** — for local Faster-Whisper acceleration

### 2. Clone & Create Virtual Environment

#### Windows (PowerShell)
```powershell
git clone https://github.com/inputAIoutput/pitwatch-ai.git
cd pitwatch-ai
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

#### Linux / macOS
```bash
git clone https://github.com/inputAIoutput/pitwatch-ai.git
cd pitwatch-ai
python3 -m venv .venv
source .venv/bin/activate
```

### 3. Install Dependencies

#### Option A — Lightweight Telemetry & Live Timing Install (Recommended for Quick Setup)
Installs everything required for live SignalR Core streaming, historical replay, FastAPI server, and tests (without downloading PyTorch/Whisper weights):
```bash
pip install --upgrade pip
pip install fastapi "uvicorn[standard]" websockets pydantic httpx requests fastf1 numpy pandas python-dotenv signalrcore pytest pytest-asyncio
```

#### Option B — Full Install (Includes Acoustic / Whisper Packages)
```bash
pip install --upgrade pip
pip install -r requirements.txt
pip install signalrcore requests pytest pytest-asyncio
```

> **Note:** `signalrcore` and `requests` are required for `--live --source livef1` SignalR Core streaming.

---

### 4. (Optional) Authenticate F1 TV for Live Telemetry & GPS (BYOK)

Live F1 timing, sectors, weather, and race control work over SignalR Core without authentication, **however** real-time ~4 Hz FIA GPS positions (`Position.z`) and car telemetry (`CarData.z`) require your own F1 TV subscription token stored locally via FastF1.

Run once on each workstation:

#### Windows (PowerShell)
```powershell
.\.venv\Scripts\python.exe -m fastf1 auth f1tv --authenticate
```

#### Linux / macOS
```bash
./.venv/bin/python -m fastf1 auth f1tv --authenticate
```

Follow the browser login prompt. FastF1 caches the JWT locally on your machine (on Windows: `%LOCALAPPDATA%\fastf1\fastf1\f1auth.json`). PitWatch AI automatically reads this local token on startup.

Alternatively, you can pass credentials explicitly via CLI or environment variable:
- `--token <YOUR_JWT_OR_OAUTH_TOKEN>` (or environment variable `F1_TOKEN`)
- `--f1-cookie "<YOUR_F1_COOKIE>"`

---

## ▶️ Running the Backend Server

Always run commands from the `pitwatch-ai` repository root with the virtual environment activated (or invoke `.\.venv\Scripts\python.exe` directly on Windows).

### Mode 1: Live F1 Session (SignalR Core — Recommended)
Starts the live SignalR Core stream and serves REST + WebSocket APIs on `http://127.0.0.1:8000`:

```bash
python -u src/pitwatch/cli.py --live --source livef1 --race qatar --serve --host 127.0.0.1 --port 8000
```

- When a live F1 session is active, `SessionInfo` automatically updates the active circuit, session type, and session key.
- You can pass any supported `--race` alias (`qatar`, `las vegas`, `interlagos`, `austin`, `singapore`, `silverstone`, `monza`, `monaco`, `abu dhabi`, `sepang`) or an explicit `--session <SESSION_KEY>`.

#### With TV Broadcast Sync Delay
To start immediately with a synchronized broadcast delay (e.g., 25 seconds behind live):
```bash
python -u src/pitwatch/cli.py --live --source livef1 --race qatar --delay 25 --serve --host 127.0.0.1 --port 8000
```
- Valid range: `0` to `60` seconds (`0` = live pass-through).
- Delay can also be adjusted live at runtime via `POST /v1/stream/delay` with `{"delay_seconds": 25}`.

#### Completely Disabling the Delay Ring Buffer
If you want the backend to run without allocating or recording into the delay ring buffer at all:
```bash
python -u src/pitwatch/cli.py --live --source livef1 --race qatar --no-delay-buffer --serve --host 127.0.0.1 --port 8000
```
Or via environment variable before starting:
- Windows PowerShell: `$env:PITWATCH_DELAY_BUFFER = "0"`
- Linux / macOS: `export PITWATCH_DELAY_BUFFER=0`

---

### Mode 2: Historical Replay (Best for Testing Between Live Sessions)
When no live Formula 1 session is running, launch a historical replay session so API clients can receive realistic telemetry, positions, and timing updates:

```bash
python -u src/pitwatch/cli.py --session 11420 --lap 1 --speed 1.0 --loop --serve --host 127.0.0.1 --port 8000
```

Useful replay flags:
- `--session <KEY>` or `--race "<name>"` — select a historical session (e.g., `11420` Las Vegas, `11412` Interlagos, `9558` Silverstone, `9662` Abu Dhabi).
- `--speed <float>` — playback multiplier (e.g., `1.0`, `2.0`, `5.0`).
- `--lap <int>` — starting lap (`1` for race start, `0` for pre-race grid).
- `--loop` — continuously restart when the session ends.

---

### Mode 3: OpenF1 Live REST Stream
If using an OpenF1 OAuth/Bearer token instead of SignalR Core:
```bash
python -u src/pitwatch/cli.py --live --source openf1 --token <OPENF1_TOKEN> --serve --host 127.0.0.1 --port 8000
```

---

## ✅ Verifying the Running Server

Once started, confirm the server is healthy:
- **Interactive API Docs (Swagger UI):** `http://127.0.0.1:8000/docs`
- **Live Telemetry Snapshot:** `http://127.0.0.1:8000/v1/telemetry/live`
- **Current Weather & Session Clock:** `http://127.0.0.1:8000/v1/weather/current`
- **TV Sync Delay Status:** `http://127.0.0.1:8000/v1/stream/delay`
- **Live Positions WebSocket:** `ws://127.0.0.1:8000/v1/stream/positions?interval=0.2`

### Quick CLI Health Check (PowerShell)
```powershell
Invoke-RestMethod http://127.0.0.1:8000/v1/stream/delay
```

### Quick CLI Health Check (Linux / macOS)
```bash
curl http://127.0.0.1:8000/v1/stream/delay
```

---

## 📡 Key API Endpoints

| Protocol | Endpoint | Description |
| --- | --- | --- |
| `WS` | `/v1/stream/positions?interval=0.2` | 5 Hz live car positions, timing tower, telemetry, sectors, weather, race control, and delay status |
| `WS` | `/v1/stream/intents` | Real-time classified team radio intents and strategic alerts |
| `GET` | `/v1/telemetry/live` | Current driver telemetry & timing snapshot (delay-aware when TV sync is active) |
| `GET` | `/v1/weather/current` | Track/air temperature, humidity, wind, rain status, session clock, and track warnings |
| `GET` | `/v1/session/current` | Active session metadata, lap count, and circuit info |
| `GET` | `/v1/session/race-control` | Live FIA race control flags and messages |
| `GET` / `POST` | `/v1/stream/delay` | Inspect or update TV broadcast sync delay (`{"delay_seconds": 0..60}`) |
| `GET` | `/v1/calendar/active-and-upcoming` | Current and upcoming Formula 1 schedule |
| `GET` | `/v1/strategy/threat-matrix` | Undercut vulnerability and rejoin traffic analysis |
| `POST` | `/v1/replay/{play,pause,seek-lap,speed}` | Historical replay transport controls |

### WebSocket `/v1/stream/intents` Payload Example
```json
{
  "timestamp": "2026-06-28T14:24:12.182Z",
  "session_time": 3241.4,
  "driver": "NOR",
  "car_number": 4,
  "lap": 24,
  "raw_transcript": "Left front is crying, mate. Box opposite 44.",
  "intent_category": "TYRE_DEGRADATION_AND_BOX_CALL",
  "confidence": 0.96,
  "coded_elements": {
    "tyre_state": "CRITICAL_GRAINING",
    "tactical_instruction": "BOX_OPPOSITE_CAR_44"
  },
  "telemetry_verification": {
    "microsector_delta_loss": "+0.142s in Turn 9",
    "bluff_probability": 0.04
  }
}
```

---

## 🧪 Running Tests

Run the TV sync delay buffer test suite:
```bash
pytest tests/test_delay_buffer.py -v
```

---

## 📜 License

Licensed under the GNU Affero General Public License v3.0 ([AGPL-3.0](LICENSE)).

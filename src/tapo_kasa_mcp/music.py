"""Music sync: a light strip pulses to whatever this PC is playing (Spotify, a browser, ...).

It drives the strip's own music mode, the one the Tapo app feeds from the phone's
microphone (`com.tplink.iot.musicphonerhythm` in the app). The protocol, as read from
the app and checked on an L920 (firmware 1.4.4, `music_rhythm` component version 3):

1. Over the normal encrypted device API: `get_music_rhythm_crypto` returns a one-off
   AES key and IV (base64) and a UDP port; `start_music_rhythm` / `stop_music_rhythm`
   switch the mode on and off.
2. On each beat, one UDP datagram to that port: a 16-byte big-endian header
   (version 1, 0, payload length, type 1, 0, 0, sequence number, CRC32 of the whole
   packet) followed by base64 (76-character lines) of AES-128-CBC/PKCS7 encrypted JSON:
   `{"method":"play_music_rhythm","params":{"color_state":[h,s,b,0],"delta_db":100}}`.
   Newer strips (component version 4+) take `{"type","volume","color_state"}` instead.

Field names are snake_case and the fourth colour value must be a number: with
camelCase names, or `null` there, the strip ignores the frames.

The app sends a frame only on a beat; the strip animates between frames itself. Here
the beats come from a loopback recording of the PC's speakers instead of a microphone.
"""

from __future__ import annotations

import base64
import json
import logging
import socket
import struct
import threading
import time
import zlib
from collections import deque
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

HEADER_PLACEHOLDER = (-1371942843) & 0xFFFFFFFF  # written before the CRC is computed, as the app does
BLOCK = 1024
SAMPLE_RATE = 44100
REFRESH_SECONDS = 600
SILENCE_RMS = 0.003
RESCAN_AFTER_SILENCE = 3.0  # seconds of silence before looking for the output that has sound



# ---------------- wire format ----------------


def encrypt_payload(key: bytes, iv: bytes, text: str) -> bytes:
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    padder = padding.PKCS7(128).padder()
    data = padder.update(text.encode()) + padder.finalize()
    enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    return base64.encodebytes(enc.update(data) + enc.finalize())  # = Android Base64.DEFAULT


def frame_packet(seq: int, payload: bytes) -> bytes:
    head = struct.pack(">BBHBBHII", 1, 0, len(payload), 1, 0, 0, seq + 1, HEADER_PLACEHOLDER)
    buf = bytearray(head + payload)
    buf[12:16] = struct.pack(">I", zlib.crc32(buf) & 0xFFFFFFFF)
    return bytes(buf)


def frame_params(version: int, hue: int, saturation: int, brightness: int, volume: int) -> dict[str, Any]:
    color = [int(hue), int(saturation), max(1, min(100, int(brightness))), 0]
    if version >= 4:
        return {"type": "energy", "volume": max(0, min(100, int(volume))), "color_state": color}
    return {"color_state": color, "delta_db": 100}


def frame_json(params: dict[str, Any]) -> str:
    return json.dumps({"method": "play_music_rhythm", "params": params}, separators=(",", ":"))


# ---------------- listening: beats, loudness, mood ----------------


@dataclass
class Beat:
    intensity: float  # 0-1, how strong the onset was
    volume: int  # 0-100, overall loudness
    predicted: bool = False  # filled in from the tempo, not heard as an onset


@dataclass
class Listen:
    beat: Beat | None
    level: float  # 0-1 loudness, auto-gained to the recent loudest
    mood: float  # 0 calm/dark - 1 intense/bright, slow-moving


# Sensitivity 1-5 -> how many standard deviations an onset must stand out.
SENSITIVITY_K = {1: 2.2, 2: 1.8, 3: 1.5, 4: 1.25, 5: 1.0}
ONSET_FLOOR = 0.5  # weaker rises are ripple from steady sound (a held note scores ~0.1, a kick 3+)
LOCK_CONFIDENCE = 0.3  # comb score above which the tempo grid is trusted
FILL_AFTER = 0.06  # s past an expected beat with no onset before it is filled in
ACCENT_K = 1.6  # an off-grid onset this many times the threshold still flashes


class BeatTracker:
    """Finds beats as bass onsets, locked to the song's tempo once it is clear.

    Onset strength is the rise in log bass spectrum between blocks (spectral flux). The
    tempo comes from the last 6 s of onsets. With a confident tempo, onsets near the
    expected beat move the grid gently, a beat the audio briefly hides is filled in on
    time (at most 4 in a row), and only strong off-beat hits flash in between. Without
    one, any onset clearly above the recent level counts, at most one every 0.3 s.
    """

    def __init__(self, sensitivity: int = 3, sample_rate: int = SAMPLE_RATE):
        if sensitivity not in SENSITIVITY_K:
            raise ValueError("sensitivity must be 1-5")
        import numpy as np

        self._np = np
        self.k = SENSITIVITY_K[sensitivity]
        self.dt = BLOCK / sample_rate
        freqs = np.fft.rfftfreq(BLOCK, 1 / sample_rate)
        self._band = (freqs >= 30) & (freqs <= 250)
        self._weights = np.where(freqs[self._band] <= 150, 1.0, 0.5)  # kick first, then bass/low toms
        self._centroid_freqs = freqs
        self._window = np.hanning(BLOCK)
        self._prev: Any = None
        self._onsets: deque[float] = deque(maxlen=int(6.0 / self.dt))
        self._clock = 0.0
        self._next_tempo = 3.0
        self._last_beat = -1e9
        self._grid: float | None = None
        self._fills = 0
        self.period: float | None = None
        self.confidence = 0.0
        self._peak_rms = 0.02
        self._mood = 0.5
        self._loud_long = 0.0

    def _estimate_tempo(self) -> None:
        """Beat period from the onset autocorrelation, scored as a comb (P, 2P and 4P).

        Kick patterns are often syncopated (hits at 0 and 3/8 of a bar), which puts
        strong peaks at off-beat lags; a period whose multiples also line up is the pulse.
        """
        np = self._np
        o = np.array(self._onsets)
        o = o - o.mean()
        ac = np.correlate(o, o, "full")[len(o) - 1 :]
        if ac[0] <= 0:
            self.confidence = 0.0
            return
        ac = ac / ac[0]
        span = len(o) * self.dt

        def at(lag: float) -> float:
            i = lag / self.dt
            j = int(i)
            if j + 1 >= len(ac):
                return 0.0
            return max(0.0, float(ac[j] * (1 - (i - j)) + ac[j + 1] * (i - j)))

        best = (0.0, 0.5, 0.0)
        for period in np.arange(0.333, 0.857, self.dt / 4):  # 70-180 BPM
            score = at(period) + 0.5 * at(2 * period)
            if 4 * period < 0.75 * span:
                score += 0.25 * at(4 * period)
            prior = float(np.exp(-0.5 * np.log2(period / 0.5) ** 2))  # lean towards ~120 BPM
            if score * prior > best[0]:
                best = (score * prior, float(period), score)
        _, period, score = best
        if self.period and abs(period - self.period) / self.period < 0.06:
            period = 0.8 * self.period + 0.2 * period  # same tempo: smooth it
        self.period = period
        self.confidence = score
        if score >= LOCK_CONFIDENCE:
            self._align_phase(np.array(self._onsets))

    def _align_phase(self, onsets: Any) -> None:
        """Put the grid where the onsets of the last few seconds land best.

        Without this a grid anchored on an off-beat kick stays half a beat out, and the
        real downbeats show up as extra flashes next to filled-in ones.
        """
        np = self._np
        steps = self.period / self.dt
        n = len(onsets)
        weights = np.exp(-np.arange(n)[::-1] * self.dt / 3.0)  # recent onsets count more
        scored = onsets * weights
        best_k, best = 0, -1.0
        for k in range(int(steps) + 1):  # k blocks back from now = the latest beat
            idx = np.round(n - 1 - k - np.arange(0, n / steps) * steps).astype(int)
            idx = idx[idx >= 0]
            total = float(scored[idx].sum() + 0.5 * scored[np.clip(idx - 1, 0, None)].sum()
                          + 0.5 * scored[np.clip(idx + 1, 0, n - 1)].sum())
            if total > best:
                best_k, best = k, total
        latest = self._clock - best_k * self.dt
        if self._grid is None:
            self._grid = latest
            return
        off = (self._grid - latest) % self.period
        off = min(off, self.period - off)
        if off > 0.15 * self.period:  # out of phase: move to the better grid
            self._grid = latest if latest <= self._clock else latest - self.period
            self._fills = 0

    def feed(self, mono: Any) -> Listen:
        np = self._np
        self._clock += self.dt
        spectrum = np.abs(np.fft.rfft(mono[:BLOCK] * self._window))
        mag = np.log1p(100 * spectrum[self._band])
        flux = 0.0 if self._prev is None else float((np.maximum(mag - self._prev, 0) * self._weights).sum())
        self._prev = mag
        self._onsets.append(flux)
        rms = float(np.sqrt(np.mean(mono**2)))

        # loudness with automatic gain, and a slow "mood" from loudness and brightness of the sound
        self._peak_rms = max(rms, self._peak_rms * 0.9995, 0.02)
        level = min(1.0, rms / self._peak_rms)
        total = float(spectrum.sum())
        centroid = float((spectrum * self._centroid_freqs).sum() / total) if total > 0 else 0.0
        bright = min(1.0, max(0.0, (centroid - 800) / 2500))
        self._loud_long += (level - self._loud_long) * 0.01
        self._mood += ((0.65 * self._loud_long + 0.35 * bright) - self._mood) * 0.01

        if self._clock >= self._next_tempo and len(self._onsets) >= int(3.0 / self.dt):
            self._estimate_tempo()
            self._next_tempo = self._clock + 1.0
        beat = None
        if rms >= SILENCE_RMS and len(self._onsets) >= int(1.0 / self.dt):
            beat = self._decide(rms)
        else:
            self._fills = 0
        return Listen(beat=beat, level=level, mood=self._mood)

    def _decide(self, rms: float) -> Beat | None:
        np = self._np
        o = self._onsets
        recent = np.array(list(o)[-int(1.5 / self.dt) : -1])
        mean, std = float(recent.mean()), float(recent.std()) + 1e-9
        cand = o[-2]
        is_peak = o[-2] > o[-3] and o[-2] >= o[-1] and cand > ONSET_FLOOR  # a local peak, not a ripple
        t = self._clock - self.dt  # the peak was the previous block
        strength = (cand - mean) / std
        db = 20 * np.log10(max(rms, 1e-6))
        volume = int(max(0, min(100, (db + 50) * 2)))

        def flash(predicted: bool = False) -> Beat:
            self._last_beat = self._clock
            intensity = 0.45 if predicted else min(1.0, max(0.0, (strength - self.k) / (2 * self.k) + 0.35))
            return Beat(intensity=intensity, volume=volume, predicted=predicted)

        if self.period is None or self.confidence < LOCK_CONFIDENCE:
            self._grid = None
            if is_peak and strength > self.k and self._clock - self._last_beat >= 0.3:
                self._grid = t
                return flash()
            return None

        period = self.period
        if self._grid is None:  # first beat after locking: wait for a clear onset to anchor on
            if is_peak and strength > self.k and self._clock - self._last_beat >= 0.3:
                self._grid, self._fills = t, 0
                return flash()
            return None
        expected = self._grid + period
        while expected < t - 0.5 * period:  # audio paused or we fell behind: step the grid on
            expected += period
            self._fills = 0
        window = 0.2 * period
        on_time = abs(t - expected) <= window
        if is_peak and strength > 0.6 * self.k and on_time:
            self._grid = expected + 0.5 * (t - expected)  # follow tempo drift, without jitter
            self._fills = 0
            return flash() if self._clock - self._last_beat >= 0.15 else None
        if self._clock >= expected + FILL_AFTER and self._grid < expected - 0.5 * period:
            self._grid = expected  # no onset where the beat should be
            self._fills += 1
            if self._fills <= 4 and self._clock - self._last_beat >= 0.5 * period:
                return flash(predicted=True)
            return None
        clear_of_beats = expected - t >= 0.35 * period and t - self._grid >= 0.25 * period
        if is_peak and strength > ACCENT_K * self.k and clear_of_beats and self._clock - self._last_beat >= 0.25:
            return flash()  # a strong off-beat hit (syncopated kick): flash, keep the grid
        return None


# Kept for callers of the first version.
BeatDetector = BeatTracker


# ---------------- deciding what the strip shows ----------------

FRAME_GAP = 0.2  # the strip fades into each frame; faster than ~5 frames/s it flickers


def mood_hue(mood: float) -> float:
    """Calm -> blue (230), building -> purple/magenta, intense -> red/orange (10)."""
    return (230 + max(0.0, min(1.0, mood)) * 140) % 360


class LightShow:
    """Turns what was heard into frames: a peak on each beat, a loudness glow in between."""

    def __init__(self, brightness: int = 100, palette: list[list[int]] | None = None):
        self.brightness = brightness
        self.palette = palette
        self.beats = 0
        self._env = 0.0
        self._last_sent = -1e9
        self._last: tuple[int, int, int] | None = None
        self._hue_offset = 0.0
        self._swing = 1

    def _color(self, mood: float) -> tuple[int, int]:
        if self.palette:
            h, s = self.palette[(self.beats - 1) % len(self.palette)] if self.beats else self.palette[0]
            return int(h), int(s)
        return int((mood_hue(mood) + self._hue_offset) % 360), 100

    def step(self, now: float, heard: Listen) -> tuple[int, int, int] | None:
        """The (hue, saturation, brightness) to send now, or None."""
        self._env = max(heard.level, self._env * 0.93)
        if heard.beat is not None:
            self.beats += 1
            self._swing = -self._swing
            self._hue_offset = self._swing * (12 + 28 * heard.beat.intensity)
            h, s = self._color(heard.mood)
            b = round(self.brightness * (0.72 + 0.28 * heard.beat.intensity))
            return self._send(now, (h, s, max(1, b)))
        if now - self._last_sent < FRAME_GAP:
            return None
        self._hue_offset *= 0.85  # drift back towards the mood colour
        h, s = self._color(heard.mood)
        b = max(1, round(self.brightness * (0.1 + 0.5 * self._env)))
        if self._last and abs(b - self._last[2]) < 3 and abs(h - self._last[0]) < 4:
            return None
        return self._send(now, (h, s, b))

    def _send(self, now: float, frame: tuple[int, int, int]) -> tuple[int, int, int]:
        self._last_sent, self._last = now, frame
        return frame


# ---------------- a running session ----------------


@dataclass
class Session:
    key: bytes
    iv: bytes
    port: int


@dataclass
class MusicSync:
    """Listens to the PC and drives one strip from a background thread until stop() is called."""

    host: str
    version: int
    palette: list[list[int]] | None = None  # None: colours follow the music's mood
    brightness: int = 100
    sensitivity: int = 3
    delay_ms: int = 0  # hold frames back, e.g. for a Bluetooth speaker that plays late
    beats: int = 0
    frames: int = 0
    tempo_bpm: int | None = None
    error: str | None = None
    listening_to: str | None = None
    level: float = 0.0  # recent loudness (RMS) of the captured audio
    started_at: float = field(default_factory=time.time)
    _session: Session | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _stop: threading.Event = field(default_factory=threading.Event)
    _thread: threading.Thread | None = None

    def set_session(self, session: Session) -> None:
        with self._lock:
            self._session = session

    def start(self) -> None:
        BeatTracker(self.sensitivity)  # validate settings before the thread starts
        if not 0 <= self.delay_ms <= 1000:
            raise ValueError("delay_ms must be 0-1000")
        import soundcard  # noqa: F401 - first import sets up COM; it fails if done inside the worker

        self._thread = threading.Thread(target=self._run, name=f"music-{self.host}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _send(self, sock: socket.socket, frame: tuple[int, int, int], volume: int) -> None:
        with self._lock:
            session = self._session
        if session is None:
            return
        params = frame_params(self.version, frame[0], frame[1], frame[2], volume)
        payload = encrypt_payload(session.key, session.iv, frame_json(params))
        sock.sendto(frame_packet(self.frames, payload), (self.host, session.port))
        self.frames += 1

    def _run(self) -> None:
        try:
            _com_init()
            import numpy as np

            tracker = BeatTracker(self.sensitivity)
            show = LightShow(self.brightness, self.palette)
            pending: deque[tuple[float, tuple[int, int, int], int]] = deque()
            delay = self.delay_ms / 1000
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                while not self._stop.is_set():
                    output = pick_output()
                    self.listening_to = output.name
                    try:
                        with output.recorder(samplerate=SAMPLE_RATE, blocksize=BLOCK) as rec:
                            quiet = 0.0
                            while not self._stop.is_set() and quiet < RESCAN_AFTER_SILENCE:
                                data = rec.record(numframes=BLOCK)
                                now = time.monotonic()
                                mono = data.mean(axis=1) if data.ndim > 1 else data
                                if len(mono) < BLOCK:
                                    mono = np.pad(mono, (0, BLOCK - len(mono)))
                                rms = float(np.sqrt(np.mean(mono**2)))
                                self.level = 0.9 * self.level + 0.1 * rms
                                quiet = quiet + BLOCK / SAMPLE_RATE if rms < SILENCE_RMS else 0.0
                                heard = tracker.feed(mono)
                                if heard.beat is not None:
                                    self.beats += 1
                                if tracker.period and tracker.confidence >= 0.2:
                                    self.tempo_bpm = round(60 / tracker.period)
                                frame = show.step(now, heard)
                                if frame is not None:
                                    volume = heard.beat.volume if heard.beat else int(heard.level * 100)
                                    pending.append((now + delay, frame, volume))
                                while pending and pending[0][0] <= now:
                                    _, due, vol = pending.popleft()
                                    self._send(sock, due, vol)
                        self.error = None
                    except Exception as e:  # noqa: BLE001 - e.g. a Bluetooth speaker went away
                        self.error = f"{type(e).__name__}: {e}"
                        self._stop.wait(1.0)
        except Exception as e:  # noqa: BLE001 - surfaced through status()
            self.error = f"{type(e).__name__}: {e}"
            log.warning("music sync for %s stopped: %s", self.host, self.error)

    def status(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "running": self.running,
            "beats": self.beats,
            "frames_sent": self.frames,
            "seconds": round(time.time() - self.started_at),
            "colors": "palette" if self.palette else "auto (follows the music's mood)",
            "sensitivity": self.sensitivity,
            "brightness": self.brightness,
            "delay_ms": self.delay_ms,
        }
        if self.tempo_bpm:
            out["tempo_bpm"] = self.tempo_bpm
        if self.listening_to:
            out["listening_to"] = self.listening_to
            out["audio_level"] = round(self.level, 3)
        if self.error:
            out["error"] = self.error
        return out


def pick_output() -> Any:
    """Loopback of the output that is playing sound: the Windows default first, then the others.

    Spotify may play through a different device than the default (headphones, a Bluetooth
    speaker), so each one is sampled briefly. With silence everywhere, the default is used.
    """
    import numpy as np
    import soundcard as sc

    default = sc.default_speaker()
    outputs = [m for m in sc.all_microphones(include_loopback=True) if getattr(m, "isloopback", False)]
    outputs.sort(key=lambda m: m.name != default.name)
    for output in outputs:
        try:
            with output.recorder(samplerate=SAMPLE_RATE, blocksize=BLOCK) as rec:
                data = rec.record(numframes=SAMPLE_RATE // 4)
        except Exception:  # noqa: BLE001 - unplugged or busy device: try the next
            continue
        if float(np.sqrt(np.mean(data**2))) >= SILENCE_RMS:
            return output
    return next((m for m in outputs if m.name == default.name), None) or sc.get_microphone(
        id=str(default.name), include_loopback=True
    )


def _com_init() -> None:
    """WASAPI capture from a worker thread needs COM initialised on that thread."""
    try:
        import ctypes

        ctypes.windll.ole32.CoInitializeEx(None, 0)  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        pass  # not Windows


# ---------------- device calls ----------------


def music_version(dev: Any) -> int | None:
    """The strip's music_rhythm component version, or None if it has no music mode."""
    components = getattr(dev, "_components", None) or {}
    version = components.get("music_rhythm")
    return int(version) if version is not None else None


async def open_session(dev: Any) -> Session:
    reply = await dev._query_helper("get_music_rhythm_crypto", None)
    crypto = reply.get("get_music_rhythm_crypto", reply) if isinstance(reply, dict) else reply
    session = Session(base64.b64decode(crypto["key"]), base64.b64decode(crypto["iv"]), int(crypto["port"]))
    await dev._query_helper("start_music_rhythm", None)
    return session


async def close_session(dev: Any) -> None:
    await dev._query_helper("stop_music_rhythm", None)


def audio_available() -> str | None:
    """None if loopback capture can work here, else a reason."""
    try:
        import numpy  # noqa: F401
        import soundcard  # noqa: F401
    except ImportError:
        return "Music sync needs the extra audio packages: pip install 'tapo-kasa-mcp[music]'"
    return None

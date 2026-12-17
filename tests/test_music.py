import asyncio
import base64
import json
import struct
import zlib

import numpy as np
import pytest
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from kasa import Module

from tapo_kasa_mcp import music, server

KEY, IV = bytes(range(16)), bytes(range(16, 32))


def decrypt(payload: bytes) -> str:
    raw = base64.b64decode(payload)
    dec = Cipher(algorithms.AES(KEY), modes.CBC(IV)).decryptor()
    unpadder = padding.PKCS7(128).unpadder()
    return (unpadder.update(dec.update(raw) + dec.finalize()) + unpadder.finalize()).decode()


def test_frame_header_and_crc():
    payload = b"abc\n"
    pkt = music.frame_packet(41, payload)
    version, zero, length, kind, zero2, short, seq, crc = struct.unpack(">BBHBBHII", pkt[:16])
    assert (version, zero, length, kind, zero2, short, seq) == (1, 0, 4, 1, 0, 0, 42)
    assert pkt[16:] == payload
    blank = bytearray(pkt)
    blank[12:16] = struct.pack(">I", music.HEADER_PLACEHOLDER)
    assert crc == zlib.crc32(blank) & 0xFFFFFFFF


def test_payload_round_trips_and_uses_android_base64_lines():
    text = music.frame_json(music.frame_params(3, 240, 100, 80, 50)) * 3  # long enough to wrap
    payload = music.encrypt_payload(KEY, IV, text)
    lines = payload.split(b"\n")
    assert payload.endswith(b"\n") and all(len(line) <= 76 for line in lines)
    assert decrypt(payload) == text


def test_v3_frame_is_snake_case_with_numeric_fourth_value():
    body = json.loads(music.frame_json(music.frame_params(3, 120, 90, 150, 70)))
    assert body == {"method": "play_music_rhythm", "params": {"color_state": [120, 90, 100, 0], "delta_db": 100}}


def test_v4_frame_carries_type_and_volume():
    params = music.frame_params(4, 10, 20, 0, 130)
    assert params == {"type": "energy", "volume": 100, "color_state": [10, 20, 1, 0]}


def _bass_bursts(seconds=8.0, period=0.5, sr=music.SAMPLE_RATE, skip=()):
    t = np.arange(int(seconds * sr)) / sr
    rng = np.random.default_rng(1)
    signal = 0.01 * rng.standard_normal(t.size)  # quiet hiss
    hit_index = np.floor(t / period).astype(int)
    burst = ((t % period) < 0.08) & ~np.isin(hit_index, list(skip))
    signal += np.where(burst, 0.6 * np.sin(2 * np.pi * 70 * t), 0.0)
    return signal


def _listen(signal, sensitivity=3):
    tracker = music.BeatTracker(sensitivity)
    blocks = [signal[i : i + music.BLOCK] for i in range(0, len(signal) - music.BLOCK, music.BLOCK)]
    heard = [(i * music.BLOCK / music.SAMPLE_RATE, tracker.feed(block)) for i, block in enumerate(blocks)]
    return tracker, heard


def test_tracker_finds_periodic_hits_and_their_tempo():
    tracker, heard = _listen(_bass_bursts())
    beats = [h.beat for _, h in heard if h.beat]
    assert 12 <= len(beats) <= 16  # 16 hits in 8 s, minus warm-up
    assert abs(60 / tracker.period - 120) <= 4 and tracker.confidence > 0.2
    assert all(0 <= b.intensity <= 1 and 0 <= b.volume <= 100 for b in beats)


def test_tracker_fills_a_hidden_beat_but_not_forever():
    tracker, heard = _listen(_bass_bursts(seconds=10, skip={12}))  # hit 12 (6.0 s) missing
    times = [t for t, h in heard if h.beat]
    near = [t for t in times if 5.85 <= t <= 6.2]
    assert near and all(h.beat.predicted for t, h in heard if h.beat and t in near)
    silent = np.concatenate([_bass_bursts(seconds=6), np.zeros(music.SAMPLE_RATE * 4)])
    _, heard = _listen(silent)
    assert not [t for t, h in heard if h.beat and t > 6.5]


def test_tracker_ignores_silence_and_a_steady_tone():
    _, heard = _listen(np.zeros(music.SAMPLE_RATE * 3))
    assert not [h for _, h in heard if h.beat]
    t = np.arange(music.SAMPLE_RATE * 3) / music.SAMPLE_RATE
    _, heard = _listen(0.5 * np.sin(2 * np.pi * 80 * t))
    assert len([h for _, h in heard if h.beat]) <= 1


def test_tracker_rejects_bad_sensitivity():
    with pytest.raises(ValueError):
        music.BeatTracker(9)


def _heard(beat=None, level=0.5, mood=0.5):
    return music.Listen(beat=beat, level=level, mood=mood)


def test_show_peaks_on_beats_and_glows_between_without_flooding():
    show = music.LightShow(brightness=80)
    beat = music.Beat(intensity=1.0, volume=70)
    h, s, b = show.step(0.0, _heard(beat))
    assert b == 80 and s == 100
    assert show.step(0.05, _heard(level=0.2)) is None  # within the 0.2 s frame gap
    glow = show.step(0.25, _heard(level=0.2))
    assert glow is not None and glow[2] < 80
    sent = [show.step(0.3 + i * 0.023, _heard(level=(i % 7) / 7)) for i in range(200)]
    times = [0.3 + i * 0.023 for i, f in enumerate(sent) if f]
    assert all(b - a >= music.FRAME_GAP - 1e-9 for a, b in zip(times, times[1:]))


def test_show_steps_through_a_palette_on_beats():
    show = music.LightShow(palette=[[0, 100], [240, 100]])
    beat = music.Beat(intensity=0.5, volume=50)
    hues = [show.step(i, _heard(beat))[0] for i in range(4)]
    assert hues == [0, 240, 0, 240]


def test_mood_colours_run_from_blue_to_red():
    assert music.mood_hue(0) == 230
    assert 290 <= music.mood_hue(0.5) <= 310
    assert music.mood_hue(1) == 10


class Strip:
    host = "10.0.0.9"

    def __init__(self, effect_id="TapoStrip_x", enabled=1):
        self.is_on, self.queries, self.custom = True, [], []
        self.sys_info = {"lighting_effect": {"id": effect_id, "enable": enabled}}
        self._components = {"music_rhythm": 3}
        fx = type("FX", (), {"set_custom_effect": self._set_custom})()
        self.modules = {Module.LightEffect: fx}

    async def _set_custom(self, body):
        self.custom.append(body)

    async def _query_helper(self, method, params):
        self.queries.append(method)
        if method == "get_music_rhythm_crypto":
            return {method: {"key": base64.b64encode(KEY).decode(), "iv": base64.b64encode(IV).decode(),
                             "port": 56700, "timeout": 1440}}
        return {method: None}

    async def turn_on(self):
        self.is_on = True


def test_open_and_close_session():
    dev = Strip()
    session = asyncio.run(music.open_session(dev))
    assert (session.key, session.iv, session.port) == (KEY, IV, 56700)
    asyncio.run(music.close_session(dev))
    assert dev.queries == ["get_music_rhythm_crypto", "start_music_rhythm", "stop_music_rhythm"]
    assert music.music_version(dev) == 3


def test_showing_only_matches_the_effect_still_running():
    dev = Strip()
    server._sent_effects[dev.host] = {"id": "TapoStrip_x", "name": "Agent bands"}
    try:
        assert server._showing(dev)["name"] == "Agent bands"
        assert server._showing(Strip(effect_id="other")) is None
        assert server._showing(Strip(enabled=0)) is None
    finally:
        server._sent_effects.pop(dev.host, None)


def test_stop_puts_the_light_and_bands_back(monkeypatch):
    dev = Strip()
    bands = {"id": "TapoStrip_x", "name": "Agent bands"}

    async def run(target, action):
        return await action(dev)

    monkeypatch.setattr(server.registry, "run", run)
    rec = type("Rec", (), {"host": dev.host})()
    sync = music.MusicSync(dev.host, 3)
    server._music[dev.host] = server._MusicRun(sync, (rec, None), "Bat Light", {"on": True}, bands)
    result = asyncio.run(server._end_music((rec, None), put_back=True))
    assert result["name"] == "Bat Light" and result["running"] is False
    assert dev.queries == ["stop_music_rhythm"]
    assert dev.custom == [bands]
    assert dev.host not in server._music


def test_other_changes_end_music_without_putting_back(monkeypatch):
    dev = Strip()

    async def run(target, action):
        return await action(dev)

    monkeypatch.setattr(server.registry, "run", run)
    rec = type("Rec", (), {"host": dev.host})()
    server._music[dev.host] = server._MusicRun(music.MusicSync(dev.host, 3), (rec, None), "Bat Light", {"on": True},
                                               {"id": "TapoStrip_x"})
    asyncio.run(server._end_music((rec, None)))
    assert dev.queries == ["stop_music_rhythm"] and dev.custom == []


def test_music_sync_validates_before_touching_the_network():
    with pytest.raises(ValueError, match="sensitivity"):
        asyncio.run(server.music_sync("anything", sensitivity=0))
    with pytest.raises(ValueError, match="delay_ms"):
        asyncio.run(server.music_sync("anything", delay_ms=5000))
    with pytest.raises(ValueError, match="unknown color"):
        asyncio.run(server.music_sync("anything", colors=["notacolor"]))


def test_stop_when_nothing_runs():
    assert asyncio.run(server.stop_music_sync()) == {"stopped": ["music sync wasn't running"]}


def test_tracker_locks_to_the_downbeat_not_a_syncopated_kick():
    # Strong kick every 0.5 s, plus a weaker off-beat kick 0.35 s after every other one:
    # the grid must stay on the main kicks instead of anchoring half a beat out.
    sr = music.SAMPLE_RATE
    t = np.arange(int(12 * sr)) / sr
    signal = 0.01 * np.random.default_rng(2).standard_normal(t.size)
    main = (t % 0.5) < 0.08
    off = ((t % 1.0) >= 0.35) & ((t % 1.0) < 0.43)
    signal += np.where(main, 0.6 * np.sin(2 * np.pi * 70 * t), 0.0)
    signal += np.where(off, 0.35 * np.sin(2 * np.pi * 70 * t), 0.0)
    tracker, heard = _listen(signal, sensitivity=3)
    late = [ti for ti, h in heard if h.beat and ti > 6]
    on_grid = [ti for ti in late if min(ti % 0.5, 0.5 - ti % 0.5) < 0.07]
    assert abs(60 / tracker.period - 120) <= 4
    assert len(on_grid) >= 10 and len(on_grid) >= 0.75 * len(late)

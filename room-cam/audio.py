"""Sound: the camera microphone (for clips and live listening) and the laptop speakers (talk-back)."""

import collections
import logging
import threading
import time
import wave

import numpy as np

log = logging.getLogger("roomcam")

BLOCK_SECONDS = 0.1   # microphone chunk length
KEEP_SECONDS = 15     # how much recent sound is kept in memory (covers the pre-roll)


def _sounddevice():
    import sounddevice as sd  # imported lazily so Room Cam still runs if it isn't installed
    return sd


def _refresh_devices(sd):
    """Make PortAudio notice microphones/speakers that were unplugged or plugged in."""
    try:
        sd._terminate()
        sd._initialize()
    except Exception:
        pass


class Microphone:
    """Listens to the microphone all the time and keeps the last few seconds.

    Each chunk is (seq, start_time, pcm_full_rate, pcm_half_rate). The half-rate copy is sent to
    phones for live listening (less data); the full-rate copy goes into recorded clips.
    """

    def __init__(self, cfg):
        self.want = str(cfg["audio_device"]).strip()
        self.cond = threading.Condition()
        self.chunks = collections.deque(maxlen=int(KEEP_SECONDS / BLOCK_SECONDS))
        self.seq = 0
        self.rate = 48000
        self.device = None
        self.status = "starting"
        self.level = 0.0
        self.last_chunk_at = 0.0
        self._stream = None
        self._opened_at = 0.0

    @property
    def available(self):
        return time.time() - self.last_chunk_at < 3

    def start(self):
        if self.want.lower() == "off":
            self.status = "turned off in config.json"
            return
        threading.Thread(target=self._run, name="microphone", daemon=True).start()

    def _push(self, pcm, t_start):
        half = pcm[: len(pcm) // 2 * 2].reshape(-1, 2).mean(axis=1).astype(np.int16)
        rms = float(np.sqrt(np.mean(pcm.astype(np.float32) ** 2))) if len(pcm) else 0.0
        level = max(0.0, min(100.0, (20 * np.log10(max(rms, 1.0) / 32768) + 60) / 60 * 100))
        with self.cond:
            self.seq += 1
            self.chunks.append((self.seq, t_start, pcm.tobytes(), half.tobytes()))
            self.level = level
            self.last_chunk_at = time.time()
            self.cond.notify_all()

    # ---------------------------------------------------------------- capture loop
    def _run(self):
        if self.want.lower().startswith("file:"):  # testing without a microphone
            return self._run_file(self.want[5:])
        try:
            sd = _sounddevice()
        except Exception as exc:
            self.status = "sound support not installed - run windows\\install.bat"
            log.warning("Microphone disabled: %s", exc)
            return
        while True:
            try:
                self._open(sd)
                while True:
                    time.sleep(2)
                    if not self._stream.active or time.time() - max(self.last_chunk_at, self._opened_at) > 5:
                        raise RuntimeError("microphone stopped sending sound")
            except Exception as exc:
                if self.status != "microphone not available - retrying":
                    log.warning("Microphone: %s - retrying", exc)
                self.status = "microphone not available - retrying"
            self._close()
            time.sleep(5)
            _refresh_devices(sd)

    def _pick(self, sd):
        devices = sd.query_devices()
        apis = sd.query_hostapis()
        inputs = [(i, d) for i, d in enumerate(devices) if d["max_input_channels"] > 0]
        if not inputs:
            raise RuntimeError("no microphone found")
        # MME converts sample rates for us, so it is the most reliable choice on Windows.
        prefer_mme = lambda item: 0 if apis[item[1]["hostapi"]]["name"] == "MME" else 1
        if self.want:
            matches = sorted((c for c in inputs if self.want.lower() in c[1]["name"].lower()), key=prefer_mme)
            if matches:
                return matches[0]
            log.warning("No microphone with %r in its name - using the default microphone", self.want)
        default = sd.default.device[0]
        if default is not None and default >= 0:
            return default, devices[default]
        return inputs[0]

    def _open(self, sd):
        idx, info = self._pick(sd)

        def callback(indata, frames, time_info, status):
            self._push(indata[:, 0].copy(), time.time() - frames / self.rate)

        last_error = None
        for rate in (48000, int(info["default_samplerate"])):
            try:
                self.rate = rate
                stream = sd.InputStream(device=idx, channels=1, samplerate=rate, dtype="int16",
                                        blocksize=int(rate * BLOCK_SECONDS), callback=callback)
                stream.start()
                break
            except Exception as exc:
                last_error, stream = exc, None
        if stream is None:
            raise last_error
        self._stream, self.device, self.status = stream, info["name"], "ok"
        self._opened_at = time.time()
        log.info("Microphone: %s (%d Hz)", info["name"], self.rate)

    def _close(self):
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass

    def _run_file(self, path):
        with wave.open(path) as w:
            self.rate = w.getframerate()
            data = np.frombuffer(w.readframes(w.getnframes()), np.int16)
        self.device, self.status = "test file", "ok"
        block, i, next_t = int(self.rate * BLOCK_SECONDS), 0, time.time()
        while True:
            if i + block > len(data):
                i = 0
            self._push(data[i:i + block].copy(), time.time())
            i += block
            next_t += BLOCK_SECONDS
            time.sleep(max(0.0, next_t - time.time()))

    # ---------------------------------------------------------------- readers
    def since(self, t0):
        """Chunks that start at (about) t0 or later - used for the start of a clip."""
        with self.cond:
            return [c for c in self.chunks if c[1] >= t0 - BLOCK_SECONDS / 2]

    def after(self, seq):
        with self.cond:
            return [c for c in self.chunks if c[0] > seq]

    def wait_live(self, after, timeout=2.0, max_chunks=10):
        """Sound for live listening: everything newer than `after` (at most ~1 s, so it never lags)."""
        with self.cond:
            self.cond.wait_for(lambda: self.seq != after, timeout)
            if after < 0 or after > self.seq:  # first request, or Room Cam restarted
                chunks = list(self.chunks)[-2:]
            else:
                chunks = [c for c in self.chunks if c[0] > after][-max_chunks:]
            return self.seq, b"".join(c[3] for c in chunks)

    def status_info(self):
        return {"available": self.available, "device": self.device, "status": self.status,
                "level": round(self.level) if self.available else 0}


class Speaker:
    """Plays talk-back sound from the phone through the laptop speakers, with as little delay as possible."""

    MAX_BUFFER_SECONDS = 0.8   # older sound is dropped so the voice never falls behind
    IDLE_CLOSE_SECONDS = 5

    def __init__(self):
        self.lock = threading.Lock()
        self.buf = collections.deque()
        self.buffered = 0
        self.rate = None
        self.stream = None
        self.last_data = 0.0
        self.error = None
        threading.Thread(target=self._idle_closer, name="speaker", daemon=True).start()

    def play(self, pcm_bytes, in_rate):
        if not 8000 <= in_rate <= 48000:
            raise ValueError("bad sample rate")
        samples = np.frombuffer(pcm_bytes[: len(pcm_bytes) // 2 * 2], np.int16).astype(np.float32) / 32768
        with self.lock:
            if self.stream is None:
                self._open()
            if in_rate != self.rate and len(samples):
                n = int(len(samples) * self.rate / in_rate)
                samples = np.interp(np.linspace(0, len(samples) - 1, n), np.arange(len(samples)), samples)
            self.buf.append(samples.astype(np.float32))
            self.buffered += len(samples)
            while self.buffered > self.MAX_BUFFER_SECONDS * self.rate and len(self.buf) > 1:
                self.buffered -= len(self.buf.popleft())
            self.last_data = time.time()

    def _open(self):
        sd = _sounddevice()
        _refresh_devices(sd)
        info = sd.query_devices(kind="output")
        self.rate = int(info["default_samplerate"])
        self.stream = sd.OutputStream(samplerate=self.rate, channels=1, dtype="float32",
                                      blocksize=int(self.rate * 0.02), callback=self._callback)
        self.stream.start()
        log.info("Talk-back playing on: %s", info["name"])

    def _callback(self, outdata, frames, time_info, status):
        out = outdata[:, 0]
        out.fill(0)
        filled = 0
        with self.lock:
            while filled < frames and self.buf:
                chunk = self.buf[0]
                take = min(frames - filled, len(chunk))
                out[filled:filled + take] = chunk[:take]
                filled += take
                self.buffered -= take
                if take == len(chunk):
                    self.buf.popleft()
                else:
                    self.buf[0] = chunk[take:]

    def _idle_closer(self):
        while True:
            time.sleep(1)
            with self.lock:
                if self.stream is not None and time.time() - self.last_data > self.IDLE_CLOSE_SECONDS:
                    try:
                        self.stream.stop()
                        self.stream.close()
                    except Exception:
                        pass
                    self.stream = None
                    self.buf.clear()
                    self.buffered = 0

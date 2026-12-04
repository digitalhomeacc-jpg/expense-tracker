"""Camera capture, motion detection, recording, notifications and storage cleanup."""

import collections
import datetime as dt
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.request
import wave
from pathlib import Path

import cv2
import numpy as np

log = logging.getLogger("roomcam")

NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def placeholder_jpeg(text, width=1280, height=720):
    img = np.zeros((height, width, 3), np.uint8)
    img[:] = (30, 30, 30)
    scale = width / 1280
    (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 1.2 * scale, 2)
    cv2.putText(img, text, ((width - tw) // 2, (height + th) // 2),
                cv2.FONT_HERSHEY_SIMPLEX, 1.2 * scale, (200, 200, 200), 2, cv2.LINE_AA)
    return cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 70])[1].tobytes()


class Camera:
    """Reads frames continuously and keeps the latest one (raw and as JPEG).

    Reconnects automatically if the webcam is unplugged or grabbed by another app.
    """

    ROTATIONS = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}

    def __init__(self, cfg):
        self.cfg = cfg
        self.cond = threading.Condition()
        self.frame = None          # latest raw BGR frame (no overlay)
        self.jpeg = placeholder_jpeg("Connecting to camera...")
        self.seq = 0
        self.status = "starting"
        self.fps = 0.0
        self.last_frame_at = 0.0
        self.read_started = 0.0    # used by the watchdog to spot a hung driver
        self._stop = threading.Event()

    def start(self):
        threading.Thread(target=self._run, name="camera", daemon=True).start()

    def is_live(self):
        return time.time() - self.last_frame_at < 3

    def _open(self):
        src = self.cfg["camera"]
        if isinstance(src, int) and os.name == "nt":
            cap = cv2.VideoCapture(src, cv2.CAP_DSHOW)
        else:
            cap = cv2.VideoCapture(src)
        if not cap.isOpened():
            cap.release()
            return None
        if isinstance(src, int):
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.cfg["width"])
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.cfg["height"])
            cap.set(cv2.CAP_PROP_FPS, self.cfg["fps"])
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        return cap

    def _set_status(self, status, jpeg_text=None):
        if status != self.status:
            log.info("Camera: %s", status)
        self.status = status
        if jpeg_text:
            with self.cond:
                self.jpeg = placeholder_jpeg(jpeg_text)
                self.seq += 1
                self.cond.notify_all()

    def _run(self):
        is_file = isinstance(self.cfg["camera"], str)
        while not self._stop.is_set():
            cap = self._open()
            if cap is None:
                self._set_status("camera not found - retrying", "Camera not available - retrying...")
                self._stop.wait(5)
                continue
            self._set_status("ok")
            fails, count, t0 = 0, 0, time.time()
            while not self._stop.is_set():
                self.read_started = time.time()
                ok, frame = cap.read()
                self.read_started = 0.0
                if not ok or frame is None:
                    fails += 1
                    if fails >= 20:
                        break
                    time.sleep(0.1)
                    continue
                fails = 0
                self._publish(frame)
                count += 1
                if time.time() - t0 >= 5:
                    self.fps = count / (time.time() - t0)
                    count, t0 = 0, time.time()
                if is_file:  # test videos: play at real-time speed
                    time.sleep(1 / self.cfg["fps"])
            cap.release()
            self.fps = 0.0
            self._set_status("camera disconnected - reconnecting", "Camera disconnected - reconnecting...")
            self._stop.wait(2)

    def _publish(self, frame):
        rot = self.ROTATIONS.get(self.cfg["rotate"])
        if rot is not None:
            frame = cv2.rotate(frame, rot)
        if self.cfg["flip"]:
            frame = cv2.flip(frame, 1)
        shown = frame.copy()
        h = shown.shape[0]
        label = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if self.cfg["camera_name"]:
            label = f'{self.cfg["camera_name"]}  {label}'
        scale = max(h / 720, 0.4) * 0.8
        org = (int(12 * scale / 0.8), int(34 * scale / 0.8))
        cv2.putText(shown, label, org, cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), 4, cv2.LINE_AA)
        cv2.putText(shown, label, org, cv2.FONT_HERSHEY_SIMPLEX, scale, (255, 255, 255), 2, cv2.LINE_AA)
        ok, buf = cv2.imencode(".jpg", shown, [cv2.IMWRITE_JPEG_QUALITY, self.cfg["jpeg_quality"]])
        if not ok:
            return
        with self.cond:
            self.frame = frame
            self.jpeg = buf.tobytes()
            self.seq += 1
            self.last_frame_at = time.time()
            self.cond.notify_all()

    def next_frame(self, cursor, timeout=2.0):
        """Return a frame newer than cursor["seq"] and move the cursor forward.

        A phone keeps two requests in flight sharing one cursor; because the check and the update
        happen under the same lock, the two requests never receive the same frame.
        On timeout the current frame is returned again (keeps the connection alive).
        """
        with self.cond:
            if self.cond.wait_for(lambda: self.seq > cursor["seq"], timeout):
                cursor["seq"] = self.seq
            return self.seq, self.jpeg

    def wait_frame(self, last_seq, timeout=5.0):
        """Block until a frame newer than last_seq exists (or timeout). Returns (seq, jpeg)."""
        with self.cond:
            self.cond.wait_for(lambda: self.seq != last_seq, timeout)
            return self.seq, self.jpeg

    def latest(self):
        with self.cond:
            return self.seq, self.frame, self.jpeg


SENSITIVITY_AREA = {1: 4.0, 2: 2.0, 3: 1.0, 4: 0.5, 5: 0.25}  # % of picture the moving object must cover
GRID_W, GRID_H = 16, 9                                          # ignore-zone grid
RECORD_FPS_CHOICES = (5, 10, 15, 20, 25, 30)
TOPIC_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class Settings:
    """Settings that can be changed from the phone. Saved in data/settings.json."""

    def __init__(self, path, initial):
        self.path = path
        self.lock = threading.Lock()
        data = {}
        for k, v in initial.items():
            try:
                data[k] = self._validate(k, v)
            except ValueError:
                raise SystemExit(f"Invalid starting value for {k}: {v!r}")
        if path.exists():
            try:
                saved = json.loads(path.read_text(encoding="utf-8"))
                for k, v in saved.items():
                    try:
                        data[k] = self._validate(k, v)
                    except ValueError:
                        log.warning("Ignoring invalid saved setting %s", k)
            except (OSError, ValueError):
                log.warning("Could not read %s - using defaults", path)
        self.data = data
        self._save()

    @staticmethod
    def _validate(key, v):
        ok = {
            "record_mode": lambda: v in ("motion", "manual", "continuous"),
            "alerts_enabled": lambda: isinstance(v, bool),
            "alert_snapshot": lambda: isinstance(v, bool),
            "audio_record": lambda: isinstance(v, bool),
            "alert_gap_seconds": lambda: isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 3600,
            "sensitivity": lambda: v in SENSITIVITY_AREA and not isinstance(v, bool),
            "record_fps": lambda: v in RECORD_FPS_CHOICES and not isinstance(v, bool),
            "ntfy_topic": lambda: isinstance(v, str) and bool(TOPIC_RE.match(v)),
            "ignore_zones": lambda: isinstance(v, str) and len(v) == GRID_W * GRID_H and set(v) <= {"0", "1"},
            "public_url": lambda: isinstance(v, str) and len(v) <= 200
                                  and (v == "" or v.startswith(("http://", "https://"))),
        }.get(key)
        if ok is None:
            raise ValueError(f"Unknown setting: {key}")
        if not ok():
            raise ValueError(f"Invalid value for {key}")
        return v

    def get(self):
        with self.lock:
            return dict(self.data)

    def update(self, changes):
        if not isinstance(changes, dict):
            raise ValueError("Expected an object")
        clean = {k: self._validate(k, v) for k, v in changes.items()}
        with self.lock:
            self.data.update(clean)
            self._save()
        return self.get()

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)


class Notifier:
    """Phone alerts through ntfy (free app for iPhone/iPad)."""

    def __init__(self, cfg, settings):
        self.server = cfg["ntfy_server"].rstrip("/")
        self.settings = settings
        self.last = 0.0

    def motion(self, jpeg):
        s = self.settings.get()
        if not s["alerts_enabled"] or time.time() - self.last < s["alert_gap_seconds"]:
            return
        self.last = time.time()
        msg = "Motion detected at " + dt.datetime.now().strftime("%H:%M:%S")
        threading.Thread(target=self._send_quietly, args=(s, msg, jpeg), daemon=True).start()

    def test(self, jpeg):
        """Send a test alert now. Raises on failure so the app can show the error."""
        self.send(self.settings.get(), "Test alert - notifications are working.", jpeg)

    def _send_quietly(self, s, msg, jpeg):
        try:
            self.send(s, msg, jpeg)
        except Exception as exc:  # never let alerts break recording
            log.warning("Notification failed: %s", exc)

    def send(self, s, msg, jpeg):
        headers = {"Title": "Room Cam", "Tags": "rotating_light", "Priority": "high"}
        if s["public_url"]:
            headers["Click"] = s["public_url"]
        if s["alert_snapshot"] and jpeg:
            headers.update({"Filename": "snapshot.jpg", "Message": msg})
            body = jpeg
        else:
            body = msg.encode()
        req = urllib.request.Request(f'{self.server}/{s["ntfy_topic"]}', data=body, headers=headers, method="PUT")
        urllib.request.urlopen(req, timeout=15).read()


def find_ffmpeg(cfg, base):
    for cand in (cfg["ffmpeg_path"], str(base / "ffmpeg" / "bin" / "ffmpeg.exe"), shutil.which("ffmpeg")):
        if cand and Path(cand).is_file():
            return cand
    return None


class Recorder:
    """Detects motion, sends alerts and writes H.264 MP4 clips (they play on iPhone/iPad).

    Recording modes: "motion" (automatic), "manual" (only when Record is pressed) and
    "continuous" (24/7 in segments). The Record button works in every mode.
    """

    def __init__(self, cfg, settings, camera, notifier, base, log_dir, mic=None):
        self.cfg = cfg
        self.settings = settings
        self.cam = camera
        self.notifier = notifier
        self.dir = Path(cfg["recordings_dir"])
        if not self.dir.is_absolute():
            self.dir = base / self.dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self.log_dir = log_dir
        self.ffmpeg = find_ffmpeg(cfg, base)
        self.mic = mic
        self.preroll = collections.deque(maxlen=1)   # (time, jpeg)
        self.wav = None
        self.wav_path = None
        self.audio_seq = 0
        self.audio_offset = None
        self.clip_t0 = 0.0
        self.clip_tlast = 0.0
        self.frames_written = 0
        self.manual = False
        self.motion = False          # motion seen in the latest frame
        self.event_active = False    # inside a motion event (motion + quiet period after it)
        self.motion_level = 0.0
        self.last_motion = 0.0
        self.active = False
        self.kind = None
        self.proc = None
        self.tmp_path = None
        self.clip_started = 0.0
        self.clip_fps = None
        self._bg = None
        self._warmup_until = 0.0
        self._cand_since = 0.0
        self._last_cand = 0.0
        self._last_detect = 0.0
        self._mask_cache = (None, None, None)
        self._lock = threading.Lock()

        if self.ffmpeg:
            log.info("Recording with ffmpeg: %s", self.ffmpeg)
        else:
            log.warning("ffmpeg not found: recordings will be saved as photos only (no video).")
        for stale in self.dir.rglob("*.tmp"):
            stale.unlink(missing_ok=True)

    def start(self):
        threading.Thread(target=self._run, name="recorder", daemon=True).start()

    def set_manual(self, on):
        with self._lock:
            self.manual = bool(on)
            log.info("Manual recording %s", "started" if self.manual else "stopped")

    def _run(self):
        next_t = time.monotonic()
        last_seq = -1
        was_live = False
        while True:
            s = self.settings.get()
            fps = s["record_fps"]
            want_len = max(1, int(self.cfg["preroll_seconds"] * fps))
            if self.preroll.maxlen != want_len:
                self.preroll = collections.deque(self.preroll, maxlen=want_len)
            next_t += 1 / fps
            try:
                seq, frame, jpeg = self.cam.latest()
                live = self.cam.is_live() and frame is not None
                if live and not was_live:
                    self._bg = None
                    self._warmup_until = time.time() + 3  # let auto-exposure settle
                was_live = live
                with self._lock:
                    if live:
                        if seq != last_seq and time.time() - self._last_detect >= 0.1:  # detect at <= 10 fps
                            self._detect(frame, s)
                            last_seq = seq
                        self.preroll.append((time.time(), jpeg))
                        self._tick(jpeg, s)
                    else:
                        self.motion = self.event_active = False
                        if self.active:
                            self._stop_clip()
            except Exception:
                log.exception("Recorder error")
            delay = next_t - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            elif delay < -1:
                next_t = time.monotonic()

    def _ignore_mask(self, zones, shape):
        if "1" not in zones:
            return None
        key, cached_shape, mask = self._mask_cache
        if key != zones or cached_shape != shape:
            grid = (np.frombuffer(zones.encode(), np.uint8) == ord("1")).reshape(GRID_H, GRID_W).astype(np.uint8)
            mask = cv2.resize(grid, (shape[1], shape[0]), interpolation=cv2.INTER_NEAREST).astype(bool)
            self._mask_cache = (zones, shape, mask)
        return mask

    def _detect(self, frame, s):
        now = time.time()
        self._last_detect = now
        h, w = frame.shape[:2]
        small = cv2.resize(frame, (320, max(1, int(320 * h / w))))
        gray = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), (21, 21), 0).astype(np.float32)
        if self._bg is None or self._bg.shape != gray.shape:
            self._bg = gray.copy()
            return
        diff = cv2.absdiff(gray, self._bg)
        cv2.accumulateWeighted(gray, self._bg, 0.05)
        changed = diff > self.cfg["motion_pixel_threshold"]
        ignore = self._ignore_mask(s["ignore_zones"], gray.shape)
        if ignore is not None:
            changed &= ~ignore
        if changed.mean() > 0.6:
            # Most of the picture changed at once: a light switched on/off or the camera
            # re-adjusted exposure. That is not movement, so re-learn the background.
            self._bg = gray.copy()
            self.motion, self.motion_level, self._cand_since = False, 0.0, 0.0
            return
        # Measure the largest moving object, so scattered sensor noise doesn't add up to "motion".
        blobs = cv2.dilate(changed.astype(np.uint8) * 255, None, iterations=2)
        contours, _ = cv2.findContours(blobs, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        largest = max((cv2.contourArea(c) for c in contours), default=0.0)
        self.motion_level = float(largest / (gray.shape[0] * gray.shape[1]) * 100)
        candidate = now > self._warmup_until and self.motion_level >= SENSITIVITY_AREA[s["sensitivity"]]
        if candidate:
            # Require movement that lasts ~0.3 s, which filters out flicker and single-frame glitches.
            if not self._cand_since or now - self._last_cand > 0.5:
                self._cand_since = now
            self._last_cand = now
            self.motion = now - self._cand_since >= 0.3
        else:
            self.motion = False
        if self.motion:
            self.last_motion = now

    def _tick(self, jpeg, s):
        now = time.time()
        # Motion events and alerts happen in every mode, even when not recording.
        if self.motion and not self.event_active:
            self.event_active = True
            log.info("Motion detected")
            self.notifier.motion(jpeg)
        elif self.event_active and now - self.last_motion > self.cfg["postroll_seconds"]:
            self.event_active = False

        mode = s["record_mode"]
        if self.manual:
            want = "manual"
        elif mode == "continuous":
            want = "continuous"
        elif mode == "motion" and self.event_active:
            want = "motion"
        else:
            want = None

        rolled = False
        if self.active:
            limit = self.cfg["max_clip_minutes"] if self.kind == "motion" else self.cfg["segment_minutes"]
            too_long = now - self.clip_started >= limit * 60
            if want is None or self.clip_fps != s["record_fps"] or too_long:
                self._stop_clip()
                rolled = too_long
        if want and not self.active:
            self._start_clip(want, jpeg, s, with_preroll=want != "continuous" and not rolled)
            return
        if self.active:
            self._write(jpeg)
            self._write_audio()

    def _start_clip(self, kind, jpeg, s, with_preroll):
        fps = s["record_fps"]
        ts = dt.datetime.now()
        day = self.dir / ts.strftime("%Y-%m-%d")
        day.mkdir(parents=True, exist_ok=True)
        base = day / f"{ts:%H-%M-%S}_{kind}"
        base.with_name(base.name + ".jpg").write_bytes(jpeg)
        self.active, self.kind, self.clip_fps = True, kind, fps
        self.clip_started = time.time()
        log.info("Recording started: %s", base.name)
        if not self.ffmpeg:
            return
        self.tmp_path = base.with_name(base.name + ".mp4.tmp")
        cmd = [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
               "-f", "image2pipe", "-framerate", str(fps), "-c:v", "mjpeg", "-i", "-",
               "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
               "-c:v", "libx264", "-preset", "veryfast", "-crf", str(self.cfg["video_crf"]),
               "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-f", "mp4", str(self.tmp_path)]
        errlog = open(self.log_dir / "ffmpeg.log", "ab")
        try:
            self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                         stderr=errlog, creationflags=NO_WINDOW)
        except OSError as exc:
            log.error("Could not start ffmpeg: %s", exc)
            self.proc = None
            return
        finally:
            errlog.close()
        frames = list(self.preroll) if with_preroll else [(time.time(), jpeg)]
        self.clip_t0, self.frames_written = frames[0][0], 0
        for _, f in frames:
            self._write(f)
        # Sound: start from the same moment as the first video frame (including the pre-roll).
        if s["audio_record"] and self.mic is not None and self.mic.available:
            try:
                self.wav_path = base.with_name(base.name + ".wav.tmp")
                self.wav = wave.open(str(self.wav_path), "wb")
                self.wav.setnchannels(1)
                self.wav.setsampwidth(2)
                self.wav.setframerate(self.mic.rate)
                self.audio_offset, self.audio_seq = None, -1
                chunks = self.mic.since(self.clip_t0)
                if chunks:
                    self.audio_seq = chunks[0][0] - 1
                else:
                    self.audio_seq = self.mic.seq
                self._write_audio()
            except Exception as exc:
                log.warning("Could not record sound: %s", exc)
                self._close_wav(delete=True)

    def _write_audio(self):
        if self.wav is None:
            return
        try:
            for seq, t, pcm, _ in self.mic.after(self.audio_seq):
                if self.audio_offset is None:
                    self.audio_offset = t - self.clip_t0
                self.wav.writeframes(pcm)
                self.audio_seq = seq
        except Exception as exc:
            log.warning("Sound recording stopped: %s", exc)
            self._close_wav(delete=True)

    def _close_wav(self, delete=False):
        wav, path = self.wav, self.wav_path
        self.wav, self.wav_path = None, None
        if wav is not None:
            try:
                wav.close()
            except Exception:
                pass
        if delete and path is not None:
            path.unlink(missing_ok=True)
            return None
        return path

    def _write(self, jpeg):
        if not self.proc:
            return
        self.frames_written += 1
        self.clip_tlast = time.time()
        try:
            self.proc.stdin.write(jpeg)
        except (BrokenPipeError, OSError, ValueError) as exc:
            log.error("ffmpeg stopped unexpectedly (%s) - see logs/ffmpeg.log", exc)
            self._stop_clip()

    def _stop_clip(self):
        proc, tmp = self.proc, self.tmp_path
        wav_path = self._close_wav()
        sound = None
        if proc and wav_path and self.frames_written:
            # Video frames are written on a timer that can drift a little; stretch the video so its
            # length matches the real time that passed, which keeps sound and picture in sync.
            nominal = self.frames_written / self.clip_fps
            real = self.clip_tlast - self.clip_t0 + 1 / self.clip_fps
            scale = min(2.0, max(0.5, real / nominal))
            sound = (wav_path, scale, self.audio_offset or 0.0)
        elif wav_path:
            wav_path.unlink(missing_ok=True)
        self.active, self.kind, self.proc, self.tmp_path = False, None, None, None
        log.info("Recording stopped")
        if proc:
            threading.Thread(target=self._finish, args=(proc, tmp, sound), daemon=True).start()

    def _finish(self, proc, tmp, sound):
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=120)
        except subprocess.TimeoutExpired:
            proc.kill()
        final = tmp.with_name(tmp.name[:-4])  # drop ".tmp"
        if proc.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
            tmp.unlink(missing_ok=True)
            if sound:
                sound[0].unlink(missing_ok=True)
            return
        if sound and sound[0].exists() and sound[0].stat().st_size > 1000:
            wav_path, scale, offset = sound
            muxed = tmp.with_name(tmp.name.replace(".mp4.tmp", ".mux.tmp"))
            cmd = [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                   "-itsscale", f"{scale:.6f}", "-i", str(tmp)]
            if offset > 0:
                cmd += ["-itsoffset", f"{offset:.3f}"]
            elif offset < 0:
                cmd += ["-ss", f"{-offset:.3f}"]
            cmd += ["-i", str(wav_path), "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
                    "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", "-f", "mp4", str(muxed)]
            try:
                with open(self.log_dir / "ffmpeg.log", "ab") as errlog:
                    ok = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=errlog, timeout=300,
                                        creationflags=NO_WINDOW).returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                ok = False
            wav_path.unlink(missing_ok=True)
            if ok and muxed.exists():
                os.replace(muxed, final)
                tmp.unlink(missing_ok=True)
                return
            log.warning("Could not add sound to the clip - kept the video without sound")
            muxed.unlink(missing_ok=True)
        elif sound:
            sound[0].unlink(missing_ok=True)
        os.replace(tmp, final)

    def status(self):
        s = self.settings.get()
        return {"mode": s["record_mode"], "manual": self.manual, "recording": self.active,
                "recording_kind": self.kind, "motion": self.event_active,
                "motion_level": round(self.motion_level, 2),
                "trigger_level": SENSITIVITY_AREA[s["sensitivity"]],
                "alerts": s["alerts_enabled"], "video": bool(self.ffmpeg)}


# ---------------------------------------------------------------- storage

DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
STEM_RE = re.compile(r"^\d{2}-\d{2}-\d{2}_(motion|continuous|manual)$")


def list_days(rec_dir):
    return sorted((p.name for p in rec_dir.iterdir() if p.is_dir() and DAY_RE.match(p.name)), reverse=True)


def list_events(rec_dir, day):
    if not DAY_RE.match(day) or not (rec_dir / day).is_dir():
        return []
    events = []
    for jpg in sorted((rec_dir / day).glob("*.jpg"), reverse=True):
        stem = jpg.stem
        if not STEM_RE.match(stem):
            continue
        mp4 = jpg.with_name(stem + ".mp4")
        size = jpg.stat().st_size + (mp4.stat().st_size if mp4.exists() else 0)
        events.append({
            "id": f"{day}/{stem}",
            "time": stem[:8].replace("-", ":"),
            "kind": stem[9:],
            "thumb": f"/rec/{day}/{stem}.jpg",
            "video": f"/rec/{day}/{stem}.mp4" if mp4.exists() else None,
            "in_progress": jpg.with_name(stem + ".mp4.tmp").exists(),
            "size_mb": round(size / 1e6, 1),
        })
    return events


def delete_event(rec_dir, event_id):
    day, _, stem = event_id.partition("/")
    if not DAY_RE.match(day) or not STEM_RE.match(stem):
        return False
    for ext in (".jpg", ".mp4"):
        (rec_dir / day / (stem + ext)).unlink(missing_ok=True)
    return True


def storage_used(rec_dir):
    return sum(f.stat().st_size for f in rec_dir.rglob("*") if f.is_file())


def cleanup(rec_dir, retention_days, max_gb):
    cutoff = dt.date.today() - dt.timedelta(days=retention_days)
    for name in list_days(rec_dir):
        if dt.date.fromisoformat(name) < cutoff:
            shutil.rmtree(rec_dir / name, ignore_errors=True)
            log.info("Deleted old recordings: %s", name)
    files = sorted((f for f in rec_dir.rglob("*") if f.is_file() and f.suffix in (".mp4", ".jpg")),
                   key=lambda f: f.stat().st_mtime)
    total = sum(f.stat().st_size for f in files)
    limit = max_gb * 1e9
    for f in files:
        if total <= limit:
            break
        total -= f.stat().st_size
        f.unlink(missing_ok=True)
    for d in rec_dir.iterdir():
        if d.is_dir() and not any(d.iterdir()):
            d.rmdir()


def cleanup_loop(rec_dir, retention_days, max_gb):
    while True:
        try:
            cleanup(rec_dir, retention_days, max_gb)
        except Exception:
            log.exception("Cleanup error")
        time.sleep(600)


def make_icon(path, size):
    img = np.zeros((size, size, 3), np.uint8)
    img[:] = (40, 24, 18)
    c, s = size // 2, size / 512
    cv2.rectangle(img, (int(96 * s), int(170 * s)), (int(416 * s), int(380 * s)), (235, 235, 235), -1, cv2.LINE_AA)
    cv2.rectangle(img, (int(190 * s), int(130 * s)), (int(322 * s), int(180 * s)), (235, 235, 235), -1, cv2.LINE_AA)
    cv2.circle(img, (c, int(275 * s)), int(80 * s), (40, 24, 18), -1, cv2.LINE_AA)
    cv2.circle(img, (c, int(275 * s)), int(55 * s), (230, 140, 60), -1, cv2.LINE_AA)
    cv2.circle(img, (int(370 * s), int(205 * s)), int(14 * s), (60, 60, 230), -1, cv2.LINE_AA)
    cv2.imwrite(str(path), img)

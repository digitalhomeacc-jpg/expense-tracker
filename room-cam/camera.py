"""Camera capture, motion detection, recording, notifications and storage cleanup."""

import collections
import datetime as dt
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.request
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

    def wait_frame(self, last_seq, timeout=5.0):
        """Block until a frame newer than last_seq exists (or timeout). Returns (seq, jpeg)."""
        with self.cond:
            self.cond.wait_for(lambda: self.seq != last_seq, timeout)
            return self.seq, self.jpeg

    def latest(self):
        with self.cond:
            return self.seq, self.frame, self.jpeg


class Notifier:
    """Optional phone alerts through ntfy (free app for iPhone/iPad)."""

    def __init__(self, cfg):
        self.topic = cfg["ntfy_topic"].strip()
        self.server = cfg["ntfy_server"].rstrip("/")
        self.cooldown = cfg["ntfy_cooldown_seconds"]
        self.attach = cfg["ntfy_attach_snapshot"]
        self.click_url = cfg["public_url"]
        self.last = 0.0

    def motion(self, jpeg):
        if not self.topic or time.time() - self.last < self.cooldown:
            return
        self.last = time.time()
        threading.Thread(target=self._send, args=(jpeg,), daemon=True).start()

    def _send(self, jpeg):
        msg = "Motion detected at " + dt.datetime.now().strftime("%H:%M:%S")
        headers = {"Title": "Room Cam", "Tags": "rotating_light", "Priority": "high"}
        if self.click_url:
            headers["Click"] = self.click_url
        if self.attach:
            headers.update({"Filename": "snapshot.jpg", "Message": msg})
            body = jpeg
        else:
            body = msg.encode()
        try:
            req = urllib.request.Request(f"{self.server}/{self.topic}", data=body, headers=headers, method="PUT")
            urllib.request.urlopen(req, timeout=15).read()
        except Exception as exc:  # never let alerts break recording
            log.warning("Notification failed: %s", exc)


def find_ffmpeg(cfg, base):
    for cand in (cfg["ffmpeg_path"], str(base / "ffmpeg" / "bin" / "ffmpeg.exe"), shutil.which("ffmpeg")):
        if cand and Path(cand).is_file():
            return cand
    return None


class Recorder:
    """Watches frames for motion and writes H.264 MP4 clips (plays on iPhone/iPad)."""

    def __init__(self, cfg, camera, notifier, base, log_dir):
        self.cfg = cfg
        self.cam = camera
        self.notifier = notifier
        self.dir = Path(cfg["recordings_dir"])
        if not self.dir.is_absolute():
            self.dir = base / self.dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self.log_dir = log_dir
        self.mode = cfg["record_mode"]
        self.fps = cfg["record_fps"]
        self.ffmpeg = find_ffmpeg(cfg, base)
        self.armed = self.mode != "off"
        self.preroll = collections.deque(maxlen=max(1, int(cfg["preroll_seconds"] * self.fps)))
        self.motion = False
        self.motion_level = 0.0
        self.last_motion = 0.0
        self.active = False
        self.proc = None
        self.tmp_path = None
        self.clip_started = 0.0
        self._bg = None
        self._warmup_until = 0.0
        self._lock = threading.Lock()

        if self.ffmpeg:
            log.info("Recording with ffmpeg: %s", self.ffmpeg)
        else:
            log.warning("ffmpeg not found: motion events will be saved as photos only (no video).")
            if self.mode == "continuous":
                log.warning("Continuous recording needs ffmpeg - switching to motion mode.")
                self.mode = "motion"
        for stale in self.dir.rglob("*.tmp"):
            stale.unlink(missing_ok=True)

    def start(self):
        threading.Thread(target=self._run, name="recorder", daemon=True).start()

    def set_armed(self, armed):
        with self._lock:
            self.armed = bool(armed) and self.mode != "off"
            log.info("Recording %s", "armed" if self.armed else "disarmed")

    def _run(self):
        interval = 1 / self.fps
        next_t = time.monotonic()
        last_seq = -1
        was_live = False
        while True:
            next_t += interval
            try:
                seq, frame, jpeg = self.cam.latest()
                live = self.cam.is_live() and frame is not None
                if live and not was_live:
                    self._bg = None
                    self._warmup_until = time.time() + 3  # let auto-exposure settle
                was_live = live
                with self._lock:
                    if live:
                        if seq != last_seq:
                            self._detect(frame)
                            last_seq = seq
                        self.preroll.append(jpeg)
                        self._tick(jpeg)
                    else:
                        self.motion = False
                        if self.active:
                            self._stop_clip()
            except Exception:
                log.exception("Recorder error")
            delay = next_t - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            elif delay < -1:
                next_t = time.monotonic()

    def _detect(self, frame):
        h, w = frame.shape[:2]
        small = cv2.resize(frame, (320, max(1, int(320 * h / w))))
        gray = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), (21, 21), 0).astype(np.float32)
        if self._bg is None or self._bg.shape != gray.shape:
            self._bg = gray.copy()
            return
        diff = cv2.absdiff(gray, self._bg)
        cv2.accumulateWeighted(gray, self._bg, 0.05)
        self.motion_level = float((diff > self.cfg["motion_pixel_threshold"]).mean() * 100)
        self.motion = time.time() > self._warmup_until and self.motion_level >= self.cfg["motion_min_area_percent"]
        if self.motion:
            self.last_motion = time.time()

    def _tick(self, jpeg):
        now = time.time()
        if not self.armed or self.mode == "off":
            if self.active:
                self._stop_clip()
            return
        if self.mode == "continuous":
            if self.active and now - self.clip_started >= self.cfg["segment_minutes"] * 60:
                self._stop_clip()
            if not self.active:
                self._start_clip("continuous", jpeg, with_preroll=False)
                return
        else:
            if self.active and (now - self.last_motion > self.cfg["postroll_seconds"]
                                or now - self.clip_started > self.cfg["max_clip_minutes"] * 60):
                self._stop_clip()
            if not self.active and self.motion:
                self._start_clip("motion", jpeg, with_preroll=True)
                self.notifier.motion(jpeg)
                return
        if self.active:
            self._write(jpeg)

    def _start_clip(self, kind, jpeg, with_preroll):
        ts = dt.datetime.now()
        day = self.dir / ts.strftime("%Y-%m-%d")
        day.mkdir(parents=True, exist_ok=True)
        base = day / f"{ts:%H-%M-%S}_{kind}"
        base.with_name(base.name + ".jpg").write_bytes(jpeg)
        self.active = True
        self.clip_started = time.time()
        log.info("Event started: %s", base.name)
        if not self.ffmpeg:
            return
        self.tmp_path = base.with_name(base.name + ".mp4.tmp")
        cmd = [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
               "-f", "image2pipe", "-framerate", str(self.fps), "-c:v", "mjpeg", "-i", "-",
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
            errlog.close()
            return
        errlog.close()
        frames = list(self.preroll) if with_preroll else [jpeg]
        for f in frames:
            self._write(f)

    def _write(self, jpeg):
        if not self.proc:
            return
        try:
            self.proc.stdin.write(jpeg)
        except (BrokenPipeError, OSError, ValueError) as exc:
            log.error("ffmpeg stopped unexpectedly (%s) - see logs/ffmpeg.log", exc)
            self._stop_clip()

    def _stop_clip(self):
        proc, tmp = self.proc, self.tmp_path
        self.active, self.proc, self.tmp_path = False, None, None
        log.info("Event ended")
        if proc:
            threading.Thread(target=self._finish, args=(proc, tmp), daemon=True).start()

    @staticmethod
    def _finish(proc, tmp):
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=120)
        except subprocess.TimeoutExpired:
            proc.kill()
        if proc.returncode == 0 and tmp.exists() and tmp.stat().st_size > 0:
            tmp.rename(tmp.with_name(tmp.name[:-4]))  # drop ".tmp"
        else:
            tmp.unlink(missing_ok=True)

    def status(self):
        return {"mode": self.mode, "armed": self.armed, "recording": self.active,
                "motion": self.motion, "motion_level": round(self.motion_level, 2),
                "video": bool(self.ffmpeg)}


# ---------------------------------------------------------------- storage

DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
STEM_RE = re.compile(r"^\d{2}-\d{2}-\d{2}_(motion|continuous)$")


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

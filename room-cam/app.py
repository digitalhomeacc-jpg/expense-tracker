"""Room Cam - turn a Windows laptop + USB webcam into a private 24/7 camera you can view from iPhone/iPad."""

import ctypes
import hashlib
import hmac
import ipaddress
import json
import logging
import logging.handlers
import os
import secrets
import socket
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path

import cv2
import numpy as np
from flask import Flask, Response, jsonify, redirect, request, send_from_directory, session

import audio as audio_mod
import camera as cam_mod

BASE = Path(__file__).resolve().parent
DATA = BASE / "data"
LOGS = BASE / "logs"
STATIC = BASE / "static"

DEFAULTS = {
    "password": "",
    "port": 8080,
    "camera": 0,
    "camera_name": "Room",
    "width": 1280,
    "height": 720,
    "fps": 30,
    "rotate": 0,
    "flip": False,
    "jpeg_quality": 75,
    "stream_max_fps": 30,
    "record_mode": "motion",
    "record_fps": 10,
    "video_crf": 26,
    "motion_min_area_percent": 1.0,
    "motion_pixel_threshold": 25,
    "preroll_seconds": 3,
    "postroll_seconds": 10,
    "max_clip_minutes": 10,
    "segment_minutes": 10,
    "recordings_dir": "recordings",
    "retention_days": 14,
    "max_storage_gb": 50,
    "ffmpeg_path": "",
    "audio_device": "OBSBOT",
    "tailscale_only": True,
    "ntfy_topic": "",
    "ntfy_server": "https://ntfy.sh",
    "ntfy_cooldown_seconds": 0,
    "ntfy_attach_snapshot": False,
    "public_url": "",
}

log = logging.getLogger("roomcam")


def setup_logging():
    LOGS.mkdir(exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    fh = logging.handlers.RotatingFileHandler(LOGS / "roomcam.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    log.setLevel(logging.INFO)
    log.propagate = False
    log.addHandler(fh)
    log.addHandler(sh)


def load_config():
    path = BASE / "config.json"
    if not path.exists():
        sys.exit("config.json not found. Copy config.example.json to config.json and set a password.")
    with open(path, encoding="utf-8") as f:
        user = json.load(f)
    unknown = set(user) - set(DEFAULTS)
    if unknown:
        log.warning("Ignoring unknown config keys: %s", ", ".join(sorted(unknown)))
    cfg = {**DEFAULTS, **{k: v for k, v in user.items() if k in DEFAULTS}}
    if len(cfg["password"]) < 8 or cfg["password"] == "CHANGE-ME-please":
        sys.exit("Set a password of at least 8 characters in config.json first.")
    if cfg["record_mode"] == "off":
        cfg["record_mode"] = "manual"
    if cfg["record_mode"] not in ("motion", "manual", "continuous"):
        sys.exit('record_mode must be "motion", "manual" or "continuous".')
    return cfg


def initial_settings(cfg):
    """Starting values for the settings you can change in the app (saved in data/settings.json)."""
    return {
        "record_mode": cfg["record_mode"],
        "record_fps": cfg["record_fps"] if cfg["record_fps"] in cam_mod.RECORD_FPS_CHOICES else 10,
        "sensitivity": 3,
        "audio_record": True,
        "ignore_zones": "0" * (cam_mod.GRID_W * cam_mod.GRID_H),
        "alerts_enabled": bool(cfg["ntfy_topic"]),
        "alert_snapshot": bool(cfg["ntfy_attach_snapshot"]),
        "alert_gap_seconds": max(0, min(3600, int(cfg["ntfy_cooldown_seconds"]))),
        "ntfy_topic": cfg["ntfy_topic"] or "roomcam-" + secrets.token_hex(8),
        "public_url": cfg["public_url"],
    }


def secret_key():
    DATA.mkdir(exist_ok=True)
    path = DATA / "secret.key"
    if not path.exists():
        path.write_text(secrets.token_hex(32))
    return path.read_text().strip()


def keep_awake():
    """Stop Windows from going to sleep while Room Cam is running."""
    if os.name == "nt":
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)


def watchdog(camera):
    """If the webcam driver hangs inside a read, exit so start.bat restarts us cleanly."""
    while True:
        time.sleep(10)
        if camera.read_started and time.time() - camera.read_started > 30:
            log.error("Camera driver stopped responding - restarting Room Cam")
            logging.shutdown()
            os._exit(3)


def already_running(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


# Tailscale gives every device an address in these ranges. Traffic from them can only arrive
# through Tailscale's encrypted tunnel, from devices signed in to your Tailscale account.
TAILSCALE_NETS = [ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48")]


def allowed_client(addr, tailscale_only):
    if not tailscale_only:
        return True
    try:
        ip = ipaddress.ip_address((addr or "").split("%")[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_loopback or any(ip in net for net in TAILSCALE_NETS)


def local_addresses():
    addrs = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addrs.add(info[4][0])
    except OSError:
        pass
    return sorted(a for a in addrs if not a.startswith("127."))


def create_app(cfg, settings, camera, recorder, notifier, mic, speaker):
    app = Flask(__name__, static_folder=None)
    app.secret_key = secret_key()
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=timedelta(days=180),
        SEND_FILE_MAX_AGE_DEFAULT=0,
        MAX_CONTENT_LENGTH=2_000_000,
    )
    pw_tag = hashlib.sha256(cfg["password"].encode()).hexdigest()[:16]  # changing the password logs everyone out
    failures = {}
    fail_lock = threading.Lock()
    rec_dir = recorder.dir
    for size, name in ((512, "icon.png"), (180, "apple-touch-icon.png")):
        if not (DATA / name).exists():
            cam_mod.make_icon(DATA / name, size)

    blocked_log = {}

    @app.before_request
    def tailscale_only():
        """Turn away anything that isn't this laptop or one of your Tailscale devices."""
        ip = request.remote_addr or "?"
        if allowed_client(ip, cfg["tailscale_only"]):
            return None
        if time.time() - blocked_log.get(ip, 0) > 3600:
            blocked_log[ip] = time.time()
            log.warning("Blocked a connection from %s (not a Tailscale device)", ip)
        return Response("Room Cam only accepts connections from your Tailscale devices.\n"
                        "Turn on Tailscale on this device and use the laptop's Tailscale address.",
                        403, mimetype="text/plain")

    public = {"/login", "/manifest.webmanifest", "/icon.png", "/apple-touch-icon.png", "/favicon.ico"}

    @app.before_request
    def require_login():
        if request.path in public or session.get("v") == pw_tag:
            return None
        if request.path == "/" or request.path.endswith(".html"):
            return redirect("/login")
        return Response("Login required", 401)

    @app.after_request
    def headers(resp):
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp

    @app.get("/login")
    def login_page():
        return send_from_directory(STATIC, "login.html")

    @app.post("/login")
    def login():
        ip = request.remote_addr or "?"
        now = time.time()
        with fail_lock:
            recent = [t for t in failures.get(ip, []) if now - t < 900]
            failures[ip] = recent
            if len(recent) >= 5:
                log.warning("Too many failed logins from %s", ip)
                return redirect("/login?err=locked")
        if hmac.compare_digest(request.form.get("password", "").encode(), cfg["password"].encode()):
            session.clear()
            session.permanent = True
            session["v"] = pw_tag
            log.info("Login from %s", ip)
            return redirect("/")
        with fail_lock:
            failures[ip].append(now)
        log.warning("Failed login from %s", ip)
        time.sleep(1)
        return redirect("/login?err=1")

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect("/login")

    @app.get("/")
    def index():
        return send_from_directory(STATIC, "index.html")

    @app.get("/manifest.webmanifest")
    def manifest():
        return send_from_directory(STATIC, "manifest.webmanifest", mimetype="application/manifest+json")

    @app.get("/icon.png")
    @app.get("/favicon.ico")
    def icon():
        return send_from_directory(DATA, "icon.png")

    @app.get("/apple-touch-icon.png")
    def apple_icon():
        return send_from_directory(DATA, "apple-touch-icon.png")

    @app.get("/stream")
    def stream():
        min_gap = 1 / max(1, cfg["stream_max_fps"])

        def gen():
            seq, last_sent = -1, 0.0
            while True:
                seq, jpeg = camera.wait_frame(seq, timeout=2)
                now = time.time()
                if now - last_sent < min_gap:
                    continue
                last_sent = now
                yield (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                       + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n")

        return Response(gen(), mimetype="multipart/x-mixed-replace; boundary=frame",
                        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    cursors = {}            # live-view session id -> {"seq": last frame sent, "used": time}
    cursor_lock = threading.Lock()
    small_cache = {}        # (seq, width, quality) -> smaller JPEG, shared by all viewers
    small_lock = threading.Lock()

    def smaller_jpeg(seq, jpeg, width, quality):
        """Re-encode a frame smaller for slow connections (a 640-wide frame is ~5x less data)."""
        key = (seq, width, quality)
        with small_lock:
            if key in small_cache:
                return small_cache[key]
        img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            return jpeg
        h, w = img.shape[:2]
        if width < w:
            img = cv2.resize(img, (width, int(h * width / w) // 2 * 2), interpolation=cv2.INTER_AREA)
        out = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])[1].tobytes()
        with small_lock:
            if len(small_cache) > 64:
                small_cache.clear()
            small_cache[key] = out
        return out

    @app.get("/frame")
    def frame():
        """Live view. The phone pulls frames (two in flight at most), so they can never pile up:
        a slow connection gets fewer, smaller frames instead of an ever-growing delay."""
        cid = request.args.get("c", "")[:40] or "default"
        now = time.time()
        with cursor_lock:
            cur = cursors.get(cid)
            if cur is None:
                for k in [k for k, v in cursors.items() if now - v["used"] > 120]:
                    del cursors[k]
                cur = cursors[cid] = {"seq": -1, "used": now}
            cur["used"] = now
        seq, jpeg = camera.next_frame(cur, timeout=2)
        try:
            width = int(request.args.get("w", "0"))
            quality = int(request.args.get("q", "0"))
        except ValueError:
            width = quality = 0
        if 160 <= width <= 1920 and 20 <= quality <= 95:
            jpeg = smaller_jpeg(seq, jpeg, width, quality)
        return Response(jpeg, mimetype="image/jpeg",
                        headers={"Cache-Control": "no-store", "X-Seq": str(seq)})

    @app.get("/audio")
    def audio_live():
        """Live sound, pulled by the phone like the video: always the newest ~1 s at most."""
        if not mic.available:
            return Response("No microphone", 503)
        try:
            after = int(request.args.get("after", "-1"))
        except ValueError:
            after = -1
        seq, pcm = mic.wait_live(after)
        return Response(pcm, mimetype="application/octet-stream",
                        headers={"Cache-Control": "no-store", "X-Seq": str(seq), "X-Rate": str(mic.rate // 2)})

    @app.post("/talk")
    def talk():
        """Talk-back: 16-bit mono sound from the phone, played on the laptop speakers."""
        try:
            speaker.play(request.get_data(), int(request.headers.get("X-Rate", "0")))
        except ValueError:
            return Response("Bad sound data", 400)
        except Exception as exc:
            log.warning("Talk-back failed: %s", exc)
            return jsonify({"error": "Could not play sound on the laptop: " + str(exc)}), 503
        return Response(status=204)

    @app.get("/snapshot.jpg")
    def snapshot():
        _, jpeg = camera.wait_frame(-1, timeout=0)
        return Response(jpeg, mimetype="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.get("/api/status")
    def status():
        return jsonify({
            "camera": camera.status,
            "live": camera.is_live(),
            "fps": round(camera.fps, 1),
            "stream_max_fps": cfg["stream_max_fps"],
            **recorder.status(),
            "mic": mic.status_info(),
            "storage_bytes": cam_mod.storage_used(rec_dir),
            "max_storage_gb": cfg["max_storage_gb"],
            "retention_days": cfg["retention_days"],
        })

    @app.post("/api/record")
    def record():
        recorder.set_manual((request.get_json(silent=True) or {}).get("on"))
        return jsonify(recorder.status())

    def settings_payload(values):
        return jsonify({**values, "grid": [cam_mod.GRID_W, cam_mod.GRID_H],
                        "record_fps_choices": cam_mod.RECORD_FPS_CHOICES})

    @app.get("/api/settings")
    def get_settings():
        return settings_payload(settings.get())

    @app.post("/api/settings")
    def set_settings():
        try:
            return settings_payload(settings.update(request.get_json(silent=True)))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

    @app.post("/api/test-alert")
    def test_alert():
        _, jpeg = camera.wait_frame(-1, timeout=0)
        try:
            notifier.test(jpeg)
        except Exception as exc:
            log.warning("Test alert failed: %s", exc)
            return jsonify({"ok": False, "error": str(exc)}), 502
        return jsonify({"ok": True})

    @app.get("/api/days")
    def days():
        return jsonify(cam_mod.list_days(rec_dir))

    @app.get("/api/events")
    def events():
        return jsonify(cam_mod.list_events(rec_dir, request.args.get("day", "")))

    @app.post("/api/delete")
    def delete():
        ok = cam_mod.delete_event(rec_dir, (request.get_json(silent=True) or {}).get("id", ""))
        return jsonify({"ok": ok}), (200 if ok else 400)

    @app.get("/rec/<path:p>")
    def recording(p):
        return send_from_directory(rec_dir, p, conditional=True)

    return app


def main():
    setup_logging()
    cfg = load_config()
    if already_running(cfg["port"]):
        log.error("Room Cam is already running (port %d is in use). Not starting a second copy.", cfg["port"])
        logging.shutdown()
        sys.exit(2)
    keep_awake()

    camera = cam_mod.Camera(cfg)
    camera.start()
    DATA.mkdir(exist_ok=True)
    settings = cam_mod.Settings(DATA / "settings.json", initial_settings(cfg))
    notifier = cam_mod.Notifier(cfg, settings)
    mic = audio_mod.Microphone(cfg)
    mic.start()
    speaker = audio_mod.Speaker()
    recorder = cam_mod.Recorder(cfg, settings, camera, notifier, BASE, LOGS, mic)
    recorder.start()
    threading.Thread(target=cam_mod.cleanup_loop,
                     args=(recorder.dir, cfg["retention_days"], cfg["max_storage_gb"]), daemon=True).start()
    threading.Thread(target=watchdog, args=(camera,), daemon=True).start()

    app = create_app(cfg, settings, camera, recorder, notifier, mic, speaker)
    port = cfg["port"]
    addrs = local_addresses()
    ts_addrs = [a for a in addrs if allowed_client(a, True)]
    log.info("Room Cam running. Open this on your iPhone/iPad (with Tailscale switched on):")
    for a in ts_addrs:
        log.info("  http://%s:%d", a, port)
    if not ts_addrs:
        log.info("  (Tailscale isn't connected on this laptop yet)")
    if cfg["tailscale_only"]:
        log.info("Tailscale-only mode: other networks (home Wi-Fi, hotspot) are blocked.")
    else:
        for a in addrs:
            if a not in ts_addrs:
                log.info("  http://%s:%d   (home network)", a, port)

    from waitress import serve
    serve(app, host="0.0.0.0", port=port, threads=32, channel_timeout=60, ident="roomcam")


if __name__ == "__main__":
    main()

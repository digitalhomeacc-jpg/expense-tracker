# Room Cam: a free 24/7 home camera from a Windows laptop

Room Cam turns a Windows laptop and a USB webcam (made for the OBSBOT Meet, but any webcam works) into a private security camera that you can watch from your iPhone and iPad, at home or anywhere else.

- **Live view** in the browser, and you can add it to your Home Screen so it works like an app
- **Motion recording**: saves H.264 MP4 clips that play on iPhone, with a few seconds of footage from before the motion started. You can also choose 24/7 recording.
- **Recordings tab** with thumbnails grouped by day. You can play, save or delete clips.
- **Password login**, with a lockout after 5 wrong tries
- **Deletes old clips automatically**: after 14 days, or when they use more than 50 GB (you can change both)
- **Runs unattended**: starts when you sign in, keeps the laptop awake, reconnects the camera and restarts if something crashes
- **Optional motion alerts** on your phone through the free **ntfy** app
- **Costs nothing**: all the parts are free, and nothing goes through someone else's cloud. Remote access uses **Tailscale**, which is free for personal use.

---

## 1. Install on the laptop (about 10 minutes)

1. **Install Python 3.11 or newer** from <https://www.python.org/downloads/>.
   In the installer, tick **"Add python.exe to PATH"**.
2. **Put the `room-cam` folder somewhere permanent**, for example `C:\RoomCam`.
3. Double-click **`windows\install.bat`**. It:
   - installs the required packages
   - installs **ffmpeg**, which records the video
   - opens `config.json` in Notepad. **Change `"password"`** to a strong password, then save the file.
4. **Close the OBSBOT Center app** if it is open. Only one program can use the camera at a time. Any zoom or framing you set in OBSBOT Center is stored in the camera and stays after you close it.
5. Double-click **`windows\start.bat`**. When Windows Firewall asks, click **Allow** (tick Private networks).
6. On the laptop, open <http://localhost:8080> and sign in. You should see the live video.

> If the picture says *"Camera not available"*, check two things. First, in **Settings → Privacy & security → Camera**, turn on **"Let desktop apps access your camera"**. Second, if the laptop also has a built-in webcam, change `"camera": 0` to `1` in `config.json`.

## 2. Access it from your iPhone and iPad anywhere: Tailscale (free)

Tailscale creates a private, encrypted network between your own devices. You don't need to set up port forwarding on your router, and your camera is **never exposed to the public internet**.

1. On the **laptop**, install Tailscale from <https://tailscale.com/download/windows> and sign in, for example with your Apple or Google account.
2. On the **iPhone and iPad**, install **Tailscale** from the App Store and sign in with **the same account**. Turn the VPN on and leave it on.
3. On the iPhone or iPad, open Safari and go to:
   **`http://<laptop-name>:8080`**
   `<laptop-name>` is the name Tailscale shows for your laptop, for example `http://my-laptop:8080`. The `100.x.y.z` address Tailscale shows for it also works.
4. Tap **Share → Add to Home Screen**. Room Cam now opens like an app, with its own icon.

At home, without Tailscale, you can also use the laptop's Wi-Fi address that appears in the start.bat window (for example `http://192.168.1.20:8080`).

## 3. Make it run 24/7

Double-click **`windows\setup-autostart.bat`**. It:
- starts Room Cam in the background every time you sign in to Windows
- stops the laptop from sleeping or hibernating while it's plugged in, **including when the lid is closed**

Also recommended:
- **Keep the laptop plugged in.** Room Cam also keeps Windows awake while it runs.
- **Sign in automatically** after reboots and Windows Updates: press Win+R, type `netplwiz`, and untick *"Users must enter a user name and password"*. If you can't see that checkbox, first turn off *"For improved security, only allow Windows Hello sign-in"* in Settings → Accounts → Sign-in options. Only do this if you trust who has physical access to the laptop.
- In Windows Update, set **active hours** so that restarts don't happen at awkward times.

To stop Room Cam, run `windows\stop.bat`. To remove the autostart, run `windows\remove-autostart.bat`.

## 4. Optional: motion alerts on your phone (free)

1. Install **ntfy** from the App Store on the iPhone and iPad.
2. In the app, subscribe to a topic with a long, hard-to-guess name, for example `roomcam-7f3k9q2xw8`. Anyone who knows the topic name can read your alerts.
3. Put the same name in `config.json`: `"ntfy_topic": "roomcam-7f3k9q2xw8"`
4. Optional: set `"public_url": "http://my-laptop:8080"` so that tapping an alert opens Room Cam.
5. Restart Room Cam.

Alerts are text only by default. If you set `"ntfy_attach_snapshot": true`, each alert includes a photo. That photo goes through the public ntfy.sh server, so leave it off if privacy matters to you.

---

## Settings (`config.json`)

Restart Room Cam after you change anything (run `stop.bat`, then start it again).

| Setting | Default | What it does |
|---|---|---|
| `password` | – | Login password (at least 8 characters). Changing it signs out all your devices. |
| `port` | `8080` | Web port |
| `camera` | `0` | Camera number (try `1` if the wrong camera opens). It can also be a video file path or an RTSP URL. |
| `camera_name` | `Room` | Label shown before the timestamp on the video |
| `width` / `height` / `fps` | `1280` / `720` / `15` | Capture resolution and frame rate. 1920×1080 works, but uses more CPU and storage. |
| `rotate` / `flip` | `0` / `false` | Rotate 90/180/270 degrees, or mirror the image |
| `record_mode` | `motion` | `motion` saves clips when something moves, `continuous` records 24/7 in 10-minute files, `off` doesn't record |
| `motion_min_area_percent` | `1.0` | How much of the picture must change to count as motion. Raise it (for example to `3`) if you get false alarms. Lower it (for example to `0.5`) to catch smaller movements. |
| `motion_pixel_threshold` | `25` | How big a brightness change a single pixel needs before it counts as changed |
| `preroll_seconds` / `postroll_seconds` | `3` / `10` | Seconds kept before the motion starts and after it stops |
| `max_clip_minutes` | `10` | Longest single motion clip |
| `segment_minutes` | `10` | File length in continuous mode |
| `record_fps` | `10` | Frame rate of recorded video |
| `video_crf` | `26` | Video quality: lower numbers mean better quality and bigger files (23 to 30 is sensible) |
| `stream_max_fps` | `12` | Frame-rate cap for live view. Lower it to save mobile data. |
| `retention_days` | `14` | Delete recordings older than this |
| `max_storage_gb` | `50` | Delete the oldest recordings when they use more than this |
| `recordings_dir` | `recordings` | Where clips are saved (it can be another drive, for example `D:\\RoomCam`) |
| `ffmpeg_path` | auto | Full path to `ffmpeg.exe` if Room Cam can't find it |
| `ntfy_topic` | empty | Topic for phone alerts (empty means alerts are off) |

Storage estimate at 720p: motion mode usually uses tens to a few hundred MB a day. Continuous mode uses about 300 to 700 MB an hour, depending on the scene.

## Good to know

- **No night vision**: the OBSBOT Meet has no infrared light, so in a dark room it will see almost nothing. A small lamp left on solves this.
- **Lights switching on, or strong sunlight changes,** can trigger a motion clip. That's normal.
- **Privacy**: live video and recordings stay on your laptop. With Tailscale the connection is encrypted from end to end and only your devices can reach it. **Don't** port-forward 8080 on your router. Use Tailscale instead.
- **If live view freezes** after the phone has been locked for a while, tap **Reconnect** or switch tabs.
- **Logs** are in `logs\roomcam.log`, with recording errors in `logs\ffmpeg.log`.
- **Keep the laptop ventilated**, especially with the lid closed. Running it all the time is fine, but heat isn't.

## Files

```
app.py              web server, login, API
camera.py           camera capture, motion detection, recording, cleanup
static/             web app shown on the iPhone/iPad
windows/            install, start, stop and autostart scripts
config.example.json template for config.json
```

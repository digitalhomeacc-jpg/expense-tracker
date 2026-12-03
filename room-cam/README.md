# Room Cam: a free 24/7 home camera from a Windows laptop

Room Cam turns a Windows laptop and a USB webcam (made for the OBSBOT Meet, but any webcam works) into a private security camera that you can watch from your iPhone and iPad, at home or anywhere else.

- **Live view** in the browser, and you can add it to your Home Screen so it works like an app
- **A Record button** to start and stop recording yourself at any time
- **Sound**: clips include sound from the camera's microphone. **🔈 Listen** lets you hear the room live, and **🎤 Talk** plays your voice through the laptop speakers.
- **Three recording modes**, which you can switch in the app: *On motion* (automatic), *Off* (only when you press Record) and *24/7*. Clips are H.264 MP4 files that play on iPhone and include a few seconds from before the motion started.
- **Motion alerts on your iPhone and iPad** every time something moves, through the free ntfy app. You can turn them on or off in the app.
- **Smart motion detection**: it ignores lights switching on and off and brief flickers. It has a sensitivity slider with a live meter, and you can mark **areas to ignore**, such as a ceiling fan, TV or window.
- **Clips tab** with thumbnails grouped by day. You can play, save or delete clips.
- **Password login**, with a lockout after 5 wrong tries
- **Deletes old clips automatically**: after 14 days, or when they use more than 50 GB (you can change both)
- **Runs unattended**: starts when you sign in, keeps the laptop awake, reconnects the camera and restarts if something crashes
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

**Room Cam only accepts your Tailscale devices** (plus the laptop itself, at `http://localhost:8080`). Home Wi-Fi, hotspot and internet connections are turned away before they reach the login page. So keep Tailscale switched on on your iPhone and iPad, even at home. To allow home Wi-Fi devices without Tailscale, set `"tailscale_only": false` in `config.json`.

## 3. Make it run 24/7

Double-click **`windows\setup-autostart.bat`**. It:
- starts Room Cam in the background every time you sign in to Windows
- stops the laptop from sleeping or hibernating while it's plugged in, **including when the lid is closed**

Also recommended:
- **Keep the laptop plugged in.** Room Cam also keeps Windows awake while it runs.
- **Sign in automatically** after reboots and Windows Updates: press Win+R, type `netplwiz`, and untick *"Users must enter a user name and password"*. If you can't see that checkbox, first turn off *"For improved security, only allow Windows Hello sign-in"* in Settings → Accounts → Sign-in options. Only do this if you trust who has physical access to the laptop.
- In Windows Update, set **active hours** so that restarts don't happen at awkward times.

To stop Room Cam, run `windows\stop.bat`. To remove the autostart, run `windows\remove-autostart.bat`.

## 4. Motion alerts and recording settings (in the app)

Open Room Cam and tap the **Settings** tab:

- **Recording**: choose *On motion*, *Manual only* or *24/7*, and how smooth the recorded video is (frames per second).
- **Motion sensitivity**: move in front of the camera and watch the bar. It should go past the white line when you move. If you get alerts when nobody is there, lower the sensitivity.
- **Ignore areas**: tap or drag over parts of the picture that move on their own, such as a ceiling fan, TV, window or curtains.
- **Phone alerts** (free): install **ntfy** from the App Store on each iPhone and iPad. Tap **+**, paste the topic name shown in Settings (use **Copy**), then tap **Subscribe**. Next, turn alerts on in Room Cam and tap **Send test alert**. You can choose between an alert for every motion event or at most one every 30 seconds, minute, 5 minutes or 15 minutes. You can also turn alerts off from the Live screen.

Keep the topic name private, because anyone who knows it can read your alerts. Turning on **Include a photo** sends the snapshot through the public ntfy.sh server, which deletes it after a few hours. The free ntfy.sh service allows a few hundred alerts a day.

---

## 5. Sound: listen and talk-back

**Sound in clips** and **🔈 Listen** work straight away. You can turn sound recording off in **Settings → Recording**, where you can also see whether the microphone is working. If it says the microphone isn't available, open Windows **Settings → Privacy & security → Microphone** and turn on **"Let desktop apps access your microphone"**.

On iPhone, if Listen plays no sound, turn up the volume and check the silent switch.

**🎤 Talk** needs a secure `https://` address, because iPhones and iPads only let websites use the microphone on secure pages. Tailscale gives you one for free. This is a one-time setup:

1. On the laptop, go to <https://login.tailscale.com/admin/dns>.
   - Make sure **MagicDNS** is enabled.
   - Under **HTTPS Certificates**, click **Enable**.
2. On the laptop, press **Start**, type `cmd` and press Enter. Then run:
   ```
   tailscale serve --bg 8080
   ```
   It shows an address like `https://your-laptop.tail1234.ts.net`. That setting stays after a restart.
3. On the iPhone and iPad, open **that https:// address** in Safari, sign in, and use **Add to Home Screen** again. You can delete the old icon.

While you talk, the room's sound is muted on your phone so you don't hear your own voice echo back. Keep the laptop's volume turned up.

## Settings (`config.json`)

Recording mode, alerts, sensitivity and ignore areas are set in the app's **Settings** tab (saved in `data\settings.json`). The settings below are in `config.json`. Restart Room Cam after you change any of them (run `stop.bat`, then start it again).

| Setting | Default | What it does |
|---|---|---|
| `password` | – | Login password (at least 8 characters). Changing it signs out all your devices. |
| `port` | `8080` | Web port |
| `camera` | `0` | Camera number (try `1` if the wrong camera opens). It can also be a video file path or an RTSP URL. |
| `camera_name` | `Room` | Label shown before the timestamp on the video |
| `width` / `height` / `fps` | `1280` / `720` / `30` | Capture resolution and frame rate. 1920×1080 works, but uses more CPU and storage. |
| `rotate` / `flip` | `0` / `false` | Rotate 90/180/270 degrees, or mirror the image |
| `motion_pixel_threshold` | `25` | How big a brightness change a single pixel needs before it counts as changed |
| `preroll_seconds` / `postroll_seconds` | `3` / `10` | Seconds kept before the motion starts, and how long without movement before a motion event ends |
| `max_clip_minutes` | `10` | Longest single motion clip |
| `segment_minutes` | `10` | File length in continuous mode |
| `video_crf` | `26` | Video quality: lower numbers mean better quality and bigger files (23 to 30 is sensible) |
| `stream_max_fps` | `30` | Frame-rate cap for live view. Lower it to save mobile data. |
| `retention_days` | `14` | Delete recordings older than this |
| `max_storage_gb` | `50` | Delete the oldest recordings when they use more than this |
| `recordings_dir` | `recordings` | Where clips are saved (it can be another drive, for example `D:\\RoomCam`) |
| `tailscale_only` | `true` | Accept only Tailscale devices and the laptop itself. Set it to `false` to also allow devices on your home network. |
| `audio_device` | `OBSBOT` | Which microphone to use: part of its name, or `off` for no sound. If no microphone matches, the default one is used. |
| `ffmpeg_path` | auto | Full path to `ffmpeg.exe` if Room Cam can't find it |

Storage estimate at 720p: motion mode usually uses tens to a few hundred MB a day. Continuous mode uses about 300 to 700 MB an hour, depending on the scene.

## Good to know

- **No night vision**: the OBSBOT Meet has no infrared light, so in a dark room it will see almost nothing. A small lamp left on solves this.
- **Lights switching on, or strong sunlight changes,** can trigger a motion clip. That's normal.
- **Privacy and security**: live video and recordings stay on your laptop. Only devices signed in to your Tailscale account can connect, and they still need the password. To keep it that way:
  - Use a long password that you don't use anywhere else.
  - **Turn on two-step verification** on the Google, Microsoft or Apple account you use for Tailscale.
  - Keep a Windows sign-in password on the laptop.
  - **Never** port-forward 8080 on your router, and **never** use `tailscale funnel`, because both would put Room Cam on the public internet. (`tailscale serve` is fine, because it's private to your devices.)
- **Live view never falls behind**: on a slow connection it shows fewer frames per second, but they're always current. The badge on the video shows the frame rate you're actually getting. If the connection drops, it reconnects by itself.
- **Logs** are in `logs\roomcam.log`, with recording errors in `logs\ffmpeg.log`.
- **Keep the laptop ventilated**, especially with the lid closed. Running it all the time is fine, but heat isn't.

## Updating Room Cam

1. Run `windows\stop.bat`, or close the Room Cam window.
2. Download the new ZIP, extract it, and copy everything inside its `room-cam` folder into your Room Cam folder. Choose **Replace the files in the destination**.
   Your `config.json`, settings, recordings and installed packages are not in the ZIP, so they stay as they are.
3. Run `windows\install.bat` again. This adds any new packages an update needs, and it's safe to run more than once.
4. Start Room Cam again.

## Files

```
app.py              web server, login, API
camera.py           camera capture, motion detection, recording, cleanup
static/             web app shown on the iPhone/iPad
windows/            install, start, stop and autostart scripts
config.example.json template for config.json
```

---
name: device-mockup
description: Turn app screen recordings and screenshots into polished social-media demo videos and images — the real screen inside a drawn iPhone, Android phone, MacBook or macOS window, on a background matched to the app's colors, with smooth camera zooms (Screen Studio / Awesomepost style), 1–3 devices per frame, up to 4K 60 fps MP4 or PNG. Use when the user wants a device mockup / мокап / рамка айфона / оформить запись экрана, a demo reel or post of their app for Instagram, Threads or X, "zoom into the button", before/after with two phones, a Mac + iPhone hero shot, or mentions Awesomepost, Screen Studio, Rotato or similar tools.
---

# Device mockups for social posts

`scripts/mockup.py` frames a real screen recording or screenshot in a drawn device and
renders it on a background, with camera zooms on a timeline. The screen content stays
pixel-real: frames are decoded by ffmpeg and pasted untouched, never redrawn. Never run
app UI through an image model, because it rewrites text.

Needs `ffmpeg`, `numpy` and `Pillow`. Run the script from this skill's directory:
`python3 ~/.claude/skills/device-mockup/scripts/mockup.py <command>`. Spec paths are
relative to the spec file. Keep specs and renders in the post's own folder, not in the skill.

## Workflow

1. **Get the sources** (see the recording tips below). Ask for the raw files. Don't take
   versions that are already cropped or edited.
2. **Inspect every video:** `mockup.py inspect rec.mov [--trim A B]`. It prints:
   - size, type guess, duration, fps and audio;
   - **zoom candidates**: a small area changes for a while, such as typing or a toggle;
   - **whole-screen changes**: navigation and scrolling;
   - **idle stretches**: candidates for trimming.

   It also writes a contact sheet with a 0..1 grid. Look at it. For an exact focus
   point, run `mockup.py frame rec.mov --t 3.2`; it uses a finer grid.
3. **Agree on the plan before rendering.** Settle these with the user: format, devices and
   layout, trims, background, zoom moments (times, zoom level, focus), title text. On a
   timeline this is 2–4 lines.
4. **Write the spec** (reference below). Then preview the key moments as stills:
   `mockup.py render spec.json --still 0.5,3.4,6.1`. Look at every PNG. A whole video
   costs more to render and to review.
5. **Draft, then final.** `--draft` renders half size at ≤30 fps in seconds. Send the
   draft for a look if the motion matters. The final takes about 1 s per second of
   1080p60 on Apple silicon, about 1.5 s per second at 4K.
6. **Verify the output.** Run `ffprobe` (size, fps, duration, audio). Pull frames at each
   zoom's middle and at its ramps (`ffmpeg -ss T -i out.mp4 -frames:v 1 f.png`) and look
   at them. The device should not be clipped, the title should be readable and gone by
   its `until`, and the focus should be on the right element.

Fast path when the user only wants "make it look nice":
`mockup.py quick rec.mov --out post/demo.mp4 [--format reel] [--zoom auto] [--title "…"]`.
It writes `post/demo.json` (edit it and re-render), then renders the video.

## Spec

```jsonc
{
  "out": "demo.mp4",            // .mp4 = video; .png = a still post (title always shown)
  "format": "reel",             // reel|story 1080x1920, post 1080x1350, square, landscape 1920x1080, "WxH"
  "scale": 1,                   // 2 = 4K (2160x3840). Instagram serves 1080; 2 is for X/YouTube/archive
  "fps": 60,
  "duration": null,             // default: the longest video (delay + trimmed length / speed)
  "background": "auto",         // see Backgrounds
  "layout": "auto",             // auto | row | column | overlap — see Layouts
  "padding": null,              // override the safe margin, fraction of the short side
  "devices": [{
    "src": "rec.mov",           // .mov/.mp4/.gif/... or .png/.jpg
    "type": "auto",             // iphone | android | macbook | window | auto (by aspect ratio)
    "color": "black",           // iphone/android: black natural white desert blue silver #hex
                                // macbook: space-black silver #hex
    "trim": [1.2, 9.0],         // source seconds; null end = to the end
    "speed": 1,                 // 1.5 = 1.5x faster (audio is time-stretched too)
    "delay": 0,                 // output second the device appears and starts playing
    "intro": "rise",            // rise | fade | none (0.8 s)
    "box": null,                // manual placement [center_x, center_y, body_height], 0..1 of canvas;
                                // give every device a box or none
    "island": true,             // iphone: draw the Dynamic Island
    "notch": "auto",            // macbook: auto = notch for ~1.54:1 recordings (notched MacBooks)
    "titlebar": false,          // window: false | "light" | "dark" — only when the capture has none
    "window_title": null,       // window: text in the added title bar
    "tilt": null,               // phone/window 3D pose: {"yaw": -12, "pitch": 5, "roll": 0} or keys
                                //   [{"t": 0, "yaw": -18, "pitch": 7}, {"t": 1.9, "yaw": -3, "ease": "smooth"}, …]
    "sway": null,               // true / {"yaw": 3, "pitch": 1.5, "roll": 0, "bob": 0.006, "period": 8}
    "depth": 0.058,             // phone thickness / body height (the side shows when turned)
    "perspective": 3.0,         // camera distance in body heights; lower = stronger perspective
    "glare": 0.05               // peak opacity of the reflection sliding over the glass; 0 = off
  }],
  "zooms": [                    // camera segments (or "camera" keyframes, not both)
    {"start": 2.0, "end": 5.0, "zoom": 1.8, "device": 0, "focus": [0.5, 0.78], "ramp": 0.6}
  ],
  "auto_zoom": false,           // true / {"max": 2.0, "device": 0}: zooms from the activity analysis
  "font": null,                 // titles' font: null = system SF, or Manrope / Geologica / Unbounded /
                                //   GolosText / Onest (bundled in fonts/), or a .ttf path
  "title": {"text": "Hook with an *accent*", "until": 2.5, "from": 0, "size": null, "color": null,
            "reserve": true, "weight": "Bold", "tracking": 0, "accent": "#ffba8c", "top": null,
            "align": "center", "x": 0.5, "width": 0.86},   // align left + x = left edge, 0..1 of width
  "titles": [                   // more captions, each shown from..until (same keys as title)
    {"text": "Step caption", "from": 6.0, "until": 9.0, "plate": true, "reserve": false}
  ],
  "taps": [{"t": 3.05, "device": 0, "focus": [0.5, 0.56], "release": 0.4}],   // touch markers;
                                //   "hold": s for a long press, "to": [x, y] + hold for a drag
  "audio": "auto"               // auto = first video with sound | none | device index
}
```

**Camera.** `focus` is [x, y] in 0..1 of that device's screen, read from the
`inspect`/`frame` grid. Use `at` for canvas coordinates instead. A zoom ramps in over
`ramp` seconds, holds until `end`, then ramps out. If the next zoom starts within one ramp
of the previous one's end, the camera pans straight to it without zooming out. Use this
to move from the Mac to the phone. For full control, use `"camera": [{"t": 0, "zoom": 1},
{"t": 2.6, "zoom": 1.8, "device": 0, "focus": [0.5, 0.3], "ease": "smooth"}, …]`. Each
key is the state at `t`. The `ease` value (smooth, linear, in, out) shapes the move into
that key. The viewport is clamped to the canvas, so a focus near an edge doesn't get
centered.

**Titles.** `title` is the hook; `titles` adds captions over time, and `title` plus
`titles` together replace the old "second render plus concat" outro: give the outro its own
entry with `until: null`. Words between `*…*` take the `accent` color. `weight` is a name
or a number (700); variable fonts get the optical size matched to the pixel size, so SF
renders as SF Display. `tracking` is letter spacing as a fraction of the size (−0.025 reads
like Apple marketing type). `top` (0..1 of the height) moves the title down, e.g. 0.15 on a
cover so it survives the profile grid's 3:4 crop. For a **side layout** in landscape (text
left, phone right) give the title `"align": "left"`, `x` (its left edge), `width` (max line
width) and `top`, set `"reserve": false`, and place the device with `box`, e.g.
`[0.68, 0.5, 0.86]`; time the titles so they're gone while a zoom brings the phone over
them (titles never zoom). `plate: true` puts the text on a dark
rounded plate. Use it sparingly: over a zoomed screen it covers app text, and if the app
already says the same thing on screen, drop the caption instead. Captions stay at the
top, so check a `--still` at each one.

**Taps.** `taps` draws a touch marker at `t` (output seconds): the circle arrives, presses
and leaves a ripple. It's drawn on the canvas, so it zooms with the camera. Simulator and
integration-test recordings show no touches, and without markers a screen changes "by
itself". Find the moment from the first changed frame after the tap and set `t` about
0.05 s earlier. When the tap opens or closes a screen, the ripple would linger over the
new screen (over an unrelated button): set `t` about 0.17 s before the change and
`"release": 0.2`, so the press lands on the right button and the marker fades fast.
`"hold": 0.8` keeps the finger pressed that long before it lifts (a long press); add
`"to": [x, y]` and the pressed finger slides there over `hold` with an ease-in-out (a drag
or a wheel scroll: drive the app's drag with the same cubic ease-in-out and play that part
at a constant speed, so finger and content move together). Markers follow a tilted device.

**Tilt and sway (3D).** `tilt` turns the device in 3D: `yaw` > 0 turns the right edge
away, `pitch` > 0 leans the top away, `roll` > 0 is clockwise (degrees, ±60). Keys
interpolate like camera keys. `sway` adds a slow sinusoidal float on top (yaw, pitch,
roll in degrees, `bob` a fraction of the height, `period` in seconds). Phones get a side
band (`depth`), a shadow laid in the back plane and a soft `glare`. The flat device is
drawn at 2x when the source has the detail, projected and reduced, so screen text is
resampled once and stays crisp; it's only pixel-exact at yaw = pitch = 0.
- Keep it gentle for UI: ±3–6° while the viewer reads, 15–20° only for an entrance.
  Above ~25° the text is hard to read and the flat drawing starts to show.
- **Seamless loop** for Reels: make the last tilt key equal the first, use `smooth` on
  both, and set the sway `period` to the duration (or a divisor). Use `intro: "none"`
  and titles with `until: null`.
- Camera zooms are computed on the flat layout; with tilt they are fine for small angles.
- Not for `macbook` (its base is drawn front-on).

**Zoom levels.** Use 1.5–2.0 for a text field or a button row. Above 2 gets soft on phone
recordings, because iPhone screen recordings are usually well below screen resolution
(often ~886 px wide); simulator recordings are full resolution. Hold a zoom for at least 1.5 s, or it reads as a jolt. Keep one idea
per zoom.

**Backgrounds**
- `auto`: a soft gradient from the app's accent color, which it finds in the content
  (Vorbi's teal, for example). This is the best default for UI.
- `auto-light`: pastel. `auto-dark`: deep and moody, good for dark-mode apps.
- `"hue": 0.64` (0..1) pins the hue the auto backgrounds are built from. Use it for a
  series, so every screen gets the same background whatever colors it shows.
- `#hex` is a solid color. `#a,#b[,#c]` is a gradient, good for brand colors.
- An image path: cover-fit, plus `background_blur` (px) and `background_dim` (0..1).
- `blur` is the content itself, blurred, darkened and moving. It suits colorful or camera
  footage. On white UIs it comes out flat, so prefer `auto` there.

**Layouts**
- One device is centered in the safe area. In a reel the safe area keeps clear of the
  Reels UI at the bottom, and space is reserved under the title.
- `row` puts devices side by side, at their real relative sizes. It suits before/after.
- `column` stacks them vertically. Auto picks it for two Mac devices in a portrait canvas.
- `overlap`, with a Mac device: a phone in front at the lower right (a second phone goes
  lower left). With phones only, two phones overlap, and three make a fan with device 0
  in front.

## Recording tips

- **iOS Simulator** (full resolution, clean status bar):
  `xcrun simctl status_bar booted override --time 9:41 --batteryState charged --batteryLevel 100 --wifiBars 3 --cellularBars 4`,
  then `xcrun simctl io booted recordVideo --codec=h264 rec.mov` (Ctrl+C stops).
  Run `xcrun simctl status_bar booted clear` afterwards.
- **iPhone**: Control Center → Screen Recording, with a Focus mode on so no notifications
  appear. Trim off the first second (the countdown) and the end. The red recording pill in
  the status bar can't be removed; prefer the simulator for hero shots.
- **Android emulator**: `adb shell screenrecord /sdcard/rec.mp4` (3 min max), then
  `adb pull /sdcard/rec.mp4`, with type `android`.
- **Mac**: Cmd+Shift+5.
  - **Record Entire Screen** gives type `macbook`; the notch is drawn automatically for
    notched MacBooks.
  - **Record Selected Portion** around one window gives type `window`. Such a recording
    already contains the app's own title bar, so don't add `titlebar`.

  Close what you don't want seen, hide the desktop and turn on Do Not Disturb.
- Move slowly and pause about 1 s after each action. Pauses give zooms room and leave
  places to trim.

## Pitfalls

- Move the camera only while the screen is still. A screen transition plus a camera move
  reads as a jerk, and simulators often drop a frame or two (0.1–0.2 s) on transitions.
  For a key moment that flashes by (a goal reached before a sheet covers it), freeze that
  frame for ~1 s in a prep step (ffmpeg `loop`) before rendering. For a dismissal that
  happens in two frames, use a 0.3 s `xfade` dissolve.

- The type guess works by aspect ratio: under 0.62 is a phone; 1.5–1.66 and at least 2400
  px wide is a full Mac screen; anything else is a window. A cropped phone recording or an
  iPad capture needs `type` set by hand. iPad isn't drawn yet; use `window`.
- `--still` on a video spec shows the title only inside its time range. A `.png` output is
  a static post, so its title always shows.
- Several devices with no `delay` are staggered by 0.12 s, so they don't rise as one
  block. Set `delay` to time them yourself.
- Devices that overlap, or a `blur` background, switch the renderer to per-frame layering.
  That is correct but slower.
- The script warns when a device sticks out of the canvas, or when the source's aspect
  ratio doesn't fit the type. Don't ignore those warnings.

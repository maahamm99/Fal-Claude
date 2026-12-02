"""Render a 9:16 UGC-style product video from a voiceover + product stills.

Usage: python3 video/render_ugc.py <voiceover.mp3> <out.mp4>

Cuts land on natural pauses in the voiceover (ffmpeg silencedetect), each shot
gets a Ken Burns move plus a punch-in on the cut, brand-message overlays pop in
with a spring animation, whooshes are mixed under cuts, and the voice is
cleaned up and loudness-normalised to -14 LUFS for social.
"""
import math, os, re, subprocess, sys, tempfile, wave
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
W, H, FPS = 1080, 1920, 30
AMARANTH = (122, 24, 78)
BLUSH = (245, 226, 220)
FONT_BLACK = "/usr/share/fonts/opentype/inter/InterDisplay-Black.otf"
FONT_BOLD = "/usr/share/fonts/opentype/inter/InterDisplay-Bold.otf"
LEAD_IN = 2.85      # dead air at the head of the ElevenLabs file
TAIL = 2.0          # extra end-card hold after the voice finishes

IMG = {k: os.path.join(ROOT, f"Resistance_8_bands_Summer_Color_Amaranth_{v}.webp")
       for k, v in dict(F="Full_Body", Fr="Front", B="Back", Bo="Bottom").items()}

# (image, (cx0, cy0, zoom0), (cx1, cy1, zoom1)) in 2000px source coordinates.
# zoom=1 -> crop height is the full 2000px.
FRAMINGS = [
    ("F",  (1000, 1000, 1.00), (1000, 900, 1.12)),   # hero full body
    ("Fr", (1000, 1050, 1.25), (1000, 950, 1.45)),   # front legs
    ("Bo", (850, 1000, 1.35), (1150, 1000, 1.35)),   # band detail pan
    ("F",  (1000, 520, 2.30), (1000, 560, 2.05)),    # face / top
    ("B",  (990, 700, 1.80), (990, 820, 2.00)),      # back, glutes
    ("Fr", (1000, 1700, 2.60), (1000, 1550, 2.20)),  # shoes -> calves tilt up
    ("F",  (1000, 1250, 1.50), (1000, 1100, 1.70)),  # legs
    ("Bo", (1000, 1000, 1.05), (1000, 900, 1.30)),   # detail push in
    ("Fr", (1000, 420, 2.20), (1000, 520, 2.00)),    # waistband
    ("B",  (990, 1000, 1.00), (990, 1000, 1.15)),    # back full
    ("F",  (1000, 800, 1.60), (1000, 650, 1.90)),    # torso tilt
    ("Bo", (1150, 700, 1.60), (900, 900, 1.80)),     # pocket diagonal
]

# Brand-message overlays (copy from copy/…/variations.md), by fraction of runtime.
OVERLAYS = [
    (0.000, 0.075, "hook",  ["RESISTANCE,", "YOU CAN WEAR"]),
    (0.10, 0.22,   "pill",  ["8 built-in resistance bands"]),
    (0.26, 0.38,   "pill",  ["No gym. No extra time."]),
    (0.42, 0.54,   "pill",  ["Tone with every step"]),
    (0.58, 0.70,   "pill",  ["Breathable · Machine washable"]),
    (0.74, 0.86,   "pill",  ["14-day money-back guarantee"]),
]


def run(cmd, **kw):
    return subprocess.run(cmd, check=True, capture_output=True, text=True, **kw)


def silences(path):
    err = subprocess.run(["ffmpeg", "-hide_banner", "-i", path, "-af",
                          "silencedetect=noise=-35dB:d=0.25", "-f", "null", "-"],
                         capture_output=True, text=True).stderr
    st = [float(x) for x in re.findall(r"silence_start: ([\d.]+)", err)]
    en = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", err)]
    return list(zip(st, en))


def cut_points(sil, start, end, min_len=2.2, max_len=4.2):
    """Cut in the middle of pauses, merging so shots are 2.2–4.2s."""
    mids = [(a + b) / 2 for a, b in sil if a > start + 0.5 and b < end - 0.5]
    cuts, last = [start], start
    for m in mids:
        if m - last >= min_len:
            cuts.append(m); last = m
    out = [cuts[0]]
    for c in cuts[1:] + [end]:
        while c - out[-1] > max_len:       # split overly long shots
            out.append(out[-1] + (c - out[-1]) / 2 if c - out[-1] < 2 * max_len else out[-1] + max_len)
        out.append(c)
    return out


def ease(t):
    return t * t * (3 - 2 * t)


def spring(t):
    """0->1 with a small overshoot, settles ~t=1."""
    if t <= 0: return 0.0
    if t >= 1: return 1.0
    return 1 - math.exp(-6 * t) * math.cos(9 * t)


def crop_frame(img, cx, cy, zoom):
    S = img.size[0]
    ch = S / zoom
    cw = ch * W / H
    cx = min(max(cx, cw / 2), S - cw / 2)
    cy = min(max(cy, ch / 2), S - ch / 2)
    box = (cx - cw / 2, cy - ch / 2, cx + cw / 2, cy + ch / 2)
    return img.resize((W, H), Image.BICUBIC, box=box)


def text_size(font, s):
    b = font.getbbox(s)
    return b[2] - b[0], b[3] - b[1], b[1]


def draw_hook(lines, p):
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    font = ImageFont.truetype(FONT_BLACK, 104)
    y = 300
    for i, s in enumerate(lines):
        k = spring(min(1, max(0, (p - i * 0.12) / 0.6)))
        tw, th, off = text_size(font, s)
        x = (W - tw) / 2
        yy = y + (1 - k) * 80
        a = int(255 * min(1, k * 1.5))
        fill = (255, 255, 255, a) if i == 0 else (255, 214, 232, a)
        d.text((x, yy - off), s, font=font, fill=fill,
               stroke_width=10, stroke_fill=(40, 8, 26, a))
        y += th + 30
    return layer


def draw_pill(text, p, out_p):
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    font = ImageFont.truetype(FONT_BOLD, 58)
    tw, th, off = text_size(font, text)
    pw, ph = tw + 96, th + 64
    k = spring(min(1, p / 0.5)) * (1 - ease(min(1, max(0, out_p))))
    if k <= 0.01:
        return layer
    pill = Image.new("RGBA", (pw + 40, ph + 40), (0, 0, 0, 0))
    pd = ImageDraw.Draw(pill)
    pd.rounded_rectangle((20, 28, pw + 20, ph + 28), ph // 2, fill=(0, 0, 0, 90))
    pill = pill.filter(ImageFilter.GaussianBlur(10))
    pd = ImageDraw.Draw(pill)
    pd.rounded_rectangle((20, 20, pw + 20, ph + 20), ph // 2, fill=AMARANTH + (240,))
    pd.text((20 + 48, 20 + 32 - off), text, font=font, fill=(255, 255, 255))
    s = 0.6 + 0.4 * k
    pill = pill.resize((max(1, int(pill.width * s)), max(1, int(pill.height * s))), Image.BICUBIC)
    alpha = pill.getchannel("A").point(lambda v: int(v * min(1, k)))
    pill.putalpha(alpha)
    layer.alpha_composite(pill, (int((W - pill.width) / 2), int(H * 0.70 - pill.height / 2)))
    return layer


def draw_endcard(p, bg):
    frame = bg.filter(ImageFilter.GaussianBlur(18 * ease(min(1, p * 2))))
    tint = Image.new("RGBA", (W, H), AMARANTH + (int(170 * ease(min(1, p * 2))),))
    frame = Image.alpha_composite(frame.convert("RGBA"), tint)
    d = ImageDraw.Draw(frame)
    k1, k2, k3 = (spring(min(1, max(0, (p - o) / 0.35))) for o in (0.05, 0.15, 0.25))
    f1 = ImageFont.truetype(FONT_BLACK, 92)
    f2 = ImageFont.truetype(FONT_BOLD, 52)
    for s, f, y, k in (("Resistance Band", f1, 640, k1), ("Leggings", f1, 750, k1),
                       ("8 built-in bands · 14-day returns", f2, 900, k2)):
        tw, th, off = text_size(f, s)
        d.text(((W - tw) / 2, y + (1 - k) * 60 - off), s, font=f,
               fill=(255, 255, 255, int(255 * min(1, k))))
    # CTA button with a gentle pulse
    f3 = ImageFont.truetype(FONT_BLACK, 64)
    s = "SHOP NOW"
    tw, th, off = text_size(f3, s)
    pulse = 1 + 0.04 * math.sin(p * 12) * k3
    bw, bh = (tw + 160) * pulse, (th + 80) * pulse
    bx, by = (W - bw) / 2, 1120 + (1 - k3) * 80
    if k3 > 0.01:
        d.rounded_rectangle((bx, by, bx + bw, by + bh), bh / 2, fill=(255, 255, 255, int(255 * min(1, k3))))
        d.text(((W - tw) / 2, by + (bh - th) / 2 - off), s, font=f3, fill=AMARANTH + (int(255 * min(1, k3)),))
    return frame.convert("RGB")


def make_audio(src, dur, cuts, tmp):
    voice = os.path.join(tmp, "voice.wav")
    run(["ffmpeg", "-y", "-ss", str(LEAD_IN), "-i", src, "-af",
         "highpass=f=80,acompressor=threshold=-20dB:ratio=3:attack=5:release=120,"
         "equalizer=f=3500:t=q:w=1:g=2,loudnorm=I=-14:TP=-1.5:LRA=7",
         "-ar", "48000", "-ac", "2", voice])
    with wave.open(voice) as w:
        a = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32).reshape(-1, 2) / 32768
    n = int(dur * 48000)
    mix = np.zeros((n, 2), np.float32)
    mix[:min(n, len(a))] = a[:n]
    rng = np.random.default_rng(7)
    L = int(0.35 * 48000)
    for c in cuts:                           # filtered-noise whoosh centred on each cut
        noise = rng.standard_normal(L).astype(np.float32)
        noise = np.convolve(noise, np.ones(24) / 24, "same")
        env = np.sin(np.linspace(0, math.pi, L)) ** 2
        w_ = noise * env * 0.10
        s = int((c - 0.2) * 48000)
        if 0 <= s and s + L <= n:
            mix[s:s + L, 0] += w_ * 0.8
            mix[s:s + L, 1] += w_
    out = os.path.join(tmp, "mix.wav")
    with wave.open(out, "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(48000)
        w.writeframes((np.clip(mix, -1, 1) * 32767).astype(np.int16).tobytes())
    return out


def main(src, out):
    total = float(run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                       "-of", "csv=p=0", src]).stdout)
    speech_end = total - LEAD_IN
    dur = speech_end + TAIL
    end_card_start = speech_end - 1.0
    sil = [(a - LEAD_IN, b - LEAD_IN) for a, b in silences(src) if b > LEAD_IN]
    cuts = cut_points(sil, 0.0, end_card_start)
    shots = list(zip(cuts[:-1], cuts[1:]))
    print(f"{len(shots)} shots, {dur:.1f}s")

    imgs = {k: Image.open(v).convert("RGB") for k, v in IMG.items()}
    tmp = tempfile.mkdtemp()
    audio = make_audio(src, dur, cuts[1:-1], tmp)

    enc = subprocess.Popen(
        ["ffmpeg", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
         "-i", "-", "-i", audio, "-c:v", "libx264", "-preset", "medium", "-crf", "18",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
         "-shortest", out], stdin=subprocess.PIPE)

    last_bg = None
    for fi in range(int(dur * FPS)):
        t = fi / FPS
        if t < end_card_start:
            si = next(i for i, (a, b) in enumerate(shots) if a <= t < b) if t < shots[-1][1] else len(shots) - 1
            a, b = shots[si]
            key, s0, s1 = FRAMINGS[si % len(FRAMINGS)]
            u = ease((t - a) / (b - a))
            cx, cy, z = (s0[j] + (s1[j] - s0[j]) * u for j in range(3))
            since = t - a
            if si > 0 and since < 0.2:            # punch-in on the cut
                z *= 1 + 0.10 * (1 - ease(since / 0.2))
            frame = crop_frame(imgs[key], cx, cy, z)
            if si > 0 and since < 0.1 and si % 3 == 0:  # flash every third cut
                frame = Image.blend(frame, Image.new("RGB", (W, H), (255, 255, 255)), 0.55 * (1 - since / 0.1))
            last_bg = frame
            frame = frame.convert("RGBA")
            # soft vignette for text legibility
            frac = t / end_card_start
            for f0, f1, kind, lines in OVERLAYS:
                if f0 <= frac < f1 + 0.02:
                    span = (f1 - f0) * end_card_start
                    p = (t - f0 * end_card_start) / span
                    if kind == "hook":
                        frame.alpha_composite(draw_hook(lines, p * 3))
                    else:
                        out_p = (t - f1 * end_card_start) / 0.3
                        frame.alpha_composite(draw_pill(lines[0], p * span, out_p))
            frame = frame.convert("RGB")
        else:
            frame = draw_endcard((t - end_card_start) / (dur - end_card_start), last_bg)
        # progress bar
        d = ImageDraw.Draw(frame)
        d.rectangle((0, 0, int(W * t / dur), 10), fill=(255, 255, 255))
        enc.stdin.write(frame.tobytes())
        if fi % 300 == 0:
            print(f"  {t:5.1f}s", flush=True)
    enc.stdin.close()
    enc.wait()


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])

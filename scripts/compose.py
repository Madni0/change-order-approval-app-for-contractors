"""Compose recorded frames into a 1080x1350 (4:5) MP4 + thumbnail.

One encoded file per scene, joined with concat -c copy (see the playbook).
"""
import json
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "out"
FR = OUT / "frames"
COMP = OUT / "comp"
SCN = OUT / "scenes"
for d in (COMP, SCN):
    d.mkdir(exist_ok=True)
    for f in d.glob("*"):
        f.unlink()
DOCS = ROOT.parent / "docs"
W, H = 1080, 1350
BG = (31, 42, 55)
FONT = "/usr/share/fonts/opentype/inter/Inter-SemiBold.otf"
BOLD = "/usr/share/fonts/opentype/inter/Inter-Bold.otf"
CAP_Y = 1222

run = json.loads((OUT / "run.json").read_text())


def rounded(img, r):
    m = Image.new("L", img.size, 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, img.size[0] - 1, img.size[1] - 1], r, fill=255)
    return m


def caption(canvas, text):
    d = ImageDraw.Draw(canvas)
    f = ImageFont.truetype(FONT, 40)
    tw = d.textlength(text, font=f)
    assert tw <= 1000, (text, tw)
    pw, ph = tw + 64, 82
    x0 = (W - pw) / 2
    d.rounded_rectangle([x0, CAP_Y - ph / 2, x0 + pw, CAP_Y + ph / 2], 41, fill=(255, 255, 255))
    d.text((W / 2, CAP_Y), text, font=f, fill=(24, 33, 43), anchor="mm")


def place(canvas, src, scale, top, tap=None):
    w, h = int(src.width * scale), int(src.height * scale)
    im = src.resize((w, h), Image.LANCZOS)
    x = (W - w) // 2
    sh = Image.new("RGBA", (w + 80, h + 80), (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle([40, 50, w + 40, h + 40], 34, fill=(0, 0, 0, 110))
    sh = sh.filter(ImageFilter.GaussianBlur(18))
    canvas.paste(sh, (x - 40, top - 40), sh)
    canvas.paste(im, (x, top), rounded(im, 34))
    if tap:
        tx, ty = x + tap[0] * 2 * scale, top + tap[1] * 2 * scale
        ov = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        od = ImageDraw.Draw(ov)
        od.ellipse([tx - 46, ty - 46, tx + 46, ty + 46], fill=(255, 255, 255, 90), outline=(255, 255, 255, 220), width=5)
        canvas.alpha_composite(ov)


scenes = []
for i, fr in enumerate(run["frames"]):
    src = Image.open(FR / fr["file"]).convert("RGB")
    c = Image.new("RGBA", (W, H), BG + (255,))
    if fr["kind"] == "phone":
        place(c, src, 0.86, 50, fr["tap"])
    else:
        # trim the empty page background, keep at most what fits above the caption
        crop_h = min(src.height, 1185)
        px = src.load()
        bottom = crop_h
        bgc = px[5, src.height - 5]
        for y in range(crop_h - 1, 200, -1):
            row = [px[x, y] for x in range(0, src.width, 16)]
            if any(abs(p[0] - bgc[0]) + abs(p[1] - bgc[1]) + abs(p[2] - bgc[2]) > 12 for p in row):
                bottom = min(crop_h, y + 30)
                break
        src = src.crop((0, 0, src.width, bottom))
        if bottom >= 1185:  # cut through content: fade the last 120 px into the page colour
            fade = Image.new("RGB", src.size, bgc)
            m = Image.new("L", src.size, 0)
            md = ImageDraw.Draw(m)
            for k in range(120):
                md.line([(0, src.height - 120 + k), (src.width, src.height - 120 + k)], fill=int(255 * k / 119))
            src = Image.composite(fade, src, m)
        scale = 1000 / src.width
        h = src.height * scale
        top = int(max(50, (CAP_Y - 70 - h) / 2))
        place(c, src, scale, top)
    caption(c, fr["caption"])
    p = COMP / f"{i:02d}.png"
    c.convert("RGB").save(p)
    scenes.append((p, round(fr["secs"] * 1.3, 2)))

parts = []
for i, (p, secs) in enumerate(scenes):
    out = SCN / f"s{i:02d}.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-t", str(secs), "-i", str(p),
                    "-r", "30", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                    "-pix_fmt", "yuv420p", "-vf", "scale=1080:1350", str(out)], check=True)
    parts.append(out)
lst = SCN / "list.txt"
lst.write_text("".join(f"file '{p.name}'\n" for p in parts))
DOCS.mkdir(exist_ok=True)
video = DOCS / "change-order-approval-demo.mp4"
subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
                "-c", "copy", "-movflags", "+faststart", str(video)], check=True)

# thumbnail: the signed phone screen + headline
th = Image.new("RGBA", (W, H), BG + (255,))
d = ImageDraw.Draw(th)
fb = ImageFont.truetype(BOLD, 70)
d.text((W / 2, 112), "Change orders signed", font=fb, fill=(255, 255, 255), anchor="mm")
d.text((W / 2, 196), "before the work starts", font=fb, fill=(110, 231, 183), anchor="mm")
sign = [f for f in run["frames"] if f["file"].endswith("sign2.png")][0]
place(th, Image.open(FR / sign["file"]).convert("RGB"), 0.78, 268)
th.convert("RGB").save(DOCS / "change-order-approval-thumbnail.jpg", quality=92)
dur = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                      str(video)], capture_output=True, text=True).stdout.strip()
print("video", video, dur, "s", video.stat().st_size // 1024, "KB")

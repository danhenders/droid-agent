"""Turn a run's screen recording into a captioned demo video: the phone on the left, what the agent is doing on
the right (model, goal, each tool call as it happens, time, cost, and the checker's result at the end).

  python eval/make_demo.py runs/<run_dir> [--speed 2] [--out demo.mp4]
"""

from __future__ import annotations

import argparse
import json
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H = 1920, 1080
PHONE_H = 1040
PANEL_X = 560
BG, FG, DIM, ACCENT, GOOD, BAD = (16, 18, 24), (235, 237, 242), (140, 146, 160), (120, 170, 255), (90, 200, 120), \
    (235, 100, 90)
FONT = "/System/Library/Fonts/HelveticaNeue.ttc"
MONO = "/System/Library/Fonts/Menlo.ttc"


def font(size, mono=False, bold=False):
    return ImageFont.truetype(MONO if mono else FONT, size, index=1 if bold and not mono else 0)


def wrap(draw, text, f, width):
    lines, line = [], ""
    for word in text.split():
        trial = (line + " " + word).strip()
        if draw.textlength(trial, font=f) <= width:
            line = trial
        else:
            if line:
                lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines


def describe(step) -> str:
    a = step.get("args") or {}
    name = step["tool"].replace("phone_", "")
    if name == "open":
        s = f"open “{a.get('name')}”"
    elif name == "tap":
        s = f"tap “{a['label']}”" if a.get("label") else f"tap at ({a.get('x')}, {a.get('y')})"
        if a.get("long_press_ms"):
            s = "long " + s
    elif name == "type":
        t = a.get("text", "")
        s = f"type “{t[:60]}{'…' if len(t) > 60 else ''}”" + (f" into “{a['label']}”" if a.get("label") else "")
    elif name == "swipe":
        s = f"scroll {a.get('direction')}" if a.get("direction") else "swipe"
    elif name == "key":
        s = f"press {a.get('key')}"
    elif name == "screen":
        s = "look at the screen" + (" (with screenshot)" if a.get("include_image", True) else "")
    else:
        s = name
    r = step.get("result") or {}
    if not r.get("ok"):
        s += "  — failed: " + (r.get("error") or "")[:60]
    elif step["tool"] == "phone_type" and (r.get("payload") or {}).get("committed"):
        s += "  — read back OK"
    return s


def panel(setup, result, steps, current, elapsed, cost, speed, final=False) -> Image.Image:
    im = Image.new("RGB", (W - PANEL_X, H), BG)
    d = ImageDraw.Draw(im)
    x, y, width = 40, 40, W - PANEL_X - 80
    d.text((x, y), "Open Android agent", font=font(40, bold=True), fill=FG)
    y += 58
    model = setup["model"]
    via = f" via {setup['provider']}" if setup.get("provider") else ""
    d.text((x, y), f"{model}{via}  ·  Android {setup.get('android', '16')} emulator", font=font(24), fill=ACCENT)
    y += 46
    for line in wrap(d, "Task: " + setup["goal"], font(26), width)[:4]:
        d.text((x, y), line, font=font(26), fill=FG)
        y += 34
    y += 18
    d.line((x, y, x + width, y), fill=(50, 54, 64), width=2)
    y += 22
    shown = steps[max(0, current - 13): current + 1]
    first = max(0, current - 13)
    for i, st in enumerate(shown, start=first):
        is_now = i == current and not final
        f = font(25, mono=False, bold=is_now)
        col = FG if is_now else DIM
        line = f"{i + 1:>2}. {describe(st)}"
        for j, part in enumerate(wrap(d, line, f, width)[:2]):
            d.text((x + (0 if j == 0 else 44), y), part, font=f, fill=col)
            y += 33
        y += 6
    # footer
    fy = H - 130
    d.line((x, fy, x + width, fy), fill=(50, 54, 64), width=2)
    spd = f"  ·  video at {speed:g}× speed" if speed != 1 else ""
    d.text((x, fy + 20), f"{elapsed:5.0f} s  ·  {len(steps[:current + 1])} actions  ·  ${cost:.4f}{spd}",
           font=font(26), fill=DIM)
    if final:
        ok = result.get("checker") == 1.0
        msg = "PASSED  (checked on the phone's own data)" if ok else "FAILED  (checked on the phone's own data)"
        d.text((x, fy + 62), msg, font=font(30, bold=True), fill=GOOD if ok else BAD)
    else:
        d.text((x, fy + 62), "working…", font=font(28), fill=ACCENT)
    return im


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir")
    ap.add_argument("--speed", type=float, default=1.0)
    ap.add_argument("--out")
    ap.add_argument("--lead", type=float, default=1.5, help="seconds of recording before the agent's first call")
    a = ap.parse_args()
    run = Path(a.run_dir)
    setup = json.loads((run / "setup.json").read_text())
    result = json.loads((run / "result.json").read_text())
    trace = json.loads((run / "trace.json").read_text())
    steps = [s for s in trace if s["kind"] == "tool"]
    video = run / "video.mp4"
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                str(video)], capture_output=True, text=True).stdout)
    if result.get("video_started_at"):
        t0 = result["video_started_at"]
    else:  # older runs: the first action started (its model time + phone time) before its record, after the lead
        s0 = trace[0]
        t0 = s0["t"] - s0.get("model_s", 0) - s0.get("phone_s", 0) - a.lead
    # each panel starts when its action starts (record time minus the phone's time)
    starts = [max(0.0, s["t"] - s.get("phone_s", 0) - t0) for s in steps]
    total_cost = result.get("cost_usd") or 0
    n = max(1, len(steps))
    tmp = Path(tempfile.mkdtemp())
    entries = []
    first = starts[0] if starts else dur
    img = panel(setup, result, steps, -1, 0, 0, a.speed)
    img.save(tmp / "p_start.png")
    entries.append(("p_start.png", first))
    for i, st in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else dur - 2.0
        name = f"p{i:03d}.png"
        panel(setup, result, steps, i, st, total_cost * (i + 1) / n, a.speed).save(tmp / name)
        entries.append((name, max(0.05, end - st)))
    panel(setup, result, steps, len(steps) - 1, result.get("seconds", dur), total_cost, a.speed, final=True) \
        .save(tmp / "p_end.png")
    entries.append(("p_end.png", 2.0 + 2.5 * a.speed))
    listing = tmp / "panels.txt"
    listing.write_text("".join(f"file '{nm}'\nduration {du:.3f}\n" for nm, du in entries) + f"file '{entries[-1][0]}'\n")
    out = Path(a.out) if a.out else run / "demo.mp4"
    pw = round(1080 * PHONE_H / 2400 / 2) * 2
    filt = (f"[0:v]scale={pw}:{PHONE_H},pad={PANEL_X}:{H}:({PANEL_X}-{pw})/2:({H}-{PHONE_H})/2:color=0x101218,"
            f"tpad=stop_mode=clone:stop_duration={2.5 * a.speed},setpts=PTS/{a.speed}[ph];"
            f"[1:v]fps=30,setpts=PTS/{a.speed}[pa];[ph][pa]hstack=inputs=2,fps=30[v]")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(video), "-f", "concat", "-safe", "0", "-i", str(listing),
                    "-filter_complex", filt, "-map", "[v]", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "23",
                    "-preset", "medium", "-shortest", str(out)], check=True)
    print(out)


if __name__ == "__main__":
    main()

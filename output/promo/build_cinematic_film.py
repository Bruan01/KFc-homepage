#!/usr/bin/env python3
"""把逐帧真实渲染章节编码、xfade 转场、叠加声音，输出最终发布会成片。"""
import os
import subprocess

FF = subprocess.check_output(
    ["python3", "-c", "import imageio_ffmpeg;print(imageio_ffmpeg.get_ffmpeg_exe())"],
    text=True,
).strip()
D = os.path.dirname(os.path.abspath(__file__))
FPS = 24
OVER = 0.7
OFFSETS = [4.3, 8.6, 12.9]
TRANS = ["fadeblack", "circleopen", "fadeblack"]


def run(args, label):
    print("[" + label + "]", flush=True)
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode:
        print(r.stderr[-3000:])
        raise SystemExit("FAILED " + label)


def encode_chapter(c):
    src = os.path.join(D, "frames", f"ch{c}", "%05d.png")
    dst = os.path.join(D, f"cine-{c}.mp4")
    run([FF, "-y", "-framerate", str(FPS), "-i", src,
         "-c:v", "libx264", "-preset", "medium", "-crf", "17",
         "-pix_fmt", "yuv420p", "-r", str(FPS), "-an", dst], f"encode ch{c}")


for c in range(1, 5):
    encode_chapter(c)

inputs = []
for c in range(1, 5):
    inputs += ["-i", os.path.join(D, f"cine-{c}.mp4")]

fc = ""
for i in range(4):
    fc += f"[{i}:v]format=yuv420p,settb=AVTB,setsar=1[vi{i}];"
prev = "vi0"
for i, (off, tr) in enumerate(zip(OFFSETS, TRANS), start=1):
    out = f"v{i}"
    fc += (f"[{prev}][vi{i}]xfade=transition={tr}:duration={OVER}:"
           f"offset={off:.2f}[{out}];")
    prev = out
fc += f"[{prev}]format=yuv420p[vout]"

sound = os.path.join(D, "launch-sound.wav")
final = os.path.join(D, "KFLOW_Terminal_Cinematic.mp4")
run([FF, "-y"] + inputs + ["-i", sound,
     "-filter_complex", fc, "-map", "[vout]", "-map", "4:a",
     "-c:v", "libx264", "-preset", "medium", "-crf", "18",
     "-pix_fmt", "yuv420p", "-r", str(FPS),
     "-c:a", "aac", "-b:a", "192k", "-ar", "44100",
     "-shortest", "-movflags", "+faststart", final], "final film")
print("DONE:", final, round(os.path.getsize(final) / 1024 / 1024, 2), "MB")

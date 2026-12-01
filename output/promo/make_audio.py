#!/usr/bin/env python3
"""为发布会成片生成原创声音设计：低频铺底、心跳节拍、转场 whoosh、翻页 tick。"""
import math
import os
import wave

import numpy as np

OUT = os.path.dirname(os.path.abspath(__file__))
SR = 44100
DUR = 17.9                      # 四章 5s，3 次 0.7s 交叠
XFADE = [4.3, 8.6, 12.9]        # 转场起点

rng = np.random.default_rng(20261201)
t = np.arange(int(SR * DUR), dtype=np.float64) / SR
L = np.zeros_like(t)
R = np.zeros_like(t)


def add(freq, amp, phase=0.0, pan=0.0, lfo=None):
    global L, R
    sig = amp * np.sin(2 * math.pi * freq * t + phase)
    if lfo is not None:
        sig *= (0.75 + 0.25 * np.sin(2 * math.pi * lfo * t))
    L += sig * (1 - pan) / 2
    R += sig * (1 + pan) / 2


# --- 低频铺底：根音 + 五度 + 八度，缓慢起伏 ---
add(55.0, 0.085, 0.0, -0.05, 0.11)
add(82.41, 0.042, 0.7, 0.05, 0.09)
add(110.0, 0.026, 1.4, 0.10, 0.07)
add(164.81, 0.014, 2.1, -0.12, 0.05)
add(220.0, 0.009, 0.3, 0.15, 0.06)

# --- 心跳节拍：每 0.86s 一次柔和低频脉冲 ---
for beat in np.arange(0.43, DUR, 0.86):
    env = np.exp(-18.0 * np.maximum(0.0, t - beat))
    hit = 0.16 * env * np.sin(2 * math.pi * 58 * t)
    L += hit * 0.55
    R += hit * 0.45

# --- 开场低频冲击 ---
env0 = np.exp(-6.0 * t) * (1 - np.exp(-90.0 * t))
boom = 0.22 * env0 * np.sin(2 * math.pi * 44 * t)
L += boom
R += boom


def whoosh(start, length=0.85, amp=0.16, reverse=False):
    """噪声扫频 + 带通形态（一阶差分模拟），做转场气流声。"""
    n = int(SR * length)
    noise = rng.standard_normal(n)
    # 一级低通让噪声变柔和
    filt = np.empty(n)
    acc = 0.0
    for i in range(n):
        acc += 0.08 * (noise[i] - acc)
        filt[i] = acc
    env = np.sin(math.pi * np.linspace(0, 1, n)) ** 1.6
    if reverse:
        env = env[::-1]
    seg = amp * filt * env * 4.0
    lo = max(0, int(start * SR))
    hi = min(len(L), lo + n)
    L[lo:hi] += seg[: hi - lo] * 0.75
    R[lo:hi] += seg[: hi - lo] * 0.85
    # 上扬音调
    f = np.linspace(180, 720, n)
    tone = 0.045 * env * np.sin(2 * math.pi * np.cumsum(f) / SR)
    L[lo:hi] += tone[: hi - lo]
    R[lo:hi] += tone[: hi - lo]


for i, x in enumerate(XFADE):
    whoosh(x - 0.30, 0.95, 0.14, reverse=(i == 1))

# --- 第三章六屏翻页 tick ---
for k in range(1, 6):
    x = XFADE[1] + 0.10 + k * 0.80
    n = int(SR * 0.10)
    env = np.exp(-45 * np.linspace(0, 1, n))
    tick = 0.075 * env * (np.sin(2 * math.pi * 1680 * np.arange(n) / SR)
                          + 0.4 * rng.standard_normal(n))
    lo = int(x * SR)
    hi = min(len(L), lo + n)
    L[lo:hi] += tick[: hi - lo] * (0.6 if k % 2 else 0.4)
    R[lo:hi] += tick[: hi - lo] * (0.4 if k % 2 else 0.6)

# --- 收尾渐弱 ---
fade = np.ones_like(t)
tail_n = int(1.6 * SR)
fade[-tail_n:] = np.linspace(1, 0, tail_n)
L *= fade
R *= fade

# 归一化 + 软限幅
peak = max(np.max(np.abs(L)), np.max(np.abs(R)), 1e-6)
L, R = L / peak * 0.72, R / peak * 0.72
L = np.tanh(L * 1.2)
R = np.tanh(R * 1.2)

data = np.stack([L, R], axis=1)
pcm = np.clip(data * 32767, -32768, 32767).astype("<i2")
path = os.path.join(OUT, "launch-sound.wav")
with wave.open(path, "wb") as w:
    w.setnchannels(2)
    w.setsampwidth(2)
    w.setframerate(SR)
    w.writeframes(pcm.tobytes())
print("audio:", path, round(os.path.getsize(path) / 1024), "KB", DUR, "s")

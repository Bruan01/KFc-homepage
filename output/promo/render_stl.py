#!/usr/bin/env python3
"""软件光栅化真实 STL 外壳 + 贴真实固件屏幕画面（纯 Python，无浏览器依赖）。"""
import math
import os
import struct

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

ROOT = "/Volumes/momo/Code/MYPERSONAL/kfc/KFLOW"
OUT = os.path.join(ROOT, "output/promo")
CASE = os.path.join(ROOT, "hardware/case")

# 外壳实测参数（build_case.py）
CASE_W, CASE_H, CASE_D = 63.0, 105.0, 68.0
WIN_X0, WIN_X1 = 7.5, 55.5
WIN_Y0, WIN_Y1 = 15.5, 95.5
CX, CY = CASE_W / 2, CASE_H / 2
CZ = CASE_D / 2

W, H = 1152, 768

# 材质色（发布会冷调）
MAT = {
    "front_bezel": np.array([0.72, 0.80, 0.89]),
    "partition": np.array([0.55, 0.66, 0.78]),
    "back_box": np.array([0.66, 0.74, 0.84]),
}


def load_stl(path):
    """逐三角解析二进制 STL（12 float + uint16 attr，stride=50）。"""
    with open(path, "rb") as f:
        data = f.read()
    n = struct.unpack_from("<I", data, 80)[0]
    out = np.empty((n, 3, 3), dtype=np.float64)
    for i in range(n):
        off = 84 + i * 50 + 12  # 跳过法线
        vals = struct.unpack_from("<9f", data, off)
        out[i] = np.array(vals).reshape(3, 3)
    return out


def normalize(v):
    n = np.linalg.norm(v, axis=-1, keepdims=True)
    return v / np.maximum(n, 1e-9)


def look_at(eye, target, up=np.array([0.0, 1.0, 0.0])):
    f = normalize(target - eye)
    r = normalize(np.cross(f, up))
    u = np.cross(r, f)
    return np.stack([r, u, -f]), eye


def project(pts, eye, target, fov=38.0):
    """pts: (N,3) -> 屏幕坐标 (N,2) 与深度 (N,)"""
    R, eye = look_at(eye, target)
    cam = (pts - eye) @ R.T  # N,3  (x right, y up, -z forward)
    z = -cam[:, 2]
    focal = (H / 2) / math.tan(math.radians(fov) / 2)
    sx = W / 2 + cam[:, 0] * focal / np.maximum(z, 1e-3)
    sy = H / 2 - cam[:, 1] * focal / np.maximum(z, 1e-3)
    return np.stack([sx, sy], axis=1), z


def render(eye, target, explode=0.0, screen=None, bg=(5, 7, 11), fov=38.0):
    img = Image.new("RGB", (W, H), bg)
    draw = ImageDraw.Draw(img)

    # 灯光方向（世界坐标）：主光偏前上，青色轮廓光偏后侧
    key = normalize(np.array([-0.45, 0.85, -0.6]))
    rim = normalize(np.array([0.8, 0.3, 0.7]))

    tris = []
    for name in ("back_box", "partition", "front_bezel"):
        t = load_stl(os.path.join(CASE, name + ".stl")).copy()
        # 拆解：前面板往前(-Z)，隔板不动，后壳往后(+Z)
        off = {"back_box": 1, "partition": 0, "front_bezel": -1}[name] * explode
        t[:, :, 2] += off
        tris.append((name, t))

    all_tris = []
    for name, t in tris:
        n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
        norms = normalize(n)
        # 背面剔除：法线朝向相机才可见（相机在 -Z 方向为主）
        view_dir = normalize(np.array(eye) - t.mean(axis=1))
        facing = np.sum(norms * view_dir, axis=1)
        keep = facing > 0.02
        if not keep.any():
            continue
        tv = t[keep]
        nv = norms[keep]
        p2, z = project(tv.reshape(-1, 3), np.array(eye), np.array(target), fov)
        p2 = p2.reshape(-1, 3, 2)
        z = z.reshape(-1, 3)
        depth = z.mean(axis=1)
        # 着色：Lambert + 镜面高光 + 轮廓光
        lam = np.clip(nv @ key, 0, 1)
        spec = np.clip(nv @ rim, 0, 1) ** 8
        base = MAT[name]
        shade = 0.28 + 0.72 * lam[..., None]
        color = base[None, :] * shade
        color += np.array([0.10, 0.42, 0.40])[None, :] * spec[..., None] * 0.45
        color = np.clip(color, 0, 1)
        rgb = (color * 255).astype(np.uint8)
        for i in np.argsort(-depth):  # 远到近
            poly = [tuple(map(float, p)) for p in p2[i]]
            c = tuple(int(v) for v in rgb[i])
            draw.polygon(poly, fill=c)

    # 贴真实屏幕：开窗四角（世界坐标）投影后做透视贴图
    if screen is not None and explode == 0:
        # 纹理坐标顺序：左上 → 右上 → 右下 → 左下（PIL 原点在左上）
        # 世界 Y 越大越靠上，所以 Y1 对应纹理顶部
        # 相机从 -Z 看过来，世界 +X 落在屏幕左侧，所以纹理左右要对调才不镜像
        corners = np.array([
            [WIN_X1, WIN_Y1, 3.05],  # 左上（纹理）
            [WIN_X0, WIN_Y1, 3.05],  # 右上（纹理）
            [WIN_X0, WIN_Y0, 3.05],  # 右下（纹理）
            [WIN_X1, WIN_Y0, 3.05],  # 左下（纹理）
        ])
        p2, _ = project(corners, np.array(eye), np.array(target), fov)
        quad = [tuple(map(float, p)) for p in p2]
        tex = Image.open(os.path.join(OUT, screen)).convert("RGB")
        # 用单应性近似：缩放到包围盒后按四点变形
        xs = [p[0] for p in quad]
        ys = [p[1] for p in quad]
        bw, bh = int(max(xs) - min(xs)), int(max(ys) - min(ys))
        if bw > 8 and bh > 8 and min(xs) > -1000 and max(xs) < W + 1000:
            resized = tex.resize((bw, bh), Image.LANCZOS)
            # 四点透视变换 -> 先到矩形再贴回
            src = [(0, 0), (bw, 0), (bw, bh), (0, bh)]
            coeff = _homography(src, quad)
            try:
                warped = resized.transform((W, H), Image.Transform.PERSPECTIVE, coeff, Image.Resampling.BICUBIC)
                mask = Image.new("L", (W, H), 0)
                ImageDraw.Draw(mask).polygon(quad, fill=255)
                img.paste(warped, (0, 0), mask)
            except Exception:
                pass
    return img


def _homography(src, dst):
    """求 src->dst 的 8 系数（PIL 用逆变换，故传 dst->src）。"""
    A, B = [], []
    for (x, y), (u, v) in zip(dst, src):
        A.append([x, y, 1, 0, 0, 0, -u * x, -u * y]); B.append(u)
        A.append([0, 0, 0, x, y, 1, -v * x, -v * y]); B.append(v)
    a = np.linalg.solve(np.array(A), np.array(B))
    return tuple(a.tolist())


SHOTS = {
    "shell-hero": ((118, 78, -205), (CX, CY, CZ), 0, "screen-splash.png"),
    "shell-front": ((CX, CY, -235), (CX, CY, CZ), 0, "screen-splash.png"),
    "shell-explode": ((165, 118, -235), (CX, CY, 40), 42, None),
    "shell-screen-home": ((CX, CY, -205), (CX, CY, CZ), 0, "screen-home.png"),
    "shell-screen-stats": ((CX, CY, -205), (CX, CY, CZ), 0, "screen-stats.png"),
    "shell-screen-notice": ((CX, CY, -205), (CX, CY, CZ), 0, "screen-notice.png"),
    "shell-angle": ((135, 150, -190), (CX, 62, CZ), 0, "screen-splash.png"),
    "shell-rear": ((-165, 100, 210), (CX, CY, CZ), 0, None),
}

if __name__ == "__main__":
    for name, (eye, target, ex, screen) in SHOTS.items():
        print("rendering", name, flush=True)
        im = render(eye, target, ex, screen)
        p = os.path.join(OUT, name + ".png")
        im.save(p)
        print("  saved", p)

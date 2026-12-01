#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Генератор лёгких HDR-карт окружения (Image-Based Lighting) для <model-viewer>.

Создаёт три equirectangular-карты в формате Radiance RGBE (.hdr):
  studio.hdr   — контрастный студийный свет (key + fill + rim + светлый пол);
  daylight.hdr — яркий дневной свет из окна, нейтрально-прохладное небо;
  evening.hdr  — тёплая лампа ~3200K и приглушённый синеватый фон комнаты.

Формат: 256×128 пикселей (~130 КБ), пиксели без RLE-сжатия. Фон карты везде
ненулевой, а первые два байта каждой строки принудительно >= 4, поэтому они
никогда не выглядят как RLE-маркеры (1, x) или (2, 2) — RGBELoader из Three.js
читает файл как обычный несжатый поток пикселей.

Только стандартная библиотека: math, os.
"""

import math
import os

W, H = 256, 128  # размер equirectangular-карты

OUT_DIR = os.path.normpath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), os.pardir, "assets", "env"))


def clamp01(value):
    return 0.0 if value < 0.0 else (1.0 if value > 1.0 else value)


class Lobe(object):
    """Гауссово пятно света на сфере: центр (азимут, высота), радиус sigma."""

    def __init__(self, az_deg, elev_deg, sigma_deg, intensity, color):
        self.az = math.radians(az_deg)
        self.elev = math.radians(elev_deg)
        self.sigma = math.radians(sigma_deg)
        self.intensity = intensity
        self.color = color

    def add(self, rgb, cos_theta, sin_theta, phi):
        # Косинус угла между направлением на пиксель и направлением на свет.
        cos_gamma = (math.sin(self.elev) * cos_theta +
                     math.cos(self.elev) * sin_theta * math.cos(phi - self.az))
        cos_gamma = max(-1.0, min(1.0, cos_gamma))
        gamma = math.acos(cos_gamma)
        weight = math.exp(-(gamma * gamma) / (2.0 * self.sigma * self.sigma))
        weight *= self.intensity
        rgb[0] += weight * self.color[0]
        rgb[1] += weight * self.color[1]
        rgb[2] += weight * self.color[2]


# ---------- Базы сцен: постоянная составляющая света (купол, пол, фон) ----------

def base_studio(theta_deg):
    dome = clamp01((90.0 - theta_deg) / 90.0)   # 1 у зенита, 0 у горизонта
    floor = clamp01((theta_deg - 90.0) / 90.0)  # 0 у горизонта, 1 у надира
    return (
        0.06 + 0.16 * dome + 0.30 * floor,
        0.06 + 0.16 * dome + 0.29 * floor,
        0.07 + 0.17 * dome + 0.26 * floor,
    )


def base_daylight(theta_deg):
    sky = clamp01((90.0 - theta_deg) / 90.0)
    floor = clamp01((theta_deg - 90.0) / 90.0)
    return (
        0.05 + 0.35 * sky + 0.22 * floor,
        0.06 + 0.44 * sky + 0.21 * floor,
        0.08 + 0.60 * sky + 0.19 * floor,
    )


def base_evening(theta_deg):
    up = clamp01((90.0 - theta_deg) / 90.0)
    floor = clamp01((theta_deg - 90.0) / 90.0)
    # Приглушённый синеватый фон комнаты, минимум 0.03 — фон не нулевой.
    return (
        max(0.03, 0.11 * (0.35 + 0.65 * up) + 0.12 * floor),
        max(0.03, 0.12 * (0.35 + 0.65 * up) + 0.10 * floor),
        max(0.03, 0.17 * (0.35 + 0.65 * up) + 0.09 * floor),
    )


# ---------- Сцены: база + набор источников ----------

SCENES = [
    # Студия: софтбокс сверху-слева-спереди, холодный fill справа,
    # контровой rim сзади, светлый пол — глубокий объём и тени на складках.
    ("studio.hdr", base_studio, [
        Lobe(30, 45, 14, 6.0, (1.00, 0.97, 0.92)),
        Lobe(300, 25, 35, 1.2, (0.85, 0.92, 1.00)),
        Lobe(170, 55, 10, 3.5, (1.00, 1.00, 1.00)),
    ]),
    # День: нейтрально-прохладное небо, мощное «окно» сбоку, отсвет от пола.
    ("daylight.hdr", base_daylight, [
        Lobe(90, 25, 22, 7.0, (1.00, 0.98, 0.94)),
    ]),
    # Вечер: тёплый абажур ~3200K и мягкий отсвет по потолку.
    ("evening.hdr", base_evening, [
        Lobe(60, 55, 16, 5.0, (1.00, 0.72, 0.45)),
        Lobe(60, 75, 45, 0.55, (1.00, 0.75, 0.50)),
    ]),
]


def to_rgbe(rgb):
    """Каналы -> 4 байта Radiance RGBE (общая экспонента)."""
    r, g, b = rgb
    value = max(r, g, b)
    if value < 1e-32:
        return (0, 0, 0, 1)
    mantissa, exponent = math.frexp(value)  # value = m * 2^e, 0.5 <= m < 1
    exponent = max(1, min(254, exponent + 128))
    scale = mantissa * 256.0 / value
    return (
        min(255, max(0, int(r * scale + 0.5))),
        min(255, max(0, int(g * scale + 0.5))),
        min(255, max(0, int(b * scale + 0.5))),
        exponent,
    )


def render(name, base_fn, lights):
    rows = []
    for row in range(H):
        # Строка 0 — верх карты (зенит), строка H-1 — надир.
        theta = math.pi * (row + 0.5) / H
        cos_t, sin_t = math.cos(theta), math.sin(theta)
        theta_deg = math.degrees(theta)
        base = base_fn(theta_deg)
        line = bytearray()
        for col in range(W):
            phi = 2.0 * math.pi * (col + 0.5) / W
            rgb = [base[0], base[1], base[2]]
            for lobe in lights:
                lobe.add(rgb, cos_t, sin_t, phi)
            r, g, b, e = to_rgbe(rgb)
            if col == 0 and (r < 4 or g < 4):
                # Страховка: первые два байта строки никогда не (1, x) / (2, 2).
                r, g = max(r, 4), max(g, 4)
            line += bytes((r, g, b, e))
        rows.append(bytes(line))

    header = (
        b"#?RADIANCE\n"
        b"# Generated by scripts/generate_envs.py\n"
        b"FORMAT=32-bit_rle_rgbe\n"
        b"\n" + ("-Y %d +X %d\n" % (H, W)).encode("ascii")
    )
    path = os.path.join(OUT_DIR, name)
    with open(path, "wb") as handle:
        handle.write(header)
        for line in rows:
            handle.write(line)
    return path


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    for name, base_fn, lights in SCENES:
        path = render(name, base_fn, lights)
        size = os.path.getsize(path)
        with open(path, "rb") as handle:
            head = handle.read(64)
        ok_header = head.startswith(b"#?RADIANCE")
        ok_size = 130 * 1024 <= size <= 140 * 1024
        # Проверка без RLE-маркеров в начале каждой строки (байты 0 и 256k).
        with open(path, "rb") as handle:
            handle.seek(len(b"#?RADIANCE\n# Generated by scripts/generate_envs.py\n"
                            b"FORMAT=32-bit_rle_rgbe\n\n-Y 128 +X 256\n"))
            safe = True
            for _ in range(H):
                pixel = handle.read(4)
                if pixel[0] < 4 or pixel[1] < 4:
                    safe = False
                    break
                handle.seek(W * 4 - 4, 1)
        print("%s: %d bytes, header=%s, size_ok=%s, no_rle_markers=%s"
              % (name, size, ok_header, ok_size, safe))


if __name__ == "__main__":
    main()

"""Slow obstacle avoidance from the 6405C camera frame.

The lower part of the picture is split into left, center, and right.
A busy or much darker patch is treated as something in the way.
"""

from __future__ import annotations

from io import BytesIO


def decide(jpeg: bytes) -> tuple[float, float, str]:
    from PIL import Image

    image = Image.open(BytesIO(jpeg)).convert("L").resize((48, 32))
    pixels = list(image.getdata())
    width, height = image.size

    def sample(x0: int, x1: int, y0: int, y1: int) -> tuple[float, float]:
        values: list[int] = []
        edges: list[int] = []
        for y in range(y0, y1):
            row = pixels[y * width : (y + 1) * width]
            for x in range(x0, x1):
                values.append(row[x])
                if x + 1 < x1:
                    edges.append(abs(int(row[x + 1]) - int(row[x])))
        brightness = sum(values) / len(values)
        edge = sum(edges) / len(edges) if edges else 0.0
        return brightness, edge

    horizon = sample(8, 40, 0, 10)
    y0 = int(height * 0.58)
    left = sample(0, 16, y0, height)
    center = sample(16, 32, y0, height)
    right = sample(32, 48, y0, height)

    def blocked(region: tuple[float, float]) -> bool:
        brightness, edge = region
        return edge > 18 or brightness < horizon[0] - 32

    def cost(region: tuple[float, float]) -> float:
        brightness, edge = region
        return edge + max(0.0, horizon[0] - brightness)

    if blocked(center) and blocked(left) and blocked(right):
        return 0.0, -0.4, "Blocked ahead. Backing up."
    if blocked(center) or blocked(left) or blocked(right):
        if cost(left) < cost(right):
            return -0.75, 0.32, "Obstacle. Turning left."
        return 0.75, 0.32, "Obstacle. Turning right."
    return 0.0, 0.42, "Path looks clear. Driving slowly."

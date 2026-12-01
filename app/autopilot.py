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


SMART_PROMPT = """
Smart Mode holds one straight line while the car is rolling.

When it is on and the car moves forward or backward with the wheel near center:
- Do not let it wander sideways. A mechanical pull is a constant steering error.
  Learn the steer offset that cancels that pull, and keep the offset until Smart Mode is turned off.
- Read the ground in the camera. If the ground slides sideways, the car is leaving the line.
  Counter-steer at once, and fold that nudge into the remembered offset so the next moment starts straight.
- The same picture slide needs opposite wheel corrections forward and backward.
  Going ahead, a view that slides right means the nose went left, so steer right.
  Going back, that same slide means steer left.
- When the line is straight again, accept the new view as the line. Do not forget the offset.
  The offset is what cancels the mechanical fault.
- If the driver turns the wheel, stop learning and stop fighting the turn. Keep the offset.
  Resume the line when the wheel returns to center.
- If the picture is lost, or the car is stopped, hold the offset. Do not zero it.
  The next move starts already corrected.
- Keep every correction small and steady. Never add enough steer to spin the car.
"""


def heading_drift(jpeg: bytes, reference: list[int] | None) -> tuple[float, list[int], bool]:
    """How far the ground has slid from the straight-line view.

    Returns (shift, pixels, lost). shift is positive when the picture moved
    right, which means the nose yawed left while going forward. lost is true
    when this picture no longer matches the reference. The caller keeps its
    steering offset and learns the new view.
    """
    from PIL import Image

    image = Image.open(BytesIO(jpeg)).convert("L").resize((160, 90))
    pixels = list(image.getdata())
    width, height = image.size
    # Include the far floor and the objects on it. The near wood grain alone
    # looks the same after a small slide, so a pull never shows up.
    y0 = int(height * 0.18)
    y1 = int(height * 0.72)
    span = max(1, y1 - y0)
    current = []
    for x in range(width):
        total = 0
        for y in range(y0, y1):
            total += pixels[y * width + x]
        current.append(total // span)
    if reference is None or len(reference) != len(current):
        return 0.0, current, True
    limit = 16

    def sad(shift: int) -> float:
        total = 0
        count = 0
        for x in range(limit, width - limit):
            src = x + shift
            if 0 <= src < width:
                total += abs(int(current[x]) - int(reference[src]))
                count += 1
        return total / max(1, count)

    scores = [sad(shift) for shift in range(-limit, limit + 1)]
    best_index = min(range(len(scores)), key=lambda index: (scores[index], abs(index - limit)))
    best = best_index - limit
    best_score = scores[best_index]
    center_score = scores[limit]
    # Forward motion changes the floor, so a high score alone is not a lost picture.
    # Give up only when nothing lines up better than staying put.
    if best_score > 22 and abs(best) <= 1 and best_score > center_score * 0.85:
        return 0.0, current, True
    refined = float(best)
    if 0 < best_index < len(scores) - 1:
        left, mid, right = scores[best_index - 1], scores[best_index], scores[best_index + 1]
        denom = left - 2 * mid + right
        if abs(denom) > 1e-6:
            refined += max(-0.75, min(0.75, 0.5 * (left - right) / denom))
    # current[x] matches reference[x + best]. Content moved right when best is negative.
    return max(-1.0, min(1.0, -refined / 14.0)), current, False


def straight_hold(
    trim: float,
    heading: float,
    *,
    shift: float,
    lost: bool,
    rolling: bool,
    reversing: bool,
    driver_steer: float,
) -> dict:
    """One step of SMART_PROMPT.

    shift is how far this frame slid versus the previous one. Positive means
    the picture moved right, so the nose has yawed left. heading adds those
    slides up, and the wheels steer until the slides stop. trim is the constant
    offset that cancels a mechanical pull. A positive bias steers right.
    """
    turning = abs(driver_steer) >= 0.5
    if rolling and not turning and not lost:
        heading = max(-1.6, min(1.6, heading + shift))
        trim = max(-0.55, min(0.55, trim + heading * 0.05))
    # Nose-left needs right steer going forward, and left steer going back.
    command = trim + heading * 0.85
    if reversing:
        command = -command
    if not rolling:
        bias = 0.0
        note = "Smart Mode on. It holds a straight line as soon as you move."
    elif turning:
        bias = max(-0.55, min(0.55, trim if not reversing else -trim))
        note = "Smart Mode on. Your steer. The straight line returns when the wheel centers."
    else:
        bias = max(-0.75, min(0.75, command))
        if abs(heading) < 0.08 and reversing:
            note = "Smart Mode on. Straight line in reverse."
        elif abs(heading) < 0.08:
            note = "Smart Mode on. Straight line."
        elif bias > 0:
            note = "Smart Mode on. Steering right to stay straight."
        else:
            note = "Smart Mode on. Steering left to stay straight."
    return {
        "trim": trim,
        "heading": heading,
        "bias": bias,
        "centered": 0,
        "refresh": not lost,
        "note": note,
    }

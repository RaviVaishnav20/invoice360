"""Made-up photos of several receipts lying on a table (S-34.12), for tests and the end-to-end
seed (`make e2e`). Nothing in them comes from a real document."""

from collections.abc import Sequence

import cv2
import numpy as np

TABLE = (52, 66, 84)  # BGR: a dark wooden table
PAPER = (226, 232, 236)
INK = (40, 36, 32)


def _receipt(width: int, height: int, number: int) -> np.ndarray:
    """One receipt: a shop name, item lines and a total, in dark ink on off-white paper."""
    paper = np.full((height, width, 3), PAPER, dtype=np.uint8)
    font = cv2.FONT_HERSHEY_SIMPLEX
    scale = width / 520
    line = max(16, round(height / 26))
    cv2.putText(paper, f"SHOP {number}", (width // 10, line * 2), font, scale * 1.1, INK, 2)
    rows = range(line * 4, height - line * 3, line)
    for row, y in enumerate(rows):
        price = f"{(row * 17 + number * 5) % 90 + 3}.{row * 7 % 100:02d}"
        text = f"ITEM {row:02d}  x{row % 4 + 1}  {price}"
        cv2.putText(paper, text, (width // 12, y), font, scale * 0.8, INK, 1, cv2.LINE_AA)
    cv2.putText(
        paper, f"TOTAL AED {number * 41 + 9}.50", (width // 12, height - line), font, scale, INK, 2
    )
    return paper


def receipts_photo(
    count: int,
    *,
    size: tuple[int, int] = (1800, 1300),
    tilts: Sequence[float] = (),
    width_share: float = 0.62,
    seed: int = 0,
) -> bytes:
    """A JPEG photo of `count` receipts side by side on a table. `tilts` gives each receipt's
    rotation in degrees (0 when not given); `width_share` how much of its slot of the table each
    receipt fills across (1.0: they touch)."""
    width, height = size
    rng = np.random.default_rng(seed)
    table = np.full((height, width, 3), TABLE, dtype=np.int16)
    table += rng.integers(-12, 12, size=(height, width, 1), dtype=np.int16)  # wood grain, light
    photo = np.clip(table, 0, 255).astype(np.uint8)

    slot = width // count
    paper_w = round(slot * width_share)
    paper_h = round(height * 0.72)
    for n in range(count):
        paper = _receipt(paper_w, paper_h, n + 1)
        tilt = tilts[n] if n < len(tilts) else 0.0
        cx, cy = slot * n + slot / 2, height / 2
        matrix = cv2.getRotationMatrix2D((paper_w / 2, paper_h / 2), tilt, 1.0)
        matrix[0, 2] += cx - paper_w / 2
        matrix[1, 2] += cy - paper_h / 2
        warped = cv2.warpAffine(paper, matrix, (width, height), flags=cv2.INTER_LINEAR)
        mask = cv2.warpAffine(
            np.full((paper_h, paper_w), 255, dtype=np.uint8), matrix, (width, height)
        )
        photo[mask > 127] = warped[mask > 127]
    ok, encoded = cv2.imencode(".jpg", photo, [cv2.IMWRITE_JPEG_QUALITY, 92])
    if not ok:
        raise ValueError("could not encode the photo")
    return encoded.tobytes()

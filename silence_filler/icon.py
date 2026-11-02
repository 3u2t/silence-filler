from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

# Draw once at a high resolution, then downscale for the tray and window icon.
_BASE = 256


def make_icon(enabled: bool = True, playing: bool = False, size: int = 64) -> Image.Image:
    """Draw the tray/window icon: green circle, pause bars while filling silence."""
    img = Image.new("RGBA", (_BASE, _BASE), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    scale = _BASE / 64

    def px(value: float) -> int:
        return int(round(value * scale))

    bg = (29, 185, 84, 255) if enabled else (105, 105, 105, 255)
    draw.ellipse((px(2), px(2), px(62), px(62)), fill=bg)

    white = (255, 255, 255, 255)
    if enabled and playing:
        draw.rounded_rectangle(
            (px(22), px(20), px(29), px(44)), radius=px(2), fill=white
        )
        draw.rounded_rectangle(
            (px(35), px(20), px(42), px(44)), radius=px(2), fill=white
        )
    else:
        for x, height in ((20, 18), (29, 30), (38, 22)):
            draw.rounded_rectangle(
                (
                    px(x),
                    px(32 - height / 2),
                    px(x + 6),
                    px(32 + height / 2),
                ),
                radius=px(3),
                fill=white,
            )

    if size != _BASE:
        img = img.resize((size, size), Image.LANCZOS)
    return img


def save_icon(path: str | Path, enabled: bool = True) -> None:
    """Write a multi-size Windows .ico for shortcuts and the executable."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    make_icon(enabled, False, _BASE).save(
        path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )

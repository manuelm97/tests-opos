from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

STATIC_DIR = Path(r"C:\wamp64\www\oposiciones_c1_informatica\static")
STATIC_DIR.mkdir(parents=True, exist_ok=True)


def make_icon(size: int) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Rounded square gradient-like background (Andalucía emerald + deep navy accent)
    pad = max(2, size // 16)
    radius = size // 4
    draw.rounded_rectangle(
        [pad, pad, size - pad, size - pad],
        radius=radius,
        fill=(11, 27, 43, 255),
        outline=(16, 185, 129, 255),
        width=max(2, size // 24),
    )

    # Top emerald accent bar inside rounded box
    inner_pad = pad + max(4, size // 12)
    draw.rounded_rectangle(
        [inner_pad, inner_pad, size - inner_pad, size - inner_pad],
        radius=max(6, radius - pad),
        fill=(5, 150, 105, 255),
    )

    # Centered "C1" bold text
    font_size = int(size * 0.44)
    font = None
    for font_name in ["segoeuib.ttf", "arialbd.ttf", "arial.ttf"]:
        try:
            font = ImageFont.truetype(font_name, font_size)
            break
        except OSError:
            continue
    if font is None:
        font = ImageFont.load_default()

    text = "C1"
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    tx = (size - tw) / 2 - bbox[0]
    ty = (size - th) / 2 - bbox[1] - size * 0.02
    draw.text((tx, ty), text, fill=(255, 255, 255, 255), font=font)
    return img


icon_512 = make_icon(512)
icon_512.save(STATIC_DIR / "icon-512.png")
icon_192 = icon_512.resize((192, 192), Image.Resampling.LANCZOS)
icon_192.save(STATIC_DIR / "icon-192.png")
icon_512.save(
    STATIC_DIR / "icon.ico",
    format="ICO",
    sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
)
print("Icons generated: icon-512.png, icon-192.png, icon.ico")

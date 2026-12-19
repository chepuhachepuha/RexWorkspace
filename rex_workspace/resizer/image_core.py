import re
from pathlib import Path
from PIL import Image

from .print_formats import DOCUMENT_EXTENSIONS, fit_pixels, resize_document, resize_rgba

Image.MAX_IMAGE_PIXELS = None

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".webp"} | DOCUMENT_EXTENSIONS

def parse_filename(filename: str, known_placements: list, *, default_placement="Грудь") -> dict:
    match = re.search(r"\[([^\]]+)\]", filename)
    if not match:
        return {"base": filename, "size": None, "placement": None}
    raw = match.group(1).strip()
    parts = raw.split()
    size = raw
    placement = None

    placement_lower_map = {p.lower(): p for p in known_placements}

    if parts and parts[-1].lower() in placement_lower_map:
        placement = placement_lower_map[parts[-1].lower()]
        size = " ".join(parts[:-1]) if len(parts) > 1 else ""

    base = filename[:match.start()].strip()
    base = re.sub(r"^\d+\.\s*", "", base).strip()

    if not placement:
        placement = default_placement

    return {"base": base, "size": size, "placement": placement}

def resize_to_cm(input_path: str, target_w_cm: float | None, target_h_cm: float | None, output_path: str):
    if Path(input_path).suffix.lower() in DOCUMENT_EXTENSIONS:
        resize_document(input_path, output_path, target_w_cm, target_h_cm)
        return
    with Image.open(input_path) as original:
        img = original.convert("RGBA")
    new_w, new_h = fit_pixels(img.size, target_w_cm, target_h_cm)

    resized = resize_rgba(img, (new_w, new_h))

    out_ext = Path(output_path).suffix.lower()

    if out_ext in [".jpg", ".jpeg"]:
        background = Image.new("RGB", resized.size, (255, 255, 255))
        background.paste(resized, mask=resized.split()[3])
        background.save(output_path, dpi=(300, 300), quality=95)
    else:
        resized.save(output_path, dpi=(300, 300))

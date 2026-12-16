import re
from pathlib import Path
from PIL import Image

Image.MAX_IMAGE_PIXELS = None

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}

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
    img = Image.open(input_path).convert("RGBA")  # ✅ Работаем в RGBA до самого конца
    orig_w, orig_h = img.size
    w_valid = target_w_cm is not None and target_w_cm > 0
    h_valid = target_h_cm is not None and target_h_cm > 0

    if not w_valid and not h_valid:
        raise ValueError("Не указана ни ширина, ни высота")

    if w_valid and not h_valid:
        target_w_px = round((target_w_cm / 2.54) * 300)
        scale = target_w_px / orig_w
    elif h_valid and not w_valid:
        target_h_px = round((target_h_cm / 2.54) * 300)
        scale = target_h_px / orig_h
    else:
        target_w_px = round((target_w_cm / 2.54) * 300)
        target_h_px = round((target_h_cm / 2.54) * 300)
        scale = min(target_w_px / orig_w, target_h_px / orig_h)

    new_w = max(1, round(orig_w * scale))
    new_h = max(1, round(orig_h * scale))

    # ✅ Масштабируем в RGBA. Pillow корректно интерполирует альфа-канал
    resized = img.resize((new_w, new_h), Image.Resampling.LANCZOS)

    out_ext = Path(output_path).suffix.lower()

    # ✅ Если сохраняем в JPEG -> композитим на белый фон БЕЗ потери антиалиасинга
    if out_ext in [".jpg", ".jpeg"]:
        background = Image.new("RGB", resized.size, (255, 255, 255))
        # Корректное наложение с учётом полупрозрачных краёв
        background.paste(resized, mask=resized.split()[3])
        background.save(output_path, dpi=(300, 300), quality=95)
    else:
        resized.save(output_path, dpi=(300, 300))

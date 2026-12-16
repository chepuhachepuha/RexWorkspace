import json
from pathlib import Path
from .storage import DATA_DIR

PRINTS_DB_PATH = Path(get_app_data_dir()) / "prints_db.json"

def load_db() -> dict:
    if PRINTS_DB_PATH.exists():
        try:
            with open(PRINTS_DB_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}

def save_db(db: dict):
    with open(PRINTS_DB_PATH, "w", encoding="utf-8") as f:
        json.dump(db, f, indent=2, ensure_ascii=False)

def get_store_prints(store: str) -> dict:
    return load_db().get(store, {})

def add_print(store: str, name: str, img_type: str, placement: str):
    db = load_db()
    db.setdefault(store, {})[name] = {"type": img_type, "placement": placement, "sizes": {}}
    save_db(db)

def remove_print(store: str, name: str):
    db = load_db()
    if store in db and name in db[store]:
        del db[store][name]
        save_db(db)

def get_print_specs(store: str, name: str) -> dict | None:
    db = load_db()
    try:
        return db[store][name]
    except KeyError:
        return None

def save_print_specs(store: str, name: str, img_type: str, placement: str, sizes: dict):
    """Безопасно обновляет только указанный принт, сохраняя остальные"""
    db = load_db()
    store_data = db.setdefault(store, {})

    # Формируем чистую запись
    clean_sizes = {}
    for s, dims in sizes.items():
        if not s: continue
        w = dims[0] if isinstance(dims, (list, tuple)) and len(dims) > 0 else None
        h = dims[1] if isinstance(dims, (list, tuple)) and len(dims) > 1 else None
        # Сохраняем только float или None
        clean_sizes[s] = [float(w) if w is not None else None, float(h) if h is not None else None]

    store_data[name] = {
        "type": img_type,
        "placement": placement,
        "sizes": clean_sizes
    }
    save_db(db)

def update_print_from_history(store: str, print_name: str, size: str, w: float | None, h: float | None, img_type: str, placement: str):
    if not store or not print_name or not size: return

    db = load_db()
    store_data = db.setdefault(store, {})
    print_data = store_data.setdefault(print_name, {
        "type": img_type, "placement": placement, "sizes": {}
    })

    print_data["type"] = img_type
    print_data["placement"] = placement
    print_data["sizes"][size] = [w if isinstance(w, (int, float)) else None, h if isinstance(h, (int, float)) else None]

    save_db(db)

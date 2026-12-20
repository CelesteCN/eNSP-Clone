import json
import os
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("ENS_CLONE_DATA", str(ROOT / "data")))
DATA = DATA_DIR / "topology.json"
_lock = threading.Lock()


def empty():
    return {"devices": [], "links": []}


def load():
    with _lock:
        if not DATA.exists():
            return empty()
        try:
            return json.loads(DATA.read_text(encoding="utf-8"))
        except Exception:
            return empty()


def save(topology):
    with _lock:
        DATA.parent.mkdir(parents=True, exist_ok=True)
        DATA.write_text(json.dumps(topology, ensure_ascii=False, indent=2), encoding="utf-8")

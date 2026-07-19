import json
from pathlib import Path

from core.utils.path_manager import PathManager


class ScanCheckStateStore:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None else PathManager.runtime_data_dir() / "scan_check_state.json"

    def load(self):
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return {}
        return payload if isinstance(payload, dict) else {}

    def save(self, payload):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = self.path.with_suffix(self.path.suffix + ".tmp")
        temporary_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        temporary_path.replace(self.path)

    def clear(self):
        self.path.unlink(missing_ok=True)

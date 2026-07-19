import json
from datetime import datetime
from pathlib import Path

from core.utils.path_manager import PathManager


SAFETY_LOCK_SCHEMA_VERSION = 1


class ScanCheckStateStore:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None else PathManager.runtime_data_dir() / "scan_check_state.json"

    @property
    def safety_lock_path(self):
        return self.path.with_name(f"{self.path.stem}_safety_lock.json")

    def load(self):
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return {}
        return payload if isinstance(payload, dict) else {}

    def save(self, payload):
        self._atomic_save(self.path, payload)

    def clear(self):
        self.path.unlink(missing_ok=True)

    def load_safety_lock(self):
        try:
            self.safety_lock_path.stat()
        except FileNotFoundError:
            return {}
        payload = json.loads(self.safety_lock_path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("安全锁内容不是对象")
        if payload.get("schema_version") != SAFETY_LOCK_SCHEMA_VERSION:
            raise ValueError("安全锁版本不受支持")
        reason = payload.get("reason")
        created_at = payload.get("created_at")
        state_snapshot = payload.get("state_snapshot")
        snapshot_trusted = payload.get("snapshot_trusted")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("安全锁缺少失败原因")
        if not isinstance(created_at, str) or not created_at.strip():
            raise ValueError("安全锁缺少创建时间")
        if not isinstance(state_snapshot, dict):
            raise ValueError("安全锁缺少可恢复状态快照")
        if not isinstance(snapshot_trusted, bool):
            raise ValueError("安全锁缺少快照可信标记")
        return payload

    def save_safety_lock(self, reason, state_snapshot, snapshot_trusted=True):
        if not isinstance(state_snapshot, dict):
            raise TypeError("安全锁状态快照必须是对象")
        if not isinstance(snapshot_trusted, bool):
            raise TypeError("安全锁快照可信标记必须是布尔值")
        payload = {
            "schema_version": SAFETY_LOCK_SCHEMA_VERSION,
            "reason": str(reason).strip() or "本机验单状态未安全保存，禁止放行。",
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "state_snapshot": state_snapshot,
            "snapshot_trusted": snapshot_trusted,
        }
        self._atomic_save(self.safety_lock_path, payload)
        return payload

    def clear_safety_lock(self):
        self.safety_lock_path.unlink(missing_ok=True)

    def _atomic_save(self, path, payload):
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = path.with_suffix(path.suffix + ".tmp")
        try:
            temporary_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2, default=str),
                encoding="utf-8",
            )
            temporary_path.replace(path)
        except Exception:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

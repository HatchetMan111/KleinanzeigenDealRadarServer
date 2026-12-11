"""UI-editable settings (API keys etc.), stored locally only.

Priority: settings.json (written via Web-UI) > environment (.env/systemd).
The file lives under data/ which is gitignored, is written with 0600
permissions, and secrets are NEVER returned to the browser in full —
the API only exposes masked hints ("configured, ends in ••••1234").
"""
import json
import os
from pathlib import Path

SECRET_KEYS = ("openrouter_api_key", "telegram_bot_token")
ALL_KEYS = SECRET_KEYS + ("openrouter_model", "telegram_chat_id")
DEFAULTS = {"openrouter_model": "google/gemini-2.5-flash-lite"}


def default_path() -> Path:
    env = os.environ.get("DEALRADAR_SETTINGS")
    if env:
        return Path(env)
    base = Path(__file__).resolve().parent.parent
    return base / "data" / "settings.json"


class SettingsStore:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else default_path()

    def _read_file(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def get(self, key: str) -> str:
        """Effective value: UI file wins, then environment, then default."""
        file_val = str(self._read_file().get(key, "") or "").strip()
        if file_val:
            return file_val
        env_map = {
            "openrouter_api_key": "OPENROUTER_API_KEY",
            "openrouter_model": "OPENROUTER_MODEL",
            "telegram_bot_token": "TELEGRAM_BOT_TOKEN",
            "telegram_chat_id": "TELEGRAM_CHAT_ID",
        }
        return (os.environ.get(env_map[key], "") or DEFAULTS.get(key, "")).strip()

    def get_all(self) -> dict[str, str]:
        return {k: self.get(k) for k in ALL_KEYS}

    def update(self, values: dict, clear: list[str] | None = None) -> dict:
        """Update non-secret fields always; secrets only when non-empty
        (empty input in the UI means 'keep current'). `clear` removes keys."""
        data = self._read_file()
        for key in ALL_KEYS:
            if key not in values:
                continue
            val = str(values.get(key) or "").strip()
            if key in SECRET_KEYS and not val:
                continue
            if val:
                data[key] = val
            elif key not in SECRET_KEYS:
                data.pop(key, None)
        for key in (clear or []):
            if key in ALL_KEYS:
                data.pop(key, None)
        self._write_file(data)
        return data

    def _write_file(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(self.path)

    def public(self) -> dict:
        """Masked view for the UI — secrets never leave the server in full."""
        out = {}
        for key in ALL_KEYS:
            val = self.get(key)
            if key in SECRET_KEYS:
                out[key] = {"configured": bool(val),
                            "hint": ("••••" + val[-4:]) if len(val) >= 4 else ("" if not val else "••••")}
            else:
                out[key] = val
        out["source"] = "ui" if self._read_file() else "env/default"
        return out

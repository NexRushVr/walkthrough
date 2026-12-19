"""Persisted launch defaults and validated display options."""
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
import time

from ..replay import _local_appdata

ROTATIONS = (0, 90, 180, 270)
LAYOUTS = ("corner", "vertical")
MOTIONS = ("fast", "balanced", "smooth")
PORT_ERROR = "Check WALKTHROUGH_LIVE_PORT. Choose a page port from 1024 to 65535."


def folder():
    return _local_appdata() / "Walkthrough" / "live"


def port():
    value = int(os.environ.get("WALKTHROUGH_LIVE_PORT", "8786"))
    if not 1024 <= value <= 65535:
        raise ValueError()
    return value


def address():
    return f"http://127.0.0.1:{port()}/"


@dataclass(frozen=True)
class Settings:
    layout: str = "corner"
    rotate: int = 0
    turn: int = 0
    hide_unseen: bool = True
    motion: str = "balanced"

    def __post_init__(self):
        if (self.layout not in LAYOUTS or type(self.rotate) is not int or self.rotate not in ROTATIONS
                or type(self.turn) is not int or not 0 <= self.turn < 360 or type(self.hide_unseen) is not bool
                or self.motion not in MOTIONS):
            raise ValueError()

    def encode(self, *, legacy=False):
        values = asdict(self)
        if legacy:
            del values["motion"]
        return json.dumps(values).encode("ascii")

    @classmethod
    def decode(cls, data):
        values = json.loads(data)
        if not isinstance(values, dict):
            raise ValueError()
        # Only the beta 5 format may omit a field.
        values.setdefault("motion", cls.motion)
        if values.keys() != cls.__dataclass_fields__.keys():
            raise ValueError()
        return cls(**values)

    def save(self):
        root = folder()
        root.mkdir(parents=True, exist_ok=True)
        # Different windows may save defaults at the same time. Close the
        # unique sibling before replacing the file on Windows.
        temp = NamedTemporaryFile(dir=root, prefix="settings-", suffix=".tmp", delete=False)
        try:
            with temp:
                temp.write(self.encode())
            os.replace(temp.name, root / "settings.json")
        except OSError:
            Path(temp.name).unlink(missing_ok=True)
            raise

    @classmethod
    def load(cls, fallback=None):
        path = folder() / "settings.json"
        # Only read at launch. Retry a sharing error or incomplete read once
        # after one frame, even when the modification time has not changed.
        for attempt in range(2):
            try:
                return cls.decode(path.read_bytes())
            except FileNotFoundError:
                break
            except (OSError, ValueError, TypeError, RecursionError):
                if not attempt:
                    time.sleep(1/30)
        return fallback or cls()

    def arguments(self):
        options = ["--layout", self.layout, "--rotate", str(self.rotate), "--turn", str(self.turn),
                   "--knees", self.motion]
        if not self.hide_unseen:
            options.append("--show-all-stations")
        return options

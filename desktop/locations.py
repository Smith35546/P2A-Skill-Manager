"""Only user-managed paths. No paths, registries or approvals are taken from HTTP."""
from dataclasses import dataclass
import json
from pathlib import Path

HOME = Path.home()
LOCAL = HOME / "AppData/Local/P2A-Skill-Manager"
CONFIG = LOCAL / "paths.json"


@dataclass(frozen=True)
class Locations:
    store: Path
    ledger: Path
    approvals: Path
    backups: Path

    @classmethod
    def read(cls, path=CONFIG):
        if not path.exists():
            return cls(HOME/"Documents/P2A-data/manager", LOCAL/"governance",
                       LOCAL/"approved.json", LOCAL/"backups")
        obj = json.loads(path.read_text("utf-8-sig"))
        if not isinstance(obj,dict) or set(obj)!={"store","ledger","approvals","backups"}:
            raise ValueError("本地路径配置不完整。")
        locations = {}
        for key,value in obj.items():
            if not isinstance(value,str) or not value:
                raise ValueError("配置需要本机绝对路径。")
            p = Path(value)
            if (not p.is_absolute() or p.drive.startswith("\\\\") or ".." in p.parts
                    or p.resolve()!=p):
                raise ValueError("只允许本机绝对路径，不支持重定向。")
            locations[key] = p
        return cls(**locations)

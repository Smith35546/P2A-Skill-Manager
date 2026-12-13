"""Read individual text resources from a registered Skill manifest."""
import hashlib
from pathlib import Path, PurePosixPath
import re

from p2a.skill_document import (
    DOCUMENT_LIMIT, ManagerError, ROOT_RESOURCE, _decode, _read_file, local_folder, safe_component,
)


_TEXT_SUFFIXES = {".md", ".markdown", ".txt", ".rst", ".csv", ".tsv",
                  ".json", ".yaml", ".yml", ".toml"}
_SHA256 = re.compile(r"[a-f0-9]{64}")


def text_attachments(manifest):
    result = []
    for item in manifest or ():
        relative = item["path"]
        path = PurePosixPath(relative)
        if not path.parts or relative != path.as_posix() or path.is_absolute():
            continue
        if path.parts[0] in {"references", "assets"} and len(path.parts) > 1:
            if path.suffix.lower() not in _TEXT_SUFFIXES:
                continue
        elif not (len(path.parts) == 1 and ROOT_RESOURCE.fullmatch(relative)
                  and path.suffix.lower() in _TEXT_SUFFIXES | {""}):
            continue
        try:
            for part in path.parts:
                safe_component(part)
        except ManagerError:
            continue
        if 0 <= item["size"] <= DOCUMENT_LIMIT and _SHA256.fullmatch(item["sha256"]):
            result.append(dict(path=relative, size=item["size"], sha256=item["sha256"]))
    return result


def read_text_attachment(folder, entry):
    """Return text only when the exact registered bytes can still be read."""
    root = local_folder(folder)
    path = root.joinpath(*PurePosixPath(entry["path"]).parts)
    local_folder(path.parent)
    raw = _read_file(path, entry["size"], "附件与登记快照不符")
    local_folder(path.parent)
    if len(raw) != entry["size"] or hashlib.sha256(raw).hexdigest() != entry["sha256"]:
        raise ManagerError("附件与登记快照不符")
    return dict(entry, text=_decode(raw))

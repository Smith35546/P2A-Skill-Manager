"""Read an inert local Skill package and build its byte-level manifest."""
from __future__ import annotations

import ctypes
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import unicodedata


class ManagerError(ValueError):
    pass


DOCUMENT_LIMIT = 64 * 1024
RESOURCE_LIMIT = 16 * 1024 * 1024
PACKAGE_LIMIT = 64 * 1024 * 1024
ENTRY_LIMIT = 2048
DEPTH_LIMIT = 16
RESOURCE_DIRECTORIES = {"references", "scripts", "assets", "agents"}
ROOT_RESOURCE = re.compile(r"(?:LICENSE|NOTICE)(?:[.-][A-Za-z0-9]+)*$", re.IGNORECASE)
FIELD = re.compile(r'''("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[\w.-]+):[ \t]*(.*)$''')
BLOCK = re.compile(r"([|>])([+-]?)$")
DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?$")
METADATA_LEVEL_LIMIT = 3
METADATA_CONTAINERS = {"metadata", "retrieval", "validate", "chainTo"}
FLOW_ITEM = re.compile(r'''("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^\[\]{},'"#]+)''')
AMBIGUOUS = re.compile(
    r"(?:y|yes|n|no|on|off|true|false|null|~|[+-]?\.inf|\.nan|"
    r"[+-]?(?:0[xob][\da-f_]+|\d[\d_]*(?::[0-5]?\d)+|"
    r"(?:\d[\d_]*(?:\.[\d_]*)?|\.[\d_]+)(?:e[+-]?\d+)?)|"
    r"\d{4}-\d{1,2}-\d{1,2}(?:[ Tt].*)?)$", re.IGNORECASE)
RESERVED = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])$", re.IGNORECASE)


@dataclass(frozen=True)
class SourceDocument:
    folder: Path
    raw: bytes
    metadata: dict
    instructions: str
    digest: str
    manifest: list
    files: dict


def control_chars(text):
    return any(unicodedata.category(c) in ("Cc", "Cf", "Cs") and c not in "\n\t" for c in text)


def safe_component(name):
    if (not name or name in (".", "..") or name[-1] in " ." or control_chars(name)
            or any(c in '<>:"/\\|?*\n\t' for c in name)
            or RESERVED.fullmatch(name.partition(".")[0].rstrip())):
        raise ManagerError("文件或目录名称不受支持：" + repr(name))


def checked_path(path):
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ManagerError("不支持链接、联接或重解析点：" + str(path))
    return info


def local_folder(path):
    raw_path = os.fspath(path)
    candidate = Path(raw_path)
    if not raw_path.strip() or raw_path.startswith(("\\\\", "//")) or ".." in candidate.parts:
        raise ManagerError("请选择本机磁盘上的文件夹路径")
    folder = Path(os.path.abspath(raw_path))
    if os.name == "nt" and (not re.fullmatch(r"[a-zA-Z]:", folder.drive)
                            or ctypes.windll.kernel32.GetDriveTypeW(folder.anchor) not in (2, 3, 5, 6)):
        raise ManagerError("只支持本地驱动器")
    try:
        for entry in (*reversed(folder.parents), folder):
            if entry.name:
                safe_component(entry.name)
            if not stat.S_ISDIR(checked_path(entry).st_mode):
                raise ManagerError("路径必须指向本地文件夹")
    except OSError as exc:
        raise ManagerError("无法读取本地文件夹") from exc
    return folder


def _file_identity(info):
    changed = info.st_birthtime_ns if os.name == "nt" else info.st_ctime_ns
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, changed


def _read_file(path, limit, oversized):
    before = checked_path(path)
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise ManagerError("仅支持无硬链接的普通文件：" + str(path))
    if before.st_size > limit:
        raise ManagerError(oversized)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if (opened.st_nlink != 1 or not stat.S_ISREG(opened.st_mode)
                or _file_identity(opened) != _file_identity(before)):
            raise ManagerError("读取时文件已改变：" + str(path))
        raw = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
    if len(raw) > limit:
        raise ManagerError(oversized)
    current = checked_path(path)
    if (after.st_nlink != 1 or current.st_nlink != 1 or len(raw) != before.st_size
            or _file_identity(after) != _file_identity(before)
            or _file_identity(current) != _file_identity(before)):
        raise ManagerError("读取时文件已改变：" + str(path))
    return raw


def _decode(raw):
    try:
        text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeError as exc:
        raise ManagerError("SKILL.md 必须是 UTF-8 文本") from exc
    if control_chars(text):
        raise ManagerError("文档含不支持的控制字符")
    return text


def read_document(folder):
    try:
        folder = local_folder(local_folder(folder).resolve())
        raw = _read_file(folder / "SKILL.md", DOCUMENT_LIMIT, "SKILL.md 超过 64 KiB")
    except OSError as exc:
        raise ManagerError("文件夹不可读或缺少 SKILL.md") from exc
    return folder, _decode(raw)


def _without_comment(value):
    if value.startswith('"'):
        match = re.match(r'"(?:[^"\\]|\\.)*"', value)
    elif value.startswith("'"):
        match = re.match(r"'(?:[^']|'')*'", value)
    else:
        return re.split(r"(?:^|[ \t]+)#", value, maxsplit=1)[0].rstrip()
    if not match or not re.fullmatch(r"(?:[ \t]+#.*)?[ \t]*", value[match.end():]):
        raise ManagerError("无效的元数据引号")
    return match.group()


def _scalar(value, map_value):
    if value.startswith(('"', "'")):
        try:
            value = json.loads(value) if value[0] == '"' else value[1:-1].replace("''", "'")
        except ValueError as exc:
            raise ManagerError("无效的元数据引号") from exc
    elif (not value or value[0] in "[{&*!>|%@`]}" or re.search(r":(?:\s|$)", value)
          or re.match(r"^[-?:](?:\s|$)", value)):
        raise ManagerError("仅支持文本字段和一层文本映射。值含 YAML 特殊符号时请加引号")
    elif map_value and AMBIGUOUS.fullmatch(value):
        raise ManagerError("映射的值必须是字符串，请为布尔值、数字和日期等值加引号")
    if control_chars(value):
        raise ManagerError("元数据含不支持的控制字符")
    return value


def _block(lines, marker, parent_indent):
    indent = next((len(line) - len(line.lstrip(" ")) for line in lines if line.strip()), parent_indent + 1)
    if indent <= parent_indent or any(line.strip() and not line.startswith(" " * indent) for line in lines):
        raise ManagerError("元数据文本块的缩进不一致")
    block = [line[indent:] if line.strip() else "" for line in lines]
    value = "".join(line + "\n" for line in block) if marker[0] == "|" else _fold(block)
    if marker.endswith("-"):
        return value.rstrip("\n")
    if marker.endswith("+"):
        return value
    return value.rstrip("\n") + "\n" if value.strip("\n") else ""


def _fold(block):
    content = [(index, line) for index, line in enumerate(block) if line]
    if not content:
        return "\n" * len(block)
    previous_index, previous = content[0]
    folded = ["\n" * previous_index, previous]
    for index, line in content[1:]:
        distance = index - previous_index
        if previous.startswith((" ", "\t")) or line.startswith((" ", "\t")):
            separator = "\n" * distance
        else:
            separator = " " if distance == 1 else "\n" * (distance - 1)
        folded.extend((separator, line))
        previous_index, previous = index, line
    folded.append("\n" * (len(block) - previous_index))
    return "".join(folded)


def _indent(line):
    return len(line) - len(line.lstrip(" "))


def _metadata_scalar(value):
    """Accept only explicit JSON-type literals in addition to quoted or plain text."""
    if value in ("true", "false", "null"):
        return json.loads(value)
    if DECIMAL.fullmatch(value):
        if len(value) > 64:
            raise ManagerError("元数据数值过长")
        number = json.loads(value)
        if isinstance(number, float) and not math.isfinite(number):
            raise ManagerError("元数据数值必须有限")
        return number
    return _scalar(value, map_value=True)


def _flat_flow_sequence(value):
    if not value.endswith("]"):
        raise ManagerError("无效的元数据行内列表")
    content = value[1:-1].strip()
    result = []
    offset = 0
    while offset < len(content):
        while content[offset] in " \t":
            offset += 1
        match = FLOW_ITEM.match(content, offset)
        if not match:
            raise ManagerError("元数据行内列表仅支持标量")
        item = match.group(1).strip()
        # Vendor keyword lists use YAML 1.2 words such as "off" as text.
        result.append(item if item.casefold() in {"y", "yes", "n", "no", "on", "off"} else _metadata_scalar(item))
        offset = match.end()
        while offset < len(content) and content[offset] in " \t":
            offset += 1
        if offset < len(content):
            if content[offset] != "," or offset + 1 == len(content):
                raise ManagerError("元数据行内列表分隔符不正确")
            offset += 1
    return result


def _metadata_sequence(lines, indent, level):
    result = []
    start = 0
    while start < len(lines):
        line = lines[start]
        start += 1
        if not line.strip() or line.lstrip(" ").startswith("#"):
            continue
        entry = line[indent:].strip()
        if _indent(line) != indent or not (entry == "-" or entry.startswith("- ")):
            raise ManagerError("元数据列表缩进或元素格式不受支持")
        value = _without_comment(entry[1:].strip())
        if value:
            result.append(_flat_flow_sequence(value) if value.startswith("[") else _metadata_scalar(value))
            continue
        end = start
        while end < len(lines) and (not lines[end].strip() or _indent(lines[end]) > indent):
            end += 1
        first = next((child for child in lines[start:end]
                      if child.strip() and not child.lstrip(" ").startswith("#")), None)
        if first is None or level >= METADATA_LEVEL_LIMIT:
            raise ManagerError("无效的元数据列表子映射")
        result.append(_mapping(lines[start:end], _indent(first), metadata_level=level + 1))
        start = end
    return result


def _metadata_child(lines, level):
    first = next((line for line in lines if line.strip() and not line.lstrip(" ").startswith("#")), None)
    if first is None or level > METADATA_LEVEL_LIMIT:
        raise ManagerError("元数据值缺失或嵌套超过允许层数")
    indent = _indent(first)
    if first.strip() == "-" or first.lstrip(" ").startswith("- "):
        return _metadata_sequence(lines, indent, level)
    return _mapping(lines, indent, metadata_level=level)


def _mapping(lines, indent=0, *, metadata_level=0):
    result = {}
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        if not line.strip() or line.lstrip(" ").startswith("#"):
            continue
        match = FIELD.fullmatch(line[indent:]) if _indent(line) == indent else None
        if not match:
            raise ManagerError("元数据字段格式或缩进不受支持")
        key, value = match.groups()
        key = _scalar(key, map_value=bool(indent))
        if metadata_level and key == "<<":
            raise ManagerError("不支持元数据映射合并")
        if key in result:
            raise ManagerError("元数据字段重复：" + key)
        value = _without_comment((value or "").strip())
        structured = metadata_level > 0 or (not indent and key in METADATA_CONTAINERS)
        if value and not BLOCK.fullmatch(value):
            if structured and value == "[]":
                result[key] = []
            else:
                result[key] = _metadata_scalar(value) if metadata_level else _scalar(value, map_value=bool(indent))
            continue
        start = index
        while index < len(lines) and (not lines[index].strip() or _indent(lines[index]) > indent):
            index += 1
        children = lines[start:index]
        if value:
            result[key] = _block(children, value, indent)
        elif structured:
            result[key] = _metadata_child(children, metadata_level + 1)
        elif not indent:
            child = next((line for line in children if line.strip() and not line.lstrip(" ").startswith("#")), "")
            if not child:
                raise ManagerError("缺少元数据字段值：" + key)
            result[key] = _mapping(children, _indent(child))
        else:
            raise ManagerError("元数据映射仅支持一层字符串键值")
    return result


def parse_document(text):
    lines = text.split("\n")
    if lines[0] != "---" or "---" not in lines[1:]:
        raise ManagerError("缺少由 --- 包围的元数据区")
    end = lines.index("---", 1)
    meta = _mapping(lines[1:end])
    name = meta.get("name")
    if not isinstance(name, str) or not re.fullmatch(r"[\w-][\w .-]{0,79}", name) or name != name.strip():
        raise ManagerError("缺少或无效的 name（1–80 个字母、汉字、数字、空格、点、连字符或下划线）")
    description = meta.get("description")
    if not isinstance(description, str) or not description.strip():
        raise ManagerError("缺少有效的 description")
    for key in ("license", "compatibility", "allowed-tools"):
        if key in meta and not isinstance(meta[key], str):
            raise ManagerError("元数据字段必须是字符串：" + key)
    if "metadata" in meta and not isinstance(meta["metadata"], dict):
        raise ManagerError("metadata 必须是字符串键值映射")
    body = "\n".join(lines[end + 1:]).strip()
    if not body:
        raise ManagerError("缺少指令正文")
    return meta, body


def read_source(folder):
    try:
        folder = local_folder(local_folder(folder).resolve())
    except OSError as exc:
        raise ManagerError("无法读取本地 Skill 文件夹") from exc
    files = {}
    entries = 0
    total = 0

    def collect(directory, depth):
        nonlocal entries, total
        if depth > DEPTH_LIMIT:
            raise ManagerError("资源目录超过 16 层")
        before = checked_path(directory)
        if not stat.S_ISDIR(before.st_mode):
            raise ManagerError("资源目录已改变：" + str(directory))
        keys = set()
        for entry in directory.iterdir():
            if entry.name.startswith(".") or entry.name == "__pycache__":
                continue
            root_entry = (entry.name in RESOURCE_DIRECTORIES or entry.name == "SKILL.md"
                          or ROOT_RESOURCE.fullmatch(entry.name))
            if depth == 0 and not root_entry:
                continue
            entries += 1
            if entries > ENTRY_LIMIT:
                raise ManagerError("Skill 包中的目录和文件总数超过 2048")
            safe_component(entry.name)
            key = unicodedata.normalize("NFC", entry.name).casefold()
            if key in keys:
                raise ManagerError("Skill 包含同名资源：" + str(entry))
            keys.add(key)
            info = checked_path(entry)
            if stat.S_ISDIR(info.st_mode):
                if depth == 0 and entry.name not in RESOURCE_DIRECTORIES:
                    raise ManagerError("Skill 包文件必须是普通文件：" + str(entry))
                collect(entry, depth + 1)
                continue
            if depth == 0 and entry.name in RESOURCE_DIRECTORIES:
                raise ManagerError("Skill 包资源路径必须是目录：" + str(entry))
            relative = entry.relative_to(folder).as_posix()
            limit, error = ((DOCUMENT_LIMIT, "SKILL.md 超过 64 KiB") if relative == "SKILL.md"
                            else (RESOURCE_LIMIT, "资源超过 16 MiB：" + relative))
            if PACKAGE_LIMIT - total < limit:
                limit, error = PACKAGE_LIMIT - total, "Skill 包总大小超过 64 MiB"
            files[relative] = _read_file(entry, limit, error)
            total += len(files[relative])
        if _file_identity(checked_path(directory)) != _file_identity(before):
            raise ManagerError("读取时目录已改变：" + str(directory))

    try:
        collect(folder, 0)
        local_folder(folder)
    except OSError as exc:
        raise ManagerError("无法完整读取 Skill 包") from exc
    if "SKILL.md" not in files:
        raise ManagerError("文件夹缺少 SKILL.md")
    raw = files["SKILL.md"]
    text = _decode(raw)
    metadata, instructions = parse_document(text)
    manifest = [dict(path=path, size=len(content), sha256=hashlib.sha256(content).hexdigest())
                for path, content in sorted(files.items())]
    return SourceDocument(folder, raw, metadata, instructions,
                          hashlib.sha256(text.encode("utf-8")).hexdigest(), manifest, files)

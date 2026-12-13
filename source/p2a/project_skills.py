"""Copy reviewed Skill files into an explicitly selected project and track ownership."""

from contextlib import ExitStack, contextmanager
import ctypes
import errno
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import stat
import unicodedata
from urllib.parse import unquote
from uuid import uuid4

from p2a.registry_identity import resolve_skill, table_columns
from p2a.skill_document import (ManagerError, checked_path, local_folder, parse_document,
                                read_document, read_source, safe_component)


_LINK_DESTINATION = r"(?:<([^<>\r\n]*)>|((?:\\.|[^\s()<>\x00]|\([^()\r\n]*\))+))"
_INLINE_LINK = re.compile(r"\]\(\s*" + _LINK_DESTINATION)
_REFERENCE_LINK = re.compile(r"(?m)^ {0,3}\[(?!\^)[^\]\n]+\]:[ \t]*" + _LINK_DESTINATION)
_FILE_AUTOLINK = re.compile(r"<([fF][iI][lL][eE]:[^<>\n]*)>")
_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_UPDATE_REFUSALS = {
    "uninstalled": "项目尚未安装此 Skill",
    "consistent": "项目副本与登记快照一致",
    "externally_modified": "项目副本存在外部修改或额外内容",
    "files_missing": "项目副本缺少受管文件或目录",
    "unknown": "无法确认项目副本的归属",
}


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _directory_id(info):
    return [info.st_dev, info.st_ino, getattr(info, "st_birthtime_ns", None)]


def _file_id(info):
    return [*_directory_id(info), info.st_mtime_ns,
            None if os.name == "nt" else info.st_ctime_ns]


def _directory(path):
    info = checked_path(path)
    if not stat.S_ISDIR(info.st_mode):
        raise ManagerError(f"需要普通目录：{path}")
    return info


def _overlap(a, b):
    return a.is_relative_to(b) or b.is_relative_to(a)


def project_root(manager, project):
    root = local_folder(local_folder(project).resolve(strict=True))
    home = Path.home().resolve()
    global_roots = [home / ".agents", home / ".codex"]
    if os.environ.get("CODEX_HOME"):
        global_roots.append(Path(os.environ["CODEX_HOME"]).expanduser().resolve())
    if (home.is_relative_to(root) or root == Path(root.anchor)
            or root.is_relative_to(manager.home)
            or any(_overlap(root, location) for location in global_roots)
            or any(part.casefold() in {".agents", ".codex"} for part in root.parts[1:])):
        raise ManagerError("请选择独立的项目目录，不能使用系统根目录、用户主目录或全局 Skill 目录")
    return root


def _project_key(root):
    return os.path.normcase(str(root))


def _owners(manager):
    manager.db.execute("""CREATE TABLE IF NOT EXISTS project_installations(
        name TEXT NOT NULL, project_key TEXT NOT NULL, project TEXT NOT NULL, ownership TEXT NOT NULL,
        skill_id TEXT NOT NULL,
        PRIMARY KEY(name, project_key), UNIQUE(skill_id, project_key))""")


def _owner_table_exists(manager):
    return manager.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                              "AND name='project_installations'").fetchone() is not None


def _owner_row(manager, skill_id, root):
    if "skill_id" not in table_columns(manager.db, "project_installations"):
        return None
    return manager.db.execute(
        "SELECT project,ownership FROM project_installations WHERE skill_id=? AND project_key=?",
        (skill_id, _project_key(root))).fetchone()


def _check_unclaimed(manager, name, root):
    if _owner_table_exists(manager) and manager.db.execute(
            "SELECT 1 FROM project_installations WHERE name=? AND project_key=?",
            (name, _project_key(root))).fetchone():
        raise ManagerError("这个项目已有同名 Skill 的安装记录，请先卸载")


def installations(manager, name=None):
    skill_id = resolve_skill(manager.db, name)["skill_id"] if name is not None else None
    columns = table_columns(manager.db, "project_installations")
    if not columns:
        return []
    id_column = "skill_id" if "skill_id" in columns else "NULL"
    rows = manager.db.execute(f"SELECT {id_column} AS skill_id,name,project,ownership "
                              "FROM project_installations ORDER BY name,project")
    result = []
    for row in rows:
        if name is None or row["skill_id"] == skill_id:
            owned = json.loads(row["ownership"])
            result.append(dict(skill_id=row["skill_id"], name=row["name"], project=row["project"],
                               destination=str(Path(row["project"]) / ".agents" / "skills" / row["name"]),
                               files=owned["manifest"], review_sha256=owned["review_sha256"],
                               installation_id=owned["installation_id"]))
    return result


def _child_exists(parent, name):
    path = parent / name
    key = unicodedata.normalize("NFC", name).casefold()
    for child in parent.iterdir():
        if unicodedata.normalize("NFC", child.name).casefold() == key and child.name != name:
            raise ManagerError(f"目的路径与已有名称发生大小写冲突：{child}")
    try:
        checked_path(path)
    except FileNotFoundError:
        return False
    return True


def _layout(root, name):
    parent = root
    for part in (".agents", "skills"):
        if not _child_exists(parent, part):
            return root / ".agents" / "skills" / name
        parent = parent / part
        _directory(parent)
    destination = parent / name
    if _child_exists(parent, name):
        raise ManagerError(f"目的路径已存在：{destination}")
    key = unicodedata.normalize("NFC", name).casefold()
    for candidate in parent.iterdir():
        try:
            _, text = read_document(candidate)
            metadata, _ = parse_document(text)
        except (ManagerError, OSError):
            continue
        if unicodedata.normalize("NFC", metadata["name"]).casefold() == key:
            raise ManagerError(f"项目中已有同名 Skill：{candidate}")
    return destination


def _check_overlap(manager, destination):
    if _overlap(destination, manager.home):
        raise ManagerError("目的路径与管理器数据重叠")
    for item in manager.skills():
        folder = Path(item["folder"])
        try:
            canonical = local_folder(folder).resolve(strict=True)
        except (ManagerError, OSError):
            canonical = folder
        if _overlap(destination, folder) or _overlap(destination, canonical):
            raise ManagerError("目的路径与已登记的来源重叠")


def _check_local_link(target, document, paths):
    value = unquote(re.split(r"[?#]", target, maxsplit=1)[0]).replace("\\", "/")
    if (value.startswith(("/", "~/")) or value.casefold().startswith("file:")
            or re.match(r"^[a-zA-Z]:", value)):
        raise ManagerError(f"不支持包外或绝对文件引用：{document} → {target!r}")
    if not value or _SCHEME.match(value):
        return
    parts = list(PurePosixPath(document).parts[:-1])
    for part in PurePosixPath(value).parts:
        if part == "..":
            if not parts:
                raise ManagerError(f"文件引用越出 Skill 包：{document} → {target!r}")
            parts.pop()
        else:
            safe_component(part)
            parts.append(part)
    resolved = PurePosixPath(*parts).as_posix()
    if resolved not in paths:
        raise ManagerError(f"本地引用未包含在安装清单：{document} → {target!r}")


def _check_markdown_links(source):
    # Conservatively scan the three supported link forms in the original Markdown text.
    paths = {item.as_posix() for name in source.files for item in (PurePosixPath(name), *PurePosixPath(name).parents)}
    for name, raw in source.files.items():
        path = PurePosixPath(name)
        if name != "SKILL.md" and (path.parts[0] != "references" or path.suffix.lower() not in {".md", ".markdown"}):
            continue
        try:
            content = raw.decode("utf-8-sig")
        except UnicodeError as exc:
            raise ManagerError(f"无法检查 Markdown 文件引用，请使用 UTF-8：{name}") from exc
        for pattern in (_INLINE_LINK, _REFERENCE_LINK, _FILE_AUTOLINK):
            for match in pattern.finditer(content):
                _check_local_link(next(group for group in match.groups() if group is not None), name, paths)


def _require_installable(skill):
    if not skill["enabled"]:
        raise ManagerError("Skill 已禁用")
    if len(skill["name"]) > 64 or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", skill["name"]):
        raise ManagerError("Codex 项目安装要求 name 为 1–64 个小写英文字母、数字或连字符，"
                           "连字符不能位于首尾或连续出现。示例：stock-note。P2A 登记仍保留。")
    safe_component(skill["name"])


def _reviewed_source(skill):
    if not skill.get("manifest"):
        raise ManagerError("请先刷新此 Skill 并检查文件清单")
    source = read_source(skill["folder"])
    if (source.digest != skill["digest"] or source.manifest != skill["manifest"]
            or source.folder != Path(skill["folder"])):
        raise ManagerError("Skill 来源已变更，请先刷新并重新预览")
    _check_markdown_links(source)
    return source


def _review(manager, name, project):
    skill = manager.detail(name)
    _require_installable(skill)
    root = project_root(manager, project)
    destination = _layout(root, skill["name"])
    _check_unclaimed(manager, skill["name"], root)
    _check_overlap(manager, destination)
    source = _reviewed_source(skill)
    plan = dict(skill_id=skill["skill_id"], name=skill["name"], project=str(root), destination=str(destination),
                source=str(source.folder), files=source.manifest)
    identity = _directory_id(_directory(root))
    plan["review_sha256"] = hashlib.sha256(_json([plan, identity]).encode("utf-8")).hexdigest()
    return root, identity, destination, source, plan


def install_plan(manager, name, project):
    """Read the exact approved file inventory without creating project paths."""
    try:
        return _review(manager, name, project)[-1]
    except OSError as exc:
        raise ManagerError(f"无法检查项目安装路径：{exc}") from exc


if os.name == "nt":
    from ctypes import wintypes
    import msvcrt

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _create_file = _kernel.CreateFileW
    _create_file.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                             wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    _create_file.restype = wintypes.HANDLE
    _file_attributes = _kernel.GetFileInformationByHandleEx
    _file_attributes.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    _file_attributes.restype = wintypes.BOOL
    _set_file_info = _kernel.SetFileInformationByHandle
    _set_file_info.argtypes = _file_attributes.argtypes
    _set_file_info.restype = wintypes.BOOL
    _close = _kernel.CloseHandle
    _close.argtypes = (wintypes.HANDLE,)
    _close.restype = wintypes.BOOL

    class _RenameInfo(ctypes.Structure):
        _fields_ = [("replace", wintypes.DWORD), ("root", wintypes.HANDLE),
                    ("size", wintypes.DWORD), ("name", wintypes.WCHAR * 1)]


def _open_windows(path, access, share, directory):
    # Use OPEN_REPARSE_POINT so that even the final pathname component is opened directly.
    handle = _create_file("\\\\?\\" + str(path), access, share, None, 3, 0x02200000, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        info = (wintypes.DWORD * 2)()  # FILE_ATTRIBUTE_TAG_INFO
        if not _file_attributes(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        if info[0] & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ManagerError(f"不支持链接、联接或重解析点：{path}")
        if bool(info[0] & stat.FILE_ATTRIBUTE_DIRECTORY) != directory:
            raise ManagerError(f"路径类型已变化：{path}")
        return handle
    except BaseException:
        _close(handle)
        raise


@contextmanager
def _pinned_directory(path):
    if os.name != "nt" or path == Path(path.anchor):
        yield _directory(path)
        return
    # Share reads and writes but prevent renaming and deletion until the operation ends.
    handle = _open_windows(path, 0x80, 3, directory=True)
    try:
        yield _directory(path)
    finally:
        _close(handle)


def _pin_path(stack, path):
    for parent in reversed(path.parents):
        stack.enter_context(_pinned_directory(parent))
    return stack.enter_context(_pinned_directory(path))


def _write_new(path, content, relative, ownership):
    created = None
    try:
        with path.open("xb") as stream:
            created = _directory_id(os.fstat(stream.fileno()))
            stream.write(content)
    finally:
        if created is not None:
            info = checked_path(path)
            if _directory_id(info) != created or info.st_nlink != 1:
                raise ManagerError(f"写入时目的文件已变化：{path}")
            ownership["files"][relative] = [*_file_id(info), info.st_size, None]
    ownership["files"][relative][-1] = hashlib.sha256(content).hexdigest()


def _copy_tree(stack, destination, source, ownership):
    destination.mkdir()
    ownership["directories"]["."] = _directory_id(stack.enter_context(_pinned_directory(destination)))
    # Publish the document last, after all of its supporting files are in place.
    for relative in sorted(source.files, key=lambda path: (path == "SKILL.md", path)):
        path = PurePosixPath(relative)
        for component in path.parts:
            safe_component(component)
        for subdir in reversed(path.parents):
            subdir_name = subdir.as_posix()
            if subdir_name not in ownership["directories"]:
                folder = destination / subdir
                folder.mkdir()
                ownership["directories"][subdir_name] = _directory_id(
                    stack.enter_context(_pinned_directory(folder)))
        _write_new(destination / path, source.files[relative], relative, ownership)


def _copy(root, identity, destination, source, ownership):
    with ExitStack() as stack:
        if _directory_id(_pin_path(stack, root)) != identity:
            raise ManagerError("项目目录已变化，请重新预览")
        ownership["parents"] = [identity]
        parent = root
        for part in (".agents", "skills"):
            exists = _child_exists(parent, part)
            parent = parent / part
            if not exists:
                parent.mkdir()
            ownership["parents"].append(_directory_id(stack.enter_context(_pinned_directory(parent))))
        _layout(root, destination.name)
        _copy_tree(stack, destination, source, ownership)


def _checked_owned_directories(stack, destination, path, ownership):
    _pin_path(stack, destination.parent)
    if [_directory_id(_directory(parent)) for parent in reversed(destination.parents[:3])] != ownership["parents"]:
        raise ManagerError("安装路径的上级目录已变化")
    for parent in reversed(path.parents):
        if parent.is_relative_to(destination):
            relative = parent.relative_to(destination).as_posix()
            info = stack.enter_context(_pinned_directory(parent))
            if _directory_id(info) != ownership["directories"].get(relative):
                raise ManagerError(f"目录归属已变化：{parent}")


def _mark_delete(handle):
    disposition = ctypes.c_ubyte(1)
    if not _set_file_info(handle, 4, ctypes.byref(disposition), ctypes.sizeof(disposition)):
        raise ctypes.WinError(ctypes.get_last_error())


def _matches_file(stream, expected):
    info = os.fstat(stream.fileno())
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or _file_id(info) != expected[:-2] or info.st_size != expected[-2]):
        return False
    return expected[-1] is None or hashlib.file_digest(stream, "sha256").hexdigest() == expected[-1]


@contextmanager
def _open_owned_file(path, *, deleting=False):
    if os.name == "nt":
        # Sharing reads only blocks competing writes and renames while checking the file.
        handle = _open_windows(path, 0x80010000 if deleting else 0x80000000, 1, directory=False)
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_BINARY | os.O_RDONLY)
        except BaseException:
            _close(handle)
            raise
        with os.fdopen(fd, "rb") as stream:
            yield stream, handle
    else:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            yield stream, None


def _remove_file(path, expected):
    if not stat.S_ISREG(checked_path(path).st_mode):
        return False
    with _open_owned_file(path, deleting=True) as (stream, handle):
        if not _matches_file(stream, expected) or _file_id(checked_path(path)) != expected[:-2]:
            return False
        if handle is not None:
            _mark_delete(handle)
        else:
            path.unlink()
    return True


def _remove_directory(path, expected):
    if os.name == "nt":
        handle = _open_windows(path, 0x10080, 3, directory=True)
        try:
            if _directory_id(_directory(path)) != expected:
                return False
            _mark_delete(handle)  # The filesystem rejects nonempty directories.
        finally:
            _close(handle)
    else:
        if _directory_id(_directory(path)) != expected:
            return False
        path.rmdir()
    return True


def _remove_owned(destination, ownership):
    result = dict(removed=[], preserved=[], missing=[], blocked=[])
    items = [(name, info, True) for name, info in ownership["files"].items()]
    items.extend((name, info, False) for name, info in sorted(ownership["directories"].items(),
                                                            key=lambda item: -len(PurePosixPath(item[0]).parts)))
    for relative, expected, is_file in items:
        outcome = "preserved"
        try:
            component_path = PurePosixPath(relative)
            for component in component_path.parts:
                safe_component(component)
            if not component_path.parts and (relative != "." or is_file):
                raise ManagerError("无效的安装归属路径")
            path = destination / component_path
            with ExitStack() as stack:
                _checked_owned_directories(stack, destination, path, ownership)
                remove = _remove_file if is_file else _remove_directory
                if remove(path, expected):
                    outcome = "removed"
        except FileNotFoundError:
            outcome = "missing"
        except ManagerError:
            pass
        except OSError as exc:
            if exc.errno != errno.ENOTEMPTY and getattr(exc, "winerror", None) != 145:
                outcome = "blocked"
        result[outcome].append(relative)
    return result


def _ownership_tree(ownership):
    files = ownership["files"]
    directories = ownership["directories"]
    manifest = ownership["manifest"]
    paths = {item["path"]: [item["size"], item["sha256"]] for item in manifest}
    parents = {"."}
    for relative, expected in paths.items():
        path = PurePosixPath(relative)
        if not path.parts or path.as_posix() != relative:
            raise ManagerError("安装记录含有无效路径")
        for component in path.parts:
            safe_component(component)
        parents.update(parent.as_posix() for parent in path.parents)
        record = files[relative]
        if len(record) != 7 or record[-2:] != expected or not expected[1]:
            raise ManagerError("安装记录缺少完整的文件归属")
    if ("SKILL.md" not in paths or len(paths) != len(manifest) or paths.keys() != files.keys()
            or parents != directories.keys() or parents.intersection(paths)
            or len(ownership["parents"]) != 3 or not ownership["installation_id"]
            or not ownership["review_sha256"]):
        raise ManagerError("安装记录缺少完整的路径归属")
    children = {parent: set() for parent in parents}
    for relative in (parents - {"."}).union(paths):
        path = PurePosixPath(relative)
        children[path.parent.as_posix()].add(path.name)
    return children


def _pin_owned_parents(stack, destination, expected):
    for index, parent in enumerate(reversed(destination.parents[:3])):
        if index == 0:
            info = _pin_path(stack, parent)
        elif _child_exists(parent.parent, parent.name):
            info = stack.enter_context(_pinned_directory(parent))
        else:
            raise FileNotFoundError(parent)
        if _directory_id(info) != expected[index]:
            raise ManagerError(f"安装路径的上级目录已变化：{parent}")


def _scan_owned(destination, ownership):
    children = _ownership_tree(ownership)
    result = dict(missing=[], modified=[], extra=[])

    def scan(path, relative):
        try:
            if relative in children:
                with _pinned_directory(path) as info:
                    if _directory_id(info) != ownership["directories"][relative]:
                        result["modified"].append(relative)
                        return
                    actual = {entry.name for entry in path.iterdir()}
                    result["extra"].extend(
                        (PurePosixPath(relative) / name).as_posix() for name in actual - children[relative])
                    for name in sorted(children[relative] & actual):
                        scan(path / name, (PurePosixPath(relative) / name).as_posix())
                    for name in children[relative] - actual:
                        mark_missing((PurePosixPath(relative) / name).as_posix())
            else:
                expected = ownership["files"][relative]
                if not stat.S_ISREG(checked_path(path).st_mode):
                    result["modified"].append(relative)
                    return
                with _open_owned_file(path) as (stream, _):
                    if (not _matches_file(stream, expected)
                            or _file_id(checked_path(path)) != expected[:-2]):
                        result["modified"].append(relative)
        except FileNotFoundError:
            mark_missing(relative)
        except ManagerError:
            result["modified"].append(relative)

    def mark_missing(relative):
        result["missing"].append(relative)
        for name in children.get(relative, ()):
            mark_missing((PurePosixPath(relative) / name).as_posix())

    with ExitStack() as stack:
        try:
            _pin_owned_parents(stack, destination, ownership["parents"])
        except FileNotFoundError:
            mark_missing(".")
        else:
            if _child_exists(destination.parent, destination.name):
                scan(destination, ".")
            else:
                mark_missing(".")
    return {key: sorted(set(paths)) for key, paths in result.items()}


def _project_installation(manager, skill, project):
    name = skill["name"]
    skill_id = skill["skill_id"]
    root = Path(os.path.abspath(project))
    result = dict(skill_id=skill_id, name=name, project=str(root),
                  destination=str(root / ".agents" / "skills" / name),
                  enabled=skill["enabled"], status="unknown", files=[], missing=[], modified=[], extra=[],
                  reason="")
    ownership = None
    try:
        safe_component(name)
        try:
            root = project_root(manager, project)
        except ManagerError as exc:
            if not isinstance(exc.__cause__, FileNotFoundError):
                raise
            row = _owner_row(manager, skill_id, root)
            if row:
                ownership = json.loads(row["ownership"])
                _ownership_tree(ownership)
                result.update(status="files_missing", files=ownership["manifest"],
                              missing=sorted([*ownership["files"], *ownership["directories"]]))
            else:
                result["reason"] = str(exc)
            return result, ownership
        destination = root / ".agents" / "skills" / name
        result.update(project=str(root), destination=str(destination))
        _check_overlap(manager, destination)
        row = _owner_row(manager, skill_id, root)
        if row is None:
            _layout(root, name)
            _check_unclaimed(manager, name, root)
            result["status"] = "uninstalled"
            return result, None
        ownership = json.loads(row["ownership"])
        if _project_key(Path(row["project"])) != _project_key(root):
            raise ManagerError("安装记录的项目路径不一致")
        _ownership_tree(ownership)
        result["files"] = ownership["manifest"]
        try:
            result.update(_scan_owned(destination, ownership))
        except ManagerError as exc:
            result.update(status="externally_modified", reason=str(exc))
        else:
            if result["modified"] or result["extra"]:
                result["status"] = "externally_modified"
            elif result["missing"]:
                result["status"] = "files_missing"
            elif skill["manifest"] is None:
                result["reason"] = "登记快照缺少文件清单"
            else:
                result["status"] = ("consistent" if result["files"] == skill["manifest"]
                                    else "update_available")
    except (ValueError, OSError, sqlite3.Error, KeyError, TypeError) as exc:
        result["reason"] = str(exc)
    return result, ownership


def installation_status(manager, name, project):
    """Compare one project's actual files with their recorded ownership and the reviewed source."""
    return _project_installation(manager, manager.detail(name), project)[0]


def _review_update(manager, name, project):
    skill = manager.detail(name)
    _require_installable(skill)
    state, ownership = _project_installation(manager, skill, project)
    if state["status"] != "update_available":
        raise ManagerError("项目安装状态不允许更新：" + (state["reason"] or _UPDATE_REFUSALS[state["status"]]))
    source = _reviewed_source(skill)
    previous = {item["path"]: item for item in ownership["manifest"]}
    latest = {item["path"]: item for item in source.manifest}
    plan = dict(skill_id=skill["skill_id"], name=skill["name"],
                project=state["project"], destination=state["destination"],
                source=str(source.folder), files=source.manifest,
                added=sorted(latest.keys() - previous.keys()),
                changed=sorted(path for path in latest.keys() & previous.keys()
                               if latest[path] != previous[path]),
                removed=sorted(previous.keys() - latest.keys()))
    content = [plan, ownership, _directory_id(_directory(source.folder))]
    plan["review_sha256"] = hashlib.sha256(_json(content).encode("utf-8")).hexdigest()
    return Path(state["destination"]), source, ownership, plan


def update_plan(manager, name, project):
    """Return a project-specific file change list without modifying either copy."""
    try:
        return _review_update(manager, name, project)[-1]
    except (OSError, sqlite3.Error) as exc:
        raise ManagerError(f"无法预览项目更新：{exc}") from exc


def install(manager, name, project, *, confirmed=False, review_sha256=None):
    if confirmed is not True or not review_sha256:
        raise ManagerError("安装需要预览文件清单并明确确认")
    ownership = {"files": {}, "directories": {}}
    destination = None
    try:
        with manager.db:
            manager.db.execute("BEGIN IMMEDIATE")
            root, identity, destination, source, plan = _review(manager, name, project)
            if plan["review_sha256"] != review_sha256:
                raise ManagerError("安装预览已变化，请重新预览并确认")
            _owners(manager)
            _copy(root, identity, destination, source, ownership)
            ownership.update(manifest=plan["files"], review_sha256=review_sha256, installation_id=uuid4().hex)
            manager.db.execute("INSERT INTO project_installations(name,project_key,project,ownership,skill_id) "
                               "VALUES (?,?,?,?,?)",
                               (plan["name"], _project_key(root), str(root), _json(ownership), plan["skill_id"]))
    except BaseException as exc:
        if destination is not None and ownership["directories"]:
            cleanup = _remove_owned(destination, ownership)
            if cleanup["preserved"] or cleanup["blocked"]:
                raise ManagerError(f"安装失败，保留了未能安全清理的内容：{destination} "
                                   f"({', '.join(cleanup['preserved'] + cleanup['blocked'])})") from exc
        if isinstance(exc, (OSError, sqlite3.Error)):
            raise ManagerError(f"安装失败：{exc}") from exc
        raise
    return plan


def _move_owned_directory(source, destination, identity):
    # Use the verified directory handle, with replacement disabled in FileRenameInfo.
    if _child_exists(destination.parent, destination.name):
        raise ManagerError(f"目的路径已存在：{destination}")
    handle = _open_windows(source, 0x10080, 3, directory=True)
    try:
        if _directory_id(_directory(source)) != identity:
            raise ManagerError(f"目录归属已变化：{source}")
        name = ("\\\\?\\" + str(destination)).encode("utf-16-le")
        data = ctypes.create_string_buffer(_RenameInfo.name.offset + len(name) + 2)
        info = _RenameInfo.from_buffer(data)
        info.size = len(name)
        ctypes.memmove(ctypes.addressof(data) + _RenameInfo.name.offset, name, len(name))
        if not _set_file_info(handle, 3, data, len(data)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        _close(handle)


def _require_intact(destination, ownership):
    result = _scan_owned(destination, ownership)
    if any(result.values()):
        raise ManagerError(f"项目副本已变化，请重新检查：{destination}")


def _publish_update(manager, destination, source, ownership, plan):
    with ExitStack() as stack, ExitStack() as work_pin:
        project_parents = ownership["parents"]
        _pin_owned_parents(stack, destination, project_parents)
        work = destination.parents[1] / f".p2a-update-{uuid4().hex}"
        work.mkdir()
        work_id = _directory_id(work_pin.enter_context(_pinned_directory(work)))
        staged, backup = work / "new", work / "old"
        stage_parents = [*project_parents[:2], work_id]
        staged_owned = dict(files={}, directories={}, parents=stage_parents, manifest=plan["files"],
                            review_sha256=plan["review_sha256"], installation_id=uuid4().hex)
        backup_owned = dict(ownership, parents=stage_parents)
        moved_old = published = False
        try:
            with ExitStack() as stage_stack:
                _copy_tree(stage_stack, staged, source, staged_owned)
            _require_intact(staged, staged_owned)
            _require_intact(destination, ownership)
            _move_owned_directory(destination, backup, ownership["directories"]["."])
            moved_old = True
            _require_intact(backup, backup_owned)
            _move_owned_directory(staged, destination, staged_owned["directories"]["."])
            published = True
            new_ownership = dict(staged_owned, parents=project_parents)
            _require_intact(destination, new_ownership)
            result = manager.db.execute(
                "UPDATE project_installations SET ownership=? WHERE skill_id=? AND project_key=?",
                (_json(new_ownership), plan["skill_id"], _project_key(Path(plan["project"]))))
            if result.rowcount != 1:
                raise ManagerError("无法保存新的项目安装记录")
            manager.db.commit()
        except BaseException as exc:
            try:
                if published:
                    _move_owned_directory(destination, staged, staged_owned["directories"]["."])
                if moved_old:
                    _move_owned_directory(backup, destination, ownership["directories"]["."])
            except (ManagerError, OSError) as rollback_error:
                raise ManagerError(f"更新失败，无法恢复原位置。保留的更新目录：{work}（{rollback_error}）") from exc
            if staged_owned["directories"]:
                cleanup = _remove_owned(staged, staged_owned)
                if cleanup["preserved"] or cleanup["blocked"]:
                    raise ManagerError(f"更新失败，保留了未能安全清理的内容：{work}") from exc
            try:
                work_pin.close()
                if not _remove_directory(work, work_id):
                    raise ManagerError("更新目录已变化")
            except (ManagerError, OSError) as cleanup_error:
                raise ManagerError(f"更新失败，保留的更新目录：{work}（{cleanup_error}）") from exc
            raise

        try:
            _require_intact(backup, backup_owned)
            cleanup = _remove_owned(backup, backup_owned)
            if cleanup["preserved"] or cleanup["blocked"]:
                return dict(plan, cleanup_retained=str(work))
            work_pin.close()
            if not _remove_directory(work, work_id):
                return dict(plan, cleanup_retained=str(work))
        except (ManagerError, OSError):
            return dict(plan, cleanup_retained=str(work))
    return plan


def update(manager, name, project, *, confirmed=False, review_sha256=None):
    if confirmed is not True or not review_sha256:
        raise ManagerError("更新需要预览文件变更并明确确认")
    if os.name != "nt":
        raise ManagerError("项目更新需要 Windows")
    try:
        with manager.db:
            manager.db.execute("BEGIN IMMEDIATE")
            destination, source, ownership, plan = _review_update(manager, name, project)
            if plan["review_sha256"] != review_sha256:
                raise ManagerError("更新预览已变化，请重新预览并确认")
            return _publish_update(manager, destination, source, ownership, plan)
    except (OSError, sqlite3.Error) as exc:
        raise ManagerError(f"更新失败：{exc}") from exc


def uninstall(manager, name, project, *, confirmed=False, installation_id=None):
    if confirmed is not True:
        raise ManagerError("卸载需要明确确认")
    try:
        missing_project = False
        try:
            root = project_root(manager, project)
        except ManagerError as exc:
            if not isinstance(exc.__cause__, FileNotFoundError):
                raise
            root = Path(os.path.abspath(project))
            missing_project = True
        with manager.db:
            manager.db.execute("BEGIN IMMEDIATE")
            skill = manager.detail(name)
            safe_component(skill["name"])
            row = _owner_row(manager, skill["skill_id"], root)
            if not row:
                raise ManagerError("这个项目没有受管安装记录")
            destination = root / ".agents" / "skills" / skill["name"]
            ownership = json.loads(row["ownership"])
            if installation_id is not None and ownership["installation_id"] != installation_id:
                raise ManagerError("安装记录已变化，请重新选择并确认卸载")
            if missing_project:
                result = dict(removed=[], preserved=[], blocked=[],
                              missing=list(ownership["files"]) + list(ownership["directories"]))
            else:
                _check_overlap(manager, destination)
                result = _remove_owned(destination, ownership)
            if not result["blocked"]:
                manager.db.execute("DELETE FROM project_installations WHERE skill_id=? AND project_key=?",
                                   (skill["skill_id"], _project_key(root)))
    except (OSError, sqlite3.Error) as exc:
        raise ManagerError(f"卸载失败：{exc}") from exc
    return dict(skill_id=skill["skill_id"], name=skill["name"],
                project=str(root), destination=str(destination), **result)

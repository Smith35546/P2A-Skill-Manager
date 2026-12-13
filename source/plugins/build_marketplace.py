"""Build a standalone local marketplace from the current source tree."""
import argparse
from hashlib import sha256
from pathlib import Path
import shutil
import sys
import sysconfig


def tokenizer_files(source):
    if (sys.implementation.name != "cpython" or sys.version_info[:2] != (3, 13)
            or sysconfig.get_platform() != "win-amd64" or sysconfig.get_config_var("Py_GIL_DISABLED")):
        raise ValueError("Tokenizer requires Windows x64 CPython 3.13 (cp313)")
    manifest = source / "plugins" / "tokenizer-win-amd64-cp313.sha256"
    files = {}
    for line in manifest.read_text(encoding="utf-8").splitlines():
        expected, name = line.split("  ", 1)
        relative = Path(name)
        if relative.anchor or ".." in relative.parts:
            raise ValueError("Invalid tokenizer manifest path")
        data = (source / "tokenizer" / relative).read_bytes()
        if sha256(data).hexdigest() != expected:
            raise ValueError(f"Tokenizer SHA-256 mismatch: {name}")
        files[relative] = data
    return files


def build(destination, *, with_tokenizer=False):
    source = Path(__file__).resolve().parent.parent
    component = tokenizer_files(source) if with_tokenizer else {}
    destination.mkdir(parents=True)
    market_metadata = destination / ".agents" / "plugins"
    market_metadata.mkdir(parents=True)
    shutil.copy2(source / "plugins" / "marketplace.json", market_metadata / "marketplace.json")
    plugin = destination / "plugins" / "p2a-skill-dispatch"
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
    shutil.copytree(source / "plugins" / plugin.name, plugin, ignore=ignore)
    runtime = plugin / "runtime"
    shutil.copytree(source / "p2a", runtime / "p2a", ignore=ignore)
    for name, data in component.items():
        path = runtime / "tokenizer" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    shutil.copy2(source / "docs" / "M8.2-插件专项监测.md", destination)
    shutil.copy2(source / "plugins" / "p2a-local-mcp.toml.example", destination)
    shutil.copy2(source / "docs" / "M5.1-Codex安装配置与卸载.md", destination)
    manifest = destination / "SHA256SUMS.txt"
    checksums = [
        f"{sha256(path.read_bytes()).hexdigest()}  {path.relative_to(destination).as_posix()}\n"
        for path in sorted(destination.rglob("*")) if path.is_file() and path != manifest
    ]
    manifest.write_text("".join(checksums), encoding="utf-8", newline="\n")
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="构建 P2A 本地插件市场")
    parser.add_argument("destination", type=Path, help="尚不存在的输出目录")
    parser.add_argument("--with-tokenizer", action="store_true", help="校验并打包本地 Windows x64 CPython 3.13 分词组件")
    args = parser.parse_args()
    try:
        print(build(args.destination.resolve(), with_tokenizer=args.with_tokenizer))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))

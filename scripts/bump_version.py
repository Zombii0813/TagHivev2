#!/usr/bin/env python3
"""查看或更新 TagHive 发布版本号，同步 Cargo 和 uv 锁文件。"""

import argparse
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TAURI = ROOT / "src-tauri"
PYTHON = ROOT / "src-python"
CONFIGS = {
    TAURI / "tauri.conf.json": None,
    TAURI / "Cargo.toml": "package",
    PYTHON / "pyproject.toml": "project",
}
VERSION = re.compile(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}")


def next_version(current: str, target: str) -> str:
    """计算目标版本号，递增时将低位清零。

    Args:
        current: 当前发布版本号。
        target: 目标版本号或 major、minor、patch。

    Returns:
        三段式版本号。
    """
    if VERSION.fullmatch(target):
        return target
    levels = ("major", "minor", "patch")
    if target not in levels or not VERSION.fullmatch(current):
        raise ValueError("请输入 major、minor、patch 或三段式版本号（如 0.18.0）")
    index = levels.index(target)
    parts = current.split(".")
    parts[index:] = [str(int(parts[index]) + 1)] + ["0"] * (2 - index)
    return ".".join(parts)


def main() -> None:
    """检查发布配置，按需更新版本号和锁文件。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", nargs="?", help="major、minor、patch 或 0.18.0，省略时查看当前版本")
    parser.add_argument("--dry-run", action="store_true", help="仅预览版本变化")
    args = parser.parse_args()

    original = {path: path.read_bytes() for path in CONFIGS}
    versions = {}
    for path, section in CONFIGS.items():
        text = original[path].decode("utf-8")
        config = tomllib.loads(text)[section] if section else json.loads(text)
        versions[path] = config["version"]
    if len(set(versions.values())) != 1:
        details = "，".join(f"{p.name}={v}" for p, v in versions.items())
        parser.error(f"发布版本不一致，请先核对：{details}")

    current = versions[TAURI / "tauri.conf.json"]
    if args.target is None:
        print(current)
        return
    target = next_version(current, args.target)
    print(f"TagHive {current} -> {target}", flush=True)
    if args.dry_run or target == current:
        return

    # 只替换版本字段，保留原有排版、注释和换行符。
    updates = {}
    for path, section in CONFIGS.items():
        key = r'version\s*=' if section else r'"version"\s*:'
        pattern = rf'(?m)^([ \t]*{key}\s*"){re.escape(current)}"'
        updated, count = re.subn(pattern, rf'\g<1>{target}"', original[path].decode("utf-8"))
        if count != 1:
            parser.error(f"无法唯一定位 {path.name} 的版本字段")
        updates[path] = updated.encode("utf-8")

    for lock in (TAURI / "Cargo.lock", PYTHON / "uv.lock"):
        original[lock] = lock.read_bytes()
    try:
        for path, data in updates.items():
            path.write_bytes(data)
        subprocess.run(["uv", "lock"], cwd=PYTHON, check=True)
        # 关闭 custom-protocol，避免检查版本时要求前端已构建。
        subprocess.run(["cargo", "check", "--no-default-features"], cwd=TAURI, check=True)
    except (OSError, subprocess.CalledProcessError, KeyboardInterrupt):
        for path, data in original.items():
            if not path.exists() or path.read_bytes() != data:
                path.write_bytes(data)
        print("已恢复原版本和锁文件。", file=sys.stderr)
        raise
    print(f"发布版本已更新为 {target}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"版本处理失败：{exc}") from exc

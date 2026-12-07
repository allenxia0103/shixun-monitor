#!/usr/bin/env python3
"""
Export software-copyright submission materials from repository source files.

Outputs are written to:
    docs/soft_copyright/generated/
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Iterable


DEFAULT_INCLUDE_DIRS = [
    "api",
    "core",
    "monitoring",
    "web",
    "templates",
    "scripts",
    "tools",
    "esp32_cam",
]

DEFAULT_INCLUDE_FILES = [
    "manage.py",
]

DEFAULT_EXTENSIONS = {
    ".py",
    ".js",
    ".ts",
    ".html",
    ".css",
    ".scss",
    ".sql",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".sh",
    ".bat",
}

DEFAULT_EXCLUDE_DIRS = {
    ".git",
    ".venv",
    ".venv-traffic",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    "media",
    "models",
    "static",
    "node_modules",
    "docs/soft_copyright/generated",
}

DEFAULT_EXCLUDE_PARTS = {
    "migrations",
}

CODE_PAGE_LINES = 50
DOC_PAGE_LINES = 30
FIRST_LAST_PAGES = 30


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Export soft-copyright materials.")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path("."),
        help="Repository root path.",
    )
    parser.add_argument(
        "--manual",
        type=Path,
        default=Path("docs/soft_copyright/software_manual_for_registration.md"),
        help="Document file used for manual submission export.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("docs/soft_copyright/generated"),
        help="Output directory.",
    )
    return parser.parse_args()


def _read_text(path: Path) -> str:
    for enc in ("utf-8", "utf-8-sig", "gbk"):
        try:
            return path.read_text(encoding=enc)
        except UnicodeDecodeError:
            continue
    return path.read_text(encoding="utf-8", errors="ignore")


def _is_excluded(path: Path, root: Path) -> bool:
    rel = path.relative_to(root).as_posix()
    parts = set(path.relative_to(root).parts)
    for excluded in DEFAULT_EXCLUDE_DIRS:
        prefix = excluded.rstrip("/")
        if rel == prefix or rel.startswith(prefix + "/"):
            return True
    if parts.intersection(DEFAULT_EXCLUDE_PARTS):
        return True

    name = path.name.lower()
    if (
        name == "tests.py"
        or name.endswith("_test.py")
        or name.startswith("test_")
        or name.startswith("tests_")
    ):
        return True
    return False


def collect_source_files(root: Path) -> list[Path]:
    files: list[Path] = []

    for entry in DEFAULT_INCLUDE_DIRS:
        start = root / entry
        if not start.exists() or not start.is_dir():
            continue
        for path in start.rglob("*"):
            if not path.is_file():
                continue
            if _is_excluded(path, root):
                continue
            if path.suffix.lower() not in DEFAULT_EXTENSIONS:
                continue
            files.append(path)

    for entry in DEFAULT_INCLUDE_FILES:
        path = root / entry
        if path.exists() and path.is_file() and not _is_excluded(path, root):
            files.append(path)

    dedup = sorted({p.resolve() for p in files})
    return dedup


def build_source_lines(paths: Iterable[Path], root: Path) -> tuple[list[str], list[dict]]:
    all_lines: list[str] = []
    stats: list[dict] = []

    for path in paths:
        rel = path.relative_to(root).as_posix()
        content = _read_text(path).splitlines()
        stats.append({"file": rel, "line_count": len(content)})

        all_lines.append(f"# FILE: {rel}")
        all_lines.append("# ----------------------------------------")
        for idx, line in enumerate(content, start=1):
            all_lines.append(f"{idx:05d}: {line}")
        all_lines.append("")

    return all_lines, stats


def cut_for_submission(lines: list[str], page_lines: int) -> dict:
    total_lines = len(lines)
    total_pages = math.ceil(total_lines / page_lines) if total_lines else 0
    threshold_lines = FIRST_LAST_PAGES * page_lines

    if total_pages <= 60:
        return {
            "mode": "full",
            "total_lines": total_lines,
            "total_pages": total_pages,
            "full": lines,
        }

    return {
        "mode": "first_last",
        "total_lines": total_lines,
        "total_pages": total_pages,
        "first": lines[:threshold_lines],
        "last": lines[-threshold_lines:],
    }


def write_lines(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(lines)
    if lines:
        text += "\n"
    path.write_text(text, encoding="utf-8")


def export_manual(manual_path: Path, out_dir: Path) -> dict:
    content = _read_text(manual_path).splitlines()
    # Remove trailing spaces for stable export.
    lines = [line.rstrip() for line in content]
    result = cut_for_submission(lines, DOC_PAGE_LINES)

    write_lines(out_dir / "document_full.txt", lines)
    if result["mode"] == "full":
        write_lines(out_dir / "document_submission_full.txt", result["full"])
    else:
        write_lines(out_dir / "document_submission_first_30_pages.txt", result["first"])
        write_lines(out_dir / "document_submission_last_30_pages.txt", result["last"])
    return {
        "manual_path": manual_path.as_posix(),
        "line_count": len(lines),
        "estimated_pages": math.ceil(len(lines) / DOC_PAGE_LINES) if lines else 0,
        "submission_mode": result["mode"],
    }


def main() -> int:
    args = parse_args()
    root = args.root.resolve()
    out_dir = (root / args.out).resolve()
    manual_path = (root / args.manual).resolve()

    source_files = collect_source_files(root)
    source_lines, source_stats = build_source_lines(source_files, root)
    source_cut = cut_for_submission(source_lines, CODE_PAGE_LINES)

    write_lines(out_dir / "source_full.txt", source_lines)
    if source_cut["mode"] == "full":
        write_lines(out_dir / "source_submission_full.txt", source_cut["full"])
    else:
        write_lines(out_dir / "source_submission_first_30_pages.txt", source_cut["first"])
        write_lines(out_dir / "source_submission_last_30_pages.txt", source_cut["last"])

    manual_summary = export_manual(manual_path, out_dir)

    summary = {
        "source": {
            "file_count": len(source_files),
            "line_count": len(source_lines),
            "estimated_pages": math.ceil(len(source_lines) / CODE_PAGE_LINES) if source_lines else 0,
            "submission_mode": source_cut["mode"],
            "files": source_stats,
        },
        "document": manual_summary,
        "rules": {
            "code_page_lines": CODE_PAGE_LINES,
            "document_page_lines": DOC_PAGE_LINES,
            "first_last_pages": FIRST_LAST_PAGES,
        },
    }

    (out_dir / "submission_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print(f"Export completed: {out_dir}")
    print(f"Source files: {len(source_files)}")
    print(f"Source lines: {len(source_lines)}")
    print(f"Source mode: {source_cut['mode']}")
    print(f"Document mode: {manual_summary['submission_mode']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

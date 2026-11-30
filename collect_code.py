#!/usr/bin/env python3
"""
Собирает исходный код проекта в текстовые файлы для передачи в чат.
Запуск (из папки проекта):  python collect_code.py
"""
import os
import argparse
from pathlib import Path

IGNORE_DIRS = {
    "node_modules", ".git", ".svn", ".hg", ".idea", ".vscode",
    "build", "dist", "out", ".next", ".nuxt", ".expo", ".cache", ".parcel-cache",
    "venv", ".venv", "env", "__pycache__", ".pytest_cache", ".mypy_cache",
    "target", "bin", "obj", "Pods", ".gradle", "DerivedData",
    "coverage", ".turbo", ".svelte-kit", "vendor", "release",
    "project_dump",  # папка с результатом самого скрипта
    "runtime",       # встроенный Python со сторонними библиотеками
    "site-packages",
}

IGNORE_FILES = {
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock",
    "Pipfile.lock", "composer.lock", "Cargo.lock", ".DS_Store", "Thumbs.db",
}

BINARY_EXT = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".svg", ".psd",
    ".mp3", ".wav", ".ogg", ".mp4", ".mov", ".avi", ".mkv", ".webm",
    ".zip", ".rar", ".7z", ".tar", ".gz", ".jar", ".apk", ".aab", ".ipa",
    ".exe", ".dll", ".so", ".dylib", ".bin", ".class", ".o", ".a", ".pyc",
    ".ttf", ".otf", ".woff", ".woff2", ".eot", ".pdf", ".db", ".sqlite",
    ".map", ".min.js", ".min.css",
}

SECRET_NAMES = ("id_rsa", "id_ed25519")
SECRET_EXT = {".pem", ".key", ".p12", ".pfx", ".keystore", ".jks"}


def is_secret(name: str) -> bool:
    low = name.lower()
    return (
        low == ".env" or low.startswith(".env.")
        or low.endswith(tuple(SECRET_EXT))
        or low.startswith(SECRET_NAMES)
    )


def is_binary(path: Path) -> bool:
    low = path.name.lower()
    if any(low.endswith(ext) for ext in BINARY_EXT):
        return True
    try:
        with open(path, "rb") as f:
            return b"\0" in f.read(8192)
    except OSError:
        return True


def dir_size(path: Path) -> int:
    total = 0
    for dp, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(dp, f))
            except OSError:
                pass
    return total


def human(n: float) -> str:
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} ТБ"


def build_tree(paths):
    lines, seen = [], set()
    for p in sorted(paths, key=lambda x: x.parts):
        parts = p.parts
        for i in range(len(parts) - 1):
            d = parts[: i + 1]
            if d not in seen:
                seen.add(d)
                lines.append("  " * i + parts[i] + "/")
        lines.append("  " * (len(parts) - 1) + parts[-1])
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("path", nargs="?", default=".", help="папка проекта")
    ap.add_argument("--max-file-kb", type=int, default=200,
                    help="пропускать файлы больше этого размера (КБ)")
    ap.add_argument("--part-chars", type=int, default=100000,
                    help="примерный размер одной части (символов)")
    args = ap.parse_args()

    root = Path(args.path).resolve()
    out_dir = root / "project_dump"
    max_bytes = args.max_file_kb * 1024

    included, skipped_dirs, skipped_files = [], [], []

    for dirpath, dirnames, filenames in os.walk(root):
        kept = []
        for d in dirnames:
            if d in IGNORE_DIRS or d.endswith(".egg-info"):
                full = Path(dirpath) / d
                skipped_dirs.append((full.relative_to(root), dir_size(full)))
            else:
                kept.append(d)
        dirnames[:] = kept

        for name in filenames:
            full = Path(dirpath) / name
            rel = full.relative_to(root)
            if name in IGNORE_FILES:
                continue
            if is_secret(name):
                skipped_files.append((rel, "секретный файл"))
                continue
            if full.name == Path(__file__).name:
                continue
            try:
                size = full.stat().st_size
            except OSError:
                continue
            if size > max_bytes:
                skipped_files.append((rel, f"слишком большой ({human(size)})"))
                continue
            if is_binary(full):
                skipped_files.append((rel, "бинарный файл"))
                continue
            included.append(rel)

    included.sort(key=lambda p: p.parts)

    # --- блоки текста ---
    blocks = []
    total_chars = 0
    for rel in included:
        try:
            text = (root / rel).read_text(encoding="utf-8")
        except UnicodeDecodeError:
            text = (root / rel).read_text(encoding="utf-8", errors="replace")
        block = f"\n===== FILE: {rel.as_posix()} =====\n{text.rstrip()}\n"
        blocks.append(block)
        total_chars += len(block)

    header = (
        f"# Проект: {root.name}\n"
        f"# Файлов с кодом: {len(included)}\n\n"
        f"## Структура\n{build_tree(included)}\n"
    )

    # --- разбиение на части ---
    parts, current, size = [], header, len(header)
    for b in blocks:
        if size + len(b) > args.part_chars and current.strip():
            parts.append(current)
            current, size = "", 0
        current += b
        size += len(b)
    if current.strip():
        parts.append(current)

    out_dir.mkdir(exist_ok=True)
    for old in out_dir.glob("part_*.txt"):
        old.unlink()
    n = len(parts)
    for i, content in enumerate(parts, 1):
        label = f"### ЧАСТЬ {i} ИЗ {n} ###\n"
        (out_dir / f"part_{i}.txt").write_text(label + content, encoding="utf-8")

    # --- отчёт ---
    print(f"\nГотово! Файлов собрано: {len(included)}, символов: {total_chars}")
    print(f"Результат: {out_dir}  (частей: {n})\n")

    if skipped_dirs:
        print("Пропущенные папки (из-за них проект такой тяжёлый):")
        for p, s in sorted(skipped_dirs, key=lambda x: -x[1])[:10]:
            print(f"  {str(p):40} {human(s)}")
    if skipped_files:
        print("\nПропущенные файлы:")
        for p, why in skipped_files[:30]:
            print(f"  {str(p):40} {why}")
        if len(skipped_files) > 30:
            print(f"  ... и ещё {len(skipped_files) - 30}")

    print("\nПеред отправкой проверьте файлы part_*.txt: нет ли в коде паролей и API-ключей.")


if __name__ == "__main__":
    main()
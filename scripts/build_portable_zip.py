#!/usr/bin/env python3
"""Сборка единого портативного архива HVAC_CAD_MVP.zip для Windows (1 файл, с папкой runtime).

Скрипт:
1. Проверяет синтаксис всех Python-модулей в app/src/hvac_cad.
2. Находит портативный Windows Python runtime:
   - в локальной папке ./runtime (если распакована), или
   - в указанном --runtime-zip, или
   - автоматически извлекает из исходного коммита в истории Git (d75fc91...).
3. Собирает единый готовый к запуску архив dist/HVAC_CAD_MVP.zip без __pycache__ и временных файлов.
4. Проверяет целостность (CRC) собранного архива.
5. При передаче --upload-release публикует/обновляет файл в GitHub Releases.

Примеры:
    python scripts/build_portable_zip.py
    python scripts/build_portable_zip.py --upload-release
"""
from __future__ import annotations

import argparse
import ast
import io
import pathlib
import struct
import subprocess
import sys
import tempfile
import zipfile

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
BASELINE_RUNTIME_COMMIT = "d75fc91c9275a63f300f43c2d3615a657c68f9dd"
SPLIT_PARTS = ("HVAC_CAD_MVP.z01", "HVAC_CAD_MVP.z02", "HVAC_CAD_MVP.zip")
LAUNCHERS = ("HVAC_CAD_MVP.bat", "HVAC_CAD_MVP_console.bat", "HVAC_CAD_MVP.vbs")


def verify_python_sources(src_root: pathlib.Path) -> int:
    """Проверить синтаксис всех .py файлов перед упаковкой."""
    py_files = sorted(src_root.rglob("*.py"))
    if not py_files:
        raise RuntimeError(f"Не найдены исходные файлы в {src_root}")
    for path in py_files:
        source = path.read_text(encoding="utf-8")
        ast.parse(source, filename=str(path))
    return len(py_files)


def _merge_split_pkzip(disks: list[bytes]) -> bytes:
    """Склеить многотомный PKZIP (.z01 + .z02 + .zip) в один валидный ZIP в памяти."""
    disk_starts: list[int] = []
    offset = 0
    for d in disks:
        disk_starts.append(offset)
        offset += len(d)

    buf = bytearray(b"".join(disks))
    eocd_pos = buf.rfind(b"PK\x05\x06")
    if eocd_pos < 0:
        raise RuntimeError("Не найден заголовок EOCD в многотомном архиве.")

    (
        _disk_num,
        cd_disk,
        _disk_entries,
        total_entries,
        cd_size,
        cd_offset,
        _comment_len,
    ) = struct.unpack_from("<HHHHIIH", buf, eocd_pos + 4)

    abs_cd_offset = disk_starts[cd_disk] + cd_offset
    pos = abs_cd_offset
    for _ in range(total_entries):
        if buf[pos : pos + 4] != b"PK\x01\x02":
            raise RuntimeError("Повреждён Central Directory многотомного архива.")
        fname_len, extra_len, comment_len, entry_disk = struct.unpack_from(
            "<HHHH", buf, pos + 28
        )
        (rel_off,) = struct.unpack_from("<I", buf, pos + 42)
        struct.pack_into("<H", buf, pos + 34, 0)
        struct.pack_into("<I", buf, pos + 42, disk_starts[entry_disk] + rel_off)
        pos += 46 + fname_len + extra_len + comment_len

    struct.pack_into(
        "<HHHHII",
        buf,
        eocd_pos + 4,
        0,
        0,
        total_entries,
        total_entries,
        cd_size,
        abs_cd_offset,
    )
    return bytes(buf)


def _find_runtime_commit(repo_root: pathlib.Path) -> str:
    """Найти коммит в истории Git, содержащий исходный архив с папкой runtime."""
    check = subprocess.run(
        ["git", "cat-file", "-e", f"{BASELINE_RUNTIME_COMMIT}:{SPLIT_PARTS[0]}"],
        cwd=repo_root,
        capture_output=True,
    )
    if check.returncode == 0:
        return BASELINE_RUNTIME_COMMIT

    rev = subprocess.run(
        ["git", "log", "--all", "--format=%H", "--", SPLIT_PARTS[0]],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=True,
    )
    for line in rev.stdout.splitlines():
        cand = line.strip()
        if cand:
            return cand
    raise RuntimeError(
        "Не удалось найти папку runtime ни локально, ни в истории Git. "
        "Укажите путь через --runtime-dir или --runtime-zip."
    )


def _write_runtime_entries(
    zout: zipfile.ZipFile,
    repo_root: pathlib.Path,
    runtime_dir: pathlib.Path | None,
    runtime_zip: pathlib.Path | None,
) -> int:
    """Записать файлы HVAC_CAD_MVP/runtime/... в выходной архив."""
    count = 0
    local_rt = runtime_dir or (repo_root / "runtime")
    if local_rt.is_dir() and (local_rt / "pythonw.exe").is_file():
        for p in sorted(local_rt.rglob("*")):
            if p.is_dir() or "__pycache__" in p.parts:
                continue
            arcname = (pathlib.PurePosixPath("HVAC_CAD_MVP/runtime") / p.relative_to(local_rt).as_posix()).as_posix()
            zout.write(p, arcname)
            count += 1
        return count

    if runtime_zip is not None:
        raw_bytes = runtime_zip.read_bytes()
    else:
        commit = _find_runtime_commit(repo_root)
        disks = [
            subprocess.check_output(
                ["git", "show", f"{commit}:{part}"], cwd=repo_root
            )
            for part in SPLIT_PARTS
        ]
        raw_bytes = _merge_split_pkzip(disks)

    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zin:
        for info in zin.infolist():
            if info.is_dir():
                continue
            norm = info.filename.replace("\\", "/")
            if norm.startswith("HVAC_CAD_MVP/runtime/"):
                arcname = norm
            elif norm.startswith("runtime/"):
                arcname = f"HVAC_CAD_MVP/{norm}"
            else:
                continue
            if "/__pycache__/" in arcname:
                continue
            out_info = zipfile.ZipInfo(arcname, date_time=info.date_time)
            out_info.compress_type = zipfile.ZIP_DEFLATED
            out_info.external_attr = info.external_attr
            zout.writestr(out_info, zin.read(info.filename))
            count += 1

    if count == 0:
        raise RuntimeError("В источнике runtime не найдено ни одного файла.")

    # Дополнительно внедряем pypdfium2 (win_amd64) для открытия PDF-подложек на Windows
    with tempfile.TemporaryDirectory() as tmp_whl_dir:
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "download",
                "--no-deps",
                "--platform",
                "win_amd64",
                "--python-version",
                "312",
                "--only-binary=:all:",
                "-d",
                tmp_whl_dir,
                "pypdfium2",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        whls = list(pathlib.Path(tmp_whl_dir).glob("*.whl"))
        if not whls:
            raise RuntimeError("Не удалось загрузить win_amd64 wheel для pypdfium2.")
        for whl_path in whls:
            with zipfile.ZipFile(whl_path, "r") as zwhl:
                for winfo in zwhl.infolist():
                    if winfo.is_dir() or "/__pycache__/" in winfo.filename:
                        continue
                    warc = f"HVAC_CAD_MVP/runtime/Lib/site-packages/{winfo.filename}"
                    out_w = zipfile.ZipInfo(warc, date_time=winfo.date_time)
                    out_w.compress_type = zipfile.ZIP_DEFLATED
                    zout.writestr(out_w, zwhl.read(winfo.filename))
                    count += 1
    return count


def build_portable_zip(
    output_path: pathlib.Path,
    repo_root: pathlib.Path = REPO_ROOT,
    runtime_dir: pathlib.Path | None = None,
    runtime_zip: pathlib.Path | None = None,
    compresslevel: int = 6,
) -> pathlib.Path:
    app_dir = repo_root / "app"
    src_pkg = app_dir / "src" / "hvac_cad"
    checked = verify_python_sources(src_pkg)
    print(f"[1/4] Проверен синтаксис {checked} Python-модулей.")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_suffix(".zip.tmp")

    with zipfile.ZipFile(
        tmp_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=compresslevel
    ) as zout:
        print("[2/4] Упаковка встроенного Windows Python runtime...")
        rt_count = _write_runtime_entries(zout, repo_root, runtime_dir, runtime_zip)

        print("[3/4] Упаковка актуального кода приложения и скриптов запуска...")
        app_count = 0
        for p in sorted(app_dir.rglob("*")):
            if p.is_dir():
                continue
            if "__pycache__" in p.parts or p.suffix in {".pyc", ".pyo"}:
                continue
            rel = p.relative_to(repo_root).as_posix()
            zout.write(p, f"HVAC_CAD_MVP/{rel}")
            app_count += 1

        for name in LAUNCHERS:
            lp = repo_root / name
            if not lp.is_file():
                raise RuntimeError(f"Не найден скрипт запуска: {lp}")
            raw = lp.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            info = zipfile.ZipInfo(f"HVAC_CAD_MVP/{name}")
            info.compress_type = zipfile.ZIP_DEFLATED
            zout.writestr(info, raw)

    print("[4/4] Проверка контрольных сумм (CRC) архива...")
    with zipfile.ZipFile(tmp_path, "r") as zcheck:
        bad = zcheck.testzip()
        if bad is not None:
            raise RuntimeError(f"Ошибка CRC в файле архива: {bad}")

    tmp_path.replace(output_path)
    size_mb = output_path.stat().st_size / (1024 * 1024)
    print(
        f"Готово: {output_path} ({size_mb:.2f} МБ, файлов runtime: {rt_count}, файлов app: {app_count})"
    )
    return output_path


def upload_to_github_release(zip_path: pathlib.Path, tag: str) -> None:
    """Опубликовать или обновить единый архив в GitHub Releases."""
    import os

    commit_sha = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, text=True
    ).strip()
    commit_short = commit_sha[:7]
    branch = os.environ.get("GITHUB_REF_NAME") or subprocess.check_output(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=REPO_ROOT, text=True
    ).strip()

    notes = (
        "Готовая к запуску сборка **HVAC CAD MVP** для Windows одним файлом "
        "(включает встроенный Python `runtime` и актуальный код `app`).\n\n"
        f"- Коммит: `{commit_short}` (`{branch}`)\n"
        "- **Как запустить**: скачайте `HVAC_CAD_MVP.zip`, полностью распакуйте "
        "в отдельную папку и запустите `HVAC_CAD_MVP.vbs` (или `HVAC_CAD_MVP.bat`)."
    )

    exists = subprocess.run(
        ["gh", "release", "view", tag],
        cwd=REPO_ROOT,
        capture_output=True,
    )
    if exists.returncode == 0:
        subprocess.run(
            ["gh", "release", "upload", tag, str(zip_path), "--clobber"],
            cwd=REPO_ROOT,
            check=True,
        )
        subprocess.run(
            ["gh", "release", "edit", tag, "--notes", notes, "--latest"],
            cwd=REPO_ROOT,
            check=True,
        )
    else:
        subprocess.run(
            [
                "gh",
                "release",
                "create",
                tag,
                str(zip_path),
                "--target",
                commit_sha,
                "--title",
                "HVAC CAD MVP — Актуальная сборка (Windows, 1 файл)",
                "--notes",
                notes,
                "--latest",
            ],
            cwd=REPO_ROOT,
            check=True,
        )

    repo_slug = subprocess.check_output(
        ["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"],
        cwd=REPO_ROOT,
        text=True,
    ).strip()
    print(
        f"Опубликовано в GitHub Releases!\n"
        f"Прямая ссылка (всегда актуальный 1 файл):\n"
        f"https://github.com/{repo_slug}/releases/latest/download/{zip_path.name}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "-o",
        "--output",
        type=pathlib.Path,
        default=REPO_ROOT / "dist" / "HVAC_CAD_MVP.zip",
        help="Путь к выходному ZIP-архиву (по умолчанию: dist/HVAC_CAD_MVP.zip)",
    )
    parser.add_argument(
        "--runtime-dir",
        type=pathlib.Path,
        default=None,
        help="Путь к локальной папке runtime (необязательно)",
    )
    parser.add_argument(
        "--runtime-zip",
        type=pathlib.Path,
        default=None,
        help="Путь к ZIP-архиву, содержащему папку runtime (необязательно)",
    )
    parser.add_argument(
        "--upload-release",
        nargs="?",
        const="latest-portable",
        default=None,
        metavar="TAG",
        help="Загрузить собранный архив в GitHub Releases (тег по умолчанию: latest-portable)",
    )
    args = parser.parse_args()

    out = build_portable_zip(
        output_path=args.output,
        runtime_dir=args.runtime_dir,
        runtime_zip=args.runtime_zip,
    )
    if args.upload_release:
        upload_to_github_release(out, args.upload_release)


if __name__ == "__main__":
    main()

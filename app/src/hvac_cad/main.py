"""Desktop application entry point with safe DLL/plugin setup and Windows error reporting."""
from __future__ import annotations

import os
import sys
import traceback
from datetime import datetime
from pathlib import Path


def _show_fatal_error(title: str, message: str) -> None:
    """Write error log and show a native Windows alert dialog if possible."""
    log_paths = [Path.cwd() / "hvac_cad_error.log"]
    if os.name == "nt":
        appdata = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "HVAC_CAD_MVP"
        appdata.mkdir(parents=True, exist_ok=True)
        log_paths.append(appdata / "hvac_cad_error.log")
    for lp in log_paths:
        try:
            lp.write_text(message, encoding="utf-8")
            break
        except OSError:
            continue
    print(message, file=sys.stderr)
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, message[:1800], title, 0x10)
        except Exception:
            pass


def _runtime_log_path() -> Path:
    """Файл, куда дописываются ошибки, возникшие во время работы программы."""
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "HVAC_CAD_MVP"
    else:
        base = Path.home() / ".hvac_cad_mvp"
    base.mkdir(parents=True, exist_ok=True)
    return base / "hvac_cad_runtime_errors.log"


_hook_busy = False


def _excepthook(exc_type, exc_value, exc_tb) -> None:
    """Ловит любые необработанные ошибки (в том числе в кнопках и меню): лог + окно."""
    global _hook_busy
    try:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        tb = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        log_path = _runtime_log_path()
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(f"\n===== {datetime.now():%Y-%m-%d %H:%M:%S} =====\n{tb}")
        if sys.stderr:
            sys.stderr.write(tb)
        if _hook_busy:
            return
        _hook_busy = True
        try:
            text = (
                "Произошла ошибка. Программа продолжит работу, "
                "но результат последнего действия может быть неверным.\n\n"
                f"{tb[-1500:]}\n\nПолный текст сохранён в файле:\n{log_path}"
            )
            from PySide6.QtWidgets import QApplication, QMessageBox
            if QApplication.instance() is not None:
                QMessageBox.critical(None, "HVAC CAD MVP — Ошибка", text)
            elif os.name == "nt":
                import ctypes
                ctypes.windll.user32.MessageBoxW(0, text[:1800], "HVAC CAD MVP — Ошибка", 0x10)
        finally:
            _hook_busy = False
    except Exception:
        pass


def _prepare_qt_environment() -> None:
    """Configure DLL search paths and Qt plugin path before importing QtWidgets."""
    if os.name == "nt" and hasattr(os, "add_dll_directory"):
        for entry in list(sys.path):
            sp = Path(entry)
            for sub in ("shiboken6", "PySide6"):
                cand = sp / sub
                if cand.is_dir():
                    try:
                        os.add_dll_directory(str(cand))
                    except OSError:
                        pass
    import PySide6
    pyside_dir = Path(PySide6.__file__).resolve().parent
    plugins_dir = pyside_dir / "plugins"
    if plugins_dir.is_dir():
        os.environ.setdefault("QT_PLUGIN_PATH", str(plugins_dir))
        platforms_dir = plugins_dir / "platforms"
        if platforms_dir.is_dir():
            os.environ.setdefault("QT_QPA_PLATFORM_PLUGIN_PATH", str(platforms_dir))


def main() -> int:
    try:
        _prepare_qt_environment()
        sys.excepthook = _excepthook
        from PySide6.QtWidgets import QApplication
        from hvac_cad.gui.main_window import MainWindow

        app = QApplication(sys.argv)
        app.setApplicationName("HVAC CAD MVP")
        app.setStyle("Fusion")
        window = MainWindow()
        window.show()
        return app.exec()
    except Exception:
        tb = traceback.format_exc()
        _show_fatal_error(
            "HVAC CAD MVP — Ошибка запуска",
            f"Не удалось запустить приложение:\n\n{tb}",
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

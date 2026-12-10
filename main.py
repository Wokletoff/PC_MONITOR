"""Запуск: python main.py              (откроются настройки)
          python main.py --hidden     (сразу в трей, только оверлей)
          python main.py --no-admin   (не запрашивать права администратора)
          python main.py --console    (после запроса прав оставить окно консоли)"""
import os
import shutil
import signal
import subprocess
import threading
import sys
import time
import traceback
from pathlib import Path

from PySide6.QtCore import QLibraryInfo, QProcess, QProcessEnvironment, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QFileDialog, QMenu, QMessageBox, QSystemTrayIcon

import config
from overlay import OverlayWindow
from settings_ui import ACCENT, APP_NAME, SettingsWindow


def app_icon():
    pm = QPixmap(256, 256)  # рисуем крупно: из этой же иконки делается .ico для exe
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(4, 4)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(ACCENT))
    p.drawRoundedRect(4, 4, 56, 56, 12, 12)
    p.setBrush(QColor("#FFFFFF"))
    for i, h in enumerate((18, 30, 24, 40)):
        p.drawRoundedRect(12 + i * 11, 52 - h, 7, h, 2, 2)
    p.end()
    return QIcon(pm)


def ensure_admin():
    """Без прав администратора не работают датчики LibreHardwareMonitor,
    поэтому перезапускаемся с запросом UAC. Если отказаться — работаем без них."""
    if sys.platform != "win32" or "--no-admin" in sys.argv:
        return
    from sensors import is_admin
    if is_admin():
        return
    import ctypes
    args = sys.argv[1:] if getattr(sys, "frozen", False) else [os.path.abspath(sys.argv[0])] + sys.argv[1:]
    params = subprocess.list2cmdline(args)
    exe = sys.executable
    pythonw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if "--console" not in sys.argv and os.path.exists(pythonw):
        exe = pythonw  # без окна консоли; диагностика пишется в monitor.log
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, os.getcwd(), 1)
    if rc > 32:  # новый процесс с правами запущен — этот завершаем
        sys.exit(0)
    print("Права администратора не получены, запуск без датчиков LibreHardwareMonitor")


def hide_console():
    """Прячет окно консоли при запуске через pythonw. В виртуальном окружении pythonw.exe —
    это лаунчер, который запускает настоящий интерпретатор, и консоль принадлежит лаунчеру,
    поэтому просто отключиться от неё мало: находим окно (своё или родителя) и скрываем."""
    if sys.platform != "win32" or "--console" in sys.argv \
            or os.path.basename(sys.executable).lower() != "pythonw.exe":
        return
    import ctypes
    k32, u32 = ctypes.windll.kernel32, ctypes.windll.user32
    hwnd = k32.GetConsoleWindow()
    if not hwnd and k32.AttachConsole(-1):  # -1 = консоль родительского процесса
        hwnd = k32.GetConsoleWindow()
    if hwnd:
        u32.ShowWindow(hwnd, 0)  # SW_HIDE
    k32.FreeConsole()


def log(text):
    try:
        config.LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with config.LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")
    except OSError:
        pass


_mutex = None


def already_running():
    """Второй экземпляр запустил бы второй PresentMon с той же сессией — и FPS бы пропал."""
    global _mutex
    if sys.platform != "win32":
        return False
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _mutex = k32.CreateMutexW(None, False, "Local\\PCMonitorSingleInstance")
    return ctypes.get_last_error() in (183, 5)  # уже существует / создан процессом с правами админа


def prefer_xwayland():
    """Для привязки оверлея к углам нужен доступ к координатам окна."""
    wayland = os.environ.get("WAYLAND_DISPLAY") or os.environ.get("XDG_SESSION_TYPE") == "wayland"
    if wayland and os.environ.get("DISPLAY") and not os.environ.get("QT_QPA_PLATFORM"):
        os.environ["QT_QPA_PLATFORM"] = "xcb;wayland"


def xcb_load_error(qt_platform):
    if not qt_platform.startswith("wayland") or not os.environ.get("DISPLAY"):
        return ""
    import ctypes
    root = Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.PluginsPath))
    try:
        ctypes.CDLL(str(root / "platforms" / "libqxcb.so"))
    except OSError as e:
        prefix = f"{root / 'platforms' / 'libqxcb.so'}: "
        return str(e).removeprefix(prefix)
    return ""


def linux_capture_env(environment):
    build = Path(__file__).resolve().parent / "build" / "pcmonitor-frames"
    for name in ("libpcmonitor_gl.so", "libpcmonitor_vulkan.so", "VkLayer_PCMONITOR_frame_capture.json"):
        if not (build / name).is_file():
            raise FileNotFoundError("Сборщик кадров ещё не установлен. Запустите установку PCMonitor с параметром --fps.")
    env = dict(environment)
    library_path = str(build)
    if (build / "i386" / "libpcmonitor_gl.so").is_file():
        library_path += f":{build / 'i386'}"
    for key, value in (("LD_LIBRARY_PATH", library_path), ("LD_PRELOAD", "libpcmonitor_gl.so"),
                       ("VK_INSTANCE_LAYERS", "VK_LAYER_PCMONITOR_frame_capture"), ("VK_ADD_LAYER_PATH", str(build))):
        env[key] = f"{value}:{env[key]}" if env.get(key) else value
    if env.get("VK_LAYER_PATH"):
        env["VK_LAYER_PATH"] = f"{build}:{env['VK_LAYER_PATH']}"
    env["PCMONITOR_CAPTURE"] = "1"
    return env


def main():
    linux = sys.platform.startswith("linux")
    if linux and sys.argv[1:2] == ["--launch-game"]:
        command = sys.argv[2:]
        if not command:
            raise SystemExit("После --launch-game укажите исполняемый файл игры.")
        try:
            os.execvpe(command[0], command, linux_capture_env(os.environ))
        except OSError as error:
            raise SystemExit(str(error)) from error
    if sys.platform == "win32":
        from sensors import SensorHub
    elif linux:
        from sensors_linux import SensorHub
        game_environment = dict(os.environ)
        prefer_xwayland()
    else:
        raise SystemExit(f"PCMonitor: платформа {sys.platform} не поддерживается")

    ensure_admin()
    hide_console()
    app = QApplication(sys.argv)
    if already_running():
        QMessageBox.information(None, " ".join(APP_NAME),
                                "Программа уже запущена — её иконка в трее рядом с часами.")
        sys.exit(0)
    app.setWindowIcon(app_icon())
    state = {"cfg": config.load(), "visible": True}

    sensor_options = {}
    if linux:
        qt_platform = app.platformName()
        sensor_options = {"qt_platform": qt_platform, "xcb_error": xcb_load_error(qt_platform),
                          "get_frame_config": lambda: state["cfg"]}
    hub = SensorHub(lambda: state["cfg"]["general.interval"], **sensor_options)
    overlay = OverlayWindow()
    settings = SettingsWindow(state["cfg"], hub)
    live_preview = False

    def overlay_enabled():
        return state["visible"] and state["cfg"]["general.enabled"]

    if linux:
        def launch_game(test=False):
            try:
                env = linux_capture_env(game_environment)
                if test and not (overlay_enabled() and (state["cfg"]["fps.show"] or state["cfg"]["graph.show"])):
                    raise ValueError("Включите оверлей и FPS или график времени кадра, затем нажмите «Применить».")
                if test:
                    program = shutil.which("glxgears", path=env.get("PATH"))
                    if program is None:
                        raise FileNotFoundError("Для проверки нужен glxgears из пакета mesa-utils.")
                else:
                    program, _ = QFileDialog.getOpenFileName(settings, "Выберите исполняемый файл игры")
                    if not program:
                        return
                process_env = QProcessEnvironment()
                for name, value in env.items():
                    process_env.insert(name, value)
                process = QProcess()
                process.setProgram(program)
                process.setWorkingDirectory(str(Path(program).parent))
                process.setProcessEnvironment(process_env)
                process.setStandardInputFile(QProcess.nullDevice())
                process.setStandardOutputFile(QProcess.nullDevice())
                process.setStandardErrorFile(QProcess.nullDevice())
                result = process.startDetached()
                started = result[0] if isinstance(result, tuple) else result
                if not started:
                    raise OSError(process.errorString())
            except (OSError, ValueError) as error:
                QMessageBox.warning(settings, "Запуск с FPS", str(error))

        settings.launch_opengl.connect(launch_game)
        settings.test_opengl.connect(lambda: launch_game(test=True))

    def sync_polling():
        hub.set_polling(overlay_enabled() or live_preview)

    def on_live_preview(active):
        nonlocal live_preview
        live_preview = active
        sync_polling()

    settings.live_preview_changed.connect(on_live_preview)

    def tick():
        cfg = state["cfg"]
        if not overlay_enabled():
            overlay.hide()  # оверлей скрыт — статистику FPS не считаем
            return
        overlay.refresh(hub.get(cfg), cfg)

    timer = QTimer()
    timer.timeout.connect(tick)
    timer.start(state["cfg"]["general.interval"])

    def on_apply(cfg):
        state["cfg"] = cfg
        timer.setInterval(cfg["general.interval"])
        sync_polling()
        tick()

    settings.applied.connect(on_apply)

    tray = None
    if QSystemTrayIcon.isSystemTrayAvailable():
        app.setQuitOnLastWindowClosed(False)
        tray = QSystemTrayIcon(app_icon())
        tray.setToolTip(" ".join(APP_NAME))
        menu = QMenu()
        open_act = QAction("Настройки", menu)
        open_act.triggered.connect(lambda: (settings.showNormal(), settings.activateWindow()))
        toggle_act = QAction("Показывать оверлей", menu, checkable=True, checked=True)

        def toggle_overlay(on):
            state["visible"] = on
            sync_polling()
            tick()

        toggle_act.toggled.connect(toggle_overlay)
        quit_act = QAction("Выход", menu)
        quit_act.triggered.connect(app.quit)
        menu.addActions([open_act, toggle_act])
        menu.addSeparator()
        menu.addAction(quit_act)
        tray.setContextMenu(menu)
        tray.activated.connect(lambda r: r == QSystemTrayIcon.DoubleClick and open_act.trigger())
        tray.show()
    else:
        settings.hide_on_close = False  # без трея закрытие настроек = выход

    def report():  # через 5 с после запуска: итог в monitor.log, проблемы — уведомлением
        diag = hub.diagnostics()
        log("Диагностика:\n" + "\n".join(f"  [{lvl}] {text}" for lvl, text in diag))
        problems = [t for lvl, t in diag if lvl in ("warn", "error")]
        if problems and tray:
            tray.showMessage("Есть проблемы с датчиками",
                             f"{problems[0]}\nПодробнее: Настройки → Диагностика",
                             QSystemTrayIcon.Warning, 8000)

    def on_error(etype, value, tb):  # любая необработанная ошибка — в «Диагностику», лог и уведомление
        log("".join(traceback.format_exception(etype, value, tb)))
        hub.note(f"Ошибка программы: {etype.__name__}: {value}")
        if tray:
            tray.showMessage("Ошибка", f"{etype.__name__}: {value}", QSystemTrayIcon.Critical, 8000)

    sys.excepthook = on_error
    # из фоновых потоков уведомления не показываем (Qt — только из главного потока)
    threading.excepthook = lambda a: (log("".join(traceback.format_exception(a.exc_type, a.exc_value, a.exc_traceback))),
                                      hub.note(f"Ошибка в потоке: {a.exc_type.__name__}: {a.exc_value}"))

    QTimer.singleShot(5000, report)
    # Ctrl+C в консоли: корректный выход вместо KeyboardInterrupt внутри Qt.
    # Сигнал обрабатывается, когда срабатывает любой Python-таймер (оверлей тикает постоянно).
    signal.signal(signal.SIGINT, lambda *_: app.quit())
    app.aboutToQuit.connect(hub.stop)
    if "--hidden" not in sys.argv or (linux and tray is None):
        settings.show()
    sync_polling()
    hub.start()
    tick()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()

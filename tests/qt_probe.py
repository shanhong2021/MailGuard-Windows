import os, sys, traceback
OUT = os.path.join(os.path.dirname(__file__), "qt_probe_out.txt")
with open(OUT, "w", encoding="utf-8", buffering=1) as f:
    f.write("PY=" + sys.executable + "\n")
    f.write("QT_QPA_PLATFORM=" + str(os.environ.get("QT_QPA_PLATFORM")) + "\n")
    f.write("QT_QPA_PLATFORM_PLUGIN_PATH=" + str(os.environ.get("QT_QPA_PLATFORM_PLUGIN_PATH")) + "\n")
    try:
        from PyQt5.QtCore import QLibraryInfo, QT_VERSION_STR
        f.write("QT_VERSION=" + QT_VERSION_STR + "\n")
        f.write("PluginsPath=" + QLibraryInfo.location(QLibraryInfo.PluginsPath) + "\n")
        from PyQt5.QtWidgets import QApplication
        f.write("QTWIDGETS_IMPORTED\n")
        app = QApplication([])
        f.write("APP_OK=" + str(app.platformName()) + "\n")
    except Exception:
        f.write(traceback.format_exc())
print("done")

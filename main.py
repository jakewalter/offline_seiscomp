#!/usr/bin/env python3
"""Offline SeisComP - entry point."""
import sys
import os

# Ensure SeisComP Python libs are on path
_SC_PYLIB = os.path.join(os.path.expanduser("~"), "seiscomp", "lib", "python")
if _SC_PYLIB not in sys.path:
    sys.path.insert(0, _SC_PYLIB)

import matplotlib
matplotlib.use("Qt5Agg")

from PyQt5.QtWidgets import QApplication
from PyQt5.QtCore import Qt

from offline_sc.gui.main_window import MainWindow


def main():
    # High-DPI support
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)

    app = QApplication(sys.argv)
    app.setApplicationName("Offline SeisComP")
    app.setOrganizationName("EarthScope")

    win = MainWindow()
    win.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()

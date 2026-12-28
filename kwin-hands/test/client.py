"""TEST client: a window that logs every input event it gets. client.py NAME LOGFILE"""
import os, sys
from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtWidgets import QApplication, QMenu, QWidget
app = QApplication([sys.argv[1]]); f = open(sys.argv[2], "a", buffering=1)
N = {QEvent.Enter: "enter", QEvent.Leave: "leave", QEvent.MouseMove: "move", QEvent.MouseButtonPress: "press", QEvent.MouseButtonDblClick: "dbl",
     QEvent.MouseButtonRelease: "release", QEvent.Wheel: "wheel", QEvent.KeyPress: "key", QEvent.WindowActivate: "ACTIVATE", QEvent.WindowDeactivate: "DEACTIVATE"}
class W(QWidget):
    def event(self, e):
        n = N.get(e.type())
        if n:
            x = ""
            if hasattr(e, "position"): x = f"{e.position().x():.0f},{e.position().y():.0f}"
            if n in ("press", "release", "dbl"): x += " " + e.button().name
            if n == "key": x = repr(e.text()) + " " + hex(e.key())
            if n == "wheel": x += f" {e.angleDelta().y()}"
            f.write(f"{n} {x}\n")
            if n == "press" and e.button() == Qt.MiddleButton: self.close()          # a close button that acts on press
            if n == "press" and e.button() == Qt.BackButton:                          # opens a menu
                self.m = QMenu(self); [self.m.addAction(a, lambda a=a: f.write(f"menu {a}\n")) for a in ("one", "two")]; self.m.popup(self.mapToGlobal(e.position().toPoint()))
        return super().event(e)
w = W(); w.setMouseTracking(True); w.setWindowTitle(sys.argv[1]); w.resize(500, 400); w.show()
parent = os.getppid(); t = QTimer(); t.timeout.connect(lambda: os.getppid() == parent or app.quit()); t.start(1000)     # never outlive the test
sys.exit(app.exec())

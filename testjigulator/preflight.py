"""Preflight GUI: answer the jig questions once, see the consequences, save them to <board>.jig.json.

The map is drawn in DUT coordinates (mm, KiCad frame). Click a test point to use or skip it;
drag an SMTSO nut to move it. Every change re-runs config.analyze(), so the map, the stack
section and the issue list always show the same state `build` will see.
"""
import os
import sys

# The enum spellings below (Qt.PenStyle.SolidLine, …) work in both bindings.
try:
    from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer
    from PyQt6.QtGui import QAction, QBrush, QColor, QFont, QKeySequence, QPainter, QPen, QPolygonF
    from PyQt6.QtWidgets import (
        QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QGraphicsEllipseItem, QGraphicsItem, QGraphicsScene,
        QGraphicsSimpleTextItem, QGraphicsView, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QListWidget,
        QListWidgetItem, QMainWindow, QMessageBox, QPushButton, QScrollArea, QSpinBox, QSplitter, QTableWidget,
        QTableWidgetItem, QVBoxLayout, QWidget)
except ImportError:
    from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
    from PySide6.QtGui import QAction, QBrush, QColor, QFont, QKeySequence, QPainter, QPen, QPolygonF
    from PySide6.QtWidgets import (
        QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QGraphicsEllipseItem, QGraphicsItem, QGraphicsScene,
        QGraphicsSimpleTextItem, QGraphicsView, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QListWidget,
        QListWidgetItem, QMainWindow, QMessageBox, QPushButton, QScrollArea, QSpinBox, QSplitter, QTableWidget,
        QTableWidgetItem, QVBoxLayout, QWidget)

from . import config, dut
from .plan import JIG_PCB_THICKNESS

C = dict(use="#2e9e5b", skip="#9aa3a0", undecided="#e0a020", error="#d43c3c", warning="#e07a20",
         board="#1f5a3d", part="#5b7fb0", pad="#c9a227", holder="#8fa3b5", jig="#2f7d55", nut="#c9a227",
         brass="#c9a227", dut="#2c5f9e", screw="#b06fd0", ink="#20262a")
LEVEL_ICON = {"error": "✖", "warning": "▲", "info": "•"}
PRINT_LABELS = [("bore_clearance", "Pin bore clearance (radial)"), ("pocket_clearance", "Part pocket clearance"),
                ("edge_clearance", "Board edge clearance"), ("min_wall", "Minimum wall"),
                ("lip_height", "Nest lip height"), ("wall", "Outer wall"), ("height_margin", "Seat-to-part margin"),
                ("lid_thickness", "Lid thickness"), ("press_rim", "Lid press rim width")]


def pen(color, width=1.0, style=Qt.PenStyle.SolidLine):
    p = QPen(QColor(color), width, style)
    p.setCosmetic(True)
    return p


class TestPointItem(QGraphicsEllipseItem):
    def __init__(self, win, tid, x, y, r):
        super().__init__(x - r, y - r, 2 * r, 2 * r)
        self.win, self.tid = win, tid
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setZValue(10)

    def mousePressEvent(self, ev):
        self.win.toggle(self.tid)
        ev.accept()


class NutItem(QGraphicsEllipseItem):
    def __init__(self, win, x, y, r):
        super().__init__(-r, -r, 2 * r, 2 * r)
        self.win = win
        self.setPos(x, y)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable)
        self.setCursor(Qt.CursorShape.SizeAllCursor)
        self.setZValue(8)

    def mouseReleaseEvent(self, ev):
        super().mouseReleaseEvent(ev)
        self.win.nuts_moved()


class MapView(QGraphicsView):
    def __init__(self, scene):
        super().__init__(scene)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.mirrored = False

    def fit(self, rect):
        self.resetTransform()
        self.fitInView(rect, Qt.AspectRatioMode.KeepAspectRatio)
        if self.mirrored:
            self.scale(-1, 1)

    def wheelEvent(self, ev):
        f = 1.2 if ev.angleDelta().y() > 0 else 1 / 1.2
        self.scale(f, f)


class StackView(QWidget):
    """Section through one pin and the tallest part, to scale, with the numbers that decide the pin."""

    def __init__(self):
        super().__init__()
        self.setMinimumSize(330, 230)
        self.result, self.thickness = None, 1.6

    def paintEvent(self, _):
        g = QPainter(self)
        g.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self.result
        if not r or not r["pin"]:
            g.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "No pin fits. See the issues below.")
            return
        pin, seat, (tall, tall_ref) = r["pin"], r["seat_h"], r["tallest"]
        thk, jig = self.thickness, JIG_PCB_THICKNESS
        text_h = 127
        s = min((self.height() - text_h - 24) / (seat + thk + jig), (self.width() - 90) / 13.5, 26)  # px per mm
        base = self.height() - 14 - jig * s                          # y of the jig PCB top face
        x0, cx, px = 16, 16 + 3.2 * s, 16 + 9.5 * s
        w = 13.5 * s

        def box(x, y_mm, wid, h_mm, color):
            g.fillRect(QRectF(x, base - (y_mm + h_mm) * s, wid, h_mm * s), QColor(color))

        box(x0, -jig, w, jig, C["jig"])
        box(x0, 0, w, seat, C["holder"])
        bore = (pin["body_d"] + 0.3) * s
        g.fillRect(QRectF(cx - bore / 2, base - seat * s, bore, seat * s), self.palette().window())
        pocket_w, pocket_h = 4.2 * s, min(seat, tall + 0.4) * s
        if tall > 0.05:
            g.fillRect(QRectF(px - pocket_w / 2, base - seat * s, pocket_w, pocket_h), self.palette().window())
            g.fillRect(QRectF(px - 1.7 * s, base - seat * s, 3.4 * s, tall * s), QColor(C["part"]))
        if pin["flange_h"]:
            box(cx - pin["body_d"] * s / 2, 0, pin["body_d"] * s, pin["flange_h"], C["brass"])
        box(cx - pin["barrel_d"] * s / 2, 0, pin["barrel_d"] * s, pin["barrel_h"], C["brass"])
        box(cx - pin["plunger_d"] * s / 2, pin["barrel_h"], pin["plunger_d"] * s, seat - pin["barrel_h"], C["brass"])
        if pin["tail_l"]:   # the peg below the flange, shown in its drilled hole (SMD "P" pins have one too)
            hole = pin["drill_d"] * s
            g.fillRect(QRectF(cx - hole / 2, base, hole, jig * s), self.palette().window())
            box(cx - pin["tail_d"] * s / 2, -pin["tail_l"], pin["tail_d"] * s, pin["tail_l"], C["brass"])
        box(x0, seat, w, thk, C["dut"])

        g.setPen(self.palette().windowText().color())
        g.drawText(QPointF(x0 + w + 4, base - (seat + thk / 2) * s + 5), "%.2f mm" % thk)
        lines = ["%s  (%s, %s)" % (pin["mpn"], pin["lcsc"], pin["mount"].upper()),
                 "Seat height (pin working height): %.2f mm" % seat,
                 ("Peg Ø%.1f × %.1f mm in a %.2f mm hole" % (pin["tail_d"], pin["tail_l"], pin["drill_d"]))
                 if pin["tail_l"] else "No peg; sits flat on its pad",
                 "Free height %.2f mm, so %.2f mm of travel" % (pin["free_h"], pin["free_h"] - seat),
                 "Stops %.2f mm before the pin's limit" % (seat - pin["limit_h"]),
                 ("Tallest part: %s, %.2f mm (%.2f mm spare)" % (tall_ref, tall, seat - tall)) if tall > 0.05
                 else "No parts on this side"]
        for i, t in enumerate(lines):
            g.drawText(QPointF(x0, 20 + i * 19), t)


class Preflight(QMainWindow):
    def __init__(self, pcb, path, board, cfg, changes):
        super().__init__()
        self.pcb, self.path, self.board, self.cfg, self.changes = pcb, path, board, cfg, changes
        self.pins = config.load_pins()
        self.cands = {c["id"]: c for c in board["candidates"]}
        self.dirty = bool(changes) or not os.path.exists(path)
        self.busy = False
        self.highlight = set()
        self.result = None

        self.scene = QGraphicsScene()
        self.view = MapView(self.scene)
        self.stack = StackView()
        self.stack.thickness = board["thickness"]
        self.issues = QListWidget()
        self.issues.setWordWrap(True)
        self.issues.itemClicked.connect(self.issue_clicked)

        left = QSplitter(Qt.Orientation.Vertical)
        left.addWidget(self.view)
        bottom = QSplitter(Qt.Orientation.Horizontal)
        bottom.addWidget(self.stack)
        bottom.addWidget(self.issues)
        left.addWidget(bottom)
        bottom.setStretchFactor(0, 1)
        bottom.setStretchFactor(1, 2)
        left.setStretchFactor(0, 3)
        left.setStretchFactor(1, 1)

        panel = QWidget()
        self.form = QVBoxLayout(panel)
        self.build_panel()
        scroll = QScrollArea()
        scroll.setWidget(panel)
        scroll.setWidgetResizable(True)
        scroll.setMinimumWidth(470)

        main = QSplitter(Qt.Orientation.Horizontal)
        main.addWidget(left)
        main.addWidget(scroll)
        main.setStretchFactor(0, 3)
        main.setStretchFactor(1, 2)
        self.setCentralWidget(main)

        tb = self.addToolBar("Main")
        tb.setMovable(False)
        act = QAction("Save", self)
        act.setShortcut(QKeySequence.StandardKey.Save)
        act.triggered.connect(self.save)
        tb.addAction(act)
        act = QAction("Fit view", self)
        act.triggered.connect(self.fit)
        tb.addAction(act)
        legend = QLabel("&nbsp;&nbsp;&nbsp;" + " &nbsp; ".join(
            '<span style="color:%s">●</span> %s' % (C[k], t) for k, t in (
                ("use", "gets a pin"), ("skip", "skipped"), ("undecided", "undecided"),
                ("error", "red ring: error"), ("warning", "orange ring: warning"), ("nut", "SMTSO nut (drag)"),
                ("screw", "nut under a DUT hole marked Jig = screw"))))
        tb.addWidget(legend)
        self.resize(1400, 900)
        self.refresh()
        QTimer.singleShot(0, self.fit)

    # ---- right-hand panel ------------------------------------------------------------------

    def group(self, title):
        box = QGroupBox(title)
        lay = QFormLayout(box)
        self.form.addWidget(box)
        return lay

    def build_panel(self):
        cfg = self.cfg
        g = self.group("Board under test")
        g.addRow(QLabel(os.path.basename(self.pcb)))
        self.side = QComboBox()
        self.side.addItem("Front (F.Cu)", "F")
        self.side.addItem("Back (B.Cu)", "B")
        self.side.setCurrentIndex(0 if cfg["side"] == "F" else 1)
        self.side.currentIndexChanged.connect(lambda: self.set("side", self.side.currentData(), refit=True))
        g.addRow("Side the pins touch", self.side)

        g = self.group("Test points")
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Ref", "Net", "Header label", "Note"])
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().hide()
        self.table.setMinimumHeight(260)
        self.table.itemChanged.connect(self.table_changed)
        g.addRow(self.table)
        row = QHBoxLayout()
        for text, fn in (("Accept suggestions for undecided", self.accept_suggestions),
                         ("Use all on this side", lambda: self.set_all(True)), ("Skip all", lambda: self.set_all(False))):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        g.addRow(row)

        g = self.group("Pogo pin")
        self.pin = QComboBox()
        self.pin.addItem("Automatic: shortest pin that clears the parts", "auto")
        for p in sorted(self.pins.values(), key=lambda p: p["work_h"]):
            self.pin.addItem("%s  Ø%.1f, works at %.1f mm, %s" % (p["mpn"], p["body_d"], p["work_h"], p["mount"].upper()), p["lcsc"])
        self.pin.setCurrentIndex(max(0, self.pin.findData(cfg["pin"])))
        self.pin.currentIndexChanged.connect(lambda: self.set("pin", self.pin.currentData()))
        g.addRow(self.pin)

        g = self.group("Parts not fitted when the board is tested")
        self.parts = QListWidget()
        self.parts.setMaximumHeight(120)
        self.parts.itemChanged.connect(self.parts_changed)
        g.addRow(self.parts)

        g = self.group("Registration and hold-down")
        self.hold = QComboBox()
        self.hold.addItem("None (by hand, or the board's own Jig = screw holes)", "none")
        self.hold.addItem("Screw-down lid (M3 into the nuts)", "screws")
        self.hold.setCurrentIndex(max(0, self.hold.findData(cfg["hold_down"])))
        self.hold.currentIndexChanged.connect(lambda: self.set("hold_down", self.hold.currentData()))
        g.addRow("Hold-down", self.hold)
        row = QHBoxLayout()
        for text, fn in (("Reset SMTSO nuts", lambda: None),
                         ("Put nuts at the holder corners", lambda: config.corner_nuts(self.board, self.cfg["print"]))):
            b = QPushButton(text)
            b.clicked.connect(lambda _, fn=fn: self.set("smtso", fn(), refit=True))
            row.addWidget(b)
        g.addRow(row)
        cut = QCheckBox("Leave the holder open inside shapes drawn on the board's User.Eco1 layer")
        cut.setChecked(cfg["cutouts"])
        cut.toggled.connect(lambda on: self.set("cutouts", on))
        g.addRow(cut)
        note = QLabel("To screw the board down through one of its own holes, give the hole's symbol the field "
                      "Jig = screw in the schematic. With two or more, the corner nuts are left out unless there is a lid.")
        note.setWordWrap(True)
        g.addRow(note)

        g = self.group("Breakout header (2.54 mm)")
        hdr = cfg["header"]
        self.rows = QSpinBox(minimum=0, maximum=config.HEADER_MAX_ROWS)   # 0 stands for "auto"
        self.rows.setSpecialValueText("Automatic")
        self.rows.setValue(0 if hdr["rows"] == "auto" else hdr["rows"])
        self.rows.valueChanged.connect(lambda v: self.set_in("header", "rows", v or "auto", refit=True))
        g.addRow("Rows per edge", self.rows)
        self.edge = QComboBox()
        for e in config.HEADER_EDGES:
            self.edge.addItem(e.capitalize().replace("+", " and "), e)
        self.edge.setCurrentIndex(self.edge.findData(hdr["edge"]))
        self.edge.currentIndexChanged.connect(lambda: self.set_in("header", "edge", self.edge.currentData(), refit=True))
        g.addRow("Jig edge", self.edge)
        self.order = QComboBox()
        self.order.addItem("By reference (TP1, TP2, …)", "ref")
        self.order.addItem("By label", "label")
        self.order.addItem("By position along the edge", "position")
        self.order.setCurrentIndex(max(0, self.order.findData(hdr["order"])))
        self.order.currentIndexChanged.connect(lambda: self.set_in("header", "order", self.order.currentData()))
        g.addRow("Pin order", self.order)
        self.gnd = QSpinBox(minimum=0, maximum=8, value=hdr["gnd_pins"])
        self.gnd.valueChanged.connect(lambda v: self.set_in("header", "gnd_pins", v))
        g.addRow("Extra ground pins", self.gnd)

        g = self.group("Print tolerances (mm)")
        for key, label in PRINT_LABELS:
            sp = QDoubleSpinBox(minimum=0, maximum=10, singleStep=0.05, decimals=2, value=cfg["print"][key])
            sp.valueChanged.connect(lambda v, k=key: self.set_in("print", k, round(v, 2)))
            g.addRow(label, sp)
        self.form.addStretch(1)

    # ---- edits -----------------------------------------------------------------------------

    def set(self, key, value, refit=False):
        self.cfg[key] = value
        self.changed(refit)

    def set_in(self, section, key, value, refit=False):
        self.cfg[section][key] = value
        self.changed(refit)

    def changed(self, refit=False):
        if self.busy:
            return
        self.dirty = True
        self.highlight = set()
        self.refresh()
        if refit:
            self.fit()

    def toggle(self, tid):
        tp = self.cfg["test_points"][tid]
        tp["use"] = not tp["use"]
        self.changes.pop(tid, None)
        self.changed()

    def accept_suggestions(self):
        for tid, tp in self.cfg["test_points"].items():
            if tp["use"] is None and tid in self.cands:
                tp["use"] = config.suggest(self.cands[tid], self.cfg["side"], self.board["bbox"])[0]
        self.changed()

    def set_all(self, use):
        for tid, tp in self.cfg["test_points"].items():
            if tid in self.cands:
                tp["use"] = use and self.cfg["side"] in self.cands[tid]["sides"]
        self.changed()

    def table_changed(self, item):
        if self.busy:
            return
        tp = self.cfg["test_points"][item.data(Qt.ItemDataRole.UserRole)]
        if item.column() == 0:
            tp["use"] = item.checkState() == Qt.CheckState.Checked
        elif item.column() == 2:
            tp["label"] = item.text().strip() or tp["ref"]
        self.changed()

    def parts_changed(self, _):
        if self.busy:
            return
        self.cfg["not_fitted"] = sorted(self.parts.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.parts.count())
                                        if self.parts.item(i).checkState() == Qt.CheckState.Checked)
        self.changed()

    def nuts_moved(self):
        self.cfg["smtso"] = [[round(n.pos().x(), 2), round(n.pos().y(), 2)] for n in self.nut_items]
        self.changed()

    def issue_clicked(self, item):
        self.highlight = set(item.data(Qt.ItemDataRole.UserRole) or [])
        self.draw_map()

    # ---- drawing ---------------------------------------------------------------------------

    def refresh(self):
        self.result = config.analyze(self.cfg, self.board, self.pins)
        self.busy = True
        try:
            self.fill_table()
            self.fill_parts()
            self.fill_issues()
        finally:
            self.busy = False
        self.draw_map()
        self.stack.result = self.result
        self.stack.update()
        r = self.result
        errors = sum(level == "error" for level, _, _ in r["issues"])
        self.setWindowTitle("%s%s — jig preflight" % (os.path.basename(self.path), " *" if self.dirty else ""))
        self.statusBar().showMessage("%d of %d test points used · %d header pins · %s · %s" % (
            len(r["used"]), len(self.cands), r["header_pins"],
            "jig PCB %.1f × %.1f mm" % (r["jig"][2] - r["jig"][0], r["jig"][3] - r["jig"][1]),
            "%d error(s) block the build" % errors if errors else "ready to build"))

    def state(self, tid):
        use = self.cfg["test_points"][tid]["use"]
        return "undecided" if use is None else "use" if use else "skip"

    def fill_table(self):
        side = self.cfg["side"]
        ids = [c["id"] for c in self.board["candidates"]]
        self.table.setRowCount(len(ids))
        for row, tid in enumerate(ids):
            tp, c = self.cfg["test_points"][tid], self.cands[tid]
            use = QTableWidgetItem(tp["ref"])
            use.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable)
            use.setCheckState({"use": Qt.CheckState.Checked, "skip": Qt.CheckState.Unchecked, "undecided": Qt.CheckState.PartiallyChecked}[self.state(tid)])
            net = QTableWidgetItem(tp["net"])
            net.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            label = QTableWidgetItem(tp.get("label", ""))
            notes = []
            if tid in self.changes:
                notes.append(self.changes[tid] + " since last save")
            suggestion, why = config.suggest(c, side, self.board["bbox"])
            if tp["use"] is None:
                notes.append("suggest: " + ("use" if suggestion else "skip") + (" (%s)" % why if why else ""))
            elif why:
                notes.append(why)
            note = QTableWidgetItem("; ".join(notes))
            note.setFlags(Qt.ItemFlag.ItemIsEnabled)
            level = self.result["bad"].get(tid)
            if tp["use"] is None or level:
                note.setForeground(QColor(C[level or "undecided"]))
            for col, it in enumerate((use, net, label, note)):
                it.setData(Qt.ItemDataRole.UserRole, tid)
                self.table.setItem(row, col, it)
        self.table.resizeColumnsToContents()

    def fill_parts(self):
        hkey = "front" if self.cfg["side"] == "F" else "back"
        tall = {}
        for p in config.on_board(self.board):
            if p[hkey] >= 1.0:
                tall[p["ref"]] = max(tall.get(p["ref"], 0), p[hkey])
        self.parts.clear()
        for ref, h in sorted(tall.items(), key=lambda kv: -kv[1]):
            it = QListWidgetItem("%s  (%.2f mm tall)" % (ref, h))
            it.setData(Qt.ItemDataRole.UserRole, ref)
            it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if ref in self.cfg["not_fitted"] else Qt.CheckState.Unchecked)
            self.parts.addItem(it)

    def fill_issues(self):
        self.issues.clear()
        order = {"error": 0, "warning": 1, "info": 2}
        for level, text, ids in sorted(self.result["issues"], key=lambda i: order[i[0]]):
            it = QListWidgetItem("%s  %s" % (LEVEL_ICON[level], text))
            it.setData(Qt.ItemDataRole.UserRole, ids)
            if level != "info":
                it.setForeground(QColor(C[level]))
            self.issues.addItem(it)
        if not self.result["issues"]:
            self.issues.addItem("No issues.")

    def text(self, s, x, y, size=0.9, color=None):
        t = QGraphicsSimpleTextItem(s)
        t.setFont(QFont("Sans", 10))
        t.setBrush(QBrush(QColor(color) if color else self.palette().windowText().color()))
        k = size / 14.0
        # The back side is shown mirrored (as you'd see it from that side); keep the lettering readable.
        t.setScale(k)
        if self.view.mirrored:
            t.setTransform(t.transform().scale(-1, 1))
            x += t.boundingRect().width() * k
        t.setPos(x, y)
        t.setZValue(20)
        self.scene.addItem(t)
        return t

    def draw_map(self):
        sc, r, cfg, b = self.scene, self.result, self.cfg, self.board
        side = cfg["side"]
        hkey = "front" if side == "F" else "back"
        self.view.mirrored = side == "B"
        sc.clear()

        def rect(box, p, brush=Qt.BrushStyle.NoBrush, z=0):
            it = sc.addRect(QRectF(box[0], box[1], box[2] - box[0], box[3] - box[1]), p, QBrush(brush))
            it.setZValue(z)
            return it

        rect(r["jig"], pen(C["jig"], 1.5, Qt.PenStyle.DashLine), QColor(47, 125, 85, 28), -3)
        rect(r["holder"], pen(C["holder"], 1.5), QColor(143, 163, 181, 70), -2)
        self.text("jig PCB", r["jig"][0] + 0.4, r["jig"][1] - 1.9, 1.3, C["jig"])
        self.text("holder", r["holder"][0] + 0.4, r["holder"][1] + 0.3, 1.3, "#5f7385")

        for o in b["outlines"]:
            it = sc.addPolygon(QPolygonF([QPointF(x, y) for x, y in o]), pen("#0e3524"), QBrush(QColor(C["board"])))
            it.setZValue(-1)
        for poly in r["cutouts"]:
            it = sc.addPolygon(QPolygonF([QPointF(x, y) for x, y in poly]), pen(C["error"], 1.5, Qt.PenStyle.DashLine), QBrush(QColor(255, 255, 255, 90)))
            it.setZValue(7)
            it.setToolTip("Cutout from User.Eco1: holder and lid are left open here")
        for p in b["pads"]:
            if side in p["sides"]:
                box = QRectF(p["x"] - p["w"] / 2, p["y"] - p["h"] / 2, p["w"], p["h"])
                (sc.addEllipse if p["round"] else sc.addRect)(box, QPen(Qt.PenStyle.NoPen), QBrush(QColor(201, 162, 39, 110)))
        tallest = max(r["tallest"][0], 0.1)
        for p in b["parts"]:
            if p[hkey] < 0.05:
                continue
            if p["ref"] in cfg["not_fitted"]:
                rect(p["box"], pen("#c8d2e0", 1, Qt.PenStyle.DotLine), z=2)
            else:
                shade = QColor(C["part"])
                shade.setAlpha(int(60 + 170 * min(1.0, p[hkey] / tallest)))
                rect(p["box"], pen("#32496b"), shade, 2)

        jx0, jy0, jx1, jy1 = r["jig"]
        for bank in r["header"]["banks"]:
            rect(bank["strip"], pen(C["ink"]), QColor(40, 46, 50, 110), -1)
            self.text("header, %d row%s" % (bank["rows"], "s" if bank["rows"] > 1 else ""),
                      bank["strip"][0] + 0.4, bank["strip"][1] + 0.3, 1.3, C["ink"])

        pin = r["pin"]
        body_r = (pin["body_d"] / 2 + cfg["print"]["bore_clearance"]) if pin else 0.5
        for tid, c in self.cands.items():
            st = self.state(tid)
            on_side = side in c["sides"]
            rad = max(c["pad_d"] / 2, body_r if st == "use" else 0)
            it = TestPointItem(self, tid, c["x"], c["y"], rad)
            level = r["bad"].get(tid)
            fill = QColor(C[st])
            fill.setAlpha(220 if on_side else 70)
            it.setBrush(fill)
            it.setPen(pen(C[level], 3) if level and st != "skip" else pen("#ffffff" if tid in self.highlight else "#10301f", 2.5 if tid in self.highlight else 1))
            it.setToolTip("%s  %s\n%s, %.2f mm pad, %s side\nClick to %s" % (
                c["ref"], c["net"], c["footprint"], c["pad_d"], "/".join(c["sides"]), "skip" if st == "use" else "use"))
            sc.addItem(it)
            self.text(c["ref"], c["x"] + rad + 0.15, c["y"] - 0.7, 0.85, "#f2f5f3")

        nut_r = config.SMTSO["body_d"] / 2
        self.nut_items = []
        for x, y in r["smtso"]:
            n = NutItem(self, x, y, nut_r)
            n.setBrush(QColor(C["nut"]))
            n.setPen(pen("#5c4a10", 1.5))
            n.setToolTip("SMTSO M3 nut. Drag to move.")
            hole = QGraphicsEllipseItem(-1.5, -1.5, 3, 3, n)
            hole.setBrush(self.palette().window())
            hole.setPen(pen("#5c4a10"))
            sc.addItem(n)
            self.nut_items.append(n)
        for s in r["screws"]:   # fixed by the DUT, so not draggable
            for rad, color in ((nut_r, C["screw"]), (s["drill"] / 2, "#ffffff")):
                it = sc.addEllipse(QRectF(s["x"] - rad, s["y"] - rad, 2 * rad, 2 * rad), pen("#4b2a5c", 1.5), QBrush(QColor(color)))
                it.setZValue(8)
                it.setToolTip("%s: M3 screw through the DUT into a nut on the jig (Jig = screw)" % s["ref"])
        sc.setSceneRect(QRectF(jx0 - 4, jy0 - 4, jx1 - jx0 + 8, jy1 - jy0 + 8))

    def fit(self):
        self.view.fit(self.scene.sceneRect())

    # ---- file ------------------------------------------------------------------------------

    def save(self):
        config.save(self.cfg, self.path)
        self.dirty = False
        self.changes.clear()
        self.refresh()
        self.statusBar().showMessage("Saved " + self.path, 4000)

    def closeEvent(self, ev):
        if self.dirty:
            ans = QMessageBox.question(self, "Unsaved changes", "Save the jig config before closing?",
                                       QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel)
            if ans == QMessageBox.StandardButton.Cancel:
                return ev.ignore()
            if ans == QMessageBox.StandardButton.Save:
                self.save()
        ev.accept()


def run(pcb, path, refresh=False, screenshot=None):
    if screenshot:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication(sys.argv[:1])
    splash = QLabel("Reading %s…\nThe first read of a board takes about 20 s (STEP export)." % os.path.basename(pcb))
    splash.setMargin(24)
    if not screenshot:
        splash.show()
        app.processEvents()
    try:
        board = dut.load(pcb, refresh=refresh, log=lambda m: (splash.setText(m), app.processEvents()))
        cfg = config.load(path, pcb)
    except Exception as e:  # shown to the designer, who can't see a traceback
        splash.close()
        if screenshot:
            raise
        QMessageBox.critical(None, "Could not read the board", str(e))
        return 1
    changes = config.sync(cfg, board)
    win = Preflight(pcb, path, board, cfg, changes)
    splash.close()
    win.show()
    if screenshot:
        def grab():
            win.fit()
            app.processEvents()
            win.grab().save(screenshot)
            win.dirty = False
            app.quit()
        QTimer.singleShot(400, grab)
    return app.exec()

# -*- coding: utf-8 -*-
"""Chiradzulu Emergency Health Referral and Route Optimization System."""
import os

from qgis.PyQt.QtCore import Qt, QSettings
from qgis.PyQt.QtGui import QIcon, QPixmap, QPainter, QColor, QPen
from qgis.PyQt.QtWidgets import (
    QAction, QDialog, QVBoxLayout, QHBoxLayout, QTabWidget, QWidget, QLabel,
    QPushButton, QLineEdit, QFileDialog, QCheckBox, QTableWidget,
    QTableWidgetItem, QMessageBox, QHeaderView, QTextEdit)
from qgis.core import (
    Qgis, QgsProject, QgsVectorLayer, QgsFeature, QgsGeometry, QgsPointXY,
    QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsWkbTypes,
    QgsSingleSymbolRenderer, QgsLineSymbol, QgsFillSymbol, QgsMarkerSymbol,
    QgsFeatureRequest, QgsMessageLog)
from qgis.gui import QgsMapToolEmitPoint

# ---- Layer names inside chiradzulu.gpkg --------------------------------
ROADS = "calculated"          # roads with speed_kmh and travel_time_min
FACILITIES = "facilities"     # 20 registry facilities (STATUS, TYPE, has_ambulance)
BOUNDARY = "chiradzulu_boundary"
POP_POINTS = "pop_points"     # WorldPop 100 m cells as points (field: pop)
SERVICE_LAYERS = [            # drawn largest first so the smallest ends on top
    ("func_60min", "60 min", "#f2c200"),
    ("func_30min", "30 min", "#ff8c00"),
    ("func_15min", "15 min", "#8b0000"),
]
COVERAGE_LAYERS = [("in_15min", "Within 15 min"),
                   ("in_30min", "Within 30 min"),
                   ("in_60min", "Within 60 min")]
CRS_ID = "EPSG:32736"
SETTINGS_KEY = "chiradzulu_referral/gpkg"
GROUP = "Chiradzulu Referral"


def make_icon():
    pm = QPixmap(32, 32)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor("#c62828"))
    p.setPen(Qt.NoPen)
    p.drawEllipse(1, 1, 30, 30)
    p.setPen(QPen(QColor("white"), 5))
    p.drawLine(16, 8, 16, 24)
    p.drawLine(8, 16, 24, 16)
    p.end()
    return QIcon(pm)


def default_gpkg():
    saved = QSettings().value(SETTINGS_KEY, "")
    here = os.path.dirname(__file__)
    home = os.path.expanduser("~")
    candidates = [
        saved,
        os.path.join(here, "data", "chiradzulu.gpkg"),
        os.path.join(home, "Desktop", "chiradzulu-health-referral", "data", "processed", "chiradzulu.gpkg"),
        os.path.join(home, "Desktop", "Group21", "data", "processed", "chiradzulu.gpkg"),
    ]
    for c in candidates:
        if c and os.path.exists(c):
            return c
    return ""


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def field_value(feat, name, default="n/a"):
    if feat.fields().indexFromName(name) < 0:
        return default
    v = feat[name]
    return default if v is None or str(v) == "NULL" else v


class ReferralPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.action = None
        self.dlg = None

    def initGui(self):
        self.action = QAction(make_icon(), "Chiradzulu Emergency Health Referral", self.iface.mainWindow())
        self.action.triggered.connect(self.run)
        self.iface.addToolBarIcon(self.action)
        self.iface.addPluginToMenu("&Chiradzulu Health Referral", self.action)

    def unload(self):
        self.iface.removePluginMenu("&Chiradzulu Health Referral", self.action)
        self.iface.removeToolBarIcon(self.action)
        if self.dlg:
            self.dlg.close()

    def run(self):
        if self.dlg is None:
            self.dlg = ReferralDialog(self.iface)
        self.dlg.show()
        self.dlg.raise_()
        self.dlg.activateWindow()


class ReferralDialog(QDialog):
    def __init__(self, iface):
        super().__init__(iface.mainWindow())
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self.crs = QgsCoordinateReferenceSystem(CRS_ID)
        self.patient = None
        self.tool = None
        self.setWindowTitle("Chiradzulu Emergency Health Referral and Route Optimization")
        self.resize(560, 560)
        self._build()

    # ------------------------------------------------------------ UI
    def _build(self):
        lay = QVBoxLayout(self)
        row = QHBoxLayout()
        row.addWidget(QLabel("GeoPackage:"))
        self.path_edit = QLineEdit(default_gpkg())
        row.addWidget(self.path_edit)
        b = QPushButton("Browse...")
        b.clicked.connect(self.browse)
        row.addWidget(b)
        lay.addLayout(row)

        tabs = QTabWidget()
        lay.addWidget(tabs)

        # Tab 1: emergency referral
        t1 = QWidget(); l1 = QVBoxLayout(t1)
        l1.addWidget(QLabel("For health workers and ambulance coordinators.\n"
                            "1) Pick the patient location on the map.  2) Find the best facility."))
        pick = QPushButton("1. Pick patient location on map")
        pick.clicked.connect(self.start_pick)
        l1.addWidget(pick)
        self.coord_lbl = QLabel("No location picked yet")
        l1.addWidget(self.coord_lbl)
        self.func_only = QCheckBox("Only functional facilities (STATUS = Functional)")
        self.func_only.setChecked(True)
        l1.addWidget(self.func_only)
        go = QPushButton("2. Find best facility and route")
        go.clicked.connect(self.find_best)
        l1.addWidget(go)
        self.result = QTextEdit(); self.result.setReadOnly(True)
        l1.addWidget(self.result)
        tabs.addTab(t1, "Emergency referral")

        # Tab 2: service areas
        t2 = QWidget(); l2 = QVBoxLayout(t2)
        l2.addWidget(QLabel("Network analysis: roads reachable from functional facilities\n"
                            "within 15, 30 and 60 minutes (stored in the GeoPackage)."))
        bd = QPushButton("Load base data (boundary, roads, facilities)")
        bd.clicked.connect(self.load_base)
        l2.addWidget(bd)
        sa = QPushButton("Show 15 / 30 / 60 minute service areas")
        sa.clicked.connect(self.show_service)
        l2.addWidget(sa)
        l2.addStretch()
        tabs.addTab(t2, "Service areas")

        # Tab 3: planner report
        t3 = QWidget(); l3 = QVBoxLayout(t3)
        l3.addWidget(QLabel("For district health planners: population within each travel-time band."))
        rp = QPushButton("Calculate accessibility")
        rp.clicked.connect(self.report)
        l3.addWidget(rp)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Band", "People", "% of district"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        l3.addWidget(self.table)
        self.note = QLabel("")
        self.note.setWordWrap(True)
        l3.addWidget(self.note)
        tabs.addTab(t3, "Planner report")

    # ------------------------------------------------------- helpers
    def browse(self):
        p, _ = QFileDialog.getOpenFileName(self, "Select chiradzulu.gpkg", "", "GeoPackage (*.gpkg)")
        if p:
            self.path_edit.setText(p)
            QSettings().setValue(SETTINGS_KEY, p)

    def gpkg(self):
        p = self.path_edit.text().strip()
        if not p or not os.path.exists(p):
            raise RuntimeError("GeoPackage not found. Click Browse and select chiradzulu.gpkg.")
        QSettings().setValue(SETTINGS_KEY, p)
        return p

    def load(self, name, display=None, subset=None):
        lyr = QgsVectorLayer("{}|layername={}".format(self.gpkg(), name), display or name, "ogr")
        if not lyr.isValid():
            raise RuntimeError("Layer '{}' not found in the GeoPackage.".format(name))
        if subset:
            lyr.setSubsetString(subset)
        return lyr

    def remove_named(self, names):
        for lyr in list(QgsProject.instance().mapLayers().values()):
            if lyr.name() in names:
                QgsProject.instance().removeMapLayer(lyr.id())

    def fail(self, e):
        QgsMessageLog.logMessage(str(e), "Chiradzulu Referral", Qgis.Critical)
        QMessageBox.warning(self, "Chiradzulu Referral", str(e))

    # ----------------------------------------------- tab 1: shortest path
    def start_pick(self):
        self.tool = QgsMapToolEmitPoint(self.canvas)
        self.tool.canvasClicked.connect(self.on_click)
        self.tool.deactivated.connect(self.show)
        self.canvas.setMapTool(self.tool)
        self.hide()
        self.iface.messageBar().pushMessage("Referral", "Click the patient location on the map.",
                                            level=Qgis.Info, duration=6)

    def on_click(self, point, button):
        xf = QgsCoordinateTransform(self.canvas.mapSettings().destinationCrs(), self.crs, QgsProject.instance())
        self.patient = xf.transform(QgsPointXY(point))
        self.coord_lbl.setText("Patient: {:.0f}, {:.0f} ({})".format(self.patient.x(), self.patient.y(), CRS_ID))
        self.canvas.unsetMapTool(self.tool)

    def find_best(self):
        try:
            if self.patient is None:
                raise RuntimeError("Pick the patient location on the map first.")
            import processing
            roads = self.load(ROADS, "roads")
            subset = "\"STATUS\" = 'Functional'" if self.func_only.isChecked() else None
            fac = self.load(FACILITIES, "Functional facilities" if subset else "All facilities", subset)
            if fac.featureCount() == 0:
                raise RuntimeError("No facilities match the filter.")
            params = {
                "INPUT": roads, "STRATEGY": 1, "DEFAULT_DIRECTION": 2,
                "SPEED_FIELD": "speed_kmh", "DEFAULT_SPEED": 20, "TOLERANCE": 5,
                "START_POINT": "{},{} [{}]".format(self.patient.x(), self.patient.y(), CRS_ID),
                "END_POINTS": fac, "OUTPUT": "TEMPORARY_OUTPUT"}
            out = processing.run("native:shortestpathpointtolayer", params)["OUTPUT"]
            if isinstance(out, str):
                out = QgsProject.instance().mapLayer(out) or QgsVectorLayer(out, "routes", "ogr")
            feats = [f for f in out.getFeatures() if f.geometry() and not f.geometry().isNull()]
            if not feats:
                raise RuntimeError("No route found. Pick a point closer to a road.")
            best = min(feats, key=lambda f: num(f["cost"]) or 1e9)
            minutes = num(best["cost"]) * 60.0
            name = field_value(best, "NAME")
            ftype = field_value(best, "TYPE")
            status = field_value(best, "STATUS")
            amb = field_value(best, "has_ambulance")
            ranked = sorted(feats, key=lambda f: num(f["cost"]))[:5]
            lines = "".join("<li>{} ({}) - {:.0f} min</li>".format(
                field_value(f, "NAME"), field_value(f, "TYPE"), num(f["cost"]) * 60) for f in ranked)
            self.result.setHtml(
                "<h3>Recommended: {}</h3><p>Type: {}<br>Status: {}<br>Ambulance base: {}<br>"
                "<b>Estimated travel time: {:.0f} min</b> by road</p>"
                "<p>Nearest options:</p><ol>{}</ol>"
                "<p><i>Speeds are assumed by road type. Status comes from the 2023 MoH registry.</i></p>".format(
                    name, ftype, status, amb, minutes, lines))
            self.draw_route(best, name, minutes)
        except Exception as e:
            self.fail(e)

    def draw_route(self, best, name, minutes):
        self.remove_named(["Best route", "Patient"])
        geom = best.geometry()
        rl = QgsVectorLayer("{}?crs={}&field=facility:string&field=minutes:double".format(
            QgsWkbTypes.displayString(geom.wkbType()), CRS_ID), "Best route", "memory")
        f = QgsFeature(rl.fields()); f.setGeometry(geom); f.setAttributes([str(name), round(minutes, 1)])
        rl.dataProvider().addFeatures([f]); rl.updateExtents()
        rl.setRenderer(QgsSingleSymbolRenderer(QgsLineSymbol.createSimple({"color": "#e53935", "width": "1.4"})))
        pl = QgsVectorLayer("Point?crs={}&field=label:string".format(CRS_ID), "Patient", "memory")
        pf = QgsFeature(pl.fields()); pf.setGeometry(QgsGeometry.fromPointXY(self.patient)); pf.setAttributes(["patient"])
        pl.dataProvider().addFeatures([pf])
        pl.setRenderer(QgsSingleSymbolRenderer(QgsMarkerSymbol.createSimple(
            {"name": "circle", "color": "#1e88e5", "size": "4", "outline_color": "white"})))
        QgsProject.instance().addMapLayer(pl)
        QgsProject.instance().addMapLayer(rl)
        ext = rl.extent(); ext.scale(1.3)
        self.canvas.setExtent(self.transform_extent(ext))
        self.canvas.refresh()

    def transform_extent(self, ext):
        xf = QgsCoordinateTransform(self.crs, self.canvas.mapSettings().destinationCrs(), QgsProject.instance())
        return xf.transformBoundingBox(ext)

    # --------------------------------------------- tab 2: service areas
    def load_base(self):
        try:
            self.remove_named(["Roads", "Boundary", "Facilities"])
            roads = self.load(ROADS, "Roads")
            roads.setRenderer(QgsSingleSymbolRenderer(QgsLineSymbol.createSimple({"color": "#aaaaaa", "width": "0.2"})))
            bound = self.load(BOUNDARY, "Boundary")
            bound.setRenderer(QgsSingleSymbolRenderer(QgsFillSymbol.createSimple(
                {"color": "0,0,0,0", "outline_color": "#000000", "outline_width": "0.7"})))
            fac = self.load(FACILITIES, "Facilities")
            fac.setRenderer(QgsSingleSymbolRenderer(QgsMarkerSymbol.createSimple(
                {"name": "circle", "color": "#6a1b9a", "size": "3"})))
            for l in (roads, bound, fac):
                QgsProject.instance().addMapLayer(l)
            self.canvas.setExtent(self.transform_extent(bound.extent()))
            self.canvas.refresh()
        except Exception as e:
            self.fail(e)

    def show_service(self):
        try:
            self.remove_named(["Service area " + s[1] for s in SERVICE_LAYERS])
            for name, label, color in SERVICE_LAYERS:
                lyr = self.load(name, "Service area " + label)
                lyr.setRenderer(QgsSingleSymbolRenderer(QgsLineSymbol.createSimple({"color": color, "width": "0.5"})))
                QgsProject.instance().addMapLayer(lyr)
            self.canvas.refresh()
        except Exception as e:
            self.fail(e)

    # ------------------------------------------ tab 3: accessibility report
    def sum_pop(self, name):
        lyr = self.load(name)
        req = QgsFeatureRequest().setFlags(QgsFeatureRequest.NoGeometry).setSubsetOfAttributes(["pop"], lyr.fields())
        return sum(num(f["pop"]) for f in lyr.getFeatures(req))

    def report(self):
        try:
            total = self.sum_pop(POP_POINTS)
            rows = [(label, self.sum_pop(name)) for name, label in COVERAGE_LAYERS]
            rows.append(("Not reached in 60 min", total - rows[-1][1]))
            rows.append(("District total", total))
            self.table.setRowCount(len(rows))
            for i, (label, val) in enumerate(rows):
                pct = 100.0 * val / total if total else 0
                for j, text in enumerate((label, "{:,.0f}".format(val), "{:.1f}%".format(pct))):
                    self.table.setItem(i, j, QTableWidgetItem(text))
            self.note.setText("Population = WorldPop 2025 (100 m) cells within 500 m of roads reachable from "
                              "functional facilities. Only {} of the registered facilities are marked Functional "
                              "in the 2023 MoH registry.".format(self.count_functional()))
        except Exception as e:
            self.fail(e)

    def count_functional(self):
        try:
            return self.load(FACILITIES, "f", "\"STATUS\" = 'Functional'").featureCount()
        except Exception:
            return "?"

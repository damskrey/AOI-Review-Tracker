import json
import os

from qgis.PyQt.QtCore import Qt, QPointF, QMetaType, QVariant
from qgis.PyQt.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF
from qgis.PyQt.QtWidgets import (
    QAction, QCheckBox, QDockWidget, QDoubleSpinBox, QFileDialog, QFormLayout,
    QComboBox, QDialog, QDialogButtonBox, QLineEdit, QListWidget,
    QListWidgetItem, QScrollArea,
    QSpinBox, QHBoxLayout, QLabel, QMessageBox, QPushButton, QVBoxLayout, QWidget)
from qgis.core import (
    Qgis, QgsCategorizedSymbolRenderer, QgsCoordinateReferenceSystem,
    QgsCoordinateTransform, QgsFeature, QgsField, QgsFillSymbol, QgsGeometry,
    QgsProject, QgsRectangle, QgsRendererCategory, QgsVectorFileWriter,
    QgsVectorLayer)
from qgis.gui import QgsMapLayerComboBox, QgsRubberBand

# status: (label, RGB color, map alpha)
STATUS = {
    "belum": ("Not reviewed", (150, 150, 150), 0),
    "aman": ("OK", (46, 160, 67), 50),
    "perbaikan": ("Needs fix", (220, 50, 47), 60),
    "ragu": ("Unsure / skipped", (240, 180, 0), 60),
}
MAX_CELLS = 20000
BLUE = (0, 110, 220)


class MiniMap(QWidget):
    def __init__(self, panel):
        super().__init__()
        self.panel = panel
        self.setMinimumHeight(260)
        self.setToolTip("Scroll to zoom, drag to pan, click a cell to open it")
        self.reset_view()

    def reset_view(self):
        self.zoom, self.center, self.press = 1.0, None, None
        self.update()

    def _frame(self):
        ext = self.panel.extent
        s = min((self.width() - 10) / ext.width(),
                (self.height() - 10) / ext.height()) * self.zoom
        cx, cy = self.center or (ext.center().x(), ext.center().y())
        ox = self.width() / 2 - (cx - ext.xMinimum()) * s
        oy = self.height() / 2 - (ext.yMaximum() - cy) * s
        return ext, s, ox, oy

    def _map_point(self, x, y):
        ext, s, ox, oy = self._frame()
        return ext.xMinimum() + (x - ox) / s, ext.yMaximum() - (y - oy) / s

    def zoom_by(self, factor, pos=None):
        if not self.panel.cells:
            return
        x = pos.x() if pos else self.width() / 2
        y = pos.y() if pos else self.height() / 2
        before = self._map_point(x, y)
        self.zoom = max(1.0, min(40.0, self.zoom * factor))
        if self.zoom == 1.0:
            return self.reset_view()
        # keep the point under the cursor in place
        _ext, s, _ox, _oy = self._frame()
        self.center = (before[0] - (x - self.width() / 2) / s,
                       before[1] + (y - self.height() / 2) / s)
        self.update()

    def follow(self, rect):
        """Recenter when the active cell is outside the zoomed view."""
        if self.zoom == 1.0:
            return
        left, top = self._map_point(0, 0)
        right, bottom = self._map_point(self.width(), self.height())
        if not (left <= rect.xMinimum() and rect.xMaximum() <= right
                and bottom <= rect.yMinimum() and rect.yMaximum() <= top):
            self.center = (rect.center().x(), rect.center().y())

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(255, 255, 255))
        panel = self.panel
        if not panel.cells:
            return
        ext, s, ox, oy = self._frame()

        def rect(r):
            x = int(ox + (r.xMinimum() - ext.xMinimum()) * s)
            y = int(oy + (ext.yMaximum() - r.yMaximum()) * s)
            return x, y, max(1, int(r.width() * s)), max(1, int(r.height() * s))

        for i, c in enumerate(panel.cells):
            rgb = STATUS[c["status"]][1]
            alpha = 60 if c["status"] == "belum" else 220
            p.fillRect(*rect(c["rect"]), QColor(*rgb, alpha))
            p.setPen(QColor(120, 120, 120))
            p.drawRect(*rect(c["rect"]))
        p.setPen(QPen(QColor(130, 0, 180), 2))
        for ring in panel.rings:
            p.drawPolyline(QPolygonF([
                QPointF(ox + (pt.x() - ext.xMinimum()) * s,
                        oy + (ext.yMaximum() - pt.y()) * s) for pt in ring]))
        if panel.current is not None:
            p.setPen(QPen(QColor(0, 0, 0), 3))
            p.drawRect(*rect(panel.cells[panel.current]["rect"]))
        view = panel.view_rect()
        if view is not None:
            p.setPen(QPen(QColor(0, 90, 255), 2, Qt.PenStyle.DashLine))
            p.drawRect(*rect(view))

    def _pos(self, event):
        return event.position() if hasattr(event, "position") else event.localPos()

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if delta:
            self.zoom_by(1.25 ** (delta / 120), self._pos(event))
        event.accept()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.panel.cells:
            pos = self._pos(event)
            self.press = [pos.x(), pos.y(), False]  # x, y, dragged

    def mouseMoveEvent(self, event):
        if not self.press:
            return
        pos = self._pos(event)
        dx, dy = pos.x() - self.press[0], pos.y() - self.press[1]
        if not self.press[2] and abs(dx) + abs(dy) < 5:
            return
        _ext, s, _ox, _oy = self._frame()
        cx, cy = self._map_point(self.width() / 2, self.height() / 2)
        self.center = (cx - dx / s, cy + dy / s)
        self.press = [pos.x(), pos.y(), True]
        self.update()

    def mouseReleaseEvent(self, event):
        press, self.press = self.press, None
        if not press or press[2] or not self.panel.cells:
            return
        x, y = self._map_point(press[0], press[1])
        for i, c in enumerate(self.panel.cells):
            r = c["rect"]
            if (r.xMinimum() <= x <= r.xMaximum()
                    and r.yMinimum() <= y <= r.yMaximum()):
                self.panel.go_to(i)
                return


def string_field(name):
    try:
        return QgsField(name, QMetaType.Type.QString)
    except TypeError:  # older QGIS
        return QgsField(name, QVariant.String)


class ThemeDialog(QDialog):
    def __init__(self, parent, name, layers, selected):
        super().__init__(parent)
        self.setWindowTitle("Category settings")
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Category name"))
        self.name = QLineEdit(name)
        layout.addWidget(self.name)
        layout.addWidget(QLabel("Linked layers (optional)"))
        self.list = QListWidget()
        for layer in layers:
            item = QListWidgetItem(layer.name())
            item.setData(Qt.ItemDataRole.UserRole, layer.id())
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if layer.id() in selected
                               else Qt.CheckState.Unchecked)
            self.list.addItem(item)
        layout.addWidget(self.list)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def checked(self):
        items = [self.list.item(i) for i in range(self.list.count())]
        return [{"id": i.data(Qt.ItemDataRole.UserRole), "name": i.text()}
                for i in items if i.checkState() == Qt.CheckState.Checked]


class ReviewPanel(QWidget):
    def __init__(self, iface):
        super().__init__()
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self.grid = None
        self.cfg = None
        self.cells = []
        self.rings = []
        self.current = None
        self.extent = None
        self.band = QgsRubberBand(self.canvas, Qgis.GeometryType.Polygon)
        self.band.setStrokeColor(QColor(0, 90, 255))
        self.band.setFillColor(QColor(0, 0, 0, 0))
        self.band.setWidth(3)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.aoi = QgsMapLayerComboBox()
        self.aoi.setFilters(Qgis.LayerFilter.PolygonLayer)
        form.addRow("AOI layer", self.aoi)
        self.mode = QComboBox()
        self.mode.addItems(["Cell size (m)", "Grid count (columns × rows)"])
        form.addRow("Grid by", self.mode)
        self.w, self.h = QDoubleSpinBox(), QDoubleSpinBox()
        for label, box in (("Cell width (m)", self.w), ("Cell height (m)", self.h)):
            box.setRange(10, 100000)
            box.setValue(200)
            form.addRow(label, box)
        self.ncols, self.nrows = QSpinBox(), QSpinBox()
        for label, box in (("Columns", self.ncols), ("Rows", self.nrows)):
            box.setRange(1, 500)
            box.setValue(5)
            box.setEnabled(False)
            form.addRow(label, box)
        layout.addLayout(form)
        self.preview_band = QgsRubberBand(self.canvas, Qgis.GeometryType.Polygon)
        self.preview_band.setStrokeColor(QColor(255, 110, 0))
        self.preview_band.setFillColor(QColor(0, 0, 0, 0))
        self.preview_band.setWidth(2)
        self.preview = QCheckBox("Preview grid on map")
        layout.addWidget(self.preview)
        self.preview_info = QLabel("")
        layout.addWidget(self.preview_info)
        self.preview.toggled.connect(self.update_preview)
        self.w.valueChanged.connect(self.update_preview)
        self.h.valueChanged.connect(self.update_preview)
        self.aoi.layerChanged.connect(self.update_preview)
        self.ncols.valueChanged.connect(self.update_preview)
        self.nrows.valueChanged.connect(self.update_preview)
        self.mode.currentIndexChanged.connect(self.switch_mode)
        self._button(layout, "Use current view size", self.use_view_size)
        row = self._row(layout)
        self._button(row, "New grid", self.create_grid)
        self._button(row, "Open grid", self.open_grid)

        self.themes = QComboBox()
        self.themes.currentIndexChanged.connect(self.switch_theme)
        layout.addWidget(self.themes)
        row = self._row(layout)
        self._button(row, "Add category", self.add_theme)
        self._button(row, "Edit category", self.edit_theme)
        row = self._row(layout)
        self._button(row, "Apply category layers", self.apply_layers)
        self._button(row, "Reset category", self.reset_theme)

        self.mini = MiniMap(self)
        layout.addWidget(self.mini, 1)
        row = self._row(layout)
        self._button(row, "Zoom in", lambda: self.mini.zoom_by(1.5))
        self._button(row, "Zoom out", lambda: self.mini.zoom_by(1 / 1.5))
        self._button(row, "Fit", self.mini.reset_view)
        self.info = QLabel("No grid loaded")
        layout.addWidget(self.info)

        row = self._row(layout)
        self._button(row, "OK", lambda: self.mark("aman"), STATUS["aman"][1], "✓")
        self._button(row, "Fix", lambda: self.mark("perbaikan"), STATUS["perbaikan"][1], "✕")
        self._button(row, "Unsure", lambda: self.mark("ragu"), STATUS["ragu"][1], "?")
        row = self._row(layout)
        self._button(row, "Previous", lambda: self.step(-1), BLUE, "◀")
        self._button(row, "Current cell", self.zoom_current, BLUE, "◎")
        self._button(row, "Next", lambda: self.step(1), BLUE, "▶")
        self._button(layout, "Reset this cell", lambda: self.mark("belum", False), STATUS["belum"][1], "↺")
        self.show_colors = QCheckBox("Show status colors on map")
        self.show_colors.setChecked(True)
        self.show_colors.toggled.connect(self.toggle_colors)
        layout.addWidget(self.show_colors)
        self.canvas.extentsChanged.connect(self.mini.update)

    def _row(self, layout):
        row = QHBoxLayout()
        layout.addLayout(row)
        return row

    def _button(self, layout, text, slot, rgb=None, symbol=None):
        if rgb is None:  # plain button without icon
            b = QPushButton(text)
            b.clicked.connect(lambda _=False: slot())
            layout.addWidget(b)
            return
        pix = QPixmap(32, 32)
        pix.fill(QColor(0, 0, 0, 0))
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(*rgb))
        p.drawEllipse(1, 1, 30, 30)
        font = p.font()
        font.setPixelSize(20)
        font.setBold(True)
        p.setFont(font)
        p.setPen(QColor(255, 255, 255))
        p.drawText(pix.rect(), Qt.AlignmentFlag.AlignCenter, symbol)
        p.end()
        b = QPushButton(QIcon(pix), text)
        b.clicked.connect(lambda _=False: slot())
        layout.addWidget(b)

    def warn(self, text):
        QMessageBox.warning(self, "AOI Review Tracker", text)

    def _transform(self, src, dst):
        return QgsCoordinateTransform(src, dst, QgsProject.instance())

    def metric_crs(self, layer):
        crs = layer.crs()
        if not crs.isGeographic() and crs.mapUnits() == Qgis.DistanceUnit.Meters:
            return crs
        wgs = QgsCoordinateReferenceSystem("EPSG:4326")
        c = self._transform(crs, wgs).transformBoundingBox(layer.extent()).center()
        zone = int((c.x() + 180) // 6) + 1
        return QgsCoordinateReferenceSystem(f"EPSG:{(32600 if c.y() >= 0 else 32700) + zone}")

    def switch_mode(self, index):
        for box in (self.w, self.h):
            box.setEnabled(index == 0)
        for box in (self.ncols, self.nrows):
            box.setEnabled(index == 1)
        self.update_preview()

    def use_view_size(self):
        layer = self.aoi.currentLayer()
        if not layer:
            return self.warn("Select an AOI layer first.")
        r = self._transform(self.canvas.mapSettings().destinationCrs(),
                            self.metric_crs(layer)).transformBoundingBox(self.canvas.extent())
        self.mode.setCurrentIndex(0)
        self.w.setValue(r.width())
        self.h.setValue(r.height())

    def build_cells(self, layer):
        if not layer:
            raise ValueError("Select an AOI layer first.")
        crs = self.metric_crs(layer)
        tr = self._transform(layer.crs(), crs)
        geoms = []
        for f in layer.getFeatures():
            g = QgsGeometry(f.geometry())
            if not g.isEmpty():
                g.transform(tr)
                geoms.append(g.makeValid())
        if not geoms:
            raise ValueError("The AOI layer is empty.")
        aoi = QgsGeometry.unaryUnion(geoms)
        box = aoi.boundingBox()
        if self.mode.currentIndex() == 1:  # fixed number of columns and rows
            cols, rows = self.ncols.value(), self.nrows.value()
            w, h = box.width() / cols, box.height() / rows
        else:
            w, h = self.w.value(), self.h.value()
            cols = int(box.width() // w) + (1 if box.width() % w > 1e-6 else 0)
            rows = int(box.height() // h) + (1 if box.height() % h > 1e-6 else 0)
        if cols * rows > MAX_CELLS:
            raise ValueError(f"Too many cells ({cols * rows}). Increase the cell size.")
        engine = QgsGeometry.createGeometryEngine(aoi.constGet())
        engine.prepareGeometry()
        cells = []
        for row in range(rows):
            top = box.yMaximum() - row * h
            order = range(cols) if row % 2 == 0 else range(cols - 1, -1, -1)
            for col in order:
                left = box.xMinimum() + col * w
                cell = QgsGeometry.fromRect(QgsRectangle(left, top - h, left + w, top))
                # skip cells that only touch the AOI edge
                if engine.intersects(cell.constGet()) and cell.intersection(aoi).area() > 0.01:
                    cells.append(cell)
        return crs, aoi, cells

    def update_preview(self, *_):
        self.preview_band.reset(Qgis.GeometryType.Polygon)
        self.preview_info.setText("")
        if not self.preview.isChecked():
            return
        try:
            crs, _aoi, cells = self.build_cells(self.aoi.currentLayer())
        except ValueError as e:
            return self.preview_info.setText(str(e))
        size = cells[0].boundingBox()
        self.preview_info.setText(f"{len(cells)} cells of {size.width():.0f} × {size.height():.0f} m")
        if len(cells) > 3000:
            return self.preview_info.setText(f"{len(cells)} cells (too many to draw)")
        geom = QgsGeometry.collectGeometry(cells)
        geom.transform(self._transform(crs, self.canvas.mapSettings().destinationCrs()))
        self.preview_band.setToGeometry(geom, None)

    def create_grid(self):
        layer = self.aoi.currentLayer()
        try:
            crs, aoi, cells = self.build_cells(layer)
        except ValueError as e:
            return self.warn(str(e))
        path, _ = QFileDialog.getSaveFileName(self, "Save review progress", "", "GeoPackage (*.gpkg)")
        if not path:
            return
        if not path.lower().endswith(".gpkg"):
            path += ".gpkg"

        mem = QgsVectorLayer("Polygon?field=no:integer&field=status:string(12)", "grid", "memory")
        mem.setCrs(crs)
        feats = []
        for cell in cells:
            f = QgsFeature(mem.fields())
            f.setGeometry(cell)
            f.setAttributes([len(feats) + 1, "belum"])
            feats.append(f)
        mem.dataProvider().addFeatures(feats)

        # remove loaded layers that use the same file
        for lyr in list(QgsProject.instance().mapLayers().values()):
            if lyr.source().split("|")[0] == path:
                QgsProject.instance().removeMapLayer(lyr.id())
        opts = QgsVectorFileWriter.SaveVectorOptions()
        opts.driverName = "GPKG"
        opts.layerName = "grid"
        res = QgsVectorFileWriter.writeAsVectorFormatV3(
            mem, path, QgsProject.instance().transformContext(), opts)
        if res[0] != QgsVectorFileWriter.WriterError.NoError:
            return self.warn(f"Failed to save: {res[1]}")
        outline = QgsVectorLayer("MultiPolygon", "aoi", "memory")
        outline.setCrs(crs)
        f = QgsFeature()
        shape = QgsGeometry(aoi)
        shape.convertToMultiType()
        f.setGeometry(shape)
        outline.dataProvider().addFeatures([f])
        opts.layerName = "aoi"
        opts.actionOnExistingFile = QgsVectorFileWriter.ActionOnExistingFile.CreateOrOverwriteLayer
        res = QgsVectorFileWriter.writeAsVectorFormatV3(
            outline, path, QgsProject.instance().transformContext(), opts)
        if res[0] != QgsVectorFileWriter.WriterError.NoError:
            self.warn(f"Failed to save AOI boundary: {res[1]}")
        self.preview.setChecked(False)
        self.load(path)

    def read_rings(self, path):
        src = QgsVectorLayer(f"{path}|layername=aoi", "aoi", "ogr")
        if not src.isValid():  # older grid: fall back to the selected AOI layer
            src = self.aoi.currentLayer()
        if not src:
            return []
        tr = self._transform(src.crs(), self.grid.crs())
        rings = []
        for f in src.getFeatures():
            g = QgsGeometry(f.geometry())
            g.transform(tr)
            for part in g.asGeometryCollection():
                rings.extend(part.asPolygon())
        return rings

    def open_grid(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open review progress", "", "GeoPackage (*.gpkg)")
        if path:
            self.load(path)

    def load(self, path):
        layer = next((lyr for lyr in QgsProject.instance().mapLayers().values()
                      if lyr.source().split("|")[0] == path), None)
        if layer is None:
            layer = QgsVectorLayer(f"{path}|layername=grid", "Review grid", "ogr")
        if not layer.isValid() or layer.fields().indexOf("status") < 0 or layer.fields().indexOf("no") < 0:
            return self.warn("This file is not a review grid.")
        self.release()
        if not QgsProject.instance().mapLayer(layer.id()):
            QgsProject.instance().addMapLayer(layer)
        self.grid = layer
        layer.willBeDeleted.connect(self.clear)
        if layer.fields().indexOf("themes_cfg") < 0:
            layer.dataProvider().addAttributes([string_field("themes_cfg")])
            layer.updateFields()
        feats = sorted(layer.getFeatures(), key=lambda f: f["no"])
        if not feats:
            return self.warn("The grid is empty.")
        try:
            self.cfg = json.loads(str(feats[0]["themes_cfg"]))
        except ValueError:
            self.cfg = {"active": 0, "themes": [
                {"name": "Category 1", "field": "status", "layers": [], "last": None}]}
        for f in feats:
            st = {}
            for t in self.cfg["themes"]:
                value = f[t["field"]]
                st[t["field"]] = value if value in STATUS else "belum"
            self.cells.append({"fid": f.id(), "st": st, "rect": f.geometry().boundingBox()})
        self.extent = QgsRectangle(self.cells[0]["rect"])
        for c in self.cells:
            self.extent.combineExtentWith(c["rect"])
        self.rings = self.read_rings(path)
        self.save_cfg()
        self.fill_themes()
        self.toggle_colors(self.show_colors.isChecked())
        self.show_theme()

    def theme(self):
        return self.cfg["themes"][self.cfg["active"]]

    def save_cfg(self):
        idx = self.grid.fields().indexOf("themes_cfg")
        self.grid.dataProvider().changeAttributeValues(
            {self.cells[0]["fid"]: {idx: json.dumps(self.cfg)}})

    def fill_themes(self):
        self.themes.blockSignals(True)
        self.themes.clear()
        self.themes.addItems([t["name"] for t in self.cfg["themes"]])
        self.themes.setCurrentIndex(self.cfg["active"])
        self.themes.blockSignals(False)

    def style(self):
        cats = []
        for key, (label, (r, g, b), a) in STATUS.items():
            sym = QgsFillSymbol.createSimple({
                "color": f"{r},{g},{b},{a}", "outline_color": "90,90,90,180",
                "outline_width": "0.2"})
            cats.append(QgsRendererCategory(key, sym, label))
            if key == "belum":  # theme fields added later start empty
                cats.append(QgsRendererCategory("", sym.clone(), ""))
        self.grid.setRenderer(QgsCategorizedSymbolRenderer(self.theme()["field"], cats))
        self.grid.triggerRepaint()

    def show_theme(self):
        field = self.theme()["field"]
        for c in self.cells:
            c["status"] = c["st"][field]
        self.style()
        self.apply_layers()
        last = self.theme()["last"]
        if last is None or not 0 <= last < len(self.cells):
            last = next((i for i, c in enumerate(self.cells) if c["status"] == "belum"), 0)
        self.go_to(last)

    def switch_theme(self, i):
        if self.grid is None or i < 0:
            return
        self.theme()["last"] = self.current
        self.cfg["active"] = i
        self.save_cfg()
        self.show_theme()

    def resolve(self, link):
        project = QgsProject.instance()
        layer = project.mapLayer(link["id"])
        if layer is None:  # layer was reloaded: match by name
            found = project.mapLayersByName(link["name"])
            layer = found[0] if found else None
            if layer:
                link["id"] = layer.id()
        return layer

    def apply_layers(self):
        if self.grid is None:
            return
        active = [self.resolve(lyr) for lyr in self.theme()["layers"]]
        if not active:  # no linked layers: leave visibility to the user
            return
        active_ids = {lyr.id() for lyr in active if lyr}
        root = QgsProject.instance().layerTreeRoot()
        for t in self.cfg["themes"]:
            for link in t["layers"]:
                layer = self.resolve(link)
                node = root.findLayer(layer.id()) if layer else None
                if node is None:
                    continue
                if layer.id() in active_ids:
                    node.setItemVisibilityCheckedParentRecursive(True)
                else:
                    node.setItemVisibilityChecked(False)

    def theme_dialog(self, name, links):
        layers = [lyr for lyr in QgsProject.instance().mapLayers().values() if lyr.id() != self.grid.id()]
        selected = {lyr.id() for lyr in map(self.resolve, links) if lyr}
        dlg = ThemeDialog(self, name, layers, selected)
        if not dlg.exec():
            return None
        missing = [lyr for lyr in links if self.resolve(lyr) is None]
        return dlg.name.text().strip() or name, dlg.checked() + missing

    def add_theme(self):
        if self.grid is None:
            return self.warn("Create or open a grid first.")
        result = self.theme_dialog(f"Category {len(self.cfg['themes']) + 1}", [])
        if not result:
            return
        n = 2
        while self.grid.fields().indexOf(f"status_{n}") >= 0:
            n += 1
        field = f"status_{n}"
        if not self.grid.dataProvider().addAttributes([string_field(field)]):
            return self.warn("Failed to add the category.")
        self.grid.updateFields()
        for c in self.cells:
            c["st"][field] = "belum"
        idx = self.grid.fields().indexOf(field)
        self.grid.dataProvider().changeAttributeValues(
            {c["fid"]: {idx: "belum"} for c in self.cells})
        self.cfg["themes"].append(
            {"name": result[0], "field": field, "layers": result[1], "last": None})
        self.save_cfg()
        self.fill_themes()
        self.themes.setCurrentIndex(len(self.cfg["themes"]) - 1)

    def edit_theme(self):
        if self.grid is None:
            return self.warn("Create or open a grid first.")
        t = self.theme()
        result = self.theme_dialog(t["name"], t["layers"])
        if result:
            t["name"], t["layers"] = result
            self.save_cfg()
            self.fill_themes()
            self.apply_layers()
            self.refresh_info()

    def reset_theme(self):
        if self.grid is None:
            return
        buttons = QMessageBox.StandardButton
        if QMessageBox.question(self, "AOI Review Tracker",
                                f"Reset all cells for '{self.theme()['name']}'?",
                                buttons.Yes | buttons.No) != buttons.Yes:
            return
        field = self.theme()["field"]
        idx = self.grid.fields().indexOf(field)
        if not self.grid.dataProvider().changeAttributeValues(
                {c["fid"]: {idx: "belum"} for c in self.cells}):
            return self.warn("Failed to save status.")
        for c in self.cells:
            c["st"][field] = "belum"
        self.theme()["last"] = None
        self.save_cfg()
        self.show_theme()

    def release(self):
        if self.grid is not None:
            self.grid.willBeDeleted.disconnect(self.clear)
        self.clear()

    def clear(self):
        self.grid, self.cells, self.current = None, [], None
        self.cfg = None
        self.mini.reset_view()
        self.themes.blockSignals(True)
        self.themes.clear()
        self.themes.blockSignals(False)
        self.rings = []
        self.band.reset(Qgis.GeometryType.Polygon)
        self.info.setText("No grid loaded")
        self.mini.update()

    def view_rect(self):
        if self.grid is None:
            return None
        try:
            return self._transform(self.canvas.mapSettings().destinationCrs(),
                                   self.grid.crs()).transformBoundingBox(self.canvas.extent())
        except Exception:
            return None

    def go_to(self, i):
        self.current = i
        self.mini.follow(self.cells[i]["rect"])
        self.zoom_current()
        self.refresh_info()

    def step(self, d):
        if self.cells:
            self.go_to(max(0, min(len(self.cells) - 1, self.current + d)))

    def zoom_current(self):
        if not self.cells:
            return
        geom = QgsGeometry.fromRect(self.cells[self.current]["rect"])
        geom.transform(self._transform(self.grid.crs(), self.canvas.mapSettings().destinationCrs()))
        self.band.setToGeometry(geom, None)
        r = geom.boundingBox()
        r.scale(1.08)
        self.canvas.setExtent(r)
        self.canvas.refresh()

    def mark(self, status, advance=True):
        if not self.cells:
            return
        cell = self.cells[self.current]
        idx = self.grid.fields().indexOf(self.theme()["field"])
        if not self.grid.dataProvider().changeAttributeValues({cell["fid"]: {idx: status}}):
            return self.warn("Failed to save status.")
        cell["status"] = cell["st"][self.theme()["field"]] = status
        self.theme()["last"] = self.current
        self.save_cfg()
        self.grid.triggerRepaint()
        self.refresh_info()
        if not advance:
            return
        n = len(self.cells)
        for k in range(1, n):
            j = (self.current + k) % n
            if self.cells[j]["status"] == "belum":
                return self.go_to(j)
        if all(c["status"] != "belum" for c in self.cells):
            QMessageBox.information(self, "AOI Review Tracker", "All cells have been marked.")

    def refresh_info(self):
        count = {k: sum(c["status"] == k for c in self.cells) for k in STATUS}
        n = len(self.cells)
        done = n - count["belum"]
        self.info.setText(
            f"Cell {self.current + 1} / {n}: {STATUS[self.cells[self.current]['status']][0]}\n"
            f"Marked: {done} ({done * 100 // n}%)\n"
            f"OK {count['aman']} · Fix {count['perbaikan']} · Unsure {count['ragu']}")
        lines = [self.info.text(), "", "All categories:"]
        for t in self.cfg["themes"]:
            marked = sum(c["st"][t["field"]] != "belum" for c in self.cells)
            lines.append(f"{t['name']}: {marked * 100 // n}%")
        missing = [lyr["name"] for lyr in self.theme()["layers"] if self.resolve(lyr) is None]
        if missing:
            lines.append("Layer not found: " + ", ".join(missing))
        self.info.setText("\n".join(lines))
        self.mini.update()

    def toggle_colors(self, on):
        if self.grid is None:
            return
        node = QgsProject.instance().layerTreeRoot().findLayer(self.grid.id())
        if node:
            node.setItemVisibilityChecked(on)


class AoiReviewPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.dock = None

    def initGui(self):
        icon = QIcon(os.path.join(os.path.dirname(__file__), "icon.svg"))
        self.action = QAction(icon, "AOI Review Tracker", self.iface.mainWindow())
        self.action.triggered.connect(self.show)
        self.iface.addToolBarIcon(self.action)
        self.iface.addPluginToMenu("AOI Review Tracker", self.action)

    def show(self):
        if self.dock is None:
            win = self.iface.mainWindow()
            self.panel = ReviewPanel(self.iface)
            self.dock = QDockWidget("AOI Review Tracker", win)
            self.dock.setObjectName("AoiReviewDock")
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(self.panel)
            self.dock.setWidget(scroll)
            self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)
        self.dock.show()

    def unload(self):
        if self.dock is not None:
            self.panel.canvas.extentsChanged.disconnect(self.panel.mini.update)
            self.panel.release()
            self.panel.canvas.scene().removeItem(self.panel.preview_band)
            self.panel.canvas.scene().removeItem(self.panel.band)
            self.iface.removeDockWidget(self.dock)
            self.dock.deleteLater()
        self.iface.removeToolBarIcon(self.action)
        self.iface.removePluginMenu("AOI Review Tracker", self.action)

# SPDX-License-Identifier: LGPL-2.1-or-later
"""Task editor for simulation sequences, material definitions and CFSdat filter graphs."""

from pathlib import Path

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui

from femviewprovider.view_base_femobject import VPBaseFemObject
from . import document, runner, schema

tr = App.Qt.translate


class XmlTree(QtGui.QWidget):
    def __init__(self, panel, guided):
        super().__init__()
        self.panel = panel
        self.guided = guided
        layout = QtGui.QVBoxLayout(self)
        self.tree = QtGui.QTreeWidget()
        self.tree.setHeaderLabels([tr("FEM", "Setting"), tr("FEM", "Value")])
        self.tree.setAlternatingRowColors(True)
        self.tree.itemDoubleClicked.connect(lambda *_: self.edit())
        layout.addWidget(self.tree)
        buttons = QtGui.QHBoxLayout()
        layout.addLayout(buttons)
        for label, action in (
            ("Element", self.add_element),
            ("Attribute", self.add_attribute),
            ("Edit", self.edit),
            ("Remove", self.remove),
        ):
            self.panel.button(buttons, label, action)
        self.items = {}

    def append(self, parent, node, kind):
        if not isinstance(node.tag, str):
            return
        name = schema.local(node)
        text = (node.text or "").strip()
        caption = node.get("name") or node.get("id") or node.get("type") or text
        item = QtGui.QTreeWidgetItem(parent, [name, caption])
        self.items[id(item)] = (item, node, kind, None)
        for key, value in node.attrib.items():
            row = QtGui.QTreeWidgetItem(item, ["@" + schema.ET.QName(key).localname, value])
            self.items[id(row)] = (row, node, kind, key)
        for child in node:
            self.append(item, child, kind)

    def refresh(self):
        self.items.clear()
        self.tree.clear()
        roots = self.panel.roots
        if not self.guided:
            for kind, root in roots.items():
                self.append(self.tree, root, kind)
            self.tree.expandToDepth(0)
            return
        if "CFSdat" in roots:
            pipeline = roots["CFSdat"].find(document.SIM + "pipeline")
            if pipeline is not None:
                self.append(self.tree, pipeline, "CFSdat")
            self.tree.expandToDepth(1)
            return
        sim = roots["Simulation"]
        ns = {"s": document.SIM[1:-1]}
        sections = (
            ("Geometry and material assignments", "./s:domain"),
            ("Analysis and inverse source settings", "./s:sequenceStep/s:analysis"),
            ("Field regions", "./s:sequenceStep/s:pdeList/*/s:regionList"),
            ("Boundary and interface conditions", "//s:bcsAndLoads | //s:couplingList"),
            ("Outputs", "//s:storeResults | ./s:fileFormats/s:output"),
        )
        for title, xpath in sections:
            parent = QtGui.QTreeWidgetItem(self.tree, [tr("FEM", title)])
            for node in sim.xpath(xpath, namespaces=ns):
                self.append(parent, node, "Simulation")
        if "Material" in roots:
            self.append(self.tree, roots["Material"], "Material")
        self.tree.expandToDepth(0)

    def selection(self):
        current = self.tree.currentItem()
        if current is None or id(current) not in self.items:
            raise ValueError(tr("FEM", "Select an XML element or attribute"))
        return self.items[id(current)][1:]

    def edit(self):
        def change():
            node, kind, attr = self.selection()
            decl = schema.get(kind).declaration(node)
            if attr:
                decl = (
                    schema.get(kind).members(decl, "attribute").get(schema.ET.QName(attr).localname)
                )
            value = node.get(attr) if attr else node.text or ""
            if attr is None and len(node):
                raise ValueError(tr("FEM", "Select a child or attribute to edit"))
            options = schema.get(kind).values(decl)
            if options:
                value, ok = QtGui.QInputDialog.getItem(
                    self,
                    tr("FEM", "Edit value"),
                    attr or schema.local(node),
                    options,
                    options.index(value) if value in options else 0,
                    True,
                )
            else:
                value, ok = QtGui.QInputDialog.getText(
                    self, tr("FEM", "Edit value"), attr or schema.local(node), text=value
                )
            if ok:
                if attr:
                    node.set(attr, value)
                else:
                    node.text = value
                self.panel.changed()

        self.panel.guard(change)

    def add_element(self):
        node, kind, _ = self.selection()
        xsd = schema.get(kind)
        choices = list(xsd.members(xsd.declaration(node), "element"))
        if not choices:
            raise ValueError(tr("FEM", "This element has no schema-defined children"))
        name, ok = QtGui.QInputDialog.getItem(
            self, tr("FEM", "Add element"), schema.local(node), choices, 0, False
        )
        if ok:
            decl = xsd.members(xsd.declaration(node), "element")[name]
            child = schema.ET.Element(xsd.name(decl))
            position = choices.index(name)
            for i, other in enumerate(node):
                if isinstance(other.tag, str) and schema.local(other) in choices[position + 1 :]:
                    node.insert(i, child)
                    break
            else:
                node.append(child)
            self.panel.changed()

    def add_attribute(self):
        node, kind, _ = self.selection()
        xsd = schema.get(kind)
        choices = [
            name
            for name in xsd.members(xsd.declaration(node), "attribute")
            if name not in node.attrib
        ]
        if not choices:
            raise ValueError(tr("FEM", "No further schema-defined attributes"))
        name, ok = QtGui.QInputDialog.getItem(
            self, tr("FEM", "Add attribute"), schema.local(node), choices, 0, False
        )
        if ok:
            value, ok = QtGui.QInputDialog.getText(self, tr("FEM", "Attribute value"), name)
            if ok:
                node.set(name, value)
                self.panel.changed()

    def remove(self):
        node, _, attr = self.selection()
        if attr:
            del node.attrib[attr]
        elif node.getparent() is not None:
            node.getparent().remove(node)
        else:
            raise ValueError(tr("FEM", "The document root is required"))
        self.panel.changed()


class Panel:
    def __init__(self, obj):
        self.obj = obj
        self.form = QtGui.QWidget()
        self.form.setWindowTitle(obj.Label)
        self.layout = QtGui.QVBoxLayout(self.form)
        self.family = QtGui.QComboBox()
        self.family.addItems(
            [k for k in document.families() if k != "CFSdat"]
            if obj.Proxy.kind == "Simulation"
            else ["CFSdat"]
        )
        self.family.setCurrentText(obj.PhysicsFamily)
        header = QtGui.QHBoxLayout()
        self.layout.addLayout(header)
        header.addWidget(self.family)
        self.button(header, "Load example", self.load_example)
        tabs = QtGui.QTabWidget()
        self.layout.addWidget(tabs)
        self.guided = XmlTree(self, True)
        self.advanced = XmlTree(self, False)
        tabs.addTab(
            self.guided,
            tr("FEM", "Guided setup") if obj.Proxy.kind == "Simulation" else tr("FEM", "Pipeline"),
        )
        if obj.Proxy.kind == "CFSdat":
            graph = QtGui.QFormLayout()
            self.guided.layout().addLayout(graph)
            self.upstream_filter = QtGui.QComboBox()
            self.downstream_filter = QtGui.QComboBox()
            self.upstream_filter.setObjectName("OpenCFSSourceFilter")
            self.downstream_filter.setObjectName("OpenCFSDestinationFilter")
            graph.addRow(tr("FEM", "Source filter"), self.upstream_filter)
            graph.addRow(tr("FEM", "Destination filter"), self.downstream_filter)
            links = QtGui.QHBoxLayout()
            self.guided.layout().addLayout(links)
            self.button(links, "Connect", lambda: self.connect_filters(True))
            self.button(links, "Disconnect", lambda: self.connect_filters(False))
        tabs.addTab(self.advanced, tr("FEM", "Schema editor"))
        setup = QtGui.QWidget()
        setup_layout = QtGui.QVBoxLayout(setup)
        fields = QtGui.QFormLayout()
        setup_layout.addLayout(fields)
        self.mesh = QtGui.QComboBox()
        self.mesh.addItem(tr("FEM", "XML input mesh"), "")
        for mesh in obj.Document.Objects:
            if mesh.isDerivedFrom("Fem::FemMeshObject"):
                self.mesh.addItem(mesh.Label, mesh.Name)
        if obj.Mesh:
            self.mesh.setCurrentIndex(self.mesh.findData(obj.Mesh.Name))
        if obj.Proxy.kind == "Simulation":
            fields.addRow(tr("FEM", "Mesh"), self.mesh)
            self.names = QtGui.QComboBox()
            self.names.setEditable(True)
            fields.addRow(tr("FEM", "Region or boundary"), self.names)
            geometry = QtGui.QHBoxLayout()
            setup_layout.addLayout(geometry)
            self.button(geometry, "Bind selection", self.bind)
            self.button(geometry, "Clear binding", self.unbind)
            self.bound = QtGui.QLabel()
            self.bound.setWordWrap(True)
            setup_layout.addWidget(self.bound)
        self.stage = QtGui.QComboBox()
        self.stage.addItem(tr("FEM", "None"), "")
        for item in obj.Document.Objects:
            if item != obj and isinstance(getattr(item, "Proxy", None), document.Job):
                self.stage.addItem(item.Label, item.Name)
        if obj.InputStage:
            self.stage.setCurrentIndex(self.stage.findData(obj.InputStage.Name))
        fields.addRow(tr("FEM", "Input stage"), self.stage)
        self.source = QtGui.QLineEdit(obj.StageOutput)
        fields.addRow(tr("FEM", "Upstream output file"), self.source)
        self.dest = QtGui.QLineEdit(obj.StageInput)
        fields.addRow(tr("FEM", "Downstream input file"), self.dest)
        self.exe = QtGui.QLineEdit(obj.Executable)
        fields.addRow(tr("FEM", "Executable"), self.exe)
        self.button(setup_layout, "Choose executable", self.choose_exe)
        self.directory = QtGui.QLineEdit(str(obj.WorkingDirectory))
        fields.addRow(tr("FEM", "Run directory"), self.directory)
        tabs.addTab(setup, tr("FEM", "Geometry and execution"))
        io = QtGui.QHBoxLayout()
        self.layout.addLayout(io)
        for label, action in (
            ("Import XML", self.import_xml),
            ("Export XML", self.export_xml),
            ("Validate", self.validate),
        ):
            self.button(io, label, action)
        execute = QtGui.QHBoxLayout()
        self.layout.addLayout(execute)
        self.button(execute, "Run", self.start)
        self.button(execute, "Cancel run", self.cancel)
        self.button(execute, "Log", self.log)
        self.status = QtGui.QLabel()
        self.status.setWordWrap(True)
        self.layout.addWidget(self.status)
        self.reload()
        self.timer = QtCore.QTimer(self.form)
        self.timer.timeout.connect(self.update_status)
        self.timer.start(300)
        self.update_status()

    def button(self, layout, label, callback):
        button = QtGui.QPushButton(tr("FEM", label))
        button.clicked.connect(lambda: self.guard(callback))
        layout.addWidget(button)

    def guard(self, callback):
        try:
            callback()
        except Exception as exc:
            QtGui.QMessageBox.warning(self.form, "openCFS", str(exc))

    def reload(self):
        self.roots = {self.obj.Proxy.kind: schema.parse(self.obj.InputXML)}
        if self.obj.MaterialXML:
            self.roots["Material"] = schema.parse(self.obj.MaterialXML)
        self.refresh()

    def refresh(self):
        self.guided.refresh()
        self.advanced.refresh()
        if hasattr(self, "upstream_filter"):
            xsd = schema.get("CFSdat")
            stages = self.roots["CFSdat"].xpath(
                "./s:pipeline/*[@id]", namespaces={"s": document.SIM[1:-1]}
            )
            for combo in (self.upstream_filter, self.downstream_filter):
                current = combo.currentText()
                combo.clear()
                for stage in stages:
                    if combo is self.downstream_filter and "inputFilterIds" not in xsd.members(
                        xsd.declaration(stage), "attribute"
                    ):
                        continue
                    combo.addItem(stage.get("id"))
                combo.setCurrentText(current)
        if hasattr(self, "names"):
            current = self.names.currentText()
            self.names.clear()
            sim = self.roots["Simulation"]
            names = {e.get("name") for e in sim.xpath("//*[@name]") if e.get("name")}
            self.names.addItems(sorted(names))
            if current:
                self.names.setCurrentText(current)
            self.bound.setText(
                "\n".join(f"{n} — {o.Label}.{sub}" for n, (o, sub) in document_bindings(self.obj))
            )

    def connect_filters(self, connect):
        source = self.upstream_filter.currentText()
        target = self.downstream_filter.currentText()
        if not source or not target or source == target:
            raise ValueError(tr("FEM", "Select two different filters"))
        (node,) = self.roots["CFSdat"].xpath(
            "./s:pipeline/*[@id=$target]", namespaces={"s": document.SIM[1:-1]}, target=target
        )
        inputs = [s.strip() for s in node.get("inputFilterIds", "").split(",") if s.strip()]
        if connect and source not in inputs:
            inputs.append(source)
        elif not connect and source in inputs:
            inputs.remove(source)
        node.set("inputFilterIds", ",".join(inputs))
        self.changed()

    def changed(self):
        self.obj.InputXML = schema.serialize(self.roots[self.obj.Proxy.kind])
        if "Material" in self.roots:
            self.obj.MaterialXML = schema.serialize(self.roots["Material"])
        self.refresh()

    def load_example(self):
        self.obj.Proxy.loadExample(self.obj, self.family.currentText())
        self.mesh.setCurrentIndex(0)
        self.reload()

    def _set_bindings(self, refs):
        self.obj.GeometrySelections = [(o, [sub] if sub else []) for _, (o, sub) in refs]
        self.obj.SelectionNames = [n for n, _ in refs]
        self.refresh()

    def bind(self):
        name = self.names.currentText().strip()
        picked = [
            (s.Object, sub)
            for s in Gui.Selection.getSelectionEx()
            for sub in (s.SubElementNames or [""])
        ]
        if not name or not picked:
            raise ValueError(tr("FEM", "Select geometry in the 3D view and enter its XML name"))
        refs = [(n, r) for n, r in document_bindings(self.obj) if n != name]
        self._set_bindings(refs + [(name, ref) for ref in picked])

    def unbind(self):
        self._set_bindings(
            [(n, r) for n, r in document_bindings(self.obj) if n != self.names.currentText()]
        )

    def choose_exe(self):
        file, _ = QtGui.QFileDialog.getOpenFileName(self.form, tr("FEM", "Select executable"))
        if file:
            self.exe.setText(file)

    def save_settings(self):
        obj = self.obj
        obj.Executable, obj.WorkingDirectory = self.exe.text(), self.directory.text()
        obj.Mesh = (
            obj.Document.getObject(self.mesh.currentData()) if self.mesh.currentData() else None
        )
        stage = (
            obj.Document.getObject(self.stage.currentData()) if self.stage.currentData() else None
        )
        if stage and obj in runner._chain(stage):
            raise ValueError(tr("FEM", "The selected stages form a cycle"))
        obj.InputStage = stage
        obj.StageInput, obj.StageOutput = self.dest.text(), self.source.text()

    def validate(self):
        for kind, root in self.roots.items():
            schema.get(kind).validate(root)
        self.status.setText(tr("FEM", "XML validated against the openCFS schemas"))

    def import_xml(self):
        file, _ = QtGui.QFileDialog.getOpenFileName(
            self.form, tr("FEM", "Import openCFS input"), "", "XML (*.xml)"
        )
        if file:
            try:
                self.obj.Proxy.importXML(self.obj, file)
            except document.InputDirectoryError as exc:
                from os.path import commonpath

                base = QtGui.QFileDialog.getExistingDirectory(
                    self.form,
                    tr("FEM", "Select the project folder containing all inputs"),
                    commonpath((Path(file).parent, exc.path.parent)),
                )
                if not base:
                    return
                self.obj.Proxy.importXML(self.obj, file, base)
            self.reload()

    def export_xml(self):
        file, _ = QtGui.QFileDialog.getSaveFileName(
            self.form, tr("FEM", "Export openCFS input"), "input.xml", "XML (*.xml)"
        )
        if file:
            self.save_settings()
            self.obj.Proxy.exportXML(self.obj, file)

    def start(self):
        self.save_settings()
        self.validate()
        self.obj.Proxy.run(self.obj, blocking=False)
        self.update_status()

    def cancel(self):
        handle = runner.active(self.obj)
        if handle:
            handle.cancel()

    def update_status(self):
        try:
            state = self.obj.RunStatus
        except ReferenceError:
            # Qt may deliver a timer tick between document removal and widget deletion.
            self.timer.stop()
            return
        if state and state != getattr(self, "last_status", None):
            self.status.setText(f"{state}\n{self.obj.LastRunDirectory}")
        self.last_status = state

    def log(self):
        file = Path(self.obj.LastRunDirectory) / "run.log"
        if file.is_file():
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(file)))

    def accept(self):
        try:
            self.save_settings()
            self.validate()
        except Exception as exc:
            QtGui.QMessageBox.warning(self.form, "openCFS", str(exc))
            return False
        self.timer.stop()
        self.obj.Document.commitTransaction()
        Gui.activeDocument().resetEdit()
        return True

    def reject(self):
        self.cancel()
        self.timer.stop()
        doc = self.obj.Document
        Gui.activeDocument().resetEdit()
        doc.abortTransaction()
        return True


def document_bindings(obj):
    from .mesh import bindings

    return bindings(obj)


class ViewProvider(VPBaseFemObject):
    def getIcon(self):
        return ":/icons/FEM_SolverStandard.svg"

    def setEdit(self, vobj, mode=0):
        if not App.getActiveTransaction():
            vobj.Object.Document.openTransaction(tr("FEM", "Edit openCFS input"))
        return super().setEdit(vobj, mode, Panel, hide_mesh=False)


class HistoryView(VPBaseFemObject):
    def getIcon(self):
        return ":/icons/FEM_PostLineplot.svg"

    def doubleClicked(self, vobj):
        from FreeCAD.Plot import Plot

        obj = vobj.Object
        figure = Plot.figure(obj.Label)
        axes = figure.axes
        axes.clear()
        table = obj.Table

        def column(i):
            array = table.GetColumn(i)
            return [array.GetValue(row) for row in range(array.GetNumberOfValues())]

        x = column(0)
        for i in range(1, table.GetNumberOfColumns()):
            axes.plot(x, column(i), label=table.GetColumnName(i))
        axes.set_xlabel(table.GetColumnName(0))
        axes.set_ylabel(obj.ValueUnit)
        axes.legend()
        figure.update()
        return True

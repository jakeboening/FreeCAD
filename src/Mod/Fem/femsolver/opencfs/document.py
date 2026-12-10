# SPDX-License-Identifier: LGPL-2.1-or-later
"""Persist openCFS inputs in the document. Runs and exports materialize the same model."""

import json
import os
import shutil
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from femobjects.base_fempythonobject import BaseFemPythonObject

from . import schema

SIM = "{http://www.cfs++.org/simulation}"


def families():
    return json.loads((schema.RESOURCES / "examples/families.json").read_text(encoding="utf-8"))


def contained(base, name):
    base = Path(base).resolve()
    path = (base / name).resolve()
    if not path.is_relative_to(base) or path == base:
        raise ValueError(f"File outside the input directory: {name}")
    return path


class InputDirectoryError(ValueError):
    def __init__(self, path):
        super().__init__(f"Select an input directory containing {path}")
        self.path = path


def _references(root, directory, base, target=None):
    """Follow file-valued attributes and text, including material tables and XInclude."""
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        for key, value in [*node.attrib.items(), (None, (node.text or "").strip())]:
            if not value or len(value) > 1024 or "\n" in value or "://" in value:
                continue
            if not Path(value).suffix:
                continue
            path = (directory / value).resolve()
            if not path.is_file():
                continue
            if not path.is_relative_to(base):
                if key in ("file", "fileName", "href") or Path(value).is_absolute():
                    raise InputDirectoryError(path)
                continue
            if target is not None or Path(value).is_absolute():
                relative = os.path.relpath(path, target or directory)
                if key is None:
                    node.text = relative
                else:
                    node.set(key, relative)
            yield path


def _collect(filename, base):
    files = set()
    todo = [filename]
    while todo:
        path = todo.pop()
        if path in files:
            continue
        files.add(path)
        if path.suffix.lower() == ".xml":
            todo.extend(_references(schema.parse(path.read_bytes()), path.parent, base))
        elif path.suffix.lower() in (".cfs", ".h5", ".h5ref", ".hdf5"):
            # Result grids can store their individual frames in sibling files.
            import h5py

            with h5py.File(path) as h5:

                def links(group):
                    external = group.attrs.get("ExtHDF5FileName")
                    if external is not None:
                        from .results import scalar

                        todo.append(contained(base, path.parent / scalar(external)))
                    for name in group:
                        link = group.get(name, getlink=True)
                        if isinstance(link, h5py.ExternalLink):
                            todo.append(contained(base, path.parent / link.filename))
                        elif isinstance(link, h5py.HardLink) and isinstance(
                            group[name], h5py.Group
                        ):
                            child = group[name]
                            if child.id not in seen:
                                seen.add(child.id)
                                links(child)

                seen = {h5.id}
                links(h5)
    return files


class Job(BaseFemPythonObject):
    Type = "Fem::SolverOpenCFS"
    kind = "Simulation"

    def __init__(self, obj):
        super().__init__(obj)
        self._properties(obj)
        self.loadExample(obj, "Mechanic" if self.kind == "Simulation" else "CFSdat")

    def _properties(self, obj):
        def add(typ, key, group, doc):
            if key not in obj.PropertiesList:
                obj.addProperty("App::Property" + typ, key, group, doc)

        add(
            "LinkList", "Results", "Execution", "Imported results of the most recent successful run"
        )
        add("String", "PhysicsFamily", "openCFS", "Guided example used to initialize this model")
        add("String", "InputXML", "openCFS", "Simulation or CFSdat XML")
        add("String", "MaterialXML", "openCFS", "Material definitions used by the simulation")
        add(
            "FileIncluded",
            "InputFiles",
            "openCFS",
            "Referenced input files embedded in the document",
        )
        add("String", "InputName", "openCFS", "Path of the imported XML inside the input directory")
        add("File", "Executable", "Execution", "Executable for this job")
        add("Path", "WorkingDirectory", "Execution", "Parent directory for isolated runs")
        add("Path", "LastRunDirectory", "Execution", "Directory and log of the most recent run")
        add("String", "RunStatus", "Execution", "Status of the most recent run")
        add("Link", "InputStage", "Pipeline", "Upstream simulation or CFSdat pipeline")
        add("String", "StageInput", "Pipeline", "Input filename to receive the upstream output")
        add(
            "String",
            "StageOutput",
            "Pipeline",
            "Upstream output path relative to its run directory",
        )
        add("Link", "Mesh", "Geometry", "FreeCAD FEM mesh to export instead of the example input")
        add(
            "LinkSubList",
            "GeometrySelections",
            "Geometry",
            "Shapes bound to XML region and boundary names",
        )
        add("StringList", "SelectionNames", "Geometry", "openCFS name for each geometry reference")
        for key in ("InputFiles", "InputName"):
            obj.setEditorMode(key, 2)
        for key in ("RunStatus", "LastRunDirectory", "PhysicsFamily"):
            obj.setEditorMode(key, 1)

    def loadExample(self, obj, family):
        path = families()[family]
        self.importXML(obj, schema.RESOURCES / "examples" / path / "input.xml")
        obj.PhysicsFamily = family
        obj.Mesh = None
        obj.GeometrySelections = []
        obj.SelectionNames = []

    def importXML(self, obj, filename, base_dir=None):
        filename = Path(filename).resolve()
        base = Path(base_dir).resolve() if base_dir else filename.parent
        name = filename.relative_to(base)
        root = schema.parse(filename.read_bytes())
        expected = "cfsSimulation" if self.kind == "Simulation" else "cfsdat"
        if root.tag != SIM + expected:
            raise ValueError(f"Expected an openCFS {expected} document")
        files = _collect(filename, base)
        list(_references(root, filename.parent, base))
        mat = root.find(f"{SIM}fileFormats/{SIM}materialData")
        material = ""
        if mat is not None:
            path = contained(base, filename.parent / mat.get("file", ""))
            material_root = schema.parse(path.read_bytes())
            list(_references(material_root, path.parent, base))
            material = schema.serialize(material_root)
            files.discard(path)
        files.discard(filename)
        # Some input formats infer the mesh filename from the parameter filename.
        implicit = filename.with_suffix(".mesh")
        if implicit.exists() and root.find(f"{SIM}fileFormats/{SIM}input") is None:
            files.add(implicit)
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "openCFS-inputs.zip"
            with ZipFile(bundle, "w", ZIP_DEFLATED, allowZip64=True) as archive:
                for path in sorted(files):
                    entry = path.relative_to(base).as_posix()
                    if path.suffix.lower() == ".xml":
                        child = schema.parse(path.read_bytes())
                        list(_references(child, path.parent, base))
                        archive.writestr(entry, schema.serialize(child))
                    else:
                        archive.write(path, entry)
            obj.InputFiles = str(bundle)
        obj.InputName = name.as_posix()
        obj.InputXML = schema.serialize(root)
        obj.MaterialXML = material
        obj.PhysicsFamily = ""

    def exportXML(self, obj, filename, *, base_dir=None):
        filename = Path(filename).resolve()
        base = Path(base_dir).resolve() if base_dir else filename.parent
        contained(base, filename)
        original = contained(base, obj.InputName or "input.xml")
        filename.parent.mkdir(parents=True, exist_ok=True)
        root = schema.parse(obj.InputXML)
        schema.get(self.kind).validate(root)
        material = schema.parse(obj.MaterialXML) if obj.MaterialXML else None
        if material is not None:
            schema.get("Material").validate(material)
        if obj.InputFiles:
            with ZipFile(obj.InputFiles) as archive:
                for member in archive.infolist():
                    path = contained(base, member.filename)
                    if member.is_dir():
                        continue
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(member) as source, path.open("wb") as dest:
                        shutil.copyfileobj(source, dest)
        mat = root.find(f"{SIM}fileFormats/{SIM}materialData")
        if mat is not None and material is not None:
            path = contained(base, original.parent / mat.attrib["file"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(schema.serialize(material), encoding="utf-8")
        if original.parent != filename.parent:
            list(_references(root, original.parent, base, target=filename.parent))
        implicit = original.with_suffix(".mesh")
        if (
            implicit.is_file()
            and filename.with_suffix(".mesh") != implicit
            and root.find(f"{SIM}fileFormats/{SIM}input") is None
        ):
            shutil.copyfile(implicit, filename.with_suffix(".mesh"))
        if obj.Mesh is not None:
            from .mesh import write_mesh

            inputs = root.find(f"{SIM}fileFormats/{SIM}input")
            if inputs is None:
                inputs = schema.ET.Element(SIM + "input")
                root.find(SIM + "fileFormats").insert(0, inputs)
            grid = next(
                (
                    el
                    for el in inputs
                    if isinstance(el.tag, str) and el.get("id", "default") == "default"
                ),
                None,
            )
            if grid is not None:
                inputs.remove(grid)
            elem = schema.ET.Element(SIM + "hdf5", fileName="freecad-mesh.cfs")
            inputs.insert(0, elem)
            write_mesh(obj, filename.parent / "freecad-mesh.cfs", root)
        schema.get(self.kind).validate(root)
        filename.write_text(schema.serialize(root), encoding="utf-8")
        return filename

    def run(self, obj, working_dir=None, blocking=True):
        from .runner import run

        return run(obj, working_dir, blocking)


class Pipeline(Job):
    Type = "Fem::OpenCFSDatPipeline"
    kind = "CFSdat"


def create(doc, name, pipeline=False):
    import FreeCAD

    obj = doc.addObject("App::FeaturePython" if pipeline else "Fem::FemSolverObjectPython", name)
    try:
        (Pipeline if pipeline else Job)(obj)
        if FreeCAD.GuiUp:
            from .editor import ViewProvider

            ViewProvider(obj.ViewObject)
    except Exception:
        doc.removeObject(obj.Name)
        raise
    return obj

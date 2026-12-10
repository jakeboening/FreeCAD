# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read openCFS field frames and history signals into persistent FEM result objects."""

import json
from contextlib import nullcontext
from pathlib import Path

import h5py
import numpy as np
from vtkmodules.util.numpy_support import numpy_to_vtk
from vtkmodules.vtkCommonCore import vtkPoints, vtkStringArray
from vtkmodules.vtkCommonDataModel import vtkMultiBlockDataSet, vtkTable, vtkUnstructuredGrid

from .document import contained
from .mesh import CELL_BY_ID, HEX27_TO_CFS


def scalar(value):
    item = np.asarray(value).reshape(-1)[0]
    return (
        item.decode("utf-8")
        if isinstance(item, bytes)
        else item.item() if hasattr(item, "item") else item
    )


def _array(name, values):
    array = numpy_to_vtk(np.ascontiguousarray(values), deep=True)
    array.SetName(name)
    return array


def _grid(mesh):
    grid = vtkUnstructuredGrid()
    points = vtkPoints()
    points.SetData(_array("Coordinates", mesh["Nodes/Coordinates"][:] * 1000.0))
    grid.SetPoints(points)
    types = mesh["Elements/Types"][:].reshape(-1)
    grid.Allocate(len(types))
    for code, row in zip(types, mesh["Elements/Connectivity"][:]):
        if int(code) not in CELL_BY_ID:
            raise ValueError(f"Unsupported openCFS element type {code}")
        _, size, vtk = CELL_BY_ID[int(code)]
        ids = row[:size].astype(np.int64) - 1
        if int(code) == 13:
            ids = ids[np.argsort(HEX27_TO_CFS)]
        grid.InsertNextCell(vtk, size, ids.tolist())
    return grid


def _axis(analysis):
    if "eigen" in analysis.lower() or "harmonic" in analysis.lower():
        return "Frequency", "Hz"
    if "transient" in analysis.lower():
        return "Time", "s"
    return "Step", ""


def _parts(group):
    if "Real" in group:
        yield "real", group["Real"][:]
    if "Imag" in group:
        yield "imag", group["Imag"][:]
        if "Real" in group:
            yield "abs", np.hypot(group["Real"][:], group["Imag"][:])


def _descriptions(group):
    return {
        name: {
            "unit": str(scalar(item["Unit"][()])),
            "components": [str(scalar(v)) for v in item["DOFNames"][:]],
        }
        for name, item in group["ResultDescription"].items()
    }


def _fields(grid, mesh, step, names):
    for field, values in step.items():
        if field not in names:
            continue
        for region, entities in values.items():
            group = mesh.get("Regions/" + region)
            if group is None:
                group = mesh.get("Groups/" + region)
            if group is None:
                raise ValueError(f"No mesh entity for {field} on {region}")
            for association, data in entities.items():
                if association not in ("Nodes", "Elements"):
                    raise ValueError(f"Unsupported field association {association} for {field}")
                ids = group[association][:].reshape(-1).astype(np.int64) - 1
                is_node = association == "Nodes"
                target = grid.GetPointData() if is_node else grid.GetCellData()
                size = grid.GetNumberOfPoints() if is_node else grid.GetNumberOfCells()
                for part, values_array in _parts(data):
                    values_array = values_array.reshape(len(ids), -1)
                    full = np.full((size, values_array.shape[1]), np.nan)
                    full[ids] = values_array
                    name = f"{region}/{field}.{part}"
                    array = _array(name, full)
                    for i, component in enumerate(names[field]["components"][: full.shape[1]]):
                        array.SetComponentName(i, component)
                    target.AddArray(array)
                    yield name, association, field, full.shape[1]


def _field_series(doc, file, seq, group, h5):
    analysis = str(scalar(group.attrs["AnalysisType"]))
    axis, unit = _axis(analysis)
    meta = vtkStringArray()
    meta.SetName("TimeInfo")
    meta.InsertNextValue(axis)
    meta.InsertNextValue(unit)
    base = _grid(h5["Mesh"])
    blocks = vtkMultiBlockDataSet()
    blocks.GetFieldData().AddArray(meta)
    names = _descriptions(group)
    numbers, values, fields = [], [], {}
    steps = sorted((int(key[5:]), key) for key in group if key.startswith("Step_"))
    for index, (number, key) in enumerate(steps):
        header = group[key]
        value = float(scalar(header.attrs["StepValue"]))
        numbers.append(number)
        values.append(value)
        grid = vtkUnstructuredGrid()
        grid.ShallowCopy(base)
        external = header.attrs.get("ExtHDF5FileName")
        contents = (
            h5py.File(contained(file.parent, scalar(external)), "r")
            if external is not None
            else nullcontext(header)
        )
        with contents as step:
            for name, association, field, dims in _fields(grid, h5["Mesh"], step, names):
                fields[name] = [association, dims, names[field]["unit"]]
        grid.GetFieldData().AddArray(_array("TimeValue", np.array([value])))
        grid.GetFieldData().AddArray(meta)
        blocks.SetBlock(index, grid)
    if not steps:
        return None
    obj = doc.addObject("Fem::FemPostPipeline", "OpenCFSFields")
    obj.Label = f"{file.stem} · {seq} · {analysis}"
    obj.Data = blocks
    obj.addProperty("App::PropertyString", "OpenCFSFields", "openCFS")
    obj.OpenCFSFields = json.dumps(fields)
    obj.addProperty("App::PropertyIntegerList", "StepNumbers", "openCFS")
    obj.addProperty("App::PropertyFloatList", "StepValues", "openCFS")
    obj.StepNumbers, obj.StepValues = numbers, values
    return obj


def _histories(doc, file, seq, group):
    import FreeCAD

    names = _descriptions(group)
    analysis = str(scalar(group.attrs["AnalysisType"]))
    axis, unit = _axis(analysis)
    for field, desc in names.items():
        if field not in group:
            continue
        steps = group["ResultDescription"][field]
        x = steps["StepValues"][:].reshape(-1)
        for association, entities in group[field].items():
            for entity, data in entities.items():
                table = vtkTable()
                table.AddColumn(_array(f"{axis} [{unit}]" if unit else axis, x))
                for part, values in _parts(data):
                    columns = values.reshape(len(x), -1)
                    for i, column in enumerate(columns.T):
                        comp = desc["components"][i] if i < len(desc["components"]) else str(i)
                        table.AddColumn(_array(f"{field}.{comp}.{part}", column))
                obj = doc.addObject("Fem::FeaturePython", "OpenCFSHistory")
                obj.Label = f"{field} · {entity} · {seq}"
                obj.addProperty("Fem::PropertyPostDataObject", "Table", "openCFS")
                obj.addProperty("App::PropertyString", "OpenCFSHistory", "openCFS")
                obj.addProperty("App::PropertyIntegerList", "StepNumbers", "openCFS")
                obj.addProperty("App::PropertyString", "ValueUnit", "openCFS")
                obj.Table = table
                obj.OpenCFSHistory = f"{association}/{entity}/{field}"
                obj.StepNumbers = steps["StepNumbers"][:].reshape(-1).tolist()
                obj.ValueUnit = desc["unit"]
                if FreeCAD.GuiUp:
                    from .editor import HistoryView

                    HistoryView(obj.ViewObject)
                yield obj


def import_file(doc, file):
    file = Path(file)
    with h5py.File(file) as h5:
        for kind in ("Mesh", "History"):
            for seq, group in h5.get("Results/" + kind, {}).items():
                if not seq.startswith("MultiStep_"):
                    continue
                if kind == "Mesh":
                    pipeline = _field_series(doc, file, seq, group, h5)
                    objs = [pipeline] if pipeline else []
                else:
                    objs = _histories(doc, file, seq, group)
                for obj in objs:
                    obj.addProperty("App::PropertyString", "OpenCFSSequence", "openCFS")
                    obj.OpenCFSSequence = f"{file.name}/{seq}"
                    yield obj


def response_options(objects):
    """Persist stable names across remeshing and fresh result objects in a sweep."""
    options = {}
    for obj in objects:
        owner = next(
            (o.Name for o in obj.InList if "Results" in o.PropertiesList and obj in o.Results), ""
        )
        prefix = f"openCFS/{owner}/{obj.OpenCFSSequence}"
        if hasattr(obj, "OpenCFSFields"):
            axis = obj.Data.GetFieldData().GetAbstractArray("TimeInfo").GetValue(0)
            options[f"{prefix}/{axis}"] = obj, "Axis", axis, 0
            for name, (assoc, dims, _) in json.loads(obj.OpenCFSFields).items():
                field = f"{prefix}/{name}"
                for i in range(dims):
                    options[f"{field}/{i + 1}"] = obj, assoc, name, i
                if dims > 1:
                    options[field + "/magnitude"] = obj, assoc, name, -1
        elif hasattr(obj, "OpenCFSHistory"):
            for i in range(1, obj.Table.GetNumberOfColumns()):
                name = obj.Table.GetColumnName(i)
                key = f"{prefix}/{obj.OpenCFSHistory}/{name}"
                options[key] = obj, "History", name, 0
    return options


def response_range(objects, quantity, frame):
    obj, assoc, name, comp = response_options(objects)[quantity]
    if assoc == "Axis":
        value = obj.StepValues[frame]
        return value, value
    if assoc == "History":
        array = obj.Table.GetColumnByName(name)
        value = array.GetValue(range(array.GetNumberOfValues())[frame])
        return value, value
    else:
        blocks = obj.Data
        count = blocks.GetNumberOfBlocks()
        grid = blocks.GetBlock(range(count)[frame])
        data = grid.GetPointData() if assoc == "Nodes" else grid.GetCellData()
        array = data.GetArray(name)
    if array is None:
        raise ValueError(f"No {name} result at frame {frame}")
    return array.GetFiniteRange(comp)

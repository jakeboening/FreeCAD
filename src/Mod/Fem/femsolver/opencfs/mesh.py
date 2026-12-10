# SPDX-License-Identifier: LGPL-2.1-or-later
"""Native openCFS mesh I/O. FreeCAD lengths are millimetres, openCFS lengths are metres."""

from collections import Counter, defaultdict

import h5py
import numpy as np

from .document import SIM

# (topological dimension, nodes): (openCFS Elem::FEType, VTK cell type).
CELLS = {
    (0, 1): (1, 1),
    (1, 2): (2, 3),
    (1, 3): (3, 21),
    (2, 3): (4, 5),
    (2, 6): (5, 22),
    (2, 4): (6, 9),
    (2, 8): (7, 23),
    (2, 9): (8, 28),
    (3, 4): (9, 10),
    (3, 10): (10, 24),
    (3, 8): (11, 12),
    (3, 20): (12, 25),
    (3, 27): (13, 29),
    (3, 5): (14, 14),
    (3, 13): (15, 27),
    (3, 6): (16, 13),
    (3, 15): (17, 26),
    (3, 18): (18, 32),
}
CELL_BY_ID = {code: (dim, size, vtk) for (dim, size), (code, vtk) in CELLS.items()}
ELEMENT_NAMES = (
    "UNDEF POINT LINE2 LINE3 TRIA3 TRIA6 QUAD4 QUAD8 QUAD9 TET4 TET10 "
    "HEXA8 HEXA20 HEXA27 PYRA5 PYRA13 WEDGE6 WEDGE15 WEDGE18 PYRA14"
).split()
HEX27_TO_CFS = [*range(20), 22, 21, 23, 20, 24, 25, 26]


def bindings(obj):
    refs = [(part, sub) for part, subs in obj.GeometrySelections for sub in subs or [""]]
    if len(refs) != len(obj.SelectionNames):
        raise ValueError("Each geometry reference needs an openCFS region or boundary name")
    return list(zip(obj.SelectionNames, refs))


def _entities(obj, mesh, elements, top):
    groups = defaultdict(lambda: [set(), set()])
    for key in mesh.Groups:
        name = mesh.getGroupName(key)
        ids = mesh.getGroupElements(key)
        groups[name][0 if mesh.getGroupElementType(key) == "Node" else 1].update(ids)

    selected = defaultdict(lambda: [set(), set()])
    for name, (part, sub) in bindings(obj):
        shape = part.getSubObject(sub) if sub else part.Shape
        kind = shape.ShapeType
        if kind not in ("Solid", "Face", "Edge", "Vertex"):
            raise ValueError(f"Select a solid, face, edge or vertex for {name}")
        nodes = set(getattr(mesh, "getNodesBy" + kind)(shape))
        if not nodes:
            raise ValueError(f"No mesh nodes on {part.Label}.{sub}")
        dim = {"Solid": 3, "Face": 2, "Edge": 1, "Vertex": 0}[kind]
        selected[name][0].update(nodes)
        found = {i for i, (d, conn) in elements.items() if d == dim and nodes.issuperset(conn)}
        if not found and 0 < dim < top:
            found = _boundary_elements(elements, top, dim, nodes)
        if dim and not found:
            raise ValueError(f"No mesh elements on {part.Label}.{sub}")
        selected[name][1].update(found)
    groups.update(selected)
    return groups


def _boundary_elements(elements, top, dimension, nodes):
    """Meshes containing only volume cells still have selectable boundary faces."""
    from vtkmodules.vtkCommonDataModel import vtkGenericCell

    by_nodes = {frozenset(c): i for i, (d, c) in elements.items() if d == dimension}
    found = set()
    cell = vtkGenericCell()
    for parent_dim, conn in list(elements.values()):
        if parent_dim != top or nodes.isdisjoint(conn):
            continue
        cell.SetCellType(CELLS[top, len(conn)][1])
        for i, node in enumerate(conn):
            cell.GetPointIds().SetId(i, node)
        count = cell.GetNumberOfFaces() if dimension == 2 else cell.GetNumberOfEdges()
        for n in range(count):
            side = cell.GetFace(n) if dimension == 2 else cell.GetEdge(n)
            face = tuple(side.GetPointId(i) for i in range(side.GetNumberOfPoints()))
            if nodes.issuperset(face):
                key = frozenset(face)
                if key not in by_nodes:
                    synthetic = min(0, min(elements)) - 1
                    by_nodes[key] = synthetic
                    elements[synthetic] = dimension, face
                found.add(by_nodes[key])
    return found


def write_mesh(obj, path, root):
    mesh = obj.Mesh.FemMesh
    points = mesh.Nodes
    node_ids = sorted(points)
    numbering = {node: i for i, node in enumerate(node_ids, 1)}
    elements = {}
    for dim, ids in enumerate((mesh.Edges, mesh.Faces, mesh.Volumes), 1):
        for element in sorted(ids):
            nodes = mesh.getElementNodes(element, True)
            if (dim, len(nodes)) not in CELLS:
                raise ValueError(f"Unsupported {dim}D element {element} with {len(nodes)} nodes")
            elements[element] = dim, nodes
    if not elements:
        raise ValueError("The selected FEM mesh contains no elements")
    top = max(d for d, _ in elements.values())
    groups = _entities(obj, mesh, elements, top)
    volume_ids = {i for i, (d, _) in elements.items() if d == top}
    declared = [r.attrib["name"] for r in root.findall(f"{SIM}domain/{SIM}regionList/{SIM}region")]
    regions = {name: set(groups[name][1]) & volume_ids for name in declared}
    missing = [name for name, ids in regions.items() if not ids]
    assigned = set().union(*regions.values())
    if len(declared) == 1 and missing:
        regions[missing[0]] = volume_ids - assigned
    if any(not ids for ids in regions.values()):
        raise ValueError(
            "Assign mesh groups or geometry to each material region: " + ", ".join(missing)
        )
    assigned = set().union(*regions.values())
    if assigned != volume_ids:
        raise ValueError("Assign every top-dimensional element to a material region")
    if sum(map(len, regions.values())) != len(assigned):
        raise ValueError("Material regions overlap")
    element_ids = sorted(elements)
    elem_number = {eid: i for i, eid in enumerate(element_ids, 1)}
    width = max(len(c) for _, c in elements.values())
    conn = np.zeros((len(element_ids), width), dtype=np.uint32)
    types = []
    for row, eid in enumerate(element_ids):
        dim, nodes = elements[eid]
        code, _ = CELLS[dim, len(nodes)]
        types.append(code)
        if code == 13:
            nodes = [nodes[i] for i in HEX27_TO_CFS]
        conn[row, : len(nodes)] = [numbering[n] for n in nodes]
    with h5py.File(path, "w") as h5:
        m = h5.create_group("Mesh")
        geometry = root.find(SIM + "domain").get("geometryType", "3d")
        m.attrs["Dimension"] = np.uint32(3 if geometry.lower() == "3d" else 2)
        coords = np.array([list(points[n]) for n in node_ids], dtype=float) * 1e-3
        m.create_dataset("Nodes/Coordinates", data=coords)
        m["Nodes"].attrs["NumNodes"] = np.uint32(len(node_ids))
        m.create_dataset("Elements/Connectivity", data=conn)
        m.create_dataset("Elements/Types", data=np.asarray(types, dtype=np.int32))
        attrs = m["Elements"].attrs
        attrs["NumElems"] = np.uint32(len(element_ids))
        counts = Counter(types)
        for code, label in enumerate(ELEMENT_NAMES):
            attrs["Num_" + label] = np.uint32(counts[code])
        dims = Counter(dim for dim, _ in elements.values())
        for dim in range(1, 4):
            attrs[f"Num{dim}DElems"] = np.uint32(dims[dim])
        attrs["QuadraticElems"] = np.int32(
            any(code in counts for code in (3, 5, 7, 8, 10, 12, 13, 15, 17, 18))
        )
        h5.create_dataset("FreeCAD/NodeIds", data=node_ids)
        h5.create_dataset("FreeCAD/ElementIds", data=element_ids)
        for name in ("Groups", "Regions"):
            m.create_group(name)

        def add(group, name, nodes, ids):
            if not name or "/" in name or name in (".", ".."):
                raise ValueError(f"Invalid openCFS entity name: {name!r}")
            part = m[group].create_group(name)
            part.attrs["Dimension"] = np.uint32(max((elements[i][0] for i in ids), default=0))
            if ids:
                part["Elements"] = np.uint32(sorted(elem_number[i] for i in ids))
            all_nodes = set(nodes)
            for i in ids:
                all_nodes.update(elements[i][1])
            part["Nodes"] = np.uint32(sorted(numbering[n] for n in all_nodes))

        for name, ids in regions.items():
            add("Regions", name, (), ids)
        for name, (nodes, ids) in groups.items():
            if name not in regions and (ids or nodes):
                add("Groups", name, nodes, ids)

# openCFS in FreeCAD FEM

The solver and CFSdat pipeline live in the FEM workbench’s Solve menu. Select an analysis, create a solver, and double-click it to edit its inputs. **Load example** initializes a working model for the selected physics family. The guided and schema tabs edit the same XML. The schema tab lists the options in the pinned schemas. Solver availability also depends on the openCFS build.

**Geometry and execution** accepts a FEM mesh and named selections. Select a solid, face, edge, or vertex in the 3D view and bind it to a name in the model. Existing FEM mesh group names work directly. A single material region can cover the whole mesh. A multi-material model needs an assignment for each material region. FreeCAD lengths are in millimetres. The native HDF5 mesh stores metres and includes the original FreeCAD identifiers in `/FreeCAD/NodeIds` and `/FreeCAD/ElementIds`. Faces or edges generated from a volume have negative identifiers in this mapping.

Set **Executable** to the full path of the official `cfs` or `cfsdat` binary. The integration uses the Python packages `h5py`, `numpy`, and `lxml`, plus the FEM workbench’s VTK bindings. Every run has its own directory and `run.log`. Simulations and CFSdat stages can share a document. Select an **Input stage** and enter its target filename in **Downstream input file**. If the upstream stage has several outputs, also enter the desired path relative to its run directory. In the pipeline tab, source and destination filters can be connected individually.

A field result is a FEM post-processing pipeline. Its frames retain step numbers and time or frequency values. Complex arrays have real, imaginary, and absolute values. Double-click a history to plot its components. In a design-exploration output, choose a result quantity and a load step. Index zero selects the first frame and index minus one selects the last.

```python
import FreeCAD as App
import ObjectsFem

doc = App.newDocument("Piezo")
analysis = ObjectsFem.makeAnalysis(doc)
solver = ObjectsFem.makeSolverOpenCFS(doc)
analysis.addObject(solver)
solver.Proxy.loadExample(solver, "Piezoelectric")
solver.Executable = "/path/to/official/bin/cfs"
solver.Proxy.run(solver, blocking=True)
print(solver.LastRunDirectory, solver.Results)
```

Use `solver.Proxy.importXML(solver, filename, base_dir)` for a project whose inputs span several directories. Set `base_dir` to their common project folder. Referenced files, materials, and XML are embedded when saving the FreeCAD document. Use `solver.Proxy.exportXML(solver, filename)` to write a portable project. The equivalent data-processing factory is `ObjectsFem.makeOpenCFSDatPipeline(doc)`.

## Schema and example provenance

The simulation, material and CFSdat schema directories are copied from `share/xml` at openCFS revision `c554a1343f196a6af977876b70468aa77a71c734`. Example directory names in `examples/families.json` correspond to `Testsuite/TESTSUIT` at that revision. The fixtures use relative file paths. Mesh-only fixtures retain the reference file’s `Mesh` group. The heat-and-mechanics example adds steady heat conduction before the mechanical sequence. The MIT license in this directory covers these resources. [openCFS source](https://gitlab.com/openCFS/cfs/-/tree/c554a1343f196a6af977876b70468aa77a71c734)

The validation unit cube uses the material, load, and constraints from the piezoelectric tutorial at documentation revision `657a3fa9883445386ff9bc5390b3ef856d0fb674`. The numerical tests compare a one-metre FreeCAD cube with the reference strain for PZT-4, all twelve modes from `CoupledEV2D`, complex pressure samples from `PistonComplex1D`, and vector components from `BinaryOperations`. [Piezoelectric tutorial](https://opencfs.gitlab.io/userdocu/Tutorials/Piezo_UnitCube/)

The fork was rebased on FreeCAD `ec7570f7f6ea143933c890c0cc7ba3a99b946a08`. To include the official numerical cases in the FEM tests, set `FREECAD_OPENCFS_BIN` and `FREECAD_CFSDAT_BIN` to the two executables and run `FreeCADCmd -t femtest.app.test_opencfs`.


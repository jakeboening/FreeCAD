# SPDX-License-Identifier: LGPL-2.1-or-later
"""openCFS document, schema, mesh, and explicitly selected solver acceptance tests."""

import os
from pathlib import Path
import shutil
import tempfile
import unittest

import FreeCAD as App
import ObjectsFem

CFS = os.environ.get("FREECAD_OPENCFS_BIN")
CFSDAT = os.environ.get("FREECAD_CFSDAT_BIN")


class TestOpenCFS(unittest.TestCase):
    def setUp(self):
        try:
            import h5py
            import lxml.etree
        except ImportError as exc:
            self.skipTest(str(exc))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.doc = App.newDocument("TestOpenCFS")
        self.addCleanup(self.close)

    def close(self):
        if self.doc is not None:
            App.closeDocument(self.doc.Name)
            self.doc = None

    def solver(self):
        return ObjectsFem.makeSolverOpenCFS(self.doc)

    def test_schema_editor_coverage(self):
        from femsolver.opencfs import document, schema

        roots = {
            "Simulation": "cfsSimulation",
            "Material": "cfsMaterialDataBase",
            "CFSdat": "cfsdat",
        }
        expected = {
            "Simulation": {
                "optimization",
                "inverseSource",
                "sequenceStep",
                "couplingList",
                "arpack",
                "feast",
                "pardiso",
                "piezoDirect",
                "magneticEdge",
            },
            "Material": {"material", "density", "piezo", "heatConduction"},
            "CFSdat": {"pipeline", "meshInput", "meshOutput", "binaryOperation"},
        }
        for kind, root in roots.items():
            s = schema.get(kind)
            (decl,) = [
                d for (typ, _), d in s.globals.items() if typ == "element" and d.get("name") == root
            ]
            todo = [decl]
            seen = set()
            while todo:
                decl = todo.pop()
                if decl not in seen:
                    seen.add(decl)
                    todo.extend(s.members(decl, "element").values())
                    self.assertNotIn(None, s.members(decl, "attribute"))
            self.assertFalse(expected[kind] - {d.get("name") for d in seen}, kind)
        for family, folder in document.families().items():
            kind = "CFSdat" if family == "CFSdat" else "Simulation"
            path = schema.RESOURCES / "examples" / folder
            for file, entry in ((path / "input.xml", kind), (path / "material.xml", "Material")):
                if not file.is_file():
                    continue
                root = schema.parse(file.read_bytes())
                s = schema.get(entry)
                s.validate(root)
                for node in root.iter():
                    if isinstance(node.tag, str):
                        self.assertIsNotNone(s.declaration(node), (family, node.tag))

    def test_embedded_files_and_xml_round_trip(self):
        from femsolver.opencfs import document, schema

        job = self.solver()
        source = self.base / "original"
        model = source / "models"
        materials = source / "materials"
        model.mkdir(parents=True)
        materials.mkdir()
        example = schema.RESOURCES / "examples" / document.families()["Mechanic"]
        for file in example.iterdir():
            if file.is_file():
                shutil.copyfile(file, model / file.name)
        (model / "material.xml").rename(materials / "mat.xml")
        root = schema.parse((model / "input.xml").read_bytes())
        root.find(f"{document.SIM}fileFormats/{document.SIM}materialData").set(
            "file", "../materials/mat.xml"
        )
        xml = schema.serialize(root).replace(
            "<cfsSimulation ", '<cfsSimulation xmlns:custom="urn:example" ', 1
        )
        (model / "input.xml").write_text(xml, encoding="utf-8")
        job.Proxy.importXML(job, model / "input.xml", source)
        original_xml = job.InputXML
        filename = self.base / "archived.FCStd"
        self.doc.saveAs(str(filename))
        self.close()
        shutil.rmtree(source)
        self.doc = App.openDocument(str(filename))
        job = self.doc.getObject("SolverOpenCFS")
        self.assertEqual(job.InputXML, original_xml)
        export = self.base / "relocated" / "job.xml"
        job.Proxy.exportXML(job, export)
        loaded = schema.parse(export.read_bytes())
        self.assertEqual(loaded.nsmap["custom"], "urn:example")
        self.assertIn('value="x-0.5"', job.InputXML)
        mesh = loaded.find(f"{document.SIM}fileFormats/{document.SIM}input")[0]
        self.assertTrue((export.parent / mesh.get("fileName")).is_file())
        material = loaded.find(f"{document.SIM}fileFormats/{document.SIM}materialData")
        self.assertEqual(
            schema.serialize(schema.parse((export.parent / material.get("file")).read_bytes())),
            job.MaterialXML,
        )

    def test_quadratic_mesh_mapping(self):
        import Fem
        import h5py
        import numpy as np
        from femsolver.opencfs import mesh, schema

        job = self.solver()
        fm = Fem.FemMesh()
        coords = [
            (0, 0, 0),
            (1000, 0, 0),
            (0, 1000, 0),
            (0, 0, 1000),
            (500, 0, 0),
            (500, 500, 0),
            (0, 500, 0),
            (0, 0, 500),
            (500, 0, 500),
            (0, 500, 500),
        ]
        ids = [fm.addNode(*point, 5 * i + 2) for i, point in enumerate(coords)]
        smesh = [ids[i] for i in (0, 2, 1, 3, 6, 5, 4, 7, 9, 8)]
        fm.addVolume(smesh, 72)
        fm.addGroupElements(fm.addGroup("pin", "Node"), [ids[0]])
        job.Mesh = self.doc.addObject("Fem::FemMeshObject", "Mesh")
        job.Mesh.FemMesh = fm
        self.assertEqual(tuple(fm.getElementNodes(72)), tuple(smesh))
        self.assertEqual(tuple(fm.getElementNodes(72, True)), tuple(ids))
        file = self.base / "mesh.cfs"
        mesh.write_mesh(job, file, schema.parse(job.InputXML))
        with h5py.File(file) as h5:
            np.testing.assert_equal(h5["FreeCAD/NodeIds"][:], ids)
            np.testing.assert_equal(h5["FreeCAD/ElementIds"][:], [72])
            np.testing.assert_equal(h5["Mesh/Elements/Connectivity"][0], range(1, 11))
            np.testing.assert_equal(h5["Mesh/Elements/Types"][:], [10])
            np.testing.assert_allclose(h5["Mesh/Nodes/Coordinates"][:], np.array(coords) * 0.001)
            np.testing.assert_equal(h5["Mesh/Groups/pin/Nodes"][:], [1])

    @unittest.skipUnless(CFS and CFSDAT, "Select official cfs and cfsdat executables")
    def test_all_guided_runs_and_reference_values(self):
        import numpy as np
        from vtkmodules.util.numpy_support import vtk_to_numpy
        from femsolver.opencfs import document, results
        from femsolver.run import run_fem_solver

        self.assertEqual(len(document.families()), 20)
        analysis = ObjectsFem.makeAnalysis(self.doc)
        solver = self.solver()
        analysis.addObject(solver)
        for family in document.families():
            with self.subTest(family=family):
                job = solver
                if family == "CFSdat":
                    job = ObjectsFem.makeOpenCFSDatPipeline(self.doc)
                job.Proxy.loadExample(job, family)
                job.Executable = CFSDAT if family == "CFSdat" else CFS
                if family == "CFSdat":
                    job.Proxy.run(job, self.base)
                else:
                    run_fem_solver(job, str(self.base), blocking=True)
                self.assertEqual(job.RunStatus, "Completed")
                self.assertTrue(results.response_options(job.Results))
                if family == "Mechanical–acoustic":
                    np.testing.assert_allclose(
                        job.Results[0].StepValues,
                        [
                            160.87780652,
                            252.45307957,
                            617.64550437,
                            731.54420373,
                            1039.21641416,
                            1075.84487814,
                            1288.35430043,
                            1409.40146698,
                            1599.66106325,
                            1749.91967364,
                            1829.56985950,
                            1938.64785251,
                        ],
                        rtol=2e-6,
                    )
                if family == "CFSdat":
                    grid = job.Results[0].Data.GetBlock(0)
                    transformed = vtk_to_numpy(grid.GetCellData().GetArray("Region/vecConst.real"))
                    np.testing.assert_allclose(
                        transformed[:4],
                        [[2.5, 0.5, 2.5], [1, 1, 1], [8 / 3, 2 / 3, 1], [0.75, 0.75, 2.5]],
                        rtol=2e-6,
                    )

    @unittest.skipUnless(CFS, "Select the official cfs executable")
    def test_complex_harmonic_and_reruns(self):
        import numpy as np
        from vtkmodules.util.numpy_support import vtk_to_numpy
        from femsolver.opencfs import results, schema

        job = self.solver()
        case = schema.RESOURCES / "examples/validation/PistonComplex1D/input.xml"
        job.Proxy.importXML(job, case)
        job.Executable = str(self.base / "missing-cfs")
        with self.assertRaises(FileNotFoundError):
            job.Proxy.run(job, self.base)
        failed = Path(job.LastRunDirectory)
        self.assertIn("Failed", job.RunStatus)
        job.Executable = CFS
        run = job.Proxy.run(job, self.base, blocking=False)
        cancelled = Path(job.LastRunDirectory)
        run.cancel()
        self.assertTrue(run.done)
        self.assertIn("Cancelled", job.RunStatus)
        job.Proxy.run(job, self.base)
        self.assertEqual(len({failed, cancelled, Path(job.LastRunDirectory)}), 3)
        self.assertTrue((failed / "run.log").is_file())
        self.assertEqual(job.Results[0].StepValues, [1000.0])
        frame = job.Results[0].Data.GetBlock(0)
        points = frame.GetPointData()
        real = vtk_to_numpy(points.GetArray("waterEl/acouPressure.real"))
        imag = vtk_to_numpy(points.GetArray("waterEl/acouPressure.imag"))
        indices = [0, 100, 200, 401]
        np.testing.assert_allclose(
            real[indices], [-824563.7332, -1911107.0241, 1232403.8912, -1346968.8581], rtol=2e-5
        )
        np.testing.assert_allclose(
            imag[indices], [3260482.4488, -27243.56146, -2448425.9393, 2182187.6186], rtol=2e-5
        )
        magnitude = np.hypot(real, imag)
        option = next(
            k
            for k in results.response_options(job.Results)
            if k.endswith("/waterEl/acouPressure.abs/1")
        )
        np.testing.assert_allclose(
            results.response_range(job.Results, option, 0),
            [np.nanmin(magnitude), np.nanmax(magnitude)],
        )

    @unittest.skipUnless(CFS and CFSDAT, "Select official cfs and cfsdat executables")
    def test_pipeline_simulation_chain_and_design_response(self):
        import numpy as np
        from femexploration import model
        from femexploration.evaluate import Evaluator
        from femsolver.opencfs import results

        analysis = ObjectsFem.makeAnalysis(self.doc)
        source = self.solver()
        stage = ObjectsFem.makeOpenCFSDatPipeline(self.doc)
        final = self.solver()
        for job in (source, stage, final):
            analysis.addObject(job)
            job.Executable = CFSDAT if job == stage else CFS
        stage.InputXML = """<cfsdat xmlns="http://www.cfs++.org/simulation"><pipeline>
          <stepValueDefinition><startStop><startStep value="0"/><numSteps value="1"/>
          <startTime value="0"/><delta value="1"/><deleteOffset value="no"/></startStop></stepValueDefinition>
          <meshInput id="mesh" gridType="fullGrid"><inputFile><hdf5 fileName="upstream.cfs"/>
          </inputFile></meshInput><meshOutput id="processed" inputFilterIds="mesh">
          <outputFile><hdf5 externalFiles="yes"/></outputFile><saveResults>
          <result resultName="mechDisplacement"><allRegions/></result>
          </saveResults></meshOutput></pipeline></cfsdat>"""
        stage.InputStage, stage.StageInput = source, "upstream.cfs"
        final.InputStage, final.StageInput = stage, "mesh.cfs"
        spec = model.StudySpec(analysis=analysis.Name, solver=final.Name)
        evaluator = Evaluator(self.doc, spec)
        evaluator._solve(str(self.base))
        for job in (source, stage, final):
            self.assertEqual(job.RunStatus, "Completed")
        key = next(
            k
            for k in results.response_options(final.Results)
            if k.endswith("/mech/mechDisplacement.real/magnitude")
        )
        response = model.Response(name="Peak", source=model.RESULT_STAT, quantity=key)
        expected = results.response_range(final.Results, key, -1)[1]
        self.assertGreater(expected, 0)
        self.assertAlmostEqual(expected, evaluator._extract_result_stat(response))
        history = next(o for o in final.Results if hasattr(o, "OpenCFSHistory"))
        history_key = next(iter(results.response_options([history])))
        old_history = results.response_range([history], history_key, -1)
        saved = self.base / "stages.FCStd"
        self.doc.recompute()
        self.doc.saveAs(str(saved))
        final_name = final.Name
        self.close()
        self.doc = App.openDocument(str(saved))
        restored = self.doc.getObject(final_name)
        np.testing.assert_allclose(results.response_range(restored.Results, key, -1)[1], expected)
        np.testing.assert_allclose(
            results.response_range(restored.Results, history_key, -1), old_history
        )

    @unittest.skipUnless(CFS, "Select the official cfs executable")
    def test_piezo_unit_cube(self):
        import Fem
        import Part
        import numpy as np
        from vtkmodules.util.numpy_support import vtk_to_numpy
        from femsolver.opencfs import schema

        job = self.solver()
        job.Proxy.importXML(job, schema.RESOURCES / "examples/validation/PiezoUnitCube/input.xml")
        box = self.doc.addObject("Part::Feature", "Cube")
        box.Shape = Part.makeBox(1000, 1000, 1000)
        coords = [
            (0, 0, 0),
            (1, 0, 0),
            (1, 1, 0),
            (0, 1, 0),
            (0, 0, 1),
            (1, 0, 1),
            (1, 1, 1),
            (0, 1, 1),
        ]
        fm = Fem.FemMesh()
        for i, xyz in enumerate(coords, 1):
            fm.addNode(*(1000 * n for n in xyz), i)
        fm.addVolume([1, 4, 3, 2, 5, 8, 7, 6], 101)
        for name, node in (("P_SWB", 1), ("P_SEB", 2), ("P_NWB", 4)):
            fm.addGroupElements(fm.addGroup(name, "Node"), [node])
        job.Mesh = self.doc.addObject("Fem::FemMeshObject", "Mesh")
        job.Mesh.FemMesh = fm
        job.SelectionNames = ["S_B", "S_T"]
        job.GeometrySelections = [(box, ["Face5", "Face6"])]
        job.Executable = CFS
        job.Proxy.run(job, self.base)
        array = job.Results[0].Data.GetBlock(0).GetPointData().GetArray("Vol/mechDisplacement.real")
        displacement = vtk_to_numpy(array)
        # 1 m cube, +1 MV at the top. The electric field points in negative z.
        np.testing.assert_allclose(
            displacement[4:, 2] - displacement[:4, 2], -2.88999266e-4, rtol=1e-5
        )

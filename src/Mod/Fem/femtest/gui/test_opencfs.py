# SPDX-License-Identifier: LGPL-2.1-or-later
"""Exercise the FEM task editor through its shared document and schema model."""

import os
import tempfile
import unittest
from unittest.mock import patch

import FreeCAD as App
import ObjectsFem
from PySide import QtGui


class TestOpenCFSEditor(unittest.TestCase):
    def setUp(self):
        from femsolver.opencfs.editor import Panel

        self.doc = App.newDocument("OpenCFSEditor")
        self.addCleanup(App.closeDocument, self.doc.Name)
        self.panel = Panel
        self.job = ObjectsFem.makeSolverOpenCFS(self.doc)

    def test_panel_stops_when_job_is_removed(self):
        panel = self.panel(self.job)
        self.addCleanup(panel.form.deleteLater)
        self.doc.removeObject(self.job.Name)
        panel.update_status()
        self.assertFalse(panel.timer.isActive())

    def test_guided_edit_and_pipeline_connections(self):
        panel = self.panel(self.job)
        self.addCleanup(panel.form.deleteLater)
        row = next(
            row
            for row, node, kind, attr in panel.guided.items.values()
            if attr == "value" and node.get(attr) == "x-0.5"
        )
        panel.guided.tree.setCurrentItem(row)
        with patch.object(QtGui.QInputDialog, "getText", return_value=("2*(x-0.5)", True)):
            panel.guided.edit()
        self.assertIn("2*(x-0.5)", self.job.InputXML)
        self.assertTrue(
            any(item.text(1) == "2*(x-0.5)" for item, *_ in panel.advanced.items.values())
        )
        pipeline = ObjectsFem.makeOpenCFSDatPipeline(self.doc)
        panel = self.panel(pipeline)
        self.addCleanup(panel.form.deleteLater)
        panel.upstream_filter.setCurrentText("multScalar")
        panel.downstream_filter.setCurrentText("BinaryOperations")
        panel.connect_filters(False)
        output = panel.roots["CFSdat"].xpath('//*[@id="BinaryOperations"]')[0]
        self.assertNotIn("multScalar", output.get("inputFilterIds").split(","))
        panel.connect_filters(True)
        self.assertIn("multScalar", output.get("inputFilterIds").split(","))
        panel.validate()

    @unittest.skipUnless(
        os.environ.get("FREECAD_OPENCFS_BIN"), "Select the official cfs executable"
    )
    def test_history_plot(self):
        self.job.Executable = os.environ["FREECAD_OPENCFS_BIN"]
        with tempfile.TemporaryDirectory() as tmp:
            self.job.Proxy.run(self.job, tmp)
            history = next(o for o in self.job.Results if hasattr(o, "OpenCFSHistory"))
            self.assertTrue(history.ViewObject.Proxy.doubleClicked(history.ViewObject))
            from FreeCAD.Plot import Plot

            figure = Plot.getPlot()
            self.assertEqual(len(figure.axes.lines), history.Table.GetNumberOfColumns() - 1)
            self.assertEqual(figure.axes.get_xlabel(), history.Table.GetColumnName(0))

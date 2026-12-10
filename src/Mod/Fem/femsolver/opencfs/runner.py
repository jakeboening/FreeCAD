# SPDX-License-Identifier: LGPL-2.1-or-later
"""Shared process lifecycle for task panels, FreeCADCmd and design exploration."""

import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time

import FreeCAD as App
from PySide import QtCore

from .document import _collect, contained

_active = {}


def _key(obj):
    return obj.Document.Name, obj.Name


def active(obj):
    return _active.get(_key(obj))


def _chain(obj):
    jobs = []
    while obj:
        if obj in jobs:
            raise ValueError("Cyclic openCFS input stages")
        if getattr(getattr(obj, "Proxy", None), "kind", None) not in ("Simulation", "CFSdat"):
            raise ValueError("Input stage must be an openCFS solver or CFSdat pipeline")
        jobs.append(obj)
        obj = obj.InputStage
    return list(reversed(jobs))


def output_files(directory):
    import h5py

    files = []
    for file in sorted((Path(directory) / "results_hdf5").glob("*")):
        if file.is_file() and h5py.is_hdf5(file):
            with h5py.File(file) as h5:
                if "Mesh" in h5:
                    files.append(file)
    return files


class Run:
    def __init__(self, obj, working_dir):
        self.jobs = _chain(obj)
        self.keys = [_key(job) for job in self.jobs]
        if any(key in _active for key in self.keys):
            raise RuntimeError("An openCFS stage is already running")
        self.working_dir = working_dir
        self.index = 0
        self.process = None
        self.directory = None
        self.log = None
        self.error = None
        self.done = False
        self.cancelled = False
        self.timer = None
        self.results = []
        _active.update((key, self) for key in self.keys)
        App.addDocumentObserver(self)

    def slotDeletedObject(self, obj):
        if obj in self.jobs:
            self.cancel()

    def slotDeletedDocument(self, doc):
        if any(name == doc.Name for name, _ in self.keys):
            self.cancel()

    @property
    def job(self):
        return self.jobs[self.index]

    def _start(self):
        from femsolver import settings

        job = self.job
        parent = self.working_dir or job.WorkingDirectory or App.getUserCachePath()
        Path(parent).mkdir(parents=True, exist_ok=True)
        self.directory = Path(tempfile.mkdtemp(prefix=job.Name + "-", dir=parent)).resolve()
        job.LastRunDirectory = str(self.directory)
        job.RunStatus = "Preparing"
        self.log = (self.directory / "run.log").open("wb")
        kind = "OpenCFS" if job.Proxy.kind == "Simulation" else "CFSdat"
        exe = shutil.which(job.Executable) if job.Executable else settings.get_binary(kind, True)
        if not exe:
            raise FileNotFoundError(f"Set the {kind} executable path for {job.Label}")
        self.input = contained(self.directory, job.InputName or "input.xml")
        job.Proxy.exportXML(job, self.input, base_dir=self.directory)
        if job.InputStage:
            stage_dir = Path(job.InputStage.LastRunDirectory)
            files = output_files(stage_dir / Path(job.InputStage.InputName).parent)
            if job.StageOutput:
                source = contained(stage_dir, job.StageOutput)
            elif len(files) == 1:
                source = files[0]
            else:
                raise ValueError("Select the output file from the upstream stage")
            if not job.StageInput:
                raise ValueError("Set StageInput to the downstream XML input filename")
            dest = contained(self.directory, self.input.parent / job.StageInput)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, dest)
            if source.suffix.lower() in (".cfs", ".h5", ".hdf5", ".h5ref"):
                for dependency in _collect(source, stage_dir) - {source}:
                    target = contained(
                        self.directory, dest.parent / os.path.relpath(dependency, source.parent)
                    )
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(dependency, target)
        command = [str(Path(exe).resolve()), "--noColor", "-p", self.input.name, self.input.stem]
        self.log.write((repr(command) + "\n").encode())
        self.log.flush()
        self.process = subprocess.Popen(
            command,
            cwd=self.input.parent,
            stdout=self.log,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=os.name == "posix",
        )
        job.RunStatus = "Running"

    def _import(self):
        from .results import import_file

        job = self.job
        doc = job.Document
        old = list(job.Results)
        before = {o.Name for o in doc.Objects}
        objects = []
        try:
            for file in output_files(self.input.parent):
                objects.extend(import_file(doc, file))
            analysis = next((a for a in job.InList if a.isDerivedFrom("Fem::FemAnalysis")), None)
            if analysis:
                for obj in objects:
                    analysis.addObject(obj)
            job.Results = objects
        except Exception:
            for obj in reversed(doc.Objects):
                if obj.Name not in before:
                    doc.removeObject(obj.Name)
            raise
        for obj in old:
            if obj and (hasattr(obj, "OpenCFSSequence")):
                doc.removeObject(obj.Name)
        self.results = objects
        doc.recompute()

    def _finish(self, error=None):
        App.removeDocumentObserver(self)
        self.error = error
        if self.log is not None:
            if error:
                self.log.write((str(error) + "\n").encode(errors="replace"))
            self.log.close()
            self.log = None
        if error:
            label = "Cancelled" if self.cancelled else "Failed"
            for doc_name, name in self.keys[self.index :]:
                doc = App.listDocuments().get(doc_name)
                obj = doc.getObject(name) if doc else None
                if obj is not None and obj in self.jobs:
                    obj.RunStatus = f"{label}: {error}"
            App.Console.PrintError(f"openCFS: {error}\n")
        if self.timer:
            self.timer.stop()
            self.timer.deleteLater()
        for key in self.keys:
            _active.pop(key, None)
        self.done = True

    def poll(self):
        if self.done:
            return
        try:
            if self.cancelled:
                raise RuntimeError("Run cancelled")
            if self.process is None:
                self._start()
            code = self.process.poll()
            if code is None:
                return
            if code:
                raise RuntimeError(
                    f"Process exited with code {code}. See {self.directory / 'run.log'}"
                )
            self._import()
            self.job.RunStatus = "Completed"
            self.log.close()
            self.log = None
            self.process = None
            if self.index + 1 == len(self.jobs):
                self._finish()
            else:
                self.index += 1
        except Exception as exc:
            self._finish(exc)

    def cancel(self):
        if self.done:
            return
        self.cancelled = True
        child = self.process
        if child and child.poll() is None:
            try:
                if os.name == "posix":
                    os.killpg(child.pid, signal.SIGKILL)
                else:
                    child.kill()
            except ProcessLookupError:
                pass
            child.wait()
        self.poll()


def run(obj, working_dir=None, blocking=True):
    handle = Run(obj, working_dir)
    handle.poll()
    if blocking:
        while not handle.done:
            if App.GuiUp:
                QtCore.QCoreApplication.processEvents()
            time.sleep(0.025)
            handle.poll()
    elif not handle.done:
        handle.timer = QtCore.QTimer()
        handle.timer.timeout.connect(handle.poll)
        handle.timer.start(75)
    if handle.error is not None:
        raise handle.error
    return handle

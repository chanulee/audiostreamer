"""Headless renders of the case for design review (VTK, offscreen).

  ../../rendering/.venv/bin/python tools/render_case.py params.json out_prefix [views]

params.json: case parameters (missing keys use case_cad.DEFAULTS).
Writes <out_prefix>_<view>.png for each view:
  top      3/4 view of the top shell, soft studio light
  rake     top shell from above under a low raking light (shows waviness)
  layers   top shell from above, coloured by 0.2 mm print layer bands from
           the split face (what the slicer sees: stray islands = bad)
  front    connector face
  bottom   bottom shell from below, 3/4
  blayers  bottom shell from below, layer bands
  inside   top shell from below (cavity ceilings that need support)
  ceil     top shell from below, 0.4 mm height bands
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import numpy as np  # noqa: E402
import case_cad  # noqa: E402
import case_server  # noqa: E402
import vtkmodules.vtkRenderingOpenGL2  # noqa: E402,F401
import vtkmodules.vtkInteractionStyle  # noqa: E402,F401
from vtkmodules.vtkCommonCore import vtkPoints, vtkFloatArray  # noqa: E402
from vtkmodules.vtkCommonDataModel import vtkPolyData, vtkCellArray  # noqa: E402
from vtkmodules.vtkFiltersCore import vtkPolyDataNormals  # noqa: E402
from vtkmodules.vtkRenderingCore import (vtkActor, vtkPolyDataMapper, vtkRenderer,  # noqa: E402
                                         vtkRenderWindow, vtkLight, vtkWindowToImageFilter)
from vtkmodules.vtkIOImage import vtkPNGWriter  # noqa: E402


def polydata(pos, idx, scalars=None):
    pts = vtkPoints()
    pts.SetNumberOfPoints(len(pos))
    for i, p in enumerate(pos):
        pts.SetPoint(i, float(p[0]), float(p[1]), float(p[2]))
    cells = vtkCellArray()
    for t in idx:
        cells.InsertNextCell(3)
        for v in t:
            cells.InsertCellPoint(int(v))
    pd = vtkPolyData()
    pd.SetPoints(pts)
    pd.SetPolys(cells)
    if scalars is not None:
        arr = vtkFloatArray()
        arr.SetNumberOfValues(len(scalars))
        for i, s in enumerate(scalars):
            arr.SetValue(i, float(s))
        pd.GetPointData().SetScalars(arr)
    n = vtkPolyDataNormals()
    n.SetInputData(pd)
    n.SetFeatureAngle(35)
    n.SplittingOn()
    n.Update()
    return n.GetOutput()


def render(pd, cam, out, lights, color=(0.85, 0.81, 0.76), scalars=False, size=(1400, 1050)):
    m = vtkPolyDataMapper()
    m.SetInputData(pd)
    if scalars:
        from vtkmodules.vtkCommonCore import vtkLookupTable
        lut = vtkLookupTable()
        lut.SetNumberOfTableValues(2)
        lut.SetTableValue(0, 0.20, 0.55, 0.25, 1)
        lut.SetTableValue(1, 0.55, 0.85, 0.45, 1)
        lut.Build()
        m.SetLookupTable(lut)
        m.SetScalarRange(0, 1)
        m.SetInterpolateScalarsBeforeMapping(True)
    else:
        m.ScalarVisibilityOff()
    a = vtkActor()
    a.SetMapper(m)
    pr = a.GetProperty()
    pr.SetColor(*color)
    pr.SetSpecular(0.15)
    pr.SetSpecularPower(20)
    pr.SetDiffuse(0.9)
    pr.SetAmbient(0.12)
    r = vtkRenderer()
    r.SetBackground(0.06, 0.06, 0.06)
    r.AddActor(a)
    r.AutomaticLightCreationOff()
    for pos_, inten in lights:
        L = vtkLight()
        L.SetLightTypeToSceneLight()
        L.SetPosition(*pos_)
        L.SetFocalPoint(16, -15, 3)
        L.SetIntensity(inten)
        r.AddLight(L)
    c = r.GetActiveCamera()
    c.SetFocalPoint(*cam[1])
    c.SetPosition(*cam[0])
    c.SetViewUp(*cam[2])
    if len(cam) > 3:
        c.SetParallelProjection(True)
        c.SetParallelScale(cam[3])
    else:
        c.SetViewAngle(22)
    w = vtkRenderWindow()
    w.SetOffScreenRendering(1)
    w.SetSize(*size)
    w.SetMultiSamples(8)
    w.AddRenderer(r)
    w.Render()
    f = vtkWindowToImageFilter()
    f.SetInput(w)
    f.Update()
    pw = vtkPNGWriter()
    pw.SetFileName(out)
    pw.SetInputConnection(f.GetOutputPort())
    pw.Write()


def main():
    params = json.loads(Path(sys.argv[1]).read_text()) if sys.argv[1] != "-" else {}
    prefix = sys.argv[2]
    views = sys.argv[3].split(",") if len(sys.argv) > 3 else ["top", "rake", "layers", "front", "bottom", "blayers"]
    D = json.loads((HERE / "pcba.json").read_text())
    shapes, info = case_cad.build(dict(params), D)
    P = {**case_cad.DEFAULTS, **params}
    split, lay = float(P["split"]), float(P.get("layerH", 0.2)) or 0.2
    print(json.dumps({"warnings": info["warnings"], "screw": info["screw"]}, ensure_ascii=False))
    top = case_server.mesh_fast(shapes["top"], 1.5)
    bot = case_server.mesh_fast(shapes["bottom"], 1.5)
    soft = [((-60, -120, 160), 0.75), ((90, 40, 90), 0.35), ((-20, 60, 140), 0.3)]
    F = (16, -15, 3)
    for v in views:
        out = f"{prefix}_{v}.png"
        if v == "top":
            render(polydata(*top[:2]), ((-25, -125, 95), F, (0, 0, 1)), out, soft)
        elif v == "rake":
            render(polydata(*top[:2]), ((16, -15, 200), F, (0, 1, 0), 36), out,
                   [((-200, -15, 18), 1.0), ((16, -15, 200), 0.12)])
        elif v == "layers":
            pos, idx = top[:2]
            band = np.floor((pos[:, 2] - split) / lay + 1e-6) % 2
            render(polydata(pos, idx, band), ((16, -15, 200), F, (0, 1, 0), 36), out,
                   [((16, -15, 200), 1.0)], scalars=True)
        elif v == "front":
            render(polydata(*top[:2]) if False else polydata(np.vstack([top[0], bot[0]]),
                   np.vstack([top[1], bot[1] + len(top[0])])), ((16, -140, 20), (16, -40, 2), (0, 0, 1)), out, soft)
        elif v == "inside":
            # top shell from below: the cavity ceilings the slicer supports
            render(polydata(*top[:2]), ((-20, -100, -110), F, (0, 0, 1)), out,
                   [((-60, -120, -160), 0.8), ((90, 40, -90), 0.4), ((0, 0, -200), 0.3)])
        elif v == "ceil":
            # top shell from below, coloured by height band of 0.4 mm: every
            # colour change inside is another support height
            pos, idx = top[:2]
            band = np.floor((pos[:, 2] - split) / 0.4 + 1e-6) % 2
            render(polydata(pos, idx, band), ((16, -15, -200), F, (0, 1, 0), 36), out,
                   [((16, -15, -200), 1.0)], scalars=True)
        elif v == "bottom":
            render(polydata(*bot[:2]), ((-25, -110, -95), F, (0, 0, -1)), out,
                   [((-60, -120, -160), 0.8), ((90, 40, -90), 0.35)])
        elif v == "blayers":
            pos, idx = bot[:2]
            band = np.floor((split - pos[:, 2]) / lay + 1e-6) % 2
            render(polydata(pos, idx, band), ((16, -15, -200), F, (0, 1, 0), 36), out,
                   [((16, -15, -200), 1.0)], scalars=True)
        print(out)


if __name__ == "__main__":
    main()

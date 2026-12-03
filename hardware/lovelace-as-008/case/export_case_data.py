"""Export AS-008 PCBA geometry for the case designer (case.html).

Writes pcba.json (board outline, holes, per-part model bounds) and two binary
STLs (board body, components). Run with the rendering Python environment:
  ../rendering/.venv/bin/python export_case_data.py
"""

import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "rendering"))
import render_svg as r  # noqa: E402


def main():
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.StlAPI import StlAPI_Writer
    from OCP.TopoDS import TopoDS_Compound

    r.load_occ()
    board_path = HERE.parent / "lovelace-as-008.kicad_pcb"
    board = r.parse_board(board_path.read_text())
    body, thickness = r.board_body(board)
    cache = r.TOOL_DIR / ".models" / r.MODEL_REV
    parts, holes, loaded = [], [], {}
    comp = TopoDS_Compound()
    builder = r.Builder()
    builder.MakeCompound(comp)
    for fp in r.children(board, "footprint"):
        ref = r.reference(fp)
        for pad in r.children(fp, "pad"):
            drill = r.field(pad, "drill")
            if drill and drill[0] != "oval":
                x, y, *_ = r.numbers(pad, "at", (0, 0))
                x, y = r.position(fp, x, y)
                holes.append(dict(ref=ref, x=round(x, 3), y=round(y, 3),
                                  d=float(drill[0])))
        for model in r.children(fp, "model"):
            if "hide" in model:
                continue
            path = r.model_path(model, board_path, cache, False)
            if path not in loaded:
                reader = r.Reader()
                if reader.ReadFile(str(path)) != r.Done or \
                        reader.TransferRoots() == 0:
                    raise ValueError(f"Cannot read {path}")
                loaded[path] = reader.OneShape()
            part = r.placed_model(loaded[path], model, fp, thickness)
            builder.Add(comp, part)
            box = Bnd_Box()
            BRepBndLib.Add_s(part, box, False)
            x0, y0, z0, x1, y1, z1 = box.Get()
            parts.append(dict(ref=ref, model=path.name,
                              box=[round(v, 3) for v in
                                   (x0, y0, z0, x1, y1, z1)]))
    for shape, name in ((body, "board"), (comp, "parts")):
        BRepMesh_IncrementalMesh(shape, 0.08, False, 0.4)
        writer = StlAPI_Writer()
        writer.ASCIIMode = False
        writer.Write(shape, str(HERE / f"pcba-{name}.stl"))
    xs = [p for e in r.children(board, "gr_line")
          if r.field(e, "layer") == ["Edge.Cuts"]
          for p in (r.numbers(e, "start")[0], r.numbers(e, "end")[0])]
    ys = [p for e in r.children(board, "gr_line")
          if r.field(e, "layer") == ["Edge.Cuts"]
          for p in (r.numbers(e, "start")[1], r.numbers(e, "end")[1])]
    # Y-up board space (position() already flips Y), same as the STLs.
    out = dict(board=[min(xs), -max(ys), max(xs), -min(ys)],
               thickness=thickness,
               holes=holes, parts=parts)
    (HERE / "pcba.json").write_text(json.dumps(out, indent=1))
    print(f"{len(parts)} parts, {len(holes)} round holes")


if __name__ == "__main__":
    main()

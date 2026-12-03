"""Export a detailed AS-008 PCBA for the render studio (studio.html).

Writes, next to this file:
  pcba.glb          board body + every placed STEP model, meshed per face with
                    the STEP's own XCAF colours, one mesh per unique model and
                    one node per placement (glTF 2.0, metres, Y up; the same
                    board space as the case designer's assembly GLB)
  board-top.png     layer masks of the top side, KiCad screen orientation:
  board-bottom.png    R = copper (tracks, zones, pads, vias), G = solder-mask
                    opening, B = silkscreen (already clipped by the openings)

The studio turns the masks into albedo / roughness / metalness / normal maps,
so mask colour, silk colour and surface finish can change without re-export.

  ../../rendering/.venv/bin/python export_pcba.py [--deflection 0.012]
"""

import argparse
import json
import math
import struct
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
BOARD_DIR = HERE.parent.parent
sys.path.insert(0, str(BOARD_DIR / "rendering"))
import render_svg as r  # noqa: E402

PX_PER_MM = 48     # final texture density
SS = 3             # supersampling for antialiased edges
MASK_GROW = 0.04   # solder-mask expansion (mm)


# ------------------------------------------------------------ board layers
def fp_xy(fp, x, y):
    """Footprint-local -> KiCad screen coordinates (mm, Y down)."""
    if fp is None:
        return x, y
    wx, wy = r.position(fp, x, y)
    return wx, -wy


def rot(u, v, deg):
    a = math.radians(deg)
    return u * math.cos(a) + v * math.sin(a), -u * math.sin(a) + v * math.cos(a)


def rounded_rect(w, h, rad, n=6):
    rad = max(0.0, min(rad, w / 2, h / 2))
    pts = []
    for cx, cy, a0 in ((w / 2 - rad, h / 2 - rad, 0), (-w / 2 + rad, h / 2 - rad, 90),
                       (-w / 2 + rad, -h / 2 + rad, 180), (w / 2 - rad, -h / 2 + rad, 270)):
        for i in range(n + 1):
            a = math.radians(a0 + 90 * i / n)
            pts.append((cx + rad * math.cos(a), cy + rad * math.sin(a)))
    return pts


def pad_polygon(fp, pad, grow=0.0):
    shape = pad[3]
    x, y, *ang = r.numbers(pad, "at", (0, 0))
    ang = ang[0] if ang else 0.0
    w, h = r.numbers(pad, "size")
    w, h = w + 2 * grow, h + 2 * grow
    if shape == "rect":
        local = rounded_rect(w, h, grow)
    elif shape == "roundrect":
        ratio = r.numbers(pad, "roundrect_rratio", (0.25,))[0]
        local = rounded_rect(w, h, min(w, h) * ratio + grow)
    elif shape in ("circle", "oval"):
        local = rounded_rect(w, h, min(w, h) / 2, 12)
    else:
        raise ValueError(f"unsupported pad shape {shape}")
    cx, cy = fp_xy(fp, x, y)
    # pad angle in the file already includes the footprint orientation
    return [(cx + du, cy + dv) for du, dv in (rot(u, v, ang) for u, v in local)]


def pad_layers(pad):
    return r.field(pad, "layers")


def on(layers, side, kind):
    return f"{side}.{kind}" in layers or f"*.{kind}" in layers


def silk_items(board, layer):
    import silk_geometry as sg
    out = []
    for parent in [None, *r.children(board, "footprint")]:
        for item in board if parent is None else parent:
            if not isinstance(item, list) or r.field(item, "layer") != [layer]:
                continue
            kind = item[0]
            if kind in ("gr_text", "fp_text", "property"):
                it = list(item)
                k = 2 if kind in ("property", "fp_text") else 1
                if parent is not None and "${REFERENCE}" in str(it[k]):
                    it[k] = it[k].replace("${REFERENCE}", r.reference(parent))
                out.extend(sg.text_paths(it, parent))
                continue
            width = r.numbers(r.field(item, "stroke"), "width", (.12,))[0]
            fill = r.field(item, "fill") in (["yes"], ["solid"])
            if kind.endswith("_poly"):
                pts = [r.numbers(["p", n], "xy") for n in r.field(item, "pts")]
                pts += pts[:1]
            elif kind.endswith("_line"):
                pts = [r.numbers(item, "start"), r.numbers(item, "end")]
            elif kind.endswith("_rect"):
                (x, y), (u, v) = r.numbers(item, "start"), r.numbers(item, "end")
                pts = [(x, y), (u, y), (u, v), (x, v), (x, y)]
            elif kind.endswith("_circle"):
                x, y = r.numbers(item, "center")
                u, v = r.numbers(item, "end")
                rad = math.hypot(x - u, y - v)
                pts = [(x + rad * math.cos(i * math.pi / 32),
                        y + rad * math.sin(i * math.pi / 32)) for i in range(65)]
            else:
                continue
            if parent is not None:
                pts = [fp_xy(parent, *p) for p in pts]
            out.append((pts, fill, width))
    return out


def layer_masks(board, side, x0, y0, wmm, hmm):
    s = PX_PER_MM * SS
    size = (int(round(wmm * PX_PER_MM)) * SS, int(round(hmm * PX_PER_MM)) * SS)
    P = lambda pts: [((x - x0) * s, (y - y0) * s) for x, y in pts]  # noqa: E731
    cu, op, silk = (Image.new("L", size, 0) for _ in range(3))
    dc, do, ds = ImageDraw.Draw(cu), ImageDraw.Draw(op), ImageDraw.Draw(silk)

    def stroke(d, pts, width):
        pts = P(pts)
        w = max(1, int(round(width * s)))
        d.line(pts, fill=255, width=w, joint="curve")
        rr = width * s / 2
        for x, y in pts:
            d.ellipse((x - rr, y - rr, x + rr, y + rr), fill=255)

    layer = f"{side}.Cu"
    for seg in r.children(board, "segment"):
        if r.field(seg, "layer") == [layer]:
            stroke(dc, [r.numbers(seg, "start"), r.numbers(seg, "end")],
                   r.numbers(seg, "width")[0])
    for zone in r.children(board, "zone"):
        for fpoly in r.children(zone, "filled_polygon"):
            if r.field(fpoly, "layer") == [layer]:
                pts = [r.numbers(["p", n], "xy") for n in r.field(fpoly, "pts")]
                dc.polygon(P(pts), fill=255)
    drills = []
    for via in r.children(board, "via"):
        x, y = r.numbers(via, "at")
        d = r.numbers(via, "size")[0] / 2 * s
        cx, cy = (x - x0) * s, (y - y0) * s
        dc.ellipse((cx - d, cy - d, cx + d, cy + d), fill=255)
        tenting = r.children(via, "tenting")
        tent = r.field(tenting[0], "front" if side == "F" else "back") if tenting else ()
        if list(tent) == ["no"]:
            do.ellipse((cx - d, cy - d, cx + d, cy + d), fill=255)
        drills.append((x, y, r.numbers(via, "drill")[0] / 2))
    for fp in r.children(board, "footprint"):
        for pad in r.children(fp, "pad"):
            ly = pad_layers(pad)
            if on(ly, side, "Cu") and pad[2] != "np_thru_hole":
                dc.polygon(P(pad_polygon(fp, pad)), fill=255)
            if on(ly, side, "Mask"):
                do.polygon(P(pad_polygon(fp, pad, MASK_GROW)), fill=255)
            drill = r.field(pad, "drill")
            if drill and drill[0] != "oval":
                x, y, *_ = r.numbers(pad, "at", (0, 0))
                drills.append((*fp_xy(fp, x, y), float(drill[0]) / 2))
    for pts, fill, width in silk_items(board, f"{side}.SilkS"):
        if fill and len(pts) > 2:
            ds.polygon(P(pts), fill=255)
            if width > 0:
                stroke(ds, pts, width)
        else:
            stroke(ds, pts, width)
    for x, y, rad in drills:   # holes are cut in the mesh; keep their rims clean
        cx, cy, d = (x - x0) * s, (y - y0) * s, rad * s
        for im in (cu, op, silk):
            ImageDraw.Draw(im).ellipse((cx - d, cy - d, cx + d, cy + d), fill=0)
    a_cu, a_op, a_silk = (np.asarray(im, dtype=np.float32) for im in (cu, op, silk))
    a_silk = a_silk * (1 - a_op / 255)       # fabs clip silk off pad openings
    rgb = np.stack([a_cu, a_op, a_silk], -1).clip(0, 255).astype(np.uint8)
    img = Image.fromarray(rgb, "RGB").resize((size[0] // SS, size[1] // SS),
                                             Image.Resampling.BOX)
    return img


# ------------------------------------------------------------ meshing
def mesh_faces(shape, colors, deflection):
    """Per-face triangulation -> {color: (positions, normals)} in shape space."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepLib import BRepLib_ToolTriangulatedShape
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS

    BRepMesh_IncrementalMesh(shape, deflection, False, 0.25, True)
    groups = {}
    ex = TopExp_Explorer(shape, TopAbs_FACE)
    i = 0
    while ex.More():
        face = TopoDS.Face_s(ex.Current())
        col = tuple(colors[i]) if colors is not None else (0.2, 0.2, 0.2)
        i += 1
        ex.Next()
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(face, loc)
        if tri is None:
            continue
        if not tri.HasNormals():
            BRepLib_ToolTriangulatedShape.ComputeNormals_s(face, tri)
        trsf = loc.Transformation()
        n = tri.NbNodes()
        pos = np.empty((n, 3))
        nrm = np.empty((n, 3))
        for k in range(1, n + 1):
            p = tri.Node(k).Transformed(trsf)
            pos[k - 1] = (p.X(), p.Y(), p.Z())
            d = tri.Normal(k).Transformed(trsf)
            nrm[k - 1] = (d.X(), d.Y(), d.Z())
        rev = face.Orientation() == TopAbs_REVERSED
        if rev:
            nrm = -nrm
        idx = np.empty((tri.NbTriangles(), 3), dtype=np.int64)
        for k in range(1, tri.NbTriangles() + 1):
            a, b, c = tri.Triangle(k).Get()
            idx[k - 1] = (a - 1, c - 1, b - 1) if rev else (a - 1, b - 1, c - 1)
        key = tuple(round(v, 4) for v in col)
        g = groups.setdefault(key, [[], [], [], 0])
        g[0].append(pos)
        g[1].append(nrm)
        g[2].append(idx + g[3])
        g[3] += n
    out = {}
    for key, (ps, ns, ids, _) in groups.items():
        out[key] = (np.concatenate(ps), np.concatenate(ns), np.concatenate(ids))
    return out


def classify(c):
    """Guess a physical material from a KiCad STEP colour."""
    rr, gg, bb = c
    mx, mn = max(c), min(c)
    sat = (mx - mn) / mx if mx > 0 else 0
    if rr > 0.6 and gg > 0.38 and bb < 0.35 and rr > bb + 0.3:
        return "gold"
    if mn > 0.97:
        return "plastic"   # white diffusers, labels
    if mx > 0.55 and sat < 0.22:
        return "metal"     # tin / nickel pins, shields, shells
    if mx < 0.3 and sat < 0.25:
        return "plastic_black"
    return "plastic"


# ------------------------------------------------------------ glTF writer
class Glb:
    def __init__(self):
        self.bin = bytearray()
        self.j = dict(asset=dict(version="2.0", generator="LOVELACE export_pcba.py"),
                      scene=0, scenes=[dict(nodes=[])], nodes=[], meshes=[],
                      materials=[], accessors=[], bufferViews=[], buffers=[])
        self.mat_ids = {}

    def view(self, arr, target):
        while len(self.bin) % 4:
            self.bin.append(0)
        off = len(self.bin)
        self.bin += arr.tobytes()
        self.j["bufferViews"].append(dict(buffer=0, byteOffset=off,
                                          byteLength=arr.nbytes, target=target))
        return len(self.j["bufferViews"]) - 1

    def accessor(self, arr, kind, ctype, target, minmax=False):
        a = dict(bufferView=self.view(arr, target), componentType=ctype,
                 count=len(arr), type=kind)
        if minmax:
            a["min"] = arr.min(0).tolist()
            a["max"] = arr.max(0).tolist()
        self.j["accessors"].append(a)
        return len(self.j["accessors"]) - 1

    def material(self, name, color, kind, **extra):
        if name in self.mat_ids:
            return self.mat_ids[name]
        metal = kind in ("metal", "gold")
        rough = {"metal": 0.32, "gold": 0.28, "plastic_black": 0.55,
                 "plastic": 0.5}.get(kind, 0.6)
        m = dict(name=name, pbrMetallicRoughness=dict(
            baseColorFactor=[*color, 1.0], metallicFactor=1.0 if metal else 0.0,
            roughnessFactor=rough), extras=dict(kind=kind, **extra))
        self.j["materials"].append(m)
        self.mat_ids[name] = len(self.j["materials"]) - 1
        return self.mat_ids[name]

    def mesh(self, name, prims, uvs=None):
        P = []
        for k, (pos, nrm, idx, mat) in enumerate(prims):
            nl = np.linalg.norm(nrm, axis=1, keepdims=True)
            nrm = nrm / np.where(nl > 0, nl, 1)
            attrs = dict(POSITION=self.accessor(pos.astype(np.float32), "VEC3", 5126, 34962, True),
                         NORMAL=self.accessor(nrm.astype(np.float32), "VEC3", 5126, 34962))
            if uvs is not None and uvs[k] is not None:
                attrs["TEXCOORD_0"] = self.accessor(uvs[k].astype(np.float32), "VEC2", 5126, 34962)
            P.append(dict(attributes=attrs, material=mat,
                          indices=self.accessor(idx.astype(np.uint32).reshape(-1), "SCALAR",
                                                5125, 34963)))
        self.j["meshes"].append(dict(name=name, primitives=P))
        return len(self.j["meshes"]) - 1

    def node(self, **kw):
        self.j["nodes"].append(kw)
        return len(self.j["nodes"]) - 1

    def write(self, path):
        while len(self.bin) % 4:
            self.bin.append(0)
        self.j["buffers"] = [dict(byteLength=len(self.bin))]
        js = json.dumps(self.j, separators=(",", ":")).encode()
        js += b" " * ((4 - len(js) % 4) % 4)
        total = 12 + 8 + len(js) + 8 + len(self.bin)
        with open(path, "wb") as f:
            f.write(struct.pack("<III", 0x46546C67, 2, total))
            f.write(struct.pack("<II", len(js), 0x4E4F534A) + js)
            f.write(struct.pack("<II", len(self.bin), 0x004E4942) + self.bin)


def trsf_matrix(t):
    m = np.eye(4)
    for i in range(3):
        for j in range(4):
            m[i, j] = t.Value(i + 1, j + 1)
    return m


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--deflection", type=float, default=0.012)
    args = ap.parse_args()

    r.load_occ()
    import step_colors
    from OCP.TopLoc import TopLoc_Location

    board_path = BOARD_DIR / "lovelace-as-008.kicad_pcb"
    board = r.parse_board(board_path.read_text())
    body, thickness = r.board_body(board)
    edges = [n for n in board if isinstance(n, list) and r.field(n, "layer") == ["Edge.Cuts"]]
    xs = [p for e in edges for p in (r.numbers(e, "start")[0], r.numbers(e, "end")[0])]
    ys = [p for e in edges for p in (r.numbers(e, "start")[1], r.numbers(e, "end")[1])]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    W, H = x1 - x0, y1 - y0

    for side, name in (("F", "board-top.png"), ("B", "board-bottom.png")):
        layer_masks(board, side, x0, y0, W, H).save(HERE / name, optimize=True)
        print("wrote", name)

    g = Glb()
    root = g.node(name="LOVELACE_AS-008_PCBA", children=[], scale=[0.001] * 3,
                  rotation=[-math.sqrt(0.5), 0, 0, math.sqrt(0.5)])
    g.j["scenes"][0]["nodes"] = [root]
    kids = g.j["nodes"][root]["children"]

    # board: top / bottom / edge primitives (Y-up world, same as pcba-board.stl)
    faces = mesh_faces(body, None, 0.01)
    pos, nrm, idx = next(iter(faces.values()))
    tris_n = nrm[idx].mean(1)
    sel = {"top": tris_n[:, 2] > 0.9, "bottom": tris_n[:, 2] < -0.9}
    sel["edge"] = ~(sel["top"] | sel["bottom"])
    prims, uvs = [], []
    for part, mask in sel.items():
        sub = idx[mask]
        used, inv = np.unique(sub.reshape(-1), return_inverse=True)
        p = pos[used]
        uv = np.stack([(p[:, 0] - x0) / W, (-p[:, 1] - y0) / H], 1)
        mat = g.material(f"pcb_{part}", [0.1, 0.35, 0.18] if part != "edge" else [0.62, 0.55, 0.38],
                         f"pcb_{part}", texture=("board-top.png" if part == "top" else
                                                 "board-bottom.png" if part == "bottom" else None))
        prims.append((p, nrm[used], inv.reshape(-1, 3), mat))
        uvs.append(uv if part != "edge" else None)
    kids.append(g.node(name="pcb_board", mesh=g.mesh("pcb_board", prims, uvs)))

    # parts: one mesh per unique STEP, one node per placement
    cache = r.TOOL_DIR / ".models" / r.MODEL_REV
    loaded, meshes, stats = {}, {}, {}
    parts = g.node(name="pcb_parts", children=[])
    kids.append(parts)
    pk = g.j["nodes"][parts]["children"]
    ntri = 0
    for fp in r.children(board, "footprint"):
        ref = r.reference(fp)
        for model in r.children(fp, "model"):
            if "hide" in model:
                continue
            path = r.model_path(model, board_path, cache, False)
            if path not in loaded:
                print("STEP", path.name, flush=True)
                raw, colors, st = step_colors.read_colored_step(path)
                loaded[path] = raw
                groups = mesh_faces(raw, colors, args.deflection)
                prims = []
                for col, (p, n_, i_) in groups.items():
                    kind = classify(col)
                    mat = g.material("c_%02x%02x%02x_%s" % (*(int(v * 255) for v in col), kind),
                                     list(col), kind)
                    prims.append((p, n_, i_, mat))
                    ntri += len(i_)
                meshes[path] = g.mesh(path.stem, prims)
                stats[path.name] = dict(st, colors=len(groups))
            raw = loaded[path]
            placed = r.placed_model(raw, model, fp, thickness)
            inst = placed.Location().Transformation().Multiplied(
                raw.Location().Transformation().Inverted())
            m = trsf_matrix(inst)
            pk.append(g.node(name=ref, mesh=meshes[path],
                             matrix=m.T.reshape(-1).tolist()))
    g.j["extras"] = dict(board=dict(x0=x0, y0=y0, w=W, h=H, thickness=thickness),
                         sources=stats)
    g.write(HERE / "pcba.glb")
    print(f"pcba.glb: {len(pk)} placements, {len(meshes)} unique models, "
          f"{ntri} unique triangles, {len(g.bin) / 1e6:.1f} MB")


if __name__ == "__main__":
    main()

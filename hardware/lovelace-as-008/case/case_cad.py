"""AS-008 case as an exact B-rep (OpenCascade), driven by a parameter dict.

Two shells clamp at a flat plate in the split plane with four corner screws.
Parts that rise above the plate are wrapped by islands: each part rectangle is
grown by the wall, given a convex corner radius, and the union is "closed"
(offset +k then -k) so nearby islands melt together with exact arcs. Islands
are extruded to one height each, then the top and base edges are filleted.

Board space: X right, Y up (board y in [-41, 0]), Z up, board bottom z = 0.
"""

import math
from pathlib import Path

from OCP.BRep import BRep_Tool
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import (BRepBuilderAPI_Copy, BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace,
                                BRepBuilderAPI_MakePolygon, BRepBuilderAPI_MakeVertex,
                                BRepBuilderAPI_MakeWire, BRepBuilderAPI_Transform)
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepClass import BRepClass_FaceClassifier
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
from OCP.BRepGProp import BRepGProp
from OCP.BRepLib import BRepLib_ToolTriangulatedShape
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRepOffsetAPI import BRepOffsetAPI_MakeOffset
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakePrism
from OCP.Bnd import Bnd_Box
from OCP.GeomAbs import GeomAbs_Arc
from OCP.GProp import GProp_GProps
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_IN, TopAbs_ON, TopAbs_OUT, TopAbs_REVERSED, TopAbs_WIRE
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS
from OCP.TopTools import TopTools_IndexedMapOfShape, TopTools_ListOfShape
from OCP.gp import gp_Ax1, gp_Ax2, gp_Circ, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec

DEFAULTS = dict(
    wall=1.8, cornerR=1.6, organic=3.0, gap=3.0,
    blob=True, gridStep=0.8, silhouette=True, melt=True, bottomRise=1.2, silGrow=1.6, silR=3.0,
    logo=True, logoW=16.0, logoH=1.0, logoX=0.0, logoY=0.0, topFillet=0.8, baseFillet=0.4,
    clear=0.4, split=1.2, skin=0.8,
    flangeTop=4.0, flangeBot=1.6, margin=7.0, plateR=5.0, plateOrganic=3.0,
    plateEdge=0.6, seam=0.3, lip=1.0,
    screwD=2.0, holeInset=4.8, tabLift=5.0, sideCut=1.5, tabCorner=4.0, nut=True, headRecess="counterbore",
    ring=True, ringSide="top", tab=11.0, slotL=22.0, slotW=6.0, slotR=2.2,
    slotFillet=0.8, slotEdge=3.2,
    btn=True, btnMode="cap", btnPrint="inplace", keyD=4.0, keyRise=0.6,
    flexDir="+x", flexL=10.0, flexW=6.0, flexT=1.2, flexSlot=0.8, flexTip=1.6,
    ledMode="window", ledSkin=0.6,
    usbW=9.6, usbH=3.9, auxD=6.0, openFillet=0.4,
    surface="pillow", flankW=2.0, blend=1.5, levelMerge=1.0, logoMelt=True,
    layerH=0.2, boardGapZ=0.5, frontWall=2.0, usbRelief=False, reliefW=11.0, reliefH=6.6,
    cavityGrow=1.6, cavityMerge=1.5, cavityStyle="hollow",
    h1="dowel", quality=1.0,
)


# ---------------------------------------------------------------- helpers
def moved(shape, dx=0.0, dy=0.0, dz=0.0):
    tr = gp_Trsf()
    tr.SetTranslation(gp_Vec(dx, dy, dz))
    return BRepBuilderAPI_Transform(shape, tr, True).Shape()


def rotated_x(shape, deg):
    tr = gp_Trsf()
    tr.SetRotation(gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(1, 0, 0)), math.radians(deg))
    return BRepBuilderAPI_Transform(shape, tr, True).Shape()


def rect_face(x0, y0, x1, y1):
    poly = BRepBuilderAPI_MakePolygon(gp_Pnt(x0, y0, 0), gp_Pnt(x1, y0, 0),
                                      gp_Pnt(x1, y1, 0), gp_Pnt(x0, y1, 0), True)
    return BRepBuilderAPI_MakeFace(poly.Wire(), True).Face()


def rrect_face(cx, cy, hx, hy, r):
    """Rounded rectangle face in the XY plane, built from exact lines and arcs."""
    r = min(r, hx, hy)
    if r < 1e-4:
        return rect_face(cx - hx, cy - hy, cx + hx, cy + hy)
    ex, ey = hx - r, hy - r
    wire = BRepBuilderAPI_MakeWire()

    def line(a, b):
        if math.dist(a, b) > 1e-6:
            wire.Add(BRepBuilderAPI_MakeEdge(gp_Pnt(*a, 0), gp_Pnt(*b, 0)).Edge())

    def arc(ccx, ccy, a0):
        circ = gp_Circ(gp_Ax2(gp_Pnt(ccx, ccy, 0), gp_Dir(0, 0, 1)), r)
        wire.Add(BRepBuilderAPI_MakeEdge(circ, a0, a0 + math.pi / 2).Edge())

    line((cx + hx, cy - ey), (cx + hx, cy + ey)); arc(cx + ex, cy + ey, 0)
    line((cx + ex, cy + hy), (cx - ex, cy + hy)); arc(cx - ex, cy + ey, math.pi / 2)
    line((cx - hx, cy + ey), (cx - hx, cy - ey)); arc(cx - ex, cy - ey, math.pi)
    line((cx - ex, cy - hy), (cx + ex, cy - hy)); arc(cx + ex, cy - ey, 3 * math.pi / 2)
    return BRepBuilderAPI_MakeFace(wire.Wire(), True).Face()


def plate_outline(x0, x1, y1, front, aux_front, fx0, fx1, r, rho, rfl=None, rfr=None):
    """Rounded plate whose front edge drops from `front` to `aux_front` between
    fx0..fx1 with tangent S-curves (two arcs of radius rho), or merges into the
    corner when the S-curve would not fit. All edges are exact lines and arcs."""
    d = front - aux_front
    rfl = r if rfl is None else max(min(rfl, r), 0.0)
    rfr = r if rfr is None else max(min(rfr, r), 0.0)
    if fx0 is None:
        fx0 = fx1 = (x0 + x1) / 2
        aux_front = front
        d = 0.0
    rho = max(rho, d / 2 + 1e-3)
    th = math.acos(1 - d / (2 * rho)) if d > 1e-6 else 0.0
    s = 2 * rho * math.sin(th)
    lmerge = d < 1e-6 or fx0 - s < x0 + rfl + 0.01
    rmerge = d < 1e-6 or fx1 + s > x1 - rfr + 0.01
    yl = aux_front if lmerge else front
    yr = aux_front if rmerge else front
    wire = BRepBuilderAPI_MakeWire()

    def line(a, b):
        if math.dist(a, b) > 1e-6:
            wire.Add(BRepBuilderAPI_MakeEdge(gp_Pnt(*a, 0), gp_Pnt(*b, 0)).Edge())

    def arc(cx, cy, rad, a0, a1):
        lo, hi = min(a0, a1), max(a0, a1)
        circ = gp_Circ(gp_Ax2(gp_Pnt(cx, cy, 0), gp_Dir(0, 0, 1)), rad)
        wire.Add(BRepBuilderAPI_MakeEdge(circ, lo, hi).Edge())

    h = math.pi / 2
    if rfl > 1e-4:
        arc(x0 + rfl, yl + rfl, rfl, math.pi, 3 * h)
    if not lmerge:
        line((x0 + rfl, front), (fx0 - s, front))
        arc(fx0 - s, front - rho, rho, h - th, h)          # turn down
        arc(fx0, aux_front + rho, rho, 3 * h - th, 3 * h)   # level out
    line((x0 + rfl if lmerge else fx0, aux_front), (x1 - rfr if rmerge else fx1, aux_front))
    if not rmerge:
        arc(fx1, aux_front + rho, rho, 3 * h, 3 * h + th)
        arc(fx1 + s, front - rho, rho, h, h + th)
        line((fx1 + s, front), (x1 - rfr, front))
    if rfr > 1e-4:
        arc(x1 - rfr, yr + rfr, rfr, 3 * h, 4 * h)
    line((x1, yr + rfr), (x1, y1 - r))
    arc(x1 - r, y1 - r, r, 0, h)
    line((x1 - r, y1), (x0 + r, y1))
    arc(x0 + r, y1 - r, r, h, math.pi)
    line((x0, y1 - r), (x0, yl + rfl))
    return BRepBuilderAPI_MakeFace(wire.Wire(), True).Face()


def svg_faces(svg, cx, cy, width, mirror=False):
    """Faces from the absolute M/L/H/V/C/Z paths of an SVG (lines and exact cubic
    Beziers), scaled to `width` mm and centred on (cx, cy); Y flipped to Y-up."""
    import re
    from OCP.Geom import Geom_BezierCurve
    from OCP.TColgp import TColgp_Array1OfPnt
    vb = [float(v) for v in re.search(r'viewBox="([^"]+)"', svg).group(1).replace(",", " ").split()]
    s = width / vb[2]

    def pt(x, y):
        X = (x - vb[0] - vb[2] / 2) * s
        return gp_Pnt(cx + (-X if mirror else X), cy - (y - vb[1] - vb[3] / 2) * s, 0)
    faces = []
    for d in re.findall(r'\sd="([^"]+)"', svg):
        tok = re.findall(r"[MLHVCZmlhvcz]|-?(?:\d+\.?\d*|\.\d+)(?:e-?\d+)?", d)
        wire = BRepBuilderAPI_MakeWire()
        i, cmd, cur, start = 0, None, (0.0, 0.0), (0.0, 0.0)
        num = lambda: float(tok[i])

        def seg(a, b):
            if math.dist(a, b) > 1e-9:
                wire.Add(BRepBuilderAPI_MakeEdge(pt(*a), pt(*b)).Edge())
        while i < len(tok):
            if tok[i].isalpha():
                cmd = tok[i]; i += 1
                if cmd in "Zz":
                    seg(cur, start); cur = start
                    continue
            if cmd.islower():
                raise ValueError("relative SVG path commands are not supported")
            if cmd == "M":
                cur = start = (float(tok[i]), float(tok[i + 1])); i += 2; cmd = "L"
            elif cmd == "L":
                nxt = (float(tok[i]), float(tok[i + 1])); i += 2; seg(cur, nxt); cur = nxt
            elif cmd == "H":
                nxt = (float(tok[i]), cur[1]); i += 1; seg(cur, nxt); cur = nxt
            elif cmd == "V":
                nxt = (cur[0], float(tok[i])); i += 1; seg(cur, nxt); cur = nxt
            elif cmd == "C":
                c1 = (float(tok[i]), float(tok[i + 1])); c2 = (float(tok[i + 2]), float(tok[i + 3]))
                nxt = (float(tok[i + 4]), float(tok[i + 5])); i += 6
                arr = TColgp_Array1OfPnt(1, 4)
                for j, q in enumerate((cur, c1, c2, nxt)):
                    arr.SetValue(j + 1, pt(*q))
                wire.Add(BRepBuilderAPI_MakeEdge(Geom_BezierCurve(arr)).Edge())
                cur = nxt
        faces.append(BRepBuilderAPI_MakeFace(wire.Wire(), True).Face())
    return faces


def _face_point(f):
    g = GProp_GProps()
    BRepGProp.SurfaceProperties_s(f, g)
    p = g.CentreOfMass()
    return p.X(), p.Y()


def blob_heightfield(boxes, base_z, wall, k, bb, step, flat_edge=None, band=(0.9, 1.6)):
    """Height map of the smooth union (polynomial smin, radius k) of rounded
    boxes grown by `wall` and the half-space z <= base_z, over bbox `bb`,
    returned as a cubic B-spline face plus an interpolator."""
    import numpy as np
    from OCP.Geom import Geom_BSplineSurface
    from OCP.TColgp import TColgp_Array2OfPnt
    from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal
    x0, y0, _, x1, y1, _ = bb
    xs = np.arange(x0 - 2.0, x1 + 2.0 + step * 0.5, step)
    ys = np.arange(y0 - 2.0, y1 + 2.0 + step * 0.5, step)
    X, Y = np.meshgrid(xs, ys, indexing="ij")

    def smin(a, b):
        if k <= 1e-3:
            return np.minimum(a, b)
        h = np.maximum(k - np.abs(a - b), 0.0)
        return np.minimum(a, b) - h * h / (4 * k)
    planar = []
    for bx in boxes:
        cx, cy = (bx[0] + bx[3]) / 2, (bx[1] + bx[4]) / 2
        qx = np.abs(X - cx) - (bx[3] - bx[0]) / 2
        qy = np.abs(Y - cy) - (bx[4] - bx[1]) / 2
        planar.append((qx, qy, (bx[2] + bx[5]) / 2, (bx[5] - bx[2]) / 2))

    def field(Z):
        """Smooth-union distance at height Z (scalar or per-column array)."""
        F = None
        for qx, qy, cz, hz in planar:
            qz = np.abs(Z - cz) - hz
            d = (np.sqrt(np.maximum(qx, 0) ** 2 + np.maximum(qy, 0) ** 2 + np.maximum(qz, 0) ** 2)
                 + np.minimum(np.maximum(np.maximum(qx, qy), qz), 0))
            F = d if F is None else smin(F, d)
        F = (F - wall) if F is not None else np.full(X.shape, 1e9)
        return smin(np.broadcast_to(Z - base_z, X.shape).astype(float), F)
    zmax = max(bx[5] for bx in boxes) + wall + k + 0.5 if boxes else base_z + 1
    # coarse scan from the top for the bracket [lo, hi] holding the surface,
    # then solve each column exactly (regula falsi): no stair-step noise
    dz = 0.25
    lo = np.full(X.shape, float(base_z))
    hi = np.full(X.shape, float(base_z))
    found = np.zeros(X.shape, bool)
    z = zmax
    while z >= base_z - 1e-9:
        hit = (~found) & (field(z) <= 0)
        lo[hit], hi[hit] = z, min(z + dz, zmax)
        found |= hit
        z -= dz
    flo, fhi = field(lo), field(hi)
    H = lo.copy()
    for _ in range(12):
        zc = lo - flo * (hi - lo) / np.where(np.abs(fhi - flo) > 1e-12, fhi - flo, 1e-12)
        zc = np.clip(zc, lo, hi)
        fc = field(zc)
        below = fc <= 0
        lo = np.where(below, zc, lo); flo = np.where(below, fc, flo)
        hi = np.where(below, hi, zc); fhi = np.where(below, fhi, fc)
        H = zc
    H = np.maximum(np.where(found, H, base_z), base_z)
    if flat_edge is not None and len(flat_edge):
        # stay exactly flat along the plate rim (except connector fronts): a
        # blob flare that grazes the rim at a shallow angle breaks its fillet
        Q = np.column_stack([X.ravel(), Y.ravel()])
        dq = np.full(len(Q), np.inf)
        for i in range(0, len(flat_edge), 1024):
            ch = flat_edge[i:i + 1024]
            dq = np.minimum(dq, np.sqrt(((Q[:, None, :] - ch[None, :, :]) ** 2).sum(-1)).min(1))
        tt = np.clip((dq.reshape(X.shape) - band[0]) / band[1], 0, 1)
        H = base_z + (H - base_z) * tt * tt * (3 - 2 * tt)
    # light binomial blur: removes sampling ripple, flat areas stay exactly flat
    for _ in range(2):
        Hp = np.pad(H, 1, mode="edge")
        H = (4 * Hp[1:-1, 1:-1] + Hp[:-2, 1:-1] + Hp[2:, 1:-1] + Hp[1:-1, :-2] + Hp[1:-1, 2:]) / 8.0
    H = np.maximum(H, base_z)
    return grid_surface(xs, ys, H, step)


def grid_surface(xs, ys, H, step):
    """One clamped cubic B-spline face with the grid heights as poles, plus a
    bilinear interpolator of the grid."""
    from OCP.Geom import Geom_BSplineSurface
    from OCP.TColgp import TColgp_Array2OfPnt
    from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal
    nu, nv = len(xs), len(ys)
    poles = TColgp_Array2OfPnt(1, nu, 1, nv)
    for i in range(nu):
        for j in range(nv):
            poles.SetValue(i + 1, j + 1, gp_Pnt(float(xs[i]), float(ys[j]), float(H[i, j])))

    def knots(n):
        kn = TColStd_Array1OfReal(1, n - 2)
        mu = TColStd_Array1OfInteger(1, n - 2)
        for i in range(n - 2):
            kn.SetValue(i + 1, i / (n - 3))
            mu.SetValue(i + 1, 4 if i in (0, n - 3) else 1)
        return kn, mu
    uk, um = knots(nu)
    vk, vm = knots(nv)
    surf = Geom_BSplineSurface(poles, uk, vk, um, vm, 3, 3)
    face = BRepBuilderAPI_MakeFace(surf, 1e-6).Face()

    def at(x, y):
        i = min(max((x - xs[0]) / step, 0), nu - 1.001)
        j = min(max((y - ys[0]) / step, 0), nv - 1.001)
        i0, j0 = int(i), int(j)
        fi, fj = i - i0, j - j0
        return float(H[i0, j0] * (1 - fi) * (1 - fj) + H[i0 + 1, j0] * fi * (1 - fj) +
                     H[i0, j0 + 1] * (1 - fi) * fj + H[i0 + 1, j0 + 1] * fi * fj)
    return dict(face=face, zmax=float(H.max()) + 0.5, at=at, H=H, xs=xs, ys=ys)


def eroded_surface(hf, r, step=0.4, fine=0.2, margin=0.05):
    """Inner skin of a height-map surface: the outer surface eroded by a
    ball of radius r (every point of the result lies at least r from the
    outer surface), as a B-spline face plus interpolator."""
    import numpy as np
    H, xs, ys = hf["H"], hf["xs"], hf["ys"]
    fx = np.arange(xs[0], xs[-1] + 1e-9, fine)
    fy = np.arange(ys[0], ys[-1] + 1e-9, fine)
    Hx = np.array([np.interp(fx, xs, H[:, j]) for j in range(H.shape[1])]).T          # (fx, ys)
    Hf = np.array([np.interp(fy, ys, Hx[i, :]) for i in range(Hx.shape[0])])          # (fx, fy)
    n = int(math.ceil(r / fine))
    E = Hf - r
    pad = np.pad(Hf, n, mode="edge")
    for di in range(-n, n + 1):
        for dj in range(-n, n + 1):
            d2 = (di * fine) ** 2 + (dj * fine) ** 2
            if d2 > r * r + 1e-9:
                continue
            sh = pad[n + di:n + di + Hf.shape[0], n + dj:n + dj + Hf.shape[1]]
            E = np.minimum(E, sh - math.sqrt(max(r * r - d2, 0.0)))
    k = max(1, int(round(step / fine)))
    xs2, ys2 = fx[::k], fy[::k]
    # min over each coarse cell, so the smoothing spline never eats into r
    Ec = np.full((len(xs2), len(ys2)), np.inf)
    for a_ in range(-k // 2, k // 2 + 1):
        for b_ in range(-k // 2, k // 2 + 1):
            ii = np.clip(np.arange(len(xs2)) * k + a_, 0, E.shape[0] - 1)
            jj = np.clip(np.arange(len(ys2)) * k + b_, 0, E.shape[1] - 1)
            Ec = np.minimum(Ec, E[np.ix_(ii, jj)])
    return grid_surface(xs2, ys2, Ec - margin, step)


def pillow_heightfield(regions, base_z, bb, step, flank_w, blend, flat_edge=None, band=(0.9, 1.6), cover=()):
    """Height map of flat-topped pads ("pillows"): every region (planar faces
    at one level) is exactly flat inside and falls to the plate along one
    S-shaped flank whose steepest slope is `angle`; regions are combined with
    a polynomial smooth max of radius `blend` (fillets where flanks meet).
    Plateaus stay exactly flat, so a slicer sees one clean top per pad."""
    import numpy as np
    x0, y0, _, x1, y1, _ = bb
    xs = np.arange(x0 - 2.0, x1 + 2.0 + step * 0.5, step)
    ys = np.arange(y0 - 2.0, y1 + 2.0 + step * 0.5, step)
    X, Y = np.meshgrid(xs, ys, indexing="ij")
    H = np.full(X.shape, float(base_z))
    for faces, level in sorted(regions, key=lambda r: r[1]):
        dL = level - base_z
        if dL <= 1e-6 or not faces:
            continue
        # one flank width for every pad (same edge profile whatever the
        # height), never steeper than 78 degrees
        w = max(flank_w, 1.5 * dL / math.tan(math.radians(78)))
        d = region_sdf(faces, X, Y, spacing=0.08, reach=w + blend + 1.0)
        s_ = np.clip(d / w, 0.0, 1.0)
        h = base_z + dL * (1.0 - s_ * s_ * (3.0 - 2.0 * s_))
        hard = np.maximum(H, h)
        if blend > 1e-3:
            # fillet only where two pads' flanks meet: both above the plate
            # (against the plate itself the smooth max would lift the whole
            # plate by blend/4 for every pad)
            g = np.maximum(blend - np.abs(H - h), 0.0)
            g = np.where((H > base_z + 1e-6) & (h > base_z + 1e-6), g, 0.0)
            g = np.minimum(g, np.minimum(H, h) - base_z)        # fades out at the toe
            g = np.maximum(g, 0.0)
            soft = hard + g * g / (4.0 * blend)
        else:
            soft = hard
        # the plateau itself stays exactly at its level: the smooth max only
        # rounds the creases where flanks meet, never lifts a flat top
        H = np.where(d <= 0, hard, soft)
    if flat_edge is not None and len(flat_edge):
        Q = np.column_stack([X.ravel(), Y.ravel()])
        dq = np.full(len(Q), np.inf)
        for i in range(0, len(flat_edge), 1024):
            ch = flat_edge[i:i + 1024]
            dq = np.minimum(dq, np.sqrt(((Q[:, None, :] - ch[None, :, :]) ** 2).sum(-1)).min(1))
        tt = np.clip((dq.reshape(X.shape) - band[0]) / band[1], 0, 1)
        H = base_z + (H - base_z) * tt * tt * (3 - 2 * tt)
    # never thinner than the wall over a part: the surface stays outside the
    # part box swept by a sphere of radius `wall` (the minimal shell)
    for bx0, by0, bx1, by1, ztop, wall in cover:
        dx = np.maximum(np.maximum(bx0 - X, X - bx1), 0.0)
        dy = np.maximum(np.maximum(by0 - Y, Y - by1), 0.0)
        r2 = wall * wall - dx * dx - dy * dy
        H = np.where(r2 > 0, np.maximum(H, ztop + np.sqrt(np.maximum(r2, 0.0))), H)
    return grid_surface(xs, ys, np.maximum(H, base_z), step)


def region_sdf(faces, X, Y, spacing=0.12, reach=4.0):
    """2D signed distance (negative inside) of planar faces on grid X, Y:
    boundary sampled densely in wire order, inside from even-odd polygons."""
    import numpy as np
    from matplotlib.path import Path as MPath
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepTools import BRepTools_WireExplorer
    pts_all, polys = [], []
    for f in faces:
        for w in items(f, TopAbs_WIRE):
            ring = []
            ex = BRepTools_WireExplorer(w)
            while ex.More():
                e = ex.Current()
                cv = BRepAdaptor_Curve(e)
                u0, u1 = cv.FirstParameter(), cv.LastParameter()
                L = max(abs(u1 - u0), 1e-9)
                p0, p1 = cv.Value(u0), cv.Value(u1)
                n = max(4, int(math.dist((p0.X(), p0.Y()), (p1.X(), p1.Y())) / spacing) + 4)
                n = n if str(cv.GetType()).endswith("Line") else max(n, 24)   # curves get more samples
                us = [u0 + (u1 - u0) * i / n for i in range(n + 1)]
                if ex.Orientation() == TopAbs_REVERSED:
                    us = us[::-1]
                for u in us:
                    p = cv.Value(u)
                    ring.append((p.X(), p.Y()))
                ex.Next()
            if len(ring) > 2:
                polys.append(np.array(ring))
                pts_all.append(np.array(ring))
    P_ = np.column_stack([X.ravel(), Y.ravel()])
    if not polys:
        return np.full(X.shape, 1e3)
    B = np.vstack(pts_all)
    # exact distance only near the boundary (the blend never looks further);
    # elsewhere the distance is clamped to `reach`
    lo, hi = B.min(0) - reach, B.max(0) + reach
    near = np.all((P_ >= lo) & (P_ <= hi), axis=1)
    d = np.full(len(P_), reach)
    Q = P_[near]
    dq = np.full(len(Q), np.inf)
    for i in range(0, len(B), 1024):
        chunk = B[i:i + 1024]
        dq = np.minimum(dq, np.sqrt(((Q[:, None, :] - chunk[None, :, :]) ** 2).sum(-1)).min(1))
    d[near] = np.minimum(dq, reach)
    inside_ = np.zeros(len(P_), bool)
    for ring in polys:
        inside_[near] ^= MPath(ring).contains_points(Q)
    return np.where(inside_, -d, d).reshape(X.shape)


def melt_bottom(sils, logos, plate_bot, rise, zlogo, logo_h, k, bb, step):
    """Bottom skin: the plate (z >= plate_bot), the silhouette slab (rise
    deep) and the logo slab on it, smooth-unioned, sampled as the lowest
    solid z per column and returned as a cubic B-spline face."""
    import numpy as np
    from OCP.Geom import Geom_BSplineSurface
    from OCP.TColgp import TColgp_Array2OfPnt
    from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal
    x0, y0, _, x1, y1, _ = bb
    xs = np.arange(x0 - 2.0, x1 + 2.0 + step * 0.5, step)
    ys = np.arange(y0 - 2.0, y1 + 2.0 + step * 0.5, step)
    X, Y = np.meshgrid(xs, ys, indexing="ij")
    d_sil = region_sdf(sils, X, Y) if sils else None
    d_logo = region_sdf(logos, X, Y) if logos else None

    def smin(a, b, kk):
        if kk <= 1e-3:
            return np.minimum(a, b)
        h = np.maximum(kk - np.abs(a - b), 0.0)
        return np.minimum(a, b) - h * h / (4 * kk)

    def slab(d2, z, ztop, zbot, r):
        # region d2 extruded between zbot..ztop, all edges rounded by r
        zc, hz = (ztop + zbot) / 2, (ztop - zbot) / 2
        r = min(r, hz * 0.95)
        wx, wz = d2 + r, np.abs(z - zc) - hz + r
        return np.hypot(np.maximum(wx, 0), np.maximum(wz, 0)) + np.minimum(np.maximum(wx, wz), 0) - r

    k_l = min(k * 0.2, logo_h * 0.5)        # the logo melts in, but stays legible

    def field(Z):
        F = np.broadcast_to(plate_bot - Z, X.shape).astype(float)
        if d_sil is not None and rise > 0.05:
            F = smin(F, slab(d_sil, Z, plate_bot + 1.0, plate_bot - rise, rise * 0.5), k)
        if d_logo is not None:
            F = smin(F, slab(d_logo, Z, zlogo + 0.5, zlogo - logo_h, min(0.3, logo_h * 0.45)), k_l)
        return F
    zmin = plate_bot - rise - logo_h - 1.0
    dz = 0.2
    lo = np.full(X.shape, float(plate_bot))   # solid side (F <= 0)
    hi = np.full(X.shape, float(plate_bot))   # empty side
    found = np.zeros(X.shape, bool)
    z = zmin
    while z <= plate_bot + 1e-9:
        hit = (~found) & (field(z) <= 0)
        lo[hit], hi[hit] = z, max(z - dz, zmin)
        found |= hit
        z += dz
    flo, fhi = field(lo), field(hi)
    H = lo.copy()
    for _ in range(12):
        zc = lo - flo * (hi - lo) / np.where(np.abs(fhi - flo) > 1e-12, fhi - flo, 1e-12)
        lo_, hi_ = np.minimum(lo, hi), np.maximum(lo, hi)
        zc = np.clip(zc, lo_, hi_)
        fc = field(zc)
        solid = fc <= 0
        lo = np.where(solid, zc, lo); flo = np.where(solid, fc, flo)
        hi = np.where(solid, hi, zc); fhi = np.where(solid, fhi, fc)
        H = zc
    H = np.minimum(np.where(found, H, plate_bot), plate_bot)
    for _ in range(1):
        Hp = np.pad(H, 1, mode="edge")
        H = (4 * Hp[1:-1, 1:-1] + Hp[:-2, 1:-1] + Hp[2:, 1:-1] + Hp[1:-1, :-2] + Hp[1:-1, 2:]) / 8.0
    H = np.minimum(H, plate_bot)
    nu, nv = len(xs), len(ys)
    poles = TColgp_Array2OfPnt(1, nu, 1, nv)
    for i in range(nu):
        for j in range(nv):
            poles.SetValue(i + 1, j + 1, gp_Pnt(float(xs[i]), float(ys[j]), float(H[i, j])))

    def knots(n):
        kn = TColStd_Array1OfReal(1, n - 2)
        mu = TColStd_Array1OfInteger(1, n - 2)
        for i in range(n - 2):
            kn.SetValue(i + 1, i / (n - 3))
            mu.SetValue(i + 1, 4 if i in (0, n - 3) else 1)
        return kn, mu
    uk, um = knots(nu)
    vk, vm = knots(nv)
    surf = Geom_BSplineSurface(poles, uk, vk, um, vm, 3, 3)
    return dict(face=BRepBuilderAPI_MakeFace(surf, 1e-6).Face(), zmin=float(H.min()) - 0.5)


def edge_mid(e):
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    cv = BRepAdaptor_Curve(e)
    p = cv.Value((cv.FirstParameter() + cv.LastParameter()) / 2)
    return p.X(), p.Y(), p.Z()


def circle_face(cx, cy, r):
    edge = BRepBuilderAPI_MakeEdge(gp_Circ(gp_Ax2(gp_Pnt(cx, cy, 0), gp_Dir(0, 0, 1)), r)).Edge()
    return BRepBuilderAPI_MakeFace(BRepBuilderAPI_MakeWire(edge).Wire(), True).Face()


def hex_face(cx, cy, flat):
    r = flat / math.sqrt(3)
    pts = [gp_Pnt(cx + r * math.cos(a), cy + r * math.sin(a), 0)
           for a in (math.pi / 3 * i for i in range(6))]
    poly = BRepBuilderAPI_MakePolygon()
    for p in pts:
        poly.Add(p)
    poly.Close()
    return BRepBuilderAPI_MakeFace(poly.Wire(), True).Face()


def items(shape, kind):
    m = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, kind, m)
    cast = TopoDS.Face_s if kind == TopAbs_FACE else TopoDS.Edge_s if kind == TopAbs_EDGE else TopoDS.Wire_s
    return [cast(m.FindKey(i)) for i in range(1, m.Size() + 1)]


def area(face):
    g = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, g)
    return abs(g.Mass())


def volume(shape):
    g = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, g)
    return abs(g.Mass())


def bbox(shape):
    b = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, b, False, False)
    return b.Get()


def boolean(op, shapes, tools):
    algo = op()
    args, tl = TopTools_ListOfShape(), TopTools_ListOfShape()
    for s in shapes:
        args.Append(s)
    for s in tools:
        tl.Append(s)
    algo.SetArguments(args)
    algo.SetTools(tl)
    algo.SetFuzzyValue(1e-5)
    algo.SetRunParallel(True)
    algo.SetUseOBB(True)
    algo.Build()
    if not algo.IsDone():
        raise RuntimeError(f"{op.__name__} failed")
    return algo.Shape()


def unify(shape):
    u = ShapeUpgrade_UnifySameDomain(shape, True, True, True)
    u.Build()
    return u.Shape()


def unify_safe(shape):
    """Merge coplanar faces without B-spline concatenation (the full merge
    hangs on some terrace stacks); keep the shape as is if it throws."""
    try:
        u = ShapeUpgrade_UnifySameDomain(shape, True, True, False)
        u.Build()
        return u.Shape()
    except Exception:
        return shape


def fuse(shapes, merge=True):
    shapes = [s for s in shapes if s is not None]
    if len(shapes) == 1:
        return shapes[0]
    r = boolean(BRepAlgoAPI_Fuse, shapes[:1], shapes[1:])
    return unify(r) if merge else r


def cut(shape, tools, merge=True):
    tools = [t for t in tools if t is not None]
    if not tools:
        return shape
    r = boolean(BRepAlgoAPI_Cut, [shape], tools)
    return unify(r) if merge else r


def cut_robust(shape, tools, parts, warnings=None, label=""):
    """Cut with the fused tool; if OpenCascade gives up on that (it can, on a
    valid shape with many close faces), cut with the separate pieces, and as
    a last resort one at a time."""
    try:
        return cut(shape, tools)
    except RuntimeError:
        pass
    if parts is not tools:
        try:
            return cut(shape, parts)
        except RuntimeError:
            pass
    for p_ in parts:
        for d_ in (0.0, 0.003, -0.003, 0.007):
            # a tool that lands within tolerance of an existing face can trip
            # the boolean: nudge it by a few microns and try again
            try:
                shape = cut(shape, [moved(p_, d_, d_, d_) if d_ else p_], merge=False)
                break
            except RuntimeError:
                continue
        else:
            if warnings is None:
                raise RuntimeError("BRepAlgoAPI_Cut failed")
            b_ = bbox(p_)
            warnings.append(f"{label} 깎기 하나 실패, 생략 (x {b_[0]:.1f}–{b_[3]:.1f}, y {b_[1]:.1f}–{b_[4]:.1f}) — 값을 조금 바꿔 보세요")
    return unify(shape)


def flared_opening(cx, zbot, ztop, hw, rc, y_front, y_back, fr):
    """Cutting tool for a front opening (rounded rect in the XZ plane, from
    zbot to ztop, half width hw, corner radius rc, running in +Y from y_front
    to y_back) whose mouth flares by a quarter circle of radius fr: the cut
    leaves a rounded rim without a fillet operation (a fillet there fails
    where the opening's sides run into the split-face seam fillet)."""
    from OCP.BRepOffsetAPI import BRepOffsetAPI_ThruSections
    from OCP.BRepTools import BRepTools
    zm, hh = (zbot + ztop) / 2, (ztop - zbot) / 2
    def wire(d, y):
        f_ = rotated_x(rrect_face(0, zm, hw + d, hh + d, min(rc + d, hw + d - 1e-3, hh + d - 1e-3)), 90)
        return BRepTools.OuterWire_s(TopoDS.Face_s(moved(f_, cx, y, 0)))
    core = moved(BRepPrimAPI_MakePrism(rotated_x(rrect_face(0, zm, hw, hh, min(rc, hw - 1e-3, hh - 1e-3)), 90),
                                       gp_Vec(0, y_back - (y_front + fr - 0.01), 0)).Shape(), cx, y_front + fr - 0.01, 0)
    if fr < 0.02:
        return fuse([core, moved(core, 0, -(fr + 1.0), 0)])
    ts = BRepOffsetAPI_ThruSections(True, True)
    ts.AddWire(wire(fr, y_front - 0.5))
    n = 10
    for i in range(n + 1):
        ph = (math.pi / 2) * i / n
        ts.AddWire(wire(fr * (1 - math.sin(ph)), y_front + fr * (1 - math.cos(ph))))
    ts.Build()
    return fuse([ts.Shape(), core])


def common(shape, tool):
    return boolean(BRepAlgoAPI_Common, [shape], [tool])


def inside(face, x, y, tol=1e-4):
    return BRepClass_FaceClassifier(face, gp_Pnt(x, y, 0), tol).State()


# ---------------------------------------------------------------- 2D regions
def faces_from_wires(wires):
    """Faces (with holes) from a set of closed planar wires."""
    plain = [(w, BRepBuilderAPI_MakeFace(w, True).Face()) for w in wires]
    plain.sort(key=lambda wf: -area(wf[1]))
    depth = []
    for i, (w, f) in enumerate(plain):
        v = items(w, TopAbs_EDGE)[0]
        p = BRep_Tool.Pnt_s(TopExp.FirstVertex_s(v))
        depth.append(sum(1 for j in range(i) if inside(plain[j][1], p.X(), p.Y()) == TopAbs_IN))
    out = []
    for i, (w, f) in enumerate(plain):
        if depth[i] % 2:
            continue
        holes = [plain[j][1] for j in range(len(plain))
                 if depth[j] == depth[i] + 1 and j > i and
                 inside(f, *_wire_point(plain[j][0])) == TopAbs_IN]
        out.append(TopoDS.Face_s(items(cut(f, holes), TopAbs_FACE)[0]) if holes else f)
    return out


def _wire_point(w):
    e = items(w, TopAbs_EDGE)[0]
    p = BRep_Tool.Pnt_s(TopExp.FirstVertex_s(e))
    return p.X(), p.Y()


def offset(face, d):
    if abs(d) < 1e-6:
        return [face]
    mo = BRepOffsetAPI_MakeOffset(face, GeomAbs_Arc)
    mo.Perform(d)
    if not mo.IsDone():
        raise RuntimeError("2D offset failed")
    return faces_from_wires(items(mo.Shape(), TopAbs_WIRE))


def common_area(a, b):
    return sum(area(f) for f in items(common(a, b), TopAbs_FACE))


def union2d(faces):
    if len(faces) <= 1:
        return list(faces)
    return items(fuse(faces), TopAbs_FACE)


def closing(faces, k):
    """Round every concave corner with radius k and bridge gaps narrower than 2k."""
    if k <= 1e-3:
        return union2d(faces)
    grown = union2d([g for f in faces for g in offset(f, k)])
    return union2d([s for f in grown for s in offset(f, -k)])


def extrude(face, z0, z1):
    return BRepPrimAPI_MakePrism(moved(face, dz=z0), gp_Vec(0, 0, z1 - z0)).Shape()


def box(x0, y0, z0, x1, y1, z1):
    return BRepPrimAPI_MakeBox(gp_Pnt(x0, y0, z0), gp_Pnt(x1, y1, z1)).Shape()


def zcyl(x, y, r, z0, z1):
    return BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, y, z0), gp_Dir(0, 0, 1)), r, z1 - z0).Shape()


def ycyl(x, z, r, y0, y1):
    return BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, y0, z), gp_Dir(0, 1, 0)), r, y1 - y0).Shape()


# ---------------------------------------------------------------- fillets
def edges_where(shape, pred):
    out = []
    for e in items(shape, TopAbs_EDGE):
        x0, y0, z0, x1, y1, z1 = bbox(e)
        if pred(x0, y0, z0, x1, y1, z1, e):
            out.append(e)
    return out


def at_z(z, tol=2e-3):
    return lambda x0, y0, z0, x1, y1, z1, e: abs(z0 - z) < tol and abs(z1 - z) < tol


def within(x0, y0, x1, y1, tol=0.02):
    return lambda a0, b0, c0, a1, b1, c1, e: (a0 > x0 - tol and a1 < x1 + tol and
                                              b0 > y0 - tol and b1 < y1 + tol)


def near_top(zmin):
    """Edges above zmin that are not vertical (the rim of a hole in a top surface)."""
    return lambda x0, y0, z0, x1, y1, z1, e: z0 > zmin and z1 - z0 < 0.6


def both(*preds):
    return lambda *a: all(p(*a) for p in preds)


def level_edges(z, region=None, concave=False, up=1.0, d=0.05, skip_y=()):
    """Selector for horizontal edges at height z (optionally inside a 2D region):
    concave where solid rises above z (outward = up), convex where it drops."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier

    def select(shape):
        clf = BRepClass3d_SolidClassifier(shape)

        def solid(x, y, zz):
            clf.Perform(gp_Pnt(x, y, zz), 1e-6)
            return clf.State() == TopAbs_IN
        out = []
        for e in edges_where(shape, at_z(z)):
            b_ = bbox(e)
            if any(abs(b_[1] - yy) < 1e-3 and abs(b_[4] - yy) < 1e-3 for yy in skip_y):
                continue
            cv = BRepAdaptor_Curve(e)
            p, v = gp_Pnt(), gp_Vec()
            cv.D1((cv.FirstParameter() + cv.LastParameter()) / 2, p, v)
            if region is not None and inside(region, p.X(), p.Y(), 1e-3) not in (TopAbs_IN, TopAbs_ON):
                continue
            L = math.hypot(v.X(), v.Y()) or 1.0
            nx, ny = -v.Y() / L, v.X() / L
            rising = (solid(p.X() + d * nx, p.Y() + d * ny, z + up * d) or
                      solid(p.X() - d * nx, p.Y() - d * ny, z + up * d))
            if rising == concave:
                out.append(e)
        return out
    select.selector = True
    return select


def merged(selectors):
    def select(shape):
        out = []
        for s_ in selectors:
            for e in s_(shape):
                if not any(e.IsSame(o) for o in out):
                    out.append(e)
        return out
    select.selector = True
    return select


def vertical_concave(region, z0, z1, d=0.05):
    """Selector for vertical straight edges spanning about z0..z1 inside a 2D
    region where solid wraps more than half way round (an inside corner)."""
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier

    def select(shape):
        clf = BRepClass3d_SolidClassifier(shape)
        out = []
        for e in items(shape, TopAbs_EDGE):
            x0, y0, a0, x1, y1, a1 = bbox(e)
            if x1 - x0 > 1e-3 or y1 - y0 > 1e-3 or a1 - a0 < 0.2:
                continue
            if a0 < z0 - 0.4 or a1 > z1 + 0.05:
                continue
            if region is not None and inside(region, x0, y0, 1e-3) not in (TopAbs_IN, TopAbs_ON):
                continue
            zm = (a0 + a1) / 2
            n = 0
            for sx, sy in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
                clf.Perform(gp_Pnt(x0 + sx * d, y0 + sy * d, zm), 1e-6)
                n += clf.State() == TopAbs_IN
            if n >= 3:
                out.append(e)
        return out
    select.selector = True
    return select


def mesh_closed(shape, quality=1.0):
    """True if the shape tessellates (at viewer/STL settings) without open
    edges. A rim fillet on the B-spline top can be a valid B-rep yet mesh
    with a slit at some control-point spacings; those get rebuilt."""
    import os
    import tempfile
    import numpy as np
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.StlAPI import StlAPI_Writer
    s2 = BRepBuilderAPI_Copy(shape).Shape()
    BRepMesh_IncrementalMesh(s2, 0.03 / quality, False, 0.25 / quality, True)
    fd, tmp = tempfile.mkstemp(suffix=".stl")
    os.close(fd)
    try:
        w = StlAPI_Writer()
        w.ASCIIMode = False
        w.Write(s2, tmp)
        raw = np.fromfile(tmp, dtype=np.uint8)
    finally:
        os.unlink(tmp)
    n = int(raw[80:84].view(np.uint32)[0])
    tri = raw[84:84 + n * 50].reshape(n, 50)[:, 12:48].copy().view(np.float32).reshape(-1, 3)
    _, inv = np.unique(np.round(tri, 5), axis=0, return_inverse=True)
    idx = inv.reshape(-1, 3)
    idx = idx[(idx[:, 0] != idx[:, 1]) & (idx[:, 1] != idx[:, 2]) & (idx[:, 0] != idx[:, 2])]
    e = np.sort(np.concatenate([idx[:, [0, 1]], idx[:, [1, 2]], idx[:, [2, 0]]]), axis=1)
    _, cnt = np.unique(e, axis=0, return_counts=True)
    return bool((cnt == 2).all())


def fillet(shape, groups, warnings, label):
    """groups: [(name, radius, predicate)]. Tries all at once, then one group at
    a time with shrinking radii; records any group it had to shrink or skip."""
    groups = [g for g in groups if g[1] > 1e-3]
    if not groups:
        return shape

    def attempt(s, gs, scale):
        mf = BRepFilletAPI_MakeFillet(s)
        n = 0
        for _, r, pred in gs:
            for e in (pred(s) if getattr(pred, "selector", False) else edges_where(s, pred)):
                mf.Add(r * scale, e)
                n += 1
        if n == 0:
            return s
        mf.Build()
        if not mf.IsDone():
            return None
        out = mf.Shape()
        return out if BRepCheck_Analyzer(out).IsValid() else None

    try:
        r = attempt(shape, groups, 1.0)
        if r is not None:
            return r
    except Exception:
        pass
    for g in groups:
        for scale in (1.0, 0.7, 0.45, 0.25):
            try:
                r = attempt(shape, [g], scale)
            except Exception:
                r = None
            if r is not None:
                shape = r
                if scale < 1:
                    warnings.append(f"{label} {g[0]} 필렛 {g[1]:.2f}→{g[1] * scale:.2f} mm로 줄임")
                break
        else:
            warnings.append(f"{label} {g[0]} 필렛 실패, 생략")
    return shape


# ---------------------------------------------------------------- stage cache
# Each output shape depends on a subset of the parameters. A slider that only
# touches the bottom (logo, silhouette) or only the top openings reuses the
# rest; the expensive part (B-spline top + pocket cut) is its own stage.
_CACHE = {}
_CACHE_MAX = 24
VIEW_ONLY = {"quality"}
BOTTOM_ONLY = {"flangeBot", "silhouette", "melt", "bottomRise", "silGrow", "silR", "logo", "logoW", "logoH",
               "logoX", "logoY", "nut", "logoMelt"}
FLEX = {"flexDir", "flexL", "flexW", "flexT", "flexSlot", "flexTip"}
TOP_ONLY = {"usbW", "usbH", "auxD", "openFillet", "headRecess", "ledMode", "ledSkin", "gridStep", "keyRise",
            "btnMode", "btnPrint", "cavityGrow", "cavityMerge", "cavityStyle", "layerH", "surface", "flankW", "blend",
            "levelMerge"} | FLEX
# top parameters applied after the base stage (openings, holes, slot, rim fillets)
TOP_FINAL = {"usbW", "usbH", "auxD", "openFillet", "headRecess", "screwD", "holeInset", "slotL", "slotW",
             "slotR", "slotFillet", "slotEdge", "keyRise"} | FLEX


def _key(P, exclude, tag):
    import hashlib, json
    sub = {k: v for k, v in sorted(P.items()) if k not in exclude and k not in VIEW_ONLY and not k.startswith("_")}
    return tag + hashlib.sha1(json.dumps(sub, sort_keys=True, default=str).encode()).hexdigest()[:16]


def stage_keys(P):
    return (_key(P, BOTTOM_ONLY | TOP_FINAL, "base-"), _key(P, BOTTOM_ONLY | {"keyRise"}, "top-"),
            _key(P, TOP_ONLY, "bot-"), _key(P, BOTTOM_ONLY | TOP_FINAL - {"keyRise"}, "btn-"))


def cache_put(k, v):
    _CACHE[k] = v
    while len(_CACHE) > _CACHE_MAX:
        _CACHE.pop(next(iter(_CACHE)))


# ---------------------------------------------------------------- the case
def build(P, D):
    P = {**DEFAULTS, **P}
    # the browser sends whole-number sliders as ints (4, not 4.0); numpy arrays
    # built from them became integer arrays and truncated every height
    P = {k_: float(v_) if isinstance(v_, int) and not isinstance(v_, bool) else v_ for k_, v_ in P.items()}
    lay_ = P["layerH"]

    def on_layer(h):
        """Height above the bed moved up to a quarter layer past a slice
        plane (Bambu 0.2 mm: 0.05, 0.25, ...), clear of both the layer tops
        and the mid-layer planes slicers sample."""
        if lay_ <= 0:
            return h
        off = lay_ / 4
        return off + math.ceil((h - off) / lay_ - 1e-6) * lay_
    warnings = []
    T = D["thickness"]
    bx0, by0, bx1, by1 = D["board"]
    parts = {p["ref"]: p["box"] for p in D["parts"]}
    c, t, split = P["clear"], P["wall"], P["split"]
    # the board's front edge is its USB face: it sits right against the front
    # wall (0.1 mm), so the wall in front of it stays thick and the board
    # pocket's floor does not show through the USB opening
    cf = min(c, 0.1)
    # plate top and bottom are measured from the board bottom (z = 0), not from
    # the split: raising the split (board recess in the bottom shell) moves
    # only the joint line, the outside and the pads stay where they were
    plateTop = max(P["flangeTop"], split + 1.0)
    plateBot = min(-P["flangeBot"], split - 1.0)
    if T + c + 0.6 > plateTop:
        plateTop = T + c + 0.6
        warnings.append(f"판 윗면을 보드를 덮도록 {plateTop:.1f} mm로 올림")
    if P["blob"] and P["surface"] == "pillow":
        # the plate's own top is part of the B-spline surface too: keep it
        # off a slice plane like the pad tops (moves it up by at most 0.2)
        plateTop = split + on_layer(plateTop - split)
    j1, j2, sw, led = parts["J1"], parts["J2"], parts["SW1"], parts["D4"]
    lip = P["lip"]
    usbFace, auxFace = j1[1], j2[1]
    # the plate front sits `lip` in front of the USB face, or further out if
    # that leaves less than `frontWall` between it and the board pocket (a
    # thinner skirt prints as a single loose line). The USB-C opening is one
    # stadium the size of a cable overmold, straight through to the
    # connector face, like the AUX hole (no inner lip)
    usbLip = usbFace - lip
    usbFront = min(usbLip, by0 - cf - P["frontWall"])
    auxFront = min(auxFace - lip, usbFront)
    frontY = usbFront
    relief = True                 # J1 pad spans the stadium (flat roof over it)
    swx, swy, swTop = (sw[0] + sw[3]) / 2, (sw[1] + sw[4]) / 2, sw[5]
    cap = P["btn"] and P["btnMode"] == "cap"      # separate captive key cap
    flex = P["btn"] and P["btnMode"] == "flex"    # cantilever cut into the shell
    keyD, travel = P["keyD"], 0.5
    flangeD = keyD + 2.4
    # printed in place: the cap is modelled in its seat with print gaps and
    # held by two thin ties that break on the first press
    inplace = P["btn"] and P["btnMode"] == "cap" and P["btnPrint"] == "inplace"
    cbD = flangeD + (1.2 if inplace else 0.5)
    key_gap = 0.8 if inplace else 0.3
    cbTop = swTop + 0.1 + 0.8 + travel

    # ---- islands
    members = []
    for ref, b in parts.items():
        x0, y0, x1, y1, top = b[0], b[1], b[3], b[4], b[5]
        if ref == "SW1" and cap:
            half = max((x1 - x0) / 2, (y1 - y0) / 2, cbD / 2 + 0.3)   # flat roof over the whole seat
            x0, x1, y0, y1 = swx - half, swx + half, swy - half, swy + half
            top = max(top, cbTop + 1.2 - c - t)
        if ref == "J1" and relief:
            # the pad's flat top spans the plug relief, so the relief's upper
            # corners stay under a full roof instead of breaking the flank
            ucx, rw0 = (b[0] + b[3]) / 2, P["reliefW"] / 2
            x0, x1 = min(x0, ucx - rw0), max(x1, ucx + rw0)
            # and stands tall enough that the opening's rim fillet and the
            # pad's front edge fillet both fit in the roof above the opening
            uz_top = (b[2] + b[5]) / 2 + P["reliefH"] / 2
            top = max(top, uz_top + P["plateEdge"] + P["openFillet"] + 0.25 - c - t)
        if top + c + P["skin"] <= plateTop:
            continue
        clip = usbFront if ref == "J1" else auxFront if ref == "J2" else frontY
        members.append(dict(ref=ref, box=(x0, y0, x1, y1), top=top, clip=clip))
    R = max(P["cornerR"], t * 0.5)
    blob = P["blob"]
    for m in members:
        x0, y0, x1, y1 = m["box"]
        hx, hy = (x1 - x0) / 2 + t, (y1 - y0) / 2 + t
        # front parts: the pad reaches (or nearly reaches) the front face
        m["front"] = (y0 + y1) / 2 - hy < m["clip"] + 1.2
        if m["front"]:
            # front parts: square corners at the front (sides meet the face at
            # 90 degrees), running 0.5 mm past it; clipped to the plate later
            yb = m["clip"] - 0.5 - R
            yt = (y0 + y1) / 2 + hy
            f = rrect_face((x0 + x1) / 2, (yb + yt) / 2, hx, (yt - yb) / 2, min(R, hx))
            f = items(common(f, rect_face(-1e3, m["clip"] - 0.5, 1e3, 1e3)), TopAbs_FACE)[0]
        else:
            f = rrect_face((x0 + x1) / 2, (y0 + y1) / 2, hx, hy, min(R, hx, hy))
        m["foot"] = f
    parent = list(range(len(members)))
    def root(i):
        while parent[i] != i:
            i = parent[i]
        return i
    for i in range(len(members)):
        for j in range(i + 1, len(members)):
            if BRepExtrema_DistShapeShape(members[i]["foot"], members[j]["foot"]).Value() < P["gap"]:
                parent[root(j)] = root(i)
    for m in members:
        # how far the surface reaches past the foot (organic blend spreads it)
        m["base"] = offset(m["foot"], P["organic"] * 0.5)[0] if blob and P["organic"] > 0.05 else m["foot"]
    # ---- plate outline: parts footprint + margin, front edge flush with the
    # USB face, the AUX pad bulging out, and an optional tab for the ring.
    allx0 = min(b[0] for b in parts.values()); allx1 = max(b[3] for b in parts.values())
    ally1 = max(b[4] for b in parts.values())
    m_ = P["margin"]
    px0, px1, py0, py1 = allx0 - m_, allx1 + m_, frontY, ally1 + m_
    side, tab = P["ringSide"], (P["tab"] if P["ring"] else 0.0)
    tx0, tx1, ty1 = px0, px1, py1
    if side == "top":
        ty1 += tab
    elif side == "left":
        tx0 -= tab
    else:
        tx1 += tab
    aux = next((m for m in members if m["ref"] == "J2"), None)
    if aux:
        ax0, _, _, ax1, _, _ = bbox(aux["base"])
        fx0, fx1 = ax0 - 1.0, ax1 + 1.0
    else:
        fx0 = fx1 = None
    # front corners end 1.2 mm before any pad that reaches the front edge
    fronts = [bbox(m["base"]) for m in members if bbox(m["base"])[1] < m["clip"] + 0.05]
    rfl = min([P["plateR"]] + [b[0] - tx0 - 1.2 for b in fronts])
    rfr = min([P["plateR"]] + [tx1 - b[3] - 1.2 for b in fronts])
    plate_face = plate_outline(tx0, tx1, ty1, frontY, auxFront, fx0, fx1, P["plateR"], P["plateOrganic"],
                               rfl, rfr)
    # corner screws sit at the plate corners. Where a pad is in the way the
    # hole steps outward and the plate grows a small trapezoid tab around it:
    # straight outer side, slanted return to the plate edge, lightly rounded.
    sd, ins = P["screwD"], P["holeInset"]
    head_d, head_h = {2.0: (3.8, 2.0), 2.5: (4.5, 2.5), 3.0: (5.5, 3.0)}.get(sd, (sd * 1.85, sd))
    seat_r = head_d / 2 + 0.25 if P["headRecess"] != "none" else sd * 0.95
    def pad_clear(x, y):
        v = BRepBuilderAPI_MakeVertex(gp_Pnt(x, y, 0)).Vertex()
        return all(BRepExtrema_DistShapeShape(v, m["base"]).Value() >= seat_r + 0.6 for m in members)
    def low_y(face, x):
        return bbox(common(face, rect_face(x - 0.05, -1e3, x + 0.05, 1e3)))[1]
    def high_y(face, x):
        return bbox(common(face, rect_face(x - 0.05, -1e3, x + 0.05, 1e3)))[4]
    screws, tabs = [], []
    for x, front, sx in ((tx0 + ins, True, -1), (tx1 - ins, True, 1), (tx0 + ins, False, -1), (tx1 - ins, False, 1)):
        edge = tx0 if sx < 0 else tx1
        yb = low_y(plate_face, x) if front else high_y(plate_face, x)   # front or back edge
        y = yb + ins if front else yb - ins
        d_ = 0.0
        while d_ < 15 and not pad_clear(x + sx * d_, y):
            d_ += 0.25
        if d_ > 1e-6:
            # a hole that needs a tab moves away from the corner along the edge
            y += (1 if front else -1) * P["tabLift"]
            d_ = 0.0
            while d_ < 15 and not pad_clear(x + sx * d_, y):
                d_ += 0.25
        x += sx * d_
        screws.append((x, y))
        if d_ > 1e-6:
            tabs.append((x, y, sx, front))
    if tabs:
        # The side with the moved hole is recessed by sideCut from below the
        # far corner hole all the way down through the corner. A slim tab,
        # centred on the hole, stands out of that recessed edge and closes
        # back into it at both ends (AUX-jog S-curve radius). Below the tab
        # the recessed edge turns into the front edge with its own rounded
        # corner (tabCorner).
        rho = P["plateOrganic"]
        shape_ = plate_face
        corners_ = []
        for x, y, sx, front in tabs:
            edge = tx0 if sx < 0 else tx1
            cut_ = P["sideCut"]
            nut_r_ = (({2.0: 4.0, 2.5: 5.0, 3.0: 5.5}.get(sd, sd * 1.8) + 0.3) / math.sqrt(3)) if P["nut"] else 0
            ring_r = max(seat_r, nut_r_)
            out = x + sx * (ring_r + 1.6)        # 1.6 mm wall past the screw seat / nut pocket
            a_ = ring_r + 2.0
            sxa, sxb = sorted((edge - sx * 15.0, edge))
            sb_ = bbox(common(plate_face, rect_face(sxa, -1e3, sxb, 1e3)))
            yb = sb_[1] if front else sb_[4]
            if cut_ > 0.05:
                same_side = [hy for hx, hy in screws if abs(hx - (edge - sx * ins)) < 0.01]
                far_y = same_side[0] if same_side else (ty1 - ins if front else py0 + ins)
                ya = far_y - (1 if front else -1) * (ins + 3.0)
                lo_, hi_ = sorted((ya, yb - (1 if front else -1) * 10.0))   # on through the corner
                cx0, cx1 = sorted((edge - sx * cut_, edge + sx * 20.0))
                shape_ = max(items(cut(shape_, [rect_face(cx0, lo_, cx1, hi_)]), TopAbs_FACE), key=area)
            # round the recessed edge into the front edge first, then add the
            # tab: the closing/opening below blends the two smoothly
            rc = P["tabCorner"]
            xl, sy = edge - sx * cut_, (-1 if front else 1)
            ccx, ccy = xl - sx * rc, yb - sy * rc
            bx0_, bx1_ = sorted((ccx, xl + sx * 10.0))
            by0_, by1_ = sorted((ccy, yb + sy * 10.0))
            cusp = cut(rect_face(bx0_, by0_, bx1_, by1_), [circle_face(ccx, ccy, rc)])
            shape_ = max(items(cut(shape_, [cusp]), TopAbs_FACE), key=area)
            x0_, x1_ = sorted((edge - sx * (cut_ + 3.0), out))
            shape_ = items(fuse([shape_, rect_face(x0_, y - a_, x1_, y + a_)]), TopAbs_FACE)[0]
        closed = closing([shape_], rho)
        opened = [g for f_ in closed for o_ in offset(f_, -rho) for g in offset(o_, rho)]
        plate_face = max(opened or closed, key=area)
    for m in members:
        m["foot"] = items(common(m["foot"], plate_face), TopAbs_FACE)[0]

    # ---- islands. Organic (blob): every raised part is a rounded box grown by
    # the wall and smooth-unioned with its neighbours and with the plate (the
    # first prototype's SDF), sampled as a height map and turned into one
    # continuous B-spline surface. Islands: flat pads per group, as before.
    k = P["organic"]
    islands = []
    kc = max(k, P["gap"] / 2 + 0.05)
    hf = None
    if blob:
        for r_ in sorted(set(root(i) for i in range(len(members)))):
            group = [m for i, m in enumerate(members) if root(i) == r_]
            feet = [g for m in group for g in offset(m["foot"], k * 0.5)] if k > 0.05 else [m["foot"] for m in group]
            for f in [g for f in closing(feet, kc) for g in items(common(f, plate_face), TopAbs_FACE)]:
                islands.append(dict(face=f, levels=[], refs=[m["ref"] for m in group]))
        # rim points to keep flat near: the whole outline except where a
        # connector pad is meant to run out through the front face
        import numpy as np
        rim = []
        for w in items(plate_face, TopAbs_WIRE):
            for e in items(w, TopAbs_EDGE):
                from OCP.BRepAdaptor import BRepAdaptor_Curve
                cv = BRepAdaptor_Curve(e)
                u0, u1 = cv.FirstParameter(), cv.LastParameter()
                n = max(8, int(abs(u1 - u0) * (1 if str(cv.GetType()).endswith("Line") else 3) / 0.25))
                for i in range(n + 1):
                    p = cv.Value(u0 + (u1 - u0) * i / n)
                    rim.append((p.X(), p.Y()))
        rim = np.array(rim)
        keep = np.ones(len(rim), bool)
        band_end = P["plateEdge"] + 0.3 + 1.6
        for m in members:
            # never flatten the surface over a part: rim points within the
            # band of any part's wall are left alone (covering the part wins
            # over keeping the rim flat)
            bx0_, by0_, bx1_, by1_ = m["box"]
            dxp = np.maximum(np.maximum(bx0_ - rim[:, 0], rim[:, 0] - bx1_), 0)
            dyp = np.maximum(np.maximum(by0_ - rim[:, 1], rim[:, 1] - by1_), 0)
            keep &= np.hypot(dxp, dyp) > t + c + band_end + 0.3
        # front parts run well past the face, so their top stays full height
        # right to the front edge (the box's rounded edge falls outside the
        # plate): the lip and the plug relief keep a full roof
        # pad tops between two slice planes: a flat top lying on a layer line
        # prints a stray partial layer wherever its last 0.01 mm of noise or
        # its soft shoulder crosses the plane
        blob_boxes = [(m["box"][0], min(m["box"][1], m["clip"] - t - 1.5) if m["front"] else m["box"][1],
                       plateTop - 3.0, *m["box"][2:],
                       split + on_layer(m["top"] + c + t + 0.1 - split) - (t + 0.1)) for m in members]
        make_hf = lambda gs: blob_heightfield(blob_boxes, plateTop, t + 0.1, k, bbox(plate_face), gs,
                                              flat_edge=rim[keep], band=(P["plateEdge"] + 0.3, 1.6))
        if P["surface"] == "pillow":
            # pillows: per group, one flat region per level. Levels are the
            # members' cover heights on the layer grid; levels closer than
            # levelMerge collapse to the higher one, and pads of one level
            # nearer than `gap` share one plateau instead of a saddle
            regions = []
            # flat top: the part box grown by pad_e (less than the wall; the
            # flank's upper shoulder still keeps `wall` over the box edge,
            # checked by the cover envelope); front pads run past the face
            pad_e = 0.6 * t
            pad_top = {}
            for m in members:
                x0_, y0_, x1_, y1_ = m["box"]
                hx_, hy_ = (x1_ - x0_) / 2 + pad_e, (y1_ - y0_) / 2 + pad_e
                rr_ = min(P["cornerR"], hx_, hy_)
                if m["front"]:
                    yb_, yt_ = m["clip"] - 2.0 - rr_, (y0_ + y1_) / 2 + hy_
                    f_ = rrect_face((x0_ + x1_) / 2, (yb_ + yt_) / 2, hx_, (yt_ - yb_) / 2, rr_)
                    pad_top[m["ref"]] = items(common(f_, rect_face(-1e3, m["clip"] - 2.0, 1e3, 1e3)), TopAbs_FACE)[0]
                else:
                    pad_top[m["ref"]] = rrect_face((x0_ + x1_) / 2, (y0_ + y1_) / 2, hx_, hy_, rr_)
            for r_ in sorted(set(root(i) for i in range(len(members)))):
                group = [m for i, m in enumerate(members) if root(i) == r_]
                lv = {m["ref"]: split + on_layer(m["top"] + c + t + 0.1 - split) for m in group}
                # a pad joins its nearest taller neighbour (within `gap`) when
                # the step between them is under levelMerge: neighbours only,
                # so one tall connector never drags the whole group up
                near = {m["ref"]: [n["ref"] for n in group if n is not m and BRepExtrema_DistShapeShape(
                    pad_top[m["ref"]], pad_top[n["ref"]]).Value() < P["gap"]] for m in group}
                for _ in range(len(group)):
                    changed = False
                    for m in sorted(group, key=lambda m: lv[m["ref"]]):
                        ups = [lv[n] for n in near[m["ref"]] if 1e-6 < lv[n] - lv[m["ref"]] < P["levelMerge"]]
                        if ups:
                            lv[m["ref"]] = min(ups)
                            changed = True
                    if not changed:
                        break
                for m in group:
                    m["level"] = lv[m["ref"]]
                for L_ in sorted(set(lv.values()), reverse=True):
                    # only pads at this level bridge each other: closing all
                    # pads at or above it turned the whole board into one
                    # low terrace
                    feet = [pad_top[m["ref"]] for m in group if abs(lv[m["ref"]] - L_) < 1e-6]
                    regions.append((closing(feet, P["gap"] / 2), L_))
            # the flank ends where the old melted pad ended (m["base"]), so
            # the plate outline, screws and tabs keep their places
            flank_w = min(P["flankW"], t + 0.5 * P["organic"] + 0.3 - pad_e)
            cover = [(m["box"][0] - c, (m["clip"] - 3.0) if m["front"] else m["box"][1] - c, m["box"][2] + c,
                      m["box"][3] + c, m["top"] + c, t) for m in members]
            make_hf = lambda gs: pillow_heightfield(regions, plateTop, bbox(plate_face), gs, flank_w,
                                                    P["blend"], flat_edge=rim[keep],
                                                    band=(P["plateEdge"] + 0.3, 1.6), cover=cover)
        hf = make_hf(P["gridStep"])
    else:
        for r_ in sorted(set(root(i) for i in range(len(members)))):
            group = [m for i, m in enumerate(members) if root(i) == r_]
            region = closing([m["foot"] for m in group], kc)
            for f in [g for f in region for g in items(common(f, plate_face), TopAbs_FACE)]:
                mine = [m for m in group if inside(f, (m["box"][0] + m["box"][2]) / 2,
                                                   max((m["box"][1] + m["box"][3]) / 2, m["clip"] + 0.2),
                                                   1e-3) in (TopAbs_IN, TopAbs_ON)]
                if mine:
                    islands.append(dict(face=f, levels=[(max(m["top"] for m in mine) + c + t, [f])],
                                        refs=[m["ref"] for m in mine]))

    def plate_half(z0, z1, wl):
        return fillet(extrude(plate_face, z0, z1), [("판 이음매", P["seam"], at_z(split))], wl, "판")

    def island_gap(isl):
        gaps = [BRepExtrema_DistShapeShape(isl["face"], o["face"]).Value()
                for o in islands if o is not isl]
        return min(gaps) if gaps else 1e9

    def on_outline_top(x0, y0, z0, x1, y1, z1, e):
        mx, my, mz = edge_mid(e)
        # the rim on top, not the vertical joints between side faces
        vertical = abs(x1 - x0) < 0.05 and abs(y1 - y0) < 0.05
        return not vertical and mz > split + 0.3 and inside(plate_face, mx, my, 1e-3) == TopAbs_ON

    rb0 = P["baseFillet"]
    z_isl = split + P["seam"] + 0.02
    # ---- stage cache: rebuild only what the changed parameters touch
    k_base, k_top, k_bot, k_btn = stage_keys(P)
    # this build's cached stages become the newest entries, so the puts later
    # in the same build never evict one of them (oldest goes first)
    for k_ in (k_base, k_top, k_bot, k_btn, k_top + "|" + k_btn, k_top + "|" + k_btn + "|one"):
        if k_ in _CACHE:
            _CACHE[k_] = _CACHE.pop(k_)
    need_top = k_top not in _CACHE
    need_base = need_top and k_base not in _CACHE
    need_bot = k_bot not in _CACHE
    warn_base, warn_top, warn_bot = [], [], []
    top = bottom = None
    if need_base:
        if blob:
            # ---- top shell: the B-spline surface swept down, cut to the plate outline
            rim_groups = [("판 모서리", P["plateEdge"], on_outline_top),
                          ("판 이음매", P["seam"], both(at_z(split), lambda *a: True))]

            def body_of(h_):
                b_ = BRepPrimAPI_MakePrism(h_["face"], gp_Vec(0, 0, -(h_["zmax"] - split + 5))).Shape()
                return unify(common(b_, extrude(plate_face, split, h_["zmax"] + 2)))

            def rim_once(s_):
                # one direct attempt: the rim fillet on B-spline intersection
                # curves fails outright for some exact geometries
                mf = BRepFilletAPI_MakeFillet(s_)
                for _, r_, pred in rim_groups:
                    for e in edges_where(s_, pred):
                        mf.Add(r_, e)
                try:
                    mf.Build()
                    if mf.IsDone() and BRepCheck_Analyzer(mf.Shape()).IsValid() and mesh_closed(mf.Shape()):
                        return mf.Shape()
                except Exception:
                    pass
                return None

            top = None
            for f_ in (1.0, 0.97, 1.03, 0.94, 1.06):
                h_ = hf if f_ == 1.0 else make_hf(P["gridStep"] * f_)
                r_ = rim_once(body_of(h_))
                if r_ is not None:
                    top, hf = r_, h_
                    break
            if top is None:   # fall back to shrinking / skipping, with a warning
                top = fillet(body_of(hf), rim_groups, warn_base, "상판")
        else:
            solids = [plate_half(split, plateTop, warn_base)]
            for isl in islands:
                for L, faces in isl["levels"]:
                    solids += [extrude(f_, z_isl, L) for f_ in faces]
            top = fuse(solids)
            groups = []
            for i, isl in enumerate(islands):
                reg = isl["face"]
                L = isl["levels"][0][0]
                h_ = L - plateTop
                groups.append((f"패드{i + 1} 밑", min(rb0, h_ * 0.4, island_gap(isl) / 2 - 0.05),
                               level_edges(plateTop, reg, concave=True)))
                groups.append((f"패드{i + 1} 윗모서리", min(P["topFillet"], R - 0.05, h_ * 0.55),
                               level_edges(L, reg, concave=False, skip_y=(frontY, auxFront))))
            groups.append(("판 모서리", P["plateEdge"], level_edges(plateTop, None, concave=False)))
            top = fillet(top, groups, warn_base, "상판")

    # ---- bottom shell: plate + the PCBA outline as a silhouette underneath,
    # with the logo raised on it. Melt (default): silhouette and logo are
    # smooth-unioned into the plate like the top and become one B-spline
    # surface. Otherwise they are flat extrusions with fillets.
    if need_bot:
        rise = P["bottomRise"] if P["silhouette"] else 0.0
        if P["melt"] and rise > 0.05:
            rise = plateBot - (split - on_layer(split - (plateBot - rise)))
        zsb = plateBot - rise
        sils = []
        if rise > 0.05:
            # the PCBA as seen from below: board plus everything hanging past it
            # (antenna end of the module, AUX nose), grown, then rounded
            g_ = P["silGrow"]
            outline = union2d([rect_face(bx0, by0, bx1, by1)] +
                              [rect_face(b[0], b[1], b[3], b[4]) for b in parts.values()
                               if b[0] < bx0 or b[1] < by0 or b[3] > bx1 or b[4] > by1])
            grown = union2d([g for f_ in outline for g in offset(f_, g_)]) if g_ > 1e-3 else outline
            rounded = closing(grown, P["silR"])
            inner = offset(plate_face, -(P["plateEdge"] + 1.0 + (P["organic"] * 0.5 if P["melt"] else 0)))
            # keep the silhouette clear of the screw holes, so every nut pocket
            # sits in the flat floor and its rim can be rounded evenly
            nut_r0 = (({2.0: 4.0, 2.5: 5.0, 3.0: 5.5}.get(sd, sd * 1.8) + 0.3) / math.sqrt(3)) if P["nut"] else sd
            keep_out = [circle_face(x_, y_, nut_r0 + 1.2 + (P["organic"] if P["melt"] else 0.4)) for x_, y_ in screws]
            rounded = [g for f_ in rounded for g in items(cut(f_, keep_out), TopAbs_FACE)]
            for f_ in rounded:
                for h_ in inner:
                    for s_ in items(common(f_, h_), TopAbs_FACE):
                        # round the corners the plate edge clip leaves behind
                        ro = min(P["silR"], 1.5)
                        s2 = [g for o_ in offset(s_, -ro) for g in offset(o_, ro)] if ro > 0.05 else [s_]
                        sils += [g for g in s2 if area(g) > 4.0]

        # logo: on the roomiest spot of the largest silhouette, mirrored so it
        # reads from below
        logo_path = Path(__file__).with_name("lovelace-logo.svg")
        lfaces, region = [], None
        if P["logo"] and logo_path.exists():
            if sils:
                big = max(sils, key=area)
                bw = items(big, TopAbs_WIRE)
                x0_, y0_, _, x1_, y1_, _ = bbox(big)
                best = (-1, 0, 0)
                yy = y0_ + 1
                while yy < y1_:
                    xx = x0_ + 1
                    while xx < x1_:
                        if inside(big, xx, yy, 1e-3) == TopAbs_IN:
                            v = BRepBuilderAPI_MakeVertex(gp_Pnt(xx, yy, 0)).Vertex()
                            dd = min(BRepExtrema_DistShapeShape(v, w_).Value() for w_ in bw)
                            if dd > best[0]:
                                best = (dd, xx, yy)
                        xx += 2.0
                    yy += 2.0
                cx0, cy0 = best[1], best[2]
            else:
                cx0, cy0 = (px0 + px1) / 2, (py0 + py1) / 2
            lx, ly = cx0 + P["logoX"], cy0 + P["logoY"]
            lfaces = svg_faces(logo_path.read_text(), lx, ly, P["logoW"], mirror=True)
            region = next((s_ for s_ in sils if inside(s_, lx, ly, 1e-3) == TopAbs_IN), None)
            lb = bbox(fuse(lfaces)) if len(lfaces) > 1 else bbox(lfaces[0])
            corners = [(lb[0], lb[1]), (lb[3], lb[1]), (lb[0], lb[4]), (lb[3], lb[4])]
            if region is not None:
                ok = all(inside(region, x, y, 1e-3) == TopAbs_IN for x, y in corners)
            else:
                ok = all(inside(plate_face, x, y, 1e-3) == TopAbs_IN for x, y in corners) and not any(
                    inside(s_, x, y, 1e-3) == TopAbs_IN for s_ in sils for x, y in corners)
            if not ok:
                warn_bot.append("로고가 실루엣/판 경계에 걸침 — 위치나 크기를 바꾸세요")
        zlogo = zsb if region is not None else plateBot

        def on_outline_bottom(x0, y0, z0, x1, y1, z1, e):
            mx, my, mz = edge_mid(e)
            vertical = abs(x1 - x0) < 0.05 and abs(y1 - y0) < 0.05
            return not vertical and mz < split - 0.3 and inside(plate_face, mx, my, 1e-3) == TopAbs_ON

        if P["melt"] and (sils or lfaces):
            bgroups_ = [("판 모서리", P["plateEdge"], on_outline_bottom),
                        ("판 이음매", P["seam"], both(at_z(split), lambda *a: True))]

            logo_h = on_layer(split - zlogo + P["logoH"]) - (split - zlogo)
            # the logo either melts into the silhouette, or (default) stands on
            # it as a crisp straight-walled emboss: melted, a 16 mm logo turns
            # into soft mounds that print as stacked rings
            melt_logo = lfaces if P["logoMelt"] else []

            def bottom_body(step_):
                bh_ = melt_bottom(sils, melt_logo, plateBot, rise, zlogo, logo_h, P["organic"],
                                  bbox(plate_face), step_)
                b_ = BRepPrimAPI_MakePrism(bh_["face"], gp_Vec(0, 0, split - bh_["zmin"] + 5)).Shape()
                return unify(common(b_, extrude(plate_face, bh_["zmin"] - 2, split)))

            bottom = None
            base_step = min(P["gridStep"], 0.5)   # finer: keeps the logo crisp
            for f_ in (1.0, 0.96, 1.04, 0.92):
                body_ = bottom_body(base_step * f_)
                mf = BRepFilletAPI_MakeFillet(body_)
                for _, r_, pred in bgroups_:
                    for e in edges_where(body_, pred):
                        mf.Add(r_, e)
                try:
                    mf.Build()
                    if mf.IsDone() and BRepCheck_Analyzer(mf.Shape()).IsValid():
                        bottom = mf.Shape()
                        break
                except Exception:
                    pass
            if bottom is None:
                bottom = fillet(bottom_body(base_step), bgroups_, warn_bot, "하판")
            if lfaces and not P["logoMelt"]:
                logo = [BRepPrimAPI_MakePrism(moved(f, dz=zlogo + 0.3), gp_Vec(0, 0, -(logo_h + 0.3))).Shape()
                        for f in lfaces]
                bottom = fuse([bottom] + logo)
        else:
            solids = [plate_half(plateBot, split, warn_bot)]
            for s_ in sils:
                solids.append(extrude(s_, zsb, split - P["seam"] - 0.02))
            bottom = fuse(solids)
            bgroups = [("판 모서리", P["plateEdge"], level_edges(plateBot, None, concave=False, up=-1))]
            for i, s_ in enumerate(sils):
                bgroups.append(("실루엣 밑", min(rb0 * 0.6, rise * 0.4), level_edges(plateBot, s_, concave=True, up=-1)))
                bgroups.append(("실루엣 모서리", min(P["topFillet"], rise * 0.5), level_edges(zsb, s_, concave=False, up=-1)))
            bottom = fillet(bottom, bgroups, warn_bot, "하판")
            if lfaces:
                logo = [BRepPrimAPI_MakePrism(moved(f, dz=zlogo + 0.01), gp_Vec(0, 0, -(P["logoH"] + 0.01))).Shape()
                        for f in lfaces]
                bottom = fuse([bottom] + logo)

    # ---- pockets: board + every part, with clearance; connectors stop at their face
    # thickness slack: the board rests on the bottom floor and the top shell
    # only bears on it at the H1 post, which stops `boardGapZ` above the
    # board top (PCB thickness tolerance, print error, warp)
    gz = P["boardGapZ"]
    if abs(gz - c) < 0.02:
        gz += 0.025                     # off the board pocket's ceiling plane
    pockets = [box(bx0 - c, by0 - cf, 0, bx1 + c, by1 + c, T + max(c, gz + 0.05))]
    # parts under a pad keep a pocket that follows them (the pad surface is
    # shaped around them); small parts under the flat plate get coarse,
    # merged steps instead: footprints grown by `cavityGrow`, ceilings rounded
    # up to 0.4 mm steps (two 0.2 mm layers), nearby ones bridged by closing.
    # Nothing collides, and the inside prints as a few flat terraces.
    padded = {m["ref"] for m in members}
    tiers, tall, top_only = [], [], []
    if split < 0.05:
        # board pocket floor flush with the top shell's split face: run the
        # top's copy of it below the split (coplanar faces trip the boolean)
        top_only.append(box(bx0 - c, by0 - cf, split - 0.5, bx1 + c, by1 + c, 0.01))
    g_, step_ = c + P["cavityGrow"], 0.4
    cap_z = plateTop - P["skin"]
    hollow = P["cavityStyle"] == "hollow" and hf is not None
    clean = P["cavityStyle"] == "clean" or hollow
    if clean:
        # few flat ceilings, so the slicer's supports stand at a handful of
        # heights and come out in large pieces: one ceiling over the whole
        # board under the flat plate (every part that is not under a pad
        # fits below plate top - skin), and under each pad one ceiling a
        # wall below the pad top. Pockets that share a ceiling merge.
        base_z = math.floor(cap_z / 0.05 + 1e-6) * 0.05
        if not hollow:
            pockets.append(extrude(rect_face(bx0 - c, by0 - cf, bx1 + c, by1 + c), T - 0.01, base_z))
        ceil_feet, ceil_ranges = [], []
        hollow_feet = [rect_face(bx0 - c, by0 - cf, bx1 + c, by1 + c)]
    for ref, b in parts.items():
        y0 = max(b[1] - c, by0 - cf) if b[1] >= by0 - 0.01 else b[1] - c
        if ref == "J1":
            y0 = usbFace
        elif ref == "J2":
            y0 = auxFace
        if ref in padded or ref in ("J1", "J2") or b[2] < T - 0.1 or P["cavityMerge"] <= 0 and P["cavityGrow"] <= 0:
            z0_ = b[2] - c
            if -0.01 < z0_ - split < 1.0:
                # a part hanging past the board (module antenna) would leave a
                # thin shelf of top shell under it: open that down to the split
                top_only.append(box(b[0] - c, y0, split - 0.5, b[3] + c, b[4] + c, z0_ + 0.01))
            # ceilings snapped up to 0.05 mm: parts 0.01 mm apart in height
            # would leave sliver steps that break the boolean
            zc_ = math.ceil((b[5] + c) / 0.05 - 1e-6) * 0.05
            if clean:
                # allowed ceiling range: clear the part, keep a full wall
                # under the pad; the heights are picked together below
                m_ = next((m for m in members if m["ref"] == ref), None)
                need_ = max(zc_, base_z)
                hi_ = need_
                if m_ is not None and "level" in m_:
                    hi_ = max(need_, math.floor((m_["level"] - t - 0.1) / 0.05 + 1e-6) * 0.05)
                if z0_ < T - 0.02:
                    pockets.append(box(b[0] - c, y0, z0_, b[3] + c, b[4] + c, T))   # part below the board top
                ceil_ranges.append([need_, hi_, rect_face(b[0] - c, y0, b[3] + c, b[4] + c), m_])
                hollow_feet.append(rect_face(b[0] - c, y0, b[3] + c, b[4] + c))
                continue
            pockets.append(box(b[0] - c, y0, z0_, b[3] + c, b[4] + c, zc_))
            if b[2] >= T - 0.1 or ref in ("J1", "J2"):
                tall.append((zc_, rect_face(b[0] - c, max(y0, by0 - cf), b[3] + c, b[4] + c)))
            continue
        if clean:
            continue                          # under the base ceiling
        lvl = max(min(math.ceil((b[5] + c - split) / step_ - 1e-6) * step_ + split, cap_z), b[5] + c)
        x0_, y0_ = max(b[0] - g_, bx0 - c), max(b[1] - g_, by0 - cf)
        x1_, y1_ = min(b[3] + g_, bx1 + c), min(b[4] + g_, by1 + c)
        tiers.append((lvl, rect_face(x0_, y0_, x1_, y1_)))
    if cap:
        # merge steps with the key seat too. The circle is 0.05 smaller than
        # the seat itself: the closings turn it into offset curves, and an
        # arc lying on the seat's own wall blows up the boolean's tolerances
        tall.append((cbTop, circle_face(swx, swy, cbD / 2 - 0.05)))
    inner_hf = None
    if hollow:
        # everything under the board (and parts hanging past it) is hollowed
        # out up to an even skin under the outer surface: the inside has no
        # part-shaped steps at all. Around the key seat the hollow stops at
        # the seat's ceiling, so the cap's flange is still held.
        inner_hf = eroded_surface(hf, P["skin"])
        hb_ = BRepPrimAPI_MakePrism(inner_hf["face"], gp_Vec(0, 0, -(inner_hf["zmax"] - T + 5))).Shape()
        region_ = union2d(hollow_feet)
        hol_ = common(hb_, fuse([extrude(f_, T - 0.01, inner_hf["zmax"] + 1) for f_ in region_]))
        if cap:
            hol_ = cut(hol_, [zcyl(swx, swy, cbD / 2 + 1.2, cbTop, inner_hf["zmax"] + 2)])
        pockets.append(hol_)
        ceil_ranges = []
    if clean:
        if cap:
            ceil_ranges.append([cbTop, cbTop, circle_face(swx, swy, cbD / 2 - 0.05), None])
        # as few ceiling heights as possible: interval stabbing, each chosen
        # height is the top of the range that ends lowest, shared by every
        # pocket whose range contains it (module and USB-C share one, ...)
        todo_ = sorted(ceil_ranges, key=lambda r_: r_[1])
        while todo_:
            z_ = todo_[0][1]
            hit_ = [r_ for r_ in todo_ if r_[0] - 1e-6 <= z_ <= r_[1] + 1e-6]
            for r_ in hit_:
                ceil_feet.append((z_, r_[2]))
                if r_[3] is not None:
                    r_[3]["ceil"] = z_
            todo_ = [r_ for r_ in todo_ if r_ not in hit_]
        for L_ in sorted({round(l_, 3) for l_, _ in ceil_feet if l_ > base_z + 0.01}, reverse=True):
            # each ceiling's region also takes in the taller pockets, so no
            # fin stands between a pocket and a taller neighbour
            fs_ = [f_ for l_, f_ in ceil_feet if l_ >= L_ - 1e-6]
            # a ceiling above the base stays under pads tall enough to cover
            # it (the bridges of the closing must not reach out under the
            # flat plate, where the surface is lower)
            cover_ = [rect_face(m["box"][0] - 0.6 * t, m["box"][1] - 0.6 * t - (5.0 if m["front"] else 0.0),
                                m["box"][2] + 0.6 * t, m["box"][3] + 0.6 * t)
                      for m in members if m.get("level", m["top"] + c + t + 0.1) >= L_ + t + 0.1 - 1e-6]
            if cap and L_ <= cbTop + 1e-6:
                cover_.append(circle_face(swx, swy, cbD / 2 + 0.3))   # the key seat is open anyway
            if not cover_:
                continue
            allow_ = closing(cover_, 0.5)      # no hairline notches between neighbours
            for f_ in closing(fs_, P["cavityMerge"]):
                for a_ in allow_:
                    for g2 in items(common(f_, a_), TopAbs_FACE):
                        pockets.append(extrude(g2, T - 0.01, L_))
    levels = sorted({round(l_, 3) for l_, _ in tiers}, reverse=True)
    for L_ in levels:
        # taller pockets join in, so the closing also bridges the thin fins
        # that would otherwise stand between a step and a part's own pocket
        fs_ = [f_ for l_, f_ in tiers + tall if l_ >= L_ - 1e-6]
        board_ = rect_face(bx0 - c, by0 - cf, bx1 + c, by1 + c)
        for f_ in closing(fs_, P["cavityMerge"]):
            for g2 in items(common(f_, board_), TopAbs_FACE):
                pockets.append(extrude(g2, T - 0.01, L_))
    if cap and P["cavityMerge"] > 0 and not clean:
        # the key cap seat is wide; where a taller pocket stands close to it,
        # join the two instead of leaving a thin wall between them
        seat_ = circle_face(swx, swy, cbD / 2 - 0.05)
        for L_, f_ in tall:
            gap_ = BRepExtrema_DistShapeShape(seat_, f_).Value()
            if gap_ >= 2 * P["cavityMerge"] or common_area(seat_, f_) > 0.9 * area(f_):
                continue                      # far away, or the switch's own pocket
            if L_ >= cbTop:
                top_z = cbTop
            elif gap_ < 0.6:
                top_z = L_                    # a lower pocket grazing the seat
            else:
                continue
            for g2 in closing([seat_, f_], P["cavityMerge"]):
                for g3 in items(common(g2, rect_face(bx0 - c, by0 - cf, bx1 + c, by1 + c)), TopAbs_FACE):
                    pockets.append(extrude(g3, T - 0.01, top_z))
    def surface_over(x, y):
        if hf is not None:
            return hf["at"](x, y)
        zs = [plateTop]
        for i in islands:
            zs += [L for L, faces in i["levels"] if any(inside(f_, x, y, 1e-3) == TopAbs_IN for f_ in faces)]
        return max(zs)
    ledx, ledy = (led[0] + led[3]) / 2, (led[1] + led[4]) / 2
    if P["ledMode"] == "window" and not hollow:     # hollow: the even skin is the window
        zt = surface_over(ledx, ledy) - P["ledSkin"]
        if clean:
            # reuse a ceiling height already in use when one fits (skin at
            # least 0.4 mm), so the window adds no support height of its own
            fits_ = [l_ for l_, _ in ceil_feet if led[5] + c <= l_ <= surface_over(ledx, ledy) - 0.4]
            if fits_:
                zt = min(fits_, key=lambda l_: abs(l_ - zt))
        if zt > led[5] + c:
            pockets.append(extrude(rrect_face(ledx, ledy, 1.4, 0.9, 0.9), T, zt))
    if cap:
        pockets.append(zcyl(swx, swy, cbD / 2, T - 0.01, cbTop))   # down to the board: no thin shelf
    h1 = next((h for h in D["holes"] if h["ref"] == "H1"), None)
    if need_base or need_bot:
        # no face merging on the cavity tool: UnifySameDomain hangs or
        # throws on some of these terrace stacks, and the tool only gets cut
        pocket = fuse(pockets, merge=False)
        if P["h1"] in ("pin", "dowel") and h1:
            # press post: the top shell bears on the board around H1
            pocket = cut(pocket, [zcyl(h1["x"], h1["y"], 2.2, T + gz, plateTop)], merge=False)
        pocket = unify_safe(pocket)
    # H1 dowel: a loose 1.75 mm filament piece in blind holes in both shells,
    # so both shells keep a completely flat face for the print bed
    dowel_r = 0.95                                   # Ø1.9 for Ø1.75 filament
    dowel_bot = max(-1.8, plateBot + 0.7)              # blind hole into the floor, 0.7 left
    dowel_top = None
    if P["h1"] == "dowel" and h1:
        dowel_top = min(T + c + 1.6, surface_over(h1["x"], h1["y"]) - 0.8)
        # off the 0.05 grid the pocket ceilings snap to (coplanar faces fail)
        dowel_top = math.floor((dowel_top - 0.025) / 0.05) * 0.05 + 0.025
    if need_base:
        top = cut_robust(top, [pocket] + top_only, pockets + top_only)
        if P["h1"] == "pin" and h1:
            top = cut(top, [zcyl(h1["x"], h1["y"], 1.15, T - 0.02, T + 0.6)])
        if dowel_top is not None:
            top = cut_robust(top, [zcyl(h1["x"], h1["y"], dowel_r, T - 0.02, dowel_top)],
                             [zcyl(h1["x"], h1["y"], dowel_r, T - 0.02, dowel_top)], warn_base, "다월 구멍")
        cache_put(k_base, (top, warn_base))
    elif need_top:
        top, wb_ = _CACHE[k_base]
        warn_base = list(wb_)
    if need_bot:
        # only pockets that reach below the split plane touch the bottom shell
        if bbox(pocket)[2] < split - 1e-4:
            bottom = cut_robust(bottom, [pocket], [p_ for p_ in pockets if bbox(p_)[2] < split - 1e-4])
        if P["h1"] == "pin" and h1:
            bottom = fuse([bottom, zcyl(h1["x"], h1["y"], 0.95, -0.05, T + 0.4)])
        if dowel_top is not None:
            bottom = cut(bottom, [zcyl(h1["x"], h1["y"], dowel_r, dowel_bot, split + 0.05)])

    # ---- openings and holes
    usbx, usbz = (j1[0] + j1[3]) / 2, (j1[2] + j1[5]) / 2
    auxx, auxz = (j2[0] + j2[3]) / 2, (j2[2] + j2[5]) / 2
    rw, rh = P["reliefW"] / 2, P["reliefH"] / 2
    ra = P["auxD"] / 2
    # both openings: straight sides down to the split when their lower edge
    # is near it (the bottom shell closes the U), rounded mouth built into
    # the tool. The mouth radius is limited by the roof left above it.
    def mouth(cx, ztop, hw, front_y):
        gaps = [(surface_over(cx + hw * q / 8.5, front_y) if blob else plateTop) - ztop for q in range(-8, 9)]
        return max(min(P["openFillet"], min(gaps) - P["plateEdge"] - 0.2), 0.0)
    usb_open = usbz > split + 0.5 and (usbz - rh) - split < 1.2
    usb_fr = mouth(usbx, usbz + rh, rw - rh, usbFront)
    # (U: the rounded bottom corners of the tool sit wholly below the split)
    usb_tool = flared_opening(usbx, split - rh - 1.0 if usb_open else usbz - rh, usbz + rh, rw, rh,
                              usbFront, usbFace + 0.02, usb_fr)
    aux_open = auxz > split + 0.5 and (auxz - ra) - split < 1.2
    aux_fr = mouth(auxx, auxz + ra, 0.3, auxFront)
    if aux_open:
        aux_tool = flared_opening(auxx, split - ra - 1.0, auxz + ra, ra, ra, auxFront, auxFace + 0.02, aux_fr)
    else:
        aux_tool = ycyl(auxx, auxz, ra, auxFront - 1, auxFace + 0.02)
    if usb_fr < P["openFillet"] - 0.02:
        warnings.append(f"USB-C 개구 둥근 테두리 {P['openFillet']:.2f}→{usb_fr:.2f} mm (위 지붕이 얇음)")
    key_top = surface_over(swx, swy)
    cuts_top, cuts_bot = [usb_tool, aux_tool], []
    usb_low = split - (usbz - rh)          # overmold height below the split
    if usb_low > 0.05 and P["usbRelief"]:
        # optional: the same stadium through the bottom shell's front wall,
        # so even a full-size overmold reaches the connector face
        cuts_bot.append(common(usb_tool, box(-1e3, -1e3, -1e3, 1e3, by0 - cf + 0.02, 1e3)))
    if cap:
        cuts_top.append(zcyl(swx, swy, (keyD + key_gap) / 2, cbTop - 0.05, key_top + 1))
    flex_info = None
    if flex:
        # cantilever key: a U slot through the shell leaves a tongue fixed at
        # one end; it is thinned from inside to `flexT` and a nub under its
        # tip rests 0.2 mm above the switch
        ux_, uy_ = {"+x": (1, 0), "-x": (-1, 0), "+y": (0, 1), "-y": (0, -1)}[P["flexDir"]]
        fl, fw, fs, ftip = P["flexL"], P["flexW"] / 2, P["flexSlot"], P["flexTip"]
        rc_ = min(1.5, fw - 0.1)
        def along_rect(a0, a1, half, r):
            ca, ha = (a0 + a1) / 2, (a1 - a0) / 2
            return rrect_face(swx + ux_ * ca, swy + uy_ * ca, ha if ux_ else half, half if ux_ else ha, r)
        def along_pt(a, b):
            return (swx + ux_ * a - uy_ * b, swy + uy_ * a + ux_ * b)
        root = fl - ftip
        keep = along_rect(-ftip - fs - 1, root, fw + fs + 1, 0.01)      # stop the slot at the root
        ring_ = cut(along_rect(-ftip - fs, root + 6, fw + fs, rc_ + fs),
                    [along_rect(-ftip, root + 6, fw, rc_)])
        ring_ = items(common(ring_, keep), TopAbs_FACE)
        ends = [circle_face(*along_pt(root, sgn * (fw + fs / 2)), fs * 0.75) for sgn in (-1, 1)]
        slot_face = union2d(ring_ + ends)
        zs_ = [surface_over(*along_pt(-ftip + (root + ftip) * i / 10, fw * (j - 2) / 2))
               for i in range(11) for j in range(5)]
        z_th = min(zs_) - P["flexT"]
        for f_ in slot_face:
            cuts_top.append(extrude(f_, T + 0.1, max(zs_) + 2))
        if z_th > T + c + 0.05:
            cuts_top.append(extrude(along_rect(-ftip, root, fw, rc_), T + c - 0.01, z_th))
        nub = zcyl(swx, swy, 1.1, swTop + 0.2, surface_over(swx, swy) - 0.4)
        delta = 0.2 + 0.25                       # nub gap + switch travel
        strain = 3 * max(P["flexT"], min(zs_) - max(z_th, T + c)) * delta / (2 * root ** 2)
        flex_info = dict(face=slot_face, nub=nub, strain=strain, zs=zs_)
    if P["ledMode"] == "hole":
        cuts_top.append(zcyl(ledx, ledy, 0.7, T, surface_over(ledx, ledy) + 1))
    # ring slot
    sw2, sl2 = P["slotW"] / 2, P["slotL"] / 2
    mcx, mcy = (px0 + px1) / 2, (py0 + py1) / 2
    if side == "top":
        scx, scy, along = (tx0 + tx1) / 2, ty1 - P["slotEdge"] - sw2, True
    elif side == "left":
        scx, scy, along = tx0 + P["slotEdge"] + sw2, mcy, False
    else:
        scx, scy, along = tx1 - P["slotEdge"] - sw2, mcy, False
    slot_hx, slot_hy = (sl2, sw2) if along else (sw2, sl2)
    if P["ring"]:
        slot = extrude(rrect_face(scx, scy, slot_hx, slot_hy, P["slotR"]), plateBot - 1, plateTop + 1)
        cuts_top.append(slot); cuts_bot.append(slot)
    # corner screws
    nut_flat = {2.0: 4.0, 2.5: 5.0, 3.0: 5.5}.get(sd, sd * 1.8) + 0.3
    nut_t = {2.0: 1.6, 2.5: 2.0, 3.0: 2.4}.get(sd, sd * 0.8) + 0.2
    nut_phys = nut_t - 0.2
    # recesses go half the plate thickness on each shell: the head stands
    # proud of the top and the nut may stand a little proud of the bottom
    nut_depth = min(nut_t, 0.5 * (split - plateBot))
    recess = P["headRecess"]
    cb_r = head_d / 2 + 0.25                      # counterbore radius
    cb_depth = min(head_h + 0.2, 0.5 * (plateTop - split)) if recess == "counterbore" else 0.0
    total = plateTop - plateBot
    lengths = (3, 4, 5, 6, 8, 10, 12, 14, 16, 20)
    if P["nut"]:
        # shortest standard screw whose tip runs at least 3/4 of the way
        # through the nut (the nut sits against its pocket's ceiling)
        need = total - cb_depth - nut_depth + 0.75 * nut_phys
        std = next((v for v in lengths if v >= need - 0.1), lengths[-1])   # 0.1 short is fine
    else:
        std = next((v for v in lengths if v >= total - cb_depth + nut_t + 0.5), lengths[-1])
    ck_depth = (head_d - sd) / 2 + 0.1 if recess == "countersink" else 0.0   # 90 degree cone
    head_r = cb_r if recess != "none" else sd * 0.95
    def clear_of_islands(x, y):
        v = BRepBuilderAPI_MakeVertex(gp_Pnt(x, y, 0)).Vertex()
        return all(BRepExtrema_DistShapeShape(v, i["face"]).Value() >= head_r + 0.4 for i in islands)
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCone
    for x, y in screws:
        hole = zcyl(x, y, sd / 2 + 0.15, plateBot - 1, plateTop + 1)
        cuts_top.append(hole); cuts_bot.append(hole)
        if cb_depth > 0:
            cuts_top.append(zcyl(x, y, cb_r, plateTop - cb_depth, plateTop + 1))
        elif ck_depth > 0:
            r0 = sd / 2 + 0.15
            cone = BRepPrimAPI_MakeCone(gp_Ax2(gp_Pnt(x, y, plateTop - ck_depth), gp_Dir(0, 0, 1)),
                                        r0, r0 + ck_depth + 1.0, ck_depth + 1.0).Shape()
            cuts_top.append(cone)
        if P["nut"]:
            cuts_bot.append(extrude(hex_face(x, y, nut_flat), plateBot - 1, plateBot + nut_depth))
    if need_top:
        top = cut_robust(top, cuts_top, cuts_top, warn_top, "상판")
        if flex_info:
            top = fuse([top, flex_info["nub"]])
    if need_bot:
        bottom = cut_robust(bottom, cuts_bot, cuts_bot, warn_bot, "하판")

    # ---- soften every cut edge on the outside
    of = P["openFillet"]
    # opening rim fillets must stay clear of the plate-rim fillet above them:
    # use at most ~60 % of the strip of front face left between the two
    def rim_room(cx, half_w, top_of, front_y):
        # smallest gap between the opening's top outline and the rim above
        # it, point by point across the opening (on the front line)
        gaps = []
        for q in range(-8, 9):
            dx = half_w * q / 8.5
            zr = surface_over(cx + dx, front_y) if blob else plateTop
            gaps.append(zr - top_of(dx))
        return max(min(gaps) - P["plateEdge"] - 0.2, 0.0)
    aux_top = lambda dx: auxz + math.sqrt(max(ra * ra - dx * dx, 0))
    r_aux = 0.0 if aux_open else min(of, lip * 0.8, rim_room(auxx, ra, aux_top, auxFront))
    tg = [("AUX 개구", r_aux,
           both(lambda x0, y0, z0, x1, y1, z1, e: abs(y0 - auxFront) < 2e-3 and abs(y1 - auxFront) < 2e-3,
                lambda x0, y0, z0, x1, y1, z1, e: math.hypot((x0 + x1) / 2 - auxx, (z0 + z1) / 2 - auxz) < ra + 0.05))]
    bg = []
    if usb_low > 0.05 and P["usbRelief"]:
        bg.append(("USB 개구", min(of, 0.3),
                   both(lambda x0, y0, z0, x1, y1, z1, e: abs(y0 - usbFront) < 2e-3 and abs(y1 - usbFront) < 2e-3,
                        lambda x0, y0, z0, x1, y1, z1, e: abs((x0 + x1) / 2 - usbx) < rw + 0.05 and z1 < split + 0.01)))
    if flex_info:
        fb = [bbox(f_) for f_ in flex_info["face"]]
        fx0_, fy0_ = min(b[0] for b in fb), min(b[1] for b in fb)
        fx1_, fy1_ = max(b[3] for b in fb), max(b[4] for b in fb)
        def on_flex_top(x0, y0, z0, x1, y1, z1, e):
            mx, my, mz = (x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2
            return (fx0_ - 0.05 < mx < fx1_ + 0.05 and fy0_ - 0.05 < my < fy1_ + 0.05
                    and abs(mz - surface_over(mx, my)) < 0.35)
        tg.append(("버튼 홈", min(0.3, P["flexSlot"] * 0.4), on_flex_top))
    if cap:
        kr = (keyD + key_gap) / 2
        tg.append(("버튼 구멍", min(of, 0.3), both(near_top(cbTop + 0.3), within(swx - kr, swy - kr, swx + kr, swy + kr))))
    if P["ledMode"] == "hole":
        tg.append(("LED 구멍", 0.3, both(near_top(surface_over(ledx, ledy) - 0.6), within(ledx - 0.7, ledy - 0.7, ledx + 0.7, ledy + 0.7))))
    if P["ring"]:
        sbox = within(scx - slot_hx, scy - slot_hy, scx + slot_hx, scy + slot_hy)
        tg.append(("고리 슬롯", P["slotFillet"], both(at_z(plateTop), sbox)))
        bg.append(("고리 슬롯", P["slotFillet"], both(at_z(plateBot), sbox)))
    for i, (x, y) in enumerate(screws):
        # soft rims: counterbore / countersink / plain hole on top, nut pocket
        # or plain hole underneath
        rr = (cb_r if cb_depth > 0 else sd / 2 + 0.15 + ck_depth) + 0.2
        r_top = 0.6 if cb_depth > 0 else (0.3 if ck_depth > 0 else 0.4)
        rim_top = lambda x0, y0, z0, x1, y1, z1, e: z0 > plateTop - 0.05 and z1 - z0 < 0.5
        tg.append((f"나사{i + 1}", r_top, both(rim_top, within(x - rr, y - rr, x + rr, y + rr))))
        if cb_depth > 0:
            # the step at the bottom of the counterbore, lightly
            hr_ = sd / 2 + 0.15 + 0.2
            tg.append((f"나사{i + 1} 자리", 0.2, both(at_z(plateTop - cb_depth),
                                                    within(x - cb_r - 0.1, y - cb_r - 0.1, x + cb_r + 0.1, y + cb_r + 0.1))))
        if P["nut"]:
            nr_ = nut_flat / math.sqrt(3) + 0.2
            bg.append((f"너트{i + 1}", 0.4, both(at_z(plateBot), within(x - nr_, y - nr_, x + nr_, y + nr_))))
        else:
            hb = within(x - sd / 2 - 0.2, y - sd / 2 - 0.2, x + sd / 2 + 0.2, y + sd / 2 + 0.2)
            bg.append((f"나사{i + 1}", 0.4, both(at_z(plateBot), hb)))
    if dowel_top is not None:
        bg.append(("H1 다웰 구멍", 0.2, both(at_z(split), within(h1["x"] - 1.2, h1["y"] - 1.2, h1["x"] + 1.2, h1["y"] + 1.2))))
    if P["h1"] == "pin" and h1:
        # rounded tip on the H1 pin so it finds the board hole and the socket
        bg.append(("H1 핀 끝", 0.3, both(at_z(T + 0.4), within(h1["x"] - 1.1, h1["y"] - 1.1, h1["x"] + 1.1, h1["y"] + 1.1))))
    if need_top:
        top = fillet(top, tg, warn_top, "상판")
        if not BRepCheck_Analyzer(top).IsValid():
            warn_top.append("top 솔리드 검사 실패")
        # cover check: probe 0.35 mm above every raised part's pocket; any
        # spot that is not solid means the shell is open over that part
        from OCP.BRepClass3d import BRepClass3d_SolidClassifier
        clf = BRepClass3d_SolidClassifier(top)
        for m in members:
            if m["ref"] == "SW1" and (cap or flex):
                continue
            if m["ref"] == "D4" and P["ledMode"] != "none":
                continue                      # the LED window / hole is thin by design                      # the key cap sits in an open seat
            b_ = parts[m["ref"]]
            zt_ = max(b_[5] + c, m.get("ceil", 0.0)) + 0.35   # just above the pocket ceiling
            y_lo = (usbFace + 0.1 if m["ref"] == "J1" else max(b_[1] - c, m["clip"] + lip + 0.05)) \
                if m["ref"] in ("J1", "J2") else b_[1] - c
            bad_ = 0
            for i_ in range(3):              # corners, edge midpoints, centre
                for j_ in range(3):
                    px_ = b_[0] - c + (b_[3] - b_[0] + 2 * c) * i_ / 2
                    py_ = y_lo + (b_[4] + c - y_lo) * j_ / 2
                    if cap and math.hypot(px_ - swx, py_ - swy) < cbD / 2 + 0.2 and zt_ < cbTop + 0.2:
                        continue              # inside the key cap's seat, open by design
                    if flex_info and any(inside(f_, px_, py_, 1e-3) != TopAbs_OUT for f_ in flex_info["face"]):
                        continue              # in the key's U slot, open by design
                    zq_ = inner_hf["at"](px_, py_) + 0.3 if inner_hf is not None else zt_   # just above the skin's inside
                    clf.Perform(gp_Pnt(px_, py_, zq_), 1e-6)
                    if clf.State() != TopAbs_IN and inside(plate_face, px_, py_, 1e-3) == TopAbs_IN:
                        bad_ += 1
            if bad_:
                warn_top.append(f"{m['ref']} 위 살이 뚫림 ({bad_}곳) — 살 두께나 녹임 반경을 늘리세요")
        cache_put(k_top, (top, warn_base + warn_top))
    else:
        top, wt_ = _CACHE[k_top]
        warn_top, warn_base = list(wt_), []
    if need_bot:
        bottom = fillet(bottom, bg, warn_bot, "하판")
        if not BRepCheck_Analyzer(bottom).IsValid():
            warn_bot.append("bottom 솔리드 검사 실패")
        cache_put(k_bot, (bottom, warn_bot))
    else:
        bottom, wb_ = _CACHE[k_bot]
        warn_bot = list(wb_)

    # ---- separate key cap: flange keeps it captive, stem rises above the surface
    shapes = {"top": top, "bottom": bottom}
    if cap:
        if k_btn not in _CACHE:
            wk = []
            cap_s = fuse([zcyl(swx, swy, flangeD / 2, swTop + 0.1, swTop + 0.9),
                          zcyl(swx, swy, keyD / 2, swTop + 0.85, key_top + P["keyRise"])])
            cap_s = fillet(cap_s, [("윗모서리", min(0.8, keyD / 2 - 0.2, P["keyRise"] + 0.5),
                                    at_z(key_top + P["keyRise"])),
                                   ("플랜지", 0.2, at_z(swTop + 0.1))], wk, "버튼")
            cache_put(k_btn, (cap_s, wk))
        cap_s, wk = _CACHE[k_btn]
        warnings.extend(wk)
        if inplace:
            # two ties (0.6 wide, two 0.2 mm layers) from the stem to the hole
            # wall, just under the surface: the cap prints in its seat as part
            # of the top shell and breaks free on the first firm press
            kt = key_top - 0.75
            rk, rh_ = keyD / 2, (keyD + key_gap) / 2
            ties = [box(swx + sg * (rk - 0.15) - (0 if sg > 0 else rh_ - rk + 0.45), swy - 0.3, kt,
                        swx + sg * (rk - 0.15) + (rh_ - rk + 0.45 if sg > 0 else 0), swy + 0.3, kt + 0.4)
                    for sg in (-1, 1)]
            k_one = k_top + "|" + k_btn
            if k_one not in _CACHE:
                try:
                    cache_put(k_one, (fuse([top, cap_s] + ties), []))
                except RuntimeError:
                    cache_put(k_one, (None, []))
            if _CACHE[k_one][0] is not None:
                shapes["top"], k_top = _CACHE[k_one][0], k_one
            else:
                warnings.append("버튼을 상판에 붙이지 못해 따로 내보냄 (값을 조금 바꿔 보세요)")
                shapes["button"] = cap_s
        else:
            shapes["button"] = cap_s

    # ---- checks
    for i, (x, y) in enumerate(screws):
        if not clear_of_islands(x, y):
            warnings.append(f"나사{i + 1} 머리가 패드와 겹침")
    warnings[:0] = warn_base + warn_top + warn_bot
    if P["nut"] and std > total - cb_depth + 0.05:
        warnings.append(f"M{sd:g} × {std} 끝이 하판 밑으로 {std - (total - cb_depth):.1f} mm 나옴")
    seat_z = plateTop - cb_depth if recess == "counterbore" else plateTop
    hardware = dict(d=sd, head_d=head_d, head_h=head_h, length=std, flat=nut_flat - 0.3, nut_t=nut_phys,
                    screws=[[x, y, seat_z] for x, y in screws],
                    nuts=[[x, y, plateBot + nut_depth] for x, y in screws] if P["nut"] else [])
    keys = {"top": k_top, "bottom": k_bot, "button": k_btn}
    dowel_len = (dowel_top - dowel_bot - 0.3) if dowel_top is not None else None
    if flex_info and flex_info["strain"] > 0.02:
        warnings.append(f"버튼 혀 휨 변형률 {flex_info['strain'] * 100:.1f} % — 길이를 늘리거나 두께를 줄이세요 (PLA 2 % 이하)")
    proud = head_h - cb_depth if recess == "counterbore" else 0.0
    tip_in = (total - cb_depth) - std
    nut_out = nut_phys - nut_depth
    scr = f"M{sd:g} × {std}" + (f" · 머리 {proud:.1f} mm 나옴" if proud > 0.05 else "") + \
        (f" · 너트 밑면에서 {nut_out:.1f} mm 나옴" if P["nut"] and nut_out > 0.05 else "") + \
        (f" · 끝이 밑면 {tip_in:.1f} mm 안쪽" if P["nut"] and tip_in > 0.05 else "")
    info = dict(warnings=warnings, screw=scr, islands=len(islands), hardware=hardware,
                flex=(f"혀 {P['flexL']:g} × {P['flexW']:g} mm, 두께 {P['flexT']:g}, 변형률 {flex_info['strain'] * 100:.1f} %"
                      if flex_info else None),
                front=f"앞 벽 {by0 - cf - usbFront:.1f} mm" + (
                    f" · USB-C 몰딩 아래 {usb_low:.1f} mm는 하판 앞 벽({usbFace - usbFront:.1f} mm)에 걸림"
                    if usb_low > 0.05 and not P["usbRelief"] else ""),
                dowel=(f"Ø1.75 필라멘트 {dowel_len:.1f} mm" if dowel_len else None),
                keys={n: keys[n] for n in shapes},
                rebuilt=[n for n, need in (("top", need_top), ("bottom", need_bot)) if need])
    return shapes, info


# ---------------------------------------------------------------- output
def tessellate(shape, quality=1.0):
    """Triangles with exact surface normals per face (smooth fillets, sharp creases)."""
    import numpy as np
    BRepMesh_IncrementalMesh(shape, 0.02 / quality, False, 0.2 / quality, True)
    pos, nrm, idx = [], [], []
    for face in items(shape, TopAbs_FACE):
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(face, loc)
        if tri is None:
            continue
        BRepLib_ToolTriangulatedShape.ComputeNormals_s(face, tri)
        tr = loc.Transformation()
        rev = face.Orientation() == TopAbs_REVERSED
        base = len(pos)
        fp, fn = [], []
        for i in range(1, tri.NbNodes() + 1):
            p = tri.Node(i).Transformed(tr)
            n = tri.Normal(i).Transformed(tr)
            fp.append((p.X(), p.Y(), p.Z()))
            fn.append((n.X(), n.Y(), n.Z()))
        ft = []
        for i in range(1, tri.NbTriangles() + 1):
            t_ = tri.Triangle(i)
            a, b, cc = t_.Value(1) - 1, t_.Value(2) - 1, t_.Value(3) - 1
            ft.append((a, cc, b) if rev else (a, b, cc))
        if ft:
            # make normals agree with the winding of this face
            a, b, cc = ft[0]
            u = np.subtract(fp[b], fp[a]); w = np.subtract(fp[cc], fp[a])
            if np.dot(np.cross(u, w), fn[a]) < 0:
                fn = [(-x, -y, -z) for x, y, z in fn]
        pos += fp; nrm += fn
        idx += [(a + base, b + base, cc + base) for a, b, cc in ft]
    return (np.asarray(pos, np.float32).reshape(-1, 3), np.asarray(nrm, np.float32).reshape(-1, 3),
            np.asarray(idx, np.uint32).reshape(-1, 3))


def write_step(shape, path):
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    w = STEPControl_Writer()
    if w.Transfer(shape, STEPControl_AsIs) != IFSelect_RetDone or w.Write(str(path)) != IFSelect_RetDone:
        raise RuntimeError(f"STEP export failed: {path}")


def write_stl(pos, idx, path):
    import numpy as np
    tri = pos[idx]
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)
    rec = np.zeros(len(idx), dtype=[("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])
    rec["n"], rec["v"] = n, tri
    with open(path, "wb") as f:
        f.write(b"LOVELACE AS-008 case".ljust(80, b" "))
        f.write(np.uint32(len(idx)).tobytes())
        f.write(rec.tobytes())

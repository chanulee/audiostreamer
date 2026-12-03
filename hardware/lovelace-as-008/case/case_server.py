"""Local server for case.html: serves this folder and builds the B-rep case.

  ../rendering/.venv/bin/python case_server.py [--port 8879]

POST /build  (JSON parameters) -> binary meshes for the viewer
POST /export                   -> writes STEP + STL of the last build to out/
POST /studio-assembly  (GLB)   -> saves out/assembly.glb for studio/studio.html

Builds run in a worker process (OpenCascade can crash outright on some
fillet inputs; the worker is restarted instead of losing the server). The
worker keeps a stage cache (case_cad) and a per-part mesh cache, so a slider
only recomputes and re-meshes the parts it changes.
"""

import argparse
import json
import multiprocessing as mp
import struct
import threading
import time
import traceback
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "out"
NAMES = {"top": "lovelace-as-008-case-top", "bottom": "lovelace-as-008-case-bottom",
         "button": "lovelace-as-008-case-button"}


# ---------------------------------------------------------------- worker side
def mesh_fast(shape, quality):
    """Tessellate in C++ (BRepMesh + StlAPI) and weld vertices with numpy."""
    import os
    import tempfile
    import numpy as np
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.StlAPI import StlAPI_Writer
    BRepMesh_IncrementalMesh(shape, 0.03 / quality, False, 0.25 / quality, True)
    fd, tmp = tempfile.mkstemp(suffix=".stl")
    os.close(fd)
    try:
        w = StlAPI_Writer()
        w.ASCIIMode = False
        w.Write(shape, tmp)
        raw = np.fromfile(tmp, dtype=np.uint8)
    finally:
        os.unlink(tmp)
    n = int(raw[80:84].view(np.uint32)[0])
    rec = raw[84:84 + n * 50].reshape(n, 50)
    tri = rec[:, 12:48].copy().view(np.float32).reshape(n, 3, 3)
    flat = tri.reshape(-1, 3)
    uniq, inv = np.unique(np.round(flat, 5), axis=0, return_inverse=True)
    idx = inv.reshape(-1, 3).astype(np.uint32)
    # drop degenerate triangles (welded corners)
    ok = (idx[:, 0] != idx[:, 1]) & (idx[:, 1] != idx[:, 2]) & (idx[:, 0] != idx[:, 2])
    idx = idx[ok]
    pos = uniq.astype(np.float32)
    a, b, c = pos[idx[:, 0]], pos[idx[:, 1]], pos[idx[:, 2]]
    vol = float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum() / 6.0)
    return pos, idx, abs(vol)


def mesh_smooth(shape, lin=0.015, ang=0.08):
    """Render-quality mesh: fine tessellation and per-vertex normals taken
    from the exact surface (not guessed from triangles), face by face, so
    curved B-spline areas shade smoothly instead of showing facet bands."""
    import numpy as np
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.BRep import BRep_Tool
    from OCP.BRepLib import BRepLib_ToolTriangulatedShape
    from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.TopLoc import TopLoc_Location
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
    shape = BRepBuilderAPI_Copy(shape).Shape()     # keep the viewer's own (coarser) mesh on the original
    BRepMesh_IncrementalMesh(shape, lin, False, ang, True)
    P, N, I = [], [], []
    base = 0
    ex = TopExp_Explorer(shape, TopAbs_FACE)
    while ex.More():
        f = TopoDS.Face_s(ex.Current())
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(f, loc)
        ex.Next()
        if tri is None:
            continue
        if not tri.HasNormals():
            BRepLib_ToolTriangulatedShape.ComputeNormals_s(f, tri)
        tr = loc.Transformation()
        rev = f.Orientation() == TopAbs_REVERSED
        n = tri.NbNodes()
        pts = np.empty((n, 3), np.float32)
        nrm = np.empty((n, 3), np.float32)
        for i in range(1, n + 1):
            p = tri.Node(i).Transformed(tr)
            d = tri.Normal(i)
            v = d.XYZ()
            tr.Transforms(v)            # rotation part only for a direction
            pts[i - 1] = (p.X(), p.Y(), p.Z())
            nrm[i - 1] = (v.X(), v.Y(), v.Z())
        if rev:
            nrm = -nrm
        L = np.linalg.norm(nrm, axis=1, keepdims=True)
        nrm /= np.maximum(L, 1e-9)
        t = np.empty((tri.NbTriangles(), 3), np.uint32)
        for k in range(1, tri.NbTriangles() + 1):
            a_, b_, c_ = tri.Triangle(k).Get()
            t[k - 1] = (a_ - 1, c_ - 1, b_ - 1) if rev else (a_ - 1, b_ - 1, c_ - 1)
        P.append(pts); N.append(nrm); I.append(t + base)
        base += n
    return np.vstack(P), np.vstack(N), np.vstack(I)


def write_stl(pos, idx, path):
    import numpy as np
    tri = pos[idx]
    nrm = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    nrm /= np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-12)
    rec = np.zeros(len(idx), dtype=[("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])
    rec["n"], rec["v"] = nrm, tri
    with open(path, "wb") as f:
        f.write(b"LOVELACE AS-008 case".ljust(80, b" "))
        f.write(np.uint32(len(idx)).tobytes())
        f.write(rec.tobytes())


def worker_loop(conn, data):
    import case_cad
    meshes = {}      # (stage key, quality) -> (pos, idx, volume)
    last = {}
    while True:
        msg = conn.recv()
        try:
            if msg[0] == "build":
                params = msg[1]
                t0 = time.time()
                shapes, info = case_cad.build(params, data)
                t1 = time.time()
                q = float(params.get("quality", 1.0))
                parts, vols, remeshed = [], {}, []
                for name, shape in shapes.items():
                    mk = (info["keys"][name], q)
                    if mk not in meshes:
                        meshes[mk] = mesh_fast(shape, q)
                        remeshed.append(name)
                        while len(meshes) > 24:
                            meshes.pop(next(iter(meshes)))
                    pos, idx, vol = meshes[mk]
                    parts.append((name, pos, idx))
                    vols[name] = vol
                last = {"shapes": shapes, "meshes": {n: (p, i) for n, p, i in parts}}
                info.update(volumes=vols, remeshed=remeshed, ms=round((time.time() - t0) * 1000),
                            ms_cad=round((t1 - t0) * 1000),
                            parts=[{"name": n, "nv": len(p), "nt": len(i)} for n, p, i in parts])
                head = json.dumps(info, ensure_ascii=False).encode()
                head += b" " * (-len(head) % 4)
                body = [struct.pack("<I", len(head)), head]
                for _, p, i in parts:
                    body += [p.tobytes(), i.tobytes()]
                conn.send(("ok", b"".join(body)))
            elif msg[0] == "smooth":
                # render-quality meshes of the last build for the GLB export
                parts = []
                for name, shape in last.get("shapes", {}).items():
                    pos, nrm, idx = mesh_smooth(shape)
                    parts.append((name, pos, nrm, idx))
                head = json.dumps({"parts": [{"name": n, "nv": len(p), "nt": len(i)} for n, p, _, i in parts]}).encode()
                head += b" " * (-len(head) % 4)
                body = [struct.pack("<I", len(head)), head]
                for _, p, nr, i in parts:
                    body += [p.astype("<f4").tobytes(), nr.astype("<f4").tobytes(), i.astype("<u4").tobytes()]
                conn.send(("ok", b"".join(body)))
            elif msg[0] == "export":
                OUT.mkdir(exist_ok=True)
                files = {}
                for name, shape in last.get("shapes", {}).items():
                    step = OUT / f"{NAMES[name]}.step"
                    stl = OUT / f"{NAMES[name]}.stl"
                    case_cad.write_step(shape, step)
                    write_stl(*last["meshes"][name], stl)
                    files[name] = {"step": f"out/{step.name}", "stl": f"out/{stl.name}"}
                conn.send(("ok", json.dumps(files).encode()))
        except Exception as e:
            traceback.print_exc()
            conn.send(("error", str(e)))


# ---------------------------------------------------------------- server side
class Worker:
    def __init__(self, data):
        self.data = data
        self.proc = None
        self.lock = threading.Lock()

    def start(self):
        parent, child = mp.Pipe()
        self.conn = parent
        self.proc = mp.Process(target=worker_loop, args=(child, self.data), daemon=True)
        self.proc.start()

    def call(self, msg):
        with self.lock:
            if self.proc is None or not self.proc.is_alive():
                self.start()
            self.conn.send(msg)
            try:
                kind, payload = self.conn.recv()
            except EOFError:
                self.proc = None
                raise RuntimeError("OpenCascade가 이 조합에서 멈췄습니다 (값을 조금 바꿔 보세요)")
            if kind == "error":
                raise RuntimeError(payload)
            return payload


WORKER = None


class Handler(SimpleHTTPRequestHandler):
    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b"{}"
            if self.path == "/build":
                blob = WORKER.call(("build", json.loads(body)))
                ctype = "application/octet-stream"
            elif self.path == "/export":
                blob = WORKER.call(("export",))
                ctype = "application/json"
            elif self.path == "/smooth":
                blob = WORKER.call(("smooth",))
                ctype = "application/octet-stream"
            elif self.path == "/studio-assembly":
                # assembled GLB from the viewer, picked up by studio/studio.html
                if body[:4] != b"glTF":
                    raise ValueError("not a GLB")
                OUT.mkdir(exist_ok=True)
                (OUT / "assembly.glb").write_bytes(body)
                blob = json.dumps({"path": "out/assembly.glb", "bytes": len(body)}).encode()
                ctype = "application/json"
            else:
                self.send_error(404)
                return
            self.send_response(200)
        except Exception as e:
            traceback.print_exc()
            blob = json.dumps({"error": str(e)}).encode()
            ctype = "application/json"
            self.send_response(500)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(blob)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(blob)

    def end_headers(self):
        if self.command == "GET":
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, fmt, *args):
        pass


def main():
    global WORKER
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8879)
    a = ap.parse_args()
    WORKER = Worker(json.loads((HERE / "pcba.json").read_text()))
    WORKER.call(("build", {}))   # warm up: imports, default model, caches
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), partial(Handler, directory=str(HERE)))
    print(f"case designer: http://localhost:{a.port}/case.html", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()

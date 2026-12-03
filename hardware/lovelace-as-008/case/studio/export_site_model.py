"""Slim copy of the case designer's assembly GLB for the website's Render tool.

The designer exports unwelded triangles (three vertices each) and a coarse PCB that the
studio replaces with pcba.glb anyway. This keeps the case, key, screw and nut meshes,
drops pcb_board / pcb_parts, and welds identical position + normal pairs into indexed
geometry (creased edges keep their split normals). Node names and the root transform are
kept, so the studio reads it exactly like the designer's file.

    python3 export_site_model.py [in.glb] [out.glb]
    (defaults: ../out/assembly.glb -> assembly.glb)
"""
import json
import struct
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
DROP = {"pcb_board", "pcb_parts"}


def read_glb(path):
    b = Path(path).read_bytes()
    jlen = struct.unpack("<I", b[12:16])[0]
    j = json.loads(b[20:20 + jlen])
    off = 20 + jlen
    blen = struct.unpack("<I", b[off:off + 4])[0]
    return j, b[off + 8:off + 8 + blen]


def accessor(j, binb, i):
    a = j["accessors"][i]
    v = j["bufferViews"][a["bufferView"]]
    assert a["componentType"] == 5126 and a["type"] == "VEC3"
    start = v.get("byteOffset", 0) + a.get("byteOffset", 0)
    return np.frombuffer(binb, np.float32, a["count"] * 3, start).reshape(-1, 3)


def weld(pos, nrm):
    key = np.round(np.hstack([pos, nrm]) * np.array([1e4] * 3 + [1e3] * 3)).astype(np.int64)
    _, first, inverse = np.unique(key, axis=0, return_index=True, return_inverse=True)
    return pos[first], nrm[first], inverse.astype(np.uint32).ravel()


def main():
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE.parent / "out" / "assembly.glb"
    dst = Path(sys.argv[2]) if len(sys.argv) > 2 else HERE / "assembly.glb"
    j, binb = read_glb(src)
    out = {"asset": {"version": "2.0", "generator": "LOVELACE AS-008 case designer (site copy)"},
           "scene": 0, "scenes": [{"nodes": []}], "nodes": [], "meshes": [], "materials": [],
           "accessors": [], "bufferViews": [], "buffers": []}
    chunks, size = [], 0

    def add_view(arr, target):
        nonlocal size
        data = arr.tobytes()
        out["bufferViews"].append({"buffer": 0, "byteOffset": size, "byteLength": len(data), "target": target})
        chunks.append(data)
        size += len(data)
        pad = (-size) % 4
        if pad:
            chunks.append(b"\0" * pad)
            size += pad
        return len(out["bufferViews"]) - 1

    node_map = {}
    for ni, node in enumerate(j["nodes"]):
        if node.get("name") in DROP:
            continue
        nn = {k: v for k, v in node.items() if k not in ("mesh", "children")}
        if "mesh" in node:
            prim = j["meshes"][node["mesh"]]["primitives"][0]
            pos = accessor(j, binb, prim["attributes"]["POSITION"])
            nrm = accessor(j, binb, prim["attributes"]["NORMAL"])
            p, n, idx = weld(pos, nrm)
            pv = add_view(p.astype(np.float32), 34962)
            nv = add_view(n.astype(np.float32), 34962)
            iv = add_view(idx, 34963)
            base = len(out["accessors"])
            out["accessors"] += [
                {"bufferView": pv, "componentType": 5126, "count": len(p), "type": "VEC3",
                 "min": p.min(0).tolist(), "max": p.max(0).tolist()},
                {"bufferView": nv, "componentType": 5126, "count": len(n), "type": "VEC3"},
                {"bufferView": iv, "componentType": 5125, "count": len(idx), "type": "SCALAR"}]
            mat = prim.get("material")
            prim_out = {"attributes": {"POSITION": base, "NORMAL": base + 1}, "indices": base + 2}
            if mat is not None:
                out["materials"].append(j["materials"][mat])
                prim_out["material"] = len(out["materials"]) - 1
            out["meshes"].append({"name": j["meshes"][node["mesh"]].get("name", node.get("name")), "primitives": [prim_out]})
            nn["mesh"] = len(out["meshes"]) - 1
            print(f"{node.get('name')}: {len(pos)} -> {len(p)} vertices")
        node_map[ni] = len(out["nodes"])
        out["nodes"].append(nn)
    for ni, node in enumerate(j["nodes"]):
        if ni in node_map and "children" in node:
            out["nodes"][node_map[ni]]["children"] = [node_map[c] for c in node["children"] if c in node_map]
    out["scenes"][0]["nodes"] = [node_map[n] for n in j["scenes"][j.get("scene", 0)]["nodes"]]
    out["buffers"].append({"byteLength": size})

    js = json.dumps(out, separators=(",", ":")).encode()
    js += b" " * ((-len(js)) % 4)
    body = b"".join(chunks)
    total = 12 + 8 + len(js) + 8 + len(body)
    with open(dst, "wb") as f:
        f.write(struct.pack("<III", 0x46546C67, 2, total))
        f.write(struct.pack("<II", len(js), 0x4E4F534A) + js)
        f.write(struct.pack("<II", len(body), 0x004E4942) + body)
    print(f"{dst}: {total / 1e6:.2f} MB (from {src.stat().st_size / 1e6:.2f} MB)")


if __name__ == "__main__":
    main()

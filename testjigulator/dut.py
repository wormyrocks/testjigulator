"""Read the DUT: test-point candidates, outline and pads from pcbnew; part heights from a STEP export.

All coordinates are millimetres in KiCad's board frame (Y down), viewed from the front.
`load()` is the entry point. It runs the pcbnew part in a subprocess (pcbnew pulls in wx,
which must not share a process with Qt) and caches the result under ~/.cache/testjigulator.
"""
import glob
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

CACHE = os.path.join(os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")), "testjigulator")
CACHE_VERSION = 2  # bump when the cached structure changes
TP_REF = re.compile(r"^TP\d+$")


def read_board(pcb_path):
    """Everything pcbnew knows that the jig needs. Call only in a process without Qt."""
    import pcbnew

    mm = pcbnew.ToMM
    b = pcbnew.LoadBoard(pcb_path)
    poly = pcbnew.SHAPE_POLY_SET()
    b.GetBoardPolygonOutlines(poly, True)
    outlines = []
    for i in range(poly.OutlineCount()):
        o = poly.Outline(i)
        outlines.append([[mm(o.CPoint(k).x), mm(o.CPoint(k).y)] for k in range(o.PointCount())])
    bb = b.GetBoardEdgesBoundingBox()

    kinds = {pcbnew.PAD_ATTRIB_SMD: "smd", pcbnew.PAD_ATTRIB_PTH: "pth", pcbnew.PAD_ATTRIB_NPTH: "npth"}
    pads, candidates, holes, footprints = [], [], [], []
    for fp in b.GetFootprints():
        ref = fp.GetReference()
        first_pad = len(pads)
        for p in fp.Pads():
            kind = kinds.get(p.GetAttribute(), "smd")
            sides = [s for s, layer in (("F", pcbnew.F_Cu), ("B", pcbnew.B_Cu)) if p.IsOnLayer(layer)]
            box = p.GetBoundingBox()
            pos = p.GetPosition()
            drill = mm(p.GetDrillSize().x) if kind != "smd" else 0.0
            rec = dict(x=mm(pos.x), y=mm(pos.y), w=mm(box.GetWidth()), h=mm(box.GetHeight()),
                       round=p.GetShape() == pcbnew.PAD_SHAPE_CIRCLE, kind=kind, sides=sides, drill=drill)
            pads.append(rec)
            if kind == "npth" or drill >= 2.0:
                holes.append(dict(ref=ref, x=rec["x"], y=rec["y"], drill=drill, plated=kind == "pth"))
            if TP_REF.match(ref):
                candidates.append(dict(
                    # A footprint keeps its UUID through re-annotation and moves, so decisions follow it.
                    id=fp.m_Uuid.AsString() + ("" if fp.GetPadCount() == 1 else ":" + p.GetNumber()),
                    ref=ref, net=p.GetNetname(), footprint=fp.GetFPIDAsString(), value=fp.GetValue(),
                    x=rec["x"], y=rec["y"], pad_d=min(rec["w"], rec["h"]), kind=kind, sides=sides, drill=drill))
        own = pads[first_pad:]
        at = fp.GetPosition()
        footprints.append(dict(ref=ref, box=[
            min([mm(at.x)] + [p["x"] - p["w"] / 2 for p in own]), min([mm(at.y)] + [p["y"] - p["h"] / 2 for p in own]),
            max([mm(at.x)] + [p["x"] + p["w"] / 2 for p in own]), max([mm(at.y)] + [p["y"] + p["h"] / 2 for p in own])]))
    candidates.sort(key=lambda c: (int(c["ref"][2:]), c["id"]))
    return dict(
        pcb=os.path.abspath(pcb_path),
        thickness=mm(b.GetDesignSettings().GetBoardThickness()),
        bbox=[mm(bb.GetLeft()), mm(bb.GetTop()), mm(bb.GetRight()), mm(bb.GetBottom())],
        outlines=outlines, pads=pads, holes=holes, footprints=footprints, candidates=candidates)


MAC_KICAD = "/Applications/KiCad/KiCad.app/Contents"
MAC_FREECAD = "/Applications/FreeCAD.app/Contents"


def find_freecadcmd():
    """Command prefix that runs FreeCAD headless, or None. Override with TESTJIG_FREECAD."""
    env = os.environ.get("TESTJIG_FREECAD")
    if env:
        return shlex.split(env)
    for name in ("freecadcmd", "FreeCADCmd"):
        if shutil.which(name):
            return [name]
    for path in (MAC_FREECAD + "/Resources/bin/freecadcmd", MAC_FREECAD + "/MacOS/FreeCADCmd"):
        if os.path.exists(path):
            return [path]
    images = sorted(glob.glob(os.path.expanduser("~/AppImages/FreeCAD*.AppImage")))
    return [images[-1], "freecadcmd"] if images else None


def find_kicad_cli():
    """kicad-cli executable. Override with TESTJIG_KICAD_CLI."""
    for path in (os.environ.get("TESTJIG_KICAD_CLI"), shutil.which("kicad-cli"), MAC_KICAD + "/MacOS/kicad-cli"):
        if path and os.path.exists(path):
            return path
    raise RuntimeError("kicad-cli not found. Put it on PATH or set TESTJIG_KICAD_CLI.")


def find_kicad_python():
    """A Python that can `import pcbnew`. Override with TESTJIG_KICAD_PYTHON.

    On Linux that is normally the system python3; on macOS only the interpreter bundled inside
    KiCad.app can, which is why everything that touches pcbnew runs as a subprocess.
    """
    env = os.environ.get("TESTJIG_KICAD_PYTHON")
    if env:
        return env
    candidates = [sys.executable, shutil.which("python3"), "/usr/bin/python3",
                  MAC_KICAD + "/Frameworks/Python.framework/Versions/Current/bin/python3"]
    for py in dict.fromkeys(c for c in candidates if c and os.path.exists(c)):
        if subprocess.run([py, "-c", "import pcbnew"], capture_output=True).returncode == 0:
            return py
    raise RuntimeError("No Python with KiCad's pcbnew module found. Set TESTJIG_KICAD_PYTHON to KiCad's interpreter.")


# Per solid: bounding box, plus the convex hull of its plan-view silhouette (curved edges sampled).
_BBOX_SCRIPT = """
import json, os, Part

def hull(pts):
    pts = sorted(set(pts))
    if len(pts) < 3:
        return pts
    def half(seq):
        h = []
        for p in seq:
            while len(h) >= 2 and (h[-1][0]-h[-2][0])*(p[1]-h[-2][1]) - (h[-1][1]-h[-2][1])*(p[0]-h[-2][0]) <= 0:
                h.pop()
            h.append(p)
        return h[:-1]
    return half(pts) + half(reversed(pts))

out = []
for s in Part.read(os.environ["TJ_STEP"]).Solids:
    b = s.BoundBox
    pts = [(round(v.X, 3), round(v.Y, 3)) for v in s.Vertexes]
    for e in s.Edges:
        try:   # some STEP edges have no usable curve; their end points are already in pts
            if e.Curve.TypeId != "Part::GeomLine":
                pts += [(round(p.x, 3), round(p.y, 3)) for p in e.discretize(16)]
        except Exception:
            pass
    out.append([[b.XMin, b.YMin, b.ZMin, b.XMax, b.YMax, b.ZMax], hull(pts)])
json.dump(out, open(os.environ["TJ_OUT"], "w"))
"""


def export_step(pcb_path, step_path, origin_xy):
    """PCBA to STEP with `origin_xy` (KiCad mm) at the STEP origin; board back face at z=0, Y flipped."""
    # Clean env: inside FreeCAD's AppImage, LD_LIBRARY_PATH/PYTHONHOME break kicad-cli.
    env = {k: os.environ[k] for k in ("PATH", "HOME", "USER", "LANG") if k in os.environ}
    cmd = [find_kicad_cli(), "pcb", "export", "step", "--force", "--subst-models", "--no-dnp",
           "--user-origin", "%.6fx%.6fmm" % tuple(origin_xy), "-o", step_path, pcb_path]
    r = subprocess.run(cmd, env=env, capture_output=True, text=True)
    if r.returncode or not os.path.exists(step_path):
        raise RuntimeError("kicad-cli STEP export failed:\n" + r.stdout + r.stderr)


def read_parts(pcb_path, board):
    """Every component solid as {ref, box: [x0, y0, x1, y1], hull, front, back} in the board frame.

    front / back are how far the solid stands proud of that face (0 if it doesn't). The STEP
    doesn't name its solids, so `ref` is the footprint whose pads the solid overlaps most.
    """
    fc = find_freecadcmd()
    if not fc:
        raise RuntimeError("FreeCAD not found. Put freecadcmd on PATH or set TESTJIG_FREECAD.")
    # kicad-cli can't take a negative origin (it reads "-1x..." as a flag), so clamp at zero.
    x0, y0 = max(0.0, board["bbox"][0]), max(0.0, board["bbox"][1])
    with tempfile.TemporaryDirectory() as tmp:
        step, out, script = (os.path.join(tmp, n) for n in ("dut.step", "bbox.json", "bbox.py"))
        export_step(pcb_path, step, (x0, y0))
        open(script, "w").write(_BBOX_SCRIPT)
        env = dict(os.environ, TJ_STEP=step, TJ_OUT=out)
        r = subprocess.run(fc + ["-c", "exec(open(%r).read())" % script], env=env, capture_output=True, text=True)
        if not os.path.exists(out):
            raise RuntimeError("FreeCAD could not read the DUT STEP:\n" + r.stdout + r.stderr)
        boxes = json.load(open(out))
    thk = board["thickness"]
    board_area = (board["bbox"][2] - board["bbox"][0]) * (board["bbox"][3] - board["bbox"][1])
    parts = []
    for (bx0, by0, bz0, bx1, by1, bz1), hull in boxes:
        is_board = (bx1 - bx0) * (by1 - by0) > 0.9 * board_area and bz0 > -0.05 and bz1 < thk + 0.05
        front, back = max(0.0, bz1 - thk), max(0.0, -bz0)
        if is_board or (front < 0.05 and back < 0.05):
            continue
        box = [round(v, 3) for v in (x0 + bx0, y0 - by1, x0 + bx1, y0 - by0)]
        parts.append(dict(ref=_owner(box, board["footprints"]), box=box, front=round(front, 3), back=round(back, 3),
                          hull=[[round(x0 + hx, 3), round(y0 - hy, 3)] for hx, hy in hull]))
    return parts


def _owner(box, footprints):
    def score(fp):
        f = fp["box"]
        w = min(box[2], f[2]) - max(box[0], f[0])
        h = min(box[3], f[3]) - max(box[1], f[1])
        dist = abs((box[0] + box[2]) - (f[0] + f[2])) + abs((box[1] + box[3]) - (f[1] + f[3]))
        # Overlap measured against the footprint too, so a small part under a big one keeps its own name.
        area = max(w, 0) * max(h, 0)
        fp_area = max((f[2] - f[0]) * (f[3] - f[1]), 1e-6)
        box_area = max((box[2] - box[0]) * (box[3] - box[1]), 1e-6)
        return (min(w, h) >= 0, area / fp_area * area / box_area, -dist)
    return max(footprints, key=score)["ref"] if footprints else ""


def load(pcb_path, refresh=False, log=lambda msg: None):
    """Cached DUT description: read_board() plus `parts`. Re-reads when the board file changes."""
    pcb_path = os.path.abspath(pcb_path)
    st = os.stat(pcb_path)
    key = hashlib.sha1(("%d|%s|%d|%d" % (CACHE_VERSION, pcb_path, st.st_mtime_ns, st.st_size)).encode()).hexdigest()[:16]
    cached = os.path.join(CACHE, key + ".json")
    if not refresh and os.path.exists(cached):
        return json.load(open(cached))
    log("Reading board with pcbnew…")
    r = subprocess.run([find_kicad_python(), "-m", "testjigulator.dut", pcb_path], capture_output=True, text=True,
                       cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if r.returncode:
        raise RuntimeError("pcbnew could not read %s:\n%s" % (pcb_path, r.stderr[-2000:]))
    board = json.loads(r.stdout[r.stdout.index("{"):])
    log("Measuring part heights (kicad-cli STEP export + FreeCAD)…")
    board["parts"] = read_parts(pcb_path, board)
    os.makedirs(CACHE, exist_ok=True)
    json.dump(board, open(cached, "w"))
    return board


if __name__ == "__main__":
    print(json.dumps(read_board(sys.argv[1])))

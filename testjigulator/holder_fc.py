"""Build the printed parts (holder, optional lid) from a plan. Runs inside FreeCAD (freecadcmd).

Inputs come through the environment: TJ_PLAN (plan JSON), TJ_OUT (report JSON to write) and
optionally TJ_DUT_STEP + TJ_DUT_ORIGIN ("x,y", the KiCad point at the STEP origin) for the fit check.

FreeCAD frame: x = u, y = -v, z up from the jig PCB surface. Each part is one boolean:
a block, minus every cutter. Nothing references a generated face, so it rebuilds cleanly.
"""
import json
import math
import os

import FreeCAD as App
import Part
from FreeCAD import Vector as V

EPS = 0.01
plan = json.load(open(os.environ["TJ_PLAN"]))
pr, pin = plan["print"], plan["pin"]
seat, top = plan["seat_h"], plan["top_h"]
dut_top = seat + plan["dut_thickness"]   # the DUT's far face once seated


def box(b, z0, z1):
    return Part.makeBox(b[2] - b[0], b[3] - b[1], z1 - z0, V(b[0], -b[3], z0))


def cyl(u, v, r, z0, z1):
    return Part.makeCylinder(r, z1 - z0, V(u, -v, z0))


def prism(poly, z0, z1):
    pts = [V(u, -v, z0) for u, v in poly]
    return Part.Face(Part.makePolygon(pts + pts[:1])).extrude(V(0, 0, z1 - z0))


def outline(grow, z0, z1):
    """The DUT outline(s), offset by `grow` (negative shrinks), as solids from z0 to z1."""
    out = []
    for o in plan["outlines"]:
        pts = [V(u, -v, z0) for u, v in o]
        face = Part.Face(Part.makePolygon(pts + pts[:1]))
        if abs(grow) > 1e-6:
            try:
                face = face.makeOffset2D(grow)
            except Exception:
                b = face.BoundBox  # offset failed on an awkward outline; fall back to a scaled copy
                m = App.Matrix()
                m.scale(1 + 2 * grow / b.XLength, 1 + 2 * grow / b.YLength, 1)
                face = face.translated(V(-b.Center.x, -b.Center.y, 0)).transformGeometry(m).translated(V(b.Center.x, b.Center.y, 0))
        out.append(face.extrude(V(0, 0, z1 - z0)))
    return out


def slot(a, b, r, z0, z1):
    """Straight-sided channel joining two bores whose wall would be too thin to print."""
    dx, dy = b["u"] - a["u"], b["v"] - a["v"]
    n = math.hypot(dx, dy)
    ox, oy = -dy / n * r, dx / n * r
    return prism([[a["u"] + ox, a["v"] + oy], [b["u"] + ox, b["v"] + oy], [b["u"] - ox, b["v"] - oy], [a["u"] - ox, a["v"] - oy]], z0, z1)


def carve(body, cutters):
    """body minus cutters; returns (largest solid, number of loose pieces dropped)."""
    shape = body.cut(cutters[0].multiFuse(cutters[1:]) if len(cutters) > 1 else cutters[0]).removeSplitter()
    solids = sorted(shape.Solids, key=lambda s: -s.Volume)
    return solids[0], len([s for s in solids[1:] if s.Volume > 0.5])


# ---- holder --------------------------------------------------------------------------------
cutters = outline(pr["edge_clearance"], seat, top + EPS)   # the nest, from the seat up through the lip

# Pin bores, a relief for the solder fillet at the bottom, and slots where bores nearly touch.
# Pins the designer added on the jig board carry their own type and are bored right through.
bores = [dict(p, pin=pin, z=seat) for p in plan["pins"]] + [dict(p, z=top) for p in plan.get("extra_pins", [])]
for p in bores:
    p["r"] = p["pin"]["body_d"] / 2 + pr["bore_clearance"]
    cutters.append(cyl(p["u"], p["v"], p["r"], -EPS, p["z"] + EPS))
    cutters.append(cyl(p["u"], p["v"], p["pin"]["pad_d"] / 2 + 0.1, -EPS, 0.5))
merged_bores = 0
for i, a in enumerate(bores):
    for b in bores[i + 1:]:
        d = math.hypot(a["u"] - b["u"], a["v"] - b["v"])
        if 0 < d < a["r"] + b["r"] + pr["min_wall"]:
            cutters.append(slot(a, b, min(a["r"], b["r"]), -EPS, min(a["z"], b["z"]) + EPS))
            merged_bores += 1

# Part pockets, open at the top so parts that overhang the board edge pass through the lip.
for pk in plan["pockets"]:
    cutters.append(prism(pk["poly"], pk["floor"] - (EPS if pk["floor"] == 0 else 0), top + EPS))

# Openings the designer drew on the DUT (a cable's way out): right through, floor to top.
for poly in plan["cutouts"]:
    cutters.append(prism(poly, -EPS, top + EPS))

# SMTSO nuts: a bore that fits the nut body, then a screw clearance hole to the top.
nut_r = plan["smtso"]["body_d"] / 2 + pr["bore_clearance"]
for u, v in plan["nuts"]:
    cutters.append(cyl(u, v, nut_r, -EPS, plan["nut_h"] + 0.2))
    cutters.append(cyl(u, v, plan["smtso"]["screw_d"] / 2, 0, top + EPS))

# Finger notches through the lip at the middle of the two nest edges that face up/down the sheet.
hb, nb = plan["holder"], plan["nest"]
mid = (nb[0] + nb[2]) / 2
z_notch = max(seat - 3.0, 1.0)
for v0, v1 in ((hb[1] - EPS, nb[1] + 2.0), (nb[3] - 2.0, hb[3] + EPS)):
    cutters.append(box([mid - plan["notch_w"] / 2, v0, mid + plan["notch_w"] / 2, v1], z_notch, top + EPS))

body = box(hb, 0, top)
for u, v in plan["pegs"]:
    body = body.fuse(cyl(u, v, plan["peg"]["d"] / 2, -plan["peg"]["h"], EPS))
holder, loose = carve(body, cutters)
bodies = {"holder": holder}

report = dict(valid=holder.isValid(), volume_mm3=round(holder.Volume, 1), merged_bores=merged_bores,
              loose_pieces=loose, cutters=len(cutters), clashes=[], dut_checked=False, lid_volume_mm3=0,
              size=[round(holder.BoundBox.XLength, 2), round(holder.BoundBox.YLength, 2), round(holder.BoundBox.ZLength, 2)])

# ---- lid -----------------------------------------------------------------------------------
# A plate on the holder top. Its underside meets the board's far face along a rim just inside
# the board edge; the middle is open, and far-side parts under the rim get through-pockets.
if plan["lid"]:
    lid_top = max(top, dut_top) + plan["lid"]["thickness"]
    plate = box(hb, top, lid_top)
    if dut_top < top:   # board sits below the holder top: the rim reaches down to it
        for s in outline(-0.1, dut_top, top + EPS):
            plate = plate.fuse(s)
    lid_cut = outline(-plan["lid"]["rim"], min(top, dut_top) - 1, lid_top + 1)   # the window
    if dut_top > top:   # board stands proud of the holder top: relieve the plate over it
        lid_cut += outline(pr["edge_clearance"], top - EPS, dut_top)
    for pk in plan["lid"]["pockets"]:
        lid_cut.append(prism(pk["poly"], min(top, dut_top) - 1, lid_top + 1))
    for poly in plan["cutouts"]:
        lid_cut.append(prism(poly, min(top, dut_top) - 1, lid_top + 1))
    for u, v in plan["nuts"][:len(plan["nuts"]) - len(plan["dut_screws"])]:
        lid_cut.append(cyl(u, v, plan["smtso"]["screw_d"] / 2, top - 1, lid_top + 1))
    for s in plan["dut_screws"]:   # these screw heads sit on the DUT, inside the lid
        lid_cut.append(cyl(s["u"], s["v"], plan["smtso"]["head_d"] / 2 + 0.5, min(top, dut_top) - 1, lid_top + 1))
    lid, lid_loose = carve(plate, lid_cut)
    bodies["lid"] = lid
    report.update(lid_volume_mm3=round(lid.Volume, 1), loose_pieces=loose + lid_loose,
                  valid=report["valid"] and lid.isValid())

# ---- document ------------------------------------------------------------------------------
out = plan["out_dir"]
doc = App.newDocument("Jig")
for name, shape in bodies.items():
    doc.addObject("Part::Feature", name.capitalize()).Shape = shape
doc.addObject("Part::Feature", "JigPCB").Shape = Part.makeBox(plan["size"][0], plan["size"][1], 1.6, V(0, -plan["size"][1], -1.6))
pins = [cyl(p["u"], p["v"], p["pin"]["barrel_d"] / 2, 0, p["pin"]["barrel_h"]).fuse(
        cyl(p["u"], p["v"], p["pin"]["plunger_d"] / 2, p["pin"]["barrel_h"] - EPS,
            seat if p["pin"] is pin else p["pin"]["work_h"])) for p in bores]
doc.addObject("Part::Feature", "PogoPins").Shape = Part.makeCompound(pins)

# Fit check against the real PCBA geometry, flipped onto the seat exactly as it will sit.
step = os.environ.get("TJ_DUT_STEP")
if step and os.path.exists(step):
    ox, oy = (float(x) for x in os.environ["TJ_DUT_ORIGIN"].split(","))
    dox, doy = plan["dut_origin"]
    m = App.Matrix()
    if plan["mirror"]:
        m.A11, m.A14, m.A33, m.A34 = -1, dox - ox, -1, dut_top
    else:
        m.A14, m.A34 = ox - dox, seat
    m.A24 = doy - oy
    dut = Part.read(step)
    dut.Placement = App.Placement(m)
    doc.addObject("Part::Feature", "DUT").Shape = dut
    for s in dut.Solids:
        b = s.BoundBox
        absent = any(nf[0] - 0.5 <= b.Center.x <= nf[2] + 0.5 and nf[1] - 0.5 <= -b.Center.y <= nf[3] + 0.5
                     for nf in plan["not_fitted"])
        if absent:
            continue
        for name, shape in bodies.items():
            if not shape.BoundBox.intersect(b):
                continue
            vol = shape.common(s).Volume
            if vol >= 0.01:
                report["clashes"].append(dict(body=name, volume_mm3=round(vol, 3), u=[round(b.XMin, 2), round(b.XMax, 2)],
                                              v=[round(-b.YMax, 2), round(-b.YMin, 2)], z=[round(b.ZMin, 2), round(b.ZMax, 2)]))
    report["dut_checked"] = True

doc.recompute()
report["files"] = []
for name, shape in bodies.items():
    base = "%s-%s" % (plan["name"], name)
    shape.exportStep(os.path.join(out, base + ".step"))
    shape.exportStl(os.path.join(out, base + ".stl"))
    report["files"] += [base + ".step", base + ".stl"]
doc.saveAs(os.path.join(out, plan["name"] + ".FCStd"))
report["files"].append(plan["name"] + ".FCStd")
json.dump(report, open(os.environ["TJ_OUT"], "w"), indent=1)

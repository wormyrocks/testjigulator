"""Make a STEP model of every pin in pins.json from its datasheet dimensions. Runs inside FreeCAD:

    freecadcmd -c "exec(open('testjigulator/pin_models_fc.py').read())"      (from the repo root)

The models LCSC ships sit the locating tail above the board, so the tip ends up too high (and
some parts have no model at all). These are drawn at free height with z=0 on the board surface
and the tail below it, and are written to lib/pogo.3dshapes/<MPN>.step.
"""
import json
import os

import Part
from FreeCAD import Vector as V

ROOT = os.environ.get("TJ_ROOT", os.getcwd())
OUT = os.path.join(ROOT, "lib", "pogo.3dshapes")
catalogue = json.load(open(os.path.join(ROOT, "testjigulator", "pins.json")))


def pin_shape(p):
    def cyl(d, z0, z1):
        return Part.makeCylinder(d / 2, z1 - z0, V(0, 0, z0))

    r = p["plunger_d"] / 2
    parts = [cyl(p["barrel_d"], 0, p["barrel_h"]),
             cyl(p["plunger_d"], p["barrel_h"] - 0.01, p["free_h"] - r),
             Part.makeSphere(r, V(0, 0, p["free_h"] - r))]   # dome tip
    if p["flange_h"]:
        parts.append(cyl(p["body_d"], 0, p["flange_h"]))
    if p["tail_l"]:
        parts.append(cyl(p["tail_d"], -p["tail_l"], 0.01))
    return parts[0].multiFuse(parts[1:]).removeSplitter()


for p in catalogue["pins"] + catalogue.get("models_only", []):
    shape = pin_shape(p)
    path = os.path.join(OUT, p["mpn"] + ".step")
    shape.exportStep(path)
    b = shape.BoundBox
    print("%s  %s  Ø%.2f, z %.2f … %.2f, %s" % (p["lcsc"], os.path.relpath(path, ROOT), b.XLength, b.ZMin, b.ZMax,
                                                "valid" if shape.isValid() and len(shape.Solids) == 1 else "INVALID"))

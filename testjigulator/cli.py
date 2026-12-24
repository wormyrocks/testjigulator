"""Command line: inspect / preflight / check / build."""
import argparse
import json
import os
import subprocess
import sys
import tempfile

from . import config, dut
from .plan import make_plan


def _report(changes, result, cfg):
    for tid, status in changes.items():
        ref = status.split(":", 1)[1] if status.startswith("removed") else cfg["test_points"][tid]["ref"]
        print("  %-8s %s" % (status.split(":")[0], ref))
    for level, text, _ in result["issues"]:
        print("  %-8s %s" % (level, text))
    errors = sum(level == "error" for level, _, _ in result["issues"])
    return errors


def main(argv=None):
    ap = argparse.ArgumentParser(prog="testjigulator", description=__doc__)
    ap.add_argument("command", choices=["inspect", "preflight", "check", "build"])
    ap.add_argument("pcb", help="DUT .kicad_pcb")
    ap.add_argument("--config", help="jig config (default: <pcb>.jig.json next to the board)")
    ap.add_argument("--refresh", action="store_true", help="re-read the board even if it is cached")
    ap.add_argument("--screenshot", help=argparse.SUPPRESS)  # preflight: render the window to a PNG and exit
    a = ap.parse_args(argv)
    path = a.config or config.config_path(a.pcb)

    if a.command == "preflight":
        from . import preflight
        return preflight.run(a.pcb, path, refresh=a.refresh, screenshot=a.screenshot)

    board = dut.load(a.pcb, refresh=a.refresh, log=lambda m: print(m, file=sys.stderr))
    if a.command == "inspect":
        json.dump(board, sys.stdout, indent=1)
        return 0

    cfg = config.load(path, a.pcb)
    changes = config.sync(cfg, board)
    result = config.analyze(cfg, board)
    errors = _report(changes, result, cfg)
    pin = result["pin"]
    print("%d test point(s) selected, pin %s, seat %s mm; %d change(s) since last save, %d error(s)." % (
        len(result["used"]), pin["mpn"] if pin else "none", result["seat_h"], len(changes), errors))
    h = result["header"]
    print("DUT %.2f mm thick; %s; header %d pins in %d row(s) of up to %d on %s; jig PCB %.1f × %.1f mm." % (
        board["thickness"], "screwed down through " + ", ".join(s["ref"] for s in result["screws"]) if result["screws"]
        else "no holes marked Jig = " + config.JIG_SCREW, result["header"]["pins"], h["rows"], h["cols"], cfg["header"]["edge"],
        result["jig"][2] - result["jig"][0], result["jig"][3] - result["jig"][1]))
    if a.command == "check":
        return 1 if errors or changes else 0
    if errors:
        print("Not building. Run `testjigulator preflight %s` to resolve the errors." % a.pcb)
        return 1
    return build(cfg, board, result, path)


def build(cfg, board, result, cfg_path):
    """Jig PCB with pcbnew, holder with FreeCAD, then the fit check. Returns the exit code."""
    here = os.path.dirname(os.path.abspath(__file__))
    plan = make_plan(cfg, board, result, cfg_path)
    out = plan["out_dir"]
    os.makedirs(out, exist_ok=True)
    plan_path = os.path.join(out, plan["name"] + ".plan.json")
    json.dump(plan, open(plan_path, "w"), indent=1)

    # pcbnew runs in its own process: it prints wx assertion noise on import.
    r = subprocess.run([dut.find_kicad_python(), "-m", "testjigulator.kicad_gen", plan_path], capture_output=True, text=True,
                       cwd=os.path.dirname(here))
    if r.returncode:
        print("KiCad generator failed:\n" + r.stderr[-3000:])
        return 1
    print("KiCad:   " + r.stdout.strip().replace("\n", "\n         "))
    plan = json.load(open(plan_path))   # now with any pogo pins the designer placed by hand

    fc = dut.find_freecadcmd()
    if not fc:
        print("FreeCAD not found; holder not built. Put freecadcmd on PATH or set TESTJIG_FREECAD.")
        return 1
    with tempfile.TemporaryDirectory() as tmp:
        step, rep = os.path.join(tmp, "dut.step"), os.path.join(tmp, "report.json")
        origin = (max(0.0, board["bbox"][0]), max(0.0, board["bbox"][1]))
        dut.export_step(board["pcb"], step, origin)
        env = dict(os.environ, TJ_PLAN=plan_path, TJ_OUT=rep, TJ_DUT_STEP=step, TJ_DUT_ORIGIN="%r,%r" % origin)
        script = os.path.join(here, "holder_fc.py")
        r = subprocess.run(fc + ["-c", "exec(open(%r).read())" % script], env=env, capture_output=True, text=True)
        if not os.path.exists(rep):
            print("FreeCAD holder build failed:\n" + (r.stdout + r.stderr)[-3000:])
            return 1
        rpt = json.load(open(rep))
    print("FreeCAD: holder %.1f × %.1f × %.1f mm, %.1f cm³, %d cutters, %d bore pair(s) merged" % (
        *rpt["size"], rpt["volume_mm3"] / 1000, rpt["cutters"], rpt["merged_bores"]))
    print("         " + ", ".join(rpt["files"]) + "  in " + out)
    if plan["lid"]:
        print("         lid %.1f mm thick, presses a %.1f mm rim of the board; %.1f cm³" % (
            plan["lid"]["thickness"], plan["lid"]["rim"], rpt["lid_volume_mm3"] / 1000))
    print("Hardware: %d × %s nut (%s), %d × %s (%s)" % (
        len(plan["nuts"]), plan["smtso"]["mpn"], plan["smtso"]["lcsc"], len(plan["pins"]), plan["pin"]["mpn"], plan["pin"]["lcsc"]))
    for what, count, length, proud in plan["fasteners"]:
        print("          %d × M3×%d screw %s%s" % (count, length, what, (
            "; the tip comes %.1f mm out under the jig PCB, so trim it or add feet" % proud) if proud else ""))
    for e in plan["extra_pins"]:
        print("          1 × %s (%s) for hand-placed %s" % (e["pin"]["mpn"], e["pin"]["lcsc"], e["ref"]))
    bad = 0
    if not rpt["valid"]:
        print("ERROR: the holder solid is invalid.")
        bad = 1
    if rpt["loose_pieces"]:
        print("WARNING: %d loose piece(s) were cut free by pockets and dropped from the holder." % rpt["loose_pieces"])
    for c in rpt["clashes"]:
        print("ERROR: %s overlaps the DUT by %.3f mm³ at u %s, v %s, z %s" % (
            c["body"], c["volume_mm3"], c["u"], c["v"], c["z"]))
        bad = 1
    if not bad:
        print("Fit check: no overlap between the printed parts and the fitted DUT parts.")
    return bad


if __name__ == "__main__":
    sys.exit(main())

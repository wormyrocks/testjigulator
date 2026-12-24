"""The jig config (<board>.jig.json): the designer's decisions, kept apart from anything derived.

`sync()` folds the current DUT into a saved config and says what changed; `analyze()` turns
config + DUT into the derived layout and the list of problems. The GUI, `check` and `build`
all go through these two, so they can't disagree.
"""
import json
import math
import os
import re

SCHEMA = 1
PINS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pins.json")

# SMTSO-M3-1.5ET (context/smtso.pdf): body 5.56 across and 1.5 tall (short, so it solders down
# flat by hand), 1.53 shank in a 4.22 hole, 6.2 minimum solder pad. Threaded right through.
SMTSO = dict(mpn="SMTSO-M3-1.5ET", lcsc="C2915632", body_d=5.56, h=1.5, shank=1.53, hole_d=4.22, pad_d=6.2,
             screw_d=3.4, head_d=6.0)  # screw_d: printed clearance hole; head_d: widest common M3 head
COPPER_GAP = 0.2                         # between pads on the jig PCB, mm
PITCH = 2.54
HEADER_MAX_ROWS = 8                      # per jig edge
HEADER_EDGES = {"right": ("right",), "left": ("left",), "top": ("top",), "bottom": ("bottom",),
                "left+right": ("left", "right"), "top+bottom": ("top", "bottom")}
JIG_SCREW = "screw"                      # value of a DUT hole's "Jig" field: screwed down into a nut on the jig
LABEL_SIZE, LABEL_THICKNESS = 0.6, 0.1   # header silkscreen labels, mm
LABEL_CHAR_W = 0.9 * LABEL_SIZE          # advance per character in KiCad's stroke font
MOVE_TOL = 0.01  # mm; a test point further than this from its saved position has moved

DEFAULTS = {
    "schema": SCHEMA,
    "pcb": "",                      # DUT board, relative to this file
    "side": "F",                    # DUT face the pins touch
    "pin": "auto",                  # LCSC number from pins.json, or "auto"
    "not_fitted": [],               # refs of parts absent when the board is tested (ignored for clearance)
    "test_points": {},              # id -> {ref, net, x, y, use, label}; use is true / false / null (undecided)
    "smtso": None,                  # [[x, y], ...] nuts outside the DUT, in DUT coordinates; null = automatic:
                                    # the corners, or none if the DUT is screwed down through its own holes
    "hold_down": "none",            # "none" (hand press) or "screws" (printed lid on the M3 screws into the nuts)
    # rows: per edge, 1 to 8, or "auto" for the fewest that fit; edge: a key of HEADER_EDGES
    "cutouts": True,                # leave the printed parts open inside shapes drawn on the DUT's User.Eco1
    "header": {"rows": "auto", "edge": "right", "order": "ref", "gnd_pins": 1},
    "print": {
        "bore_clearance": 0.15,     # radial, pin body to holder bore
        "pocket_clearance": 0.4,    # around and above each DUT part
        "edge_clearance": 0.2,      # DUT outline to nest wall
        "min_wall": 0.6,            # thinnest printable wall
        "lip_height": 1.2,          # nest wall above the seat
        "wall": 2.0,                # holder wall outside the nest and around the nuts
        "height_margin": 0.3,       # tallest part must be this far below the seat
        "lid_thickness": 3.0,       # screw-down lid (hold_down = "screws")
        "press_rim": 1.5,           # how far in from the board edge the lid presses
    },
}


def load_pins(everything=False):
    """The pins the generator may choose; `everything` adds those only known for hand placement."""
    data = json.load(open(PINS_FILE))
    return {p["lcsc"]: p for p in data["pins"] + (data["models_only"] if everything else [])}


def config_path(pcb_path):
    return os.path.splitext(os.path.abspath(pcb_path))[0] + ".jig.json"


def _merge(base, over):
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) and k != "test_points" else v
    return out


def load(path, pcb_path=None):
    """Saved config with defaults filled in, or a fresh one if `path` doesn't exist."""
    cfg = json.loads(json.dumps(DEFAULTS))
    if os.path.exists(path):
        saved = json.load(open(path))
        if saved.get("schema", 1) > SCHEMA:
            raise RuntimeError("%s was written by a newer testjigulator (schema %s)" % (path, saved["schema"]))
        cfg = _merge(cfg, saved)
    if pcb_path:
        cfg["pcb"] = os.path.relpath(os.path.abspath(pcb_path), os.path.dirname(os.path.abspath(path)))
    return cfg


def save(cfg, path):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cfg, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def suggest(cand, side, bbox):
    """(use, reason) the tool would pick for a candidate; the designer still has to confirm it."""
    if not (bbox[0] < cand["x"] < bbox[2] and bbox[1] < cand["y"] < bbox[3]):
        return False, "outside the board outline"
    if side not in cand["sides"]:
        return False, "on the other side"
    if cand["kind"] != "smd":
        return False, "through-hole pad (%.1f mm hole), likely a header or mechanical" % cand["drill"]
    return True, ""


def sync(cfg, dut):
    """Bring cfg['test_points'] in line with the DUT. Returns {id: status} for everything that changed.

    Statuses: 'new' (needs a decision), 'moved', 'renamed' (ref or net changed), 'removed'.
    Decisions survive moves and renames; removed points are dropped.
    """
    tps, changes, seen = cfg["test_points"], {}, set()
    for c in dut["candidates"]:
        seen.add(c["id"])
        snap = dict(ref=c["ref"], net=c["net"], x=round(c["x"], 4), y=round(c["y"], 4))
        old = tps.get(c["id"])
        if old is None:
            tps[c["id"]] = dict(snap, use=None, label=c["net"].rsplit("/", 1)[-1] or c["ref"])
            changes[c["id"]] = "new"
            continue
        if math.hypot(old["x"] - snap["x"], old["y"] - snap["y"]) > MOVE_TOL:
            changes[c["id"]] = "moved"
        elif (old["ref"], old["net"]) != (snap["ref"], snap["net"]):
            changes[c["id"]] = "renamed"
        if old["net"] != snap["net"] and old.get("label") == (old["net"].rsplit("/", 1)[-1] or old["ref"]):
            old["label"] = snap["net"].rsplit("/", 1)[-1] or snap["ref"]  # label was the default; keep it default
        old.update(snap)
    for tid in [t for t in tps if t not in seen]:
        changes[tid] = "removed:" + tps.pop(tid)["ref"]
    return changes


def is_ground(net):
    return bool(re.search(r"GND|^VSS|^0V$", net.rsplit("/", 1)[-1], re.I))


def header_label(ref, label):
    """What is printed beside a header pin: the test point's reference, then its label (TP1/PWR)."""
    return ref if not label or label == ref else "%s/%s" % (ref, label)


def label_len(label):
    """Printed length of a label: KiCad markup such as V_{BOOST} or ~{RST} draws without its braces."""
    return len(re.sub(r"[_^~]\{|\}", "", label))


def on_board(dut):
    """Parts that overlap the board. Models parked beside the outline (helper footprints) aren't on it."""
    bb = dut["bbox"]
    return [p for p in dut["parts"] if _rect_gap(p["box"], bb) < 0]


def _rect_gap(a, b):
    return max(a[0] - b[2], b[0] - a[2], a[1] - b[3], b[1] - a[3])


def dist_to_poly(x, y, poly):
    """Distance from a point to a simple polygon; 0 inside it."""
    inside, best = False, float("inf")
    for (x0, y0), (x1, y1) in zip(poly, poly[1:] + poly[:1]):
        dx, dy = x1 - x0, y1 - y0
        t = max(0.0, min(1.0, ((x - x0) * dx + (y - y0) * dy) / (dx * dx + dy * dy or 1.0)))
        best = min(best, math.hypot(x - x0 - t * dx, y - y0 - t * dy))
        if (y0 > y) != (y1 > y) and x < x0 + dx * (y - y0) / dy:
            inside = not inside
    return 0.0 if inside else best


def jig_screws(dut):
    """DUT holes marked Jig=screw: ([{ref, x, y, drill, plated, net}], [(level, problem)])."""
    screws, problems = [], []
    for ref, value in sorted(dut.get("jig_marks", {}).items()):
        if value.lower() != JIG_SCREW:
            problems.append(("warning", '%s has Jig = "%s", which means nothing to testjigulator; the one it knows is "%s".' % (
                ref, value, JIG_SCREW)))
            continue
        holes = [h for h in dut["holes"] if h["ref"] == ref]
        fits = [h for h in holes if h["drill"] >= 3.0]
        if fits:
            screws += fits
        else:
            problems.append(("error", "%s is marked Jig = %s but %s." % (ref, JIG_SCREW, (
                "its hole is %.2f mm; an M3 screw needs 3.0 mm or more" % max(h["drill"] for h in holes)) if holes
                else "has no hole on the board. Update the PCB from the schematic, or clear the field")))
    return screws, problems


def corner_nuts(dut, pr):
    """Default nut positions: just outside the four corners of the nest."""
    x0, y0, x1, y1 = dut["bbox"]
    e, off = pr["edge_clearance"], SMTSO["body_d"] / 2 + pr["bore_clearance"] + pr["wall"]
    return [[x, y] for y in (y0 - e + off, y1 + e - off) for x in (x0 - e - off, x1 + e + off)]


def header_layout(n, header, holder, label_w):
    """Split `n` header pins into banks along the chosen edge(s) of the jig.

    A bank is one standard 1- or 2-row 2.54 mm header with a label column per row. An edge with
    more rows gets several banks side by side, from the holder outward. Returns dict(jig: the
    holder rectangle grown by the banks, rows and cols per edge, max_cols: what the edge has room
    for, banks: [{edge, rows, strip}]); all in DUT coordinates.
    """
    edges = HEADER_EDGES[header["edge"]]
    span = (holder[3] - holder[1]) if edges[0] in ("left", "right") else (holder[2] - holder[0])
    max_cols = max(1, int(span / PITCH + 1e-6))
    rows = header["rows"]
    if rows == "auto":
        rows = min(HEADER_MAX_ROWS, max(1, math.ceil(n / (max_cols * len(edges)))))
    jig, banks = list(holder), []
    for edge in edges:
        k = {"left": 0, "top": 1, "right": 2, "bottom": 3}[edge]
        for r in [2] * (rows // 2) + [1] * (rows % 2):
            strip = list(holder)
            strip[(k + 2) % 4] = jig[k]
            jig[k] += (1 if k >= 2 else -1) * (PITCH * r + 2.0 + r * label_w)
            strip[k] = jig[k]
            banks.append(dict(edge=edge, rows=r, strip=strip))
    return dict(jig=jig, rows=rows, cols=math.ceil(n / (rows * len(edges))), max_cols=max_cols, banks=banks)


def analyze(cfg, dut, pins=None):
    """Derived layout and problems. Returns a dict:

    issues   [(level, text, [test point ids])], level in 'error' / 'warning' / 'info'
    pin      chosen catalogue entry (or None), seat_h, tallest (height, ref) on the probed side
    used     candidates that get a pin; bad: {id: level} for colouring
    smtso    [[x, y]] nuts outside the DUT; screws: DUT holes screwed into a nut (see jig_screws)
    nest / holder / jig   [x0, y0, x1, y1] rectangles in DUT coordinates; header: see header_layout
    """
    pins = pins or load_pins()
    side, pr = cfg["side"], cfg["print"]
    hkey = "front" if side == "F" else "back"
    issues, bad = [], {}

    def flag(level, text, ids=(), mark=True):
        issues.append((level, text, list(ids)))
        for i in ids:
            if mark and level != "info" and bad.get(i) != "error":
                bad[i] = level

    cands = {c["id"]: c for c in dut["candidates"]}
    screws, problems = jig_screws(dut)
    for level, text in problems:
        flag(level, text)
    if "thickness_setting" in dut:
        flag("warning", "The board setting says %.2f mm thick but its stackup makes %.2f mm; using the stackup. "
             "Fix it in KiCad under Board Setup > Physical Stackup." % (dut["thickness_setting"], dut["thickness"]))
    undecided = [i for i, t in cfg["test_points"].items() if t["use"] is None and i in cands]
    if undecided:
        flag("error", "%d test point(s) need a decision: %s" % (
            len(undecided), ", ".join(cands[i]["ref"] for i in undecided[:8]) + ("…" if len(undecided) > 8 else "")), undecided, mark=False)
    used = [cands[i] for i, t in cfg["test_points"].items() if t["use"] and i in cands]
    if not used and not undecided:
        flag("error", "No test points selected.")

    parts = [p for p in on_board(dut) if p[hkey] > 0.05 and p["ref"] not in cfg["not_fitted"]]
    tall = max(parts, key=lambda p: p[hkey], default=None)
    tallest = (tall[hkey], tall["ref"]) if tall else (0.0, "")
    need = tallest[0] + pr["height_margin"]

    # Pin: the configured one, or the shortest that clears the parts (preferring one that fits the pitch).
    pitch = min((math.hypot(a["x"] - b["x"], a["y"] - b["y"]) for i, a in enumerate(used) for b in used[i + 1:]),
                default=float("inf"))

    def min_pitch(p):
        return p["pad_d"] + COPPER_GAP

    pin = pins.get(cfg["pin"])
    if cfg["pin"] == "auto":
        fits = sorted((p for p in pins.values() if p["work_h"] >= need and p.get("auto", True)),
                      key=lambda p: p["work_h"])
        pin = next((p for p in fits if min_pitch(p) <= pitch), fits[0] if fits else None)
        if pin is None:
            flag("error", "No catalogue pin clears %s (%.2f mm tall; needs a working height of %.2f mm). "
                 "Mark it not fitted, or add a taller pin." % (tallest[1], tallest[0], need))
    elif pin is None:
        flag("error", "Pin %s is not in the catalogue." % cfg["pin"])
    elif pin["work_h"] < need:
        flag("error", "%s works at %.2f mm but %s is %.2f mm tall; its pocket would cut through the holder." % (
            pin["mpn"], pin["work_h"], tallest[1], tallest[0]))

    bb = dut["bbox"]
    for c in used:
        if not (bb[0] < c["x"] < bb[2] and bb[1] < c["y"] < bb[3]):
            flag("error", "%s is outside the board outline." % c["ref"], [c["id"]])
        elif side not in c["sides"]:
            flag("error", "%s is not on the %s side." % (c["ref"], "front" if side == "F" else "back"), [c["id"]])
        elif c["kind"] != "smd":
            flag("warning", "%s is a plated hole (%.1f mm); a dome tip will sit in the hole, not on copper." % (
                c["ref"], c["drill"]), [c["id"]])
        for p in parts:
            b = p["box"]
            if b[0] < c["x"] < b[2] and b[1] < c["y"] < b[3]:
                flag("error", "%s is underneath %s (%.2f mm tall). Skip it, or mark %s not fitted." % (
                    c["ref"], p["ref"], p[hkey], p["ref"]), [c["id"]])
                break

    if pin:
        bore_d = pin["body_d"] + 2 * pr["bore_clearance"]
        for i, a in enumerate(used):
            for b in used[i + 1:]:
                d = math.hypot(a["x"] - b["x"], a["y"] - b["y"])
                pair = "%s–%s: %.2f mm apart" % (a["ref"], b["ref"], d)
                if d < min_pitch(pin):
                    flag("error", "%s; %s pads need ≥ %.2f mm." % (pair, pin["mpn"], min_pitch(pin)), [a["id"], b["id"]])
                elif d < bore_d + pr["min_wall"]:
                    flag("warning", "%s; holder wall between bores is %.2f mm (min %.2f). Bores will be merged." % (
                        pair, d - bore_d, pr["min_wall"]), [a["id"], b["id"]])
        for c in used:
            if c["kind"] == "smd" and c["pad_d"] < pin["plunger_d"]:
                flag("info", "%s pad (%.2f mm) is smaller than the %.1f mm plunger." % (c["ref"], c["pad_d"], pin["plunger_d"]))
        if used:
            flag("info", "%d pins × %d gf = %.2f kgf to seat the board%s." % (
                len(used), pin["force_gf"], len(used) * pin["force_gf"] / 1000,
                "" if cfg["hold_down"] != "none" or screws or len(used) * pin["force_gf"] < 1500 else "; consider a screw hold-down"))

    # Layout rectangles. The nest is the DUT outline plus clearance; nuts sit just outside its corners.
    x0, y0, x1, y1 = dut["bbox"]
    e = pr["edge_clearance"]
    nest = [x0 - e, y0 - e, x1 + e, y1 + e]
    # The lid needs nuts of its own: a screw through the DUT can't also clamp the lid.
    smtso = cfg["smtso"] or (corner_nuts(dut, pr) if len(screws) < 2 or cfg["hold_down"] == "screws" else [])
    pad = SMTSO["body_d"] / 2 + pr["bore_clearance"] + pr["wall"]
    holder = [min([nest[0] - pr["wall"]] + [s[0] - pad for s in smtso]), min([nest[1] - pr["wall"]] + [s[1] - pad for s in smtso]),
              max([nest[2] + pr["wall"]] + [s[0] + pad for s in smtso]), max([nest[3] + pr["wall"]] + [s[1] + pad for s in smtso])]
    n_hdr = len(used) + cfg["header"]["gnd_pins"]
    # Header strip: the header itself plus a silkscreen label column per row.
    longest = max([label_len(header_label(c["ref"], cfg["test_points"][c["id"]].get("label", ""))) for c in used] + [3])
    label_w = LABEL_CHAR_W * longest + 0.6
    header = dict(header_layout(n_hdr, cfg["header"], holder, label_w), pins=n_hdr)
    if header["cols"] > header["max_cols"]:
        need_rows = math.ceil(n_hdr / (header["max_cols"] * len(HEADER_EDGES[cfg["header"]["edge"]])))
        flag("warning", "Header (%d pins, %d per row, %.1f mm) is longer than that edge of the jig, which has room for %d per row. %s" % (
            n_hdr, header["cols"], PITCH * header["cols"], header["max_cols"],
            "Use %d rows, or a second edge." % need_rows if need_rows <= HEADER_MAX_ROWS else "Use two edges, or skip some test points."))
    if len(smtso) + len(screws) < 2:
        flag("error", "At least two SMTSO nuts are needed to locate the holder.")
    for s in smtso:
        r = SMTSO["body_d"] / 2 + pr["bore_clearance"]
        if _rect_gap([s[0] - r, s[1] - r, s[0] + r, s[1] + r], nest) < pr["min_wall"]:
            flag("error", "SMTSO nut at (%.1f, %.1f) is inside or too close to the DUT nest. To screw through a hole of "
                 "the DUT itself, give the hole's symbol the field Jig = %s." % (s[0], s[1], JIG_SCREW))
    if pin:
        _check_screws(screws, used, on_board(dut), smtso, pin, hkey, cfg, flag)

    cutouts = dut["cutouts"] if cfg["cutouts"] else []
    if cfg["cutouts"] and dut["open_cutouts"]:
        flag("warning", "%d line(s) on User.Eco1 don't close into a shape and are ignored; join their ends to make a cutout." % (
            dut["open_cutouts"]))
    for poly in cutouts:
        box = [f(p[k] for p in poly) for f, k in ((min, 0), (min, 1), (max, 0), (max, 1))]
        where = "Cutout on User.Eco1, %.1f × %.1f mm at (%.1f, %.1f)" % (
            box[2] - box[0], box[3] - box[1], (box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
        if _rect_gap(box, holder) >= 0:
            flag("warning", where + " doesn't reach the holder, so it cuts nothing.")
            continue
        flag("info", where + ": holder and lid are left open there, full height.")
        r = (pin["body_d"] / 2 if pin else 0.5) + pr["bore_clearance"] + pr["min_wall"]
        hit = [c for c in used if dist_to_poly(c["x"], c["y"], poly) < r]
        if hit:
            flag("warning", "%s takes the holder away around %s." % (where, ", ".join(c["ref"] for c in hit)), [c["id"] for c in hit])
        r = SMTSO["body_d"] / 2 + pr["bore_clearance"] + pr["min_wall"]
        for x, y in smtso + [[s["x"], s["y"]] for s in screws]:
            if dist_to_poly(x, y, poly) < r:
                flag("error", "%s cuts into the nut at (%.1f, %.1f)." % (where, x, y))
        if any(_rect_gap(box, b["strip"]) < 0 for b in header["banks"]):
            flag("warning", where + " reaches over the header; a cable there would run into the header pins. Use another edge.")

    return dict(issues=issues, bad=bad, pin=pin, seat_h=pin["work_h"] if pin else None, tallest=tallest,
                used=used, smtso=smtso, screws=screws, nest=nest, holder=holder, jig=header["jig"], header=header, cutouts=cutouts, label_w=label_w,
                header_pins=n_hdr, parts=parts)


def _check_screws(screws, used, parts, smtso, pin, hkey, cfg, flag):
    """Room for a nut under each screwed-down DUT hole, and for the screw's head above it."""
    pr, far = cfg["print"], "back" if hkey == "front" else "front"
    nut_r = SMTSO["body_d"] / 2 + pr["bore_clearance"]
    floor = pin["work_h"] - SMTSO["h"] - 0.2
    if screws and floor < pr["min_wall"]:
        flag("warning", "Only %.2f mm of holder is left between the nuts and the DUT at %s." % (
            floor, ", ".join(s["ref"] for s in screws)))
    for i, s in enumerate(screws):
        for x, y in smtso + [[o["x"], o["y"]] for o in screws[i + 1:]]:
            if math.hypot(x - s["x"], y - s["y"]) < SMTSO["pad_d"] + COPPER_GAP:
                flag("error", "The nut under %s overlaps the one at (%.1f, %.1f)." % (s["ref"], x, y))
        for c in used:
            d = math.hypot(c["x"] - s["x"], c["y"] - s["y"])
            copper = SMTSO["pad_d"] / 2 + pin["pad_d"] / 2 + COPPER_GAP
            wall = nut_r + pin["body_d"] / 2 + pr["bore_clearance"] + pr["min_wall"]
            if d < copper:
                flag("error", "%s is %.2f mm from %s; the pin's pad and the nut's need %.2f mm." % (
                    c["ref"], d, s["ref"], copper), [c["id"]])
            elif d < wall:
                flag("warning", "%s is %.2f mm from %s; the holder wall between pin and nut needs %.2f mm." % (
                    c["ref"], d, s["ref"], wall), [c["id"]])
        for p in parts:
            if p["ref"] in cfg["not_fitted"]:
                continue
            gap = math.hypot(*(max(p["box"][k] - s[a], s[a] - p["box"][k + 2], 0) for k, a in ((0, "x"), (1, "y"))))
            if p[hkey] > 0.05 and gap < nut_r and pin["work_h"] - p[hkey] < SMTSO["h"]:
                flag("error", "%s (%.2f mm tall) would hit the nut under %s." % (p["ref"], p[hkey], s["ref"]))
            if p[far] > 0.05 and gap < SMTSO["head_d"] / 2:
                flag("warning", "%s is %.2f mm from the centre of %s; a screw head up to %.1f mm wide would touch it." % (
                    p["ref"], gap, s["ref"], SMTSO["head_d"]))

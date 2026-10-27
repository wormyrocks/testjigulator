"""Turn config + DUT into the jig plan: every position and size both generators need, in one frame.

Jig frame: millimetres, origin at the jig PCB's top-left corner seen from above (parts side),
u to the right, v down (KiCad's sense), z up from the jig PCB surface. The DUT lies on the
holder with its probed face down, so probing the front mirrors the DUT's X.
"""
import math
import os

from . import config

PEG = dict(d=2.8, hole_d=3.0, h=1.4)   # printed peg on the holder underside, NPTH hole in the jig PCB
JIG_PCB_THICKNESS = 1.6
SCREWS = (4, 5, 6, 8, 10, 12, 14, 16, 20)   # stock M3 lengths
NOTCH_W = 14.0                         # finger notches in the nest lip
MIN_RIB = 1.0                          # pockets closer than this merge, so no thin ribs are left between them
MIN_FLOOR = 0.5                        # a pocket floor thinner than this is cut through instead


def _hull(points):
    """Convex hull (monotone chain), counter-clockwise."""
    pts = sorted(set(map(tuple, points)))
    if len(pts) < 3:
        return [list(p) for p in pts]

    def half(seq):
        h = []
        for p in seq:
            while len(h) >= 2 and (h[-1][0] - h[-2][0]) * (p[1] - h[-2][1]) - (h[-1][1] - h[-2][1]) * (p[0] - h[-2][0]) <= 0:
                h.pop()
            h.append(p)
        return h[:-1]
    return [list(p) for p in half(pts) + half(reversed(pts))]


def _grow(points, c):
    """Convex hull of `points` grown outward by at least c (corners come out chamfered)."""
    r = c / math.cos(math.pi / 8)
    ring = [(r * math.cos(math.pi / 8 + k * math.pi / 4), r * math.sin(math.pi / 8 + k * math.pi / 4)) for k in range(8)]
    return [[round(x, 3), round(y, 3)] for x, y in _hull([(px + dx, py + dy) for px, py in points for dx, dy in ring])]


def _pockets(parts, floors, T, R, pins, c, keep_r):
    """Pockets as [{poly, floor}]: each part's plan-view outline grown by clearance c.

    Parts whose pockets would leave a rib thinner than MIN_RIB share one pocket (the hull of
    the group, as deep as its tallest member). A merge is skipped if it would swallow a pin's bore.
    """
    items = []
    for p, floor in zip(parts, floors):
        b = R(p["box"])
        pts = [T(x, y) for x, y in p.get("hull") or []] or [[b[0], b[1]], [b[2], b[1]], [b[2], b[3]], [b[0], b[3]]]
        items.append(dict(box=[b[0] - c, b[1] - c, b[2] + c, b[3] + c], pts=pts, floor=floor))

    def holds_pin(b):
        return any(b[0] - keep_r < p["u"] < b[2] + keep_r and b[1] - keep_r < p["v"] < b[3] + keep_r for p in pins)

    merged = True
    while merged:
        merged = False
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                a, b = items[i]["box"], items[j]["box"]
                if max(a[0] - b[2], b[0] - a[2], a[1] - b[3], b[1] - a[3]) >= MIN_RIB:
                    continue
                u = [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]
                if holds_pin(u) and not (holds_pin(a) or holds_pin(b)):
                    continue
                items[i] = dict(box=u, pts=items[i]["pts"] + items[j]["pts"], floor=min(items[i]["floor"], items[j]["floor"]))
                del items[j]
                merged = True
                break
            if merged:
                break
    return [dict(poly=_grow(it["pts"], c), floor=it["floor"]) for it in items]


def make_plan(cfg, dut, result, cfg_path):
    pin, pr = result["pin"], cfg["print"]
    mirror = cfg["side"] == "F"
    jx0, jy0, jx1, jy1 = result["jig"]

    def T(x, y):
        return [round((jx1 - x) if mirror else (x - jx0), 4), round(y - jy0, 4)]

    def R(box):
        (a, b), (c, d) = T(box[0], box[1]), T(box[2], box[3])
        return [min(a, c), min(b, d), max(a, c), max(b, d)]

    seat = result["seat_h"]
    top = seat + pr["lip_height"]
    nut_h = config.SMTSO["h"]

    tps = cfg["test_points"]
    net_of_label, pins = {}, []
    for c in result["used"]:
        label = tps[c["id"]].get("label") or c["ref"]
        # One jig net per DUT net; two DUT nets that were given the same label stay separate.
        net = label if net_of_label.setdefault(label, c["net"]) == c["net"] else "%s_%s" % (label, c["ref"])
        u, v = T(c["x"], c["y"])
        pins.append(dict(ref=c["ref"], label=label, net=net, u=u, v=v, gnd=config.is_ground(c["net"])))

    edge = cfg["header"]["edge"]
    if mirror:
        edge = {"left": "right", "right": "left"}.get(edge, edge)
    along = "v" if edge in ("left", "right") else "u"
    order = {"ref": lambda p: int(p["ref"][2:]), "label": lambda p: p["label"].lower(),
             "position": lambda p: p[along]}[cfg["header"]["order"]]
    header_pins = [dict(label=config.header_label(p["ref"], p["label"]), net=p["net"], gnd=p["gnd"])
                   for p in sorted(pins, key=order)]
    header_pins += [dict(label="GND", net="GND", gnd=True)] * cfg["header"]["gnd_pins"]

    holder, nest = R(result["holder"]), R(result["nest"])
    nuts = [T(x, y) for x, y in result["smtso"]]
    mid_v = (holder[1] + holder[3]) / 2
    pegs = [[(holder[0] + nest[0]) / 2, mid_v], [(holder[2] + nest[2]) / 2, mid_v]]
    pegs = [p for p in pegs if all(math.hypot(p[0] - n[0], p[1] - n[1]) > 6.0 for n in nuts)]

    hkey = "front" if cfg["side"] == "F" else "back"
    bb = dut["bbox"]
    overhanging = [p for p in config.on_board(dut) if p[hkey] <= 0.05 and p["ref"] not in cfg["not_fitted"]
                   and (p["box"][0] < bb[0] or p["box"][1] < bb[1] or p["box"][2] > bb[2] or p["box"][3] > bb[3])]
    # Holder pockets: probed-side parts down to their depth; far-side parts that overhang the board
    # edge (a mid-mount USB socket, say) only notch the nest lip, down to the seat.
    c = pr["pocket_clearance"]
    keep_r = pin["body_d"] / 2 + pr["bore_clearance"] + pr["min_wall"]
    floors = [seat - p[hkey] - c for p in result["parts"]]
    floors = [0.0 if f < MIN_FLOOR else round(f, 3) for f in floors]
    pockets = _pockets(result["parts"] + overhanging, floors + [seat] * len(overhanging), T, R, pins, c, keep_r)

    # Screw-down lid: a plate on the holder top that presses a rim of the board, open in the middle.
    lid = None
    stack = top                # what the screw passes through above the jig PCB
    if cfg["hold_down"] == "screws":
        far = "back" if hkey == "front" else "front"
        far_parts = [p for p in config.on_board(dut) if p[far] > 0.05 and p["ref"] not in cfg["not_fitted"]]
        lid = dict(thickness=pr["lid_thickness"], rim=pr["press_rim"],
                   pockets=_pockets(far_parts, [0.0] * len(far_parts), T, R, [], c, 0.0))
        stack = max(top, seat + dut["thickness"]) + pr["lid_thickness"]
    # Longest stock screw that stays inside the jig PCB (so the jig sits flat), provided it
    # still gets 2 mm of thread in the nut; otherwise the shortest that does.
    need, room = stack - nut_h + 2.0, stack + JIG_PCB_THICKNESS
    screw_len = max([n for n in SCREWS if need <= n <= room] or [next((n for n in SCREWS if n >= need), SCREWS[-1])])
    stem = os.path.splitext(os.path.basename(dut["pcb"]))[0]
    return dict(
        name=stem + "-jig", dut_pcb=dut["pcb"], side=cfg["side"], mirror=mirror,
        dut_origin=[jx1 if mirror else jx0, jy0],   # DUT coordinate that lands on u=0 (X) and v=0 (Y)
        dut_thickness=dut["thickness"], size=[round(jx1 - jx0, 4), round(jy1 - jy0, 4)],
        seat_h=seat, top_h=top, pin=pin, pins=pins,
        # Filled in by the KiCad step: pogo pins the designer placed on the jig board by hand.
        extra_pins=[], catalogue=list(config.load_pins(everything=True).values()),
        nuts=nuts, nut_h=nut_h, smtso=config.SMTSO, pegs=pegs, peg=PEG,
        holder=holder, nest=nest, outlines=[[T(x, y) for x, y in o] for o in dut["outlines"]],
        # Every drilled hole on the DUT (pad holes; slots as their short axis), for the silkscreen shadow.
        drills=[T(p["x"], p["y"]) + [round(p["drill"], 3)] for p in dut["pads"]
                if p["drill"] > 0 and bb[0] < p["x"] < bb[2] and bb[1] < p["y"] < bb[3]],
        pockets=pockets, lid=lid, screw_len=screw_len,
        # The fit check skips solids here: parts declared absent, and models that aren't on the board at all.
        not_fitted=[R(p["box"]) for p in dut["parts"]
                    if p["ref"] in cfg["not_fitted"] or config._rect_gap(p["box"], bb) >= 0],
        notch_w=NOTCH_W, hold_down=cfg["hold_down"], print=pr,
        header=dict(rows=cfg["header"]["rows"], edge=edge, pins=header_pins,
                    strip=R(result["strip"]), label_w=result["label_w"],
                    label_size=config.LABEL_SIZE, label_thickness=config.LABEL_THICKNESS),
        out_dir=os.path.join(os.path.dirname(os.path.abspath(cfg_path)), stem + "-jig"))

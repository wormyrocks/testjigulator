"""Write (or update) the jig PCB from a plan, using pcbnew.

Everything generated is a footprint carrying the hidden field "Jig", so nothing is grouped and
every item can be selected and edited on its own:

  Jig=managed  pogo pins, nuts, tooling holes, the holder. A rebuild replaces these.
  Jig=header   one single-pin header per net, with its label. A rebuild keeps each one where
               the designer put it, adds pins for new nets and drops pins whose net is gone.

Pogo pins the designer places by hand (a catalogue footprint without the "Jig" field) are read
back and returned as plan["extra_pins"], so the holder gets a bore for each and their nets get
a header pin. Tracks, zones and anything else the designer added are left alone.

The project also gets a schematic (see sch_gen): every pogo pin, header pin and nut is linked to
a symbol on the generated sheet, so parts the designer draws on the root sheet come in through
"Update PCB from Schematic" without disturbing the generated ones. The holder and tooling holes
are board-only footprints. Nets are matched by name, so
existing routing stays connected when a test point only moves. The board outline is only
rewritten while it is still the single generated rectangle.
"""
import os
import shutil

import pcbnew

from . import config, sch_gen

ORIGIN = (40.0, 40.0)  # where the jig's top-left corner sits on the KiCad sheet, mm; see _keep_place
SHADOW_EDGE_W, SHADOW_DRILL_W = 0.15, 0.10  # silkscreen line widths for the DUT shadow, mm
MODEL_OPACITY = 0.7                         # printed parts show 30 % transparent in the 3D viewer
GROUP = "testjigulator"   # earlier versions grouped their output; still recognised so old boards update
FIELD = "Jig"
HEADER_LIB, HEADER_FP = "Connector_PinHeader_2.54mm", "PinHeader_1x01_P2.54mm_Vertical"
PITCH = config.PITCH
LABEL_GAP = 1.3   # pad centre to the start of its label
TRACK_W, KICAD_TRACK_W = 0.3, 0.2   # default netclass width to set, and the KiCad default it replaces
LIB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lib")


def P(u, v):
    return pcbnew.VECTOR2I_MM(ORIGIN[0] + u, ORIGIN[1] + v)


def _kicad_footprints():
    for d in (os.environ.get("KICAD10_FOOTPRINT_DIR"), os.environ.get("KICAD_FOOTPRINT_DIR"),
              "/usr/share/kicad/footprints", "/usr/local/share/kicad/footprints",
              "/Applications/KiCad/KiCad.app/Contents/SharedSupport/footprints"):
        if d and os.path.isdir(d):
            return d
    raise RuntimeError("KiCad footprint libraries not found; set KICAD10_FOOTPRINT_DIR.")


def _hole_footprint(board, name, ref, pad_d, drill_d, plated):
    """One round hole: plated with an annular pad (SMTSO nut) or bare (tooling peg)."""
    fp = pcbnew.FOOTPRINT(board)
    fp.SetFPID(pcbnew.LIB_ID("jig", name))
    fp.SetReference(ref)
    fp.SetValue(name)
    fp.Reference().SetVisible(False)
    fp.Value().SetVisible(False)
    pad = pcbnew.PAD(fp)
    pad.SetShape(pcbnew.F_Cu, pcbnew.PAD_SHAPE_CIRCLE)
    pad.SetAttribute(pcbnew.PAD_ATTRIB_PTH if plated else pcbnew.PAD_ATTRIB_NPTH)
    pad.SetSize(pcbnew.F_Cu, pcbnew.VECTOR2I_MM(pad_d, pad_d))
    pad.SetDrillSize(pcbnew.VECTOR2I_MM(drill_d, drill_d))
    pad.SetLayerSet(pad.PTHMask() if plated else pad.UnplatedHoleMask())
    pad.SetNumber("1" if plated else "")
    fp.Add(pad)
    return fp


def _holder_footprint(board, plan):
    """The printed holder as a footprint: DUT shadow on silkscreen, holder boundary on User.1, STEP model.

    Its anchor is the jig's top-left corner, which is also the holder STEP's origin, so the
    model needs no offset. Graphics are added at their final board positions.
    """
    fp = pcbnew.FOOTPRINT(board)
    fp.SetFPID(pcbnew.LIB_ID("jig", "Holder"))
    fp.SetPosition(P(0, 0))
    fp.SetReference("HOLDER1")
    fp.SetValue(plan["name"] + "-holder")
    fp.Reference().SetVisible(False)
    fp.Value().SetVisible(False)
    # Unspecified type: the 3D viewer only shows its model when "unspecified" footprints are enabled there.
    fp.SetAttributes(pcbnew.FP_BOARD_ONLY | pcbnew.FP_EXCLUDE_FROM_POS_FILES)

    def shape(kind, layer, width):
        s = pcbnew.PCB_SHAPE(fp)
        s.SetShape(kind)
        s.SetLayer(layer)
        s.SetWidth(pcbnew.FromMM(width))
        fp.Add(s)
        return s

    for outline in plan["outlines"]:   # the DUT's edge, as it lies in the nest
        for a, b in zip(outline, outline[1:] + outline[:1]):
            s = shape(pcbnew.SHAPE_T_SEGMENT, pcbnew.F_SilkS, SHADOW_EDGE_W)
            s.SetStart(P(*a))
            s.SetEnd(P(*b))
    for u, v, d in plan["drills"]:
        s = shape(pcbnew.SHAPE_T_CIRCLE, pcbnew.F_SilkS, SHADOW_DRILL_W)
        s.SetCenter(P(u, v))
        s.SetEnd(P(u + d / 2, v))
    hb = plan["holder"]
    s = shape(pcbnew.SHAPE_T_RECT, pcbnew.User_1, 0.15)
    s.SetStart(P(hb[0], hb[1]))
    s.SetEnd(P(hb[2], hb[3]))

    t = pcbnew.PCB_TEXT(fp)
    t.SetText("%s  probes %s side" % (plan["name"], "front" if plan["side"] == "F" else "back"))
    t.SetLayer(pcbnew.F_Fab)
    t.SetTextSize(pcbnew.VECTOR2I_MM(1.0, 1.0))
    t.SetTextThickness(pcbnew.FromMM(0.15))
    t.SetPosition(P((hb[0] + hb[2]) / 2, hb[3] - 1.2))
    fp.Add(t)

    for part in ["holder"] + (["lid"] if plan["lid"] else []):
        m = pcbnew.FP_3DMODEL()
        m.m_Filename = "${KIPRJMOD}/%s-%s.step" % (plan["name"], part)
        m.m_Opacity = MODEL_OPACITY
        fp.Models().push_back(m)
    return fp


def _find_existing(board):
    """What a previous run left: (items to replace, legacy groups, header pins by net name)."""
    items, groups, headers = {}, [], {}
    for g in list(board.Groups()):
        if g.GetName() == GROUP:
            groups.append(g)
            for item in list(g.GetItems()):
                items[item.m_Uuid.AsString()] = item
    for fp in list(board.GetFootprints()):
        if not fp.HasField(FIELD):
            continue
        if fp.GetFieldText(FIELD) == "header":
            items.pop(fp.m_Uuid.AsString(), None)
            pads = list(fp.Pads())
            headers.setdefault(pads[0].GetNetname() if pads else "", []).append(fp)
        else:
            items[fp.m_Uuid.AsString()] = fp
    return items, groups, headers


def _keep_place(items, plan):
    """Move ORIGIN so the DUT stays where the last build put it on the sheet. A header strip that
    gets wider on the left or top then grows outward instead of shifting pins off their tracks."""
    global ORIGIN
    for fp in items.values():
        if fp.GetClass() != "FOOTPRINT" or fp.GetReference() != "HOLDER1":
            continue
        ends = [q for g in fp.GraphicalItems() if g.GetLayer() == pcbnew.F_SilkS and g.GetClass() == "PCB_SHAPE"
                and g.GetShape() == pcbnew.SHAPE_T_SEGMENT for q in (g.GetStart(), g.GetEnd())]
        new = [q for o in plan["outlines"] for q in o]
        if ends and new:
            ORIGIN = tuple(round(pcbnew.ToMM(min(q[k] for q in ends)) - min(q[k] for q in new), 4) for k in (0, 1))


def _set_model(fp, pin):
    """Point a pogo footprint at the datasheet-accurate model beside the board."""
    m = pcbnew.FP_3DMODEL()
    m.m_Filename = "${KIPRJMOD}/%s.step" % pin["mpn"]
    fp.Models().clear()
    fp.Models().push_back(m)


def _lib_tables(out_dir):
    """Project library tables: the pogo libraries, so another pin can be added in either editor,
    and the project's own jig.pretty (nut, tooling hole, holder). Missing entries are added;
    the designer's own entries are kept."""
    wanted = {"fp-lib-table": [("pogo", os.path.join(LIB_DIR, "pogo.pretty"), "testjigulator pogo pins"),
                               ("jig", "${KIPRJMOD}/jig.pretty", "this jig's generated footprints")],
              "sym-lib-table": [("pogo", os.path.join(LIB_DIR, "pogo.kicad_sym"), "testjigulator pogo pins")]}
    for table, libs in wanted.items():
        path = os.path.join(out_dir, table)
        text = open(path).read() if os.path.exists(path) else "(%s\n  (version 7)\n)\n" % table.replace("-", "_")
        add = ['  (lib (name "%s")(type "KiCad")(uri "%s")(options "")(descr "%s"))\n' % lib
               for lib in libs if '(name "%s")' % lib[0] not in text]
        if add or not os.path.exists(path):
            cut = text.rstrip().rfind(")")
            open(path, "w").write(text[:cut].rstrip() + "\n" + "".join(add) + ")\n")


def _save_to_jig_lib(out_dir, fps):
    """Library copies of the generated mechanical footprints, so the schematic's footprint links
    resolve and the designer can place another nut. The copies carry no "Jig" field, so a
    rebuild leaves any the designer places alone."""
    lib = os.path.join(out_dir, "jig.pretty")
    os.makedirs(lib, exist_ok=True)
    for fp in fps:
        copy = fp.Duplicate(False).Cast()
        copy.SetPosition(pcbnew.VECTOR2I(0, 0))
        copy.SetLocked(False)
        copy.SetReference("REF**")
        _remove(copy, copy.GetField(FIELD))
        pcbnew.PCB_IO_KICAD_SEXPR().FootprintSave(lib, copy)   # pcbnew.FootprintSave finds no writer here
        _REMOVED.append(copy)   # see _remove


def _extras(board, plan, report, found):
    """Pogo pins placed by hand: [{ref, net, u, v, pin}] for those the catalogue has dimensions for.
    Their footprints are appended to `found`."""
    by_fp = {p["footprint"].split(":")[1]: p for p in plan["catalogue"]}
    by_lcsc = {p["lcsc"]: p for p in plan["catalogue"]}
    out = []
    for fp in board.GetFootprints():
        if fp.HasField(FIELD):
            continue
        pin = by_fp.get(str(fp.GetFPID().GetLibItemName()))
        if pin is None and fp.HasField("LCSC Part"):
            pin = by_lcsc.get(fp.GetFieldText("LCSC Part"))
        if pin is None:
            if str(fp.GetFPID().GetLibNickname()) == "pogo":
                report.append("WARNING: %s (%s) was placed by hand but has no dimensions in pins.json; "
                              "the holder gets no bore for it." % (fp.GetReference(), fp.GetFPID().GetLibItemName()))
            continue
        _set_model(fp, pin)   # also repairs pins placed from an older copy of the library
        pos, pads = fp.GetPosition(), list(fp.Pads())
        found.append(fp)
        out.append(dict(ref=fp.GetReference(), net=pads[0].GetNetname() if pads else "", pin=pin,
                        u=round(pcbnew.ToMM(pos.x) - ORIGIN[0], 4), v=round(pcbnew.ToMM(pos.y) - ORIGIN[1], 4)))
    hb, clear = plan["holder"], plan["print"]["bore_clearance"]
    for e in out:
        tip = e["pin"]["work_h"]
        report.append("hand-placed pin %s: %s on %s, tip works %.2f mm above the jig PCB (the board seat is at %.2f mm)" % (
            e["ref"], e["pin"]["mpn"], e["net"] or "no net", tip, plan["seat_h"]))
        if not (hb[0] < e["u"] < hb[2] and hb[1] < e["v"] < hb[3]):
            report.append("WARNING: %s is outside the holder." % e["ref"])
        r = e["pin"]["body_d"] / 2 + clear
        for u, v in plan["nuts"] + plan["pegs"]:
            if ((e["u"] - u) ** 2 + (e["v"] - v) ** 2) ** 0.5 < r + plan["smtso"]["body_d"] / 2 + clear:
                report.append("WARNING: the bore for %s runs into a nut or tooling peg." % e["ref"])
    return out


_REMOVED = []


def _remove(owner, item):
    """Remove and keep the Python object alive: once a removed item's wrapper is destroyed,
    pcbnew starts handing back untyped objects for everything."""
    owner.Remove(item)
    _REMOVED.append(item)


def _dress_header(fp, pin):
    """A bare pad and its label: no stock silkscreen box or pin-1 mark; square pad for ground,
    round for the rest."""
    for g in [g for g in fp.GraphicalItems() if g.GetLayer() == pcbnew.F_SilkS]:
        _remove(fp, g)
    for pad in fp.Pads():
        pad.SetShape(pcbnew.F_Cu, pcbnew.PAD_SHAPE_RECTANGLE if pin["gnd"] else pcbnew.PAD_SHAPE_CIRCLE)
    fp.SetValue(pin["label"])


def _outline(board, plan, legacy, report):
    """Draw the board edge, or resize it if it is still the one rectangle a previous run drew."""
    w, h = plan["size"]
    edges = [d for d in board.GetDrawings() if d.GetLayer() == pcbnew.Edge_Cuts and d.m_Uuid.AsString() not in legacy]
    if len(edges) == 1 and edges[0].GetClass() == "PCB_SHAPE" and edges[0].GetShape() == pcbnew.SHAPE_T_RECT:
        rect = edges[0]
    elif edges:
        box = edges[0].GetBoundingBox()
        for e in edges[1:]:
            box.Merge(e.GetBoundingBox())
        if abs(pcbnew.ToMM(box.GetWidth()) - w) > 0.3 or abs(pcbnew.ToMM(box.GetHeight()) - h) > 0.3:
            report.append("WARNING: the board outline was edited by hand and is %.1f × %.1f mm; the jig now needs "
                          "%.1f × %.1f mm. Outline left as it is." % (pcbnew.ToMM(box.GetWidth()), pcbnew.ToMM(box.GetHeight()), w, h))
        return
    else:
        rect = pcbnew.PCB_SHAPE(board)
        rect.SetShape(pcbnew.SHAPE_T_RECT)
        rect.SetLayer(pcbnew.Edge_Cuts)
        rect.SetWidth(pcbnew.FromMM(0.1))
        board.Add(rect)
    rect.SetStart(P(0, 0))
    rect.SetEnd(P(w, h))


def generate(plan):
    """Returns (path, report lines)."""
    os.makedirs(plan["out_dir"], exist_ok=True)
    path = os.path.join(plan["out_dir"], plan["name"] + ".kicad_pcb")
    report = []
    # Library footprints are read before the board is opened: FootprintLoad can fail once a
    # board has been loaded in the same process. Each placement is a Duplicate() of these.
    lib, name = plan["pin"]["footprint"].split(":")
    pogo = pcbnew.FootprintLoad(os.path.join(LIB_DIR, lib + ".pretty"), name)
    # Swap the downloaded 3D model (wrong height) for the one made from the datasheet, copied
    # beside the board so the project stays self-contained.
    # Every catalogue pin's model goes along, because the library footprints point at
    # ${KIPRJMOD}/<MPN>.step: a pin added by hand in the editor then shows its model at once.
    for p in plan["catalogue"]:
        model = os.path.join(LIB_DIR, "pogo.3dshapes", p["mpn"] + ".step")
        if os.path.exists(model):
            shutil.copy(model, plan["out_dir"])
    _set_model(pogo, plan["pin"])
    # The downloaded footprints draw their courtyard as two crossed lines, which DRC rejects.
    for g in list(pogo.GraphicalItems()):
        if g.GetLayer() == pcbnew.F_CrtYd:
            _remove(pogo, g)
    ring = pcbnew.PCB_SHAPE(pogo)
    ring.SetShape(pcbnew.SHAPE_T_CIRCLE)
    ring.SetLayer(pcbnew.F_CrtYd)
    ring.SetWidth(pcbnew.FromMM(0.05))
    ring.SetCenter(pcbnew.VECTOR2I_MM(0, 0))
    ring.SetEnd(pcbnew.VECTOR2I_MM(plan["pin"]["pad_d"] / 2 + 0.2, 0))
    pogo.Add(ring)
    nut_model = None
    model = os.path.join(LIB_DIR, "hardware.3dshapes", plan["smtso"]["mpn"] + ".step")
    if os.path.exists(model):
        shutil.copy(model, plan["out_dir"])
        nut_model = pcbnew.FP_3DMODEL()
        nut_model.m_Filename = "${KIPRJMOD}/" + os.path.basename(model)
    header_pin = pcbnew.FootprintLoad(os.path.join(_kicad_footprints(), HEADER_LIB + ".pretty"), HEADER_FP)
    for g in header_pin.GraphicalItems():
        # The stock courtyard is wider than the pitch; pull it in so neighbours don't fail DRC.
        if g.GetLayer() == pcbnew.F_CrtYd and g.GetClass() == "PCB_SHAPE":
            g.SetStart(pcbnew.VECTOR2I_MM(-1.25, -1.25))
            g.SetEnd(pcbnew.VECTOR2I_MM(1.25, 1.25))

    if os.path.exists(path):
        board = pcbnew.LoadBoard(path)
        old, old_groups, old_headers = _find_existing(board)
        _keep_place(old, plan)
        report.append("updated " + path)
    else:
        board = pcbnew.NewBoard(path)
        old, old_groups, old_headers = {}, [], {}
        report.append("created " + path)
    netclass = board.GetDesignSettings().m_NetSettings.GetDefaultNetclass()
    if abs(pcbnew.ToMM(netclass.GetTrackWidth()) - KICAD_TRACK_W) < 1e-6:   # untouched: make the router start at 0.3
        netclass.SetTrackWidth(pcbnew.FromMM(TRACK_W))
    ds = board.GetDesignSettings()   # let the header labels through DRC
    ds.m_MinSilkTextHeight = min(ds.m_MinSilkTextHeight, pcbnew.FromMM(plan["header"]["label_size"]))
    ds.m_MinSilkTextThickness = min(ds.m_MinSilkTextThickness, pcbnew.FromMM(0.08))
    _lib_tables(plan["out_dir"])
    extra_fps = []
    plan["extra_pins"] = _extras(board, plan, report, extra_fps)
    have = {p["net"] for p in plan["header"]["pins"]}
    for e in plan["extra_pins"]:
        if e["net"] and e["net"] not in have:
            have.add(e["net"])
            plan["header"]["pins"].append(dict(label=config.header_label(e["ref"], e["net"].rsplit("/", 1)[-1]),
                                               net=e["net"], gnd=config.is_ground(e["net"])))
    nets = {}

    def net(name):
        if name not in nets:
            nets[name] = board.FindNet(name)
            if nets[name] is None:
                nets[name] = pcbnew.NETINFO_ITEM(board, name)
                board.Add(nets[name])
        return nets[name]

    def place(fp, u, v, net_name=None, locked=True, tag="managed"):
        fp.SetPosition(P(u, v))
        fp.SetField(FIELD, tag)
        fp.GetField(FIELD).SetVisible(False)
        if net_name:
            for pad in fp.Pads():
                if pad.GetAttribute() != pcbnew.PAD_ATTRIB_NPTH:
                    pad.SetNet(net(net_name))
        fp.SetLocked(locked)
        board.Add(fp)
        return fp

    _outline(board, plan, old, report)
    mechanical = [place(_holder_footprint(board, plan), 0, 0)]

    linked = []   # (footprint, kind, net) for the generated schematic sheet

    # Pogo pins. Each keeps the DUT's reference so the two boards cross-probe by name.
    for p in plan["pins"]:
        fp = pogo.Duplicate(False).Cast()
        fp.SetFPID(pcbnew.LIB_ID(lib, name))
        fp.SetReference(p["ref"])
        fp.SetValue(plan["pin"]["mpn"])
        fp.Reference().SetVisible(False)   # the holder covers this area; labels are at the header
        fp.Value().SetVisible(False)
        fp.SetField("LCSC Part", plan["pin"]["lcsc"])
        place(fp, p["u"], p["v"], p["net"])
        linked.append((fp, "pogo", p["net"]))

    # Nuts: plated for solder. One under a plated DUT hole is on that hole's net, because the screw
    # connects the two; the rest are mechanical only.
    for i, ((u, v), nut_net) in enumerate(zip(plan["nuts"], plan["nut_nets"]), 1):
        s = plan["smtso"]
        fp = _hole_footprint(board, s["mpn"], "N%d" % i, s["pad_d"], s["hole_d"], True)
        fp.SetAttributes(pcbnew.FP_SMD)
        fp.SetField("LCSC Part", s["lcsc"])
        fp.GetField("LCSC Part").SetVisible(False)
        if nut_model:
            fp.Models().push_back(nut_model)
        # Without a net, the name is the one KiCad gives an unconnected schematic pin, so the
        # board agrees with the schematic.
        place(fp, u, v, nut_net or "unconnected-(N%d-Pad1)" % i)
        linked.append((fp, "nut", nut_net))
        mechanical += [fp] if i == 1 else []
    for i, (u, v) in enumerate(plan["pegs"], 1):
        fp = _hole_footprint(board, "ToolingHole_%gmm" % plan["peg"]["hole_d"], "MH%d" % i,
                             plan["peg"]["hole_d"], plan["peg"]["hole_d"], False)
        fp.SetAttributes(pcbnew.FP_BOARD_ONLY | pcbnew.FP_EXCLUDE_FROM_BOM | pcbnew.FP_EXCLUDE_FROM_POS_FILES)
        place(fp, u, v)
        mechanical += [fp] if i == 1 else []
    _save_to_jig_lib(plan["out_dir"], mechanical)

    refs = [fp.GetReference() for fp in board.GetFootprints()]
    kept, added, dropped, headers = _header(plan, header_pin, old_headers, place, refs, report)
    # 2.54 mm grid through the header: the editor's grid origin sits on the first header pin.
    board.GetDesignSettings().SetGridOrigin(headers[0].GetPosition())
    linked = [(fp, "header", p["net"]) for fp, p in zip(headers, plan["header"]["pins"])] + linked

    # Schematic. Hand-placed pins get a symbol too, unless one the designer drew is already theirs.
    root, sheet, notes = sch_gen.root_ids(plan["out_dir"], plan["name"])
    report += notes
    ours = "/%s/" % sheet
    for fp, e in zip(extra_fps, plan["extra_pins"]):
        if not fp.GetPath().AsString() or fp.GetPath().AsString().startswith(ours):
            linked.append((fp, "pogo", e["net"]))
    items, seen = [], set()
    for fp, kind, net_name in linked:
        ref = fp.GetReference()
        if ref in seen:
            report.append("WARNING: two footprints are both %s; only the first gets a schematic symbol." % ref)
            continue
        seen.add(ref)
        fp.SetPath(pcbnew.KIID_PATH(ours + sch_gen.symbol_uuid(sheet, ref)))
        fp.SetSheetname("/%s/" % sch_gen.SHEET_NAME)
        fp.SetSheetfile(sch_gen.sheet_file(plan["name"]))
        if kind == "pogo" and not str(fp.GetFPID().GetLibNickname()):   # placed without a library name
            fp.SetFPID(pcbnew.LIB_ID("pogo", str(fp.GetFPID().GetLibItemName())))
        fields = {f: fp.GetFieldText(f) for f in ("LCSC Part", FIELD) if fp.HasField(f)}
        items.append(dict(kind=kind, ref=ref, value=fp.GetValue(), net=net_name, fields=fields,
                          footprint="%s:%s" % (fp.GetFPID().GetLibNickname(), fp.GetFPID().GetLibItemName())))
    report.append("schematic: " + sch_gen.write(plan["out_dir"], plan["name"], root, sheet, items))

    used = set(nets) | {n for n, fps in old_headers.items() if n} | {e["net"] for e in plan["extra_pins"]}
    stale = sorted({t.GetNetname() for t in board.GetTracks() if t.GetNetname() and t.GetNetname() not in used})
    if stale:
        report.append("WARNING: tracks remain on nets that no longer reach a pin: " + ", ".join(stale))
    report.append("%d pogo pins, %d nuts, %d tooling holes; header pins: %d kept where they were, %d added, %d removed" % (
        len(plan["pins"]), len(plan["nuts"]), len(plan["pegs"]), kept, added, len(dropped)))
    report.append("unrouted (route it in KiCad); grid origin is on the first header pin")
    # Removals go last: removing items in bulk leaves pcbnew's Python layer unable to hand back
    # typed objects, so nothing but the save may follow.
    for item in list(old.values()) + dropped:
        board.Remove(item)
    for g in old_groups:
        board.Remove(g)
    pcbnew.SaveBoard(path, board)
    return path, report, plan["extra_pins"]


def _header(plan, template, existing, place, refs, report):
    """One single-pin header per net, each carrying its label, so pins can be re-ordered by hand.

    Pins already on the board stay exactly where they are. New ones take the first free slot of
    their bank (one 1- or 2-row strip along a jig edge), or of any bank once theirs is full. New pins are numbered past every J on the board (the designer's
    connectors included). Returns (kept, added, footprints to remove, header footprints in pin order).
    """
    hdr, pins = plan["header"], plan["header"]["pins"]

    def bank_slots(bank):
        """(slots on the board, slots past the end of the edge) of a bank as (u, v, label side, vertical);
        side is -1 / +1 across the strip. The centred default columns come first, then what is left of the edge."""
        rows, edge, strip, cols = bank["rows"], bank["edge"], bank["strip"], hdr["cols"]
        vertical, outer_is_low = edge in ("left", "right"), edge in ("left", "top")
        a0, a1 = (strip[1], strip[3]) if vertical else (strip[0], strip[2])
        c0, c1 = (strip[0], strip[2]) if vertical else (strip[1], strip[3])
        start = (a0 + a1) / 2 - PITCH * (cols - 1) / 2
        for fps in existing.values():   # stay on the pitch of the pins already there
            pos = fps[0].GetPosition()
            at = pcbnew.ToMM(pos.y) - ORIGIN[1] if vertical else pcbnew.ToMM(pos.x) - ORIGIN[0]
            start += (at - start + PITCH / 2) % PITCH - PITCH / 2
            break
        # Across the strip: a single row hugs the outer side with labels on the holder side;
        # two rows sit in the middle with a label column on each side.
        base = ((c0 + 2.27) if outer_is_low else (c1 - 2.27)) if rows == 1 else (c0 + c1) / 2 - PITCH / 2
        room = int((a1 - a0) / PITCH) + 1
        on, off = [], []
        for col in list(range(cols + room)) + list(range(-1, -room, -1)) + list(range(cols + room, cols + room + len(pins))):
            along = start + PITCH * col
            for row in range(rows):
                across = base + PITCH * row
                side = (1 if outer_is_low else -1) if rows == 1 else (-1 if row == 0 else 1)
                (on if a0 + 1.0 <= along <= a1 - 1.0 else off).append(
                    ((across, along) if vertical else (along, across)) + (side, vertical))
        return on, off

    slots = [bank_slots(b) for b in hdr["banks"]]
    spilled = []

    def free_slot(bank):
        order = ([slots[bank]] if bank is not None else []) + slots
        for s in [s for on, _ in order for s in on] + [s for _, off in order for s in off]:
            if not any(abs(s[0] - u) < 1.0 and abs(s[1] - v) < 1.0 for u, v in taken):
                if any(s in off for _, off in slots):
                    spilled.append(s)
                return s
        raise RuntimeError("no free header slot")

    pool = {n: list(fps) for n, fps in existing.items()}
    keep = [pool[p["net"]].pop(0) if pool.get(p["net"]) else None for p in pins]
    dropped = [fp for fps in pool.values() for fp in fps]
    taken = [(pcbnew.ToMM(fp.GetPosition().x) - ORIGIN[0], pcbnew.ToMM(fp.GetPosition().y) - ORIGIN[1])
             for fp in keep if fp is not None]
    numbers = [int(r[1:]) for r in refs if r[:1] == "J" and r[1:].isdigit()]
    next_ref, placed = max(numbers + [0]) + 1, []

    for p, fp in zip(pins, keep):
        if fp is None:
            u, v, side, vertical = free_slot(p.get("bank"))
            taken.append((u, v))
            fp = template.Duplicate(False).Cast()
            fp.SetFPID(pcbnew.LIB_ID(HEADER_LIB, HEADER_FP))
            fp.SetReference("J%d" % next_ref)
            next_ref += 1
            fp.Reference().SetVisible(False)
            _dress_header(fp, p)
            place(fp, u, v, p["net"], locked=False, tag="header")
            # The label is the footprint's value, on silkscreen, so it travels with the pin. It is
            # justified toward the pin, so a long name runs away from the pad instead of over it.
            val = fp.Value()
            val.SetLayer(pcbnew.F_SilkS)
            val.SetVisible(True)
            val.SetTextSize(pcbnew.VECTOR2I_MM(hdr["label_size"], hdr["label_size"]))
            val.SetTextThickness(pcbnew.FromMM(hdr["label_thickness"]))
            val.SetVertJustify(pcbnew.GR_TEXT_V_ALIGN_CENTER)
            if vertical:
                val.SetTextAngleDegrees(0)
                val.SetHorizJustify(pcbnew.GR_TEXT_H_ALIGN_LEFT if side > 0 else pcbnew.GR_TEXT_H_ALIGN_RIGHT)
                val.SetPosition(P(u + side * LABEL_GAP, v))
            else:   # text turned to read bottom-to-top; its start is its lower end
                val.SetTextAngleDegrees(90)
                val.SetHorizJustify(pcbnew.GR_TEXT_H_ALIGN_RIGHT if side > 0 else pcbnew.GR_TEXT_H_ALIGN_LEFT)
                val.SetPosition(P(u, v + side * LABEL_GAP))
        else:
            _dress_header(fp, p)
        placed.append(fp)
    hb, (w, h) = plan["holder"], plan["size"]
    lost = [fp.GetReference() for fp, (u, v) in zip([k for k in keep if k is not None], taken)
            if hb[0] < u < hb[2] and hb[1] < v < hb[3] or not (0 < u < w and 0 < v < h)]
    if spilled:
        report.append("WARNING: %d header pin(s) did not fit along the edge and hang off the board. Use more rows or a second "
                      "edge." % len(spilled))
    if lost:
        report.append("WARNING: %d header pin(s) kept from the last build are now under the holder or off the board: %s. Move "
                      "them, or delete them and build again to have them laid out afresh." % (
                          len(lost), ", ".join(lost[:8]) + ("…" if len(lost) > 8 else "")))
    kept = sum(k is not None for k in keep)
    return kept, len(pins) - kept, dropped, placed


if __name__ == "__main__":
    import json
    import sys

    plan = json.load(open(sys.argv[1]))
    _, lines, plan["extra_pins"] = generate(plan)
    json.dump(plan, open(sys.argv[1], "w"), indent=1)   # the holder step reads the hand-placed pins from here
    print("\n".join(lines), flush=True)
    os._exit(0)   # skip teardown: swig complains about every item in _REMOVED

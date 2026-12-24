"""The jig's schematic, so parts added to the jig (buttons, sensors) can be drawn as a circuit.

Two sheets:

  <name>.kicad_sch            root sheet, written once and then the designer's. It holds a sheet
                              symbol for the generated sheet and whatever the designer adds.
  <name>-generated.kicad_sch  rewritten by every build: a symbol for each pogo pin, header pin
                              and nut on the jig board, with a global label on every pin, named
                              exactly as the board's net.

The designer reaches a jig net by placing a global label of the same name on the root sheet.
Symbol UUIDs are derived from the reference, and each footprint's path is set to its symbol, so
"Update PCB from Schematic" matches the generated footprints instead of replacing them.

Plain text, no KiCad import: runs anywhere.
"""
import itertools
import os
import uuid

from . import sexpr
from .sexpr import Q

VERSION = 20260306        # KiCad 10.0
SHEET_NAME = "Generated"
SYMBOL_DIRS = ("/usr/share/kicad/symbols", "/usr/local/share/kicad/symbols",
               "/Applications/KiCad/KiCad.app/Contents/SharedSupport/symbols")
LIB = {"pogo": "Connector:TestPoint", "header": "Connector_Generic:Conn_01x01", "nut": "Mechanical:MountingHole_Pad"}
# Where each symbol's pin meets the sheet, relative to the symbol, sheet coordinates (y down).
PIN = {"pogo": (0.0, 0.0), "header": (-5.08, 0.0), "nut": (0.0, 2.54)}
# Reference text beside each symbol (dx, dy, justify); values are hidden, the labels say it all.
REF_AT = {"pogo": (1.905, -3.302, "left"), "header": (2.54, 0.0, "left"), "nut": (2.54, -1.27, "left")}
ROW = 7.62                # rows sit on a 1.27 mm grid so labels land exactly on pins
NS = uuid.UUID("5d0c1f8e-7a43-4c1e-9a55-3f2b8f2c9e10")


def sheet_file(name):
    return name + "-generated.kicad_sch"


def _symbol_dirs():
    env = os.environ.get("KICAD10_SYMBOL_DIR") or os.environ.get("KICAD_SYMBOL_DIR")
    return [d for d in ((env,) if env else ()) + SYMBOL_DIRS if os.path.isdir(d)]


def _lib_symbol(lib_id):
    lib, name = lib_id.split(":")
    for d in _symbol_dirs():
        path = os.path.join(d, lib + ".kicad_sym")
        if os.path.exists(path):
            for s in sexpr.find(sexpr.loads(open(path).read()), "symbol"):
                if s[1] == name:
                    return ["symbol", Q(lib_id)] + s[2:]
    raise RuntimeError("KiCad symbol %s not found; set KICAD10_SYMBOL_DIR." % lib_id)


def _font(*extra):
    return ["effects", ["font", ["size", 1.27, 1.27]]] + list(extra)


def _prop(key, value, at, hide=False, justify=None):
    p = ["property", Q(key), Q(value), ["at", at[0], at[1], 0], ["show_name", "no"], ["do_not_autoplace", "no"]]
    if hide:
        p.append(["hide", "yes"])
    p.append(_font(*([["justify", justify]] if justify else [])))
    return p


def _uuid(*parts):
    return Q(str(uuid.uuid5(NS, "/".join(parts))))


def _r(v):
    return round(v, 4)


def root_ids(out_dir, name):
    """(root uuid, generated-sheet uuid, notes). Writes the root sheet if there is none yet."""
    path = os.path.join(out_dir, name + ".kicad_sch")
    root, sheet = str(_uuid(name, "root")), str(_uuid(name, "sheet"))
    if not os.path.exists(path):
        open(path, "w").write(_root_sheet(name, root, sheet))
        return root, sheet, ["created " + path]
    tree = sexpr.loads(open(path).read())
    root = str(sexpr.first(tree, "uuid")[1])
    for s in sexpr.find(tree, "sheet"):
        props = {p[1]: p[2] for p in sexpr.find(s, "property")}
        if props.get("Sheetfile") == sheet_file(name):
            return root, str(sexpr.first(s, "uuid")[1]), []
    return root, sheet, ["WARNING: the root sheet no longer contains the generated sheet (%s); add it back as a "
                         "hierarchical sheet, or the generated symbols aren't part of the schematic." % sheet_file(name)]


def _root_sheet(name, root, sheet):
    note = ("Jig for %s. The \"%s\" sheet is rewritten by every testjigulator build: don't edit it.\n"
            "Add your own parts on this sheet. To reach a jig net, place a global label named exactly as\n"
            "on the generated sheet (the header labels are test point/net, e.g. TP1/PWR; the net is PWR).\n"
            "Then Tools > Update PCB from Schematic.") % (name[:-4] if name.endswith("-jig") else name, SHEET_NAME)
    tree = ["kicad_sch", ["version", VERSION], ["generator", Q("testjigulator")], ["generator_version", Q("10.0")],
            ["uuid", Q(root)], ["paper", Q("A4")], ["lib_symbols"],
            ["text", Q(note), ["exclude_from_sim", "no"], ["at", 25.4, 30.48, 0], _font(["justify", "left"]),
             ["uuid", _uuid(name, "note")]],
            ["sheet", ["at", 25.4, 50.8], ["size", 40.64, 12.7], ["exclude_from_sim", "no"], ["in_bom", "yes"],
             ["on_board", "yes"], ["dnp", "no"], ["fields_autoplaced", "yes"],
             ["stroke", ["width", 0.1524], ["type", "solid"]], ["fill", ["color", 0, 0, 0, 0.0]],
             ["uuid", Q(sheet)],
             _prop("Sheetname", SHEET_NAME, (25.4, 50.0884), justify="left bottom"),
             _prop("Sheetfile", sheet_file(name), (25.4, 64.0846), justify="left top"),
             ["instances", ["project", Q(name), ["path", Q("/" + root), ["page", Q("2")]]]]],
            ["sheet_instances", ["path", Q("/"), ["page", Q("1")]]],
            ["embedded_fonts", "no"]]
    return sexpr.dumps(tree) + "\n"


def symbol_uuid(sheet, ref):
    return str(uuid.uuid5(uuid.UUID(sheet), ref))


def write(out_dir, name, root, sheet, items):
    """Rewrite the generated sheet. items: [{kind (pogo/header/nut), ref, value, footprint, net, fields}],
    in the order they should be drawn; a header and a pogo pin on its net share a row."""
    libs = {k: _lib_symbol(v) for k, v in LIB.items()}
    nets = []                     # [(net, [items])]
    by_net = {}
    for it in items:
        if it["kind"] == "nut" or not it["net"]:
            continue
        if it["net"] not in by_net:
            by_net[it["net"]] = []
            nets.append((it["net"], by_net[it["net"]]))
        by_net[it["net"]].append(it)
    nuts = [it for it in items if it["kind"] == "nut" or not it["net"]]

    # One header and one pogo pin per row, so a net with many (ground) can't run into the next column.
    rows = []
    for net, its in nets:
        pair = [[it for it in its if (it["kind"] == "header") == want] for want in (True, False)]
        rows += [(net, [it for it in both if it]) for both in itertools.zip_longest(*pair)]
    paper, per_col = next(((p, n) for p, n, cols in (("A4", 20, 1), ("A3", 32, 3), ("A2", 46, 4)) if len(rows) <= n * cols), ("A1", 68))
    body = []

    def place(it, x, y):
        kind = it["kind"]
        lib = libs[kind]
        dx, dy, just = REF_AT[kind]
        sym_id = symbol_uuid(sheet, it["ref"])
        sym = ["symbol", ["lib_id", Q(LIB[kind])], ["at", _r(x), _r(y), 0], ["unit", 1], ["body_style", 1],
               ["exclude_from_sim", "no"], ["in_bom", "yes"], ["on_board", "yes"], ["in_pos_files", "yes"],
               ["dnp", "no"], ["uuid", Q(sym_id)]]
        sym.append(_prop("Reference", it["ref"], (_r(x + dx), _r(y + dy)), justify=just))
        for key, value in [("Value", it["value"]), ("Footprint", it["footprint"]), ("Datasheet", ""),
                           ("Description", "")] + list(it["fields"].items()):
            sym.append(_prop(key, value, (_r(x), _r(y)), hide=True))
        sym.append(["pin", Q("1"), ["uuid", _uuid(sym_id, "pin1")]])
        sym.append(["instances", ["project", Q(name), ["path", Q("/%s/%s" % (root, sheet)),
                                                       ["reference", Q(it["ref"])], ["unit", 1]]]])
        body.append(sym)
        return x + PIN[kind][0], y + PIN[kind][1]

    def label(net, x, y, left):
        body.append(["global_label", Q(net), ["shape", "passive"], ["at", _r(x), _r(y), 180 if left else 0],
                     ["fields_autoplaced", "yes"], _font(["justify", "right" if left else "left"]),
                     ["uuid", _uuid(sheet, "label", net, str(x), str(y))],
                     _prop("Intersheetrefs", "${INTERSHEET_REFS}", (_r(x), _r(y)), hide=True)])

    # Each row: global label, header pin, then the pogo pins on that net with their own labels.
    for i, (net, its) in enumerate(rows):
        x0, y = 63.5 + (i // per_col) * 127.0, 30.48 + (i % per_col) * ROW
        headers = [it for it in its if it["kind"] == "header"]
        pogos = [it for it in its if it["kind"] != "header"]
        x = x0
        for it in headers:
            px, py = place(it, x, y)
            label(net, px, py, left=True)
            x += 30.48
        x = x - 30.48 + 12.7
        for it in pogos:
            px, py = place(it, x, y)
            label(net, px, py, left=False)
            x += 40.64
    y = 30.48 + min(len(rows), per_col) * ROW + 7.62
    for i, it in enumerate(nuts):
        px, py = place(it, 63.5 + i * 25.4, y)
        if it["net"]:               # joined to a DUT hole by its screw
            label(it["net"], px, py, left=False)
            continue
        body.append(["no_connect", ["at", _r(px), _r(py)], ["uuid", _uuid(sheet, "nc", it["ref"])]])

    note = ["text", Q("Generated by testjigulator; rewritten by every build. Add parts on the root sheet."),
            ["exclude_from_sim", "no"], ["at", 25.4, 17.78, 0], _font(["justify", "left"]),
            ["uuid", _uuid(sheet, "note")]]
    tree = ["kicad_sch", ["version", VERSION], ["generator", Q("testjigulator")], ["generator_version", Q("10.0")],
            ["uuid", _uuid(sheet, "file")], ["paper", Q(paper)], ["lib_symbols"] + list(libs.values()), note] + body + [
           ["embedded_fonts", "no"]]
    path = os.path.join(out_dir, sheet_file(name))
    open(path, "w").write(sexpr.dumps(tree) + "\n")
    return path

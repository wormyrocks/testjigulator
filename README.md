# testjigulator

Generates a pogo-pin test jig from a KiCad board:

- a **jig PCB** (KiCad) with pogo pins under the chosen test points, broken out to a 2.54 mm header;
- a **3D-printed holder** (FreeCAD) that sheathes the pins, nests the board under test (DUT) and
  leaves only the pin travel standing proud;
- optionally a **screw-down lid** that presses the DUT onto the pins.

SMTSO-M3-1.5ET nuts (LCSC C2915632, 1.5 mm tall) soldered to the jig PCB locate the holder; M3 screws
through the holder (and lid) clamp it. A DUT with its own mounting holes can be
[screwed straight down](#screwing-the-dut-down-through-its-own-holes) instead.

## Workflow

```
python3 -m testjigulator preflight path/to/board.kicad_pcb   # GUI: decide once, save
python3 -m testjigulator check     path/to/board.kicad_pcb   # what changed since the last save?
python3 -m testjigulator build     path/to/board.kicad_pcb   # jig PCB + holder + fit check
```

Run these from the repository root (or `pip install -e .` and use the `testjigulator` command).

1. **preflight** opens the board and asks which `TP*` points get a pin, which side is probed, which
   pin to use, which parts are absent at test time, where the nuts go, how the header is laid out
   and what print tolerances to use. Click a test point to use or skip it; drag a nut to move it.
   The map, the stack section and the issue list update as you go. Save writes
   `board.jig.json` next to the board (`--config` puts it elsewhere).
2. **check** re-reads the board and reports new, moved, renamed or removed test points and any
   errors. It exits 0 only when nothing changed and nothing is wrong, so it can gate a script.
3. **build** refuses to run while there are errors or undecided test points. Otherwise it writes
   `board-jig/` next to the config:

   | File | What it is |
   |---|---|
   | `board-jig.kicad_pcb` (+ `.kicad_pro`) | Jig board: pins, nuts, tooling holes, header, labels, holder footprint. **Unrouted.** |
   | `board-jig.kicad_sch` | Root schematic sheet: written once, then yours. Add buttons, sensors and so on here. |
   | `board-jig-generated.kicad_sch` | Generated sheet: a symbol per pogo pin, header pin and nut. Rewritten by every build. |
   | `jig.pretty/`, `fp-lib-table`, `sym-lib-table` | This jig's nut, tooling hole and holder footprints; library tables for them and for `pogo`. |
   | `board-jig-holder.step` / `.stl` | The holder, for printing. |
   | `board-jig-lid.step` / `.stl` | The lid, if hold-down is set to the screw-down lid. |
   | `board-jig.FCStd` | Holder, lid, jig PCB, pins and the DUT in place, for a look in FreeCAD. |
   | `board-jig.plan.json` | Every position and size the two generators used. |

   It ends with a hardware list and a fit check of the printed parts against the DUT's real 3D
   geometry. Any overlap is an error and a non-zero exit.

The printed holder appears on the jig board as its own footprint, `HOLDER1`: the DUT's outline
and drill holes as a silkscreen shadow (0.15 mm edge, 0.10 mm drills), the holder's outer boundary
on `User.1`, and the holder STEP as its 3D model at 30 % transparency (plus the lid, if there is
one). The model is referenced as `${KIPRJMOD}/board-jig-holder.step`, so it follows each rebuild.
The footprint's type is "unspecified", so KiCad's 3D viewer only draws the holder when models of
unspecified-type footprints are switched on in its appearance panel.

### Screwing the DUT down through its own holes

In the **DUT's schematic**, give the mounting hole's symbol a field:

| Field name | Value |
|---|---|
| `Jig` | `screw` |

(Symbol properties → add a field; hide it if you like. Case doesn't matter.) The jig then gets an
SMTSO-M3 nut right under that hole, and an M3 screw goes through the DUT and the holder into it.

- The schematic is read directly from the saved files (`<board>.kicad_sch` and its sub-sheets), so
  the mark counts at once. Update PCB from Schematic also carries the field onto the footprint, which is
  what is used if the board has no schematic beside it. Where they differ, the schematic wins.
- The hole must be at least 3.0 mm. `check` also reports a marked symbol with no hole on the board, a pin
  or part too close to the nut, a part under the screw head, and any other value of the field.
- With two or more marked holes the corner nuts are left out, which makes the holder and jig PCB
  smaller. They stay if hold-down is set to the lid, which needs screws of its own; "Put nuts at the holder
  corners" in preflight adds them anyway. With no room beside the DUT, the two tooling pegs go under it.
- **The nut is live.** The screw joins a plated hole to the nut, so the nut's pad is put on that
  hole's net (`GND`, usually) if a pin already brings that net to the jig.

### Leaving the holder open for a cable

Draw a closed shape on the **DUT board's `User.Eco1`** layer, in the PCB editor. The holder, and the lid if there
is one, are left open inside it, all the way from the jig PCB up. Start it a little inside the board edge at the
connector and run it out past the holder; make it as wide as the cable's plug (a USB-C overmold is up to 12.35 mm wide).

- Rectangles, circles and polygons work, and so do lines and arcs joined end to end. The centre of the line is the
  boundary; width and dash style don't matter. Shapes inside footprints are not read.
- There is no height to give: a plug is usually taller than the holder wall and reaches below the board, so a full-height
  opening is what it needs. The jig PCB itself is not cut.
- `check` lists every cutout, and complains about lines that don't close, a shape that misses the holder, and one that runs
  into a pin, a nut or the header.
- If the board uses `User.Eco1` for something else, turn this off in preflight (`"cutouts": false`).

### The header, and boards with many test points

"Rows per edge" is 1 to 8 or automatic (the fewest that fit); "Jig edge" is one edge, or left and right,
or top and bottom. More than two rows become several standard 1- or 2-row headers side by side,
each row with its own label column. In the config: `"header": {"rows": "auto", "edge": "left+right", ...}`.
A header that is still too long is a warning that says how many rows it needs.

Pin order "by position" sends each test point to the nearer of two edges and keeps neighbours together, which is
the easiest to route. By reference or label, one header fills up after another.

Because a rebuild never moves header pins, changing rows or edge on an existing jig board only affects
*new* pins. To lay the header out afresh, delete the header pins (or the whole jig board) and build again.

### Editing the jig board afterwards

Route the board in KiCad as usual. Nothing is grouped; every generated item is an ordinary
footprint with a hidden `Jig` field that tells a rebuild what to do with it:

- **Pogo pins, nuts, tooling holes, holder** (`Jig=managed`, locked) are replaced on every build,
  so they always match the DUT. The DUT keeps its place on the sheet: a header strip that gets wider grows
  outward.
- **Header pins** (`Jig=header`) are one single-pin 2.54 mm header per net: a bare pad (the stock
  silkscreen box and pin-1 mark are stripped), square for ground nets and round for the rest. The
  label is the footprint's value on the silkscreen in 0.6 mm text, as test point reference then
  label (`TP1/PWR`). A rebuild rewrites the label text and pad shape but not the position. Move, rotate and re-order them
  freely: a rebuild leaves each one exactly where it is, adds a pin in the first free default
  slot for any new net, and removes the pin of a net that is gone. The "pin order" chosen in
  preflight only sets where pins start out.
- **The board outline** is redrawn only while it is still the single generated rectangle. Once
  you change it, it is yours; a build warns if the jig has outgrown it.

Your tracks, zones and anything else you add are left alone; nets are matched by name, so routing
stays attached when a test point only moves. SMTSO nuts beside the DUT carry no signal (each is on the
`unconnected-(N1-Pad1)` net KiCad gives an unconnected schematic pin); one under a DUT hole is on that hole's net. Close the jig project in
KiCad before rebuilding, or KiCad will overwrite the new files when you next save.

**Adding circuitry (buttons, sensors, LEDs).** The jig is a KiCad project with a schematic. The
`Generated` sheet holds a symbol for every pogo pin, header pin and nut, each pin carrying a global
label named exactly as its net on the board (`PWR`, `V_{PRINTER_BOOST}`, `GND`). It is rewritten
by every build, so don't edit it. Draw your parts on the root sheet, connect them to jig nets
with global labels of the same names, then run Tools → Update PCB from Schematic. The generated
symbols share UUIDs with their footprints, so the update matches them instead of replacing
them, and the holder and tooling holes are board-only footprints it ignores. "Delete footprints
with no symbols" is therefore safe. Rebuilds keep your parts, their nets and their tracks, since
they carry no `Jig` field. New header pins are numbered past every `J` on the board, so they
don't collide with your connectors. `kicad-cli pcb drc --schematic-parity board-jig.kicad_pcb`
reports any difference between the two, as an update would see it.

**Adding a pogo pin by hand.** To probe something preflight doesn't offer (a connector shell, a
part's lead, a spot that needs a taller or shorter pin), place a footprint from the `pogo` library
on the jig board, give its pad a net, save, and run `build` again. Or draw it on the root sheet
(a `pogo` symbol, or any symbol with a `pogo` footprint) and update the board from the schematic;
either way the build treats it the same. A pin placed on the board alone gets a symbol on the
generated sheet at the next build. The jig project carries a
library table entry for `pogo`, so it is in the footprint chooser. The catalogue footprints
point their 3D model at `${KIPRJMOD}/<MPN>.step`, and every build copies all catalogue models
beside the board, so the pin shows at its true height as soon as it is placed. Any footprint whose type is in
`pins.json` and that has no `Jig` field counts as hand-placed: the build leaves it alone, cuts a
bore of that pin's diameter right through the holder at its position, adds a header pin for its
net if there isn't one, and lists it in the report with the height its tip works at, next to the
board seat height, so you can check it reaches what you meant it to. Nothing is added to the
jig config; the jig board is the record. Don't make one by duplicating a generated pin: the copy
carries `Jig=managed` and the next build removes it. Positions are in jig-board coordinates, so
use the DUT shadow on the silkscreen to aim.

**Track width.** The default net class is set to 0.3 mm, so the router starts there. A build only
changes it while it is still KiCad's 0.2 mm default.

**Grid.** The board's grid origin is set on the first header pin, so a 2.54 mm grid runs through
the header. The grid *size* is a KiCad editor preference, not something a board file can carry:
pick 2.54 mm (100 mil) in the PCB editor's grid menu once.

DRC on a fresh jig board reports the unrouted nets plus a set of expected warnings: the DUT shadow
crosses pads, and the pogo and header footprints differ from their library copies (courtyard,
3D model, stripped silkscreen). ERC on the schematic is clean. The
board's minimum silkscreen text height is lowered to the label size.

### The first read is slow

The first `preflight`/`check`/`build` of a board (and the first after each edit to it) takes about
20 s: the DUT is exported to STEP and measured in FreeCAD. The result is cached in
`~/.cache/testjigulator`. `--refresh` forces a re-read.

## Setup

Needs KiCad 9 or 10 (developed on 10.0), FreeCAD 1.0 or 1.1, and Python 3.9+ with PyQt6 for the GUI.
[easyeda2kicad](https://github.com/uPesy/easyeda2kicad.py) is only needed to add pins to the catalogue.

Three external pieces are located automatically and can each be overridden with an environment variable:

| Piece | Used for | Override |
|---|---|---|
| A Python that can `import pcbnew` | reading the DUT, writing the jig board | `TESTJIG_KICAD_PYTHON` |
| `kicad-cli` | STEP export of the DUT | `TESTJIG_KICAD_CLI` |
| FreeCAD's headless command | measuring parts, building the holder | `TESTJIG_FREECAD` |

### Linux

```
sudo apt install kicad            # brings kicad-cli and python3-pcbnew for the system python3
pip install --user PyQt6          # Debian/Ubuntu's PySide6 package is incomplete; use PyQt6
```

FreeCAD: any `freecadcmd` on `PATH` works, as does an AppImage at `~/AppImages/FreeCAD*.AppImage`
(it is run as `<AppImage> freecadcmd`). Run testjigulator with the **system** `python3`, since
that is the one with `pcbnew`. In a virtualenv, set `TESTJIG_KICAD_PYTHON=/usr/bin/python3`.

### macOS

Not yet run on a Mac; this is what the code expects, and where I'd look first if it doesn't work.

1. Install KiCad and FreeCAD into `/Applications` (the standard `.dmg` installs, or
   `brew install --cask kicad freecad`).
2. Make an environment for the GUI. KiCad's own Python has `pcbnew` but no Qt, and your Python
   has Qt but no `pcbnew`, so the tool runs the GUI in yours and calls KiCad's as a subprocess:

   ```
   cd testjigulator
   python3 -m venv .venv && source .venv/bin/activate
   pip install -e .          # pulls in PyQt6
   ```
3. Check the three pieces resolve:

   ```
   /Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3 -c "import pcbnew; print(pcbnew.Version())"
   /Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli version
   /Applications/FreeCAD.app/Contents/Resources/bin/freecadcmd -c "import FreeCAD; print(FreeCAD.Version()[:3])"
   ```

   Those are the paths the tool tries. If yours differ (a renamed app, a nightly, an older
   FreeCAD that only has `Contents/MacOS/FreeCADCmd`), point the tool at them:

   ```
   export TESTJIG_KICAD_PYTHON=/path/to/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3
   export TESTJIG_KICAD_CLI=/path/to/KiCad.app/Contents/MacOS/kicad-cli
   export TESTJIG_FREECAD=/path/to/FreeCAD.app/Contents/Resources/bin/freecadcmd
   ```

Things that may bite on a Mac:

- **Gatekeeper.** Open KiCad and FreeCAD once from Finder before the first run, or the
  command-line binaries inside the app bundles can be blocked.
- **Stock footprints.** The header comes from KiCad's `Connector_PinHeader_2.54mm` library, looked
  for in `KiCad.app/Contents/SharedSupport/footprints`. If the libraries live elsewhere, set
  `KICAD10_FOOTPRINT_DIR` to the folder that contains the `.pretty` directories.
- **3D models.** Part heights and pockets come from the DUT's 3D models. Parts whose models don't
  resolve on this machine (a `${VAR}` path that isn't defined, a library that wasn't copied over)
  are invisible to the tool: no pocket, no clearance check. Open the DUT's 3D viewer in KiCad and
  confirm the parts are there. `kicad-cli` prints the models it couldn't find; run the export by
  hand to see them: `kicad-cli pcb export step --subst-models -o /tmp/dut.step board.kicad_pcb`.
- **Apple Silicon.** Use native arm64 builds of both apps. The venv Python does not need to match
  KiCad's Python version; they only exchange JSON.
- **KiCad's Python version.** The modules that run under it (`dut.py`, `kicad_gen.py`) stick to
  Python 3.9 syntax and the standard library.

## Pins

`testjigulator/pins.json` is the catalogue. Dimensions come from the manufacturer drawings in
`context/`, not from the downloaded STEP models (those sit the pin too high). One pin type per jig.

| LCSC | Part | Body | Working height | Mount | Min. pitch |
|---|---|---|---|---|---|
| C5157236 | YZP0265-12060-01 | Ø1.2, no flange | 4.3 mm | through-hole | 1.7 mm |
| C5157308 | YZ157015035P-01 | Ø2.0 flange | 2.2 mm | SMD + peg | 2.5 mm |
| C5157269 | YZ227415084P-01 | Ø2.0 flange | 6.0 mm | SMD + peg | 2.4 mm |
| C5157388 | YZR0154-15039-02 | Ø1.5 flange | 3.1 mm | SMD, no peg | 1.8 mm |

"Automatic" picks the shortest pin whose working height clears the tallest part on the probed side.
C5157388 is marked `"auto": false`: choose it in preflight or place it by hand, but "Automatic"
skips it. C5157421 (YZ203115028R-03, Ø2.0, 2.1 mm, no peg) is in the library for hand placement only.

`lib/pogo.pretty` holds only footprints that have an entry here, so every footprint in the
library has a working 3D model and gets a bore.

To add a pin: fetch its footprint into `lib/` and its datasheet from LCSC, add an entry to
`pins.json` with the drawing's dimensions, set the footprint's `(model ...)` path to
`${KIPRJMOD}/<MPN>.step`, then regenerate the 3D models (last command). The
jig board uses these generated models (`lib/pogo.3dshapes/<MPN>.step`, copied beside the board),
not the downloaded ones. `models_only` in `pins.json` holds pins that get a model but aren't
offered by the generator.

```
easyeda2kicad --full --lcsc_id=C5157236 --output lib/pogo --overwrite
curl -L -A Mozilla/5.0 -o context/C5157236.pdf https://datasheet.lcsc.com/lcsc/C5157236.pdf
freecadcmd -c "exec(open('testjigulator/pin_models_fc.py').read())"   # from the repo root
```

## How the jig is laid out

- **Frame.** The DUT lies on the holder with its probed face down, so probing the front mirrors
  the DUT left-to-right on the jig. The header edge you pick in preflight is as drawn in the
  preflight map; on the physical jig seen from above, left and right swap when probing the front.
- **Seat height** is the pin's working height. The DUT bottoms out on the holder just before the
  pin reaches its limit, so the springs set the contact force and the plastic takes the load.
- **Pockets** follow each part's plan-view outline (convex hull) plus clearance, as deep as the
  part. Parts closer than 1 mm share a pocket so no thin ribs are left. Far-side parts that
  overhang the board edge notch the nest lip.
- **Board thickness** is read from the DUT, not assumed to be 1.6 mm, and sets the screw lengths, the lid's
  reach and the fit check. If the thickness setting disagrees with the stackup, the stackup is used, with a warning.
- **Bores** closer than the minimum wall are joined into a slot.
- **Registration.** Nut bodies fit bores in the holder; two printed pegs on the holder underside
  drop into 3.0 mm holes in the jig PCB, beside the DUT or, if the holder has no margin there, under it.
- **Lid.** A plate on the holder top, open in the middle, pressing a rim just inside the board
  edge, with through-pockets for far-side parts under the rim. It uses the same screws and nuts.

## Known limits

- The jig board is not routed, and the SMTSO-M3-1.5ET footprint (6.2 mm pad, 4.22 mm plated hole)
  is generated from the datasheet table in `context/smtso.pdf`, not taken from LCSC.
- The nut is only 1.5 mm tall, so that is all the holder has to locate on; the two tooling pegs
  share the job. The screw length in the hardware list is the longest stock M3 that stays inside
  the jig PCB while keeping at least 2 mm of thread in the nut.
- Part names are guessed by overlap with footprints, because the STEP export doesn't label
  solids. A solid can be listed under a neighbour's reference in "parts not fitted".
- The nest lip runs across connectors that end flush with the board edge (a mid-mount USB socket), so a cable
  can't be plugged in unless you draw a cutout there. Only parts that overhang the edge get an opening by themselves.
- Only the board's outer outline is used; internal cutouts are ignored.
- No thin-wall scan of the printed parts. The fit check finds overlaps, not fragile features.
- One probed side per jig. The config stores the side so a double-sided jig can be added.
- Parts drawn entirely outside the board outline are treated as not on the board.

## Files

| File | Role |
|---|---|
| `testjigulator/dut.py` | Reads the DUT (pcbnew) and measures its parts (kicad-cli + FreeCAD); cached. |
| `testjigulator/config.py` | Config schema and defaults, change detection, all checks. |
| `testjigulator/preflight.py` | The GUI. |
| `testjigulator/plan.py` | Config + DUT → positions and sizes in the jig frame. |
| `testjigulator/kicad_gen.py` | Plan → jig board (runs under KiCad's Python). |
| `testjigulator/sch_gen.py` | Jig board → schematic sheets (plain text; `sexpr.py` reads and writes KiCad files). |
| `testjigulator/holder_fc.py` | Plan → holder and lid, plus the fit check (runs inside FreeCAD). |
| `testjigulator/pin_models_fc.py` | Pin catalogue → STEP models (runs inside FreeCAD). |
| `testjigulator/pins.json` | Pin catalogue. |
| `lib/pogo.*` | Pogo footprints, symbols and 3D models from easyeda2kicad. |
| `context/` | Datasheets and reference models. |

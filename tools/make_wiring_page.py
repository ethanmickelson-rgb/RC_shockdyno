#!/usr/bin/env python3
"""Builds docs/wiring.html: the two ESP32 wiring diagrams for the shock dyno.
Run:  python tools/make_wiring_page.py   (writes ../docs/wiring.html)"""
import os

PITCH = 36
Y0 = 150


def row(i):
    return Y0 + PITCH * i


class Svg:
    def __init__(self, w, h, label):
        self.w, self.h, self.label = w, h, label
        self.out = []

    def box(self, x, y, w, h, title, sub=""):
        self.out.append(f'<rect class="part" x="{x}" y="{y}" width="{w}" height="{h}" rx="6"/>')
        self.out.append(f'<text class="pt" x="{x + w / 2}" y="{y + 20}" text-anchor="middle">{title}</text>')
        if sub:
            self.out.append(f'<text class="ps" x="{x + w / 2}" y="{y + 35}" text-anchor="middle">{sub}</text>')

    def pin(self, x, y, name, side):
        """side: 'l' pin on the left edge (label inside, to the right), 'r' right edge,
        't' top edge, 'b' bottom edge."""
        self.out.append(f'<rect class="pad" x="{x - 3}" y="{y - 3}" width="6" height="6"/>')
        if side == "l":
            self.out.append(f'<text class="pn" x="{x + 9}" y="{y + 4}">{name}</text>')
        elif side == "r":
            self.out.append(f'<text class="pn" x="{x - 9}" y="{y + 4}" text-anchor="end">{name}</text>')
        elif side == "b":
            self.out.append(f'<text class="pn" x="{x}" y="{y - 9}" text-anchor="middle">{name}</text>')
        else:
            self.out.append(f'<text class="pn" x="{x}" y="{y + 17}" text-anchor="middle">{name}</text>')

    def wire(self, pts, kind, label="", lx=None, ly=None, opt=False, anchor="middle"):
        d = " ".join(f"{x},{y}" for x, y in pts)
        cls = f"w {kind}" + (" opt" if opt else "")
        self.out.append(f'<polyline class="{cls}" points="{d}"/>')
        if label:
            if lx is None:
                lx = (pts[0][0] + pts[1][0]) / 2
                ly = pts[0][1] - 6
            self.out.append(f'<text class="wl" x="{lx}" y="{ly}" text-anchor="{anchor}">{label}</text>')

    def dot(self, x, y, kind):
        self.out.append(f'<circle class="d {kind}" cx="{x}" cy="{y}" r="4"/>')

    def resistor(self, x, y, name):
        self.out.append(f'<rect class="res" x="{x - 7}" y="{y - 11}" width="14" height="22" rx="2"/>')
        self.out.append(f'<text class="wl" x="{x - 13}" y="{y + 4}" text-anchor="end">{name}</text>')

    def note(self, x, y, text, anchor="start"):
        self.out.append(f'<text class="nt" x="{x}" y="{y}" text-anchor="{anchor}">{text}</text>')

    def render(self):
        return (f'<svg viewBox="0 0 {self.w} {self.h}" role="img" aria-label="{self.label}" '
                f'xmlns="http://www.w3.org/2000/svg">' + "".join(self.out) + "</svg>")


def driver_side(s, mcu_r):
    """TB6600, motor and supply. Same in both diagrams."""
    tx, tw = 800, 160
    s.box(tx, 92, tw, 304, "TB6600 driver", "9 to 42 V DC")
    names = ["PUL+", "DIR+", "EN+", "PUL-", "DIR-", "EN-"]
    for i, n in enumerate(names):
        s.pin(tx, row(i), n, "l")
    rnames = [("A+", 0), ("A-", 1), ("B+", 2), ("B-", 3), ("VCC", 5), ("GND", 6)]
    for n, i in rnames:
        s.pin(tx + tw, row(i), n, "r")
    s.wire([(mcu_r, row(0)), (tx, row(0))], "sig", "step")
    s.wire([(mcu_r, row(1)), (tx, row(1))], "sig", "direction")
    s.wire([(mcu_r, row(2)), (tx, row(2))], "sig", "enable", opt=True)
    bx = tx - 34
    s.wire([(mcu_r, row(4)), (bx, row(4))], "gnd", "GND")
    s.wire([(bx, row(3)), (bx, row(5))], "gnd")
    s.wire([(bx, row(3)), (tx, row(3))], "gnd")
    s.wire([(bx, row(4)), (tx, row(4))], "gnd")
    s.wire([(bx, row(5)), (tx, row(5))], "gnd", opt=True)
    s.dot(bx, row(3), "gnd")
    s.dot(bx, row(4), "gnd")
    s.dot(bx, row(5), "gnd")
    mx = 1040
    s.box(mx, 92, 130, 184, "NEMA 23", "3.0 A, 2 coils")
    for i, n in enumerate(["coil A", "coil A", "coil B", "coil B"]):
        s.pin(mx, row(i), n, "l")
        s.wire([(tx + tw, row(i)), (mx, row(i))], "coil")
    s.box(mx, 296, 130, 100, "24 V supply", "")
    s.pin(mx, row(5), "+24 V", "l")
    s.pin(mx, row(6), "0 V", "l")
    s.wire([(tx + tw, row(5)), (mx, row(5))], "p24", "+24 V")
    s.wire([(tx + tw, row(6)), (mx, row(6))], "gnd", "0 V")


def mcu_box(s, x, w, h, left, right):
    s.box(x, 92, w, h, "ESP32 dev board", "3.3 V logic")
    for n, i in left:
        s.pin(x, row(i), n, "l")
    for n, i in right:
        s.pin(x + w, row(i), n, "r")
    cx = x + w / 2
    s.box(cx - 60, 14, 120, 44, "Laptop", "")
    s.wire([(cx, 58), (cx, 92)], "sig")
    s.note(cx + 10, 80, "USB: power and data")


def figure_now():
    s = Svg(1190, 420, "Fallback wiring: one 50 kg half bridge load cell and two resistors into "
                       "an HX711 powered from 3.3 V, HX711 into the ESP32, ESP32 into the TB6600 driver, "
                       "driver to the motor and the 24 V supply.")
    s.box(20, 92, 130, 200, "Load cell", "50 kg, 3 wires")
    s.pin(150, row(0), "signal", "r")
    s.pin(150, row(1), "end 1", "r")
    s.pin(150, row(3), "end 2", "r")
    hx, hw = 300, 140
    s.box(hx, 92, hw, 200, "HX711 board", "green, pin 15 = RATE")
    for n, i in [("A+", 0), ("E+", 1), ("A-", 2), ("E-", 3)]:
        s.pin(hx, row(i), n, "l")
    for n, i in [("VCC", 0), ("SCK", 1), ("DT", 2), ("GND", 3)]:
        s.pin(hx + hw, row(i), n, "r")
    rx = 222
    s.wire([(150, row(0)), (hx, row(0))], "ana", "signal")
    s.wire([(150, row(1)), (hx, row(1))], "p5", "E+", lx=262, ly=row(1) - 6)
    s.wire([(150, row(3)), (hx, row(3))], "gnd", "E-", lx=262, ly=row(3) - 6)
    s.wire([(rx, row(1)), (rx, row(3))], "ana")
    s.wire([(rx, row(2)), (hx, row(2))], "ana", "midpoint", lx=262, ly=row(2) - 6)
    s.resistor(rx, row(1) + 18, "R1 1 k")
    s.resistor(rx, row(2) + 18, "R2 1 k")
    s.dot(rx, row(1), "p5")
    s.dot(rx, row(2), "ana")
    s.dot(rx, row(3), "gnd")
    nx, nw = 530, 170
    mcu_box(s, nx, nw, 236, [("3V3", 0), ("GPIO22", 1), ("GPIO21", 2), ("GND", 3)],
            [("GPIO25", 0), ("GPIO26", 1), ("GPIO27", 2), ("GND", 4)])
    s.wire([(hx + hw, row(0)), (nx, row(0))], "p3", "3.3 V")
    s.wire([(hx + hw, row(1)), (nx, row(1))], "sig", "clock")
    s.wire([(hx + hw, row(2)), (nx, row(2))], "sig", "data")
    s.wire([(hx + hw, row(3)), (nx, row(3))], "gnd", "GND")
    driver_side(s, nx + nw)
    return s.render()


def figure_upgrade():
    s = Svg(1190, 610, "Wiring in use: a 5 kg 4 wire full bridge load cell into an ADS1220 board, ADS1220 into "
                       "the ESP32 over SPI with both its supplies on 3.3 V, a hall sensor on GPIO33, and the "
                       "TB6600 driving a NEMA 23 from 24 V. Pin names are as printed on the purple board.")
    s.box(20, 92, 130, 200, "Load cell", "5 kg bar, 4 wires")
    for n, i in [("S+", 0), ("E+", 1), ("S-", 2), ("E-", 3)]:
        s.pin(150, row(i), n, "r")
    ax, aw = 260, 180
    bh = 344
    s.box(ax, 92, aw, bh, "ADS1220 board", "24 bit ADC")
    for n, i in [("AIN0", 0), ("AVDD", 1), ("AIN1", 2), ("AGND", 3)]:
        s.pin(ax, row(i), n, "l")
    rp = ["AVDD", "DVDD", "SCLK", "MOSI", "MISO", "CS", "DRDY", "DGND+AGND+CLK"]
    for i, n in enumerate(rp):
        s.pin(ax + aw, row(i), n, "r")
    s.wire([(150, row(0)), (ax, row(0))], "ana", "signal +")
    s.wire([(150, row(1)), (ax, row(1))], "p5", "excitation +")
    s.wire([(150, row(2)), (ax, row(2))], "ana", "signal -")
    s.wire([(150, row(3)), (ax, row(3))], "gnd", "excitation -")
    nx, nw = 530, 170
    lp = ["3V3", "GPIO18", "GPIO23", "GPIO19", "GPIO22", "GPIO21", "GND"]
    mcu_box(s, nx, nw, bh, [(n, i + 1) for i, n in enumerate(lp)],
            [("GPIO25", 0), ("GPIO26", 1), ("GPIO27", 2), ("GND", 4)])
    jx = ax + aw + 40                           # AVDD and DVDD share the one 3V3 pin
    s.wire([(ax + aw, row(0)), (jx, row(0)), (jx, row(1))], "p3", "3.3 V analog", lx=ax + aw + 8, ly=row(0) - 6,
           anchor="start")
    s.dot(jx, row(1), "p3")
    labels = ["", "3.3 V", "SPI clock", "data in", "data out", "select", "ready", "GND"]
    kinds = ["", "p3", "sig", "sig", "sig", "sig", "sig", "gnd"]
    for i in range(1, 8):
        s.wire([(ax + aw, row(i)), (nx, row(i))], kinds[i], labels[i], lx=(jx + nx) / 2 if i == 1 else None,
               ly=row(i) - 6 if i == 1 else None)
    by = 92 + bh
    hy = 520
    s.box(nx, hy, nw, 70, "", "")
    s.out.append(f'<text class="pt" x="{nx + nw / 2}" y="{hy + 44}" text-anchor="middle">Hall sensor module</text>')
    s.out.append(f'<text class="ps" x="{nx + nw / 2}" y="{hy + 59}" text-anchor="middle">3144, on the crank</text>')
    for n, hn, x, k in [("5V", "+", nx + 30, "p5"), ("GND", "-", nx + 80, "gnd"), ("GPIO33", "S", nx + 135, "sig")]:
        s.pin(x, by, n, "b")
        s.pin(x, hy, hn, "t")
        s.wire([(x, by), (x, hy)], k)
    s.note(nx + nw + 12, 470, "index pulse, once per rev.")
    s.note(nx + nw + 12, 485, "Check for a 5 V pull-up first")
    s.note(nx + nw + 12, 500, "(see the 3.3 V rules).")
    driver_side(s, nx + nw)
    return s.render()


def ads_pinmap():
    """The purple ADS1220 board as printed, chip side up, both headers in board order,
    each pin with where it goes. Matches the board in Ethan's photo (2026-11-24)."""
    s = Svg(1190, 470, "ADS1220 board pin by pin, as printed, chip side up. Left header top to bottom: "
                       "DRDY to ESP32 GPIO21, MISO to GPIO19, MOSI to GPIO23, SCLK to GPIO18, CS to GPIO22, "
                       "CLK to GND, DVDD to 3V3, DGND to GND. Right header: AIN0 to load cell S+, "
                       "AIN1 to load cell S-, AIN2, AIN3, REFN0 and REFP0 not connected, AVDD to 3V3 and "
                       "load cell E+, AGND to GND and load cell E-.")
    bx, bw, by, bh = 430, 330, 40, 390
    s.box(bx, by, bw, bh, "ADS1220 board", "as printed, chip side up")
    cx, cy = bx + bw / 2, by + bh / 2 + 10
    s.out.append(f'<rect class="chip" x="{cx - 34}" y="{cy - 34}" width="68" height="68" rx="3"/>')
    s.out.append(f'<text class="chipt" x="{cx}" y="{cy + 4}" text-anchor="middle">ADS1220</text>')
    top, pitch = 92, 42
    left = [("DRDY", "ESP32 GPIO21", "data ready", "sig"),
            ("MISO", "ESP32 GPIO19", "datasheet: DOUT", "sig"),
            ("MOSI", "ESP32 GPIO23", "datasheet: DIN", "sig"),
            ("SCLK", "ESP32 GPIO18", "the SPI clock", "sig"),
            ("CS", "ESP32 GPIO22", "chip select", "sig"),
            ("CLK", "ESP32 GND", "NOT GPIO18. Grounded = internal clock", "gnd"),
            ("DVDD", "ESP32 3V3", "digital supply", "p3"),
            ("DGND", "ESP32 GND", "", "gnd")]
    right = [("AIN0", "load cell S+", "signal +", "ana"),
             ("AIN1", "load cell S-", "signal -", "ana"),
             ("AIN2", "not connected", "", "nc"),
             ("AIN3", "not connected", "", "nc"),
             ("REFN0", "not connected", "firmware uses AVDD as reference", "nc"),
             ("REFP0", "not connected", "", "nc"),
             ("AVDD", "3V3 and load cell E+", "excitation +", "p5"),
             ("AGND", "GND and load cell E-", "excitation -", "gnd")]
    lx, rx = bx + 16, bx + bw - 16
    for i, (pin, to, note, k) in enumerate(left):
        y = top + pitch * i
        s.pin(lx, y, pin, "l")
        end = 250
        s.wire([(lx, y), (end, y)], k)
        s.out.append(f'<text class="pc{" warn" if pin == "CLK" else ""}" x="{end - 8}" y="{y + 1}" text-anchor="end">{to}</text>')
        if note:
            s.out.append(f'<text class="wl{" warn" if pin == "CLK" else ""}" x="{end - 8}" y="{y + 15}" text-anchor="end">{note}</text>')
    for i, (pin, to, note, k) in enumerate(right):
        y = top + pitch * i
        s.pin(rx, y, pin, "r")
        end = 940
        s.wire([(rx, y), (end, y)], k)
        cls = "pc nc" if k == "nc" else "pc"
        s.out.append(f'<text class="{cls}" x="{end + 8}" y="{y + 1}">{to}</text>')
        if note:
            s.out.append(f'<text class="wl" x="{end + 8}" y="{y + 15}">{note}</text>')
    s.out.append(f'<text class="pt" x="250" y="56" text-anchor="end">To the ESP32</text>')
    s.note(250, 72, "left header, digital side", anchor="end")
    s.out.append(f'<text class="pt" x="948" y="56">To the load cell</text>')
    s.note(948, 72, "right header, analog side")
    return s.render()


def dip_svg(states, title):
    """Six DIP switches. states: list of 'ON'/'OFF'."""
    w = 330
    out = [f'<svg viewBox="0 0 {w} 150" role="img" aria-label="{title}" xmlns="http://www.w3.org/2000/svg">',
           f'<rect class="part" x="10" y="26" width="{w - 20}" height="96" rx="6"/>',
           '<text class="ps" x="22" y="46">ON</text>', '<text class="ps" x="22" y="112">OFF</text>']
    for i, st in enumerate(states):
        x = 70 + i * 42
        out.append(f'<rect class="slot" x="{x - 9}" y="40" width="18" height="68" rx="3"/>')
        ky = 43 if st == "ON" else 79
        out.append(f'<rect class="knob" x="{x - 7}" y="{ky}" width="14" height="26" rx="2"/>')
        out.append(f'<text class="pn" x="{x}" y="18" text-anchor="middle">S{i + 1}</text>')
        out.append(f'<text class="wl" x="{x}" y="140" text-anchor="middle">{st}</text>')
    out.append("</svg>")
    return "".join(out)


CSS = """
:root{ /* layout: one technical sheet, full-width drawings, tables under each drawing */
  --paper:#f2f4f6; --panel:#ffffff; --ink:#16212b; --muted:#566573; --rule:#c9d1d8; --flag:#b4530a;
  --w-5v:#c9342f; --w-3v:#b3268f; --w-sig:#1f6fd0; --w-ana:#0b8a5f; --w-24:#d2691e; --w-coil:#6b55d3;
  --display:"IBM Plex Sans Condensed","Arial Narrow",sans-serif; --body:"IBM Plex Sans",system-ui,sans-serif;
  --mono:"IBM Plex Mono",ui-monospace,Menlo,monospace;
}
@media (prefers-color-scheme: dark){ :root:not([data-theme="light"]){ color-scheme:dark;
  --paper:#12181d; --panel:#1b232a; --ink:#e6ebef; --muted:#9aa8b4; --rule:#34414c; --flag:#f0a45a;
  --w-5v:#f0706a; --w-3v:#ee86d3; --w-sig:#62a6f5; --w-ana:#3fc795; --w-24:#f09a55; --w-coil:#a696f2; } }
:root[data-theme="dark"]{ color-scheme:dark;
  --paper:#12181d; --panel:#1b232a; --ink:#e6ebef; --muted:#9aa8b4; --rule:#34414c; --flag:#f0a45a;
  --w-5v:#f0706a; --w-3v:#ee86d3; --w-sig:#62a6f5; --w-ana:#3fc795; --w-24:#f09a55; --w-coil:#a696f2; }
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--paper);color:var(--ink);font-family:var(--body);font-size:16px;line-height:1.5}
.sheet{max-width:1240px;margin:0 auto;padding:28px 20px 64px;display:flex;flex-direction:column;gap:36px}
header{display:flex;flex-direction:column;gap:8px;border-bottom:2px solid var(--ink);padding-bottom:16px}
h1{font-family:var(--display);font-weight:600;font-size:2.1rem;line-height:1.1;margin:0;text-wrap:balance}
h2{font-family:var(--display);font-weight:600;font-size:1.45rem;margin:0;text-wrap:balance}
h3{font-family:var(--display);font-weight:600;font-size:1.05rem;margin:0;letter-spacing:.02em;text-transform:uppercase;color:var(--muted)}
p{margin:0;max-width:68ch}
.meta{color:var(--muted);font-size:.92rem}
section{display:flex;flex-direction:column;gap:16px}
figure{margin:0;display:flex;flex-direction:column;gap:8px}
.draw{background:var(--panel);border:1px solid var(--rule);border-radius:8px;padding:8px;overflow-x:auto}
.draw svg{display:block;width:100%;min-width:900px;height:auto}
.draw.small svg{min-width:0;max-width:360px}
figcaption{color:var(--muted);font-size:.92rem;max-width:80ch}
.legend{display:flex;flex-wrap:wrap;gap:6px 18px;font-size:.88rem;color:var(--muted)}
.legend span{display:inline-flex;align-items:center;gap:6px}
.legend i{display:inline-block;width:26px;height:0;border-top:3px solid var(--ink)}
.legend i.p5{border-color:var(--w-5v)} .legend i.p3{border-color:var(--w-3v)} .legend i.sig{border-color:var(--w-sig)} .legend i.ana{border-color:var(--w-ana)}
.legend i.p24{border-color:var(--w-24)} .legend i.coil{border-color:var(--w-coil)} .legend i.opt{border-top-style:dashed}
.tw{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:.92rem;font-variant-numeric:tabular-nums}
th,td{text-align:left;padding:7px 10px;border-bottom:1px solid var(--rule);vertical-align:top}
th{font-family:var(--display);font-weight:600;color:var(--muted);border-bottom:2px solid var(--rule);white-space:nowrap}
td code,p code,li code{font-family:var(--mono);font-size:.9em}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:20px;align-items:start}
.card{background:var(--panel);border:1px solid var(--rule);border-radius:8px;padding:16px;display:flex;flex-direction:column;gap:10px}
ol,ul{margin:0;padding-left:20px;display:flex;flex-direction:column;gap:6px;max-width:72ch}
.flag{border-left:4px solid var(--flag);padding:2px 0 2px 12px}
.flag b{color:var(--flag)}
a{color:var(--w-sig)}
a:focus-visible{outline:2px solid var(--w-sig);outline-offset:2px}
/* drawing */
svg text{font-family:var(--mono);fill:var(--ink)}
svg .part{fill:var(--paper);stroke:var(--ink);stroke-width:1.4}
svg .pt{font-family:var(--display);font-weight:600;font-size:15px}
svg .ps{font-size:10.5px;fill:var(--muted)}
svg .pn{font-size:11.5px}
svg .wl{font-size:10.5px;fill:var(--muted)}
svg .nt{font-size:10.5px;fill:var(--muted)}
svg .pad{fill:var(--ink)}
svg .w{fill:none;stroke:var(--ink);stroke-width:2.4;stroke-linecap:round;stroke-linejoin:round}
svg .w.p5{stroke:var(--w-5v)} svg .w.p3{stroke:var(--w-3v)} svg .w.sig{stroke:var(--w-sig)} svg .w.ana{stroke:var(--w-ana)}
svg .w.p24{stroke:var(--w-24)} svg .w.coil{stroke:var(--w-coil)} svg .w.opt{stroke-dasharray:7 5}
svg .d{fill:var(--ink)} svg .d.p5{fill:var(--w-5v)} svg .d.p3{fill:var(--w-3v)} svg .d.ana{fill:var(--w-ana)}
svg .res{fill:var(--panel);stroke:var(--w-ana);stroke-width:2}
svg .slot{fill:var(--panel);stroke:var(--rule);stroke-width:1.2}
svg .knob{fill:var(--ink)}
svg .chip{fill:var(--ink);opacity:.85}
svg .chipt{font-size:10.5px;fill:var(--paper)}
svg .pc{font-size:12.5px;font-weight:500}
svg .pc.nc{fill:var(--muted);font-weight:400}
svg .warn{fill:var(--flag);font-weight:600}
svg .w.nc{stroke:var(--rule);stroke-dasharray:3 4}
"""

LEGEND = """<div class="legend" aria-label="Wire colours">
<span><i class="p5"></i>5 V and bridge excitation +</span><span><i class="p3"></i>3.3 V</span><span><i></i>ground, 0 V</span>
<span><i class="sig"></i>digital signal</span><span><i class="ana"></i>load cell signal</span>
<span><i class="p24"></i>+24 V</span><span><i class="coil"></i>motor coil</span>
<span><i class="opt"></i>optional</span><span>A dot means wires are joined.</span></div>"""


def table(head, rows):
    h = "".join(f"<th>{c}</th>" for c in head)
    b = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f'<div class="tw"><table><thead><tr>{h}</tr></thead><tbody>{b}</tbody></table></div>'




SRC = {
    "tb": '<a href="https://cdn.hackaday.io/files/1682217197167264/TB6600%20User%20Guide%20V1.2.pdf">TB6600 User Guide V1.2</a>',
    "df": '<a href="https://wiki.dfrobot.com/dri0043">DFRobot TB6600 wiki</a>',
    "hx": '<a href="https://e2e.ti.com/cfs-file/__key/communityserver-discussions-components-files/73/HX711.pdf">HX711 datasheet</a>',
    "ads": '<a href="https://www.ti.com/lit/pdf/SBAS501">ADS1220 datasheet (SBAS501)</a>',
    "esp": '<a href="https://www.espressif.com/sites/default/files/documentation/esp32-wroom-32d_esp32-wroom-32u_datasheet_en.pdf">ESP32-WROOM-32D datasheet</a>',
    "pins": '<a href="https://www.waveshare.com/w/upload/8/86/Esp32_chip_pin_list_en.pdf">Espressif ESP32 pin list</a>',
    "cell": '<a href="https://shillehtek.com/blogs/shillehtek-product-manuals/load-cell-50kg-half-bridge-strain-sensor-manual">50 kg half bridge manual</a>',
    "tal": '<a href="https://proto-pic.co.uk/wp-content/uploads/2016/05/TAL220_Datasheet.pdf">TAL220 bar load cell datasheet</a>',
    "hall": '<a href="https://cdn.shopify.com/s/files/1/1560/1473/files/a3144eul.pdf">Allegro A3141 to A3144 datasheet</a>',
    "rate": '<a href="https://forum.arduino.cc/t/hx711-80hz-rate-selector/636459">Arduino forum, HX711 80 Hz</a>',
    "hx33": '<a href="https://jayakody2000lk.blogspot.com/2024/11/adapting-hx711-modules-for-33v-operation.html">HX711 modules on 3.3 V</a>',
}


def page():
    driver_rows = [
        ["ESP32 <code>GPIO25</code>", "TB6600 <code>PUL+</code>", "Step pulses", SRC["tb"]],
        ["ESP32 <code>GPIO26</code>", "TB6600 <code>DIR+</code>", "", SRC["tb"]],
        ["ESP32 <code>GPIO27</code>", "TB6600 <code>EN+</code>", "Optional. Left open, the driver stays enabled", SRC["tb"]],
        ["ESP32 <code>GND</code>", "TB6600 <code>PUL-</code>, <code>DIR-</code>, <code>EN-</code>", "Common cathode wiring. Control signal range 3.3 to 24 V", SRC["tb"] + ", " + SRC["df"]],
        ["24 V supply +", "TB6600 <code>VCC</code>", "Driver range 9 to 42 V DC", SRC["tb"]],
        ["24 V supply 0 V", "TB6600 <code>GND</code>", "Not joined to the ESP32 ground", SRC["tb"]],
        ["Motor coil A pair", "TB6600 <code>A+</code>, <code>A-</code>", "A coil pair reads about 1 ohm on this 3.0 A NEMA 23. Across pairs reads open", SRC["tb"]],
        ["Motor coil B pair", "TB6600 <code>B+</code>, <code>B-</code>", "", SRC["tb"]],
    ]
    cur_rows = [
        ["ADS1220 <code>DRDY</code>", "ESP32 <code>GPIO21</code>", "Falls when a sample is ready. Only one ADC on GPIO21 and GPIO22: unplug the HX711 if it is still there", SRC["ads"]],
        ["ADS1220 <code>MISO</code> (datasheet <code>DOUT</code>)", "ESP32 <code>GPIO19</code>", "Data from the ADS1220 to the ESP32", SRC["ads"]],
        ["ADS1220 <code>MOSI</code> (datasheet <code>DIN</code>)", "ESP32 <code>GPIO23</code>", "Data from the ESP32 to the ADS1220", SRC["ads"]],
        ["ADS1220 <code>SCLK</code>", "ESP32 <code>GPIO18</code>", "The SPI clock, mode 1", SRC["ads"]],
        ["ADS1220 <code>CS</code>", "ESP32 <code>GPIO22</code>", "", SRC["ads"]],
        ["ADS1220 <code>CLK</code>", "ESP32 <code>GND</code>", "<b>Not GPIO18.</b> CLK is an external clock input; the datasheet says connect it to DGND when unused, which runs the internal clock", SRC["ads"]],
        ["ADS1220 <code>DVDD</code>", "ESP32 <code>3V3</code>", "Digital supply. Sets the data lines to 3.3 V", SRC["ads"]],
        ["ADS1220 <code>DGND</code>", "ESP32 <code>GND</code>", "", SRC["ads"]],
        ["ADS1220 <code>AVDD</code>", "ESP32 <code>3V3</code>", "Analog supply and the reference (the firmware measures against AVDD). Same 3V3 as DVDD", SRC["ads"]],
        ["ADS1220 <code>AGND</code> (datasheet <code>AVSS</code>)", "ESP32 <code>GND</code>", "", SRC["ads"]],
        ["ADS1220 <code>AIN2</code>, <code>AIN3</code>, <code>REFN0</code>, <code>REFP0</code>", "Nothing", "Leave open", SRC["ads"]],
        ["Load cell <code>S+</code> (signal +)", "ADS1220 <code>AIN0</code>", "S+ to S- and E+ to E- each read the bridge resistance (about 1 k on TAL220 type bars). Any S wire to any E wire reads about 3/4 of that", SRC["tal"]],
        ["Load cell <code>S-</code> (signal -)", "ADS1220 <code>AIN1</code>", "Swapping S+ and S- only flips the sign. Calibration asks pull or push and sets the sign, so either way works", SRC["ads"]],
        ["Load cell <code>E+</code> (excitation +)", "ADS1220 <code>AVDD</code>, so ESP32 <code>3V3</code>", "Many bars use red E+, black E-, green S+, white S-, but makers differ: trust the meter", SRC["tal"]],
        ["Load cell <code>E-</code> (excitation -)", "ADS1220 <code>AGND</code>, so ESP32 <code>GND</code>", "", SRC["tal"]],
        ["Hall module <code>+</code>, <code>-</code>", "ESP32 <code>5V</code>, <code>GND</code>", "Sensor supply range 4.5 to 24 V", SRC["hall"]],
        ["Hall module <code>S</code>", "ESP32 <code>GPIO33</code>", "Open collector output. Must not be pulled up to 5 V", SRC["hall"]],
    ] + driver_rows
    old_rows = [
        ["Load cell signal wire", "HX711 <code>A+</code>", "The wire that reads about 1 k to each of the other two", SRC["cell"]],
        ["Load cell end 1", "HX711 <code>E+</code>, and the top of R1", "The two end wires read about 2 k across", SRC["cell"]],
        ["Load cell end 2", "HX711 <code>E-</code>, and the bottom of R2", "", SRC["cell"]],
        ["R1 and R2 junction", "HX711 <code>A-</code>", "Two matched 1 k resistors in series from E+ to E-", SRC["cell"]],
        ["HX711 <code>VCC</code>", "ESP32 <code>3V3</code>", "Never the 5 V pin: the HX711 data line would then put 5 V on the ESP32", SRC["hx"]],
        ["HX711 <code>GND</code>", "ESP32 <code>GND</code>", "", SRC["hx"]],
        ["HX711 <code>DT</code>", "ESP32 <code>GPIO21</code>", "Goes low when a sample is ready. Unplug the ADS1220 first", SRC["hx"]],
        ["HX711 <code>SCK</code>", "ESP32 <code>GPIO22</code>", "25 clock pulses per sample selects channel A, gain 128", SRC["hx"]],
        ["TB6600, motor, supply", "Same as drawing 1", "", SRC["tb"]],
    ]
    dip = dip_svg(["OFF", "ON", "OFF", "ON", "OFF", "OFF"], "TB6600 switches: S1 off, S2 on, S3 off, S4 on, S5 off, S6 off")
    html = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Shock Dyno Wiring</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500&family=IBM+Plex+Sans:wght@400;600&family=IBM+Plex+Sans+Condensed:wght@600&display=swap" rel="stylesheet">
<style>{CSS}</style></head><body><div class="sheet">
<header><h1>Shock Dyno Wiring</h1>
<p class="meta">RC shock dyno on the Inland ESP32-WROOM-32D board, firmware <code>shock_dyno_esp32.ino</code>. Drawing 1 is the setup in use: ADS1220 and a 5 kg full bridge load cell, with the purple ADS1220 board pin by pin under it. Drawing 2 is the old HX711 and 50 kg half bridge setup, kept as a fallback. The drawings are schematic: pin order there is not pin order on the board. A pin shown as <code>GPIO25</code> may be printed on the board as 25, D25, IO25 or G25. The Arduino Nano version of this page is kept in the repo as <code>dyno/docs/wiring_nano.html</code>.</p>
<div class="flag"><p><b>3.3 V board.</b> No ESP32 pin may see more than 3.6 V. The ADS1220 (both supplies) and the HX711 are powered from the <code>3V3</code> pin for that reason.</p></div>
</header>

<section><h2>1. In use: ADS1220, 5 kg full bridge, TB6600, NEMA 23, index sensor</h2>
<figure><div class="draw">{figure_upgrade()}</div>{LEGEND}
<figcaption>The ADS1220 reads the 5 kg bar load cell at about 1000 samples per second over SPI. Both its supplies run on 3.3 V from the ESP32, and the same 3.3 V excites the bridge. <code>AVDD</code> and <code>AGND</code> show on both sides of the ADS1220 box but are one pin each on the board. A hall sensor on the crank gives one pulse per rev so skipped steps get caught. The 24 V side only touches the driver and the motor.</figcaption></figure>
<figure><div class="draw">{ads_pinmap()}</div>
<figcaption>The purple ADS1220 board as printed, chip side up, both headers top to bottom. Two names differ from the datasheet: <code>MISO</code> is <code>DOUT</code>, <code>MOSI</code> is <code>DIN</code>, and <code>AGND</code> is <code>AVSS</code>. Do not mix up <code>CLK</code> (to ground) and <code>SCLK</code> (to GPIO18).</figcaption></figure>
<h3>Wire list</h3>
{table(["From", "To", "Check", "Source"], cur_rows)}
<p>The board has one <code>5V</code> pin and one <code>3V3</code> pin. Where several wires share a pin, join them on a terminal block, a breadboard rail or a soldered splice. In the firmware set <code>ADC_TYPE 2</code> (and <code>USE_INDEX 1</code> once the hall sensor is fitted).</p>
<div class="flag"><p><b>Leave AVDD on 3.3 V.</b> 5 V would give 1.5 times the signal, but the 5 kg cell already gives about 18,000 counts per newton, so there is nothing to gain. If the board joins <code>AVDD</code> and <code>DVDD</code>, 5 V on AVDD feeds the ESP32's 3.3 V rail and can kill it.</p></div>
<p>First check after wiring: <code>Check connection</code> in the window should print <code>REG 0E C4 C0 00</code> and about 1000 samples/s. A raw reading stuck near 8,388,607 or -8,388,608 means a load cell wire is loose or on the wrong pin.</p>
</section>

<section><h2>Set up before power</h2>
<div class="grid">
<div class="card"><h3>Protect the 5 kg cell</h3>
<ul><li>5 kg is 49 N. Safe overload is 120 % (59 N); above it the zero can shift for good. Ultimate is 150 % (74 N).</li>
<li>Normal runs stay under about 30 N, even rebound at 0.45 m/s. A jam does not: the motor can push 100 to 180 N at mid stroke, and far more near the stroke ends where the crank has almost no lever arm.</li>
<li>Set the shock so it cannot reach full compression or full extension inside the 12 mm stroke. Leave about 2 mm spare at each end.</li>
<li>After any change to the mounting, jog one slow turn with Live view open. The force should stay near 1 N (seal friction).</li>
<li>Keep every joint in the load path tight: shock eyes, pins, the bar's bolts. Play there shows up as a flat spot each time the force crosses zero.</li></ul>
<p class="meta">Overload ratings from the {SRC["tal"]}.</p></div>
<div class="card"><h3>Find the 4 wires</h3>
<ol><li>Meter on ohms. Two pairs read the same, about 1 k: one pair is E+ and E-, the other is S+ and S-.</li>
<li>Any wire from one pair to any wire of the other reads about 3/4 of that.</li>
<li>Tell the pairs apart by colour (red and black are usually the E pair) or by the seller's sheet.</li></ol>
<p class="meta">If S+ and S- end up swapped, the force only changes sign, and calibration takes care of it.</p></div>
<div class="card"><h3>TB6600 switches</h3>
<div class="draw small">{dip}</div>
<p>S1 to S3 set 8 microsteps, 1600 pulses per rev. This matches <code>MICROSTEPS 8</code> in the firmware. S4 to S6 set 2.0 A (2.2 A peak). The motor is a 3.0 A NEMA 23 (1.3 N·m), so 2.0 A runs it cool and still gives several times the torque the shock needs. Less current also means less force on the load cell if something jams. 1.5 A (S4 on, S5 on, S6 off) works too.</p>
<p class="meta">Tables from the {SRC["tb"]}. Clones differ: check the table printed on your driver. Follow the ON arrow printed on the switch body. Change switches with the 24 V supply off.</p></div>
<div class="card"><h3>3.3 V rules</h3>
<ul><li>ADS1220: <code>AVDD</code> and <code>DVDD</code> both go to <code>3V3</code>, so it does not matter whether the board joins them.</li>
<li>HX711 (fallback) <code>VCC</code> goes to <code>3V3</code>, never to <code>5V</code>.</li>
<li>Hall module: meter between <code>S</code> and <code>+</code>. About 10 k means it has a pull-up to its supply. Then add a 20 k resistor from <code>S</code> to <code>GND</code>, which holds the signal at 3.3 V.</li>
<li>Thermistor divider runs from <code>3V3</code>, into <code>GPIO34</code>.</li></ul>
<p class="meta">Pin voltage limit from the {SRC["esp"]}.</p></div>
<div class="card"><h3>ESP32 pins to leave alone</h3>
<ul><li><code>CLK</code>, <code>SD0</code> to <code>SD3</code>, <code>CMD</code> (GPIO 6 to 11): wired to the flash chip inside the module.</li>
<li>GPIO 0, 2, 5, 12, 15: read at power-up to choose the boot mode.</li>
<li>GPIO 34, 35, <code>SVP</code>, <code>SVN</code>: inputs only, no pull-up.</li></ul>
<p class="meta">From the {SRC["esp"]} and the {SRC["pins"]}.</p></div>
</div>
<div class="flag"><p><b>Order of power.</b> Wire everything with both supplies off. Plug in USB first and check the load cell reading. Switch on 24 V last. Never unplug a motor wire while 24 V is on.</p></div>
</section>

<section><h2>2. Fallback: HX711 and the old 50 kg half bridge</h2>
<figure><div class="draw">{figure_now()}</div>{LEGEND}
<figcaption>The first setup, kept in case the ADS1220 is out. The load cell and two 1 k resistors form the bridge the HX711 reads. Set <code>ADC_TYPE 1</code> in the firmware. The 50 kg cell works at a few percent of its range and is not rated for pulling: use it to prove the chain works, not for numbers.</figcaption></figure>
<h3>Wire list</h3>
{table(["From", "To", "Check", "Source"], old_rows)}
<div class="grid">
<div class="card"><h3>Find the 3 wires</h3>
<ol><li>Meter on ohms. Measure all three wire pairs.</li>
<li>The pair that reads about 2 k are the two ends. They go to <code>E+</code> and <code>E-</code>.</li>
<li>The third wire reads about 1 k to each end. It is the signal and goes to <code>A+</code>.</li></ol>
<p class="meta">Sellers do not agree on wire colours for this cell, so trust the meter.</p></div>
<div class="card"><h3>Match R1 and R2</h3>
<p>Use 0.1 % resistors, or measure a handful of 1 k resistors and take the closest pair. A 1 % mismatch shifts the zero by about half of the HX711 input range at gain 128.</p>
<p>Solder the bridge. Do not use a breadboard on the load cell side.</p></div>
<div class="card"><h3>HX711 sample rate</h3>
<p>The chip's RATE pin (pin 15) sets the rate: low is 10 samples per second, high is 80. Green boards ship at 10.</p>
<p>For 80, pin 15 must connect to DVDD (pin 16) and not to ground. Check with the meter which one it touches before and after the change. Then set <code>HX711_SPS</code> in the firmware to match.</p>
<p class="meta">Rate table from the {SRC["hx"]}. The cut-the-trace method is from the {SRC["rate"]} thread and board layouts vary.</p></div>
</div>
</section>

<section><h2>What is not settled yet</h2>
<ul>
<li>The 5 kg cell is calibrated in one direction (the calibration asks pull or push). Bar cells usually read the same both ways, but check it once: in Live view, load the same known weight the other way. It should read the same number with the opposite sign, within about 0.5 %. If not, calibrate each direction.</li>
<li>TB6600 on 3.3 V signals. DFRobot lists 3.3 to 24 V control signals, and the manual asks for more than 5 mA from the controller. At 3.3 V the current is near that minimum. If the motor does not move or loses steps at speed, put a 74HCT125 buffer chip (powered from 5 V) between the ESP32 and <code>PUL+</code>, <code>DIR+</code>.</li>
<li>The TB6600 manual gives no maximum pulse rate. The firmware uses 50 % duty pulses and caps them at 20,000 per second as a cautious choice.</li>
<li>The TB6600 manual says the motor goes free when EN is active, but not which level is active. The firmware assumes <code>GPIO27</code> high means motor off. If the motor never holds, leave <code>EN+</code> and <code>EN-</code> unconnected.</li>
<li>Fallback only: the HX711 runs from 2.6 to 5.5 V, but the datasheet wants its bridge supply set at least 0.1 V below the board supply, and stock boards set it near 4.3 V. On 3.3 V it works out of that spec with a smaller, less steady bridge voltage. Calibrate again after the change. See {SRC["hx33"]}.</li>
<li>The printed label order on the HX711 board and the ESP32 board was not checked. Go by the label next to each pad. The ADS1220 picture matches the purple board in the photo from 2026-11-24.</li>
</ul></section>
</div></body></html>"""
    return html


if __name__ == "__main__":
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "wiring.html")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write(page())
    print("wrote", os.path.normpath(out))

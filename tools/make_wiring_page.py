#!/usr/bin/env python3
"""Builds docs/wiring.html: the two wiring diagrams for the shock dyno.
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


def driver_side(s, nano_r):
    """TB6600, motor and supply. Same in both diagrams."""
    tx, tw = 800, 160
    s.box(tx, 92, tw, 304, "TB6600 driver", "9 to 42 V DC")
    names = ["PUL+", "DIR+", "EN+", "PUL-", "DIR-", "EN-"]
    for i, n in enumerate(names):
        s.pin(tx, row(i), n, "l")
    rnames = [("A+", 0), ("A-", 1), ("B+", 2), ("B-", 3), ("VCC", 5), ("GND", 6)]
    for n, i in rnames:
        s.pin(tx + tw, row(i), n, "r")
    # Nano -> signals
    s.wire([(nano_r, row(0)), (tx, row(0))], "sig", "step")
    s.wire([(nano_r, row(1)), (tx, row(1))], "sig", "direction")
    s.wire([(nano_r, row(2)), (tx, row(2))], "sig", "enable", opt=True)
    # ground bus to the three minus terminals
    bx = tx - 34
    s.wire([(nano_r, row(4)), (bx, row(4))], "gnd", "GND")
    s.wire([(bx, row(3)), (bx, row(5))], "gnd")
    s.wire([(bx, row(3)), (tx, row(3))], "gnd")
    s.wire([(bx, row(4)), (tx, row(4))], "gnd")
    s.wire([(bx, row(5)), (tx, row(5))], "gnd", opt=True)
    s.dot(bx, row(3), "gnd")
    s.dot(bx, row(4), "gnd")
    s.dot(bx, row(5), "gnd")
    # motor
    mx = 1040
    s.box(mx, 92, 130, 184, "NEMA 17", "2 coils")
    for i, n in enumerate(["coil A", "coil A", "coil B", "coil B"]):
        s.pin(mx, row(i), n, "l")
        s.wire([(tx + tw, row(i)), (mx, row(i))], "coil")
    # supply
    s.box(mx, 296, 130, 100, "24 V supply", "")
    s.pin(mx, row(5), "+24 V", "l")
    s.pin(mx, row(6), "0 V", "l")
    s.wire([(tx + tw, row(5)), (mx, row(5))], "p24", "+24 V")
    s.wire([(tx + tw, row(6)), (mx, row(6))], "gnd", "0 V")


def nano_box(s, x, w, h, left, right):
    s.box(x, 92, w, h, "Arduino Nano", "ATmega328P")
    for n, i in left:
        s.pin(x, row(i), n, "l")
    for n, i in right:
        s.pin(x + w, row(i), n, "r")
    # USB to the laptop
    cx = x + w / 2
    s.box(cx - 60, 14, 120, 44, "Laptop", "")
    s.wire([(cx, 58), (cx, 92)], "sig")
    s.note(cx + 10, 80, "USB: power and data")


def figure_now():
    s = Svg(1190, 420, "Wiring for the current setup: one 50 kg half bridge load cell and two resistors into "
                       "an HX711, HX711 into the Arduino Nano, Nano into the TB6600 driver, driver to the motor "
                       "and the 24 V supply.")
    # load cell
    s.box(20, 92, 130, 200, "Load cell", "50 kg, 3 wires")
    s.pin(150, row(0), "signal", "r")
    s.pin(150, row(1), "end 1", "r")
    s.pin(150, row(3), "end 2", "r")
    # HX711
    hx, hw = 300, 140
    s.box(hx, 92, hw, 200, "HX711 board", "green, pin 15 = RATE")
    for n, i in [("A+", 0), ("E+", 1), ("A-", 2), ("E-", 3)]:
        s.pin(hx, row(i), n, "l")
    for n, i in [("VCC", 0), ("SCK", 1), ("DT", 2), ("GND", 3)]:
        s.pin(hx + hw, row(i), n, "r")
    # bridge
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
    # Nano
    nx, nw = 530, 160
    nano_box(s, nx, nw, 236, [("5V", 0), ("D4", 1), ("D2", 2), ("GND", 3)],
             [("D10", 0), ("D5", 1), ("D6", 2), ("GND", 4)])
    s.wire([(hx + hw, row(0)), (nx, row(0))], "p5", "5 V")
    s.wire([(hx + hw, row(1)), (nx, row(1))], "sig", "clock")
    s.wire([(hx + hw, row(2)), (nx, row(2))], "sig", "data")
    s.wire([(hx + hw, row(3)), (nx, row(3))], "gnd", "GND")
    driver_side(s, nx + nw)
    return s.render()


def figure_upgrade():
    s = Svg(1190, 560, "Wiring for the upgrade: a 4 wire full bridge load cell into an ADS1220 board, ADS1220 into "
                       "the Arduino Nano over SPI, a hall sensor on D3, and the same TB6600 driver wiring.")
    s.box(20, 92, 130, 200, "Load cell", "10 kg, 4 wires")
    for n, i in [("S+", 0), ("E+", 1), ("S-", 2), ("E-", 3)]:
        s.pin(150, row(i), n, "r")
    ax, aw = 260, 180
    s.box(ax, 92, aw, 308, "ADS1220 board", "24 bit ADC")
    for n, i in [("AIN0", 0), ("AVDD", 1), ("AIN1", 2), ("AVSS", 3)]:
        s.pin(ax, row(i), n, "l")
    rp = [("AVDD + DVDD", 0), ("SCLK", 1), ("DIN", 2), ("DOUT", 3), ("CS", 4), ("DRDY", 5), ("AVSS+DGND+CLK", 6)]
    for n, i in rp:
        s.pin(ax + aw, row(i), n, "r")
    s.wire([(150, row(0)), (ax, row(0))], "ana", "signal +")
    s.wire([(150, row(1)), (ax, row(1))], "p5", "excitation +")
    s.wire([(150, row(2)), (ax, row(2))], "ana", "signal -")
    s.wire([(150, row(3)), (ax, row(3))], "gnd", "excitation -")
    nx, nw = 530, 160
    nano_box(s, nx, nw, 308, [("5V", 0), ("D13", 1), ("D11", 2), ("D12", 3), ("D7", 4), ("D2", 5), ("GND", 6)],
             [("D10", 0), ("D5", 1), ("D6", 2), ("GND", 4)])
    labels = ["5 V", "clock", "data in", "data out", "select", "ready", "GND"]
    kinds = ["p5", "sig", "sig", "sig", "sig", "sig", "gnd"]
    for i in range(7):
        s.wire([(ax + aw, row(i)), (nx, row(i))], kinds[i], labels[i])
    # hall sensor under the Nano
    by = 92 + 308
    hy = 470
    s.box(nx, hy, nw, 70, "", "")
    s.out.append(f'<text class="pt" x="{nx + nw / 2}" y="{hy + 44}" text-anchor="middle">Hall sensor module</text>')
    s.out.append(f'<text class="ps" x="{nx + nw / 2}" y="{hy + 59}" text-anchor="middle">3144, on the crank</text>')
    for n, hn, x, k in [("5V", "+", nx + 35, "p5"), ("GND", "-", nx + 80, "gnd"), ("D3", "S", nx + 125, "sig")]:
        s.pin(x, by, n, "b")
        s.pin(x, hy, hn, "t")
        s.wire([(x, by), (x, hy)], k)
    s.note(nx + nw + 12, 440, "index pulse,")
    s.note(nx + nw + 12, 455, "once per rev")
    driver_side(s, nx + nw)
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
  --w-5v:#c9342f; --w-sig:#1f6fd0; --w-ana:#0b8a5f; --w-24:#d2691e; --w-coil:#6b55d3;
  --display:"IBM Plex Sans Condensed","Arial Narrow",sans-serif; --body:"IBM Plex Sans",system-ui,sans-serif;
  --mono:"IBM Plex Mono",ui-monospace,Menlo,monospace;
}
@media (prefers-color-scheme: dark){ :root:not([data-theme="light"]){ color-scheme:dark;
  --paper:#12181d; --panel:#1b232a; --ink:#e6ebef; --muted:#9aa8b4; --rule:#34414c; --flag:#f0a45a;
  --w-5v:#f0706a; --w-sig:#62a6f5; --w-ana:#3fc795; --w-24:#f09a55; --w-coil:#a696f2; } }
:root[data-theme="dark"]{ color-scheme:dark;
  --paper:#12181d; --panel:#1b232a; --ink:#e6ebef; --muted:#9aa8b4; --rule:#34414c; --flag:#f0a45a;
  --w-5v:#f0706a; --w-sig:#62a6f5; --w-ana:#3fc795; --w-24:#f09a55; --w-coil:#a696f2; }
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
.legend i.p5{border-color:var(--w-5v)} .legend i.sig{border-color:var(--w-sig)} .legend i.ana{border-color:var(--w-ana)}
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
svg .w.p5{stroke:var(--w-5v)} svg .w.sig{stroke:var(--w-sig)} svg .w.ana{stroke:var(--w-ana)}
svg .w.p24{stroke:var(--w-24)} svg .w.coil{stroke:var(--w-coil)} svg .w.opt{stroke-dasharray:7 5}
svg .d{fill:var(--ink)} svg .d.p5{fill:var(--w-5v)} svg .d.ana{fill:var(--w-ana)}
svg .res{fill:var(--panel);stroke:var(--w-ana);stroke-width:2}
svg .slot{fill:var(--panel);stroke:var(--rule);stroke-width:1.2}
svg .knob{fill:var(--ink)}
"""

LEGEND = """<div class="legend" aria-label="Wire colours">
<span><i class="p5"></i>5 V and bridge excitation +</span><span><i></i>ground, 0 V</span>
<span><i class="sig"></i>digital signal</span><span><i class="ana"></i>load cell signal</span>
<span><i class="p24"></i>+24 V</span><span><i class="coil"></i>motor coil</span>
<span><i class="opt"></i>optional</span><span>A dot means wires are joined.</span></div>"""


def table(head, rows):
    h = "".join(f"<th>{c}</th>" for c in head)
    b = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f'<div class="tw"><table><thead><tr>{h}</tr></thead><tbody>{b}</tbody></table></div>'


SRC = {
    "tb": '<a href="https://cdn.hackaday.io/files/1682217197167264/TB6600%20User%20Guide%20V1.2.pdf">TB6600 User Guide V1.2</a>',
    "hx": '<a href="https://e2e.ti.com/cfs-file/__key/communityserver-discussions-components-files/73/HX711.pdf">HX711 datasheet</a>',
    "ads": '<a href="https://www.ti.com/lit/pdf/SBAS501">ADS1220 datasheet (SBAS501)</a>',
    "nano": '<a href="https://github.com/arduino/ArduinoCore-avr/blob/master/variants/standard/pins_arduino.h">Arduino AVR core pin map</a>',
    "cell": '<a href="https://shillehtek.com/blogs/shillehtek-product-manuals/load-cell-50kg-half-bridge-strain-sensor-manual">50 kg half bridge manual</a>',
    "hall": '<a href="https://cdn.shopify.com/s/files/1/1560/1473/files/a3144eul.pdf">Allegro A3141 to A3144 datasheet</a>',
    "rate": '<a href="https://forum.arduino.cc/t/hx711-80hz-rate-selector/636459">Arduino forum, HX711 80 Hz</a>',
}


def page():
    now_rows = [
        ["Load cell signal wire", "HX711 <code>A+</code>", "The wire that reads about 1 k to each of the other two", SRC["cell"]],
        ["Load cell end 1", "HX711 <code>E+</code>, and the top of R1", "The two end wires read about 2 k across", SRC["cell"]],
        ["Load cell end 2", "HX711 <code>E-</code>, and the bottom of R2", "", SRC["cell"]],
        ["R1 and R2 junction", "HX711 <code>A-</code>", "Two matched 1 k resistors in series from E+ to E-", SRC["cell"]],
        ["HX711 <code>VCC</code>", "Nano <code>5V</code>", "Chip supply range 2.6 to 5.5 V", SRC["hx"]],
        ["HX711 <code>GND</code>", "Nano <code>GND</code>", "", SRC["hx"]],
        ["HX711 <code>DT</code>", "Nano <code>D2</code>", "Goes low when a sample is ready. D2 is interrupt INT0", SRC["hx"] + ", " + SRC["nano"]],
        ["HX711 <code>SCK</code>", "Nano <code>D4</code>", "25 clock pulses per sample selects channel A, gain 128", SRC["hx"]],
        ["Nano <code>D10</code>", "TB6600 <code>PUL+</code>", "D10 is the Timer1 output OC1B", SRC["tb"] + ", " + SRC["nano"]],
        ["Nano <code>D5</code>", "TB6600 <code>DIR+</code>", "", SRC["tb"]],
        ["Nano <code>D6</code>", "TB6600 <code>EN+</code>", "Optional. Left open, the driver stays enabled", SRC["tb"]],
        ["Nano <code>GND</code>", "TB6600 <code>PUL-</code>, <code>DIR-</code>, <code>EN-</code>", "Common cathode wiring. 5 V signals need no series resistor", SRC["tb"]],
        ["24 V supply +", "TB6600 <code>VCC</code>", "Driver range 9 to 42 V DC", SRC["tb"]],
        ["24 V supply 0 V", "TB6600 <code>GND</code>", "Not joined to the Nano ground", SRC["tb"]],
        ["Motor coil A pair", "TB6600 <code>A+</code>, <code>A-</code>", "A coil pair reads a few ohms. Across pairs reads open", SRC["tb"]],
        ["Motor coil B pair", "TB6600 <code>B+</code>, <code>B-</code>", "", SRC["tb"]],
    ]
    up_rows = [
        ["Load cell <code>E+</code>", "ADS1220 <code>AVDD</code>", "Bridge runs from the 5 V analog supply", SRC["ads"]],
        ["Load cell <code>E-</code>", "ADS1220 <code>AVSS</code>", "", SRC["ads"]],
        ["Load cell <code>S+</code>", "ADS1220 <code>AIN0</code>", "Wire colours differ by maker. Use the cell's own sheet", SRC["ads"]],
        ["Load cell <code>S-</code>", "ADS1220 <code>AIN1</code>", "", SRC["ads"]],
        ["ADS1220 <code>AVDD</code> and <code>DVDD</code>", "Nano <code>5V</code>", "Both supplies accept 2.3 to 5.5 V", SRC["ads"]],
        ["ADS1220 <code>AVSS</code>, <code>DGND</code>, <code>CLK</code>", "Nano <code>GND</code>", "CLK to ground selects the internal clock", SRC["ads"]],
        ["ADS1220 <code>SCLK</code>", "Nano <code>D13</code>", "SPI mode 1", SRC["ads"] + ", " + SRC["nano"]],
        ["ADS1220 <code>DIN</code>", "Nano <code>D11</code>", "", SRC["ads"]],
        ["ADS1220 <code>DOUT</code>", "Nano <code>D12</code>", "", SRC["ads"]],
        ["ADS1220 <code>CS</code>", "Nano <code>D7</code>", "", SRC["ads"]],
        ["ADS1220 <code>DRDY</code>", "Nano <code>D2</code>", "Falls when a sample is ready", SRC["ads"]],
        ["Hall module <code>+</code>, <code>-</code>, <code>S</code>", "Nano <code>5V</code>, <code>GND</code>, <code>D3</code>", "Supply 4.5 to 24 V, open collector output. D3 is INT1", SRC["hall"] + ", " + SRC["nano"]],
        ["TB6600, motor, supply", "Same as the first drawing", "", SRC["tb"]],
    ]
    dip = dip_svg(["OFF", "ON", "OFF", "ON", "ON", "OFF"], "TB6600 switches: S1 off, S2 on, S3 off, S4 on, S5 on, S6 off")
    html = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Shock Dyno Wiring</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500&family=IBM+Plex+Sans:wght@400;600&family=IBM+Plex+Sans+Condensed:wght@600&display=swap" rel="stylesheet">
<style>{CSS}</style></head><body><div class="sheet">
<header><h1>Shock Dyno Wiring</h1>
<p class="meta">RC shock dyno, firmware <code>shock_dyno_v2.ino</code>. Drawing 1 is the hardware on the bench today. Drawing 2 is the upgrade. Pin names are the ones printed on each board or in its datasheet. The boxes are schematic: pin order on the page is not pin order on the board.</p>
</header>

<section><h2>1. Today: HX711, 50 kg half bridge, TB6600</h2>
<figure><div class="draw">{figure_now()}</div>{LEGEND}
<figcaption>The load cell and two 1 k resistors form the bridge the HX711 reads. The Nano clocks samples out of the HX711 and sends step pulses to the TB6600. The 24 V side only touches the driver and the motor.</figcaption></figure>
<h3>Wire list</h3>
{table(["From", "To", "Check", "Source"], now_rows)}
</section>

<section><h2>Set up before power</h2>
<div class="grid">
<div class="card"><h3>TB6600 switches</h3>
<div class="draw small">{dip}</div>
<p>S1 to S3 set 8 microsteps, 1600 pulses per rev. This matches <code>MICROSTEPS 8</code> in the firmware. S4 to S6 set 1.5 A for a 1.5 to 1.7 A motor.</p>
<p class="meta">Tables from the {SRC["tb"]}. Follow the ON arrow printed on the switch body. Change switches with the 24 V supply off.</p></div>
<div class="card"><h3>Find the load cell wires</h3>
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
<div class="flag"><p><b>Order of power.</b> Wire everything with both supplies off. Plug in USB first and check the load cell reading. Switch on 24 V last. Never unplug a motor wire while 24 V is on.</p></div>
</section>

<section><h2>2. Upgrade: ADS1220, full bridge cell, index sensor</h2>
<figure><div class="draw">{figure_upgrade()}</div>{LEGEND}
<figcaption>The ADS1220 replaces the HX711 and reads a 4 wire load cell at 1000 samples per second over SPI. A hall sensor on the crank gives one pulse per rev so skipped steps get caught. The driver, motor and supply wiring does not change.</figcaption></figure>
<h3>Wire list</h3>
{table(["From", "To", "Check", "Source"], up_rows)}
<p>The Nano has one <code>5V</code> pin and two <code>GND</code> pins. Where several wires share one, join them on a terminal block or a soldered splice. In the firmware set <code>ADC_TYPE 2</code> and <code>USE_INDEX 1</code>.</p>
</section>

<section><h2>What the datasheets did not settle</h2>
<ul>
<li>The TB6600 manual does not give a maximum pulse rate or a minimum pulse width. The firmware holds step pulses at 50 % duty and caps them at 20,000 per second as a cautious choice.</li>
<li>The TB6600 manual says the motor goes free when EN is active, but not which level is active. The firmware assumes <code>D6</code> high means motor off. If the motor never holds, leave <code>EN+</code> and <code>EN-</code> unconnected.</li>
<li>The printed label order on your green HX711 board and on whichever ADS1220 board you buy was not checked. Go by the label next to each pad.</li>
<li>Whether your hall module has its own pull-up resistor is unknown. The firmware turns on the Nano's internal pull-up on <code>D3</code>, which covers both cases.</li>
<li>No source rates the 50 kg cell for pulling as well as pushing. Treat rebound readings on this cell as a functional check only.</li>
</ul></section>
</div></body></html>"""
    return html


if __name__ == "__main__":
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "wiring.html")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write(page())
    print("wrote", os.path.normpath(out))

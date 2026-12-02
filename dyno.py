#!/usr/bin/env python3
"""
dyno.py - PC side of the RC shock dyno (pairs with shock_dyno_esp32.ino or shock_dyno_v2.ino).

Needs:  pip install pyserial numpy matplotlib

Easiest: a numbered menu (check, live force + zero, calibrate, jog, run, board test)
    py dyno.py                 (finds the port; add --port COM7 to force one)
    py dyno.py bench           bare ESP32 check: link, firmware, step pulses and counter
    py dyno.py --sim-ads1220   the whole menu on a pretend dyno, no hardware

Typical session, one command at a time
    python dyno.py info                     check the link and the ADC
    python dyno.py monitor                  live force readout (press on the cell)
    python dyno.py calibrate                tare + known weights -> counts per newton
    python dyno.py phase                    find where full extension is (run once per setup)
    python dyno.py run --name b71_front_35wt
    python dyno.py analyze runs/<folder>    redo the math on a saved run

    python dyno.py predict --piston 4,1.4,400   rough expected damping (holes, mm, cSt)

Add --sim before the command to try everything without hardware
(--sim = today's HX711 setup, --sim-ads1220 = the upgrade).

Conventions
    x   shaft travel from full extension, positive = compressed
    v   shaft speed, positive = compression
    F   force on the load cell, positive = shock pushing back against compression
"""

import argparse
import csv
import json
import math
import os
import sys
import time

import numpy as np

G = 9.80665
NSM_PER_LBSIN = 175.126835          # 1 lbf*s/in in N*s/m
N_PER_LBF = 4.4482216
M_PER_IN = 0.0254

FL_HOMED, FL_NOINDEX, FL_DROPPED, FL_HOSTLOST, FL_ATSPEED, FL_REVERSE, FL_COUNTERR = 1, 2, 4, 8, 16, 32, 64
ADC_FULL_SCALE = 2 ** 23

DEFAULT_CONFIG = {
    "port": None,                   # e.g. "COM5" or "/dev/ttyUSB0"; None = auto-pick
    "baud": 500000,
    "crank_radius_mm": 6.0,         # half the total stroke: the yoke disc's offset. MEASURE THIS.
    "counts_per_newton": None,      # set by `calibrate` (signed)
    "tare_counts": 0.0,             # set by `calibrate`
    "index_offset_deg": 0.0,        # set by `phase`: crank angle of full extension
    "adc_latency_ms": None,         # None = automatic from the ADC type (see adc_latency_s)
    "slip_tolerance_steps": 16,     # index error that counts as a skipped step
    "thermistor": False,            # True if a 10k NTC divider is on A0
    "thermistor_beta": 3950.0,
    "thermistor_r0": 10000.0,
    "thermistor_rseries": 10000.0,
}

# peak shaft speeds, m/s. The HX711 is too slow for the upper range.
DEFAULT_SPEEDS = {"ads1220": "0.02,0.05,0.10,0.15,0.20,0.30,0.40,0.45",
                  "hx711": "0.02,0.04,0.06,0.08,0.10,0.15,0.20"}


def adc_latency_s(cfg):
    """How far behind real time a force sample is when it arrives.
    ADS1220: half of one conversion. HX711: its digital filter needs 4
    output periods to settle, so the delay is taken as 1.75 periods
    (an estimate, not a datasheet number)."""
    if cfg.get("adc_latency_ms") is not None:
        return cfg["adc_latency_ms"] / 1000.0
    sps = float(cfg.get("_adc_sps") or 1000.0)
    return (1.75 if cfg.get("_adc_type") == "hx711" else 0.5) / sps


def desync(rps, sps, lo=0.0, hi=float("inf")):
    """Nudge the crank speed (4 % at most) so ADC samples do not land on the same few
    crank angles every revolution. Only matters with few samples per revolution, and
    only works with the measured sample rate (Dyno.measure_sps): the ADC's own clock
    is often a few percent off what the sketch says."""
    if sps / rps > 150:
        return rps
    for pct in (0, 0.5, -0.5, 1, -1, 1.5, -1.5, 2, -2, 2.5, -2.5, 3, -3, 3.5, -3.5, 4, -4):
        r = rps * (1 + pct / 100.0)
        if not lo <= r <= hi:
            continue
        ratio = sps / r
        if all(abs(ratio * k - round(ratio * k)) > 0.04 for k in (1, 2, 3)):
            return r
    return rps


def raw_repeats(sps):
    """How many 128-sample R readings to average: about 4 s of data, 1 to 8 readings."""
    return max(1, min(8, round(4 * sps / 128)))


def adc_hint(d):
    """What to check when the load cell ADC sends nothing."""
    t = d.info.get("type", "hx711")
    other, n_other, pin = ("ADS1220", 2, "DT") if t == "hx711" else ("HX711", 1, "DRDY")
    n = 1 if t == "hx711" else 2
    return (f"The board runs the {t.upper()} build of the firmware (ADC_TYPE {n}). If the {other} is the "
            f"ADC wired up, set ADC_TYPE {n_other} in shock_dyno_esp32.ino and upload again. Otherwise "
            f"check the {pin} wire to GPIO21 and the ADC's power.")


def rate_note(d):
    """A warning when the ADC sends nothing, or its measured rate is far from the sketch's, else None."""
    if d.info.get("no_samples"):
        return "No samples from the load cell ADC. " + adc_hint(d)
    real, nominal = d.rate(), d.info["sps"]
    if abs(real / nominal - 1) <= 0.25:
        return None
    fix = ""
    if d.info.get("type") == "hx711":
        fix = f" Set HX711_SPS to {10 if real < 30 else 80} in the sketch and upload again."
    return (f"The load cell ADC runs at {real:.1f} samples/s, not the {nominal:.0f} the sketch says.{fix} "
            "Results use the measured rate either way.")


class DynoError(RuntimeError):
    pass


# ----------------------------------------------------------------------------
# Config
# ----------------------------------------------------------------------------

def load_config(path):
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(path):
        with open(path) as f:
            cfg.update(json.load(f))
    return cfg


def save_config(cfg, path):
    with open(path, "w") as f:
        json.dump(cfg, f, indent=2)
    print(f"Saved {path}")


# ----------------------------------------------------------------------------
# Serial link (real)
# ----------------------------------------------------------------------------

def pick_port(requested=None):
    """The serial port to use. With no --port, take the only USB serial port (Bluetooth
    ports are skipped); with several, ask. A port that does not exist gets a plain
    error that lists the ports this computer has."""
    import serial.tools.list_ports
    ports = sorted(serial.tools.list_ports.comports(), key=lambda p: p.device)
    listing = "\n".join(f"  {p.device:8s} {p.description}" for p in ports) or "  none"
    help_ = ("Ports on this computer:\n" + listing +
             "\nThe ESP32 shows in Device Manager under Ports (COM & LPT) as "
             "'Silicon Labs CP210x USB to UART Bridge (COMx)'. Not there: check the USB cable "
             "(it must carry data) and the CP210x driver.")
    if requested:
        if sys.platform.startswith("win") and requested.upper() not in {p.device.upper() for p in ports}:
            raise DynoError(f"{requested} does not exist on this computer.\n{help_}")
        return requested
    usb = [p for p in ports if p.vid is not None]          # Bluetooth COM ports have no USB id
    if len(usb) == 1:
        print(f"Using {usb[0].device} ({usb[0].description}).")
        return usb[0].device
    if not usb:
        raise DynoError(f"No USB serial port found. Is the ESP32 plugged in?\n{help_}")
    if sys.stdin.isatty():
        print("More than one USB serial port:")
        for i, p in enumerate(usb, 1):
            print(f"  {i}  {p.device:8s} {p.description}")
        choice = input("Which one is the dyno? Type its number: ").strip()
        if choice.isdigit() and 1 <= int(choice) <= len(usb):
            return usb[int(choice) - 1].device
    raise DynoError(f"More than one USB serial port. Pick one with --port, e.g. --port {usb[0].device}\n{help_}")


class SerialLink:
    def __init__(self, port, baud):
        import serial
        port = pick_port(port)
        try:
            self.ser = serial.Serial(port, baud, timeout=0.05)
        except serial.SerialException as e:
            if "denied" in str(e).lower() or "busy" in str(e).lower():
                raise DynoError(f"{port} is in use by another program. Close the Arduino Serial Monitor "
                                "(or anything else using the port) and try again.")
            raise DynoError(f"Could not open {port}: {e}")
        time.sleep(2.0)                      # the board may reset when the port opens
        self.ser.reset_input_buffer()
        self.realtime = True

    def write(self, data):
        self.ser.write(data)

    def read(self):
        return self.ser.read(self.ser.in_waiting or 1)

    def close(self):
        self.ser.close()


# ----------------------------------------------------------------------------
# Simulated dyno (for testing the whole chain without hardware)
# ----------------------------------------------------------------------------

class SimLink:
    """Speaks the firmware protocol and makes up data from a known shock."""

    def __init__(self, truth=None, seed=1, adc="hx711"):
        t = {
            "spr": 1600, "sps_nominal": 1000, "adc_clock_error": 0.012,
            "adc": "ads1220", "idx": 1, "filter_s": 0.001,
            "radius_m": 0.006, "index_offset_deg": 37.0,
            "c_comp": 32.0, "c_reb": 46.0,        # N*s/m
            "f_static": 1.2, "k_gas": 40.0,       # N, N/m
            "friction": 0.35,                     # N
            "counts_per_newton": 21900.0, "tare": 12345.0,
            "noise_counts": 120.0, "latency_s": 0.0005,
            "slip_above_rps": None,               # set a number to fake skipped steps
            "max_rps": 12.5, "min_rps": 0.1526, "accel": 6.0,
            "adc_present": True,                  # False = a bare board, nothing wired
        }
        if adc == "hx711":      # today's hardware: slow ADC, no index sensor
            t.update({"adc": "hx711", "sps_nominal": 80, "adc_clock_error": 0.03, "idx": 0,
                      "latency_s": 0.022, "filter_s": 0.025, "counts_per_newton": 1500.0,
                      "noise_counts": 40.0})
        if truth:
            t.update(truth)
        self.t = t
        self.rng = np.random.default_rng(seed)
        self.out = bytearray()
        self.line = b""
        self.time = 0.0
        self.steps = 0.0            # commanded step position (float)
        self.slip = 0.0             # steps the rotor has fallen behind
        self.rps = 0.0
        self.target = 0.0
        self.dir = 1
        self.streaming = False
        self.homed = False
        self.idx_err = 0
        self.seq = 0
        self.flags_sticky = 0
        self.realtime = False

    # shock model -------------------------------------------------------
    def force(self, mech_steps, omega):
        t = self.t
        phi0 = 2 * math.pi * mech_steps / t["spr"] - math.radians(t["index_offset_deg"])
        total = 0.0
        for k in (-0.4, -0.2, 0.0, 0.2, 0.4):      # the ADC filter averages over a window
            phi = phi0 - omega * (t["latency_s"] + k * t["filter_s"])
            x = t["radius_m"] * (1 - math.cos(phi))
            v = t["radius_m"] * omega * math.sin(phi)
            damp = t["c_comp"] * v if v > 0 else t["c_reb"] * v
            total += t["f_static"] + t["k_gas"] * x + damp + t["friction"] * math.tanh(v / 0.002)
        return total / 5

    def counts(self, omega):
        t = self.t
        c = t["tare"] + t["counts_per_newton"] * self.force(self.steps - self.slip, omega)
        c += self.rng.normal(0, t["noise_counts"])
        return int(max(-ADC_FULL_SCALE, min(ADC_FULL_SCALE - 1, round(c))))

    # protocol ----------------------------------------------------------
    def write(self, data):
        self.line += data
        while b"\n" in self.line:
            ln, self.line = self.line.split(b"\n", 1)
            self._command(ln.decode().strip())

    def _say(self, text):
        if not self.streaming:
            self.out += (text + "\r\n").encode()

    def _command(self, ln):
        t = self.t
        if not ln:
            return
        c = ln[0]
        if c == "?":
            self._say(f"DYNO2 spr={t['spr']} idx={t['idx']} sps={t['sps_nominal']} "
                      f"maxrps={t['max_rps']:.3f} minrps={t['min_rps']:.4f} adc={int(t['adc_present'])} type={t['adc']} mcu=esp32 step=1")
        elif c == "G":
            self._say("REG 0E C4 C0 00")
        elif c == "H":
            self.steps = 0.0
            self.slip = 0.0
            self.idx_err = 0
            self.homed = True
            self._say("HOMED" if t["idx"] else "HOMED MANUAL")
        elif c == "D":
            if self.rps > 0:                       # like the firmware: not while pulses run
                self._say("ERR stop first")
                return
            self.dir = -1 if ln[1:2] == "0" else 1
            self._say("OK")
        elif c == "V":
            v = max(0.0, float(ln[1:]))
            if v > 0:
                v = min(max(v, t["min_rps"]), t["max_rps"])
            self.target = v
            self._say("OK")
        elif c == "S":
            if ln[1:2] == "1":
                self.streaming = True
                self.flags_sticky = 0
            else:
                self.streaming = False
                self._say("OK")
        elif c == "R":
            vals = [self.counts(0.0) for _ in range(128)]
            self._say(f"RAW {int(np.mean(vals))} {min(vals)} {max(vals)}")
        elif c == "C":
            self._say("TEMP 512")
        elif c in "EX":
            if c == "X" or ln[1:2] == "0":
                self.rps = self.target = 0.0
                self.homed = False
            self._say("OK")
        elif c == "P":
            self._advance(max(1, int(0.004 * t["sps_nominal"])))
            fl = self.flags_sticky | (FL_REVERSE if self.dir < 0 else 0)
            self._say(f"STAT pos={int(math.floor(self.steps)) % t['spr']} rev=0 idxerr={self.idx_err} "
                      f"flags={fl:X} rps={self.rps:.3f}")

    def _advance(self, n):
        t = self.t
        dt = 1.0 / (t["sps_nominal"] * (1 + t["adc_clock_error"]))
        spr = t["spr"]
        for _ in range(n):
            if self.rps != self.target:
                step = t["accel"] * dt
                if self.rps < self.target:
                    self.rps = min(self.target, max(self.rps, t["min_rps"]) + step)
                else:
                    self.rps = max(self.target, self.rps - step)
                    if self.target == 0 and self.rps < t["min_rps"]:
                        self.rps = 0.0
            before = self.steps - self.slip
            self.steps += self.dir * self.rps * spr * dt
            if t["slip_above_rps"] and self.rps > t["slip_above_rps"]:
                self.slip += 32 * self.rps * dt          # lose 4 full steps per rev
            after = self.steps - self.slip
            if t["idx"] and self.dir > 0 and math.floor(after / spr) != math.floor(before / spr):
                e = int(self.steps) % spr                 # rotor passed the index sensor
                if e > spr // 2:
                    e -= spr
                self.idx_err = max(-127, min(127, e))
            self.time += dt
            if not self.streaming:
                continue
            omega = 2 * math.pi * self.rps * self.dir
            adc = self.counts(omega) & 0xFFFFFF
            pos = int(math.floor(self.steps)) % spr
            t16 = int(self.time / 4e-6) & 0xFFFF
            fl = self.flags_sticky
            if self.homed:
                fl |= FL_HOMED
            if self.rps > 0 and self.rps == self.target:
                fl |= FL_ATSPEED
            if self.dir < 0:
                fl |= FL_REVERSE
            pk = bytearray([0xA5, self.seq, t16 & 0xFF, t16 >> 8, pos & 0xFF, pos >> 8,
                            (adc >> 16) & 0xFF, (adc >> 8) & 0xFF, adc & 0xFF,
                            self.idx_err & 0xFF, fl, 0])
            x = 0
            for b in pk[1:11]:
                x ^= b
            pk[11] = x
            self.out += pk
            self.seq = (self.seq + 1) & 0xFF

    def read(self):
        if not self.out and (self.streaming or self.rps > 0 or self.target > 0):
            self._advance(250)
        data = bytes(self.out)
        self.out.clear()
        return data

    def close(self):
        pass


# ----------------------------------------------------------------------------
# Dyno: commands + packet stream
# ----------------------------------------------------------------------------

class Dyno:
    def __init__(self, link):
        self.link = link
        self.buf = bytearray()
        self.bad_bytes = 0
        self.last_keepalive = time.time()
        self.info = {}

    # --- text commands (stream off) ---
    def cmd(self, text, expect, timeout=3.0):
        self.link.write((text + "\n").encode())
        t0 = time.time()
        acc = b""
        while time.time() - t0 < timeout:
            acc += self.link.read()
            while b"\n" in acc:
                ln, acc = acc.split(b"\n", 1)
                s = ln.decode(errors="replace").strip()
                if s.startswith("ERR") or "ERR" in s[:10]:
                    raise DynoError(f"Dyno says: {s}")
                if s.startswith(expect):
                    return s
        raise DynoError(f"No answer to '{text}'. Check the port, baud rate and that the firmware is loaded.")

    def identify(self, require_adc=True):
        # The board restarts when the port opens and prints a start-up line ("DYNO2 ready"
        # or "DYNO2 ERR ..."). If that line arrives after the first "?", ask again.
        # If it did NOT restart, an earlier session may have left it streaming or turning:
        # X and S0 first stop both (each answers OK, which cmd skips).
        self.link.write(b"X\nS0\n")
        self.drain(0.2)
        for attempt in range(2):
            try:
                s = self.cmd("?", "DYNO2 spr", timeout=4.0)
                break
            except DynoError as e:
                if attempt == 0 and "DYNO2 ERR" in str(e):
                    time.sleep(0.3 if self.link.realtime else 0)
                    continue
                raise
        info = {}
        for part in s.split()[1:]:
            k, v = part.split("=")
            info[k] = v if k in ("type", "mcu") else float(v)
        info["spr"] = int(info["spr"])
        info.setdefault("type", "ads1220")
        info.setdefault("mcu", "nano")
        if info.get("step", 1) == 0:
            raise DynoError("The ESP32 step counter did not start. Reflash the firmware, and check the "
                            "esp32 board package is version 3.x.")
        self.info = info
        if require_adc and not info.get("adc"):
            raise DynoError("The load cell ADC is not answering. Check its power and data wiring. "
                            "(Only the ESP32 plugged in? Use the menu: it opens in dev mode.)")
        return info

    def status(self):
        """The firmware's P reply as numbers: pos, rev, idxerr, flags, rps."""
        s = self.cmd("P", "STAT")
        out = {}
        for part in s.split()[1:]:
            k, v = part.split("=")
            out[k] = int(v, 16) if k == "flags" else float(v)
        return out

    def rate(self):
        """ADC samples per second: measured if known, else what the firmware says."""
        return self.info.get("sps_real") or self.info["sps"]

    def measure_sps(self, seconds=2.0):
        """Time the ADC from the firmware's packet timestamps (stream must be off, motor
        stopped). Its clock can be several percent off, and a stock HX711 board runs at
        10 samples/s whatever the sketch says."""
        nominal = self.info["sps"]
        rows, n = [], 0
        t0 = time.time()
        self.stream_on()
        try:
            while True:
                if self.link.realtime:
                    if time.time() - t0 > seconds:
                        break
                elif n >= seconds * nominal:
                    break
                pk = self.packets()
                if len(pk):
                    rows.append(pk)
                    n += len(pk)
        finally:
            self.stream_off()
        if n < 10:                                        # nothing measured: say so, do not guess
            self.info["no_samples"] = True
            self.info.pop("sps_real", None)
            return None
        self.info.pop("no_samples", None)
        pk = np.concatenate(rows)[2:]                     # the first packets can be stale
        ticks = float(np.sum(np.diff(pk[:, 1]) % 65536))  # 4 us per tick
        samples = float(np.sum(np.diff(pk[:, 0]) % 256))  # counts any dropped packets too
        if ticks <= 0:
            return nominal
        sps = samples / (ticks * 4e-6)
        if not 0.05 * nominal < sps < 20 * nominal:
            return nominal
        self.info["sps_real"] = sps
        return sps

    def wait_stopped(self, timeout=15.0):
        """After V0 the firmware ramps down, and refuses D until the crank has stopped.
        Stream must be off."""
        t0 = time.time()
        while self.status()["rps"] > 0:
            if time.time() - t0 > timeout:
                raise DynoError("The crank did not stop. Press STOP (or X).")
            if self.link.realtime:
                time.sleep(0.1)

    def raw(self, repeats=4):
        # 128 samples per R. A stock HX711 board does 10/s even when the sketch says 80.
        slowest = 10.0 if self.info.get("type") == "hx711" else self.rate()
        timeout = 3.0 + 1.3 * 128 / slowest
        vals, lo, hi = [], [], []
        for _ in range(repeats):
            try:
                p = self.cmd("R", "RAW", timeout=timeout).split()
            except DynoError as e:
                if "No answer" not in str(e):
                    raise
                raise DynoError("No reading from the load cell ADC. " + adc_hint(self))
            vals.append(float(p[1]))
            lo.append(float(p[2]))
            hi.append(float(p[3]))
        return float(np.mean(vals)), min(lo), max(hi)

    def home(self):
        return self.cmd("H", "HOMED", timeout=20.0)

    def temperature(self, cfg):
        if not cfg.get("thermistor"):
            return None
        adc = float(self.cmd("C", "TEMP").split()[1])
        if adc <= 0 or adc >= 1023:
            return None
        r = cfg["thermistor_rseries"] * adc / (1023.0 - adc)
        inv = 1 / 298.15 + math.log(r / cfg["thermistor_r0"]) / cfg["thermistor_beta"]
        return 1 / inv - 273.15

    # --- streaming ---
    def stream_on(self):
        self.buf.clear()
        self.link.write(b"S1\n")

    def stream_off(self):
        self.link.write(b"S0\n")
        t0 = time.time()
        acc = b""
        while time.time() - t0 < 3.0:
            acc += self.link.read()
            if acc.endswith(b"OK\r\n"):
                break
        self.buf.clear()

    def send(self, text):
        self.link.write((text + "\n").encode())

    def keepalive(self):
        if time.time() - self.last_keepalive > 0.4:
            self.link.write(b"K\n")
            self.last_keepalive = time.time()

    def packets(self):
        """Read what has arrived. Returns an (n, 6) int array:
        seq, t16, pos, adc, idxerr, flags."""
        self.keepalive()
        self.buf += self.link.read()
        b = self.buf
        n = len(b)
        i = 0
        good = []
        while True:
            j = b.find(b"\xa5", i)
            if j < 0:
                i = n
                break
            i = j
            if n - i < 12:
                break
            x = 0
            for k in b[i + 1:i + 11]:
                x ^= k
            if x != b[i + 11]:
                i += 1
                self.bad_bytes += 1
                continue
            good.append(bytes(b[i:i + 12]))
            i += 12
        del b[:i]
        if not good:
            return np.zeros((0, 6), dtype=np.int64)
        a = np.frombuffer(b"".join(good), dtype=np.uint8).reshape(-1, 12).astype(np.int64)
        adc = (a[:, 6] << 16) | (a[:, 7] << 8) | a[:, 8]
        adc = np.where(adc >= 0x800000, adc - 0x1000000, adc)
        idx = np.where(a[:, 9] >= 128, a[:, 9] - 256, a[:, 9])
        return np.column_stack([a[:, 1], a[:, 2] | (a[:, 3] << 8), a[:, 4] | (a[:, 5] << 8),
                                adc, idx, a[:, 10]])

    def check(self, pk, cfg, forward=True):
        """Stop the test if the data says something is wrong."""
        if len(pk) == 0:
            return
        fl = int(np.bitwise_or.reduce(pk[:, 5]))
        if fl & FL_HOSTLOST:
            raise DynoError("The dyno stopped itself: it lost contact with the PC.")
        if fl & FL_NOINDEX:
            raise DynoError("Index pulses stopped. The motor stalled or the index sensor failed.")
        if fl & FL_COUNTERR:
            raise DynoError("The ESP32 step counter does not match the commanded speed, so position cannot be "
                            "trusted. Set PIN_STEP_SENSE to a free pin in the firmware and add a jumper from "
                            "GPIO25 to that pin.")
        if forward and self.info.get("idx"):
            worst = int(np.max(np.abs(pk[:, 4])))
            if worst > cfg["slip_tolerance_steps"]:
                raise DynoError(f"The motor skipped steps (index error {worst} steps). "
                                "Lower the top speed, raise motor current, or use SpreadCycle.")
        if np.max(np.abs(pk[:, 3])) > 0.98 * ADC_FULL_SCALE:
            raise DynoError("Load cell reading is at the ADC limit. Check wiring or overload.")

    def record_stage(self, rps, n_cycles, settle_cycles, cfg, forward=True):
        """Go to a crank speed, let it settle, record n_cycles revolutions."""
        spr = self.info["spr"]
        self.send(f"V{rps:.4f}")
        skip = 150                       # packets already in the pipe still carry the old speed
        steady = 0
        phase = "ramp"
        revs = 0.0
        last_pos = None
        keep = []
        dropped = False
        idle_since = time.time()
        while True:
            pk = self.packets()
            if len(pk) == 0:
                if self.link.realtime and time.time() - idle_since > 3.0:
                    raise DynoError("No data from the dyno for 3 s.")
                continue
            idle_since = time.time()
            self.check(pk, cfg, forward)
            if np.any(pk[:, 5] & FL_DROPPED):
                dropped = True
            for row in pk:
                if skip > 0:
                    skip -= 1
                    continue
                pos = int(row[2])
                if phase == "ramp":
                    steady = steady + 1 if (row[5] & FL_ATSPEED) else 0
                    if steady >= 25:
                        phase = "settle"
                        last_pos = pos
                        revs = 0.0
                    continue
                d = (pos - last_pos + spr // 2) % spr - spr // 2
                last_pos = pos
                revs += abs(d) / spr
                if phase == "settle":
                    if revs >= settle_cycles:
                        phase = "record"
                        revs = 0.0
                    continue
                keep.append(row)
                if revs >= n_cycles:
                    return np.array(keep, dtype=np.int64), dropped

    def stop_motor(self, cfg):
        """Ramp to zero and wait until the crank is still."""
        self.send("V0")
        still = 0
        last = None
        t0 = time.time()
        while still < 300:
            pk = self.packets()
            if len(pk) == 0:
                if self.link.realtime and time.time() - t0 > 15:
                    break
                continue
            for row in pk:
                still = still + 1 if row[2] == last else 0
                last = row[2]

    def abort(self):
        try:
            self.link.write(b"X\n")
            time.sleep(0.05 if self.link.realtime else 0)
            self.link.write(b"S0\n")
        except Exception:
            pass

    def drain(self, seconds=0.3):
        """Throw away anything still arriving (leftover packets after a stop)."""
        t0 = time.time()
        while True:
            data = self.link.read()
            if not self.link.realtime or (not data and time.time() - t0 > seconds):
                break
        self.buf.clear()


# ----------------------------------------------------------------------------
# Math
# ----------------------------------------------------------------------------

def unwrap_stage(rows, spr):
    """rows: (n,6) packets -> time [s], crank angle in the step frame [rad], counts."""
    t16 = rows[:, 1]
    dt = np.diff(t16) % 65536
    t = np.concatenate([[0.0], np.cumsum(dt)]) * 4e-6
    pos = rows[:, 2]
    d = (np.diff(pos) + spr // 2) % spr - spr // 2
    steps = np.concatenate([[pos[0]], pos[0] + np.cumsum(d)]).astype(float)
    theta = 2 * np.pi * steps / spr
    return t, theta, rows[:, 3].astype(float)


def stage_signals(rows, spr, cfg, index_offset_deg=None):
    """Crank angle from full extension, travel, speed and force for one stage."""
    if cfg.get("counts_per_newton") in (None, 0):
        raise DynoError("Not calibrated yet. Run: python dyno.py calibrate")
    t, theta_s, counts = unwrap_stage(rows, spr)
    omega, intercept = np.polyfit(t, theta_s, 1)        # the crank turns at constant speed
    resid_deg = float(np.degrees(np.std(theta_s - (omega * t + intercept))))
    off = cfg["index_offset_deg"] if index_offset_deg is None else index_offset_deg
    theta = omega * (t - adc_latency_s(cfg)) + intercept - math.radians(off)
    r = cfg["crank_radius_mm"] / 1000.0
    x = r * (1 - np.cos(theta))
    v = r * omega * np.sin(theta)
    force = (counts - cfg["tare_counts"]) / cfg["counts_per_newton"]
    return {"t": t, "theta": theta, "x": x, "v": v, "F": force,
            "omega": float(omega), "resid_deg": resid_deg}


def binned_loop(theta, values, nbins=72):
    phi = np.mod(theta, 2 * np.pi)
    idx = np.minimum((phi / (2 * np.pi) * nbins).astype(int), nbins - 1)
    sums = np.bincount(idx, weights=values, minlength=nbins)
    cnt = np.bincount(idx, minlength=nbins)
    centers = (np.arange(nbins) + 0.5) * 2 * np.pi / nbins
    with np.errstate(invalid="ignore", divide="ignore"):
        mean = sums / cnt
    return centers, mean, cnt


def peak_pick(sig, window_deg=6.0):
    """Force at four crank angles.
    comp (90 deg) and reb (270 deg): peak shaft speed, shaft at mid stroke.
    ext (0 deg) and cmp_end (180 deg): shaft stopped at each end of the stroke.
    The average of the two end readings is the static force at mid stroke for
    THIS speed, so slow load cell drift between speeds drops out."""
    out = {}
    cyc = np.floor(sig["theta"] / (2 * np.pi))
    phi = np.mod(sig["theta"], 2 * np.pi)
    w = math.radians(window_deg)
    for name, centre in (("comp", np.pi / 2), ("reb", 3 * np.pi / 2), ("ext", 0.0), ("cmp_end", np.pi)):
        d = np.abs(np.angle(np.exp(1j * (phi - centre))))
        m = d < w
        if np.sum(m) < 3:
            raise DynoError("Too few samples near a key crank angle. Record more cycles "
                            "or change the speed slightly.")
        per_cycle = [np.mean(sig["F"][m & (cyc == c)]) for c in np.unique(cyc[m])]
        out[name] = {"v": float(np.mean(sig["v"][m])), "F": float(np.mean(sig["F"][m])),
                     "F_std": float(np.std(per_cycle)) if len(per_cycle) > 1 else 0.0,
                     "samples": int(np.sum(m))}
    out["static"] = 0.5 * (out["ext"]["F"] + out["cmp_end"]["F"])
    return out


SLIP_DRIFT_DEG = 10.0     # force pattern sliding this far against the step count = skipped steps


def phase_drift_deg(sig):
    """How far the force pattern slides against the counted crank angle from the first
    cycle of a stage to the last. A crank that keeps step with the motor gives about 0.
    Skipped steps make the real crank fall behind the count, so the pattern drifts.
    None when the force swing is too small to judge."""
    cyc = np.floor(sig["theta"] / (2 * np.pi))
    phi = np.mod(sig["theta"], 2 * np.pi)
    ids, counts = np.unique(cyc, return_counts=True)
    full = ids[counts >= 0.8 * np.median(counts)]
    ph, amp = [], []
    for c in full:
        m = cyc == c
        a = np.sum(sig["F"][m] * np.cos(phi[m]))
        b = np.sum(sig["F"][m] * np.sin(phi[m]))
        ph.append(math.atan2(a, b))
        amp.append(2 * math.hypot(a, b) / np.sum(m))
    if len(ph) < 3 or np.median(amp) < 0.3:
        return None
    ph = np.unwrap(ph)
    return float(np.degrees(np.max(np.abs(ph - ph[0]))))


def lost_motion(sig, pp, r):
    """Crank angle after each end of the stroke before the damping force picks up
    (reaches 30 percent of its mid-stroke value), and the travel that angle is worth.
    A tight rig with a linear damper picks up at about 17 deg (0.3 mm with a 6 mm crank).
    Slot clearance or slop adds a flat stretch: the shaft stands still until the
    crank takes up the gap, then jumps to speed."""
    centers, f_mean, _ = binned_loop(sig["theta"], sig["F"], nbins=144)
    d = f_mean - pp["static"]
    deg = np.degrees(centers)
    fc = pp["comp"]["F"] - pp["static"]
    fr = pp["reb"]["F"] - pp["static"]
    if fc <= 0 or fr >= 0:
        return None
    with np.errstate(invalid="ignore"):
        a = deg[(deg < 180) & (d > 0.3 * fc)]
        b = deg[(deg > 180) & (d < 0.3 * fr)] - 180
    if not len(a) or not len(b):
        return None
    ang = 0.5 * (float(a[0]) + float(b[0]))
    return ang, 1000 * r * (1 - math.cos(math.radians(ang)))


def linear_fit(v, f):
    v, f = np.asarray(v, float), np.asarray(f, float)
    if len(v) >= 2:
        c, a = np.polyfit(v, f, 1)
        return float(c), float(a)
    return float(f[0] / v[0]), 0.0


def analyze(stages, spr, cfg, fit_max=None):
    """stages: list of (target_rps, rows). Returns the results dictionary."""
    res = {"stages": [], "warnings": []}
    r = cfg["crank_radius_mm"] / 1000.0
    sigs = []
    for rps, rows in stages:
        sig = stage_signals(rows, spr, cfg)
        pp = peak_pick(sig)
        sigs.append((sig, pp))
        drift = phase_drift_deg(sig)
        centers, f_mean, cnt = binned_loop(sig["theta"], sig["F"])
        res["stages"].append({
            "phase_drift_deg": drift, "slipped": drift is not None and drift > SLIP_DRIFT_DEG,
            "target_rps": rps, "rps": sig["omega"] / (2 * np.pi),
            "v_peak": abs(r * sig["omega"]), "comp": pp["comp"], "reb": pp["reb"],
            "static_N": pp["static"], "angle_resid_deg": sig["resid_deg"],
            "loop_theta_deg": np.degrees(centers).tolist(),
            "loop_x_mm": (1000 * r * (1 - np.cos(centers))).tolist(),
            "loop_v": (r * sig["omega"] * np.sin(centers)).tolist(),
            "loop_F": [None if not np.isfinite(q) else float(q) for q in f_mean],
            "work_J_per_cycle": float(np.nansum(f_mean * r * np.sin(centers)) * 2 * np.pi / len(centers)),
        })
    good = [s for s in res["stages"] if not s["slipped"]]
    for s in res["stages"]:
        if s["slipped"]:
            res["warnings"].append(
                f"The motor skipped steps at {s['v_peak']:.2f} m/s: the force pattern slid "
                f"{s['phase_drift_deg']:.0f} degrees against the step count, so force at each crank angle "
                "is meaningless there. Left out of the fit and the tables.")
    if len(good) < 2:
        good = res["stages"]
        res["warnings"].append("Fewer than two clean speeds: every speed is used, results are not reliable.")
    st = good
    lm = None
    for (sig, pp), s in zip(sigs, res["stages"]):
        if any(s is g for g in good):
            lm = lost_motion(sig, pp, r)
            break                                         # the slowest clean speed shows slop best
    res["lost_motion_deg"], res["lost_motion_mm"] = lm if lm else (None, None)
    if lm and lm[1] > 0.8:
        res["warnings"].append(
            f"About {lm[1]:.1f} mm of lost motion at each end of the stroke (force picks up {lm[0]:.0f} deg "
            "after each reversal; a tight rig: about 0.3 mm). Slot clearance or slop: the shaft stands still, "
            "then jumps to speed. Mid-stroke numbers are fine; the speed right after each end is not a sine.")
    static = np.array([s["static_N"] for s in st])
    vc = np.array([s["comp"]["v"] for s in st])
    fc = np.array([s["comp"]["F"] for s in st]) - static      # damping force, compression
    vr = np.array([s["reb"]["v"] for s in st])
    fr = np.array([s["reb"]["F"] for s in st]) - static       # damping force, rebound
    use = np.ones(len(st), bool) if fit_max is None else (np.abs(vc) <= fit_max + 1e-9)
    if not np.any(use):
        use[:] = True
    c_comp, a_comp = linear_fit(vc[use], fc[use])
    c_reb, a_reb = linear_fit(vr[use], fr[use])
    res.update({
        "c_comp_Nsm": c_comp, "c_reb_Nsm": c_reb,
        "c_comp_lbsin": c_comp / NSM_PER_LBSIN, "c_reb_lbsin": c_reb / NSM_PER_LBSIN,
        "static_force_N": float(np.mean(static)),
        "static_drift_N": float(np.max(static) - np.min(static)),
        "friction_N": 0.5 * (a_comp - a_reb),
        "fit_max_m_s": fit_max, "fit_points": int(np.sum(use)),
        "adc_latency_ms": 1000 * adc_latency_s(cfg),
    })
    v_all = np.concatenate([vr, vc])
    order = np.argsort(v_all)
    res["v_table"] = v_all[order].tolist()
    res["F_damp_table"] = np.concatenate([fr, fc])[order].tolist()
    res["F_raw_table"] = np.concatenate([fr + static, fc + static])[order].tolist()
    res["F_std_table"] = np.array([s["reb"]["F_std"] for s in st] + [s["comp"]["F_std"] for s in st])[order].tolist()
    if sum(s["work_J_per_cycle"] for s in st) < 0:
        res["warnings"].append(
            "Force and speed have opposite signs (the shock appears to add energy). "
            "The calibration direction was entered wrong, or the phase check failed.")
    if max(s["angle_resid_deg"] for s in st) > 1.0:
        res["warnings"].append("Crank speed was not steady within a stage (angle scatter over 1 degree).")
    if res["static_drift_N"] > 0.25 * max(1e-9, np.max(np.abs(res["F_damp_table"]))):
        res["warnings"].append(
            f"The load cell zero moved {res['static_drift_N']:.2f} N during the run. "
            "Damping numbers are corrected for it, but the cell or its mount is drifting.")
    return res


def fundamental(theta, f):
    """Least-squares first harmonic of f(theta): f ~ a*cos + b*sin (+ mean, 2nd, 3rd)."""
    cols = [np.ones_like(theta)]
    for k in (1, 2, 3):
        cols += [np.cos(k * theta), np.sin(k * theta)]
    coef, *_ = np.linalg.lstsq(np.column_stack(cols), f, rcond=None)
    return coef[1], coef[2]


def find_full_extension(fwd_rows, rev_rows, spr, cfg):
    """Forward and reverse runs at the same speed are mirror images about the
    crank angle of full extension, for any shock and any ADC delay. Find that
    mirror axis from the first harmonic of each run."""
    c1 = []
    ab = []
    for rows in (fwd_rows, rev_rows):
        sig = stage_signals(rows, spr, cfg, index_offset_deg=0.0)
        a, b = fundamental(sig["theta"], sig["F"])
        ab.append((a, b))
        c1.append(0.5 * (a - 1j * b))
    theta0 = (-0.5 * np.angle(c1[0] * c1[1])) % np.pi
    # Two candidate axes 180 deg apart. The right one has the shock absorbing energy.
    a, b = ab[0]
    if b * math.cos(theta0) - a * math.sin(theta0) < 0:
        theta0 += np.pi
    amp = 2 * abs(c1[0])
    return float(np.degrees(theta0) % 360.0), float(amp)


def hole_piston_force(v, holes, hole_mm, cst, bore_mm=13.0, shaft_mm=3.0, piston_mm=2.0,
                      density=970.0, vented=True):
    """Rough expected damping force [N] for a plain piston with round holes
    (same hole model as the project's damper-force notes: Poiseuille + Sampson
    viscous terms plus entrance/exit losses). No shims, no leak past the piston.
    Compression in a vented shock is capped at about 1 atm x piston area."""
    v = np.asarray(v, float)
    a_ann = math.pi / 4 * ((bore_mm / 1000) ** 2 - (shaft_mm / 1000) ** 2)
    d, length = hole_mm / 1000.0, piston_mm / 1000.0
    mu = cst * 1e-6 * density
    q = a_ann * np.abs(v) / holes
    u = q / (math.pi / 4 * d * d)
    dp = 128 * mu * length * q / (math.pi * d ** 4) + 24 * mu * q / d ** 3 \
        + (0.452 + 0.0364 * length / d + 1.0) * density * u * u / 2
    f = dp * a_ann * np.sign(v)
    if vented:
        f = np.where(v > 0, np.minimum(f, 99000.0 * a_ann), f)
    return f


# ----------------------------------------------------------------------------
# Output
# ----------------------------------------------------------------------------

BLUE, ORANGE = "#2a78d6", "#eb6834"
SURFACE, INK, INK2, GRID = "#fcfcfb", "#0b0b0b", "#52514e", "#e4e3df"
SPEED_RAMP = ["#c5dcf5", "#9cc3ee", "#72a9e6", "#4a90dd", "#2a78d6", "#1f61b3", "#174b8c", "#103766"]
# One colour and one marker per run when runs are overlaid (validated categorical
# order; the marker shape keeps runs apart for colour-blind readers and in print).
RUN_COLORS = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"]
RUN_MARKERS = ["o", "s", "^", "D", "v", "P", "X", "*"]


def pvp_curves(res):
    """Peak velocity curves in the AFCO / Roehrig layout: speed from 0 up,
    compression force positive, rebound force negative, each starting at (0, 0)."""
    v = np.asarray(res["v_table"], float)
    f = np.asarray(res["F_damp_table"], float)
    c, r = v > 0, v < 0
    oc, orb = np.argsort(v[c]), np.argsort(-v[r])
    vc = np.concatenate([[0.0], v[c][oc]])
    fc = np.concatenate([[0.0], f[c][oc]])
    vr = np.concatenate([[0.0], -v[r][orb]])
    fr = np.concatenate([[0.0], f[r][orb]])
    return vc, fc, vr, fr


def draw_pvp(ax, runs, expected=None):
    """Draw runs as AFCO-style peak velocity curves on ax: compression above the
    zero line, rebound below, both against speed from 0. runs = [(label, res), ...],
    at most len(RUN_COLORS). Returns the top speed drawn (0 if nothing)."""
    vmax, drawn = 0.0, 0
    for i, (label, res) in enumerate(runs[:len(RUN_COLORS)]):
        vc, fc, vr, fr = pvp_curves(res)
        if len(vc) < 2 and len(vr) < 2:
            continue
        cc, cr = res.get("c_comp_Nsm"), res.get("c_reb_Nsm")
        if cc is not None and cr is not None:
            label = f"{label}   {cc:.1f} / {cr:.1f} N·s/m"
        kw = dict(color=RUN_COLORS[i], linewidth=2, marker=RUN_MARKERS[i], markersize=6,
                  markevery=slice(1, None), markeredgecolor=SURFACE, markeredgewidth=1)
        ax.plot(vc, fc, label=label, **kw)
        ax.plot(vr, fr, **kw)
        vmax = max(vmax, float(vc.max()), float(vr.max()))
        drawn += 1
    if expected and vmax > 0:
        ve = np.linspace(0, vmax, 61)
        ax.plot(ve, hole_piston_force(ve, **expected), color=INK2, linewidth=1.2, linestyle="--",
                label=f"Estimate: {expected['holes']} x {expected['hole_mm']} mm holes, {expected['cst']:.0f} cSt")
        ax.plot(ve, hole_piston_force(-ve, **expected), color=INK2, linewidth=1.2, linestyle="--")
    ax.axhline(0, color=INK2, linewidth=0.8)
    ax.set_xlim(0, vmax * 1.04 if vmax > 0 else 0.25)
    if vmax > 0:
        where = dict(loc="upper left") if drawn <= 3 else dict(loc="upper left", bbox_to_anchor=(1.01, 1.0))
        ax.legend(frameon=False, fontsize=8.5, title="compression / rebound slope", title_fontsize=8,
                  alignment="left", **where)    # past 3 runs the list would cover the rebound curves
    return vmax


def write_outputs(res, folder, name, meta):
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "fv_table.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["v_m_s", "F_damping_N", "v_in_s", "F_damping_lbf", "F_raw_N", "F_std_N"])
        for v, fd, fraw, sd in zip(res["v_table"], res["F_damp_table"], res["F_raw_table"], res["F_std_table"]):
            w.writerow([f"{v:.5f}", f"{fd:.4f}", f"{v / M_PER_IN:.4f}", f"{fd / N_PER_LBF:.5f}",
                        f"{fraw:.4f}", f"{sd:.4f}"])
    with open(os.path.join(folder, "loops.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["v_peak_m_s", "crank_deg", "x_mm", "v_m_s", "F_raw_N"])
        for s in res["stages"]:
            for th, x, v, fo in zip(s["loop_theta_deg"], s["loop_x_mm"], s["loop_v"], s["loop_F"]):
                if fo is not None:
                    w.writerow([f"{s['v_peak']:.4f}", f"{th:.1f}", f"{x:.4f}", f"{v:.5f}", f"{fo:.4f}"])
    with open(os.path.join(folder, "matlab_table.txt"), "w") as f:
        f.write(matlab_block(res))
    summary = {k: v for k, v in res.items() if k != "stages"}
    summary["name"] = name
    summary["meta"] = meta
    summary["stages"] = [{k: v for k, v in s.items() if not k.startswith("loop_")} for s in res["stages"]]
    with open(os.path.join(folder, "summary.json"), "w") as f:
        json.dump(summary, f, indent=2)
    try:
        plot(res, os.path.join(folder, "plot.png"), name)
    except Exception as e:                                  # plotting must never lose a run
        print(f"(plot skipped: {e})")


def matlab_block(res):
    """Damper table in the layout quarter_car_tabulated.m uses: speeds in in/s
    starting at 0, forces in lb as positive numbers, one row per setting."""
    v = np.array(res["v_table"])
    f = np.array(res["F_damp_table"])
    comp, reb = v > 0, v < 0
    vc, fc = v[comp] / M_PER_IN, f[comp] / N_PER_LBF
    vr, fr = -v[reb][::-1] / M_PER_IN, -f[reb][::-1] / N_PER_LBF
    fmt = lambda a: " ".join(f"{q:.3f}" for q in np.concatenate([[0.0], a]))
    out = ["% Paste into quarter_car_tabulated.m in place of the AFCO tables.",
           "% Speeds in in/s, forces in lb. Measured on the RC shock dyno.",
           f"DAMP_V      = [{fmt(vc)}];", "DAMP_CLICKS = 0;",
           f"DAMP_COMP = [{fmt(fc)}];", f"DAMP_REB  = [{fmt(fr)}];"]
    if not np.allclose(vc, vr, rtol=0.02):
        out.append(f"% Rebound speeds differ slightly from DAMP_V: [{fmt(vr)}]")
    return "\n".join(out) + "\n"


def plot(res, path, name):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams.update({"font.size": 10, "axes.edgecolor": GRID, "axes.labelcolor": INK2,
                         "xtick.color": INK2, "ytick.color": INK2, "text.color": INK,
                         "axes.spines.top": False, "axes.spines.right": False})
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(12, 5), facecolor=SURFACE)
    for a in (a1, a2):
        a.set_facecolor(SURFACE)
        a.grid(True, color=GRID, linewidth=0.8)
        a.set_axisbelow(True)

    clean = [s for s in res["stages"] if not s.get("slipped")] or res["stages"]
    draw_pvp(a1, [(name, res)], res.get("expected"))
    a1.set_xlabel("Shaft speed, m/s")
    a1.set_ylabel("Damping force, N (compression +, rebound -)")
    a1.set_title("Damping force at peak shaft speed", loc="left", fontsize=11)

    n = len(clean)
    for i, s in enumerate(clean):
        col = SPEED_RAMP[min(len(SPEED_RAMP) - 1, int(round(i * (len(SPEED_RAMP) - 1) / max(1, n - 1))))]
        x = np.array(s["loop_x_mm"])
        f = np.array([np.nan if q is None else q for q in s["loop_F"]])
        a2.plot(np.append(x, x[0]), np.append(f, f[0]), color=col, linewidth=2)
    a2.set_xlabel("Shaft travel from full extension, mm")
    a2.set_ylabel("Force on load cell, N")
    a2.set_title(f"Force vs travel, {clean[0]['v_peak']:.2f} to {clean[-1]['v_peak']:.2f} m/s "
                 "(darker = faster)", loc="left", fontsize=11)
    fig.suptitle(name, x=0.01, ha="left", fontsize=13, fontweight="bold")
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    fig.savefig(path, dpi=140, facecolor=SURFACE)
    plt.close(fig)


def print_summary(res):
    print()
    print(f"  {'peak speed':>10}  {'compression':>12}  {'rebound':>10}   (damping force, N)")
    for s in res["stages"]:
        print(f"  {s['v_peak']:>8.3f} m/s  {s['comp']['F'] - s['static_N']:>10.2f} N  "
              f"{s['reb']['F'] - s['static_N']:>8.2f} N" + ("   motor skipped steps: not used" if s.get("slipped") else ""))
    print()
    print(f"  Compression damping  {res['c_comp_Nsm']:7.2f} N·s/m   {res['c_comp_lbsin']:.4f} lb·s/in")
    print(f"  Rebound damping      {res['c_reb_Nsm']:7.2f} N·s/m   {res['c_reb_lbsin']:.4f} lb·s/in")
    print(f"  Static force at mid stroke  {res['static_force_N']:.2f} N")
    print(f"  Seal friction (estimate)    {res['friction_N']:.2f} N")
    print(f"  Load cell zero moved        {res['static_drift_N']:.2f} N during the run")
    print(f"  ADC delay used              {res['adc_latency_ms']:.1f} ms")
    if res.get("lost_motion_mm") is not None:
        print(f"  Lost motion at stroke ends  {res['lost_motion_mm']:.2f} mm "
              f"(force picks up {res['lost_motion_deg']:.0f} deg after each end)")
    for w in res["warnings"]:
        print(f"  WARNING: {w}")


# ----------------------------------------------------------------------------
# Commands
# ----------------------------------------------------------------------------

def open_dyno(args, cfg):
    """Returns (dyno, cfg). cfg gains the ADC type and rate the firmware reports.
    Inside the menu the connection is already open (args.session), so it is reused:
    opening the port again would restart the board."""
    d = getattr(args, "session", None)
    if d is None:
        link = SimLink(adc=args.sim) if args.sim else SerialLink(args.port or cfg["port"], cfg["baud"])
        d = Dyno(link)
        d.identify(require_adc=not getattr(args, "allow_no_adc", False))
    link = d.link
    cfg = dict(cfg)
    cfg["_adc_type"] = d.info["type"]
    cfg["_adc_sps"] = d.rate()
    if args.sim:                       # the fake dyno brings its own calibration
        t = link.t
        cfg.update({"counts_per_newton": t["counts_per_newton"], "tare_counts": t["tare"],
                    "crank_radius_mm": t["radius_m"] * 1000})
    return d, cfg


def saveable(cfg):
    return {k: v for k, v in cfg.items() if not k.startswith("_")}


def parse_expect(text):
    if not text:
        return None
    p = [float(q) for q in text.split(",")]
    keys = ["holes", "hole_mm", "cst", "bore_mm", "shaft_mm", "piston_mm"]
    out = dict(zip(keys, p))
    out["holes"] = int(out["holes"])
    return out


def measure_phase(d, cfg, rps, cycles):
    """Run forward then reverse at one speed and return the crank angle of
    full extension, in degrees after the home position."""
    spr = d.info["spr"]
    rps = desync(rps, d.rate(), d.info["minrps"], d.info["maxrps"])
    rows = {}
    for name, dcmd in (("forward", "D1"), ("reverse", "D0")):
        d.cmd(dcmd, "OK")
        d.stream_on()
        rows[name], _ = d.record_stage(rps, cycles, 2, cfg, forward=(name == "forward"))
        d.stop_motor(cfg)
        d.stream_off()
    d.cmd("D1", "OK")
    return find_full_extension(rows["forward"], rows["reverse"], spr, cfg)


def cmd_info(args, cfg):
    d, cfg = open_dyno(args, cfg)
    i = d.info
    print(f"Board: {i['mcu']}. Load cell ADC: {i['type']}")
    r = cfg["crank_radius_mm"] / 1000.0
    print(f"Steps per rev {i['spr']}, index sensor {'yes' if i['idx'] else 'NO'}, {i['sps']:.0f} samples/s")
    print(f"Crank speed range {i['minrps']:.3f} to {i['maxrps']:.2f} rev/s")
    print(f"With a {cfg['crank_radius_mm']} mm crank that is {2 * math.pi * r * i['minrps']:.3f} "
          f"to {2 * math.pi * r * i['maxrps']:.2f} m/s peak shaft speed")
    print("Step pulse hardware: " + ("started" if i.get("step", 1) else "FAILED"))
    if not i.get("adc"):
        print("Load cell ADC: not answering. Fine if no load cell board is wired yet (dev mode).")
        return
    print("ADC check:", d.cmd("G", "REG") + ("   (should be REG 0E C4 C0 00)" if i["type"] == "ads1220" else ""))
    if d.measure_sps() is None:
        print("ADC rate: no samples arrived in 2 s.")
        print("NOTE: " + adc_hint(d))
        return
    print(f"ADC rate measured: {d.rate():.1f} samples/s (the sketch says {i['sps']:.0f})")
    note = rate_note(d)
    if note:
        print("NOTE: " + note)
    mean, lo, hi = d.raw(raw_repeats(d.rate()))
    print(f"Raw load cell reading {mean:.0f} counts, noise {hi - lo:.0f} counts peak to peak")
    t = d.temperature(cfg)
    if t is not None:
        print(f"Shock temperature {t:.1f} C")


def _clock(d):
    return time.time() if d.link.realtime else d.link.time


def _pause(d, seconds):
    if d.link.realtime:
        time.sleep(seconds)
    else:
        d.link._advance(int(seconds * d.link.t["sps_nominal"]))


def board_test(d, ask=True):
    """Runs the step pulse output slowly and checks the ESP32's counter sees every pulse.
    Needs nothing wired to the board."""
    spr = d.info["spr"]
    rps = 0.25                                   # 400 pulses/s at 1600 per rev: no wrap in 2 s
    print("Board test: the ESP32 sends step pulses on GPIO25 and counts them back.")
    print("Nothing needs to be wired. A wired motor would turn about 3/4 of a turn.")
    if ask and sys.stdin.isatty():
        if not _ask("Go? [Y/n] ", "y").lower().startswith("y"):
            return None
    try:
        d.cmd("X", "OK")
        d.cmd("D1", "OK")
        d.cmd(f"V{rps}", "OK")
        _pause(d, 0.6)                           # past the speed ramp
        a, ta = d.status(), _clock(d)
        _pause(d, 2.0)
        b, tb = d.status(), _clock(d)
    finally:
        d.cmd("V0", "OK")
        _pause(d, 0.2)
        d.cmd("X", "OK")
    counted = int(b["pos"] - a["pos"]) % spr
    expected = rps * spr * (tb - ta)
    ok_count = abs(counted - expected) <= max(0.08 * expected, 15)
    ok_flag = not (int(b["flags"]) & FL_COUNTERR)
    print(f"  Speed reported by the board: {b['rps']:.3f} rev/s (asked for {rps})")
    print(f"  Pulses counted back: {counted} in {tb - ta:.2f} s, expected about {expected:.0f}   "
          + ("OK" if ok_count else "WRONG"))
    print("  The firmware's own counter check: " + ("OK" if ok_flag else "FAILED"))
    if ok_count and ok_flag:
        print("Board test passed. Position tracking will work once the motor is wired.")
    else:
        print("Board test FAILED: the counter is not seeing the step pin. Fix: in the sketch set "
              "PIN_STEP_SENSE to 32, put a jumper wire from GPIO25 to GPIO32, upload, test again.")
    return ok_count and ok_flag


def cmd_bench(args, cfg):
    args.allow_no_adc = True
    d, _ = open_dyno(args, cfg)                 # one connection for both parts
    args.session = d
    cmd_info(args, cfg)
    print()
    ok = board_test(d)
    d.abort()
    if ok is False:
        sys.exit(1)


def cmd_monitor(args, cfg):
    d, cfg = open_dyno(args, cfg)
    cpn = cfg.get("counts_per_newton")
    print("Live reading. Ctrl+C to stop.")
    try:
        for _ in range(args.count) if args.count else iter(int, 1):
            mean, lo, hi = d.raw(1)
            if cpn:
                f = (mean - cfg["tare_counts"]) / cpn
                print(f"\r{f:8.3f} N   {1000 * f / G:8.1f} g   noise {abs((hi - lo) / cpn):.3f} N p-p   ", end="")
            else:
                print(f"\r{mean:10.0f} counts   noise {hi - lo:.0f} p-p   (not calibrated)   ", end="")
            sys.stdout.flush()
    except KeyboardInterrupt:
        pass
    print()


def cmd_calibrate(args, cfg):
    d, cfg = open_dyno(args, cfg)
    input("Take all load off the cell (no shock attached), then press Enter...")
    reps = raw_repeats(d.rate())
    tare, lo, hi = d.raw(reps)
    print(f"Zero = {tare:.0f} counts (noise {hi - lo:.0f} p-p)")
    way = ""
    while way not in ("r", "c"):
        way = input("Will the weights PULL on the cell like a shock in rebound (r, the usual hanging "
                    "weight) or PUSH like a shock in compression (c)? [r/c] ").strip().lower()
    pts = []
    while True:
        s = input("Known mass in grams (blank to finish): ").strip()
        if not s:
            break
        mean, lo, hi = d.raw(reps)
        pts.append((float(s) / 1000.0 * G, mean - tare))
        print(f"   {float(s):.1f} g -> {mean - tare:+.0f} counts")
    if not pts:
        print("No weights entered. Nothing saved.")
        return
    fn = np.array([p[0] for p in pts])
    dc = np.array([p[1] for p in pts])
    slope = float(np.sum(fn * dc) / np.sum(fn * fn))          # counts per newton of applied load
    cpn = slope if way == "c" else -slope
    worst = float(np.max(np.abs(dc - slope * fn)) / abs(slope))
    cfg["tare_counts"] = tare
    cfg["counts_per_newton"] = cpn
    print(f"Calibration: {abs(cpn):.1f} counts per newton. Worst point is off by {worst:.3f} N.")
    if len(pts) < 2:
        print("Tip: use 2 or 3 different weights so a bad point shows up.")
    print("Now run `monitor` and load the cell the OTHER way with the same weight. "
          "It should read the same number with the opposite sign.")
    if not args.sim:
        save_config(saveable(cfg), args.config)


def cmd_phase(args, cfg):
    d, cfg = open_dyno(args, cfg)
    try:
        print("Homing...")
        d.home()
        print(f"Running forward, then reverse, at about {args.rps} rev/s...")
        off, amp = measure_phase(d, cfg, args.rps, args.cycles)
    except (DynoError, KeyboardInterrupt):
        d.abort()
        raise
    print(f"Full extension is {off:.2f} degrees after the home position.")
    if amp < 0.2:
        print("WARNING: the force signal was under 0.2 N, so this angle is not trustworthy. "
              "Use a higher --rps.")
    if not d.info.get("idx"):
        print("No index sensor: `run` repeats this check by itself every time, so nothing is saved.")
    elif not args.sim:
        cfg["index_offset_deg"] = off
        save_config(saveable(cfg), args.config)
    return off


def cmd_predict(args, cfg):
    exp = parse_expect(args.piston)
    speeds = np.array([float(q) for q in args.speeds.split(",")])
    fc = hole_piston_force(speeds, **exp)
    fr = -hole_piston_force(-speeds, **exp)
    print(f"Estimate for {exp['holes']} x {exp['hole_mm']} mm holes, {exp['cst']:.0f} cSt oil "
          f"(bore {exp.get('bore_mm', 13.0)} mm, shaft {exp.get('shaft_mm', 3.0)} mm, "
          f"piston {exp.get('piston_mm', 2.0)} mm thick)")
    print(f"  {'speed':>10}  {'compression':>12}  {'rebound':>10}")
    for v, a, b in zip(speeds, fc, fr):
        print(f"  {v:>6.3f} m/s  {a:>10.2f} N  {b:>8.2f} N")
    lo = speeds[0]
    c0 = -hole_piston_force(-lo, **exp) / lo
    print(f"  Low speed damping about {c0:.1f} N·s/m = {c0 / NSM_PER_LBSIN:.3f} lb·s/in")
    res = {"v_table": np.concatenate([-speeds[::-1], speeds]).tolist(),
           "F_damp_table": np.concatenate([-fr[::-1], fc]).tolist()}
    print()
    print(matlab_block(res).replace("Measured on the RC shock dyno.", "ESTIMATE from hole size and oil, not measured."))


def cmd_run(args, cfg):
    d, cfg = open_dyno(args, cfg)
    if cfg.get("counts_per_newton") in (None, 0):
        raise DynoError("Not calibrated yet. Run: python dyno.py calibrate")
    spr = d.info["spr"]
    if "sps_real" not in d.info:
        d.measure_sps()                    # the real ADC rate sets the speed nudges and the delay
    if d.info.get("no_samples"):
        raise DynoError("No samples from the load cell ADC. " + adc_hint(d))
    sps = d.rate()
    cfg["_adc_sps"] = sps
    note = rate_note(d)
    if note:
        print("NOTE: " + note)
    if sps < 40:
        print(f"The ADC gives only {sps:.0f} samples/s. Each speed takes a while, and the force is "
              "smoothed so much that damping reads low above about 0.02 m/s. Do the HX711 RATE pin "
              "change (80 samples/s) before trusting the numbers.")
    has_index = bool(d.info.get("idx"))
    r = cfg["crank_radius_mm"] / 1000.0
    speeds = sorted(float(q) for q in (args.speeds or DEFAULT_SPEEDS[d.info["type"]]).split(","))
    plan = []
    for v in speeds:
        rps = v / (2 * math.pi * r)
        if rps > d.info["maxrps"] * 1.001:
            print(f"Skipping {v} m/s: needs {rps:.1f} rev/s, the firmware limit is {d.info['maxrps']:.1f}.")
            continue
        if rps < d.info["minrps"]:
            print(f"Skipping {v} m/s: below the slowest crank speed.")
            continue
        plan.append((v, desync(rps, sps, d.info["minrps"], d.info["maxrps"])))
    if not plan:
        raise DynoError("No speeds left to run.")

    temp_start = d.temperature(cfg) if args.temp is None else args.temp
    stages = []
    error = None
    slip_deg = None
    try:
        print("Homing...")
        d.home()
        if not has_index or args.sim:
            # No sensor: find full extension from the shock itself, every run.
            print("Finding full extension (forward, then reverse)...")
            off, amp = measure_phase(d, cfg, args.phase_rps, args.phase_cycles)
            cfg["index_offset_deg"] = off
            print(f"  full extension is {off:.1f} degrees from where the crank started")
            if amp < 0.2:
                print("  WARNING: weak force signal, this angle may be off. Try a higher --phase-rps.")
        d.stream_on()
        for v, rps in plan:
            n = int(min(200, max(5, math.ceil(2.5 * rps), math.ceil(900.0 * rps / sps))))
            nudge = rps * 2 * math.pi * r / v - 1
            print(f"  {v:.3f} m/s  ({rps:.2f} rev/s, {n} cycles"
                  + (f", {100 * nudge:+.1f}% so samples spread round the crank)" if abs(nudge) > 0.001 else ")"))
            rows, dropped = d.record_stage(rps, n, 1 if rps < 1 else 3, cfg)
            if dropped:
                print("    note: some samples were lost on the way to the PC")
            stages.append((rps, rows))
            drift = phase_drift_deg(stage_signals(rows, spr, cfg))
            if drift is not None and drift > SLIP_DRIFT_DEG:
                print(f"    the motor skipped steps at this speed (force pattern slid {drift:.0f} deg "
                      "against the step count). Stopping the sweep here: faster speeds slip more.")
                break
        d.stop_motor(cfg)
        d.stream_off()
        if not has_index and args.check_slip:
            off2, _ = measure_phase(d, cfg, args.phase_rps, args.phase_cycles)
            slip_deg = (off2 - cfg["index_offset_deg"] + 180) % 360 - 180
            print(f"  skipped step check: crank reference moved {slip_deg:+.1f} degrees during the run")
    except KeyboardInterrupt:
        d.abort()
        error = "Stopped by user."
    except DynoError as e:
        d.abort()
        error = str(e)
    if error:
        print(f"STOPPED: {error}")
        if len(stages) < 2:
            raise DynoError("Fewer than two speeds finished, nothing to analyse.")
        print(f"Analysing the {len(stages)} speeds that finished.")
    temp_end = None
    if not error:
        temp_end = d.temperature(cfg) if args.temp is None else args.temp

    stamp = time.strftime("%Y%m%d_%H%M%S")
    folder = os.path.join(args.out, f"{args.name}_{stamp}")
    os.makedirs(folder, exist_ok=True)
    np.savez_compressed(os.path.join(folder, "raw.npz"),
                        rps=np.array([q[0] for q in stages]),
                        lengths=np.array([len(q[1]) for q in stages]),
                        rows=np.concatenate([q[1] for q in stages]), spr=spr,
                        config=json.dumps(cfg))
    res = analyze(stages, spr, cfg, fit_max=args.fit_max)
    res["expected"] = parse_expect(args.expect)
    if slip_deg is not None and abs(slip_deg) > 5:
        res["warnings"].append(f"The crank reference moved {slip_deg:+.1f} degrees during the run. "
                               "The motor probably skipped steps. Lower the top speed.")
    meta = {"note": args.note, "temp_start_C": temp_start, "temp_end_C": temp_end,
            "stopped_early": error, "slip_check_deg": slip_deg, "config": cfg, "time": stamp}
    write_outputs(res, folder, args.name, meta)
    print_summary(res)
    print(f"\nSaved to {folder}")
    return res


def cmd_analyze(args, cfg):
    z = np.load(os.path.join(args.folder, "raw.npz"))
    saved = json.loads(str(z["config"]))
    if not args.use_current_config:
        cfg = saved
    spr = int(z["spr"])
    stages, i = [], 0
    for rps, n in zip(z["rps"], z["lengths"]):
        stages.append((float(rps), z["rows"][i:i + n]))
        i += n
    if args.latency_ms is not None:
        cfg["adc_latency_ms"] = args.latency_ms
    res = analyze(stages, spr, cfg, fit_max=args.fit_max)
    res["expected"] = parse_expect(args.expect)
    name = os.path.basename(os.path.normpath(args.folder))
    write_outputs(res, args.folder, name, {"reanalysed": True, "config": cfg})
    print_summary(res)


# ----------------------------------------------------------------------------
# Menu: one connection, numbered choices (py dyno.py)
# ----------------------------------------------------------------------------

def _ask(prompt, default=""):
    s = input(prompt).strip()                 # EOFError ends the menu
    return s or default


def _key():
    """A key pressed during the live readout, or None.
    Windows: any key, no Enter needed. Elsewhere: type the letter, then Enter."""
    if os.name == "nt":
        import msvcrt
        return msvcrt.getwch().lower() if msvcrt.kbhit() else None
    if not sys.stdin.isatty():
        return None
    import select
    ready, _, _ = select.select([sys.stdin], [], [], 0)
    return (sys.stdin.readline().strip().lower() or "\r")[:1] if ready else None


def menu_zero(d, cfg, args, counts=None):
    """Make the present reading the new zero and save it."""
    if counts is None:
        counts, lo, hi = d.raw(raw_repeats(d.rate()))
    cfg["tare_counts"] = float(counts)
    print(f"Zeroed at {counts:.0f} counts.")
    if not args.sim:
        save_config(saveable(cfg), args.config)


def menu_live(d, cfg, args):
    cpn = cfg.get("counts_per_newton")
    if os.name == "nt":
        print("Live reading. Press Z to zero it, Q to go back to the menu.")
    else:
        print("Live reading. Type z + Enter to zero it, q + Enter or Ctrl+C to go back.")
    limit = None if sys.stdin.isatty() else 10           # piped input: a short demo run
    n = 0
    try:
        while limit is None or n < limit:
            mean, lo, hi = d.raw(1)
            n += 1
            if cpn:
                f = (mean - cfg["tare_counts"]) / cpn
                print(f"\r{f:8.3f} N   {1000 * f / G:8.1f} g   noise {abs((hi - lo) / cpn):.3f} N p-p   ", end="")
            else:
                print(f"\r{mean:10.0f} counts   noise {hi - lo:.0f} p-p   (not calibrated)   ", end="")
            sys.stdout.flush()
            k = _key()
            if k == "z":
                print()
                menu_zero(d, cfg, args)
            elif k in ("q", "\x1b", "\r"):
                break
    except KeyboardInterrupt:
        pass
    print()


def menu_jog(d, cfg):
    r = cfg["crank_radius_mm"] / 1000.0
    per_rev = 2 * math.pi * r
    vmax = per_rev * d.info["maxrps"]
    print(f"Jog. Type a peak shaft speed in m/s (up to {vmax:.2f}), or:")
    print("  0 = ramp to a stop    R = reverse (when stopped)    X = emergency stop, driver off")
    print("  Enter = stop and go back to the menu")
    print(f"With the {cfg['crank_radius_mm']:g} mm offset, 1 rev/s = {per_rev:.3f} m/s.")
    reverse = False
    rps = 0.0
    try:
        while True:
            state = ("reverse" if reverse else "forward") + (f", {rps:.2f} rev/s" if rps else ", stopped")
            s = _ask(f"jog [{state}] > ").lower()
            try:
                if s in ("", "q"):
                    break
                if s == "x":
                    d.cmd("X", "OK")
                    rps = 0.0
                    print("Stopped. Driver off.")
                    continue
                if s == "r":
                    if rps:
                        print("Stop first: type 0.")
                        continue
                    d.wait_stopped()                   # the crank may still be ramping down
                    reverse = not reverse
                    d.cmd("D0" if reverse else "D1", "OK")
                    continue
                try:
                    v = float(s)
                except ValueError:
                    print("Type a speed in m/s, 0, R, X, or press Enter.")
                    continue
                if v <= 0:
                    d.cmd("V0", "OK")
                    print("Ramping down.")
                    rps = 0.0
                    continue
                want = v / per_rev
                if want > d.info["maxrps"]:
                    print(f"Limited to {vmax:.2f} m/s, the firmware's top step rate.")
                    want = d.info["maxrps"]
                want = max(want, d.info["minrps"])
                d.cmd(f"V{want:.4f}", "OK")
                rps = want
                print(f"  {rps:.2f} rev/s ({rps * 60:.0f} rpm) = {rps * per_rev:.3f} m/s peak shaft speed")
            except DynoError as e:
                print(f"  {e}")
    except KeyboardInterrupt:
        d.abort()
        print("\nStopped. Driver off.")
        return
    except EOFError:
        d.abort()
        raise
    if rps:                                    # ramp down, then let the motor go
        d.cmd("V0", "OK")
        time.sleep(rps / 6.0 + 0.3 if d.link.realtime else 0)
    d.cmd("E0", "OK")
    d.cmd("D1", "OK")                          # tests expect forward


def menu_run(d, cfg, args):
    if cfg.get("counts_per_newton") in (None, 0):
        print("Calibrate first (option 4).")
        return
    name = _ask("Test name, e.g. b71_front_35wt: ")
    name = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in name)
    if not name:
        print("No name given. Back to the menu.")
        return
    default = DEFAULT_SPEEDS[d.info["type"]]
    speeds = _ask(f"Peak shaft speeds in m/s, comma separated [{default}]: ", default)
    note = _ask("Note for this run (Enter for none): ")
    slip = False
    if not d.info.get("idx"):
        slip = _ask("Repeat the full extension check afterwards to catch skipped steps? [Y/n] ",
                    "y").lower().startswith("y")
    run_args = argparse.Namespace(**vars(args))
    run_args.__dict__.update({"name": name, "speeds": speeds, "note": note, "check_slip": slip,
                              "expect": None, "phase_rps": 1.0, "phase_cycles": 10,
                              "fit_max": None, "temp": None, "out": "runs"})
    print("Ctrl+C stops the motor at any time.")
    cmd_run(run_args, cfg)


def cmd_menu(args, cfg):
    args.allow_no_adc = True                  # a bare board opens in dev mode
    d, _ = open_dyno(args, cfg)               # one connection for the whole session
    args.session = d
    if d.info.get("adc"):
        d.measure_sps()
        note = rate_note(d)
        if note:
            print("NOTE: " + note)
    items = [("1", "Check the connection"),
             ("2", "Live force readout (zero it from here too)"),
             ("3", "Zero the load cell now"),
             ("4", "Calibrate with known weights"),
             ("5", "Jog the motor: set a speed, stop"),
             ("6", "Run a test sweep and save the results"),
             ("7", "Board test: step pulses and counter (nothing needs wiring)"),
             ("Q", "Quit (motor off)")]
    needs_adc = "Needs the load cell board, which is not answering. Wire it (docs/wiring.html), then restart the menu."
    try:
        while True:
            _, cfg_now = open_dyno(args, load_config(args.config))
            i = d.info
            r = cfg_now["crank_radius_mm"]
            cal = cfg_now.get("counts_per_newton")
            print()
            print(f"Shock dyno: {i['mcu']}, {i['type']}, {i['spr']} steps/rev, "
                  f"index sensor {'yes' if i.get('idx') else 'no'}")
            print(f"Offset {r:g} mm ({2 * r:g} mm stroke), top speed "
                  f"{2 * math.pi * r / 1000 * i['maxrps']:.2f} m/s. Load cell "
                  + (f"calibrated ({abs(cal):.0f} counts/N)." if cal else "NOT calibrated."))
            if not i.get("adc"):
                print("DEV MODE: no load cell board answering. 1, 5 and 7 work; 2, 3, 4 and 6 need the board.")
            for key, text in items:
                print(f"  {key}  {text}")
            c = _ask("Choose: ").lower()
            try:
                if c in ("2", "3", "4", "6") and not i.get("adc"):
                    print(needs_adc)
                elif c == "1":
                    cmd_info(args, cfg_now)
                elif c == "2":
                    menu_live(d, cfg_now, args)
                elif c == "3":
                    print("Zero it with nothing attached, so a run can still report the shock's gas force.")
                    menu_zero(d, cfg_now, args)
                elif c == "4":
                    cmd_calibrate(args, cfg_now)
                elif c == "5":
                    menu_jog(d, cfg_now)
                elif c == "6":
                    menu_run(d, cfg_now, args)
                elif c == "7":
                    board_test(d)
                elif c == "q":
                    break
                else:
                    print("Type a number from the list, or Q.")
            except DynoError as e:
                print(f"ERROR: {e}")
            except KeyboardInterrupt:
                d.abort()
                print("\nStopped. Driver off.")
            d.drain()
    except (KeyboardInterrupt, EOFError):
        print()
    finally:
        d.abort()
        d.link.close()
        print("Motor off. Bye.")


def main(argv=None):
    p = argparse.ArgumentParser(description="RC shock dyno host program")
    p.add_argument("--port", help="serial port, e.g. COM7. Leave it off to pick the USB port automatically")
    p.add_argument("--config", default="dyno_config.json")
    p.add_argument("--sim", action="store_const", const="hx711", default=None,
                   help="use a simulated dyno like today's hardware (HX711, no index sensor)")
    p.add_argument("--sim-ads1220", dest="sim", action="store_const", const="ads1220",
                   help="use a simulated dyno like the upgrade (ADS1220 + index sensor)")
    sub = p.add_subparsers(dest="command")
    sub.add_parser("menu", help="numbered menu (the default when no command is given)")
    sub.add_parser("bench", help="bare board check: link, firmware, step pulses and counter")
    sub.add_parser("info")
    m = sub.add_parser("monitor")
    m.add_argument("--count", type=int, default=0, help="number of readings (0 = until Ctrl+C)")
    sub.add_parser("calibrate")
    ph = sub.add_parser("phase")
    ph.add_argument("--rps", type=float, default=1.0, help="crank speed for the check, rev/s")
    ph.add_argument("--cycles", type=int, default=10)
    pr = sub.add_parser("predict", help="rough expected damping from hole size and oil")
    pr.add_argument("--piston", required=True,
                    help="HOLES,HOLE_MM,CST[,BORE_MM,SHAFT_MM,PISTON_THICKNESS_MM] e.g. 4,1.4,400")
    pr.add_argument("--speeds", default="0.02,0.05,0.10,0.15,0.20,0.30,0.40,0.50")
    r = sub.add_parser("run")
    r.add_argument("--name", required=True, help="label for this test, e.g. b71_front_35wt")
    r.add_argument("--speeds", default=None, help="peak shaft speeds in m/s, comma separated")
    r.add_argument("--expect", default=None,
                   help="draw an estimate on the plot: HOLES,HOLE_MM,CST e.g. 4,1.4,400")
    r.add_argument("--check-slip", action="store_true",
                   help="no index sensor: repeat the phase check after the run to catch skipped steps")
    r.add_argument("--phase-rps", type=float, default=1.0)
    r.add_argument("--phase-cycles", type=int, default=10)
    r.add_argument("--fit-max", type=float, default=None, help="only fit damping up to this speed, m/s")
    r.add_argument("--temp", type=float, default=None, help="shock body temperature in C, if measured by hand")
    r.add_argument("--note", default="")
    r.add_argument("--out", default="runs")
    a = sub.add_parser("analyze")
    a.add_argument("folder")
    a.add_argument("--fit-max", type=float, default=None)
    a.add_argument("--expect", default=None)
    a.add_argument("--latency-ms", type=float, default=None, help="override the ADC delay")
    a.add_argument("--use-current-config", action="store_true",
                   help="use dyno_config.json instead of the settings saved with the run")
    args = p.parse_args(argv)
    args.command = args.command or "menu"
    cfg = load_config(args.config)
    try:
        return {"menu": cmd_menu, "bench": cmd_bench, "info": cmd_info, "monitor": cmd_monitor, "calibrate": cmd_calibrate,
                "phase": cmd_phase, "run": cmd_run, "analyze": cmd_analyze,
                "predict": cmd_predict}[args.command](args, cfg)
    except DynoError as e:
        print(f"ERROR: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()

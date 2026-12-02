#!/usr/bin/env python3
"""
dyno_gui.py - window for the RC shock dyno. Same commands and math as dyno.py.

    py dyno_gui.py                  real board (finds the USB port)
    py dyno_gui.py --sim-ads1220    pretend dyno, no hardware
    py dyno_gui.py --sim            pretend dyno like today's HX711 setup

Needs:  py -m pip install pyside6 pyserial numpy matplotlib

All serial traffic runs in one background thread (Worker). The window only sends it
requests and draws what comes back, so it never freezes while the dyno works.
STOP (or Esc) writes X straight to the port and interrupts whatever is running.
"""
import argparse
import contextlib
import io
import json
import math
import os
import queue
import re
import sys
import threading
import time

import numpy as np

try:
    from PySide6 import QtCore, QtGui, QtWidgets
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as Canvas
except ImportError as e:
    print(f"Missing a package ({e}). In Command Prompt run:\n    py -m pip install pyside6 matplotlib")
    sys.exit(1)

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import dyno as D  # noqa: E402

LIVE_SECONDS = 10.0
STAGE_LINE = re.compile(r"^\s+\d+\.\d+ m/s\s+\(\d")


# ----------------------------------------------------------------------------
# Background thread: owns the serial link
# ----------------------------------------------------------------------------

class StopLink:
    """Wraps the link so STOP interrupts anything the worker is in the middle of, and
    nothing but the stop commands goes out once STOP is pressed."""

    ALLOWED = (b"X\n", b"S0\n")

    def __init__(self, inner, stop):
        self._inner = inner
        self._stop = stop

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def read(self):
        if self._stop.is_set():
            raise KeyboardInterrupt
        return self._inner.read()

    def write(self, data):
        if self._stop.is_set() and data not in self.ALLOWED:
            raise KeyboardInterrupt
        return self._inner.write(data)


class LogStream(io.TextIOBase):
    """print() from dyno.py goes to the window's log, line by line."""

    def __init__(self, on_line, echo):
        super().__init__()
        self.on_line = on_line
        self.echo = echo
        self.buf = ""
        self.lock = threading.Lock()

    def write(self, s):
        if self.echo is not None:
            try:
                self.echo.write(s)
            except Exception:
                pass
        with self.lock:
            self.buf += s.replace("\r", "\n")
            *lines, self.buf = self.buf.split("\n")
        for ln in lines:
            if ln.strip():
                self.on_line(ln.rstrip())
        return len(s)

    def flush(self):
        pass


class Worker(QtCore.QThread):
    log = QtCore.Signal(str)
    connected = QtCore.Signal(dict)
    disconnected = QtCore.Signal(str)
    samples = QtCore.Signal(object)          # numpy array of raw ADC counts
    status = QtCore.Signal(dict)
    busy = QtCore.Signal(str)                # "" = idle
    result = QtCore.Signal(str, object)
    config = QtCore.Signal(dict)
    progress = QtCore.Signal(int, int)

    def __init__(self, sim=None, config_path="dyno_config.json", bare=False):
        super().__init__()
        self.q = queue.Queue()
        self.stop = threading.Event()
        self.sim = sim
        self.bare = bare
        self.config_path = config_path
        self.d = None
        self.args = None
        self.cfg = None
        self.live = False
        self.rps = 0.0
        self.streaming = False
        self.quitting = False
        self.release_pending = False   # turn the driver off once the crank has stopped
        self.hostlost = False
        self.next_status = 0.0
        self.sim_clock = 0.0
        self.sim_acc = 0.0
        self.run_total = 0
        self.run_done = 0

    # --- called from the window thread ---
    def ask(self, request, **kw):
        self.q.put((request, kw))

    def emergency_stop(self):
        self.stop.set()
        d = self.d
        if d is not None and d.link.realtime:
            try:
                d.link._inner.write(b"X\n")      # straight to the port, not queued
            except Exception:
                pass
        self.ask("estop")

    def line(self, text):
        self.log.emit(text)
        if self.run_total and STAGE_LINE.match(text):
            self.run_done += 1
            self.progress.emit(self.run_done, self.run_total)

    # --- thread body ---
    def run(self):
        while not self.quitting:
            try:
                name, kw = self.q.get(timeout=0.03)
            except queue.Empty:
                name, kw = None, None
            try:
                if name:
                    getattr(self, "do_" + name)(**kw)
                elif self.d is not None:
                    self.idle()
            except KeyboardInterrupt:
                self.after_stop()
            except Exception as e:                     # never let the thread die
                if isinstance(e, D.DynoError) and self.stop.is_set():
                    self.after_stop()                  # STOP cut a command short: not a real error
                    continue
                msg = str(e) if isinstance(e, D.DynoError) else f"{type(e).__name__}: {e}"
                self.log.emit(f"ERROR: {msg}")
                if not name and self.d is not None:    # failed while just watching: the board is gone
                    self.close_link()
                    self.disconnected.emit("Lost the connection")
                    msg = "Lost the connection to the dyno. Check the USB cable, then press Connect.\n\n" + msg
                elif not isinstance(e, D.DynoError) and self.d is not None:
                    try:                               # unexpected: never leave the motor turning
                        self.after_stop("Motor off after an unexpected error.")
                    except Exception:
                        pass
                self.result.emit("error", msg)
                self.busy.emit("")
        self.close_link()

    def after_stop(self, text="STOPPED. Motor off."):
        self.stop.clear()
        if self.d is not None:
            self.d.abort()
            self.d.drain()
        self.streaming = False
        self.rps = 0.0
        self.live = False
        self.release_pending = False          # X has already turned the driver off
        self.run_total = 0
        self.log.emit(text)
        self.result.emit("stopped", None)
        self.busy.emit("")

    def need(self, adc=True):
        if self.d is None:
            raise D.DynoError("Not connected.")
        if adc and not self.d.info.get("adc"):
            raise D.DynoError("Needs the load cell board, which is not answering.")
        if adc and self.d.info.get("no_samples"):
            raise D.DynoError("No samples from the load cell ADC. " + D.adc_hint(self.d))

    # --- stream on while live view is wanted or the motor turns (keeps the PC watchdog armed) ---
    def start_stream(self):
        self.d.stream_on()
        self.streaming = True
        self.hostlost = False                 # the firmware clears its lost-PC flag on S1

    def stop_stream(self):
        self.d.stream_off()
        self.streaming = False

    def sync_stream(self):
        want = self.live or self.rps > 0
        if want and not self.streaming:
            self.start_stream()
        elif not want and self.streaming:
            self.stop_stream()

    @contextlib.contextmanager
    def quiet(self):
        """Text commands only work with the stream off. The PC watchdog only guards the
        motor while the stream is on, so these are refused while the motor turns."""
        if self.rps > 0:
            raise D.DynoError("Stop the motor first.")
        was = self.streaming
        if was:
            self.stop_stream()
        try:
            yield
        finally:
            if was and self.d is not None:
                self.start_stream()

    def sim_tick(self):
        """The simulator only moves when told to: keep it in step with the clock."""
        now = time.time()
        self.sim_acc += min(now - self.sim_clock, 1.0) * self.d.rate()
        self.sim_clock = now
        n = int(self.sim_acc)
        self.sim_acc -= n
        if n:
            self.d.link._advance(n)
        return n

    def idle(self):
        d = self.d
        n = 1 if d.link.realtime else self.sim_tick()
        if self.streaming:
            pk = d.packets() if n else []
            if len(pk):
                if d.info.get("adc"):
                    self.samples.emit(pk[:, 3].copy())
                if int(np.bitwise_or.reduce(pk[:, 5])) & D.FL_HOSTLOST and not self.hostlost:
                    self.hostlost = True
                    self.log.emit("The dyno stopped the motor by itself: it heard nothing from the PC "
                                  "for 2 s (the window was frozen or the PC was busy).")
                    if self.rps:
                        self.rps = 0.0
                        self.release_pending = True
                        self.result.emit("halted", None)
                        self.sync_stream()
            else:
                time.sleep(0.01)
            return
        now = time.time()
        if now > self.next_status:
            self.next_status = now + 1.0
            st = d.status()
            self.status.emit(st)
            if self.release_pending and st.get("rps", 0) == 0:
                self.release_pending = False
                d.cmd("E0", "OK")               # crank has stopped: driver off so the motor stays cool

    # --- requests ---
    def do_connect(self, port=None, sim=None):
        self.busy.emit("Connecting...")
        self.close_link()
        self.sim = sim
        args = argparse.Namespace(port=port, sim=self.sim, config=self.config_path, allow_no_adc=True)
        cfg = D.load_config(self.config_path)
        if self.sim:
            link = D.SimLink(adc=self.sim, truth={"adc_present": not self.bare})
            d = D.Dyno(link)
            d.identify(require_adc=False)
            args.session = d
        d, cfg = D.open_dyno(args, cfg)
        d.link = StopLink(d.link, self.stop)
        args.session = d
        self.d, self.args, self.cfg = d, args, cfg
        self.sim_clock, self.sim_acc = time.time(), 0.0
        self.release_pending = False
        note = None
        if d.info.get("adc"):
            self.busy.emit("Connecting: timing the load cell ADC...")
            if d.measure_sps() is None:
                self.log.emit(f"Load cell ADC: {d.info['type']}, but no samples arrived in 2 s.")
            else:
                self.log.emit(f"Load cell ADC: {d.info['type']}, measured {d.rate():.1f} samples/s.")
            cfg["_adc_sps"] = d.rate()
            note = D.rate_note(d)
            if note:
                self.log.emit("NOTE: " + note)
        info = dict(d.info)
        info["rate"] = d.rate()
        info["note"] = note
        info["port"] = "simulator" if self.sim else (getattr(d.link, "ser", None) and d.link.ser.port)
        self.config.emit(dict(cfg))
        self.connected.emit(info)
        self.busy.emit("")

    def do_disconnect(self):
        self.close_link()
        self.disconnected.emit("Disconnected.")

    def close_link(self):
        if self.d is not None:
            try:
                self.d.abort()
                self.d.link.close()
            except Exception:
                pass
        self.d = None
        self.streaming = False
        self.rps = 0.0
        self.live = False
        self.release_pending = False

    def do_estop(self):
        if self.stop.is_set():
            self.after_stop()                 # nothing caught the STOP yet: do it here
        elif self.d is not None:
            self.d.abort()                    # already handled: just make sure the driver is off

    def do_live(self, on):
        self.need()
        self.live = bool(on)
        self.sync_stream()

    def do_jog(self, rps):
        self.need(adc=False)
        if rps <= 0:
            return self.do_jog_stop()
        rps = min(max(rps, self.d.info["minrps"]), self.d.info["maxrps"])
        self.rps = rps
        self.release_pending = False
        self.sync_stream()                    # stream first: the watchdog guards the motor
        self.d.send(f"V{rps:.4f}")
        self.status.emit({"rps": rps, "commanded": True})

    def do_jog_stop(self):
        if self.d is None:
            return
        self.d.send("V0")                     # the firmware ramps down
        self.rps = 0.0
        self.release_pending = True
        self.sync_stream()
        self.status.emit({"rps": 0.0, "commanded": True})

    def do_reverse(self, on):
        self.need(adc=False)
        with self.quiet():
            self.busy.emit("Waiting for the crank to stop...")
            self.d.wait_stopped()             # the firmware refuses D until it has stopped
            self.d.cmd("D0" if on else "D1", "OK")
        self.busy.emit("")

    def raw_repeats(self):
        return D.raw_repeats(self.d.rate())

    def do_zero(self):
        self.need()
        n = self.raw_repeats()
        self.busy.emit(f"Zeroing (about {n * 128 / self.d.rate():.0f} s)...")
        with self.quiet():
            mean, lo, hi = self.d.raw(n)
        self.cfg["tare_counts"] = float(mean)
        if not self.sim:
            D.save_config(D.saveable(self.cfg), self.config_path)
        self.log.emit(f"Zeroed at {mean:.0f} counts (noise {hi - lo:.0f} p-p).")
        self.config.emit(dict(self.cfg))
        self.busy.emit("")

    def do_raw(self, tag):
        self.need()
        n = self.raw_repeats()
        self.busy.emit(f"Reading the load cell (about {n * 128 / self.d.rate():.0f} s)...")
        with self.quiet():
            mean, lo, hi = self.d.raw(n)
        self.result.emit("raw", {"tag": tag, "mean": mean, "noise": hi - lo})
        self.busy.emit("")

    def do_cal_save(self, tare, points, pull):
        """points: [(grams, counts above zero)]. Same math as dyno.py calibrate."""
        fn = np.array([g / 1000.0 * D.G for g, _ in points])
        dc = np.array([c for _, c in points])
        if np.max(np.abs(dc)) < 50:
            raise D.DynoError("The reading barely changed with the mass on. Check the mass is really "
                              "hanging on (or sitting on) the cell and the cell is wired.")
        slope = float(np.sum(fn * dc) / np.sum(fn * fn))
        cpn = -slope if pull else slope
        worst = float(np.max(np.abs(dc - slope * fn)) / abs(slope))
        self.cfg["tare_counts"] = float(tare)
        self.cfg["counts_per_newton"] = cpn
        if not self.sim:
            D.save_config(D.saveable(self.cfg), self.config_path)
        self.log.emit(f"Calibration: {abs(cpn):.1f} counts per newton. Worst point is off by {worst:.3f} N."
                      + ("" if not self.sim else " (simulator: not saved)"))
        self.config.emit(dict(self.cfg))
        self.result.emit("calibrated", {"cpn": cpn, "worst_N": worst})

    def do_board_test(self):
        self.need(adc=False)
        if self.rps:
            raise D.DynoError("Stop the motor first.")
        self.busy.emit("Board test...")
        self.live = False
        self.sync_stream()
        self.release_pending = False          # the test ends with X: driver off
        ok = D.board_test(self.d, ask=False)
        self.result.emit("board_test", ok)
        self.busy.emit("")

    def do_info(self):
        self.need(adc=False)
        self.busy.emit("Checking...")
        with self.quiet():
            D.cmd_info(self.args, self.cfg)
        self.busy.emit("")

    def do_run(self, name, speeds, note, check_slip):
        self.need()
        if self.cfg.get("counts_per_newton") in (None, 0):
            raise D.DynoError("Calibrate first.")
        if self.rps:
            raise D.DynoError("Stop the motor first.")
        self.busy.emit(f"Running {name}...")
        self.live = False
        self.sync_stream()
        self.d.wait_stopped()                        # a jog may still be ramping down
        self.d.cmd("D1", "OK")                       # tests always run forward
        self.release_pending = False
        r = self.cfg["crank_radius_mm"] / 1000.0
        info = self.d.info
        vals = [float(q) for q in speeds.split(",") if q.strip()]
        self.run_total = sum(1 for v in vals
                             if info["minrps"] <= v / (2 * math.pi * r) <= info["maxrps"] * 1.001)
        self.run_done = 0
        self.progress.emit(0, max(1, self.run_total))
        out = os.path.join(HERE, "runs")
        run_args = argparse.Namespace(**vars(self.args))
        run_args.__dict__.update({"name": name, "speeds": speeds, "note": note, "check_slip": check_slip,
                                  "expect": None, "phase_rps": 1.0, "phase_cycles": 10,
                                  "fit_max": None, "temp": None, "out": out})
        try:
            res = D.cmd_run(run_args, self.cfg)
        finally:
            self.run_total = 0
        stopped = self.stop.is_set()                 # STOP after 2+ speeds: the run still saves
        folders = [os.path.join(out, f) for f in os.listdir(out) if f.startswith(name + "_")]
        res["folder"] = max(folders, key=os.path.getmtime) if folders else out
        res["name"] = name
        self.result.emit("run", res)
        if stopped:
            self.after_stop("STOPPED. Motor off. The speeds that finished were saved.")
        else:
            self.busy.emit("")


# ----------------------------------------------------------------------------
# Plots
# ----------------------------------------------------------------------------

def style(ax, title, xlabel, ylabel):
    ax.set_facecolor(D.SURFACE)
    ax.grid(True, color=D.GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(D.GRID)
    ax.tick_params(colors=D.INK2, labelsize=9)
    ax.set_title(title, loc="left", fontsize=10.5, color=D.INK)
    ax.set_xlabel(xlabel, color=D.INK2, fontsize=9)
    ax.set_ylabel(ylabel, color=D.INK2, fontsize=9)


class PlotCanvas(Canvas):
    def __init__(self):
        fig = Figure(figsize=(6, 3), dpi=100, facecolor=D.SURFACE, layout="constrained")
        super().__init__(fig)
        self.ax = fig.add_subplot(111)
        self.setMinimumHeight(220)


# ----------------------------------------------------------------------------
# Calibrate dialog
# ----------------------------------------------------------------------------

class CalibrateDialog(QtWidgets.QDialog):
    def __init__(self, worker, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Calibrate the load cell")
        self.setMinimumWidth(460)
        self.w = worker
        self.tare = None
        self.points = []
        lay = QtWidgets.QVBoxLayout(self)

        def text(t):
            lbl = QtWidgets.QLabel(t)
            lbl.setWordWrap(True)
            return lbl

        lay.addWidget(text("<b>1.</b> Take all load off the cell (no shock attached)."))
        row = QtWidgets.QHBoxLayout()
        self.zero_btn = QtWidgets.QPushButton("Read zero")
        self.zero_lbl = QtWidgets.QLabel("not read yet")
        row.addWidget(self.zero_btn)
        row.addWidget(self.zero_lbl, 1)
        lay.addLayout(row)

        lay.addWidget(text("<b>2.</b> How do the weights load the cell?"))
        self.pull = QtWidgets.QRadioButton("They hang from it and pull (like a shock in rebound)")
        self.push = QtWidgets.QRadioButton("They sit on it and push (like a shock in compression)")
        self.pull.setChecked(True)
        lay.addWidget(self.pull)
        lay.addWidget(self.push)

        lay.addWidget(text("<b>3.</b> Put on a known mass (weigh it on a kitchen scale), then read it. "
                                       "Use 2 or 3 different masses, as heavy as you have."))
        row = QtWidgets.QHBoxLayout()
        self.grams = QtWidgets.QDoubleSpinBox()
        self.grams.setRange(1, 20000)
        self.grams.setDecimals(1)
        self.grams.setValue(1000)
        self.grams.setSuffix(" g")
        self.read_btn = QtWidgets.QPushButton("Read this mass")
        row.addWidget(self.grams)
        row.addWidget(self.read_btn)
        lay.addLayout(row)
        self.table = QtWidgets.QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["Mass", "Counts above zero"])
        self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setMaximumHeight(130)
        lay.addWidget(self.table)

        self.msg = QtWidgets.QLabel("")
        self.msg.setWordWrap(True)
        lay.addWidget(self.msg)
        btns = QtWidgets.QDialogButtonBox()
        self.save_btn = btns.addButton("Save calibration", QtWidgets.QDialogButtonBox.AcceptRole)
        btns.addButton(QtWidgets.QDialogButtonBox.Cancel)
        btns.rejected.connect(self.reject)
        self.save_btn.clicked.connect(self.save)
        lay.addWidget(btns)

        self.zero_btn.clicked.connect(lambda: self.read("zero"))
        self.read_btn.clicked.connect(lambda: self.read("mass"))
        worker.result.connect(self.on_result)
        worker.busy.connect(self.on_busy)
        self.refresh()

    def read(self, tag):
        self.pending_grams = self.grams.value()
        self.w.ask("raw", tag=tag)

    def on_busy(self, text):
        self.msg.setText(text)
        self.refresh(busy=bool(text))

    def on_result(self, kind, data):
        if kind == "raw":
            if data["tag"] == "zero":
                self.tare = data["mean"]
                self.zero_lbl.setText(f"zero = {self.tare:.0f} counts, noise {data['noise']:.0f} p-p")
            elif self.tare is not None:
                c = data["mean"] - self.tare
                self.points.append((self.pending_grams, c))
                r = self.table.rowCount()
                self.table.insertRow(r)
                self.table.setItem(r, 0, QtWidgets.QTableWidgetItem(f"{self.pending_grams:.1f} g"))
                self.table.setItem(r, 1, QtWidgets.QTableWidgetItem(f"{c:+.0f}"))
            self.refresh()
        elif kind == "calibrated":
            QtWidgets.QMessageBox.information(
                self, "Calibrated",
                f"{abs(data['cpn']):.1f} counts per newton.\nWorst point is off by {data['worst_N']:.3f} N.\n\n"
                "Check it: watch the live force while you load the cell the other way with the same mass. "
                "It should read the same number with the opposite sign.")
            self.accept()

    def refresh(self, busy=False):
        self.zero_btn.setEnabled(not busy)
        self.read_btn.setEnabled(not busy and self.tare is not None)
        self.save_btn.setEnabled(not busy and self.tare is not None and len(self.points) > 0)

    def save(self):
        self.w.ask("cal_save", tare=self.tare, points=self.points, pull=self.pull.isChecked())


# ----------------------------------------------------------------------------
# Main window
# ----------------------------------------------------------------------------

class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, worker, sim=None, port=None):
        super().__init__()
        self.w = worker
        self.sim = sim
        self.info = None
        self.cfg = None
        self.is_busy = False
        self.moving = False
        self.live_buf = np.zeros(0)
        self.live_dirty = False
        self.setWindowTitle("RC Shock Dyno")
        self.resize(1200, 780)

        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        outer = QtWidgets.QVBoxLayout(central)
        outer.setContentsMargins(10, 8, 10, 6)

        # --- top bar ---
        top = QtWidgets.QHBoxLayout()
        self.port_box = QtWidgets.QComboBox()
        self.port_box.setMinimumWidth(300)
        self.refresh_btn = QtWidgets.QToolButton()
        self.refresh_btn.setText("Refresh")
        self.connect_btn = QtWidgets.QPushButton("Connect")
        self.board_lbl = QtWidgets.QLabel("Not connected")
        self.info_btn = QtWidgets.QPushButton("Check connection")
        self.test_btn = QtWidgets.QPushButton("Board test")
        self.stop_btn = QtWidgets.QPushButton("STOP")
        self.stop_btn.setMinimumSize(130, 44)
        self.stop_btn.setToolTip("Stops the motor at once and turns the driver off (Esc)")
        self.stop_btn.setStyleSheet(
            "QPushButton{background:#c9342f;color:white;font-weight:bold;font-size:17px;border-radius:6px}"
            "QPushButton:pressed{background:#9e2622}")
        for wdg in (self.port_box, self.refresh_btn, self.connect_btn):
            top.addWidget(wdg)
        top.addSpacing(12)
        top.addWidget(self.board_lbl, 1)
        top.addWidget(self.info_btn)
        top.addWidget(self.test_btn)
        top.addSpacing(12)
        top.addWidget(self.stop_btn)
        outer.addLayout(top)
        self.dev_lbl = QtWidgets.QLabel(
            "DEV MODE: no load cell board answering. Jog and Board test work; live force, zero, "
            "calibrate and test sweeps need the board.")
        self.dev_lbl.setStyleSheet("background:#faeeda;color:#633806;padding:5px 8px;border-radius:4px")
        self.dev_lbl.hide()
        outer.addWidget(self.dev_lbl)
        self.note_lbl = QtWidgets.QLabel("")
        self.note_lbl.setWordWrap(True)
        self.note_lbl.setStyleSheet("background:#faeeda;color:#633806;padding:5px 8px;border-radius:4px")
        self.note_lbl.hide()
        outer.addWidget(self.note_lbl)

        # --- body: controls left, plots right ---
        body = QtWidgets.QHBoxLayout()
        outer.addLayout(body, 1)
        left = QtWidgets.QVBoxLayout()
        left_w = QtWidgets.QWidget()
        left_w.setLayout(left)
        left_w.setFixedWidth(330)
        body.addWidget(left_w)

        jog = QtWidgets.QGroupBox("Jog the motor")
        jl = QtWidgets.QGridLayout(jog)
        self.speed = QtWidgets.QDoubleSpinBox()
        self.speed.setDecimals(3)
        self.speed.setSingleStep(0.01)
        self.speed.setSuffix(" m/s")
        self.speed.setValue(0.05)
        self.slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.slider.setRange(0, 1000)
        self.speed_lbl = QtWidgets.QLabel("")
        self.speed_lbl.setStyleSheet(f"color:{D.INK2}")
        self.go_btn = QtWidgets.QPushButton("Run at this speed")
        self.halt_btn = QtWidgets.QPushButton("Ramp to a stop")
        self.reverse = QtWidgets.QCheckBox("Reverse")
        jl.addWidget(QtWidgets.QLabel("Peak shaft speed"), 0, 0)
        jl.addWidget(self.speed, 0, 1)
        jl.addWidget(self.slider, 1, 0, 1, 2)
        jl.addWidget(self.speed_lbl, 2, 0, 1, 2)
        jl.addWidget(self.go_btn, 3, 0)
        jl.addWidget(self.halt_btn, 3, 1)
        jl.addWidget(self.reverse, 4, 0)
        left.addWidget(jog)

        cell = QtWidgets.QGroupBox("Load cell")
        cl = QtWidgets.QGridLayout(cell)
        self.force_lbl = QtWidgets.QLabel("--")
        self.force_lbl.setStyleSheet("font-size:26px;font-weight:bold")
        self.force_sub = QtWidgets.QLabel("")
        self.force_sub.setStyleSheet(f"color:{D.INK2}")
        self.live_btn = QtWidgets.QPushButton("Live view")
        self.live_btn.setCheckable(True)
        self.zero_btn = QtWidgets.QPushButton("Zero")
        self.cal_btn = QtWidgets.QPushButton("Calibrate...")
        self.cal_lbl = QtWidgets.QLabel("")
        self.cal_lbl.setWordWrap(True)
        self.cal_lbl.setStyleSheet(f"color:{D.INK2}")
        cl.addWidget(self.force_lbl, 0, 0, 1, 3)
        cl.addWidget(self.force_sub, 1, 0, 1, 3)
        cl.addWidget(self.live_btn, 2, 0)
        cl.addWidget(self.zero_btn, 2, 1)
        cl.addWidget(self.cal_btn, 2, 2)
        cl.addWidget(self.cal_lbl, 3, 0, 1, 3)
        left.addWidget(cell)

        sweep = QtWidgets.QGroupBox("Test sweep")
        sl = QtWidgets.QFormLayout(sweep)
        self.name_edit = QtWidgets.QLineEdit()
        self.name_edit.setPlaceholderText("e.g. b71_front_35wt")
        self.speeds_edit = QtWidgets.QLineEdit()
        self.note_edit = QtWidgets.QLineEdit()
        self.slip_chk = QtWidgets.QCheckBox("Check for skipped steps after")
        self.slip_chk.setToolTip("Finds full extension again after the sweep. If it moved, the motor "
                                 "skipped steps. Only needed without the index sensor.")
        self.slip_chk.setChecked(True)
        self.run_btn = QtWidgets.QPushButton("Run test sweep")
        self.run_btn.setStyleSheet("font-weight:bold;padding:6px")
        self.progress = QtWidgets.QProgressBar()
        self.progress.setTextVisible(True)
        self.progress.setValue(0)
        sl.addRow("Name", self.name_edit)
        sl.addRow("Speeds, m/s", self.speeds_edit)
        sl.addRow("Note", self.note_edit)
        sl.addRow(self.slip_chk)
        sl.addRow(self.run_btn)
        sl.addRow(self.progress)
        left.addWidget(sweep)

        res_row = QtWidgets.QHBoxLayout()
        self.open_btn = QtWidgets.QPushButton("Open a saved run...")
        self.folder_btn = QtWidgets.QPushButton("Show files")
        self.folder_btn.setEnabled(False)
        res_row.addWidget(self.open_btn)
        res_row.addWidget(self.folder_btn)
        left.addLayout(res_row)
        cmp_row = QtWidgets.QHBoxLayout()
        self.compare_btn = QtWidgets.QPushButton("Compare with a saved run...")
        self.compare_btn.setToolTip("Overlay another run on the damping plot (up to 8 runs)")
        self.clear_cmp_btn = QtWidgets.QPushButton("Clear comparison")
        self.clear_cmp_btn.setEnabled(False)
        cmp_row.addWidget(self.compare_btn)
        cmp_row.addWidget(self.clear_cmp_btn)
        left.addLayout(cmp_row)
        self.current = None                      # the run shown first on the damping plot
        self.overlay = []                        # extra runs to compare: [(label, res), ...]
        left.addStretch(1)

        right = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        body.addWidget(right, 1)
        self.live_plot = PlotCanvas()
        style(self.live_plot.ax, "Force vs time (live)", "seconds", "force, N")
        self.live_line, = self.live_plot.ax.plot([], [], color=D.BLUE, linewidth=1.2)
        self.live_plot.ax.set_xlim(-LIVE_SECONDS, 0)
        self.res_plot = PlotCanvas()
        self.draw_results(None)
        self.log = QtWidgets.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(3000)
        self.log.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont))
        right.addWidget(self.live_plot)
        right.addWidget(self.res_plot)
        right.addWidget(self.log)
        right.setSizes([300, 300, 140])

        self.status_conn = QtWidgets.QLabel("Not connected")
        self.status_motor = QtWidgets.QLabel("")
        self.statusBar().addWidget(self.status_conn, 1)
        self.statusBar().addPermanentWidget(self.status_motor)

        # --- wiring ---
        self.refresh_btn.clicked.connect(self.fill_ports)
        self.connect_btn.clicked.connect(self.toggle_connect)
        self.info_btn.clicked.connect(lambda: self.w.ask("info"))
        self.test_btn.clicked.connect(self.board_test)
        self.stop_btn.clicked.connect(self.estop)
        QtGui.QShortcut(QtGui.QKeySequence("Esc"), self, activated=self.estop)
        self.speed.valueChanged.connect(self.speed_changed)
        self.slider.valueChanged.connect(self.slider_changed)
        self.go_btn.clicked.connect(self.jog)
        self.halt_btn.clicked.connect(self.jog_stop)
        self.reverse.toggled.connect(lambda on: self.w.ask("reverse", on=on))
        self.live_btn.toggled.connect(lambda on: self.w.ask("live", on=on))
        self.zero_btn.clicked.connect(self.zero)
        self.cal_btn.clicked.connect(self.calibrate)
        self.run_btn.clicked.connect(self.run_sweep)
        self.open_btn.clicked.connect(self.open_run)
        self.folder_btn.clicked.connect(self.show_files)
        self.compare_btn.clicked.connect(self.add_compare)
        self.clear_cmp_btn.clicked.connect(self.clear_compare)

        w = self.w
        w.log.connect(self.add_log)
        w.connected.connect(self.on_connected)
        w.disconnected.connect(self.on_disconnected)
        w.samples.connect(self.on_samples)
        w.status.connect(self.on_status)
        w.busy.connect(self.on_busy)
        w.result.connect(self.on_result)
        w.config.connect(self.on_config)
        w.progress.connect(self.on_progress)

        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.redraw_live)
        self.timer.start(100)

        self.fill_ports()
        self.update_enabled()
        if sim:
            self.toggle_connect()
        elif port or self.single_usb:
            if port:
                i = self.port_box.findData(port)
                if i < 0:                                # --port that the list does not show
                    self.port_box.insertItem(0, port, port)
                    i = 0
                self.port_box.setCurrentIndex(i)
            self.toggle_connect()

    # --- ports / connection ---
    def fill_ports(self):
        self.port_box.clear()
        self.single_usb = False
        try:
            import serial.tools.list_ports
            ports = sorted(serial.tools.list_ports.comports(), key=lambda p: (p.vid is None, p.device))
        except Exception:
            ports = []
        usb = [p for p in ports if p.vid is not None]
        for p in ports:
            self.port_box.addItem(f"{p.device}   {p.description}", p.device)
        if not ports:
            self.port_box.addItem("No serial ports: plug in the ESP32, then Refresh", None)
        self.port_box.addItem("Simulator: pretend dyno, ADS1220 upgrade", "sim:ads1220")
        self.port_box.addItem("Simulator: pretend dyno, HX711 (today's setup)", "sim:hx711")
        self.single_usb = len(usb) == 1
        if self.sim:
            self.port_box.setCurrentIndex(self.port_box.findData("sim:" + self.sim))

    def toggle_connect(self):
        if self.info is not None:
            self.w.ask("disconnect")
            return
        data = self.port_box.currentData()
        if data is None:                                 # the board may have appeared since the list was made
            self.fill_ports()
            data = self.port_box.currentData()
        if data and data.startswith("sim:"):
            self.w.ask("connect", sim=data[4:])
        else:
            self.w.ask("connect", port=data)

    def on_connected(self, info):
        self.info = info
        maxv = 2 * math.pi * self.radius() * info["maxrps"]
        self.speed.setRange(0.0, round(maxv, 3))
        self.slider.setValue(int(round(1000 * self.speed.value() / max(maxv, 1e-6))))
        self.speeds_edit.setText(D.DEFAULT_SPEEDS[info["type"]])
        dev = not info.get("adc")
        rate = ""
        if info.get("adc"):
            rate = " · NO SAMPLES" if info.get("no_samples") else f" at {info['rate']:.0f}/s"
        self.board_lbl.setText(f"<b>{info['mcu']}</b> · {info['type']}{rate} · {info['spr']} steps/rev · "
                               f"index sensor {'yes' if info.get('idx') else 'no'}")
        self.dev_lbl.setVisible(dev)
        self.note_lbl.setText(info.get("note") or "")
        self.note_lbl.setVisible(bool(info.get("note")))
        self.status_conn.setText(f"Connected: {info.get('port')}" + ("   (dev mode)" if dev else ""))
        self.connect_btn.setText("Disconnect")
        self.speed_changed(self.speed.value())
        self.update_enabled()

    def on_disconnected(self, text):
        self.info = None
        self.moving = False
        self.connect_btn.setText("Connect")
        self.board_lbl.setText("Not connected")
        self.dev_lbl.hide()
        self.note_lbl.hide()
        self.status_conn.setText(text)
        self.status_motor.setText("")
        self.live_btn.setChecked(False)
        self.update_enabled()

    def on_config(self, cfg):
        self.cfg = cfg
        cpn = cfg.get("counts_per_newton")
        self.cal_lbl.setText(f"Calibrated: {abs(cpn):.0f} counts per newton. Zero {cfg.get('tare_counts', 0):.0f}."
                             if cpn else "Not calibrated yet: readings show raw counts.")
        self.live_plot.ax.set_ylabel("force, N" if cpn else "raw counts", color=D.INK2, fontsize=9)
        self.speed_changed(self.speed.value())
        self.update_enabled()

    def radius(self):
        return (self.cfg or D.DEFAULT_CONFIG)["crank_radius_mm"] / 1000.0

    # --- enable / disable ---
    def update_enabled(self):
        on = self.info is not None
        adc = on and bool(self.info.get("adc")) and not self.info.get("no_samples")
        free = on and not self.is_busy
        cal = bool(self.cfg and self.cfg.get("counts_per_newton"))
        need = "Needs the load cell board, which is not answering."
        if on and self.info.get("no_samples"):
            need = self.info.get("note") or need
        self.port_box.setEnabled(not on and not self.is_busy)
        self.refresh_btn.setEnabled(not on and not self.is_busy)
        self.connect_btn.setEnabled(not self.is_busy)
        for b in (self.info_btn, self.test_btn):
            b.setEnabled(free and not self.moving)
        for b in (self.speed, self.slider, self.go_btn):
            b.setEnabled(free)
        self.halt_btn.setEnabled(on and self.moving)
        self.reverse.setEnabled(free and not self.moving)
        self.live_btn.setEnabled(free and adc)
        self.zero_btn.setEnabled(free and adc and not self.moving)
        self.cal_btn.setEnabled(free and adc and not self.moving)
        self.run_btn.setEnabled(free and adc and cal and not self.moving)
        self.slip_chk.setEnabled(on and not self.info.get("idx"))
        for b in (self.live_btn, self.zero_btn, self.cal_btn, self.run_btn):
            b.setToolTip("" if adc else need)
        if adc and not cal:
            self.run_btn.setToolTip("Calibrate first.")

    def on_busy(self, text):
        self.is_busy = bool(text)
        if text:
            self.statusBar().showMessage(text)
        else:
            self.statusBar().clearMessage()
        self.update_enabled()

    # --- actions ---
    def estop(self):
        self.w.emergency_stop()
        self.moving = False
        self.live_btn.blockSignals(True)
        self.live_btn.setChecked(False)
        self.live_btn.blockSignals(False)
        self.update_enabled()

    def speed_changed(self, v):
        if not self.info:
            self.speed_lbl.setText("")
            return
        per_rev = 2 * math.pi * self.radius()
        rps = v / per_rev if per_rev else 0
        txt = f"= {rps:.2f} rev/s, {rps * 60:.0f} rpm"
        if 0 < rps < self.info["minrps"]:
            txt += f"  (slowest is {self.info['minrps'] * per_rev:.3f} m/s)"
        self.speed_lbl.setText(txt)
        maxv = self.speed.maximum() or 1
        self.slider.blockSignals(True)
        self.slider.setValue(int(round(1000 * v / maxv)))
        self.slider.blockSignals(False)

    def slider_changed(self, k):
        self.speed.setValue(self.speed.maximum() * k / 1000.0)

    def jog(self):
        v = self.speed.value()
        if v <= 0:
            return self.jog_stop()
        self.w.ask("jog", rps=v / (2 * math.pi * self.radius()))
        self.moving = True
        self.update_enabled()

    def jog_stop(self):
        self.w.ask("jog_stop")
        self.moving = False
        self.update_enabled()

    def board_test(self):
        self.live_btn.setChecked(False)
        self.w.ask("board_test")

    def zero(self):
        self.w.ask("zero")

    def calibrate(self):
        self.live_btn.setChecked(False)
        CalibrateDialog(self.w, self).exec()

    def run_sweep(self):
        name = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in self.name_edit.text().strip())
        if not name:
            QtWidgets.QMessageBox.warning(self, "Test sweep", "Give the test a name first.")
            return
        self.live_btn.setChecked(False)
        self.reverse.blockSignals(True)
        self.reverse.setChecked(False)               # the worker sets forward for the run
        self.reverse.blockSignals(False)
        self.progress.setValue(0)
        self.w.ask("run", name=name, speeds=self.speeds_edit.text(), note=self.note_edit.text(),
                   check_slip=self.slip_chk.isChecked() and not self.info.get("idx"))

    def pick_run(self, title):
        """Ask for a run folder and load its summary.json. None if cancelled or unreadable."""
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, "Pick a run folder", os.path.join(HERE, "runs"))
        if not folder:
            return None
        try:
            with open(os.path.join(folder, "summary.json")) as f:
                res = json.load(f)
            D.pvp_curves(res)                    # has the tables the plot needs
        except Exception as e:
            QtWidgets.QMessageBox.warning(self, title, f"Could not read a run from that folder ({type(e).__name__}: {e}).")
            return None
        res["folder"] = folder
        return res

    def open_run(self):
        res = self.pick_run("Open run")
        if res is None:
            return
        try:
            self.draw_results(res)
        except Exception as e:
            self.draw_results(None)
            QtWidgets.QMessageBox.warning(self, "Open run", f"Could not plot that run ({type(e).__name__}: {e}).")

    def run_label(self, res, taken):
        label = res.get("name") or os.path.basename(res.get("folder", "")) or "run"
        if label in taken and res.get("folder"):
            label = os.path.basename(res["folder"])
        return label

    def add_compare(self):
        if (self.current is not None) + len(self.overlay) >= len(D.RUN_COLORS):
            QtWidgets.QMessageBox.information(self, "Compare runs", f"The plot holds {len(D.RUN_COLORS)} runs at once. "
                                              "Clear the comparison to start again.")
            return
        res = self.pick_run("Compare runs")
        if res is None:
            return
        shown = [r for _, r in self.overlay] + ([self.current] if self.current else [])
        if any(r.get("folder") and os.path.samefile(r["folder"], res["folder"]) for r in shown
               if os.path.isdir(r.get("folder", ""))):
            QtWidgets.QMessageBox.information(self, "Compare runs", "That run is already on the plot.")
            return
        taken = [lab for lab, _ in self.overlay]
        if self.current:
            taken.append(self.run_label(self.current, []))
        self.overlay.append((self.run_label(res, taken), res))
        self.draw_results(self.current)

    def clear_compare(self):
        self.overlay = []
        self.draw_results(self.current)

    def show_files(self):
        folder = getattr(self, "last_folder", None)
        if folder and os.path.isdir(folder):
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(folder))

    # --- data from the worker ---
    def add_log(self, text):
        self.log.appendPlainText(text)

    def on_status(self, st):
        rps = st.get("rps", 0.0)
        v = rps * 2 * math.pi * self.radius()
        self.status_motor.setText(f"Crank {rps:.2f} rev/s  ({v:.3f} m/s peak)" if rps else "Crank stopped")

    def on_result(self, kind, data):
        if kind == "board_test":
            if data:
                QtWidgets.QMessageBox.information(self, "Board test", "Passed: every step pulse was counted.")
            else:
                QtWidgets.QMessageBox.warning(self, "Board test", "FAILED. See the log for the fix.")
        elif kind == "run":
            self.progress.setValue(self.progress.maximum())
            self.draw_results(data)
        elif kind == "halted":                       # the firmware's watchdog stopped the motor
            self.moving = False
            self.statusBar().showMessage("The dyno stopped the motor by itself (see the log).", 8000)
        elif kind == "stopped":
            self.moving = False
            self.live_btn.blockSignals(True)
            self.live_btn.setChecked(False)
            self.live_btn.blockSignals(False)
        elif kind == "error":
            self.moving = False
            QtWidgets.QMessageBox.warning(self, "Dyno", data)
        self.update_enabled()

    def on_progress(self, done, total):
        self.progress.setMaximum(max(1, total))
        self.progress.setValue(done)
        self.progress.setFormat(f"%v of %m speeds")

    def on_samples(self, counts):
        sps = self.info["rate"] if self.info else 80
        keep = int(LIVE_SECONDS * sps)
        self.live_buf = np.concatenate([self.live_buf, counts.astype(float)])[-keep:]
        self.live_dirty = True

    def to_force(self, counts):
        cfg = self.cfg or {}
        cpn = cfg.get("counts_per_newton")
        if cpn:
            return (counts - cfg.get("tare_counts", 0.0)) / cpn, True
        return counts, False

    def redraw_live(self):
        if not self.live_dirty or not self.info:
            return
        self.live_dirty = False
        sps = self.info["rate"]
        f, cal = self.to_force(self.live_buf)
        n = len(f)
        if n == 0:
            return
        t = (np.arange(n) - (n - 1)) / sps
        step = max(1, n // 2000)
        self.live_line.set_data(t[::step], f[::step])
        lo, hi = float(np.min(f)), float(np.max(f))
        span = max(hi - lo, 0.5 if cal else 200.0)
        mid = (hi + lo) / 2
        self.live_plot.ax.set_ylim(mid - 0.6 * span, mid + 0.6 * span)
        self.live_plot.draw_idle()
        recent = f[-max(1, int(0.25 * sps)):]
        val = float(np.mean(recent))
        if cal:
            self.force_lbl.setText(f"{val:+.2f} N")
            self.force_sub.setText(f"{1000 * val / D.G:+.0f} g    swing over the last second {np.ptp(f[-int(sps):]):.2f} N")
        else:
            self.force_lbl.setText(f"{val:.0f} counts")
            self.force_sub.setText("not calibrated")

    def draw_results(self, res):
        """Damping plot in the AFCO layout: compression above zero, rebound below,
        speed from 0. res is the run shown first; saved runs in self.overlay follow."""
        self.current = res
        ax = self.res_plot.ax
        ax.clear()
        runs = ([(self.run_label(res, []), res)] if res else []) + self.overlay
        if len(runs) == 1:
            title = f"Damping force at peak speed: {runs[0][0]}"
        elif runs:
            title = f"Damping force at peak speed: {len(runs)} runs"
        else:
            title = "Damping force at peak speed"
        style(ax, title, "shaft speed, m/s", "damping force, N (comp +, reb -)")
        if runs:
            D.draw_pvp(ax, runs, res.get("expected") if (res and len(runs) == 1) else None)
        else:
            ax.text(0.5, 0.5, "Run a test sweep, or open a saved run", transform=ax.transAxes,
                    ha="center", va="center", color=D.INK2, fontsize=10)
        if res and res.get("folder"):
            self.last_folder = res["folder"]
            self.folder_btn.setEnabled(True)
        self.clear_cmp_btn.setEnabled(bool(self.overlay))
        self.res_plot.draw_idle()

    def closeEvent(self, ev):
        self.w.emergency_stop()
        self.w.quitting = True
        self.w.wait(3000)
        ev.accept()


def main(argv=None):
    p = argparse.ArgumentParser(description="RC shock dyno window")
    p.add_argument("--port", help="serial port, e.g. COM4. Leave it off to pick the USB port automatically")
    p.add_argument("--config", default=os.path.join(HERE, "dyno_config.json"))
    p.add_argument("--sim", action="store_const", const="hx711", default=None,
                   help="pretend dyno like today's hardware (HX711, no index sensor)")
    p.add_argument("--sim-ads1220", dest="sim", action="store_const", const="ads1220",
                   help="pretend dyno with the ADS1220 upgrade")
    p.add_argument("--sim-bare", action="store_true", help="pretend bare ESP32 (no load cell board)")
    args = p.parse_args(argv)
    if args.sim_bare and not args.sim:
        args.sim = "hx711"

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
    app.setStyle("Fusion")
    worker = Worker(sim=args.sim, config_path=args.config, bare=args.sim_bare)
    sys.stdout = LogStream(worker.line, sys.__stdout__)
    win = MainWindow(worker, sim=args.sim, port=args.port)
    worker.start()
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())

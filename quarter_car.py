"""Quarter-car frequency response for the RC car, fed by dyno damping.

This is the experimental side of MICKSUS. The model and the four channels are
the ones in MICKSUS's ride_freq.py (Personal-Work, v1.59.0), written here in
SI units so dyno numbers go straight in:

      z_s  -- sprung corner mass m_s
       |
      [k_s]  [c]          suspension AT THE WHEEL
       |                  (spring rate and damping times MR squared)
      z_u  -- unsprung mass m_u
       |
      [k_t]               tire as a spring
       |
      z_r  -- road

    m_s z_s" = -k_s (z_s - z_u) - c (z_s' - z_u')
    m_u z_u" =  k_s (z_s - z_u) + c (z_s' - z_u') - k_t (z_u - z_r)

Motion ratio here is SHOCK travel per WHEEL travel (below 1 on an RC car), so
  wheel rate    = spring rate at the shock x MR^2
  wheel damping = dyno damping x MR^2
  wheel force   = shock force x MR   (used for seal friction)

Compression damping is MICKSUS's "bump", rebound is "rebound"; the plots show
the band between them because one linear coefficient cannot be both.

Scale note: MICKSUS's Bode axis stops at 30 Hz (a Baja number). An RC wheel
hops near 45 Hz, so the default axis here runs 0.5 to 150 Hz.
"""

import json
import os
from dataclasses import dataclass

import numpy as np

G = 9.80665                     # m/s^2
LB_KG = 0.45359237              # kg per lb
LBIN_NMM = 0.175126835          # N/mm per lb/in
LBSIN_NSM = 175.126835          # N*s/m per lb*s/in
IN_MM = 25.4

CHANNELS = [                    # MICKSUS order and meaning
    ("body_accel", "Body acceleration: harshness"),
    ("tire_deflection", "Tire deflection: GRIP"),
    ("body_travel", "Body motion: isolation"),
    ("suspension_travel", "Suspension travel used"),
]

F_MIN_HZ, F_MAX_HZ = 0.5, 150.0

# The 1/10 2WD buggy in MICKSUS. Total mass, split and tire rates are Ethan's
# numbers; the rest are PLACEHOLDERS until measured.
RC_DEFAULTS = {
    "total_kg": 1.6,
    "front_pct": 36.0,
    "unsprung_kg_f": 0.080, "unsprung_kg_r": 0.090,
    "spring_nmm_f": 0.55, "spring_nmm_r": 0.40,       # at the shock
    "mr_f": 0.55, "mr_r": 0.60,                       # shock travel / wheel travel
    "tire_nmm_f": 6.53, "tire_nmm_r": 6.867,          # measured
    "c_comp_nsm": 50.0, "c_reb_nsm": 50.0,            # at the shock, used with no runs
    "friction_n": 0.3,                                # per shock, used with no runs
    "spacing_mm": "100, 200, 400",
}
MEASURED_KEYS = {"total_kg", "front_pct", "tire_nmm_f", "tire_nmm_r"}
PLACEHOLDER_KEYS = ["unsprung_kg_f", "unsprung_kg_r", "spring_nmm_f", "spring_nmm_r", "mr_f", "mr_r"]


def frequencies(f_min=F_MIN_HZ, f_max=F_MAX_HZ, n=400):
    return np.logspace(np.log10(f_min), np.log10(f_max), n)


@dataclass
class Corner:
    """One corner, everything AT THE WHEEL, SI: kg, N/m, N*s/m."""
    sprung_kg: float
    unsprung_kg: float
    wheel_rate: float
    tire_rate: float
    c_bump: float
    c_reb: float

    @property
    def critical(self):
        """c_crit = 2 sqrt(k_s m_s), on the sprung mode (MICKSUS convention)."""
        return 2.0 * np.sqrt(self.wheel_rate * self.sprung_kg)

    @property
    def zeta_bump(self):
        return self.c_bump / self.critical

    @property
    def zeta_reb(self):
        return self.c_reb / self.critical

    def modes_hz(self):
        """(body, wheel hop) in Hz from the undamped eigenproblem."""
        m = np.diag([self.sprung_kg, self.unsprung_kg])
        k = np.array([[self.wheel_rate, -self.wheel_rate],
                      [-self.wheel_rate, self.wheel_rate + self.tire_rate]])
        lam = np.linalg.eigvals(np.linalg.solve(m, k))
        f = np.sort(np.sqrt(np.abs(np.real(lam)))) / (2.0 * np.pi)
        return float(f[0]), float(f[1])

    def response(self, freq_hz, c):
        """The four magnitudes per unit road input, as MICKSUS ride_freq.response.
        body_accel is in g per METRE of road; the rest are ratios."""
        f = np.atleast_1d(np.asarray(freq_hz, float))
        s = 1j * 2.0 * np.pi * f
        ks, kt, ms, mu = self.wheel_rate, self.tire_rate, self.sprung_kg, self.unsprung_kg
        a11 = ms * s ** 2 + c * s + ks
        a12 = -(c * s + ks)
        a22 = mu * s ** 2 + c * s + ks + kt
        det = a11 * a22 - a12 * a12
        zs = (-a12 * kt) / det
        zu = (a11 * kt) / det
        return {"freq_hz": f,
                "body_travel": np.abs(zs),
                "body_accel": np.abs(zs * s ** 2) / G,
                "tire_deflection": np.abs(zu - 1.0),
                "suspension_travel": np.abs(zs - zu)}

    def band(self, freq_hz):
        lo = self.response(freq_hz, self.c_bump)
        hi = self.response(freq_hz, self.c_reb)
        out = {"freq_hz": lo["freq_hz"]}
        for key, _ in CHANNELS:
            out[key + "_bump"] = lo[key]
            out[key + "_reb"] = hi[key]
            out[key + "_min"] = np.minimum(lo[key], hi[key])
            out[key + "_max"] = np.maximum(lo[key], hi[key])
        return out

    def poles(self, c):
        """The four poles for damping c, as MATLAB's damp() reports them:
        [(pole, natural frequency Hz, damping ratio), ...], slowest first.
        A conjugate pair is listed once (positive imaginary part)."""
        ms, mu, ks, kt = self.sprung_kg, self.unsprung_kg, self.wheel_rate, self.tire_rate
        a = np.array([[0, 0, 1, 0],
                      [0, 0, 0, 1],
                      [-ks / ms, ks / ms, -c / ms, c / ms],
                      [ks / mu, -(ks + kt) / mu, c / mu, -c / mu]])
        out = []
        for p in sorted(np.linalg.eigvals(a), key=abs):
            if p.imag < -1e-9:
                continue
            wn = abs(p)
            out.append((complex(p), wn / (2 * np.pi), float(-p.real / wn) if wn else 1.0))
        return out


def corner_from_inputs(inp, axle, c_comp_shock, c_reb_shock):
    """Build the wheel-referred corner from dyno-side inputs (SI: kg, N/mm, N*s/m).
    axle is 'f' or 'r'."""
    frac = inp["front_pct"] / 100.0 if axle == "f" else 1.0 - inp["front_pct"] / 100.0
    corner_total = inp["total_kg"] * frac / 2.0
    unsprung = inp["unsprung_kg_" + axle]
    sprung = corner_total - unsprung
    if sprung <= 0:
        raise ValueError(f"unsprung mass ({unsprung:.3f} kg) is not less than the corner mass ({corner_total:.3f} kg)")
    mr = inp["mr_" + axle]
    if mr <= 0:
        raise ValueError("motion ratio must be above 0")
    return Corner(sprung_kg=sprung, unsprung_kg=unsprung,
                  wheel_rate=inp["spring_nmm_" + axle] * 1000.0 * mr ** 2,
                  tire_rate=inp["tire_nmm_" + axle] * 1000.0,
                  c_bump=c_comp_shock * mr ** 2, c_reb=c_reb_shock * mr ** 2)


def bump_speeds(corner, spacings_m):
    """Road speed (m/s) at which evenly spaced bumps drive each mode: v = f x spacing."""
    body, hop = corner.modes_hz()
    return [(s, body * s, hop * s) for s in spacings_m]


def placeholders_left(inp):
    return [k for k in PLACEHOLDER_KEYS if abs(inp.get(k, 0) - RC_DEFAULTS[k]) < 1e-12]


def load_inputs(path):
    inp = dict(RC_DEFAULTS)
    try:
        with open(path) as f:
            saved = json.load(f)
        for k in inp:
            if k in saved and type(saved[k]) in (int, float, str):
                inp[k] = saved[k]
    except (OSError, ValueError):
        pass
    return inp


def save_inputs(path, inp):
    try:
        with open(path, "w") as f:
            json.dump(inp, f, indent=2)
    except OSError:
        pass


# ----------------------------------------------------------------------------
# MATLAB export
# ----------------------------------------------------------------------------

def matlab_script(corner_name, corner, runs, mr, spring_nmm, when=""):
    """A self-contained MATLAB / Octave script for one corner.
    runs = [(name, c_comp_shock, c_reb_shock), ...] in N*s/m at the shock."""
    names = ", ".join("'" + n.replace("'", "''") + "'" for n, _, _ in runs)
    cc = " ".join(f"{c:.4f}" for _, c, _ in runs)
    cr = " ".join(f"{c:.4f}" for _, _, c in runs)
    return f"""% Quarter car, {corner_name} corner, from the RC shock dyno. {when}
% Same equations as MICKSUS matlab/bode/mk_qc_tf.m (that one is in lb and in;
% this one is SI). Needs the Control System Toolbox, or Octave with the
% control package (pkg install -forge control).
if exist('OCTAVE_VERSION', 'builtin'), pkg load control; end

ms = {corner.sprung_kg:.5f};      % sprung mass at this corner, kg
mu = {corner.unsprung_kg:.5f};      % unsprung mass, kg
ks = {corner.wheel_rate:.3f};    % spring rate AT THE WHEEL, N/m  (spring {spring_nmm:.3f} N/mm x MR^2, MR {mr:.3f})
kt = {corner.tire_rate:.1f};    % tire vertical rate, N/m
MR = {mr:.4f};          % shock travel per wheel travel
g  = 9.80665;

run_names = {{{names}}};
c_comp_shock = [{cc}];   % dyno compression slope, N*s/m at the shock
c_reb_shock  = [{cr}];   % dyno rebound slope, N*s/m at the shock
c_comp = c_comp_shock * MR^2;   % at the wheel
c_reb  = c_reb_shock  * MR^2;

c_crit = 2 * sqrt(ks * ms);     % on the sprung mode, as MICKSUS quotes it
fprintf('Body mode (undamped) %.2f Hz, wheel hop %.2f Hz\\n', ...
    sort(sqrt(abs(eig([ks -ks; -ks ks+kt] ./ [ms ms; mu mu])))) / (2*pi));

% transfer functions per unit road input, for each run and each direction
keys = {{'body_accel', 'tire_deflection', 'body_travel', 'suspension_travel'}};
titles = {{'Body acceleration: harshness', 'Tire deflection: GRIP', ...
          'Body motion: isolation', 'Suspension travel used'}};
ylabels = {{'g per mm of road', 'mm per mm of road', 'mm per mm of road', 'mm per mm of road'}};
H = cell(numel(run_names), 2);
for r = 1:numel(run_names)
    cs = [c_comp(r) c_reb(r)];
    fprintf('\\n%s: zeta compression %.2f, rebound %.2f (c_crit %.2f N*s/m at the wheel)\\n', ...
        run_names{{r}}, cs(1) / c_crit, cs(2) / c_crit, c_crit);
    for d = 1:2
        c = cs(d);
        den = conv([ms c ks], [mu c ks + kt]) - [0 0 conv([c ks], [c ks])];
        h.body_travel = tf(kt * [c ks], den);
        h.body_accel = tf(kt * [c ks 0 0] / g / 1000, den);   % g per mm of road
        h.tire_deflection = tf(kt * [0 0 ms c ks] - den, den);
        h.suspension_travel = tf(-kt * ms * [1 0 0], den);
        H{{r, d}} = h;
        p = pole(h.body_travel);
        p = p(imag(p) >= 0);
        [~, i] = sort(abs(p));
        p = p(i);
        if d == 1, label = 'compression'; else, label = 'rebound'; end
        fprintf('  poles at %s damping (what damp() reports):\\n', label);
        for k = 1:numel(p)
            fprintf('    %9.2f %+9.2fi  rad/s   wn %7.2f Hz   zeta %5.2f\\n', ...
                real(p(k)), imag(p(k)), abs(p(k)) / (2*pi), -real(p(k)) / abs(p(k)));
        end
    end
end

% the four MICKSUS channels; solid = compression damping, dashed = rebound
f = logspace(log10({F_MIN_HZ}), log10({F_MAX_HZ}), 400);
w = 2 * pi * f;
colors = lines(numel(run_names));
figure('Name', 'Quarter car, {corner_name} corner');
for k = 1:4
    subplot(2, 2, k); hold on;
    hl = zeros(1, numel(run_names));
    for r = 1:numel(run_names)
        for d = 1:2
            mag = squeeze(bode(H{{r, d}}.(keys{{k}}), w));
            if d == 1, ls = '-'; else, ls = '--'; end
            h_line = semilogx(f, mag, 'LineStyle', ls, 'Color', colors(r, :));
            if d == 1, hl(r) = h_line; end
        end
    end
    set(gca, 'XScale', 'log'); grid on; xlim([f(1) f(end)]);
    title(titles{{k}}); xlabel('frequency (Hz)'); ylabel(ylabels{{k}});
    if k == 1, legend(hl, run_names, 'Interpreter', 'none', 'Location', 'northwest'); end
end

% control-class views for the first run at compression damping
figure('Name', 'Body motion: Bode (dB and phase)');
bode(H{{1, 1}}.body_travel, w);
figure('Name', 'Poles and zeros');
pzmap(H{{1, 1}}.body_travel);
figure('Name', 'Body response to a unit step in the road');
step(H{{1, 1}}.body_travel, H{{1, 2}}.body_travel);
legend('compression damping', 'rebound damping', 'Location', 'southeast');
"""

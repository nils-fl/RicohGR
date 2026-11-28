#!/usr/bin/env python3
"""GR IIIx fw 1.60 spatial settings (Sharpness, Clarity, Shading, PIC, High-ISO NR, Grain).

Offline and read-only. Reads the decoded image at $REPO/work/fwdc243b-v160.decoded.bin
(REPO defaults to this repo), runs firmware functions in
unicorn and checks every Python reimplementation against them. Writes fw-spatial.json to --out
(default: this script's folder). Exit status 1 if any check fails.

Helpers emu.py (unicorn harness) and cap.py (real still ImageTuning built by its own
ctor/Create/Initialize) live next to this script.
"""
import argparse, json, os, struct, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import numpy as np
from emu import Emu, u32, vec, rd, HEAP, STACK, STOP, REPO, FW
from unicorn.arm_const import UC_ARM_REG_R5, UC_ARM_REG_SP, UC_ARM_REG_FP

CHECKS = {}
def check(name, ok, detail=""):
    CHECKS[name] = {"ok": bool(ok), "detail": detail}
    print(("PASS " if ok else "FAIL ") + name + (" - " + detail if detail else ""))

# ---------------------------------------------------------------- ISO index
ISO_TAB = 0x53EFAEAC        # u32 nominal ISO per index (index 32 = ISO 100), Read
def iso_index(sv):          # 0x536dd270 / 0x536ee228: round(8*Sv) - 8 (still: Sv float at C+0xb68)
    return int(8 * sv + (0.5 if sv >= 0 else -0.5)) - 8
def iso_name(i): return u32(ISO_TAB + 4 * i)

# ---------------------------------------------------------------- 1. Sharpness (EdgeEnhancement)
EE = 0x53DC7B60             # still EdgeEnhancement data (cond+0x20 = 0x55018e38[0]), Read
def _tdiv(a, b):
    q = abs(a) // abs(b); return q if (a >= 0) == (b > 0) else -q
def ee_curve(desc, n):      # segment interpreter of 0x536e5864 (Read, verified Emulated)
    w = vec(desc, 5, 'i'); segs = [vec(w[3] + 12 * i, 3, 'i') for i in range(w[2])]
    out, v = [], 0
    for typ, step, ln in segs:
        if len(out) >= n: break
        if typ != 0:
            out += [v] * max(ln, 0); v += step
        else:
            r2, cur = step + 4, v
            for _ in range(max(ln, 0)):
                out.append(cur); cur = v + _tdiv(r2, 8) if r2 >= 0 else v + ((r2 + 7) >> 3); r2 += step
            if ln > 0: v = cur
    out += [v] * (n - len(out))
    return out[:n], w
def ee_table(desc, gain, n, k):
    c, w = ee_curve(desc, n); off = (w[1] * k + 0x20) >> 6
    return [min(w[4], max(0, ((x * gain + 0x80) >> 8) + off)) for x in c]
def ee_tables(sharp, isoidx, bidx=0):
    """sharp = menu step + 4 (0..8). Returns the four LUTs EE writes to regs+0x4f68/5168/5768/5968."""
    r6 = min(isoidx, 0x8F); P = lambda o: u32(u32(EE + o) + 4 * r6)
    g14 = vec(u32(EE + 0x14), 9, 'H'); g4c = vec(u32(EE + 0x4C), 9, 'H')
    br = vec(u32(0x53DC57F4 + 4), u32(0x53DC57F4 + 8), 'H')
    gb = (g4c[4] * br[bidx]) >> 6
    return {
        'g0_scale': ee_table(P(0x18), g14[4], 0x100, 0x40) + ee_table(P(0x1C), g14[4], 0x100, 0x40),
        'g0_tone': ee_table(P(0x0C), g14[sharp], 0x80, 0x40) + ee_table(P(0x10), g14[sharp], 0x80, 0x40),
        'g2_scale': ee_table(P(0x50), gb, 0x100, 0x40) + ee_table(P(0x54), gb, 0x100, br[bidx]),
        'g2_tone': ee_table(P(0x44), g4c[sharp], 0x80, 0x40) + ee_table(P(0x48), g4c[sharp], 0x80, 0x40),
    }
EE_ISO_IDX = (21, 32, 36, 44, 52, 60, 68, 76, 84, 92, 100, 108, 116, 124, 143)
def check_ee(cap):
    bad = []; n = 0
    for sharp in range(9):
        for idx in EE_ISO_IDX:
            R = cap.run(sv=(idx + 8) / 8, cset={0x784: sharp})
            got = {'g0_scale': list(cap.e.r(R + 0x4F68, 0x200)), 'g0_tone': cap.e.v(R + 0x5168, 0x100, 'H'),
                   'g2_scale': list(cap.e.r(R + 0x5768, 0x200)), 'g2_tone': cap.e.v(R + 0x5968, 0x100, 'H')}
            exp = ee_tables(sharp, idx); n += 1
            bad += [(sharp, idx, k) for k in got if got[k] != exp[k]]
    check("sharpness: EE LUTs reimpl == emulated 0x536dd51c", not bad, "%d cases, %d mismatches %s" % (n, len(bad), bad[:3]))

# ---------------------------------------------------------------- 2a. Clarity
CLARITY_TAB = 0x538F1FD4    # 9 rows x 11 u16, Q10, row = step+4 (Read; used by 0x5367c158)
def clarity_rows(): return {s - 4: vec(CLARITY_TAB + 0x16 * s, 11, 'H') for s in range(9)}

# ---------------------------------------------------------------- 2b. Creative shading
SHADE_STILL = {-4: 0x400, -3: 0x5A8, -2: 0x800, -1: 0xB50, 0: None, 1: 0x1428, 2: 0x1966, 3: 0x2000, 4: 0x2850}  # 0x5367b540, Read
ASPECT_SCALE = {0: 1.0, 1: 0.9245, 2: 0.95465, 3: 0.78447}   # SetEffectParameter 0x53503054, Read (rounded)
XOY_S16, XOY_BASE = 0x53EFAE88, 0x53EFD250
def f32(a): return struct.unpack('<f', rd(a, 4))[0]
L = lambda a: np.float32(f32(a))
def xoy_consts(level, aspect, flag):
    """(s16, base, k_y, k_x) chosen in 0x536efbb4 (branch map Read from code)."""
    if level > 8:
        return np.float32(0.0), 0x200, None, None
    s = L(XOY_S16 + 4 * level); base = u32(XOY_BASE + 4 * level); neg = s < 0
    if flag == 1:   ky, kx = (0x536EFED0, 0x536EFED4) if neg else (0x536EFEB4, 0x536EFEA8)
    elif aspect == 0: ky, kx = (0x536EFEC0, 0x536EFEC4) if neg else (0x536EFEAC, 0x536EFEB0)
    elif aspect == 1: ky, kx = (0x536EFEC8, 0x536EFECC) if neg else (0x536EFEB8, 0x536EFEBC)
    elif aspect == 2: ky, kx = (0x536EFED8, 0x536EFED4) if neg else (0x536EFEA4, 0x536EFEA8)
    else: return s, base, np.float32(1.0), np.float32(2.25)
    return s, base, L(ky), L(kx)
def xoy_axis(n, s, base, k, f):
    half = (n - 1) >> 1; out = [0] * n
    hf = np.float32(half); f = np.float32(f)
    for i in range(half + 1):
        t = np.float32(np.float32(-half + i) / hf) * f
        v = int(np.float32(np.float32(np.float32(s * t) * t) * k)) + base
        v = 0x3FF if v >= 0x400 else max(v, 0)
        out[i] = out[n - 1 - i] = v
    return out
def xoy_tables(level, aspect, flag, f, W, H):
    s, base, ky, kx = xoy_consts(level, aspect, flag)
    if level > 8:  # s16 = 0.0 (literal 0x536efea0), base 0x200 -> flat 512
        return [0x200] * W, [0x200] * H
    return xoy_axis(W, s, base, kx, f), xoy_axis(H, s, base, ky, f)
def check_xoy():
    e = Emu(); xt = e.alloc(0x1000); yt = e.alloc(0x1000); st = e.alloc(0x200)
    bad = []; n = 0
    for W, H in ((257, 171), (641, 427), (100, 75)):
        for flag in (0, 1):
            for asp in (0, 1, 2, 3):
                for f in (1.0, ASPECT_SCALE[asp], 0.5):
                    for lv in range(10):
                        e.w(xt, b"\xee" * 0x1000); e.w(yt, b"\xee" * 0x1000); e.w(st, b"\0" * 0x200)
                        e.w8(st + 0x8A, flag); e.w8(st + 0xF2, asp); e.wf(st + 0xF4, f)
                        e.call(0x536EFBB4, xt, yt, W, H, lv, 0, st)
                        gx, gy = e.v(xt, W, 'H'), e.v(yt, H, 'H')
                        ex, ey = xoy_tables(lv, asp, flag, f, W, H); n += 1
                        if (gx, gy) != (ex, ey): bad.append((W, flag, asp, f, lv))
    check("shading: XoY tables reimpl == emulated 0x536efbb4", not bad, "%d cases, %d mismatches %s" % (n, len(bad), bad[:3]))
def xoy_gain_profile(step, aspect=0, flag=0, npts=11):
    """Relative gain v(t)/v(0) along x and y for t=0..1 (centre..edge), and corner product. Inferred meaning."""
    lv = step + 4; W, H = 2 * 1000 + 1, 2 * 1000 + 1
    x, y = xoy_tables(lv, aspect, flag, 1.0, W, H)
    c = 1000; idx = [c + round(i * 1000 / (npts - 1)) for i in range(npts)]
    gx = [round(x[i] / x[c], 4) for i in idx]; gy = [round(y[i] / y[c], 4) for i in idx]
    return {"t": [round(i / (npts - 1), 2) for i in range(npts)], "gain_x": gx, "gain_y": gy,
            "corner": round(gx[-1] * gy[-1], 4), "raw_centre": x[c], "raw_x_edge": x[-1], "raw_y_edge": y[-1]}

# ---------------------------------------------------------------- 3. PIC lens tables (structure Inferred)
PIC = {"radii_u32": (0x53FD632C, 145, 'I'), "curve_8c88_q12": (0x53FD6688, 145, 'H'),
       "curve_8c80_q12": (0x53FD5C70, 145, 'H'), "curve_8c7c_q12_first2048": (0x53F41D7C, 2048, 'H'),
       "grid_8c84_q12_first252": (0x53F57C2C, 252, 'H'), "tab_8c74_q12_first256": (0x53FC05D4, 256, 'H')}

# ---------------------------------------------------------------- 4. High-ISO NR
def nr_resolve(mode, idx, custom=None):
    """Reimplementation of 0x536ee4f8 (C+0x7c3 = mode). Returns NR level 1/2/3 or 5."""
    if mode == 0:  # Auto, 0x536ee228
        iso = iso_name(max(idx, 0))
        if 3200 <= iso <= 40000: return 1
        if 51200 <= iso <= 819200: return 2
        return 5
    if mode == 4:  # Custom, 0x536ede50, per-ISO byte C+0x7c4+band
        b = nr_band(idx); v = custom[b]
        return [1, 2, 3][v] if v <= 2 else 5
    return mode
def nr_band(idx):
    iso = iso_name(idx)
    bands = [100 * 2 ** k for k in range(14)]
    if iso < 100 or iso > 819200: return 0
    return 1 + max(k for k, b in enumerate(bands) if iso >= b)
def check_nr_resolve():
    e = Emu(); C = e.alloc(0x1000); bad = []; n = 0
    def emu(mode, idx, custom=None):
        e.w(C, b"\0" * 0x1000); e.w8(C + 0x7C3, mode); e.wf(C + 0xB68, (idx + 8) / 8.0)
        if custom: e.w(C + 0x7C4, custom)
        return e.call(0x536EE4F8, 0, C)
    for idx in range(0, 0x8A):
        for mode in (0, 1, 2, 3, 5):
            n += 1
            if emu(mode, idx) != nr_resolve(mode, idx): bad.append((mode, idx))
        for v in range(4):
            for b in range(15):
                cu = [3] * 15; cu[b] = v; n += 1
                if emu(4, idx, cu) != nr_resolve(4, idx, cu): bad.append((4, idx, b, v))
    check("NR: mode resolver reimpl == emulated 0x536ee4f8", not bad, "%d cases, %d mismatches %s" % (n, len(bad), bad[:4]))
def lumanr_records():
    base = u32(u32(0x55018D6C)); out = []
    for i in range(144):
        r = rd(base + 24 * i, 24); out.append([r[0], r[1]] + list(struct.unpack('<11H', r[2:24])))
    return out
def colorlpf_record0():
    r = rd(u32(u32(0x55018D58)), 28); p = struct.unpack('<I', r[4:8])[0]
    return {"bytes0_3": list(r[0:4]), "coef9_u16": vec(p, 9, 'H'), "rest": list(r[8:28])}
def check_lumanr_colorlpf(cap):
    recs = lumanr_records(); bad = []
    for idx in list(range(60, 124, 2)) + [83, 84, 91, 92, 99, 100, 107, 108]:
        R = cap.run(sv=(idx + 8) / 8)
        got = cap.e.r8(R + 0x11C0); r = recs[idx]   # neutral look: cond+0x48 = 8, +0x4a = 8 -> record idx = ISO idx
        if got != (r[0] | (r[1] << 4)): bad.append((idx, got, r[:2]))
    check("NR: LumaNr reg byte regs+0x11c0 == rec[0]|rec[1]<<4 of record[ISO idx]", not bad, str(bad[:3]))
    base = u32(u32(0x55018D58)); same = all(rd(base + 28 * i, 28) == rd(base, 28) for i in range(144))
    check("NR: ColorLpf still records identical for all 144 indices (Read)", same)
def check_nr_setting_inert(cap):
    """C+0x7c3 (High-ISO NR) and C+0x798 (PIC) do not change any ImageTuning register."""
    diffs = []
    for sv in (5.0, 10.0, 15.0):
        a = cap.e.r(cap.run(sv=sv), 0x7EE0)
        for off, vals in ((0x7C3, (0, 1, 2, 3, 4, 5)), (0x798, (0, 1))):
            for v in vals:
                b = cap.e.r(cap.run(sv=sv, cset={off: v}), 0x7EE0)
                if a != b: diffs.append((sv, hex(off), v, sum(x != y for x, y in zip(a, b))))
    check("NR/PIC: C+0x7c3 and C+0x798 leave ImageTuning regs unchanged (Emulated)", not diffs, str(diffs[:3]))
def suppress_records():
    """cond+0x34 table (0x53ddddd0 still): [arr k][NR level][ISO idx] -> 24-byte record. Read."""
    S = 0x53DDDDD0; out = {}
    for k in range(4):
        arr = u32(S + 4 * k); lv = [[rd(u32(u32(arr + 4 * m) + 4 * i), 24) for i in range(144)] for m in range(4)]
        out[k] = {"levels_identical": all(lv[m] == lv[0] for m in range(4)),
                  "by_iso_idx": {i: list(lv[0][i][:17]) for i in (32, 40, 48, 56, 64, 72, 80, 88, 96, 104, 112, 120)}}
    return out
PPU_T = [0x550375EC, 0x550375F4, 0x550375E4, 0x550375FC, 0x550375D4, 0x550375BC, 0x550375C4, 0x550375DC]
def ppu_records():
    """PPUNR per-level tables: level j (0..3), sub (0/1): 20-byte rec at T[j][sub]+20*iso, 12-byte at T[4+j][sub]+12*iso. Read."""
    out = {}
    for j in range(4):
        for sub in range(2):
            b20 = u32(PPU_T[j] + 4 * sub); rows = {}
            prev = None
            for i in range(144):
                r = rd(b20 + 20 * i, 20)
                x = {"en": r[0], "b3": r[3], "s8_11": list(r[8:12]), "u16_12_16": list(struct.unpack('<3H', r[12:18]))}
                if x != prev: rows[i] = x; prev = x
            out["level%d_sub%d" % (j, sub)] = rows
    return out

# ---------------------------------------------------------------- 5. Grain
GRAIN_CURVES = {"up": 0x538F19D4, "down": 0x538F1BD4, "s": 0x538F1DD4}   # 256 x s16 each, Read
GRAIN_SCALE = {1: 0x100, 2: 0x80, 3: 0x40}                               # 0x5367ae28..ae3c, r5 = cfg+4
def grain_lut(curve, scale):
    t = vec(curve, 256, 'h')
    return [(i + t[0] + (((t[i] - i - t[0]) * scale) >> 8)) & 0xFFFF for i in range(256)]
def check_grain():
    bad = []
    for lvl, sc in GRAIN_SCALE.items():
        e = Emu(); fp = STACK - 0x2000
        e.u.reg_write(UC_ARM_REG_FP, fp); e.u.reg_write(UC_ARM_REG_SP, fp - 0x800)
        e.u.reg_write(UC_ARM_REG_R5, lvl)
        e.u.emu_start(0x5367AE28, 0x5367AF34, count=2_000_000)
        l1 = e.v(e.r32(fp - 0x65C), 256, 'H'); l2 = e.v(e.r32(fp - 0x660), 256, 'H')
        if l1 != grain_lut(GRAIN_CURVES["up"], sc) or l2 != grain_lut(GRAIN_CURVES["down"], sc): bad.append(lvl)
    check("grain: LUTs reimpl == emulated 0x5367ae28..af34", not bad, "levels 1..3 %s" % bad)

# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--out", default=os.path.join(REPO, "work", "imaging")); a = ap.parse_args()
    t0 = time.time()
    from cap import Cap
    cap = Cap()
    check_ee(cap); check_xoy(); check_nr_resolve(); check_lumanr_colorlpf(cap); check_nr_setting_inert(cap); check_grain()
    J = {"firmware": "GR IIIx 1.60, " + os.path.relpath(FW, REPO), "labels": "Read = from image bytes/code; Emulated = unicorn; Inferred = interpretation",
         "iso_index": {"formula": "idx = clamp(round(8*Sv) - 8, 0x15, 0x8f); idx 32 = ISO 100 (Inferred: Sv APEX)",
                       "table_0x53efaeac": {i: iso_name(i) for i in range(0, 0x89, 8)}},
         "sharpness": {
             "source": "C+0x784 -> ImageTuning+0x1ee -> cond+0x5e (Emulated); consumer EdgeEnhancement 0x536e5864",
             "gain_table_0x53dc7eac_by_step": dict(zip(range(-4, 5), vec(u32(EE + 0x14), 9, 'H'))),
             "applies_to": "only the tone LUTs (g0 regs+0x5168, g2 regs+0x5968; u16, 128 per half x2). Scale LUTs fixed at gain 128.",
             "g0_tone_by_step_iso100": {s - 4: ee_tables(s, 32)['g0_tone'][:128] for s in range(9)},
             "g0_tone_neutral_by_iso_idx": {i: ee_tables(4, i)['g0_tone'][:128] for i in EE_ISO_IDX},
             "g2_tone_by_step": {s - 4: ee_tables(s, 32)['g2_tone'][:128] for s in range(9)},
             "g0_scale_iso100": ee_tables(4, 32)['g0_scale'][:256], "g2_scale_iso100": ee_tables(4, 32)['g2_scale'][:256]},
         "clarity": {"source": "C+0x794 -> DigitalFilter cfg+2 (0x53503054); routine 0x5367c158, not ImageTuning",
                     "gain_q10_per_pyramid_level": clarity_rows(),
                     "pyramid": "up to 11 levels, dims ((d+3)>>1)&~1 until <= 4 (Read)"},
         "shading_creative": {
             "still_k_q12_0x5367b540": {s: v for s, v in SHADE_STILL.items()},
             "still_k_float": {s: (round(v / 4096, 4) if v else 1.0) for s, v in SHADE_STILL.items()},
             "still_aspect_scale_cfg8": ASPECT_SCALE,
             "liveview_xoy": {"s16_by_level": [round(f32(XOY_S16 + 4 * i), 3) for i in range(9)],
                              "base_by_level": [u32(XOY_BASE + 4 * i) for i in range(9)],
                              "k_y_k_x": {"aspect%d_flag%d_%s" % (asp, fl, sg): [float(v) for v in xoy_consts(lv, asp, fl)[2:]]
                                          for asp in range(4) for fl in (0, 1) for sg, lv in (("neg", 0), ("pos", 8))},
                              "formula": "v(t) = base + trunc(s16*(t*f)^2*k), clamp 0..1023, t = x/half (float32)",
                              "gain_profiles_3x2": {st: xoy_gain_profile(st) for st in range(-4, 5)}}},
         "pic": {"source": "C+0x798 ShadingCorrect -> cond+0x56; LensVignettingCorrection 0x5370ac20/0x5370c8a0; LV map 0x5370d0f8",
                 "count_0x55038c78": 0x8F,
                 "tables_set_B_projecttype0": {k: vec(*v) for k, v in PIC.items()}},
         "high_iso_nr": {
             "resolver": "0x536ee4f8: mode C+0x7c3; 0 Auto -> 0x536ee228, 4 Custom -> 0x536ede50, else passthrough",
             "auto_by_iso_idx": {i: nr_resolve(0, i) for i in range(0, 0x8A)},
             "custom_band_by_iso_idx": {i: nr_band(i) for i in range(0, 0x8A)},
             "lumanr_records_0x53dc47d8": {i: r for i, r in enumerate(lumanr_records()) if i == 0 or r != lumanr_records()[i - 1]},
             "colorlpf_record": colorlpf_record0(),
             "suppress_records_0x53ddddd0": suppress_records(),
             "ppu_nr_records": ppu_records()},
         "grain": {"scale_by_cfg4": GRAIN_SCALE, "curves": {k: vec(v, 256, 'h') for k, v in GRAIN_CURVES.items()},
                   "lut_formula": "out[i] = i + t[0] + (((t[i]-i-t[0])*scale) >> 8), for curves up and down",
                   "luts": {lv: {"up": grain_lut(GRAIN_CURVES["up"], sc), "down": grain_lut(GRAIN_CURVES["down"], sc)} for lv, sc in GRAIN_SCALE.items()},
                   "noise_planes": "0x536789f0(type 2) and (type 3), each 0x53678b7c(64,64); 0x53679180(0xa0d0) object with six vcalls (+0x34..+0x48, arg 8); 0x5368c3d8(8) 64x64 range 0..255 (Read calls, meanings Inferred)"},
         "checks": CHECKS}
    os.makedirs(a.out, exist_ok=True)
    p = os.path.join(a.out, "fw-spatial.json")
    with open(p, "w") as fh: json.dump(J, fh, indent=1, default=str)
    ok = all(c["ok"] for c in CHECKS.values())
    print("wrote", p, "| %d/%d checks pass | %.0fs" % (sum(c["ok"] for c in CHECKS.values()), len(CHECKS), time.time() - t0))
    sys.exit(0 if ok else 1)
if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Extract GR IIIx 1.60 white-balance tables from the decoded RTOS image, confirm them by
running the real firmware functions in unicorn, and (optionally) check them against DNGs.

Read-only. Nothing touches a camera or edits the repo.

  python3 fw_wb.py                      # tables + emulation -> work/imaging/fw-wb.json
  python3 fw_wb.py --dng-list LIST.txt  # also fit the per-camera factor and check WhitePoint/AsShotNeutral
  python3 fw_wb.py --dng a.DNG b.DNG

Needs: capstone, unicorn; exiftool for the DNG check.
Firmware: $GR_FW or <repo>/work/fwdc243b-v160.decoded.bin (base 0x53000000 at file offset 0x10870).
"""
import os, sys, json, struct, argparse, subprocess, collections

REPO = os.environ.get("GR_REPO", os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..")))
sys.path.insert(0, os.path.join(REPO, "tools", "firmware"))
from rtos_analysis import d, OFF, BASE, fo  # noqa: E402

def u16s(a, n): return list(struct.unpack("<%dH" % n, d[fo(a):fo(a) + 2 * n]))
def u32(a): return struct.unpack("<I", d[fo(a):fo(a) + 4])[0]

ONE = 8192  # all WB gains are u16 with 8192 = 1.0; channel order R, Gr, Gb, B

# ---------------------------------------------------------------- firmware addresses (Read)
PARAM_INIT = 0x53709144   # CWhiteBalanceTuningParameter init, fills the singleton
PARAM_GET = 0x53709284    # singleton getter -> 0x5536e65c
PARAM_OBJ = 0x5536e65c
INFO_INIT = 0x53709070    # WB input/info struct init (0x1074 bytes)
CT_CALC = 0x53707a90      # CWhiteBalanceColorTemperature::Calc (Kelvin mode)
CT_VPTR = 0x54018420
SA_CTOR = 0x53707928      # CWhiteBalanceSemiAuto ctor (preset modes 2..10)
SA_CALC = 0x537073bc      # CWhiteBalanceSemiAuto::Calc
AUTO_CTOR = 0x537034fc
KELVIN_R = 0x54018c60     # 751 x u16, index = K/10 - 250 (2500..10000 K)
KELVIN_B = 0x54018660
SHIFT = {  # 29 x u16, index 14 = neutral (8192); used in 0x5370074c (still) and 0x5370263c (LV)
    "ab_R": 0x54019330, "ab_B": 0x54018624,  # A/B axis: index from input byte +0x76e (still)
    "gm_R": 0x54019264, "gm_B": 0x540192ec,  # G/M axis: index from input byte +0x76d (still)
}
# internal WB mode (input byte, info+0x34) -> which preset pointer in the param struct
PRESETS = [  # (internal mode, param offset, name, Pentax/EXIF makernote WhiteBalance code)
    (2, 0x38, "daylight", 1), (3, 0x3c, "shade", 2), (4, 0x40, "cloudy", 10),
    (5, 0x44, "fluorescent_d", 6), (6, 0x48, "fluorescent_n", 7), (7, 0x4c, "fluorescent_w", 8),
    (8, 0x50, "fluorescent_l", 11), (9, 0x54, "tungsten", 4), (10, 0x58, "mode10_unidentified", None),
]
# SemiAuto per-preset window (Rmax, Bmax, Rmin, Bmin; Q8 multipliers of the preset), obj offsets
SA_BOX = {2: 0xaf98, 3: 0xafa8, 4: 0xafa0, 5: 0xafb0, 6: 0xafb8, 7: 0xafc0, 8: 0xafc8, 9: 0xafd0, 10: 0xafd8}

def read_tables():
    """Static read of the data the param init points at (cross-checked against emulation below)."""
    R = u16s(KELVIN_R, 751); B = u16s(KELVIN_B, 751)
    return {
        "kelvin_R": R, "kelvin_B": B,
        "shift": {k: u16s(a, 29) for k, a in SHIFT.items()},
    }

# ---------------------------------------------------------------- unicorn harness
def make_emu():
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_CODE, UC_HOOK_INTR
    from unicorn.arm_const import (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
                                   UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_C1_C0_2, UC_ARM_REG_FPEXC)
    HEAP0, STACK, RET = 0x57000000, 0x57f00000, 0x57ff0000

    class Emu:
        def __init__(s):
            mu = Uc(UC_ARCH_ARM, UC_MODE_ARM); s.mu = mu
            mu.mem_map(BASE, 0x05000000)
            mu.mem_write(BASE, d[OFF:OFF + 0x04000000])
            s.heap = HEAP0
            s.stubs = {0x536af2a8: "malloc", 0x536af31c: "malloc", 0x536af2e4: "free", 0x536af358: "free",
                       0x538c8444: "guard", 0x538c84ac: "nop", 0x5313fbb8: "nop", 0x53820074: "abort",
                       0x536b93d0: "nop", 0x538c8330: "nop"}
            for a in s.stubs: mu.mem_write(a, struct.pack("<I", 0xe12fff1e))  # bx lr
            mu.mem_write(RET, struct.pack("<I", 0xe12fff1e))
            mu.hook_add(UC_HOOK_CODE, s._hook, begin=BASE, end=0x58000000)
            mu.hook_add(UC_HOOK_INTR, lambda mu, n, u: mu.reg_write(UC_ARM_REG_R0, 0))  # RTOS svc -> 0
            mu.reg_write(UC_ARM_REG_C1_C0_2, mu.reg_read(UC_ARM_REG_C1_C0_2) | (0xf << 20))
            mu.reg_write(UC_ARM_REG_FPEXC, 0x40000000)

        def _hook(s, mu, addr, size, ud):
            k = s.stubs.get(addr)
            if k == "malloc":
                n = (mu.reg_read(UC_ARM_REG_R0) + 15) & ~15; p = s.heap; s.heap += n
                mu.mem_write(p, b"\0" * n); mu.reg_write(UC_ARM_REG_R0, p)
            elif k == "guard": mu.reg_write(UC_ARM_REG_R0, 1)
            elif k == "abort": raise RuntimeError("stack-check abort")

        def alloc(s, n):
            p = s.heap; s.heap += (n + 15) & ~15; s.mu.mem_write(p, b"\0" * n); return p

        def call(s, fn, *args):
            mu = s.mu
            for r, a in zip([UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3], args): mu.reg_write(r, a)
            mu.reg_write(UC_ARM_REG_SP, STACK - 0x100); mu.reg_write(UC_ARM_REG_LR, RET)
            mu.emu_start(fn, RET, count=50_000_000)
            return mu.reg_read(UC_ARM_REG_R0)

        def r16(s, a, n): return list(struct.unpack("<%dH" % n, s.mu.mem_read(a, 2 * n)))
        def w16(s, a, *v): s.mu.mem_write(a, struct.pack("<%dH" % len(v), *v))
        def r32(s, a): return struct.unpack("<I", s.mu.mem_read(a, 4))[0]
        def w32(s, a, v): s.mu.mem_write(a, struct.pack("<I", v & 0xffffffff))
        def w8(s, a, v): s.mu.mem_write(a, bytes([v]))
    return Emu()

def emulate():
    e = make_emu()
    e.call(PARAM_INIT, PARAM_OBJ)
    assert e.call(PARAM_GET) == PARAM_OBJ
    P = PARAM_OBJ
    ptr = lambda o: e.r32(P + o)
    par = {
        "head_u16x8": e.r16(P, 8), "locus_count": e.r16(P + 0x10, 1)[0], "preset_count": e.r16(P + 0x24, 1)[0],
        "locus_K": e.r16(ptr(0x14), 17), "locus_R": e.r16(ptr(0x18), 17), "locus_B": e.r16(ptr(0x1c), 17),
        "locus_extra": e.r16(ptr(0x20), 17),
        "preset_K": e.r16(ptr(0x28), 9), "preset_aux": e.r16(ptr(0x2c), 9),
        "unit_divisor": e.r16(ptr(0x30), 4), "reference": e.r16(ptr(0x34), 4),
        "ptrs": {hex(o): hex(ptr(o)) for o in range(0x14, 0x60, 4) if o != 0x24},
        "presets": {m: e.r16(ptr(o), 4) for m, o, _, _ in PRESETS},
    }
    info = e.alloc(0x1074); e.call(INFO_INIT, info)
    for o in (0, 4, 8, 0xc, 0x10, 0x18): e.w32(info + o, e.alloc(0x20000))  # zeroed AWB stat buffers
    # Kelvin mode: run the real Calc for every K (unit adjust = 1.0)
    ct = e.alloc(0x20); e.w32(ct, CT_VPTR)
    kel = []
    for i in range(751):
        e.w32(info + 0x4c, i); e.call(CT_CALC, ct, info); kel.append(e.r16(ct + 4, 4))
    # preset modes through the real SemiAuto Calc (auto-adjust flag info+0x52 = 0, empty stats)
    sa = e.alloc(0xafe0); e.call(SA_CTOR, sa)
    pres = {}
    for m, _, _, _ in PRESETS:
        e.w32(info + 0x34, m); e.w8(info + 0x52, 0); e.call(SA_CALC, sa, info); pres[m] = e.r16(sa + 4, 4)
    boxes = {m: e.r16(sa + o, 4) for m, o in SA_BOX.items()}
    au = e.alloc(0xaf98); e.call(AUTO_CTOR, au)
    cte_limits = e.r16(au + 0x6a68, 4)
    # check that the unit adjust (info+0x68..0x6e) is a plain multiplier: run with a test factor
    e.w16(info + 0x68, *TEST_UNIT)
    e.w32(info + 0x34, 2); e.call(SA_CALC, sa, info); day_adj = e.r16(sa + 4, 4)
    e.w32(info + 0x4c, 5205 // 10 - 250); e.call(CT_CALC, ct, info); k5200_adj = e.r16(ct + 4, 4)
    return par, kel, pres, boxes, cte_limits, {"daylight": day_adj, "kelvin_5200": k5200_adj}

# A made-up per-camera factor for the emulation check (a real one comes from a DNG, see --dng-list).
TEST_UNIT = (12000, 8192, 8176, 24000)

# ---------------------------------------------------------------- model (as the still path computes it)
def model_gains(base, unit, ab=0, gm=0, tabs=None, ref=None):
    """base: firmware gains (R,Gr,Gb,B /8192) for preset or Kelvin; unit: per-camera AwbGain adjust
    (R,Gr,Gb,B /8192); ab, gm: EXIF WBShiftAB / WBShiftGM (-14..14).  Returns the 1/256 gains the
    still path stores (S+0x2ebb0..6) and the DNG/makernote value (x32)."""
    if ref is None:   # Kelvin (0x53707a90): one step, tbl*adj/8192
        g = [(b * u) // ONE for b, u in zip(base, unit)]
    else:             # preset (0x537073bc): r = ref*adj/8192, then R,B = r*preset/ref; Gr,Gb = r
        r = [(c * u) // ONE for c, u in zip(ref, unit)]
        g = [r[0] * base[0] // ref[0], r[1], r[2], r[3] * base[3] // ref[3]]
    g = [x >> 5 for x in g]                                  # still path stores >>5 (1/256)
    ia, ig = 14 - ab, 14 - gm                                # index = 14 - EXIF value (Read+DNG-checked)
    sR = (tabs["gm_R"][ig] * tabs["ab_R"][ia]) >> 13
    sB = (tabs["gm_B"][ig] * tabs["ab_B"][ia]) >> 13
    g[0] = (g[0] * sR) >> 13; g[3] = (g[3] * sB) >> 13
    return g, [x * 32 for x in g]

def dng_check(paths, tabs, par, kel):
    tags = ["-Model", "-Pentax:WhiteBalance", "-Pentax:WBShiftAB", "-Pentax:WBShiftGM", "-Pentax:WhitePoint",
            "-AsShotNeutral", "-ColorTemperature", "-Pentax:WhiteBalanceAutoAdjustment", "-Pentax:KelvinWB_Daylight"]
    tags += ["-Pentax:KelvinWB_%02d" % i for i in range(1, 17)]
    J = []
    for k in range(0, len(paths), 200):
        out = subprocess.run(["exiftool", "-j", "-n"] + tags + paths[k:k + 200], capture_output=True, text=True).stdout
        J += json.loads(out or "[]")
    # 1) per-camera factor from the makernote Kelvin locus (= firmware locus x AwbGain adjust)
    fitsR, fitsB = collections.Counter(), collections.Counter()
    for j in J:
        for i, key in enumerate(["KelvinWB_Daylight"] + ["KelvinWB_%02d" % n for n in range(1, 17)]):
            v = j.get(key)
            if not v: continue
            K, x, r, b = [float(t) for t in str(v).split()]
            fitsR[round(r * ONE / par["locus_R"][i] * ONE)] += 1
            fitsB[round(b * ONE / par["locus_B"][i] * ONE)] += 1
    unitR = fitsR.most_common(1)[0][0] if fitsR else None
    unitB = fitsB.most_common(1)[0][0] if fitsB else None
    unit = [unitR, ONE, 8170, unitB]   # Gr/Gb adjust are not in the locus tag; Gb 8160..8191 from WhitePoint
    code2mode = {c: m for m, _, _, c in PRESETS if c is not None}
    res = collections.Counter(); bad = []
    for j in J:
        wb = j.get("WhiteBalance"); wp = j.get("WhitePoint")
        if wp is None or unitR is None: continue
        wp = [int(t) for t in str(wp).split()]
        asn = [float(t) for t in str(j.get("AsShotNeutral", "0 0 0")).split()]
        asn_ok = abs(asn[0] - ONE / wp[0]) < 1e-6 and abs(asn[2] - ONE / wp[3]) < 1e-6
        res["AsShotNeutral==8192/WhitePoint" if asn_ok else "AsShotNeutral mismatch"] += 1
        ab, gm = j.get("WBShiftAB", 0), j.get("WBShiftGM", 0)
        if wb in code2mode: base, ref = par["presets"][code2mode[wb]], par["reference"]
        elif wb == 17 and j.get("ColorTemperature"): base, ref = kel[int(j["ColorTemperature"]) // 10 - 250], None
        else: res["scene-dependent mode %s (not modelled)" % wb] += 1; continue
        _, pred = model_gains(base, unit, ab, gm, tabs["shift"], ref)
        ok = pred[0] == wp[0] and pred[3] == wp[3]
        res[("match" if ok else "MISMATCH") + " wb=%s" % wb] += 1
        if not ok: bad.append((j["SourceFile"], wb, ab, gm, wp, pred))
    return {"n_files": len(J), "unit_adjust_fit": {"R": unitR, "B": unitB, "R_votes": fitsR.most_common(3),
            "B_votes": fitsB.most_common(3)}, "results": dict(res), "mismatches": bad[:20]}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dng", nargs="*", default=[])
    ap.add_argument("--dng-list")
    ap.add_argument("--out", default=os.path.join(REPO, "work", "imaging", "fw-wb.json"))
    a = ap.parse_args()
    tabs = read_tables()
    par, kel, pres, boxes, cte_limits, adj_test = emulate()
    # cross-checks: static read == emulated Calc output
    assert all(kel[i] == [tabs["kelvin_R"][i], ONE, ONE, tabs["kelvin_B"][i]] for i in range(751))
    assert all(pres[m] == par["presets"][m] for m in pres)
    assert par["locus_R"][1:] == [tabs["kelvin_R"][k // 10 - 250] for k in par["locus_K"][1:]]
    for t in tabs["shift"].values(): assert t[14] == ONE
    out = {
        "_about": "GR IIIx fw 1.60 white balance, read from work/fwdc243b-v160.decoded.bin and confirmed by "
                  "running the real functions in unicorn (fw_wb.py). Gains are u16, 8192 = 1.0, order R,Gr,Gb,B, "
                  "relative to G, applied to the raw Bayer data. Firmware tables are relative to the camera's "
                  "factory AwbGain adjust (per unit, flash file E:\\Awb_Gain.bin); multiply by it.",
        "formula_still": [
            "unit = per-camera AwbGain adjust (R,Gr,Gb,B /8192; info+0x68..0x6e)",
            "Kelvin: g_c = floor(kelvin_c[K/10-250] * unit_c / 8192)",
            "Preset: r_c = floor(ref_c * unit_c / 8192) (ref = reference_daylight); g_R = floor(r_R*preset_R/ref_R), g_B likewise, g_Gr=r_Gr, g_Gb=r_Gb",
            "q_c = g_c >> 5                              # stored in 1/256 (S+0x2ebb0..0x2ebb6)",
            "sR = (gm_R[14-WBShiftGM] * ab_R[14-WBShiftAB]) >> 13 ; sB likewise with gm_B, ab_B",
            "R = (q_R * sR) >> 13 ; B = (q_B * sB) >> 13 ; Gr, Gb unchanged",
            "DNG makernote WhitePoint = q*32 ; AsShotNeutral = 8192/WhitePoint (R,Gr,B)",
        ],
        "internal_modes": {"0": "auto", "1": "multi_auto (global gains = Auto result; Multi object adds a map)",
                           "2-10": "presets (CWhiteBalanceSemiAuto)", "11-13": "manual/one-push 1..3",
                           "14-16": "kelvin 1..3 (CWhiteBalanceColorTemperature)", "17": "CTE (CWhiteBalanceCte)"},
        "presets": [{"internal_mode": m, "name": n, "exif_wb_code": c, "param_offset": hex(o),
                     "addr": par["ptrs"][hex(o)], "gains_RGrGbB": par["presets"][m],
                     "semi_auto_box_Q8_Rmax_Bmax_Rmin_Bmin": boxes[m]} for m, o, n, c in PRESETS],
        "reference_daylight": {"addr": par["ptrs"]["0x34"], "gains": par["reference"],
                               "note": "base for CTE and for SemiAuto scaling; equals daylight preset"},
        "unit_divisor": {"addr": par["ptrs"]["0x30"], "gains": par["unit_divisor"], "note": "all 8192 in fw"},
        "kelvin": {"addr_R": hex(KELVIN_R), "addr_B": hex(KELVIN_B), "K_start": 2500, "K_step": 10, "n": 751,
                   "index": "K/10 - 250", "R": tabs["kelvin_R"], "B": tabs["kelvin_B"], "G": ONE},
        "kelvin_locus17": {"addr_K": par["ptrs"]["0x14"], "K": par["locus_K"], "R": par["locus_R"],
                           "B": par["locus_B"], "extra": par["locus_extra"],
                           "note": "entry 0 is the 5205 K reference; written to the makernote as KelvinWB_* "
                                   "after multiplying by the unit adjust"},
        "shift": {"index": "14 - EXIF value (WBShiftAB: -=Amber +=Blue; WBShiftGM: -=Magenta +=Green)",
                  "only_R_and_B_change": True,
                  **{k: {"addr": hex(SHIFT[k]), "values": v} for k, v in tabs["shift"].items()}},
        "preset_K_table": {"addr": par["ptrs"]["0x28"], "values": par["preset_K"],
                           "aux_addr": par["ptrs"]["0x2c"], "aux": par["preset_aux"],
                           "note": "9 entries, order looks like Pentax WB order (Daylight, Shade, Cloudy, Tungsten, "
                                   "Fl-D, Fl-N, Fl-W, Flash?, Fl-L); consumer not traced; aux meaning unknown"},
        "param_head_u16x8": {"addr": hex(PARAM_OBJ), "values": par["head_u16x8"],
                             "note": "copied to output S+0x6d0ac..; meaning unknown (not WB gains)"},
        "cte": {"base": "reference_daylight x unit", "multiplier_clamp_Q8_Rmax_Bmax_Rmin_Bmin": cte_limits,
                "note": "R,B multipliers from scene colour-sector histograms (33 sectors); scene-dependent"},
        "emulation_unit_test": {"unit": list(TEST_UNIT), **adj_test},
        "param_pointers": par["ptrs"],
    }
    paths = list(a.dng)
    if a.dng_list: paths += [l.strip() for l in open(a.dng_list) if l.strip()]
    if paths:
        out["dng_check"] = dng_check(paths, tabs, par, kel)
        print(json.dumps(out["dng_check"], indent=1))
    json.dump(out, open(a.out, "w"), indent=1)
    print("wrote", a.out)

if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""GR IIIx fw 1.60: capture value X, Highlight / Shadow Correction (ToneControl), RAW-development EV.

Offline, read-only. Reads the decoded RTOS image, re-implements the firmware functions below in
Python, runs the real code in unicorn (tools/imaging/tone/emu.py) and compares, then checks the
results against real JPEG/DNG files from GRLab sessions (maker-note tag 0x0406, DNG levels).

  REPO   (default: this repo)
  GRLAB  (default: sibling folder GRLab of REPO)
  python3 fw_exposure.py [--out DIR] [--quick]

Functions covered (RTOS VAs, base 0x53000000 @ file 0x10870):
  0x536fe778  still WB post-step: clip level E (C+0x38ab0) and X (C+0x38ad0), scales WB gains by X
  0x536fea8c  same for LV/movie: E C+0x71a68, X C+0x71a88 (second block, input+0x82ac != 0)
  0x536e93ac  ToneControl gain-table builder (1024 x Q12)
  0x536e9558  ToneControl core: Shadow Correction strength, HC shift, tag-0x0406 workspace, level
Exit code 1 if any check fails.
"""
import argparse, json, os, random, struct, subprocess, sys

REPO = os.environ.get("REPO", os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..")))
GRLAB = os.environ.get("GRLAB", os.path.join(os.path.dirname(os.path.abspath(REPO)), "GRLab"))
sys.path.insert(0, os.path.join(REPO, "tools/imaging/tone"))
import emu as _emu                                           # noqa: E402  (unicorn harness)
from emu import Emu, data                                    # noqa: E402
from unicorn.arm_const import UC_ARM_REG_SP                  # noqa: E402

BASE, OFF = 0x53000000, 0x10870
RAM, INIT = 0x55000000, 0x5407b540
def fo(a):
    if RAM <= a < RAM + 0x3a080: a = a - RAM + INIT
    return a - BASE + OFF
def u16s(a, n): return list(struct.unpack_from("<%dH" % n, data, fo(a)))
def u32(a): return struct.unpack_from("<I", data, fo(a))[0]
def m32(x): return x & 0xffffffff
def s16(x): x &= 0xffff; return x - 0x10000 if x & 0x8000 else x
def s32(x): x &= 0xffffffff; return x - (1 << 32) if x & 0x80000000 else x

FAIL = []
def check(name, ok, info=""):
    print(("ok   " if ok else "FAIL ") + name + (("  " + str(info)) if info else ""))
    if not ok: FAIL.append(name)

# ---------------------------------------------------------------- instruction signatures (Read)
def sig():
    import capstone
    md = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_ARM)
    want = {
        0x536dc668: "ldreq r3, [r3, #0xad0]",   # cond builder: X (still block)
        0x536dc66c: "ldrne r3, [r3, #0xa88]",   # X (LV block, input+0x82ac != 0)
        0x536dc674: "str r3, [r4, #0x64]",
        0x536fe788: "ldrb r3, [r1, #0xad9]",    # RAW-development flag
        0x536fe7a0: "ldr r1, [sl, #0xab0]",     # RAW dev: E from capture info
        0x536fe8f4: "str r0, [sl, #0xad0]",     # X writer (still)
        0x536fea7c: "str r0, [sl, #0xab0]",     # E writer (still, live capture)
        0x536fed0c: "str r0, [sl, #0xa88]",     # X writer (LV)
        0x536dc178: "ldrb r2, [r7, #0x7c0]",    # HC property byte (LV param build)
        0x536dc258: "ldrb r2, [r2, #0xb7e]",    # HC active (still): capture info +0xb7e
        0x536dc594: "strb r0, [r4, #0x53]",     # param+0x53 = HC active
        0x536dc540: "ldrb r2, [r7, #0x7c1]",    # SC property byte
        0x536dc570: "strb r2, [r4, #0x54]",     # param+0x54 = SC
        0x536dd338: "strh r3, [r5, #0x44]",     # param+0x44 = ISO index
        0x536dc5e4: "strb r2, [r4, #0x58]",     # param+0x58 = RAW-dev EV gain index
        0x53483b98: "strb r0, [r7, #0xb7e]",    # FEUpdateShootingInfo: HC active
        0x5355a900: "",                          # (placeholder, skipped)
        0x53283698: "vstr s0, [r0, #0x390]",    # RawDevelopmentModel: EV float
        0x536e9c38: "ldrb r2, [r5, #0x53]",
        0x536e958c: "ldrb sl, [r8, #0x54]",
    }
    for a, t in want.items():
        if not t: continue
        i = next(md.disasm(data[fo(a):fo(a) + 4], a))
        check("sig %08x %s" % (a, t), f"{i.mnemonic} {i.op_str}" == t, f"{i.mnemonic} {i.op_str}")

# ---------------------------------------------------------------- X / E model (0x536fe778)
NORM_CNT, NORM_A, NORM_B = 0x55038c78, 0x55038c88, 0x55038c80   # 143-entry shading gain tables (Q12)
def x_from_E(E, gains, tabA, tabB):
    R, Gr, Gb, B = gains
    ming = min(Gr, Gb, B, R if R <= 0xff else 0x100)
    mint = 0x1000
    for t in (tabA, tabB):
        for v in t: mint = min(mint, v)
    q = m32(0x4000000 // E)
    q = m32(q << 8) // ming
    X = m32(q << 12) // mint
    newg = [min(0x7ff, ((g * X) >> 13) & 0xffff) for g in gains]
    return X, newg, ming, mint

def E_live(f, flag, prevE):
    """Non-RAW branch 0x536fe900..0x536fea7c. f: dict of capture-info fields."""
    ip = max(f["aa4"], f["aa8"], f["aac"], f["ab0"])
    r1 = max(s16(f["ab4"]), s16(f["ab8"]), s16(f["abc"]), s16(f["ac0"]))
    r3 = max(s16(v) for v in f["b00"])
    r6 = max(f["a84"])
    d = (m32(r6 + 500) * 0x10624dd3) >> 38
    r5f = (1 << f["a62"]) & 0xffff
    r3 = (r3 + d) & 0xffff
    r6 = s32(((r5f - 2) & 0xffff) - r3)
    r5 = (r5f - 1) & 0xffff
    r6 = m32((r6 * ip) >> 13)
    r0 = f["adc"]
    r6 = m32(r5 - r0) if r5 <= r6 else m32(r6 - r0)
    if r5 < m32(r6 + r1): r6 = m32(r5 - r1)
    E = (m32(r6 << 13) // r5) & 0xffff
    if flag and E > (prevE & 0xffff):
        r6 = (r5 * (prevE & 0xffff)) >> 13; E = prevE & 0xffff
    return E, r6

CBUF = 0x70000000
def emu_x(n):
    e = Emu(); u = e.u
    u.mem_map(CBUF, 0x80000)
    rnd = random.Random(1)
    TA, TB = 0x61080000, 0x61081000
    bad = 0; samples = []
    for k in range(n):
        u.mem_write(CBUF, b"\0" * 0x80000)
        raw = k % 3 == 0
        cnt = rnd.choice([0, 143, 5])
        ta = [rnd.randint(3500, 4200) for _ in range(143)]
        tb = [rnd.randint(3500, 4300) for _ in range(143)]
        e.w(TA, struct.pack("<143H", *ta)); e.w(TB, struct.pack("<143H", *tb))
        e.w(NORM_CNT, struct.pack("<H", cnt)); e.w(NORM_A, struct.pack("<I", TA)); e.w(NORM_B, struct.pack("<I", TB))
        gains = [rnd.randint(150, 1200) for _ in range(4)]
        e.w(CBUF + 0x2ebb0, struct.pack("<4H", *gains))
        e.w(CBUF + 0xad9, bytes([1 if raw else 0]))
        f = {"aa4": rnd.randint(8192, 9300), "aa8": rnd.randint(8192, 9300), "aac": rnd.randint(8192, 9300),
             "ab0": rnd.randint(8192, 9300), "ab4": rnd.randint(-60, 60) & 0xffff, "ab8": rnd.randint(-60, 60) & 0xffff,
             "abc": rnd.randint(-60, 60) & 0xffff, "ac0": rnd.randint(-60, 60) & 0xffff,
             "b00": [rnd.randint(-30, 2100) & 0xffff for _ in range(4)], "a84": [rnd.randint(0, 300000) for _ in range(4)],
             "a62": rnd.choice([12, 14]), "adc": rnd.randint(0, 300)}
        for o in ("aa4", "aa8", "aac", "ab0", "ab4", "ab8", "abc", "ac0"):
            e.w(CBUF + int(o, 16), struct.pack("<I", f[o]))
        e.w(CBUF + 0xb00, struct.pack("<4H", *f["b00"]))
        e.w(CBUF + 0xa84, struct.pack("<4I", *f["a84"]))
        e.w(CBUF + 0xa62, struct.pack("<H", f["a62"])); e.w(CBUF + 0xadc, struct.pack("<H", f["adc"]))
        flag = rnd.randint(0, 1); prevE = rnd.randint(6000, 8192)
        if raw: prevE = rnd.randint(4000, 8192)
        e.w(CBUF + 0x38ab0, struct.pack("<I", prevE))
        e.call(0x536fe778, 0, CBUF, flag)
        X_fw = struct.unpack("<I", e.r(CBUF + 0x38ad0, 4))[0]
        E_fw = struct.unpack("<I", e.r(CBUF + 0x38ab0, 4))[0]
        g_fw = list(struct.unpack("<4H", e.r(CBUF + 0x2ebb8, 8)))
        if raw: E = prevE
        else: E, _ = E_live(f, flag, prevE)
        X, g, ming, mint = x_from_E(E, gains, ta[:cnt] if cnt else [], tb[:cnt] if cnt else [])
        ok = (X_fw, E_fw, g_fw) == (X, E, g)
        bad += not ok
        if len(samples) < 6: samples.append({"raw": raw, "E": E, "ming": ming, "mint": mint, "X": X, "X_fw": X_fw})
    check("X/E model == emulated 0x536fe778 (%d cases, RAW and live branches)" % n, bad == 0, f"{bad} mismatches")
    return samples

# ---------------------------------------------------------------- ToneControl model
T_ISO = u16s(0x53dc22f4, 0x61)      # strength cap per ISO index p44 (0..0x60)
T_SC = u16s(0x53dc2164, 4)          # SC byte (0 Auto,1 Low,2 Mid,3 High) -> level index; Off (4) -> 0
T_LVL = u16s(0x53dc22d8, 5)         # level index -> multiplier /2048
BASEG = u16s(0x53dc1f5c, 256)       # shadow gain curve, Q12, input = 10-bit luma index 0..255
WHC = u16s(0x53dc1488, 1024)        # Highlight-Correction gain over 10-bit luma, Q12 (2.0 -> 1.0)
TAG_NOSHIFT = data[fo(0x53dc1c88):fo(0x53dc1c88) + 0x2d4]
TAG_SHIFT = data[fo(0x53dc216c):fo(0x53dc216c) + 0x16a]
SC_NAMES = {0: "Auto", 1: "Low", 2: "Mid", 3: "High", 4: "Off"}

def sc_mult(sc): return T_LVL[T_SC[sc]] if sc <= 3 else T_LVL[0]
def strength(sc, p44, auto_val=0x800):
    cap = T_ISO[min(p44, 0x60)]
    a = auto_val if sc == 0 else 0x800
    return ((a if a <= cap else cap) * sc_mult(sc)) >> 11 & 0xffff

def _tr(x): return (x + 0x3ff) >> 10 if x < 0 else x >> 10
def tc_tables(s, shift):
    """returns (pre-table at this+0x828, HW table at this+0x14), both 1024 x Q12."""
    if shift:
        t = [((0x1000 + _tr((BASEG[2 * k] - 0x1000) * s)) + (0x1000 + _tr((BASEG[2 * k + 1] - 0x1000) * s))) >> 1
             for k in range(128)]
    else:
        t = [0x1000 + _tr((b - 0x1000) * s) for b in BASEG]
    pre = t + [0x1000] * (1024 - len(t))
    hw = [(w * p) >> 12 for w, p in zip(WHC, pre)] if shift else list(pre)
    return pre, hw

def level(s):
    for lim, lv in ((0xb9, 0), (0x183, 1), (0x25f, 2), (0x350, 3), (0x456, 4), (0x574, 5), (0x6ac, 6)):
        if s <= lim: return lv
    return 7

def workspace(sc, shift, pre):
    if sc == 0: return bytes(b for v in pre for b in [(v >> 5) & 0xff] * 4)
    c = TAG_SHIFT if shift else TAG_NOSHIFT
    return bytes(c) + b"\x80" * (4096 - len(c))

def auto_value(blocks, shift):
    """Auto Shadow Correction scene rule (0x536e96d0..0x536e9b94); returns (value before cap, p1, dark)."""
    N = len(blocks) & 0xffff
    hist = [0] * 512; dark = 0
    for b in blocks:
        v = (b << shift) & 0xffff
        if v < 0x200:
            if v <= 0x1f: dark += 1
            hist[v] += 1
    lim = (N * 0x51eb851f) >> 37
    c = hist[0]; i = 0
    while lim >= c:
        i += 1
        if i == 0x80: return 0, None, dark
        c = (c + hist[i]) & 0xffff
    r4 = max(0, 0x800 - 24 * i)
    seven = ((7 * N * 0x66666667) >> 34) & 0xffff
    if seven > dark: return r4 & 0xfff8, i, dark
    nine = ((9 * N * 0x66666667) >> 34) & 0xffff
    if nine < dark: return 0, i, dark
    q = int((0x2800 * (nine - dark)) / N)          # sdiv, truncation toward zero
    r0 = r4 * q
    return ((r0 + 0x7ff if r0 < 0 else r0) >> 11) & 0xffff, i, dark

def emu_tc(cases):
    e = Emu(); u = e.u
    u.mem_map(CBUF, 0x80000)
    e.w(0x536c2a30, struct.pack("<I", 0xe12fff1e))   # stub AE-statistics fill (bx lr); blocks written by hand
    THIS, WS, PAR, OUTL, PRE = 0x61000000, 0x61002000, 0x61004000, 0x61004800, 0x61006000
    bad = 0
    for c in cases:
        sc, p44, shift, blocks = c["sc"], c["p44"], c["shift"], c.get("blocks")
        u.mem_write(CBUF, b"\0" * 0x80000)
        e.w(THIS, b"\0" * 0x900); e.w(WS, b"\0" * 4096); e.w(PAR, b"\0" * 0x200); e.w(PRE, b"\0" * 2048)
        e.w(THIS + 0x828, struct.pack("<I", PRE)); e.w(THIS + 0x820, b"\1")
        e.w(PAR + 0x130, struct.pack("<I", CBUF)); e.w(PAR + 0x54, bytes([sc])); e.w(PAR + 0x53, bytes([shift]))
        e.w(PAR + 0x44, struct.pack("<H", p44))
        if blocks:
            e.w(CBUF + 0xb80, struct.pack("<HH", len(blocks), 1))
            e.w(CBUF + 0x24b98, struct.pack("<%dH" % len(blocks), *blocks))
        sp = _emu.STACK - 0x100
        e.w(sp, struct.pack("<I", OUTL))
        e.call(0x536e9558, THIS, THIS + 0x14, WS, PAR)
        hw = e.u16s(THIS + 0x14, 1024); pre = e.u16s(PRE, 1024)
        lv = struct.unpack("<H", e.r(OUTL, 2))[0]; ws = e.r(WS, 4096)
        av = auto_value(blocks, shift)[0] if sc == 0 else 0x800
        s = strength(sc, p44, av)
        p_pre, p_hw = tc_tables(s, shift)
        ok = hw == p_hw and pre == p_pre and lv == level(s) and ws == workspace(sc, shift, p_pre)
        bad += not ok
        if not ok: print("   mismatch", c, s, lv, level(s))
    check("ToneControl model == emulated 0x536e9558 (%d cases: SC x ISO x HC, Auto with synthetic blocks)" % len(cases),
          bad == 0, f"{bad} mismatches")

def emu_builder():
    e = Emu(); bad = 0
    THIS, OUT, PRE = 0x61000000, 0x61001000, 0x61003000
    for s in (0, 1, 100, 256, 512, 777, 1024, 2048):
        for shift in (0, 1):
            e.w(THIS + 0x828, struct.pack("<I", PRE))
            e.w(_emu.STACK - 0x100, struct.pack("<I", 0x1000))
            e.call(0x536e93ac, THIS, OUT, s, shift)
            pre, hw = tc_tables(s, shift)
            bad += (e.u16s(OUT, 1024) != hw) or (e.u16s(PRE, 1024) != pre)
    check("table builder model == emulated 0x536e93ac (16 cases)", bad == 0)

# ---------------------------------------------------------------- RAW-development EV (Read)
EV_IDX = data[fo(0x53dbd20c):fo(0x53dbd20c) + 42:2]   # byte per (int)(EV*10)+10, 0..20
CM_GAIN = u16s(0x53dc140c, 17)                          # colour-matrix gain, 128 = 1.0
UI_EV = list(struct.unpack("<7f", data[fo(0x53b5af44):fo(0x53b5af44) + 28]))   # RAW-dev "Sensitivity" values
def rawdev_gain(ev):
    import numpy as np
    i = int(float(np.float64(np.float32(ev)) * 10.0)) + 10     # vcvt.s32.f64 truncates toward zero
    return (CM_GAIN[EV_IDX[i]] if 0 <= i <= 20 else 128), i

# ---------------------------------------------------------------- real-file checks
def tag0406(jpg):
    b = subprocess.run(["exiftool", "-u", "-b", "-Pentax:Pentax_0x0406", jpg], capture_output=True).stdout
    step, key = struct.unpack_from("<II", b, 4 + 8)
    w = struct.unpack_from("<1024I", b, 4 + 16); s = 0xffffffff; out = []
    for x in w: out.append(x ^ key ^ s); s = (s - step) & 0xffffffff
    return struct.pack("<1024I", *out)

def exif(path, *tags):
    r = subprocess.run(["exiftool", "-s3", "-n"] + ["-" + t for t in tags] + [path], capture_output=True, text=True).stdout
    return r.strip().split("\n")

def file_checks(J):
    S = os.path.join(GRLAB, "work/grcal-session")
    if not os.path.isdir(S):
        print("skip file checks: no", S); return
    _, pre512 = tc_tables(512, 0)
    _, pre512s = tc_tables(512, 1)
    near = lambda ws, ref: max(abs(a - b) for a, b in zip(ws, ref))
    ref0 = bytes(b for v in tc_tables(512, 0)[0] for b in [(v >> 5) & 0xff] * 4)
    ref1 = bytes(b for v in tc_tables(512, 1)[0] for b in [(v >> 5) & 0xff] * 4)
    rows = []
    for sess in ("late-corr", "outside-corr"):
        sj = json.load(open(os.path.join(S, sess, "session.json")))
        for sh in sj["shots"]:
            jpg = os.path.join(S, sess, os.path.basename([f for f in sh["files"] if f.endswith("JPG")][0]))
            r = sh["recipe"]; hc, sc = r.get("highlight_correction"), r.get("shadow_correction")
            dre, scn = exif(jpg, "Pentax:DynamicRangeExpansion", "Pentax:ShadowCorrection")
            ws = tag0406(jpg)
            active_hc = dre.split()[0] == "1"
            if sc == "auto":
                kind = "auto (identity = strength 0)" if ws == b"\x80" * 4096 else "auto (scene table)"
                ok = True
            else:
                exp = TAG_SHIFT if active_hc else TAG_NOSHIFT
                ok = ws == bytes(exp) + b"\x80" * (4096 - len(exp)); kind = "constant " + ("0x53dc216c" if active_hc else "0x53dc1c88")
            rows.append({"file": f"{sess}/{os.path.basename(jpg)}", "hc": hc, "sc": sc, "DynamicRangeExpansion": dre,
                         "ShadowCorrection": scn, "tag0406": kind, "ok": ok})
            check(f"tag 0x0406 {sess}/{os.path.basename(jpg)} HC={hc} SC={sc}", ok, kind)
    J["tag0406_jpegs"] = rows
    J["tag0406_constants_vs_s512_table"] = {"0x53dc1c88_vs_s512_noshift_maxdiff": near(TAG_NOSHIFT, ref0[:0x2d4]),
                                           "0x53dc216c_vs_s512_shift_maxdiff": near(TAG_SHIFT, ref1[:0x16a])}
    check("tag constants = Mid-strength (s=512) tables >>5 within 1 LSB",
          max(J["tag0406_constants_vs_s512_table"].values()) <= 1, J["tag0406_constants_vs_s512_table"])
    # DNG: HC on = sensor at half ISO (black/white level of ISO/2), BaselineExposure +1 EV
    import glob
    first = lambda d_: (sorted(glob.glob(os.path.join(S, d_, "*.DNG"))) or [None])[0]
    pairs = [("same", os.path.join(S, "late-corr/R0007054.DNG"), os.path.join(S, "late-corr/R0007055.DNG")),
             ("same", os.path.join(S, "outside-corr/R0007144.DNG"), os.path.join(S, "outside-corr/R0007145.DNG")),
             ("half", first("monitor-iso100"), first("monitor-hc200")), ("half", first("monitor-iso800"), first("monitor-hc1600")),
             ("half", first("monitor-iso1600"), first("monitor-hc3200")), ("half", first("monitor-iso3200"), first("monitor-hc6400"))]
    dn = []
    for kind, pa, pb in pairs:
        if not (pa and pb and os.path.exists(pa) and os.path.exists(pb)): continue
        tg = ("ExifIFD:ISO", "BlackLevel", "WhiteLevel", "BaselineExposure", "Pentax:DynamicRangeExpansion")
        ea, eb = exif(pa, *tg), exif(pb, *tg)
        r = {"kind": kind, "off": os.path.relpath(pa, S), "hc_on": os.path.relpath(pb, S),
             "off_iso_black_white_be_dre": ea, "on_iso_black_white_be_dre": eb,
             "dBaselineExposure": round(float(eb[3]) - float(ea[3]), 3)}
        dn.append(r)
        if kind == "same":
            check(f"DNG HC on vs off, same ISO {ea[0]}: black level halves, BaselineExposure +1 EV",
                  float(ea[1].split()[0]) == 2 * float(eb[1].split()[0]) and abs(r["dBaselineExposure"] - 1) < 0.03, r)
        else:
            check(f"DNG HC on ISO {eb[0]} = HC off ISO {ea[0]} black level (white within 16), BaselineExposure +1 EV",
                  int(eb[0]) == 2 * int(ea[0]) and ea[1] == eb[1] and abs(int(ea[2]) - int(eb[2])) <= 16
                  and abs(r["dBaselineExposure"] - 1) < 0.03, r)
    J["hc_dng_levels"] = dn
    # JPEG luminance percentiles (informational)
    try:
        import numpy as np
        from PIL import Image
        def lum(p):
            x = np.asarray(Image.open(p).convert("RGB").reduce(4), dtype=np.float32)
            return 0.299 * x[..., 0] + 0.587 * x[..., 1] + 0.114 * x[..., 2]
        q = [5, 25, 50, 75, 95, 99]; out = {}
        for sess, ref, others in (("late-corr", 7054, {"HC on": 7055, "SC low": 7059, "SC mid": 7060, "SC high": 7061, "SC auto": 7062}),
                                  ("outside-corr", 7144, {"HC on": 7145, "SC low": 7149, "SC mid": 7150, "SC high": 7151, "SC auto": 7152})):
            a = lum(os.path.join(S, sess, f"R000{ref}.JPG")); o = {"off": [round(float(np.percentile(a, x)), 1) for x in q]}
            for k, n in others.items():
                b = lum(os.path.join(S, sess, f"R000{n}.JPG")); o[k] = [round(float(np.percentile(b, x)), 1) for x in q]
            out[sess] = o
        J["jpeg_luma_percentiles"] = {"percentiles": q, "sessions": out}
        print(json.dumps(out))
    except ImportError:
        pass

# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(REPO, "work", "imaging"))
    ap.add_argument("--quick", action="store_true")
    a = ap.parse_args()
    J = {"firmware": "GR IIIx 1.60 RTOS", "labels": "Read = code/data at the address; Emulated = unicorn run of the real code"}
    sig()
    J["x_samples"] = emu_x(60 if a.quick else 400)
    emu_builder()
    rnd = random.Random(7); cases = []
    for sc in (1, 2, 3, 4):
        for p44 in (21, 32, 40, 72, 80, 81, 84, 87, 88, 96, 143):
            for shift in (0, 1): cases.append({"sc": sc, "p44": p44, "shift": shift})
    for k in range(12 if a.quick else 80):
        n = rnd.choice([16, 100, 300, 1000])
        mode = k % 4
        if mode == 0: blocks = [rnd.randint(0, 400) for _ in range(n)]
        elif mode == 1: blocks = [rnd.randint(0, 40) for _ in range(n)]
        elif mode == 2: blocks = [rnd.randint(0, 25) if rnd.random() < 0.8 else rnd.randint(30, 500) for _ in range(n)]
        else: blocks = [rnd.randint(10, 255) for _ in range(n)]
        cases.append({"sc": 0, "p44": rnd.choice([32, 60, 84]), "shift": rnd.randint(0, 1), "blocks": blocks})
    emu_tc(cases)
    J["shadow_correction"] = {
        "property": "SC user byte +0x4d2 / CommonProperty +0x7c1 (prop 0xdb): 0 Auto, 1 Low, 2 Mid, 3 High, 4 Off",
        "strength_rule": "s = (min(A, T_ISO[min(p44,96)]) * T_LVL[T_SC[sc]]) >> 11; A = 0x800 manual, scene value for Auto",
        "T_SC@0x53dc2164": T_SC, "T_LVL@0x53dc22d8": T_LVL, "T_ISO@0x53dc22f4": T_ISO,
        "s_per_setting_full": {SC_NAMES[k]: strength(k, 32) for k in (1, 2, 3, 4)},
        "s_vs_p44_High": {p: strength(3, p) for p in (72, 80, 81, 82, 83, 84, 85, 86, 87, 88)},
        "p44": "round(8*Sv)-8 clamped 21..143 (0x536dd2ec..0x536dd338); Sv = float CommonProperty +0x4c4 copied to capture +0xb68",
        "gain_table": "g[i] = 1 + (BASEG[i]-1)*s/1024 for i<256, 1.0 above, i = 10-bit luma (77R+150G+29B)/256 (weights in reg struct 0x53ddda60)",
        "BASEG@0x53dc1f5c_Q12": BASEG, "levels_to_param48": {SC_NAMES[k]: level(strength(k, 32)) for k in (1, 2, 3, 4)},
        "auto_rule": "512-bin histogram of block luma (<<HC shift); p1 = first bin whose cumsum > N/100 (none in 0..127 -> 0); "
                     "A = max(0, 2048-24*p1); dark = #blocks <= 31; dark < 0.7N: A&~7; 0.7N..0.9N: A*5*(0.9N-dark)/N; > 0.9N: 0; "
                     "C+0x6c0 == 1 or 2 disables; s = min(A, T_ISO)*256>>11 (max = Low)",
    }
    J["highlight_correction"] = {
        "property": "HC user byte +0x4d0 / CommonProperty +0x7c0 (prop 0xda): 0 Auto, 1 On, 2 Off",
        "active": "AE object +0xc9 set by 0x5346f198 -> capture +0xb7e (0x53483b98) -> param+0x53; RAW dev: from file (0x535ee714)",
        "WHC@0x53dc1488_Q12_every32": WHC[::32],
        "WHC@0x53dc1488_Q12": WHC,
        "effects": ["sensor gain one stop lower (DNG black/white level of ISO/2, BaselineExposure +1)",
                    "ToneControl: histogram <<1, shadow table squeezed to 128 entries, HW table x WHC (2.0 below luma 128/1024 -> 1.0 at 960)",
                    "param+0x30 per-ISO table 0x53dce748 instead of 0x53dcd8a4 (read at 0x536e73d0)",
                    "param+0x4c = 16 instead of 8", "X / base tone curve unchanged"],
    }
    J["raw_development_ev"] = {
        "ui_values@0x53b5af44": [round(v, 4) for v in UI_EV],
        "path": "RawDevelopmentModel+0x390 (0x53283698) -> CommonProperty float +0x6d4 (prop 0x87) -> capture C+0x6d4; "
                "gated by input+0x82b1; idx=(int)(EV*10)+10 -> byte table 0x53dbd20c -> param+0x58 -> ColorMatrix gain T@0x53dc140c (128=1.0)",
        "gain_per_ui_value": {round(v, 3): {"idx": rawdev_gain(v)[1], "gain_q7": rawdev_gain(v)[0],
                                            "ev": round(__import__("math").log2(rawdev_gain(v)[0] / 128), 3)} for v in UI_EV},
        "idx_table@0x53dbd20c": list(EV_IDX), "gain_table@0x53dc140c": CM_GAIN,
    }
    J["x_rule"] = ("X = 2^46 / (E * ming * mint) with E = clip level (8192 = full scale) C+0x38ab0, ming = min(R,Gr,Gb,B,256) "
                   "WB gains (1/256), mint = min(4096, shading tables [0x55038c88]/[0x55038c80], count [0x55038c78]); "
                   "WB gains are multiplied by X/8192 and the tone anchor W by X/0x2000, so tone is invariant below clip")
    file_checks(J)
    os.makedirs(a.out, exist_ok=True)
    p = os.path.join(a.out, "fw-exposure.json")
    json.dump(J, open(p, "w"), indent=1, default=str)
    print("wrote", p)
    print("FAILED:" if FAIL else "all checks passed", *FAIL)
    sys.exit(1 if FAIL else 0)

if __name__ == "__main__":
    main()

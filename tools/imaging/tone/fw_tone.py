#!/usr/bin/env python3
"""GR IIIx 1.60: tone curve (Key / Contrast / Highlight / Shadow) read from the RTOS image.

Offline and read-only. Reads work/fwdc243b-v160.decoded.bin, re-implements the firmware's
base-gamma builder 0x536e7b64 bit-exactly, checks it against the real code run in unicorn,
runs the whole GammaTuning set path (0x536e9000) for every image control, and writes
work/imaging/fw-tone.json (repo root).

    python3 fw_tone.py            # full check (6561 step combos x 4 X values) + JSON
    python3 fw_tone.py --quick    # fewer combos

Integer semantics follow the ARM code: every '>>' on a weighted sum is the firmware's
'+0x100 >> 9' (or '+0x400 >> 11') rounding.
"""
import json, os, struct, sys, random
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from emu import Emu, SCRATCH, data, fo as _fo

RAM, INIT_VA = 0x55000000, 0x5407b540
def R(a):                       # RTOS RAM init data lives in the image at 0x5407b540 (-> 0x55000000)
    return a - RAM + INIT_VA if RAM <= a < RAM + 0x3a080 else a
def u32(a): return struct.unpack_from("<I", data, _fo(R(a)))[0]
def u16s(a, n): return list(struct.unpack_from("<%dH" % n, data, _fo(R(a))))
def s32s(a, n): return list(struct.unpack_from("<%di" % n, data, _fo(R(a))))

# ---- static tables (addresses are Read from 0x536e7b64 / 0x536e82d0) ---------------------
KEY_SCALE  = s32s(0x538f34e0, 9)        # 0x200*2^(-i/4), i = key+4  (0x536e7b74)
FAM_PTRS   = 0x550204d4                 # 3 contrast families -> 5 range levels (0x536e7d3c)
LEVELS     = [0x80, 0x100, 0x200, 0x400, 0x800]   # range level of curve 0..4 (branch ladder 0x536e7c0c..0x536e8294)
SMOOTH     = u16s(0x53ddd594, 0x61)     # 97-entry 0..0x800 blend ramp (0x536e7fa8)
G          = u16s(0x53ddd658, 1)[0]     # 0x40 (0x536e7bb8)
TARGET     = (118 * G) & 0xffff         # 7552: curve value forced at input W (0x536e7e14..0x536e7e64)
NORM       = 0x3f02 * (G >> 6)          # output scale divisor (0x536e7f94, 0x536e81d0)
IC9_PTRS   = 0x550204e0                 # 7 curves used by 0x536e82d0 (image control 9 only)
IC9_LEVELS = s32s(0x538f351c, 7)        # 0x80*2^(i/2)
CP_PTRS    = 0x55037604                 # ToneTableSecureKeeper: 12 R/G/B curves (0x536eedf4)
OUT_LUT    = 0x53dd1b80                 # 0x4001-entry LUT used when param+0x52 (0x536e8a04)

FAM = [[u16s(u32(u32(FAM_PTRS + 4 * f) + 4 * l), 256) for l in range(5)] for f in range(3)]
FAM_ADDR = [[u32(u32(FAM_PTRS + 4 * f) + 4 * l) for l in range(5)] for f in range(3)]

def _div12(x):                  # smull 0x2aaaaaab, asr #1, minus sign  (0x536e8278 / 0x536e82a8)
    hi = (x * 0x2aaaaaab) >> 32
    return (hi >> 1) - (1 if x < 0 else 0)

def _cdiv(a, b):                # ARM-style truncating signed divide (helper 0x5313d884)
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b > 0) else -q

def base_curve(key=0, contrast=0, highlight=0, shadow=0, X=0x2000, flag=0):
    """Steps are UI steps -4..+4. Returns 256 x u16 (0..0x4000) for inputs 0,16,..,4080 (12-bit).
    Mirrors 0x536e84c8 (packing) + 0x536e7b64 (builder)."""
    f4, f8, fc, f10 = key, contrast, -shadow, highlight      # 0x536e8518..0x536e8540: +0xc = 4 - SHbyte
    m = 0x100 if flag else 0x200
    r3 = (KEY_SCALE[f4 + 4] * m) >> 8
    W = ((X * r3) & 0xffffffff) >> 13
    if W <= 0x7f:   r6, e, lo = 0x80, 0x08, 0
    elif W > 0x800: r6, e, lo = 0x800, 0x80, 3
    else:
        r6, e = W, W >> 4
        lo = 3 if W >= 0x400 else 2 if W >= 0x200 else 1 if W > 0xff else 0
    hi = lo + 1
    A = [f10, 0, fc]                                       # regions: 0 highlight, 1 neutral, 2 shadow
    fa, fb, wa, wb = [], [], [], []
    for reg in range(3):
        v = 2 * f8 + A[reg]
        if v < -12:   a, b, x, y = 1, 2, 0, 0x200
        elif v > 12:  a, b, x, y = 0, 1, 0x200, 0
        elif v > 0:   t = _div12(v * 512); a, b, x, y = 0, 1, t, 0x200 - t
        else:         t = _div12((v + 12) * 512); a, b, x, y = 1, 2, t, 0x200 - t
        fa.append(a); fb.append(b); wa.append(x); wb.append(y)
    def fam(reg, lvl, i):
        return (wa[reg] * FAM[fa[reg]][lvl][i] + wb[reg] * FAM[fb[reg]][lvl][i] + 0x100) >> 9
    wL, wU = [], []
    for reg in range(3):                                   # 0x536e7ee0: pin curve(W) to TARGET
        cL, cU = fam(reg, lo, e), fam(reg, hi, e)
        if cL <= cU:        w = 0x200
        elif cU >= TARGET:  w = 0
        else:               w = ((TARGET - cU) << 9) // (cL - cU)
        wL.append(w); wU.append(0x200 - w)
    out = []
    for i in range(256):
        inp = 16 * i
        def val(reg):
            return (wU[reg] * fam(reg, hi, i) + wL[reg] * fam(reg, lo, i) + 0x100) >> 9
        vr, vn = val(2 if r6 >= inp else 0), val(1)
        o = vn
        if r6 < inp and f10 != 0:                          # 0x536e8100
            if inp >= 4 * r6: o = vr
            else:
                k = min(max(_cdiv(512 * i, r6) - 32, 0), 0x60); w = SMOOTH[k]
                o = (vr * w + 0x400 + vn * (0x800 - w)) >> 11
        if r6 > inp and fc != 0:                           # 0x536e8164
            if inp <= (r6 >> 2): o = vr
            else:
                k = min(max(_cdiv(r6 << 5, inp) - 32, 0), 0x60); w = SMOOTH[k]
                o = (vr * w + 0x400 + vn * (0x800 - w)) >> 11
        out.append(min(0x4000, ((o << 14) & 0xffffffff) // NORM))
    return out

def compose(curve, ch):         # 0x536e884c / 0x536e8944: ch[v>>6] with 6-bit linear interpolation
    res = []
    for v in curve:
        j = v >> 6
        if j > 0xfe: res.append(ch[255]); continue
        dlt = (ch[j + 1] - ch[j]) * (v & 0x3f)
        res.append(ch[j] + _cdiv(dlt, 64) if dlt < 0 else ch[j] + (dlt >> 6))
    return res

# ---- emulation --------------------------------------------------------------------------
class FwRun:
    def __init__(self):
        self.e = Emu()
    def base_curve(self, key, con, hl, sh, X=0x2000, flag=0):
        e, OUT, P, THIS = self.e, SCRATCH, SCRATCH + 0x10000, SCRATCH + 0x20000
        e.w(P, struct.pack("<iiiiiBxxxI", 0, key, con, -sh, hl, flag, X))
        e.call(0x536e7b64, THIS, OUT, P)
        return e.u16s(OUT, 256)
    def ic9_curve(self, X=0x2000):
        e, OUT, P, THIS = self.e, SCRATCH, SCRATCH + 0x10000, SCRATCH + 0x20000
        e.w(P, struct.pack("<iiiiiBxxxI", 0, 0, 0, 0, 0, 0, X))
        e.call(0x536e82d0, THIS, OUT, P)
        return e.u16s(OUT, 256)

def full_chain(imgctl, key=4, con=4, hl=4, sh=4, X=0x2000, cp_toning=None, lut_flag=0):
    """Run GammaTuning set 0x536e9000 on the real code. Byte values 0..8 (4 = neutral).
    Returns dict of 14-bit channel curves (R,G,B,Y at this+0x2a08..) and 10-bit HW tables."""
    from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_LR, UC_ARM_REG_PC
    from unicorn import UC_HOOK_CODE
    e = Emu(); u = e.u
    heap = [SCRATCH + 0x80000]
    def hook(uc, addr, size, _):
        if addr == 0x536af31c:                       # operator new / malloc stub
            n = uc.reg_read(UC_ARM_REG_R0); p = heap[0]; heap[0] += (n + 15) & ~15
            uc.mem_write(p, b"\0" * n); uc.reg_write(UC_ARM_REG_R0, p)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        elif addr == 0x536b93d0:                     # assert stub
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
    u.hook_add(UC_HOOK_CODE, hook, begin=0x536af31c, end=0x536af31c)
    u.hook_add(UC_HOOK_CODE, hook, begin=0x536b93d0, end=0x536b93d0)
    KEEP, KG, COORD, CG = 0x5536dab8, 0x5536dab4, 0x5536dbfc, 0x5536dbf8
    e.call(0x536eea90, KEEP); e.w(KG, struct.pack("<I", 1))          # ToneTableSecureKeeper ctor
    e.call(0x536effa0, COORD); e.w(CG, struct.pack("<I", 1))         # DigitalFilterGammaCoordinator ctor
    SET = SCRATCH + 0x60000                                           # capture settings (+0x77c look)
    e.w(SET, b"\0" * 0x800); e.w(SET + 0x77c, bytes([imgctl]))
    e.call(0x536f028c, COORD, SET, 0)                                 # per-look DF gamma (0x10 only)
    if cp_toning is not None:                                         # slot k=toning+1 -> keeper+8+0x12*(6+k)
        k = cp_toning + 1                                             # (0x536ef290: add r5,r4,#0xaa; str r5,[r4,#4])
        e.w(KEEP + 4, struct.pack("<I", KEEP + 8 + 0x12 * (6 + k)))
    THIS, PAR, REG = SCRATCH + 0x20000, SCRATCH + 0x40000, SCRATCH + 0xa0000
    e.w(THIS, b"\0" * 0x4000); e.w(PAR, b"\0" * 0x200); e.w(REG, b"\0" * 0x6000)
    e.w(THIS + 0x3220, b"\1")                                          # force recompute
    e.w(PAR + 0x14, struct.pack("<I", 0x53dd9d84))                     # gamma descriptor (builder 0x536dc394)
    e.w(PAR + 0x52, bytes([lut_flag])); e.w(PAR + 0x55, bytes([1 if imgctl == 9 else 0]))
    e.w(PAR + 0x64, struct.pack("<IIIII", X, key, con, sh, hl))        # +0x64 X, +0x68 key, +0x6c con, +0x70 SH, +0x74 HL
    e.w(PAR + 0x9b, bytes([1 if cp_toning is not None else 0]))
    e.call(0x536e9000, THIS, PAR, REG)
    ch = {n: e.u16s(THIS + off, 256) for n, off in (("base", 0), ("R", 0x2a08), ("G", 0x2c08), ("B", 0x2e08), ("Y", 0x3008))}
    hw = {n: e.u16s(THIS + off, 256) for n, off in (("R", 0x204), ("G", 0x404), ("B", 0x604), ("Y", 0x804))}
    return ch, hw

LOOKS = {0x0b: "Standard", 0x0c: "Vivid", 0x0d: "Monotone", 0x0e: "Soft Monotone", 0x0f: "Hard Monotone",
         0x10: "Hi-Contrast B&W", 0x11: "Positive Film", 0x12: "Bleach Bypass", 0x13: "Retro",
         0x14: "HDR Tone", 0x15: "Cross Process", 0x16: "Negative Film"}

def main():
    quick = "--quick" in sys.argv
    fw = FwRun()
    combos = [(k, c, h, s) for k in range(-4, 5) for c in range(-4, 5) for h in range(-4, 5) for s in range(-4, 5)]
    random.seed(1)
    if quick: combos = random.sample(combos, 300)
    bad = 0; n = 0
    for X in ([0x2000] if quick else [0x2000, 0x1000, 0x3000, 0x5000]):
        for cmb in combos:
            n += 1
            if base_curve(*cmb, X=X) != fw.base_curve(*cmb, X=X):
                bad += 1
                if bad < 5: print("MISMATCH", hex(X), cmb)
    print(f"base_curve vs emulated 0x536e7b64: {n - bad}/{n} identical")

    # full chain per look (neutral steps): checks composition and finds look-dependent tone
    looks = {}
    neutral = base_curve()
    for ic, name in LOOKS.items():
        cp = 0 if ic == 0x15 else None
        ch, hw = full_chain(ic, cp_toning=cp)
        assert ch["base"] == neutral, name
        looks[name] = {"image_control": ic, "same_as_neutral_base": all(ch[c] == neutral for c in "RGB"),
                       "R": ch["R"], "G": ch["G"], "B": ch["B"], "hw10_R": hw["R"], "hw10_G": hw["G"], "hw10_B": hw["B"]}
    cp_sets = {}
    for t, lab in enumerate("BMY"):
        ch, _ = full_chain(0x15, cp_toning=t)
        curves = [u16s(u32(CP_PTRS + 4 * (3 * (t + 1) + j)), 256) for j in range(3)]
        assert [ch[c] for c in "RGB"] == [compose(neutral, c) for c in curves], lab
        cp_sets[lab] = {"curve_indices": [3 * (t + 1) + j for j in range(3)],
                        "R": curves[0], "G": curves[1], "B": curves[2]}
    print("Cross Process R/G/B = compose(base, CP curve): verified for B, M, Y")
    # Hi-Contrast B&W digital-filter curve (coordinator buffers after 0x536f028c)
    e = Emu()
    C = SCRATCH + 0x50000; B0 = C + 0x1000
    e.w(C, struct.pack("<III", B0, B0 + 0x200, B0 + 0x400))
    e.call(0x536f0124, C, 2)
    hcbw = e.u16s(B0, 256)
    ic9 = fw.ic9_curve()

    sweeps = {}
    for name, idx in (("key", 0), ("contrast", 1), ("highlight", 2), ("shadow", 3)):
        sweeps[name] = {}
        for s in range(-4, 5):
            a = [0, 0, 0, 0]; a[idx] = s
            sweeps[name][str(s)] = base_curve(*a)
    out = {
        "source": "GR IIIx fw 1.60 work/fwdc243b-v160.decoded.bin, RTOS base 0x53000000",
        "curve_domain": "256 entries; entry i = 12-bit input 16*i (0..4080); values 0..16384 (14-bit, 16384 = white)",
        "neutral": neutral,
        "sweeps_one_step_at_a_time": sweeps,
        "algorithm": {
            "builder": "0x536e7b64 (packed by 0x536e84c8; reimplemented in fw_tone.base_curve, bit-exact)",
            "key_scale_q8": KEY_SCALE, "levels": LEVELS, "target": TARGET, "norm_divisor": NORM,
            "smooth_ramp_q11": SMOOTH, "default_X": 0x2000,
            "families": {["high", "neutral", "low"][f]: {"levels": {str(LEVELS[l]): {"addr": hex(FAM_ADDR[f][l]), "curve": FAM[f][l]} for l in range(5)}} for f in range(3)},
        },
        "looks_full_chain_neutral_steps": looks,
        "cross_process_rgb_curves": cp_sets,
        "hi_contrast_bw_df_curve": {"addr_table": "0x53efd288[1]=60", "curve": hcbw,
                                    "note": "applied to R,G,B after the base curve via 0x536e8be0 when image control 0x10"},
        "image_control_9_curve": ic9,
    }
    from emu import REPO
    path = os.path.join(REPO, "work", "imaging", "fw-tone.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    json.dump(out, open(path, "w"), separators=(",", ":"))
    print("wrote", path)

if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""GR IIIx fw 1.60: why a DNG renderer gets darker-than-camera results at high ISO, and what the
High-ISO NR setting selects. Offline, read-only.

Firmware part (always runs): instruction signatures, unicorn runs of the real code
(BaselineExposure writer 0x536db5a8, NR demand predicates, the full still ImageTuning via
tools/imaging/spatial/cap.py) checked against Python models.

Photo part (runs when GRLab sits next to this repo): every DNG's BaselineExposure against the
emulated writer, and, if GRLab's LibRaw build is present, raw saturation and the camera-JPEG vs
raw level across the two ISO sweeps (a small LibRaw helper is compiled into a temp folder).

  python3 tools/imaging/iso/fw_iso.py [--out DIR] [--no-photos]
  REPO (default: this repo), GRLAB (default: ../GRLab)

Writes fw-iso.json (default work/imaging/, git-ignored: it holds this unit's DNG levels).
Exit status 1 if any check fails. Labels: Read / Emulated / Measured / Inferred.
"""
import argparse, json, math, os, shutil, struct, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
SPATIAL = os.path.join(HERE, "..", "spatial")
sys.path.insert(0, SPATIAL)
from emu import Emu, u32, rd, vec, REPO, FW, d as IMG, F   # noqa: E402  (shared unicorn harness)
import fw_spatial as SP                                     # noqa: E402  (NR record readers, ISO table)

GRLAB = os.environ.get("GRLAB", os.path.join(os.path.dirname(os.path.abspath(REPO)), "GRLab"))
SESS = os.path.join(GRLAB, "work", "grcal-session")
CHECKS = {}
def check(name, ok, detail=""):
    CHECKS[name] = {"ok": bool(ok), "detail": detail}
    print(("PASS " if ok else "FAIL ") + name + (" - " + str(detail) if detail != "" else ""))
def iso_of(idx): return SP.iso_name(idx)
def sv_of(idx): return (idx + 8) / 8.0          # inverse of idx = round(8*Sv) - 8 (Read 0x536dd2ec)

# ------------------------------------------------------------------ 1. signatures (Read)
SIGS = {
    # clip level -> DNG WhiteLevel: C+0x38bbc = C+0x38ab4 (clip written by 0x536fe778, exposure.md 1)
    0x536FE5D8: "ldr r1, [r3, #0xab4]", 0x536FE5E8: "str r1, [r3, #0xbbc]",
    # DNG tag values: 0xc61d WhiteLevel <- C+0x38bbc, 0xc62a BaselineExposure <- C+0x38b64 / C+0x38b68
    0x535FB2D4: "ldr r2, [r3, #0xbbc]", 0x535FA264: "ldr r2, [r4, #0xb64]", 0x535FA26C: "ldr r2, [r4, #0xb68]",
    # BaselineExposure writer 0x536db5a8 (r1 = ImageTuning input)
    0x536DB5AC: "add r3, r1, #0x8000", 0x536DB5EC: "ldr r2, [r1, #0xab4]", 0x536DB6F0: "ldr r3, [r1, #0x2c8]",
    0x536DB6F4: "ldrb r2, [r1, #0x2c6]", 0x536DB720: "ldrb r3, [r3, #0xb7e]", 0x536DB790: "str r3, [r2, #0xb64]",
    # ImageTuning input fill 0x535059f0: bits = C+0xada, gain word = 0x2000, NR level = resolver(C+0x7c3)
    0x53505B38: "strb r3, [r4, #0x2c6]", 0x53505B40: "str r0, [r4, #0x2cc]", 0x53505B48: "str r3, [r4, #0x2c8]",
    0x53505B3C: "bl #0x536ee4f8", 0x53505AE4: "strb r2, [r4, #0x2b1]",
    0x53505AF4: "strb r0, [r4, #0x2b5]", 0x53505B00: "strb r0, [r4, #0x2b6]",
    # condition builder: NR level -> param+0x84 (levels 1..3, else 0) and C+0x349fd
    0x536DC614: "ldr r2, [r5, #0x2cc]", 0x536DC65C: "str r1, [r4, #0x84]",
    # ISO >= 12800 / >= 819200 flags pick the Suppress (cond+0x34) / Reduce (cond+0x40) tables
    0x536DC450: "ldrb r3, [r5, #0x2b6]", 0x536DC774: "ldrb r2, [r5, #0x2b5]",
    # Suppress / Reduce index their tables by param+0x84
    0x536EB2F0: "ldrb r2, [r1, #0x84]", 0x536EB044: "ldr r2, [r1, #0x84]",
    # param+0x46 = ISO index (same value as +0x44) indexes the YCbCrOperation table at param+0x30
    0x536DD3A4: "strh r3, [r5, #0x46]", 0x536E73D0: "ldrh r3, [r1, #0x46]", 0x536E73D8: "ldr r2, [r1, #0x30]",
    # Bv index param+0x50 = max(round(8*Bv), -68) + 68; ToneControl passes it only to the Auto-SC statistics
    0x536DD44C: "strh r3, [r5, #0x50]", 0x536E9678: "ldrh ip, [r8, #0x50]", 0x536E96C0: "bl #0x536c2a30",
    # FE gain split 0x53433328: analog gain capped at 0x40000, the rest digital (Q13)
    0x534334E8: "cmpeq r0, #0x40000", 0x534334EC: "lsrhi r2, r0, #5", 0x53433514: "str r2, [r4, #0x78]",
}
def check_sigs():
    import capstone
    md = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_ARM)
    bad = []
    for a, want in SIGS.items():
        i = next(md.disasm(IMG[F(a):F(a) + 4], a))
        got = f"{i.mnemonic} {i.op_str}"
        if got != want: bad.append((hex(a), got, want))
    check("signatures (%d instructions)" % len(SIGS), not bad, bad[:3])

# ------------------------------------------------------------------ 2. BaselineExposure writer (Read + Emulated)
BE_DEN = u32(0x53EFD1EC + 4)                    # 65536 (Read)
def f64(a): return struct.unpack("<d", rd(a, 8))[0]
BE_K = {"num": f64(0x536DB7C8), "hc_off": f64(0x536DB7B8), "hc_on": f64(0x536DB7C0), "q13": f64(0x536DB7B0), "scale": f64(0x536DB7D0)}
def be_model(clip, hc, bits=14, g=0x2000):
    """0x536db5a8: BE = trunc(65536*log2(1448*g*clip / (K*8192*(2^bits-1)))), K = 2048 (HC off) / 1024 (on)."""
    k = BE_K["hc_on"] if hc else BE_K["hc_off"]
    x = BE_K["num"] / (k * (BE_K["q13"] / g) * (((1 << bits) - 1) / clip))
    v = math.log(x) / math.log(2.0) * BE_K["scale"]
    return int(v)                              # vcvt.s32.f64 truncates toward zero
class BEEmu:
    def __init__(self):
        self.e = Emu({0x536EF9B8: 0, 0x53820074: None})   # per-channel table helper, stack-guard fail
        self.inp = self.e.alloc(0x10000); self.C = self.e.alloc(0x80000)
    def run(self, clip, hc, bits=14, g=0x2000):
        e, I, C = self.e, self.inp + 0x8000, self.C
        e.w(I, b"\0" * 0x1000); e.w32(I + 0x2D0, C); e.w8(I + 0x2C6, bits); e.w32(I + 0x2C8, g)
        for o in (0x2BE, 0x2C0, 0x2C2, 0x2C4): e.w16(I + o, 1)   # divisors of the per-channel loop
        e.w32(C + 0x38AB4, clip); e.w8(C + 0xB7E, hc)
        e.call(0x536DB5A8, 0, self.inp)
        return struct.unpack("<i", e.r(C + 0x38B64, 4))[0], e.r32(C + 0x38B68)
def check_be(be):
    bad = []; n = 0
    for clip in list(range(1000, 16384, 397)) + [16383, 16316, 12200, 8192]:
        for hc in (0, 1):
            for bits, g in ((14, 0x2000), (12, 0x2000), (14, 0x2400)):
                num, den = be.run(clip, hc, bits, g); n += 1
                if (num, den) != (be_model(clip, hc, bits, g), BE_DEN): bad.append((clip, hc, bits, g, num))
    check("BaselineExposure model == emulated 0x536db5a8", not bad, "%d cases, %d mismatches %s" % (n, len(bad), bad[:3]))

# ------------------------------------------------------------------ 3. ImageTuning: what depends on ISO, Bv, NR level (Emulated)
NR_EE_RANGES = [(0x11C0, 0x11C2, "LumaNr byte"), (0x5168, 0x5368, "EE group-0 tone LUT"),
                (0x5D40, 0x5E00, "Suppress arrays 1/2 (regs+0x5d48 / +0x5de8)"), (0x5E60, 0x5F30, "Suppress")]
def diff_ranges(a, b):
    out, i = [], 0
    while i < len(a):
        if a[i] != b[i]:
            j = i
            while j < len(a) and (a[j] != b[j] or a[j + 1:j + 9] != b[j + 1:j + 9]): j += 1
            out.append((i, j)); i = j
        else: i += 1
    return out
def check_imagetuning(cap, J):
    R = lambda **k: cap.e.r(cap.run(**k), 0x7EE0)
    # Bv (C+0xb60) changes nothing
    bad = []
    for idx in (32, 60, 88):
        base = R(sv=sv_of(idx), bv=5.0)
        for bv in (-4.0, 0.0, 2.5, 10.0, 15.0):
            if R(sv=sv_of(idx), bv=bv) != base: bad.append((idx, bv))
    check("ImageTuning registers do not depend on Bv (C+0xb60, 15 cases)", not bad, bad[:3])
    # ISO changes only NR / edge registers
    base = R(sv=sv_of(32)); seen = {}; outside = []
    for idx in range(21, 144, 4):
        for lo, hi in diff_ranges(base, R(sv=sv_of(idx))):
            tag = next((nm for a, b, nm in NR_EE_RANGES if a <= lo and hi <= b), None)
            if tag is None: outside.append((idx, hex(lo), hi - lo))
            else: seen.setdefault(tag, []).append(idx)
    J["imagetuning_iso_dependent_registers"] = {k: "changes between ISO idx 32 and idx %s" % sorted(set(v))[:6] for k, v in seen.items()}
    check("ImageTuning: ISO (idx 21..143 vs 32) changes only NR / edge registers, no tone, gamma or colour", not outside, outside[:3])
    # NR level as passed in input+0x82cc (resolver output), plus the ISO >= 12800 / >= 819200 flags
    bad = []
    for idx in (32, 72, 88, 104, 136):
        f5 = int(iso_of(idx) >= 12800); f6 = int(iso_of(idx) >= 819200)
        base = R(sv=sv_of(idx), iset={0x82CC: 5, 0x82B5: f5, 0x82B6: f6})
        for lv in (0, 1, 2, 3):
            if R(sv=sv_of(idx), iset={0x82CC: lv, 0x82B5: f5, 0x82B6: f6}) != base: bad.append((idx, lv))
    check("ImageTuning registers do not depend on the NR level input+0x82cc (0/1/2/3/5 x 5 ISO)", not bad, bad[:3])

def check_tables(J):
    # YCbCrOperation per-ISO table (param+0x30 -> **0x53dce744 / **0x53dcf5ec / **0x53dcf5e8), 26-byte records
    rows = {}
    ok = True
    for name, pp in (("no HC 0x53dce744", 0x53DCE744), ("HC 0x53dcf5ec", 0x53DCF5EC), ("0x53dcf5e8", 0x53DCF5E8)):
        t = u32(pp); r0 = rd(t, 26)
        same = all(rd(t + 26 * i, 26) == r0 for i in range(144)); ok &= same
        rows[name] = {"table": hex(t), "all_144_identical": same, "record": list(r0[:4]) + [x - 65536 if x > 32767 else x for x in struct.unpack("<11H", r0[4:26])]}
    ok &= rows["no HC 0x53dce744"]["record"] == rows["HC 0x53dcf5ec"]["record"]
    J["ycbcr_operation_param30"] = rows
    check("param+0x30 tables: one record for every ISO, HC on and off identical (Read)", ok)
    # Suppress (cond+0x34) and Reduce (cond+0x40): the [level] copies
    sup = SP.suppress_records(); same_s = all(v["levels_identical"] for v in sup.values())
    for alt in (0x53DDDE0C,):
        for k in range(4):
            arr = u32(alt + 4 * k)
            lv = [[rd(u32(u32(arr + 4 * m) + 4 * i), 24) for i in range(144)] for m in range(4)]
            same_s &= all(lv[m] == lv[0] for m in range(4))
    same_r = True; red = {}
    for T in (0x53DDDC50, 0x53DDDC70):
        lvp = u32(T + 4)
        recs = [[rd(u32(u32(lvp + 4 * m) + 4 * i), 24) for i in range(144)] for m in range(4)]
        same_r &= all(recs[m] == recs[0] for m in range(4))
        red[hex(T)] = {i: list(recs[0][i]) for i in (32, 64, 88, 95, 96, 120)}
    J["reduce_records_level0"] = red
    check("Suppress and Reduce: the four NR-level copies are identical (Read)", same_s and same_r, "suppress %s reduce %s" % (same_s, same_r))

def check_nr_demand(J):
    e = Emu(); C = e.alloc(0x1000); a = []; b = []; c = []
    for idx in range(0, 0x8A):
        for out, fn in ((a, 0x536EE780), (b, 0x536EE70C), (c, 0x536EE698)):
            vals = set()
            for mode in (0, 1, 2, 3, 5):
                e.w(C, b"\0" * 0x1000); e.w8(C + 0x7C3, mode); e.wf(C + 0xB68, sv_of(idx))
                vals.add(e.call(fn, 0, C) & 0xFF)
            out.append(vals)
    ok = all(v == {1} for v in a) and all(v == {int(iso_of(i) >= 12800)} for i, v in enumerate(b)) \
        and all(v == {int(iso_of(i) >= 819200)} for i, v in enumerate(c))
    J["nr_demand"] = {"0x536ee780 (-> input+0x82b7)": "1 for every mode and ISO",
                      "0x536ee70c (-> input+0x82b5)": "ISO >= 12800 (any mode)",
                      "0x536ee698 (-> input+0x82b6)": "ISO >= 819200 (any mode)"}
    check("NR demand predicates (emulated, 5 modes x 138 ISO idx): constant 1 / ISO>=12800 / ISO>=819200", ok)

def nr_tables(J):
    """Per menu setting and ISO index: resolved level, param+0x84, C+0x349fd, ImageTuning NR records (Read)."""
    names = {0: "Auto", 1: "Low", 2: "Medium", 3: "High", 5: "Off"}
    code = {1: 2, 2: 4, 3: 3}                    # C+0x349fd (0x536dc6d4 / 0x536dc7b8 / 0x536dc63c)
    lum = SP.lumanr_records(); out = {}
    for mode, nm in names.items():
        rows = {}
        for idx in range(21, 0x8A, 4):
            lv = SP.nr_resolve(mode, idx)
            rows[iso_of(idx)] = {"idx": idx, "level": lv, "param84": lv if lv in (1, 2, 3) else 0,
                                 "C_349fd": code.get(lv, 0), "lumanr_rec": lum[idx][:2]}
        out[nm] = rows
    out["Custom"] = "per ISO band byte C+0x7c4+band: 0/1/2 -> level 1/2/3, >= 3 -> 5 (Off); see fw-spatial.json custom_band_by_iso_idx"
    J["nr_per_setting"] = out
    J["ppu_nr_selection"] = {
        "calc": "0x536edbbc(tables, spec) from CaptureControlService 0x53642b34 (Read)",
        "spec": "spec[0] = ISO idx (capture struct +0x2c), spec[1] = 3 if capture +0x19 == 0 else 0, spec[6] = sub (+0x2e), "
                "spec[7] = +0x38, spec[8] = (+0x30 != 0 and +0x2f == 0), spec[9] = +0x2f",
        "tables": "mode 0: 20-byte 0x550375ec + 12-byte 0x550375d4 (replaced by 0x550375b4 / 0x550375cc / 0x550375ac when spec[9] / [8] / [7]); "
                  "mode 1: 0x550375f4 + 0x550375bc; mode 2: 0x550375e4 + 0x550375c4; mode 3: 0x550375fc + 0x550375dc",
        "note": "modes 1 and 2 are not reached from this caller; the High-ISO NR menu value is not an input (Read)",
        "records": SP.ppu_records()}

# ------------------------------------------------------------------ 4. photos
HELPER = r'''
#include <libraw/libraw.h>
#include <cstdio>
#include <vector>
int main(int argc,char**argv){ const int G=12;
 for(int k=1;k<argc;k++){ LibRaw r; if(r.open_file(argv[k])||r.unpack()){printf("{\"f\":\"%s\",\"err\":1}\n",argv[k]);continue;}
  auto&s=r.imgdata.sizes; unsigned short*im=r.imgdata.rawdata.raw_image; std::vector<long> h(65536,0);
  for(int y=s.top_margin;y<s.top_margin+s.height;y++) for(int x=s.left_margin;x<s.left_margin+s.width;x++) h[im[(size_t)y*s.raw_pitch/2+x]]++;
  int mx=0; for(int i=0;i<65536;i++) if(h[i]) mx=i; unsigned wl=r.imgdata.color.dng_levels.dng_whitelevel[0]; long above=0,n=0;
  for(int i=0;i<65536;i++){ n+=h[i]; if(i>(int)wl) above+=h[i]; }
  printf("{\"f\":\"%s\",\"max\":%d,\"count_max\":%ld,\"frac_above_wl\":%.6f,\"grid\":[",argv[k],mx,h[mx],(double)above/n);
  int w=s.width,hh=s.height;
  for(int gy=0;gy<G;gy++) for(int gx=0;gx<G;gx++){ double ss=0; long nn=0;
   int x0=s.left_margin+((w*gx/G)&~1),x1=s.left_margin+((w*(gx+1)/G)&~1),y0=s.top_margin+((hh*gy/G)&~1),y1=s.top_margin+((hh*(gy+1)/G)&~1);
   for(int y=y0;y<y1;y+=2) for(int x=x0+1;x<x1;x+=2){ ss+=im[(size_t)y*s.raw_pitch/2+x]; nn++; }
   printf("%s%.2f",(gy||gx)?",":"",ss/nn); }
  printf("]}\n"); } }
'''
def build_helper(tmp):
    G = os.path.join(GRLAB, "build", "grcal")
    lib, inc = os.path.join(G, "liblibraw.a"), os.path.join(G, "_deps", "libraw-src")
    if not (os.path.exists(lib) and os.path.isdir(inc)) or not shutil.which("clang++"): return None
    src = os.path.join(tmp, "rawgrid.cpp"); exe = os.path.join(tmp, "rawgrid")
    open(src, "w").write(HELPER)
    r = subprocess.run(["clang++", "-O2", "-std=c++17", "-I" + inc, src, lib, "-lz", "-o", exe], capture_output=True, text=True)
    return exe if r.returncode == 0 else None
def exif_json(paths, tags):
    r = subprocess.run(["exiftool", "-j", "-n"] + ["-" + t for t in tags] + paths, capture_output=True, text=True)
    return json.loads(r.stdout or "[]")
def photo_checks(be, J):
    if not os.path.isdir(SESS) or not shutil.which("exiftool"):
        print("skip photo checks: no", SESS); J["photos"] = "skipped"; return
    import glob
    # a. BaselineExposure of every DNG in these folders == emulated writer(clip = WhiteLevel, HC = DynamicRangeExpansion)
    folders = ["monitor-isosweep", "indoor-isosweep", "monitor-hc200", "monitor-hc1600", "monitor-hc3200", "monitor-hc6400",
               "indoor-hc200", "indoor-hc3200", "indoor-iso3200", "monitor-iso12800", "monitor-iso25600", "late-corr", "outside-corr"]
    paths = [p for f in folders for p in sorted(glob.glob(os.path.join(SESS, f, "*.DNG")))]
    meta = exif_json(paths, ["ExifIFD:ISO", "SubIFD:BlackLevel", "SubIFD:WhiteLevel", "IFD0:BaselineExposure", "Pentax:DynamicRangeExpansion"])
    bad = []; per_iso = {}
    for m in meta:
        wl = int(m["WhiteLevel"]); hc = 1 if str(m.get("DynamicRangeExpansion", "0")).split()[0] in ("1", "On") else 0
        num, den = be.run(wl, hc)
        if abs(num / den - float(m["BaselineExposure"])) > 2e-6: bad.append((os.path.basename(m["SourceFile"]), m["BaselineExposure"], num / den))
        bl = float(str(m["BlackLevel"]).split()[0]); iso_s = int(m["ISO"]) // (2 if hc else 1)
        per_iso.setdefault(iso_s, set()).add((bl, wl))
    check("DNG BaselineExposure == emulated 0x536db5a8(clip = DNG WhiteLevel, HC) for %d DNGs" % len(meta), not bad and meta, bad[:3])
    J["dng_levels_this_unit"] = {iso: sorted(v) for iso, v in sorted(per_iso.items())}
    tab = {}
    for iso, v in sorted(per_iso.items()):
        bl, wl = sorted(v)[len(v) // 2]
        tab[iso] = {"BL": bl, "WL": wl, "BE_hc_off": round(be.run(wl, 0)[0] / BE_DEN, 4),
                    "libraw_minus_camera_EV": round(-math.log2((wl - bl) / wl), 4)}
    ref = tab.get(200, {}).get("libraw_minus_camera_EV", 0.0)
    fitted = {}
    fj = os.path.join(GRLAB, "tools", "grcal", "fitted.json")
    if os.path.exists(fj): fitted = {int(a): b for a, b in json.load(open(fj)).get("iso_ev", [])}
    for iso, t in tab.items():
        t["correction_rel_iso200_EV"] = round(ref - t["libraw_minus_camera_EV"], 4)
        if iso in fitted: t["grlab_fitted_iso_ev"] = fitted[iso]; t["residual_EV"] = round(fitted[iso] - t["correction_rel_iso200_EV"], 3)
    J["iso_correction_this_unit"] = tab
    # b/c. raw saturation and JPEG-vs-raw level across the ISO sweeps (needs GRLab's LibRaw build)
    tmp = tempfile.mkdtemp(prefix="fw-iso-")
    try:
        exe = build_helper(tmp)
        if not exe:
            print("skip raw checks: GRLab LibRaw build not found"); J["raw_checks"] = "skipped"; return
        import numpy as np
        from PIL import Image
        def lin(x): x = x / 255.0; return np.where(x <= 0.04045, x / 12.92, ((x + 0.055) / 1.055) ** 2.4)
        sweep = {}
        for folder in ("monitor-isosweep", "indoor-isosweep"):
            ps = sorted(glob.glob(os.path.join(SESS, folder, "*.DNG")))
            raw = [json.loads(l) for l in subprocess.run([exe] + ps, capture_output=True, text=True).stdout.splitlines()]
            mt = {os.path.basename(m["SourceFile"]): m for m in exif_json(ps, ["ExifIFD:ISO", "SubIFD:BlackLevel", "SubIFD:WhiteLevel"])}
            rows = []
            for r in raw:
                m = mt[os.path.basename(r["f"])]; bl = float(str(m["BlackLevel"]).split()[0]); wl = int(m["WhiteLevel"])
                im = np.asarray(Image.open(r["f"][:-4] + ".JPG").convert("RGB"), dtype=np.float64); H, W = im.shape[:2]
                y = 0.2126 * lin(im[..., 0]) + 0.7152 * lin(im[..., 1]) + 0.0722 * lin(im[..., 2])
                y8 = 0.299 * im[..., 0] + 0.587 * im[..., 1] + 0.114 * im[..., 2]
                blk = lambda a: a[:H // 12 * 12, :W // 12 * 12].reshape(12, H // 12, 12, W // 12).mean(axis=(1, 3))
                rows.append({"f": os.path.basename(r["f"]), "iso": int(m["ISO"]), "bl": bl, "wl": wl, "max": r["max"],
                             "count_max": r["count_max"], "frac_above_wl": r["frac_above_wl"],
                             "r": np.array(r["grid"]).reshape(12, 12) - bl, "j": blk(y), "j8": blk(y8)})
            ref = next(x for x in rows if x["iso"] == 200); msk = (ref["j8"] > 40) & (ref["j8"] < 200)
            out = []
            for x in sorted(rows, key=lambda z: (z["iso"], z["f"])):
                lr = float(np.median(np.log2(np.maximum(x["r"][msk], 1) / np.maximum(ref["r"][msk], 1))))
                lj = float(np.median(np.log2(x["j"][msk] / ref["j"][msk])))
                q = lambda z: math.log2((z["wl"] - z["bl"]) / z["wl"])
                out.append({"file": x["f"], "iso": x["iso"], "raw_level_EV": round(lr, 3), "jpeg_level_EV": round(lj, 3),
                            "libraw_prediction_EV": round(lr - (q(x) - q(ref)), 3), "raw_max": x["max"],
                            "pixels_at_raw_max": x["count_max"], "frac_raw_above_WhiteLevel": x["frac_above_wl"], "BL_plus_WL": x["bl"] + x["wl"]})
            sweep[folder] = out
        J["iso_sweeps"] = sweep
        allr = [r for v in sweep.values() for r in v]
        dev = max(abs(r["jpeg_level_EV"] - r["raw_level_EV"]) for r in allr)
        check("camera JPEG level follows (raw - BlackLevel) at every ISO 100..25600 (both sweeps, max |dJPEG - draw| <= 0.03 EV)",
              dev <= 0.03, "max %.3f EV over %d shots" % (dev, len(allr)))
        hi = [r for r in allr if r["iso"] == 25600]
        check("the LibRaw-style (raw-BL)/(WL-BL) normalisation is off by > 0.4 EV at ISO 25600 (rejected as the camera's rule)",
              all(abs(r["jpeg_level_EV"] - r["libraw_prediction_EV"]) > 0.4 for r in hi), [r["libraw_prediction_EV"] for r in hi])
        sat = [r for r in sweep["indoor-isosweep"] if r["iso"] >= 400]
        check("DNG WhiteLevel is a range above black: raw piles up at 16383, exceeds WhiteLevel, and BL + WL <= 16383 "
              "(indoor sweep, ISO >= 400)",
              all(r["raw_max"] == 16383 and r["pixels_at_raw_max"] > 10000 and r["frac_raw_above_WhiteLevel"] > 0 and r["BL_plus_WL"] <= 16383 for r in sat),
              [(r["iso"], r["frac_raw_above_WhiteLevel"]) for r in sat][:4])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

# ------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--out", default=os.path.join(REPO, "work", "imaging"))
    ap.add_argument("--no-photos", action="store_true"); a = ap.parse_args()
    t0 = time.time()
    J = {"firmware": "GR IIIx 1.60, " + os.path.relpath(FW, REPO),
         "labels": "Read = code/data; Emulated = unicorn run of the real code; Measured = DNG/JPEG files; Inferred = interpretation"}
    check_sigs()
    be = BEEmu(); check_be(be)
    J["baseline_exposure_rule"] = {
        "writer": "0x536db5a8 -> C+0x38b64 / C+0x38b68 (= 65536) -> DNG tag 0xc62a via 0x535fa244",
        "formula": "BE = trunc(65536*log2(1448*g*clip / (K*8192*(2^bits-1))))/65536, K = 2048 HC off / 1024 HC on, "
                   "g = input+0x82c8 = 0x2000, bits = C+0xada (14), clip = C+0x38ab4 = DNG WhiteLevel",
        "i.e.": "BE = log2(WhiteLevel/16383) - 0.5 (+1 with Highlight Correction), 1448/2048 = 2^-0.5002",
        "constants": BE_K, "denominator": BE_DEN,
        "white_level": "C+0x38bbc = C+0x38ab4 (0x536fe5e8): the clip level 0x536fe778 computes as a range ABOVE black; "
                       "the DNG stores it as an absolute WhiteLevel"}
    from cap import Cap
    cap = Cap()
    check_imagetuning(cap, J); check_tables(J); check_nr_demand(J); nr_tables(J)
    J["colorlpf"] = {"record": SP.colorlpf_record0(),
                     "writer": "0x536e4e94: byte0 -> regs+0x14a8 bit0 (enable), byte1 -> bit4, 9 x u16 -> 9-bit fields regs+0x14c8..0x14d8, "
                               "bytes 8..11 -> regs+0x14e8..0x14eb, 7 x u16 (+0xc..+0x18) -> 10-bit fields regs+0x14f0.. (all zero)"}
    if not a.no_photos: photo_checks(be, J)
    J["checks"] = CHECKS
    os.makedirs(a.out, exist_ok=True)
    p = os.path.join(a.out, "fw-iso.json")
    with open(p, "w") as fh: json.dump(J, fh, indent=1, default=str)
    ok = all(c["ok"] for c in CHECKS.values())
    print("wrote", p, "| %d/%d checks pass | %.0fs" % (sum(c["ok"] for c in CHECKS.values()), len(CHECKS), time.time() - t0))
    sys.exit(0 if ok else 1)

if __name__ == "__main__":
    main()

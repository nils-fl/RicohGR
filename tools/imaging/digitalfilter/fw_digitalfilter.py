#!/usr/bin/env python3
"""GR IIIx fw 1.60 DigitalFilter effects: HDR Tone, Creative Shading, Clarity, Grain.

Offline and read-only. Runs the effect builders of the Retouch/IIP engine in unicorn with the
hardware execute (0x5368a74c / 0x5376cd10) stubbed, records every unit setter call and the
register packets each unit holds when it is submitted, and checks the parameters against
formulas and firmware tables. Firmware: $REPO/work/fwdc243b-v160.decoded.bin (emu.py from
../spatial is reused unchanged). Writes fw-digitalfilter.json to --out (default
$REPO/work/imaging). Exit status 1 if any check fails.

Labels in comments: Read = from the disassembly, Emulated = ran in unicorn, Inferred = meaning.
All values are firmware constants; nothing per-unit (calibration) is read or written.
"""
import argparse, json, math, os, re, struct, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "spatial"))
import numpy as np
from emu import Emu, vec, rd, REPO
from unicorn.arm_const import (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
                               UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R11)

CHECKS = {}
def check(name, ok, detail=""):
    CHECKS[name] = {"ok": bool(ok), "detail": detail}
    print(("PASS " if ok else "FAIL ") + name + (" - " + detail if detail else ""))

S16 = lambda v: v - 0x10000 if v & 0x8000 else v
S32 = lambda v: v - (1 << 32) if v & 0x80000000 else v

# ---------------------------------------------------------------- harness (Read: addresses)
NEW, DELETE = 0x536AF2A8, 0x536AF2E4           # operator new / delete
EXEC, RUN, ADDIMG, LOG = 0x5368A74C, 0x5376CD10, 0x5368A864, 0x536B82D4
EFFECTS = 0x53680DC0                           # DigitalFilter effect chain (ctx, par, out_size*)
GPC_DUMP, GPC_DUMP_FLAGS = 0x536778AC, 0x53677B84
CLOCK = 0x536AFBE4                             # reads the RTC (0x53050c30); faults in unicorn
VT = {k + 4: v for k, v in {0x53D5777C: 'Loader', 0x53D577CC: 'Lut', 0x53D56D3C: 'Affine', 0x53D575E4: 'Blend',
                             0x53D57654: 'Csc', 0x53D576B4: 'Gpc', 0x53D57D5C: 'Spf', 0x53D57D9C: 'Store'}.items()}
STUBS = {ADDIMG: 1, 0x5376BFDC: 1, 0x5368A510: 1, 0x5383C834: 0, 0x5383C8A8: 0, 0x5383C93C: 0, 0x5383C9A8: 0,
         0x53820074: 0, CLOCK: 1}
# setter address -> (name, number of word args incl. r0)  (Read: call sites in the four builders)
SET = {0x536789F0: ('Loader.ctor', 3), 0x53675594: ('Csc.set', 19), 0x5368B6B4: ('Spf.ctor', 3),
       0x5368BA78: ('Spf.k0', 10), 0x5368BC58: ('Spf.k1', 10), 0x5368BB18: ('Spf.k2', 10), 0x5368BCE8: ('Spf.k3', 10),
       0x53674F54: ('Blend.ctor', 2), 0x536750A4: ('Blend.p0', 5), 0x536750E0: ('Blend.p1', 5),
       0x53679180: ('Lut.ctor', 2), 0x5368C3D8: ('Store.ctor', 3), 0x5368C6B8: ('Store.clip', 7),
       0x5368C5F0: ('Store.c5f0', 6), 0x5368C71C: ('Store.c71c', 6),
       0x536748D4: ('AffP.ctor', 6), 0x53674938: ('AffP.set', 12), 0x53674504: ('Aff.ctor', 3),
       0x53674A8C: ('AffP.a8c', 8), 0x53674B60: ('AffP.b60', 8), 0x53674C10: ('AffP.c10', 8),
       0x53676A7C: ('GpcP.6a7c', 8), 0x53676E14: ('GpcP.6e14', 8), 0x53677268: ('GpcP.7268', 8),
       0x5376BBA0: ('Img', 5), 0x5376BC08: ('Img.p0', 4), 0x5376BC38: ('Img.p3', 4),
       0x5367DF04: ('OP_df04', 8), 0x5367E30C: ('OP_e30c', 8), 0x5367E6DC: ('OP_e6dc', 8), 0x5367EBBC: ('OP_ebbc', 8),
       0x5367EEF4: ('OP_eef4', 9), 0x5367F654: ('OP_f654', 8), 0x5367FBA4: ('OP_fba4', 9),
       0x5367B540: ('SHADING', 8), 0x5367C158: ('CLARITY', 8), 0x53680088: ('HDR', 6), 0x5367AD3C: ('GRAIN', 8)}

def cfmt(e, fmt, args):
    ai = iter(args)
    def rep(m):
        spec = m.group(0); conv = spec[-1]
        if conv == '%': return '%'
        v = next(ai)
        if conv == 's':
            try: return (spec[:-1] + 's') % e.r(v, 200).split(b'\0')[0].decode('latin1')
            except Exception: return '<%x>' % v
        if conv == 'c': return chr(v & 0xff) if 32 <= (v & 0xff) < 127 else ' '
        if conv in 'di': return (spec[:-1] + 'd') % S32(v)
        return spec % v
    return re.sub(r'%[-0-9]*[diuxXsc%]', rep, fmt)

class E(Emu):
    def __init__(s, hooks=None):
        Emu.__init__(s, dict(STUBS)); s.execs, s.log, s.ev = [], [], []; s.hooks = hooks or {}
        s.peek = {}                                # name -> callback(e, args) run at setter entry
    def args(s, n):
        u = s.u; sp = u.reg_read(UC_ARM_REG_SP)
        a = [u.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)]
        return (a + [s.r32(sp + 4 * i) for i in range(max(0, n - 4))])[:n]
    def _hook(s, u, addr, size, _):
        if addr in s.hooks: s.hooks[addr](s)
        if addr in SET:
            nm, n = SET[addr]; a = s.args(n); s.ev.append((nm, a))
            if nm in s.peek: s.peek[nm](s, a)
        ret = lambda v: (u.reg_write(UC_ARM_REG_R0, v), u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR)))
        if addr == NEW: return ret(s.alloc(max(u.reg_read(UC_ARM_REG_R0), 4)))
        if addr == DELETE: return ret(u.reg_read(UC_ARM_REG_R0))
        if addr == LOG:
            sp = u.reg_read(UC_ARM_REG_SP); fmt = s.r(s.r32(sp), 400).split(b'\0')[0].decode('latin1')
            s.log.append(cfmt(s, fmt, [s.r32(sp + 4 + 4 * i) for i in range(fmt.count('%'))])); return ret(0)
        if addr == RUN:                            # direct graph run (Shading, Grain): r1 = run descriptor
            s.ev.append(('RUN', [u.reg_read(UC_ARM_REG_R1)])); s.execs.append(dict(ctl=[], snap={}, gpk={}, desc=u.reg_read(UC_ARM_REG_R1)))
            if 'RUN' in s.peek: s.peek['RUN'](s, [u.reg_read(UC_ARM_REG_R1)])
            return ret(1)
        if addr == EXEC:                           # Execute(rs, pkg, n, ctl0, ctl1...): snapshot every control
            sp = u.reg_read(UC_ARM_REG_SP); n = u.reg_read(UC_ARM_REG_R2)
            ctl = [u.reg_read(UC_ARM_REG_R3)] + [s.r32(sp + 4 * i) for i in range(max(0, n - 1))]
            s.execs.append(dict(ctl=ctl, snap={c: s.r(c, 0x400) for c in ctl},
                                gpk={c: s.r(s.r32(c + 0xD8), s.r32(c + 0xDC)) for c in ctl if s.kind(c) == 'Gpc'}))
            s.ev.append(('EXEC', [len(s.execs) - 1])); return ret(1)
        return Emu._hook(s, u, addr, size, _)
    def kind(s, c): return VT.get(s.r32(c), hex(s.r32(c)))
    def img(s, w, h, addr):
        o = s.alloc(0x40)
        s.w32(o + 4, addr); s.w32(o + 8, addr + 0x1000000); s.w32(o + 0xC, addr + 0x2000000)
        s.w16(o + 0x10, w); s.w16(o + 0x12, h); s.w16(o + 0x14, (w * 2 + 15) & ~15); return o
    def gpc_program(s, ctl, packet):
        """Print a GPC packet with the firmware's own dumper 0x536778ac (all four configs forced on)."""
        pk = s.r32(ctl + 0xD8); sz = s.r32(ctl + 0xDC); s.w(pk, packet)
        gp = s.alloc(0x20); s.w32(gp + 4, (sz - 0x440) // 0x80); s.w32(gp + 8, pk); s.w32(gp + 0xC, pk)
        s.log = []
        s.hooks[GPC_DUMP_FLAGS] = lambda e: e.w(e.u.reg_read(UC_ARM_REG_R11) - 0x17C, b'\1\1\1\1')
        s.call(GPC_DUMP, gp); del s.hooks[GPC_DUMP_FLAGS]
        return [l.rstrip() for l in s.log if l.strip()]

def run_effects(cfg, W=6000, H=4000, f=1.0, peek=None):
    """cfg = DigitalFilter cfg halfwords [shading, clarity, grain, hdr] (cfg+0/+2/+4/+6), f = float cfg+8."""
    e = E(); e.peek = peek or {}
    A = e.img(W, H, 0x70000000); B = e.img(W, H, 0x78000000)
    c = e.alloc(16)
    for i, v in enumerate(cfg): e.w16(c + 2 * i, v)
    e.wf(c + 8, f)
    par = e.alloc(0x40)
    for off, v in ((4, A), (8, B), (0x10, c), (0x2C, 0x68000000), (0x30, 0x7FFFFFFF)): e.w32(par + off, v)
    e.u.mem_map(0x68000000, 0x4000000)
    e.call(EFFECTS, e.alloc(0x40), par, 0)
    return e

def evs(e, name): return [a for n, a in e.ev if n == name]
def csc_matrix(a): m = [S16(x & 0xFFFF) for x in a[2:18]]; return a[1], [m[0:4], m[4:8], m[8:12], m[12:16]]

# ================================================================ 1. HDR Tone (cfg+6 = 0..3)
HDR_LUT = {"T0": 0x538F209C, "T1": 0x538F229C, "T2": 0x538F249C}   # 256 x s16 each (Read)
def hdr():
    runs = {s: run_effects([0, 0, 0, s]) for s in (0, 1, 2, 3)}
    out = {}
    check("hdr_off_no_ops", not evs(runs[0], 'OP_df04') and not runs[0].execs, "strength 0 builds nothing")
    snaps = {s: [b"".join(x['snap'][c] for c in x['ctl']) for x in runs[s].execs] for s in (1, 2, 3)}
    n = len(snaps[1]); diff = [i for i in range(n) if not (snaps[1][i] == snaps[2][i] == snaps[3][i])]
    check("hdr_67_ops_only_last_differs", n == 67 and diff == [n - 1] and len(snaps[2]) == len(snaps[3]) == n,
          "%d hardware ops, differing op indices %s" % (n, diff))
    s_w = {}
    for s in (1, 2, 3):
        p1 = evs(runs[s], 'Blend.p1')[-1]; p0 = evs(runs[s], 'Blend.p0')[-1]
        s_w[s] = [S32(x) for x in p1[1:]]; out.setdefault("final_blend_p0", [S32(x) for x in p0[1:]])
    check("hdr_final_weight_4_8_16", [s_w[s][0] for s in (1, 2, 3)] == [4, 8, 16] and all(v[1:] == [0, 0, 0] for v in s_w.values()),
          "Y_out = clip(Y + s*R0/256), s = %s" % [s_w[s][0] for s in (1, 2, 3)])
    out["final_blend_p1_by_strength"] = s_w
    # band op parameters per level (strength-independent) and the LUT each level gets
    e = runs[3]; luts = {}
    stack_luts = []
    def grab(e_, a): stack_luts.append((a[8], e_.r(a[8], 512)))
    e2 = run_effects([0, 0, 0, 3], peek={'OP_eef4': grab})
    fw = {k: rd(v, 512) for k, v in HDR_LUT.items()}
    lv = []
    for i, a in enumerate(evs(e2, 'OP_eef4')):
        name = [k for k, v in fw.items() if v == stack_luts[i][1]]
        lv.append({"level": i, "w": a[4], "h": a[5], "g_q12": S32(a[6]), "n_q12": S32(a[7]), "lut": name[0] if name else None})
    check("hdr_band_luts_are_fw_tables", all(x["lut"] for x in lv), "stack copies equal 0x538f209c/229c/249c")
    want = [(809, -4915, "T0"), (4915, -4915, "T0")] + [(4915, -4915, "T1")] * 3 + [(4096, -4096, "T1")] * 2 + [(4096, -4096, "T2")] * 4
    check("hdr_level_gains", [(x["g_q12"], x["n_q12"], x["lut"]) for x in lv] == want, "11 levels, (g, n, LUT) as documented")
    dims = [(a[3], a[4]) for a in evs(e2, 'OP_ebbc')]
    pyr = [(3000, 2000)]
    while pyr[-1] != (2, 2) and len(pyr) < 12: pyr.append(tuple(((d + 3) >> 1) & ~1 for d in pyr[-1]))
    check("hdr_pyramid_dims", dims == pyr[:len(dims)] and evs(e2, 'OP_df04')[0][3:5] == [3000, 2000],
          "G0 = half size, then ((d+3)>>1)&~1: %s" % dims)
    spf = sorted({(n_, tuple(S32(x) for x in a[1:])) for n_, a in e2.ev if n_.startswith('Spf.k')})
    out.update({
        "dispatch": "strength C+0x796 -> cfg+6 (0x53503188) -> 0x53680088(ctx,dst,src,mode,work,&size); mode 0 no-op, "
                    "1/2/3 -> blend weight 4/8/16 used only by the final op 0x5367fba4 (Read+Emulated)",
        "levels": lv, "pyramid_dims": dims,
        "spf_kernels": [{"setter": n_, "taps": list(t)} for n_, t in spf],
        "luts": {k: vec(v, 256, 'h') for k, v in HDR_LUT.items()},
        "band_op_csc": [csc_matrix(a) for a in evs(e2, 'Csc.set')[:4]],
        "band_op_blend": [[S32(x) for x in a[1:]] for n_, a in e2.ev[:400] if n_ in ('Blend.p0', 'Blend.p1')][:2],
        "f654_args": [[S32(x) for x in a[4:8]] for a in evs(e2, 'OP_f654')],
    })
    # GPC programs of the first two GPC-carrying ops (2x2 reduce, upsample split), firmware dumper
    progs, seen = [], set()
    for x in e2.execs:
        for c, pk in x['gpk'].items():
            if pk in seen: continue
            seen.add(pk); progs.append(e2.gpc_program(c, pk))
    out["gpc_programs"] = progs
    check("hdr_gpc_dump", len(progs) >= 2 and all(len(p) > 5 for p in progs), "%d distinct GPC packets" % len(progs))
    # LUT shape facts (Read): T0/T1 boost small |d| and compress large; T2 compresses everywhere
    T0, T1, T2 = (np.array(vec(v, 256, 'h')) for v in HDR_LUT.values())
    i = np.arange(256)
    check("hdr_lut_shape", T0[0] == 0 and T1[0] == 0 and (T0[1:36] > 8 * i[1:36]).all() and T0[36] == 288 and (T0[37:] < 8 * i[37:]).all()
          and (T0[3:] == T1[3:]).all() and (T2[1:] < 8 * i[1:]).all(),
          "index i = |d|/8: T0/T1 above identity (8i) below i = 36, equal at 36 (288), below after; T1 = T0 except i < 3; T2 below identity")
    out["reference_model"] = hdr_reference_selftest()
    return out

def _blur3(x, k):
    p = np.pad(x, 1, mode='edge'); k = np.asarray(k, float); k = k / k.sum()
    return sum(k[a, b] * p[a:a + x.shape[0], b:b + x.shape[1]] for a in range(3) for b in range(3))
def _down(x):                                   # Affine x2 with +0.5 px offset == 2x2 mean (Inferred)
    h, w = x.shape; x = np.pad(x, ((0, h & 1), (0, w & 1)), mode='edge')
    return 0.25 * (x[0::2, 0::2] + x[1::2, 0::2] + x[0::2, 1::2] + x[1::2, 1::2])
def _up(x, shape):                              # Affine x0.5 with -0.25 px offset == bilinear (Inferred)
    h, w = shape; yy = (np.arange(h) + 0.5) / 2 - 0.5; xx = (np.arange(w) + 0.5) / 2 - 0.5
    y0 = np.clip(np.floor(yy).astype(int), 0, x.shape[0] - 1); x0 = np.clip(np.floor(xx).astype(int), 0, x.shape[1] - 1)
    y1 = np.clip(y0 + 1, 0, x.shape[0] - 1); x1 = np.clip(x0 + 1, 0, x.shape[1] - 1)
    fy = np.clip(yy - y0, 0, 1)[:, None]; fx = np.clip(xx - x0, 0, 1)[None, :]
    return (x[y0][:, x0] * (1 - fy) * (1 - fx) + x[y1][:, x0] * fy * (1 - fx) + x[y0][:, x1] * (1 - fy) * fx + x[y1][:, x1] * fy * fx)
SPF_S = [[4, 28, 4], [28, 128, 28], [4, 28, 4]]   # ebbc kernel (Emulated: setter args)
SPF_A = [[3, 4, 3], [4, 8, 4], [3, 4, 3]]         # 0x1b20 bank D0/4 (Emulated), used as the A blur (Inferred)
def hdr_reference(Y8, strength, levels):
    """Inferred reimplementation (float). levels = [(g, n, lut_array)]; returns 8-bit Y."""
    G = [_down(Y8.astype(float) * 8)]
    for _ in range(len(levels)): G.append(_down(G[-1]))
    B = []
    for L, (g, n, T) in enumerate(levels):
        S = _blur3(G[L], SPF_S); A = _blur3(_up(G[L + 1], G[L].shape), SPF_A); d = S - A
        t = np.interp(np.abs(d) / 8, np.arange(256), np.asarray(T, float))
        B.append((g * G[L] + n * S) / 4096 + np.sign(d) * t)
    R = G[-1]
    for L in range(len(levels) - 1, -1, -1): R = _blur3(_up(R, G[L].shape), SPF_A) + B[L]
    s = {1: 4, 2: 8, 3: 16}[strength]
    return np.clip(Y8 + s * _up(R, Y8.shape) / 256, 0, 255)
def hdr_reference_selftest():
    rng = np.random.default_rng(1); Y = rng.uniform(0, 255, (64, 96))
    ident = 8 * np.arange(256)
    G0 = _down(Y * 8); lev = [(4096, -4096, ident)] * 5
    # with g+n = 0, T = 8*identity (|d|/8 index) the bands telescope: R0 == G0 exactly
    G = [G0]
    for _ in range(5): G.append(_down(G[-1]))
    R = G[-1]
    for L in range(4, -1, -1):
        S = _blur3(G[L], SPF_S); A = _blur3(_up(G[L + 1], G[L].shape), SPF_A); d = S - A
        Bl = G[L] - S + np.sign(d) * np.interp(np.abs(d) / 8, np.arange(256), ident)
        R = _blur3(_up(R, G[L].shape), SPF_A) + Bl
    err = float(np.abs(R - G0).max())
    check("hdr_reference_perfect_reconstruction", err < 1e-6, "max |R0 - G0| = %.2e" % err)
    hdr_reference(Y, 2, lev)
    return {"perfect_reconstruction_max_err": err,
            "model": "Inferred: G0 = down2(8Y); S = blur3(G_L,[4,28,4;28,128,28;4,28,4]); A = blur3(up2(G_L+1),[3,4,3;4,8,4;3,4,3]); "
                     "B_L = (g*G_L + n*S)/4096 + sgn(S-A)*T(|S-A|/8); R_L = blur3(up2(R_L+1)) + B_L; Y' = clip(Y + s*up2(R0)/256)"}

# ================================================================ 2. Creative Shading (cfg+0 = step, cfg+8 = f)
def shade_bin(W, H, f):
    """0x5367b7ec-0x5367c150 (Read): r2 = ((H-1)f)^2 + ((W-1)f)^2 (float -> u32), normaliser N and GPC shift by bit length."""
    r2 = int(np.float32(np.float32((H - 1) * np.float32(f)) ** 2 + np.float32((W - 1) * np.float32(f)) ** 2))
    b = r2.bit_length()
    if b > 23: return r2, 0xFF000000 // (r2 >> 2), 0xEC0
    if b > 21: return r2, 0xFF000000 // r2, 0xCC0
    if b > 17: return r2, 0x0FF00000 // r2, 0x8C0
    return r2, 0x00FF0000 // r2, 0x4C0
def shading():
    out = {"by_step": {}, "by_size": []}
    for st in (-4, -3, -2, -1, 1, 2, 3, 4):
        e = run_effects([st & 0xFFFF, 0, 0, 0])
        mode, M = csc_matrix(evs(e, 'Csc.set')[0]); k = M[0][3]
        out["by_step"][st] = {"k_q12": k, "csc_mode": mode, "csc": M, "store_c5f0": [S32(x) for x in evs(e, 'Store.c5f0')[0][1:]]}
    ks = {s: v["k_q12"] for s, v in out["by_step"].items()}
    want = {s: int(round(4096 * 2 ** (s / 2 if s < 0 else s / 3))) for s in ks}
    check("shading_k_formula", all(abs(ks[s] - want[s]) <= 1 for s in ks) and all(v["store_c5f0"][-1] == v["k_q12"] for v in out["by_step"].values()),
          "k = 4096*2^(step/2) (step<0), 4096*2^(step/3) (step>0): %s" % ks)
    e0 = run_effects([0, 0, 0, 0])
    check("shading_step0_skipped", not evs(e0, 'Csc.set'), "step 0 builds nothing")
    ok = True
    for W, H, f in ((6000, 4000, 1.0), (4000, 4000, 1.0), (3000, 2000, 1.0), (6000, 3376, 1.0), (640, 480, 1.0),
                    (4000, 6000, 1.0), (6000, 4000, 0.5), (6000, 4000, 2.0), (6000, 4000, 0.9245)):
        e = run_effects([4, 0, 0, 0], W, H, f)
        _, M = csc_matrix(evs(e, 'Csc.set')[0]); N = M[3][0]
        sh = S32(evs(e, 'GpcP.6a7c')[0][4])
        r2, Nw, shw = shade_bin(W, H, f)
        aff = {n_: [S32(x) for x in evs(e, n_)[0][1:]] for n_ in ('AffP.a8c', 'AffP.b60', 'AffP.c10')}
        # alpha at the corner of the f=1 ellipse: ((r2 >> shift) * N) >> 12 should be ~255
        corner = (r2 >> (shw >> 8)) * N / 4096
        good = (N == Nw and sh == shw and aff['AffP.a8c'][2] == (0x4000 - W + 1) << 8 and aff['AffP.b60'][2] == (0x4000 - H + 1) << 8
                and aff['AffP.c10'][2] == (0x3F80 - H + 1) << 8 and abs(corner - 255) < 3)
        ok &= good
        out["by_size"].append({"W": W, "H": H, "f": f, "r2": r2, "N": N, "gpc_shift_word": sh, "alpha_at_rmax": round(corner, 2), "affine": aff})
    check("shading_radius_normaliser", ok, "N = C/r2 by bit length, GPC shift word 0xec0/0xcc0/0x8c0/0x4c0, ramp offsets (0x4000-W+1)<<8; alpha(rmax) = 255")
    e = run_effects([4, 0, 0, 0])
    gpc = next((c for c in range(0x60000000, e.heap, 0x100) if e.kind(c) == 'Gpc'), None)   # run via 0x5376cd10: no Execute snapshot
    prog = e.gpc_program(gpc, e.r(e.r32(gpc + 0xD8), e.r32(gpc + 0xDC))) if gpc else []
    check("shading_gpc_radius_program", any("MUL(Reg1" in l and "MUL(Reg2" in l and ">>14" in l for l in prog),
          "firmware dumper prints r^2 = MUL(x,x)+MUL(y,y) >> shift")
    out["gpc_program_step4"] = prog
    out["ramp"] = "128x2 u16 image from 0x5367b540: row0 = |u-64|*256, row1 = |u-64| (Read); Affine maps x -> u = 64 + (2x-(W-1))/256 (Read)"
    out["law"] = ("Inferred: rho2 = ((2x-W+1)^2 + (2y-H+1)^2) / (((W-1)f)^2 + ((H-1)f)^2); alpha = min(255, 255*rho2) (Csc row 3, clip 255); "
                  "Csc row 0 = min(255, k*Y/4096); Blend (mode 0) mixes Y and kY by alpha: Y' = Y + (alpha/255)*(min(255,kY) - Y); chroma rows identity")
    return out

# ================================================================ 3. Clarity (cfg+2 = -4..+4)
CLARITY_TAB = 0x538F1FD4      # s16, row (step+4) * 11 (Read)
def clarity():
    out = {"by_step": {}}
    ok = True
    for st in range(-4, 5):
        if st == 0: continue
        e = run_effects([0, st & 0xFFFF, 0, 0])
        g = [csc_matrix(a)[1][0][0] for a in evs(e, 'Csc.set') if a[1] == 0x32]
        row = vec(CLARITY_TAB + 22 * (st + 4), 11, 'h')
        ok &= g == row[:len(g)]
        out["by_step"][st] = {"gain_q10": g, "table_row": row}
    check("clarity_gains_from_table", ok, "Csc 0x32 gain on Y per band == 0x538f1fd4 row (step+4)*11, first %d levels" % len(g))
    e = run_effects([0, 4, 0, 0])
    p0 = [[S32(x) for x in a[1:]] for a in evs(e, 'Blend.p0')]; p1 = [[S32(x) for x in a[1:]] for a in evs(e, 'Blend.p1')]
    aff = [[S32(x) for x in a[3:9]] + [a[9], a[10]] for a in evs(e, 'AffP.set')]
    nb = len(g)
    check("clarity_structure", p0[:nb] == [[-256] * 4] * nb and p1[:nb] == [[256] * 4] * nb and p0[-1] == [0] * 4 and p1[-1] == [16] * 4
          and all(x == [256] * 4 for x in p0[nb:-1]),
          "bands D = G - up(G+1) (Blend -256/+256), collapse R = up(R+1) + gain*D (256/256), out = R/16 (0/16)")
    dims = [(a[9], a[10]) for a in evs(e, 'AffP.set') if a[5] == 0x20000]
    out.update({"blend_p0": p0, "blend_p1": p1, "affine_set": aff, "pyramid_dims_after_reduce": dims,
                "first_op_csc": csc_matrix(evs(e, 'Csc.set')[0]),
                "law": "Inferred: G0 = 16*Y (all channels); G_L+1 = down2(G_L) (Affine x2, +0.5 px = 2x2 mean); D_L = G_L - up2(G_L+1) "
                       "(Affine x0.5, bilinear); R_top = G_top; R_L = up2(R_L+1) + (gain_L/1024)*D_L on Y only (Csc 0x32, Q10, chroma 1024); "
                       "out = clip(R0/16, 0, 255); Store clip +-8191 on every level"})
    return out

# ================================================================ 4. Grain (cfg+4 = 1..3)
GRAIN_UP, GRAIN_DN, GRAIN_S = 0x538F19D4, 0x538F1BD4, 0x538F1DD4
def noise_py(seed, n):
    """0x5368a92c (Read, Emulated bit-exact): 4 words from rand() (64-bit LCG 0x5851f42d4c957f2d, +1, out = hi & 0x7fffffff;
    word = (r1 & 0xffff) | r2 << 16) seed four xorshift128 lanes (lane j = state rotated by j); bytes = lane w words."""
    M, st = 6364136223846793005, seed & 0xFFFFFFFF
    def rnd():
        nonlocal st; st = (st * M + 1) & (2 ** 64 - 1); return (st >> 32) & 0x7FFFFFFF
    s = []
    for _ in range(4):
        a = rnd(); b = rnd(); s.append(((a & 0xFFFF) | (b << 16)) & 0xFFFFFFFF)
    x, y, z, w = s; lanes = [[x, y, z, w], [y, z, w, x], [z, w, x, y], [w, x, y, z]]; out = []
    for _ in range(n // 16):
        for L in lanes: out.append(L[3])
        for L in lanes:
            t = (L[0] ^ (L[0] << 11)) & 0xFFFFFFFF; nw = (L[3] ^ (L[3] >> 19) ^ t ^ (t >> 8)) & 0xFFFFFFFF
            L[0], L[1], L[2], L[3] = L[1], L[2], L[3], nw
    return np.array(out, dtype='<u4').tobytes()
def noise_fw(seed, n):
    e = E(); e.u.mem_map(0x68000000, 0x100000)
    def clk(e_):
        p = e_.u.reg_read(UC_ARM_REG_R0); e_.w32(p, seed); e_.w32(p + 4, 0)
    e.hooks[CLOCK] = clk
    e.call(0x5368A92C, 0x68000000, n); return e.r(0x68000000, n)
def grain_lut(t, sc): return [i + t[0] + (((t[i] - i - t[0]) * sc) >> 8) for i in range(256)]
def grain():
    out = {"by_level": {}}
    ok = True
    for seed in (0, 1, 0x12345678, 0xDEADBEEF):
        ok &= noise_fw(seed, 1 << 15) == noise_py(seed, 1 << 15)
    nb = np.frombuffer(noise_py(7, 1 << 20), np.uint8)
    h = np.bincount(nb, minlength=256)
    check("grain_noise_generator", ok, "xorshift128 x4 lanes seeded by rand() after srand(clock low word); bit-exact for 4 seeds")
    out["noise"] = {"generator": noise_py.__doc__.strip(), "seed": "0x536afbe4 -> RTC 0x53050c30, low 32 bits -> srand (Read): differs per shot",
                    "unused_constants_0x538f26f4": vec(0x538F26F4, 4, 'I'),
                    "uniform_hist_1M_min_max": [int(h.min()), int(h.max())], "mean": float(nb.mean()), "std": float(nb.std())}
    up, dn, sc_ = vec(GRAIN_UP, 256, 'h'), vec(GRAIN_DN, 256, 'h'), vec(GRAIN_S, 256, 'h')
    for lv in (1, 2, 3):
        got = {}
        def at_run(e_, a, got=got):
            dsc = a[0]; got['t'] = [vec_e(e_, e_.r32(dsc + o), 256) for o in (0x5C, 0x60, 0x64, 0x68, 0x6C, 0x70)]
        e = run_effects([0, 0, lv, 0], 6000, 4000, peek={'RUN': at_run})
        sc = {1: 256, 2: 128, 3: 64}[lv]
        t = got['t']
        good = t[0] == grain_lut(up, sc) and t[4] == grain_lut(dn, sc) and t[1] == sc_ and t[0] == t[2] and t[1] == t[3] and t[4] == t[5]
        ok &= good
        p3 = evs(e, 'Img.p3')[0]
        out["by_level"][lv] = {"scale": sc, "lut_hi": t[0], "lut_lo": t[4], "lut_s": t[1], "noise_plane_pitch": p3[2]}
    check("grain_luts_per_level", ok, "descriptor tables = (hi, S, hi, S, lo, lo); hi/lo = i + t0 + ((t-i-t0)*scale>>8), scale 256/128/64")
    e = run_effects([0, 0, 1, 0], 4001, 3000)
    p3 = evs(e, 'Img.p3')[0]
    check("grain_full_frame_noise", p3[2] == (4001 + 15) & ~15 and not evs(e, 'Spf.ctor'),
          "noise plane = one byte per pixel, pitch (W+15)&~15, no spatial filter in the graph")
    out["graph"] = ("Loader(type 2) reads the image (Y/C) -> Lut 0x53679180(0xa0d0) -> Blend(mode 0) port0 -> Store clip 0..255; "
                    "Loader(type 3) reads the noise plane -> Lut second input (+0x28 -> +0x34) -> Blend port1 (Read: wiring calls)")
    out["curves"] = {"up_0x538f19d4": up, "down_0x538f1bd4": dn, "s_0x538f1dd4": sc_}
    out["law"] = ("Inferred: per pixel n = uniform byte; hi = LUThi[Y], lo = LUTlo[Y]; Y' = lo + (hi - lo)*n/255 "
                  "(amplitude A(Y) = up[Y]-Y, peak +-33 at Y~160, scaled by scale/256); the S table (slope 1/4 at 128) is applied to the "
                  "second LUT channel pair, plausibly chroma (desaturation). Blend mode 0 and the Lut channel routing are hardware (not decoded).")
    return out
def vec_e(e, a, n): return list(struct.unpack('<%dh' % n, e.r(a, 2 * n)))

def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default=os.path.join(REPO, "work", "imaging"))
    a = ap.parse_args(); t0 = time.time()
    J = {"firmware": "GR IIIx 1.60 (fwdc243b-v160.decoded.bin)", "labels": "Read / Emulated / Inferred (see docs/image-tuning/digitalfilter.md)",
         "hdr_tone": hdr(), "creative_shading": shading(), "clarity": clarity(), "grain": grain(), "checks": CHECKS}
    os.makedirs(a.out, exist_ok=True)
    p = os.path.join(a.out, "fw-digitalfilter.json")
    with open(p, "w") as fh: json.dump(J, fh, indent=1, default=str)
    ok = all(c["ok"] for c in CHECKS.values())
    print("wrote", p, "| %d/%d checks pass | %.0fs" % (sum(c["ok"] for c in CHECKS.values()), len(CHECKS), time.time() - t0))
    sys.exit(0 if ok else 1)
if __name__ == "__main__":
    main()

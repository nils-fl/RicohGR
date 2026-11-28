#!/usr/bin/env python3
"""Follow-up to fw_tone.py: maker-note tone tables, comparison with GRLab fits, Shadow +/-4 check.

Read-only. Needs exiftool (for the maker-note blobs), numpy, Pillow. Adds keys to work/imaging/fw-tone.json.

- BasicGammaTableNatural / Reversal: 4096 x u8 curves at 0x53ddaf94 / 0x53dd03f0, turned into
  256 (index, count) pairs by 0x536ee890, XOR-scrambled by ToneTableSecureKeeper 0x536ee9dc and
  stored in maker-note tag 0x0404 (0x536db2f0 copies them to capture info +0x34a14 / +0x34e24).
  ShadowAdjustmentTone (4096 x u8) goes to tag 0x0406 (0x536ee968).
- Scramble: word_k ^= key ^ s_k, s_0 = 0xffffffff, s_k+1 = s_k - step; key and step are in the
  16-byte header (+0xc, +8), so the tables can be read back from any JPEG.
"""
import json, os, struct, subprocess, sys
import numpy as np
from PIL import Image
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fw_tone import base_curve, compose, data, _fo

HERE = os.path.dirname(os.path.abspath(__file__))
from emu import REPO
OUTJ = os.path.join(REPO, "work", "imaging", "fw-tone.json")
GRLAB = os.environ.get("GRLAB", os.path.join(os.path.dirname(REPO), "GRLab"))
SESS = os.path.join(GRLAB, "work/grcal-session")

def tag(jpg, t):
    return subprocess.run(["exiftool", "-u", "-b", f"-Pentax:Pentax_{t}", jpg], capture_output=True).stdout

def unscramble(blk, nwords):
    step, key = struct.unpack_from("<II", blk, 8)
    w = struct.unpack_from("<%dI" % nwords, blk, 16); s = 0xffffffff; out = []
    for x in w: out.append(x ^ key ^ s); s = (s - step) & 0xffffffff
    return struct.pack("<%dI" % nwords, *out), hex(key)

def counts_to_curve(pairs):     # (index, count) pairs -> 4096-entry u8 curve
    idx, cnt = pairs[0::2], pairs[1::2]
    return np.repeat(np.array(idx), np.array(cnt))

def u8tab(a): return np.frombuffer(data[_fo(a):_fo(a) + 4096], np.uint8)

def maker_note_tables(jpg):
    b = tag(jpg, "0x0404")
    nat, k1 = unscramble(b[6:6 + 16 + 1024], 256)
    rev, _ = unscramble(b[6 + 16 + 1024:], 256)
    nat = counts_to_curve(struct.unpack("<512H", nat)); rev = counts_to_curve(struct.unpack("<512H", rev))
    b6 = tag(jpg, "0x0406")
    sh, _ = unscramble(b6[4:], 0x400)
    return nat, rev, np.frombuffer(sh, np.uint8), k1

def lum(p):
    a = np.asarray(Image.open(p).convert("RGB").reduce(4), dtype=np.float32)
    return 0.299 * a[..., 0] + 0.587 * a[..., 1] + 0.114 * a[..., 2]

def enc(l): l = np.clip(l, 0, 1); return np.where(l <= 0.0031308, 12.92 * l, 1.055 * l ** (1 / 2.4) - 0.055)

def main():
    J = json.load(open(OUTJ))
    # 1. maker-note tables in two real JPEGs (Standard shadow -4/+4) vs firmware data
    res = {}
    for f in ("daylight-params/R0006950.JPG", "daylight-params/R0006951.JPG", "indoor-main/R0006705.JPG"):
        nat, rev, sh, key = maker_note_tables(os.path.join(SESS, f))
        res[f] = {"key": key, "natural_equals_0x53ddaf94": bool((nat == u8tab(0x53ddaf94)).all()),
                  "reversal_equals_0x53dd03f0": bool((rev == u8tab(0x53dd03f0)).all()),
                  "shadow_adjust_identity": bool((sh == np.arange(4096) // 16).all()),
                  "shadow_adjust_sample": sh[::256].tolist()}
    print(json.dumps(res, indent=1))
    J["basic_gamma_tables"] = {
        "where": "data 0x53ddaf94 (Natural) / 0x53dd03f0 (Reversal), 4096 x u8, input 12-bit; built per capture by "
                 "0x536db2f0, scrambled by ToneTableSecureKeeper 0x536ee9dc, stored in maker note 0x0404; "
                 "not used by the image pipeline (only readers: 0x536db36c/374/4f0/510)",
        "natural": u8tab(0x53ddaf94)[::16].tolist(), "reversal": u8tab(0x53dd03f0)[::16].tolist(),
        "sampling": "every 16th of 4096 entries", "jpeg_check": res}
    # 2. GRLab fits
    F = json.load(open(os.path.join(GRLAB, "tools/grcal/fitted.json")))
    X = np.array(F["tone"]["log2"]); rng = (X >= -9.4) & (X <= -0.4)
    at = lambda c, s: np.interp(np.clip(2 ** (X + s) * 4096, 0, 4095) / 16, np.arange(256), np.array(c) / 16384.)
    std = enc(np.array(F["tone"]["y"])); base = base_curve()
    s0 = min(np.arange(-2, 2.01, 0.02), key=lambda s: np.mean((at(base, s) - std)[rng] ** 2))
    cmpd = {"input_shift_ev": round(float(s0), 2),
            "standard_rms_8bit": round(float(np.sqrt(np.mean((at(base, s0) - std)[rng] ** 2)) * 255), 2), "looks": {}}
    hc = compose(base, J["hi_contrast_bw_df_curve"]["curve"])
    for k, v in F["controls"].items():
        y = enc(np.array(v["tone"]["y"])); d = (y - std)[rng] * 255
        e = {"fit_minus_standard_fit_mean_8bit": round(float(d.mean()), 2), "max_abs_8bit": round(float(abs(d).max()), 1)}
        if k == "hi_contrast_bw":
            e["fw_DF_of_base_rms_8bit"] = round(float(np.sqrt(np.mean((at(hc, s0) - y)[rng] ** 2)) * 255), 2)
        cmpd["looks"][k] = e
    J["grlab_comparison"] = cmpd
    print(json.dumps(cmpd, indent=1))
    # 3. Shadow +/-4 on Standard (session.json labels)
    sh = {}
    for sess, m, p in (("daylight-params", 6950, 6951), ("indoor-main", 6704, 6705), ("monitor-main", 6452, 6453),
                       ("outside-params", 7180, 7181)):
        a, b = lum(f"{SESS}/{sess}/R000{m}.JPG"), lum(f"{SESS}/{sess}/R000{p}.JPG")
        ref = (a + b) / 2; lo = ref <= np.percentile(ref, 10)
        sh[sess] = {"minus": round(float(a[lo].mean()), 1), "plus": round(float(b[lo].mean()), 1)}
    J["shadow_step_check_dark_decile_8bit_luma"] = sh
    print(sh)
    json.dump(J, open(OUTJ, "w"), separators=(",", ":"))
    print("updated", OUTJ)

if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""The snap meter as a public SD card (docs/snap-meter.html, "Public card"): two zips, one per variant, each
with the one-time "scripts on" files, the card's SCRIPT folder, the "scripts off" files and a README.

    python3 tools/focus/snap_meter_release.py [--out work/snap-meter-release] [--version 1.0] [--site]

--site also copies the zips next to the download page site/public/snap-meter/index.html and writes their names
and SHA-256 into it (deploying stays a separate step).

  auto  the relay meter (camera runs 17-19): half-press, and the camera goes to Snap at the subject's distance
        by itself, with the exact distance on the snap label.
  fn    the firmware hook (meter_fw.py, block in the stock image's zero page): half-press, then Fn; Snap keeps
        the distance AF found.

Both sit on U2 and leave the other modes alone. Against the developer card (focus_watch.py card) they have no
macro stack, no copyright tag, no tracer, no free-space scan and no Wi-Fi endpoint: the camera's settings are
never changed beyond focus mode and snap distance, and those go back as Fn always does. The watcher checks the
build identity first and does nothing on anything but a GR IIIx 1.60 (five blinks). Nothing is flashed.
The zips are deterministic (fixed dates, sorted names); their SHA-256 goes into SHA256SUMS.txt.
"""
import argparse
import hashlib
import io
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / a) for a in ("firmware", "af", "effects", "recipes", "focus")]
import af_debug_card as card  # noqa: E402
import focus_bracket as fb  # noqa: E402
import focus_probe3 as p3  # noqa: E402
import focus_watch as fw  # noqa: E402
import meter_fw as mfw  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
SITE = ROOT / "site" / "public" / "snap-meter"
METER = "U2"
VARIANTS = {"auto": False, "fn": True}          # variant -> meter_fw
DATE = (2026, 12, 1, 0, 0, 0)
ON_DIR, CARD_DIR, OFF_DIR = "1-turn-scripts-on", "2-snap-meter", "remove"
# What the camera runs have shown, per variant: update after each run before building a release.
TESTED = {
    "auto": "GR IIIx 1.60 with GR Mod's dim-light AF build, camera runs 17-19 (2026-11-27). "
            "Not yet run on stock 1.60.",
    "fn": "Not yet run in this form. The hook worked from GR Mod's padding in camera runs 25-26 (2026-11-27); "
          "this card puts it in the stock image's zero page and shows the distance on the label.",
}


def card_files(variant):
    """The card root of one variant: SCRIPT/STARTUP.TTL and SCRIPT/RECIPE/…."""
    return fw.card_files(macro="none", meter=METER, meter_fw=VARIANTS[variant], tag=False, trace=False, scan=False,
                         endpoint=False)


USE = {
    "auto": """USING IT
  1. Turn the mode dial to U2.
  2. Half-press on your subject, let it focus, release.
     About 1 to 1.5 s later the camera is in Snap at that distance, and the
     Snap label shows it (48cm, 1.6m, 12m). A subject beyond the hyperfocal
     distance for your aperture gives the hyperfocal distance.
  3. Shoot in Snap.
  4. To measure again: press Fn (back to AF) and half-press on the new
     subject. A newer half-press wins over one still being sent.
  In Snap a new aperture recomputes the distance when the subject is beyond
  the hyperfocal distance. In the first seconds after power-on Snap waits for
  the card; a half-press made before that still counts.
""",
    "fn": """USING IT
  1. Turn the mode dial to U2.
  2. Half-press on your subject and let it focus.
  3. Press Fn. The camera goes to Snap and keeps the distance AF found
     (at least 0.2 m, at most the hyperfocal distance for your aperture).
     The Snap label shows that distance.
  4. Shoot in Snap. Press Fn again to go back to AF.
  On U2 every Snap (Fn or the menu) takes the lens distance. Leaving U2 puts
  the camera's own Snap back.
""",
}

SETUP_EXTRA = {
    "auto": "",
    "fn": "     - Snap Focus Distance: 0.3, 1.5, 2.5 or 3.5 m (only these labels\n"
          "       have room for the measured distance; the focus works with any).\n",
}


CHANGES = {
    "auto": """  Only on U2. It switches the focus mode to Snap and sets the snap
  distance the way the Fn button does; those are the camera's own settings,
  so after a power-off in U2 the camera may still be in Snap at the stock
  distance (press Fn, or turn the dial away and back). In memory only, gone
  at power-off: the exact distance in the snap focus code and the Snap
  label's text.
""",
    "fn": """  Only on U2, and no settings: you press Fn yourself. In memory only, gone
  at power-off: a small hook in the snap focus code (one instruction, and
  the hook's code in an unused memory area) and the Snap label's text.
  Leaving U2 switches the hook off.
""",
}


def readme(variant, version):
    title = f"GR IIIx snap meter on U2, {variant} variant, version {version}"
    return f"""{title}
{"=" * len(title)}

Turns U2 on the mode dial into a snap meter: focus on a subject, and Snap
uses exactly that distance. It runs from the SD card. Nothing is flashed,
and a power-off undoes everything it does in the camera's memory.

Tested: {TESTED[variant]}

NEEDS
  - Ricoh GR IIIx with firmware 1.60 (Setup menu). Stock or GR Mod.
    On anything else it does nothing (see "Lamp").
  - A card of its own, formatted in the camera, with no FWDC*.BIN on it.
  - A full battery.

SETUP (once)
  1. Turn SD scripts on. Copy the two files in {ON_DIR}/ to the card
     root. Hold MENU and switch on. The camera shows "Mode Set Command",
     then "Complete", and switches itself off. Delete the two files.
     If it offers a firmware update or starts normally instead, stop:
     this is not a GR IIIx. (Another firmware version shows up later, as
     five blinks: see "Lamp".)
  2. Copy the SCRIPT folder in {CARD_DIR}/ to the card root.
     On a Mac, run  dot_clean -m /Volumes/<card>  before ejecting.
  3. Set up U2 on the camera:
     - Focus: AF-S (Select or Pinpoint).
     - Fn button: AF/Snap toggle. Set it while on U2.
{SETUP_EXTRA[variant]}     Then save the settings to U2 again (each U mode keeps its own buttons).

LAMP
  At every power-on the AF lamp blinks twice: the card is running.
  Five more blinks: not a GR IIIx on 1.60. The meter stops and changes no
  settings.

{USE[variant]}
REMOVING IT
  - Take the card out, or delete the SCRIPT folder: the camera is as before
    at the next power-on.
  - To turn SD scripts off as well: copy the two files in {OFF_DIR}/ to the
    card root, hold MENU and switch on, wait until the camera switches off,
    delete the two files.

WHAT IT CHANGES
{CHANGES[variant]}  The SD-script setting (step 1) stays until you turn it off.
  There is no Wi-Fi access and nothing is sent anywhere.

IF SOMETHING GOES WRONG
  Camera hangs: switch off; if it does not respond, take the battery out.
  Start without the card. The card's log, SCRIPT/RECIPE/RECIPE.LOG, says
  what the meter did; include it in a bug report.

This is unofficial and not made or supported by Ricoh. Use at your own risk.
"""


def zip_bytes(entries):
    """entries {name: bytes} -> a zip with fixed dates and sorted names."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name in sorted(entries):
            info = zipfile.ZipInfo(name, DATE)
            info.external_attr = 0o644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, entries[name])
    return buf.getvalue()


def zip_entries(variant, version):
    top = f"snap-meter-{variant}-{version}"
    out = {f"{top}/README.txt": readme(variant, version).replace("\n", "\r\n").encode("ascii")}
    for name, data in ((card.MODESET_FILE, card.SCRIPTS_ON), ("DEVELOP.MOD", card.DEVELOP_MOD)):
        out[f"{top}/{ON_DIR}/{name}"] = data
    for name, data in ((card.MODESET_FILE, card.SCRIPTS_OFF), ("DEVELOP.MOD", card.DEVELOP_MOD)):
        out[f"{top}/{OFF_DIR}/{name}"] = data
    for rel, data in card_files(variant).items():
        out[f"{top}/{CARD_DIR}/{rel}"] = data
    return out


def sh_check(files):
    """sh -n over every shell script of a card."""
    bad = []
    for rel, data in files.items():
        if rel.endswith(".SH"):
            with tempfile.NamedTemporaryFile("wb", suffix=".sh") as f:
                f.write(data)
                f.flush()
                r = subprocess.run(["sh", "-n", f.name], capture_output=True, text=True)
                if r.returncode:
                    bad.append(f"{rel}: {r.stderr.strip()}")
    return bad


def site_page(html, variant, name, sha):
    """The download page with this variant's zip name and hash."""
    import re
    html, n = re.subn(rf"snap-meter-{variant}-[0-9][0-9.]*\.zip", name, html)
    html, m = re.subn(rf'(<code id="sha-{variant}">)[0-9a-f]*(</code>)', rf"\g<1>{sha}\g<2>", html)
    if not n or m != 1:
        raise ValueError(f"the page has no download or hash for {variant}")
    return html


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=ROOT / "work" / "snap-meter-release")
    ap.add_argument("--version", default="1.0")
    ap.add_argument("--site", action="store_true", help="copy the zips to the download page and update its hashes")
    a = ap.parse_args()
    bad = fb.check() + p3.check() + mfw.check()
    if bad:
        sys.exit("the patch sites do not match this image:\n  " + "\n  ".join(bad))
    if a.out.exists():
        shutil.rmtree(a.out)
    a.out.mkdir(parents=True)
    sums, page = [], (SITE / "index.html").read_text() if a.site else None
    for variant in VARIANTS:
        bad = sh_check(card_files(variant))
        if bad:
            sys.exit("\n".join(bad))
        name = f"snap-meter-{variant}-{a.version}.zip"
        data = zip_bytes(zip_entries(variant, a.version))
        (a.out / name).write_bytes(data)
        sha = hashlib.sha256(data).hexdigest()
        sums.append(f"{sha}  {name}")
        print(f"{name}: {len(data)} bytes")
        if page is not None:
            page = site_page(page, variant, name, sha)
    (a.out / "SHA256SUMS.txt").write_text("\n".join(sums) + "\n")
    if page is not None:
        for old in SITE.glob("snap-meter-*.zip"):
            old.unlink()
        for variant in VARIANTS:
            name = f"snap-meter-{variant}-{a.version}.zip"
            shutil.copyfile(a.out / name, SITE / name)
        (SITE / "index.html").write_text(page)
        print(f"updated {SITE} (not deployed)")
    print("\n".join(sums))
    print(f"wrote {a.out}")


if __name__ == "__main__":
    main()

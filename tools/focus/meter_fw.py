#!/usr/bin/env python3
"""Snap meter, firmware design as a RAM prototype (docs/snap-meter.html §6): the hooks a flashed version
would have, loaded from the card into the RTOS's RAM on the camera's current firmware. Nothing is flashed.

    python3 tools/focus/focus_watch.py card --meter U2 --meter-fw     # the card, the meter through FWM.BIN

The block at CAVE (a zero page inside the stock image, see CAVE; the same in GR Mod's build) is
read-only to the RTOS: its page table (0x53004000) maps 0x53000000..0x541fffff with APX (camera runs 22-24
hung at the hooks' first store into the block). So the hooks never write it; FWM.BIN (Linux, /dev/mem)
is the only writer:
  - a control block (CB): the switch, the hyperfocal distance and the nearest snap distance;
  - one hook, called with bl from one patched word (SITES):
      distance 0x532af420  ApplySnapDistance, where every snap slot meets (mov r0,r5; r1 = mm): with the
                           switch on and a valid lens distance, r1 becomes min(lens, hyperfocal), at least
                           the nearest snap (not for Infinity, -1).
The user focuses (AF, half-press) and switches to Snap with Fn: the lens is still where AF left it, so
Snap keeps that distance; while in Snap it stands there, so a re-apply keeps it. On the meter mode every
Snap (Fn, or the menu) takes the lens distance. The hook runs in AppMain, as the function it sits in.
An automatic switch at the half-press release (a hook in ShootingModel's release handler 0x53239bc8
posting Fn's event 0x76) was tried in camera run 25 and dropped: that handler's lock byte +0x2c never
read 1 on a half-press (+0x2d, capture busy, did on each shot), and the user prefers Fn by hand.
The watcher turns the switch on while the dial is on the meter's U mode, gives the hyperfocal distance
for the aperture, and after each AF run writes the measured distance into the current snap slot's label
(snap_meter's label patch), so Fn's Snap shows it.

FWM.BIN (LOADER_S): "a HYPER" loads the block if the area reads zero (or holds this code already),
patches the sites from their stock words, sets the hyperfocal distance and the switch; "h HYPER" the
hyperfocal distance; "o" the switch off and the sites back to stock. The block stays, switched off, until
the power-off clears it: a core that still runs a stale bl from its I-cache then reaches the passthrough
(mov r0, r5), not zeroes. Exit
codes: 0 done, 1 open, 2 map, 3 not GR IIIx 1.60, 4 map a site, 5 a site holds neither word, 7 the area
holds other code, 8 the area is in use (not zero), 9 bad arguments, 10 no block loaded.
"""
import sys
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / a) for a in ("firmware", "af", "focus")]
import af_debug_card as card  # noqa: E402
import focus_bracket as fb  # noqa: E402
import focus_probe3 as p3  # noqa: E402

# The block lives in the zero page 0x53001000 of the stock image, so the meter runs on stock 1.60 and on GR
# Mod's build alike (Structural, 2026-12-01). The page sits between the boot code's last literal pool
# (0x53000d4c; zero from 0x53000d50) and the build header at 0x53002000 (RICOH, GR IIIx, the identity word
# 0x53002038). It is zero in the stock image and in GR Mod's dim-light AF build (the first 16 KB differ in one
# word, 0x53000460), and camera run 21 (SCAN.BIN on GR Mod's build) read it zero at runtime, with the pages
# around it as in the image. No movw/movt pair points into 0x53000c00..0x53002080; the only aligned words
# that do (0x53001174, at 0x53a59398 and 0x53a7a078) sit in one high-entropy blob, stored twice, that no ldr
# loads. The block goes in the middle of the page. It lies in the image's executable 1 MB section (the boot
# code at 0x53000c80 runs from it). FWM.BIN still loads only into zeroes (exit 8 otherwise). Until 2026-12-01
# the block was at 0x540ca000, GR Mod's padding past the stock image (end 0x540b55c0): GR Mod only.
CAVE = 0x53001800
MAGIC = 0x57464D53                                   # "SMFW"
CB = {"magic": 0x00, "on": 0x04, "hyper": 0x08, "near": 0x0C}
ENTRY = {"distance": 0x40}
DISTANCE_SITE = 0x532AF420
STOCK = {DISTANCE_SITE: 0xE1A00005}
LENS_ROOT, LENS_A, LENS_MM = p3.LENS_ROOT, p3.LENS_A, p3.LENS_MM
AF_CODES = [c for c in p3.FOCUS_NAMES if c not in (9, 10, 11)]
NEAR_MM = int(fb.NEAR_MIN_M * 1000)


def bl(site, target):
    off = target - (site + 8)
    if off % 4 or not -(1 << 25) <= off < (1 << 25):
        raise ValueError(f"bl {site:#x} -> {target:#x}")
    return 0xEB000000 | ((off >> 2) & 0xFFFFFF)


SITES = [(DISTANCE_SITE, STOCK[DISTANCE_SITE], bl(DISTANCE_SITE, CAVE + ENTRY["distance"]))]

HOOK_S = r"""    .syntax unified
    .arm
    .text
cb:                                 @ read-only to the RTOS: FWM.BIN writes it
    .word   {magic}                 @ +0x00
    .word   0                       @ +0x04 on
    .word   0                       @ +0x08 hyperfocal mm (0: none)
    .word   {near}                  @ +0x0c nearest snap mm
    .word   0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0
    b       distance_hook           @ +0x40

lensmm:                             @ r0 <- the lens mm, 0 if none; r1 clobbered
    ldr     r1, ={lensroot}
    ldr     r1, [r1]
    cmp     r1, #0
    beq     9f
    ldr     r1, [r1, #{lensa}]
    cmp     r1, #0
    beq     9f
    ldr     r1, [r1]
    cmp     r1, #0
    beq     9f
    ldr     r0, [r1, #{lensmm}]
    ldr     r1, =1000000
    cmp     r0, r1
    bxlo    lr
9:
    mov     r0, #0
    bx      lr

distance_hook:                      @ for mov r0,r5; r1 the slot mm (-1 Infinity)
    cmn     r1, #1
    beq     2f
    push    {{r0, r2, r3, lr}}
    adr     r2, cb
    ldr     r3, [r2, #0x04]
    cmp     r3, #0
    beq     1f
    mov     r3, r1
    adr     lr, 5f                  @ r1 clobbered: the slot mm is in r3
    b       lensmm
5:
    mov     r1, r3
    cmp     r0, #0
    beq     1f
    ldr     r3, [r2, #0x08]         @ beyond the hyperfocal distance: that one
    cmp     r3, #0
    beq     3f
    cmp     r0, r3
    movhi   r0, r3
3:
    ldr     r3, [r2, #0x0c]
    cmp     r0, r3
    movlo   r0, r3
    ldr     r3, =65535
    cmp     r0, r3
    movhi   r0, r3
    mov     r1, r0
1:
    pop     {{r0, r2, r3, lr}}
2:
    mov     r0, r5
    bx      lr
    .ltorg
"""


def hook_source():
    return HOOK_S.format(magic=f"{MAGIC:#x}", near=NEAR_MM,
                         lensroot=f"{LENS_ROOT:#x}", lensa=f"{LENS_A:#x}", lensmm=f"{LENS_MM:#x}")


def hook_blob():
    code = card.arm_text(hook_source())
    if len(code) > 0x1000 - (CAVE & 0xFFF):
        raise ValueError("the hook block does not fit one page")
    return code


LOADER_S = r"""    .syntax unified
    .arm
    .text
    .global _start
_start:
    ldr     r9, [sp]                @ argc
    cmp     r9, #2
    blo     bad
    ldr     r0, [sp, #8]            @ argv[1]: the mode letter
    ldrb    r8, [r0]
    cmp     r8, #0x6f               @ o
    cmpne   r8, #0x61               @ a
    cmpne   r8, #0x68               @ h
    bne     bad
    mov     r10, #0
    cmp     r8, #0x61               @ a
    cmpne   r8, #0x68               @ h
    bne     noarg
    cmp     r9, #3
    bne     bad
    ldr     r0, [sp, #12]
    adr     lr, gotarg              @ no bl: it leaves a relocation
    b       hex
gotarg:
    cmp     r1, #0
    beq     bad
    mov     r10, r0                 @ the hyperfocal mm
noarg:
    adr     r0, dev
    ldr     r1, =0x101002           @ O_RDWR | O_SYNC
    mov     r7, #5
    svc     #0
    cmn     r0, #4096
    movhi   r0, #1
    bhi     quit
    mov     r4, r0
    mov     r0, #0                  @ the identity word
    mov     r1, #4096
    mov     r2, #1
    mov     r3, #1
    ldr     r5, ={id_page}
    mov     r7, #192
    svc     #0
    cmn     r0, #4096
    movhi   r0, #2
    bhi     quit
    ldr     r1, ={id_offset}
    ldr     r0, [r0, r1]
    ldr     r1, ={identity}
    cmp     r0, r1
    movne   r0, #3
    bne     quit
    mov     r0, #0                  @ the block's page
    mov     r1, #4096
    mov     r2, #3
    mov     r3, #1
    ldr     r5, ={cave_page}
    mov     r7, #192
    svc     #0
    cmn     r0, #4096
    movhi   r0, #2
    bhi     quit
    ldr     r1, ={cave_offset}
    add     r11, r0, r1             @ the block in the mapping
    cmp     r8, #0x61
    beq     load
    ldr     r0, [r11]
    ldr     r1, ={magic}
    cmp     r0, r1
    movne   r0, #10
    bne     quit
    cmp     r8, #0x68               @ h: the hyperfocal mm
    streq   r10, [r11, #0x08]
    beq     ok
    cmp     r8, #0x6f               @ o: off, the sites back
    bne     bad
    mov     r0, #0
    str     r0, [r11, #0x04]
    mov     r6, #1                  @ to stock
    b       sites
load:                               @ the block: zero, or this code already
    ldr     r0, [r11]
    ldr     r1, ={magic}
    cmp     r0, r1
    beq     same
    mov     r2, #0
1:
    ldr     r0, [r11, r2]
    cmp     r0, #0
    movne   r0, #8
    bne     quit
    add     r2, r2, #4
    cmp     r2, #{blob_size}
    blo     1b
    adr     r3, blob
    mov     r2, #0
2:
    ldr     r0, [r3, r2]
    str     r0, [r11, r2]
    add     r2, r2, #4
    cmp     r2, #{blob_size}
    blo     2b
    b       loaded
same:
    adr     r3, blob
    mov     r2, #0x40               @ the code, not the control block
3:
    ldr     r0, [r3, r2]
    ldr     r1, [r11, r2]
    cmp     r0, r1
    movne   r0, #7
    bne     quit
    add     r2, r2, #4
    cmp     r2, #{blob_size}
    blo     3b
loaded:
    dsb     sy
    mov     r0, r11
    add     r1, r11, #{blob_size}
    mov     r2, #0
    ldr     r7, =0xf0002            @ cacheflush
    svc     #0
    mov     r6, #0                  @ to the hooks
sites:                              @ r6 0: stock -> bl, 1: bl -> stock
    mov     r9, #0
4:
    adr     r3, table
    add     r1, r9, r9, lsl #1
    add     r3, r3, r1, lsl #2      @ address, stock, bl
    ldr     r5, [r3]
    lsr     r5, r5, #12
    mov     r0, #0
    mov     r1, #4096
    mov     r2, #3
    mov     r3, #1
    mov     r7, #192
    svc     #0
    cmn     r0, #4096
    movhi   r0, #4
    bhi     quit
    adr     r3, table
    add     r1, r9, r9, lsl #1
    add     r3, r3, r1, lsl #2
    ldr     r1, [r3]
    ldr     r2, =0xfff
    and     r1, r1, r2
    add     r0, r0, r1              @ the site in the mapping
    ldr     r1, [r3, #4]            @ from
    ldr     r2, [r3, #8]            @ to
    cmp     r6, #1
    moveq   r12, r1
    moveq   r1, r2
    moveq   r2, r12
    ldr     r12, [r0]
    cmp     r12, r2
    beq     5f
    cmp     r12, r1
    movne   r0, #5
    bne     quit
    str     r2, [r0]
    dsb     sy
    add     r1, r0, #4
    mov     r2, #0
    ldr     r7, =0xf0002
    svc     #0
5:
    add     r9, r9, #1
    cmp     r9, #{site_count}
    blo     4b
    cmp     r6, #1
    beq     ok
    str     r10, [r11, #0x08]       @ a: the hyperfocal mm, then the switch
    dsb     sy
    mov     r0, #1
    str     r0, [r11, #0x04]
ok:
    dsb     sy
    mov     r0, r11
    add     r1, r11, #0x40
    mov     r2, #0
    ldr     r7, =0xf0002
    svc     #0
    mov     r0, #0
quit:
    mov     r7, #1
    svc     #0
bad:
    mov     r0, #9
    b       quit
hex:                                @ r0 string -> r0 value, r1 = digits (0 = bad)
    mov     r2, #0
    mov     r1, #0
6:
    ldrb    r3, [r0], #1
    cmp     r3, #0
    beq     8f
    sub     r12, r3, #48
    cmp     r12, #10
    blo     7f
    orr     r12, r3, #0x20
    sub     r12, r12, #97
    cmp     r12, #6
    bhs     9f
    add     r12, r12, #10
7:
    add     r1, r1, #1
    cmp     r1, #8
    bhi     9f
    orr     r2, r12, r2, lsl #4
    b       6b
8:
    mov     r0, r2
    bx      lr
9:
    mov     r1, #0
    bx      lr
dev:
    .asciz  "/dev/mem"
    .balign 4
    .ltorg
table:
{table}
blob:
{blob}
"""


def loader_bin():
    blob = hook_blob()
    if len(blob) % 4:
        blob += bytes(4 - len(blob) % 4)
    words = [int.from_bytes(blob[i:i + 4], "little") for i in range(0, len(blob), 4)]
    return card.arm_elf(LOADER_S.format(
        id_page=f"{card.RTOS_IDENTITY >> 12:#x}", id_offset=f"{card.RTOS_IDENTITY & 0xfff:#x}",
        identity=f"{card.GR3X_160:#x}", cave_page=f"{CAVE >> 12:#x}", cave_offset=f"{CAVE & 0xfff:#x}",
        magic=f"{MAGIC:#x}", blob_size=len(blob), site_count=len(SITES),
        table="\n".join(f"    .word   {a:#x}, {o:#x}, {n:#x}" for a, o, n in SITES),
        blob="\n".join(f"    .word   {w:#x}" for w in words)))


# The watcher's meter mode with the hook (focus_watch.py --meter-fw): put after snap_meter.SH_MODE, it
# redefines meter_enter, meter_step and meter_leave (snap_meter's helpers stay: mres, mklabel, meter_off
# restores the label). It turns the hook on and off and keeps the hyperfocal distance current. In an AF
# mode, after each AF run (the lens moved and is valid) it writes meter(lens, aperture), the distance the
# hook will give Snap, into the current snap slot's label; Fn's Snap then draws it. Only the settings of
# snap_meter.LABEL_IDS have a four-character label: on another one the label stays stock (logged once).
# It logs the switch, the focus word, the snap cm and the lens mm on every change.
SH_MODE = r"""fwm() { $W/FWM.BIN "$@" >/dev/null 2>&1; }
fwhyper() { meter 999999 "$zav"; }
fwlog() { log meter fw $(echo $zfwn | busybox awk -v v="$*" '{ n = split(v, w, " "); for (i = 1; i <= n; i++) printf "%s %s ", $i, w[i] }'); }
fwscan() { for zsc in @SCANAREAS@; do $W/SCAN.BIN ${zsc%:*} ${zsc#*:} >@D@/SCAN$1-${zsc%:*}.BIN 2>/dev/null; log meter fw scan $1 ${zsc%:*} rc $?; done; }
# The label for $1 mm at setting $2 cm (meter_off first: the patch checks the stock words).
fwlabel() { zs=$(meter $1 "$zav"); [ "$zs" = "$zfwls" ] && [ "$2" = "$zfwlc" ] && return 0; meter_off; zfwls=$zs; zfwlc=$2
 mklabel $2 $zs; zrc9=$?
 case $zrc9 in
  0) pt $W/L.BIN; zrc9=$?; if [ $zrc9 = 0 ]; then zlon=1; log meter fw label $zlt cm $2 lens $1 snap $zs; else pt $W/L.BIN restore; log meter fw label patch $zrc9; fi ;;
  2) log meter fw label stock $zlt cm $2 lens $1 ;;
  *) [ "$zfwlo" = "$2" ] || log meter fw label off cm $2; zfwlo=$2 ;;
 esac; }
meter_enter() { zfw=; zfwl=; zfwls=; zfwlc=; zfwlo=; zlbl=; zfwsc=$((zfwsc + 1)); sampck; fwscan ${zfwsc}a
 mres || { log meter fw resolve failed; return; }
 zfwr="@CBWORDS@ $zfa $zca"; zfwn="@CBNAMES@ focus cm"
 [ -n "$zla" ] && { zfwr="$zfwr $zla"; zfwn="$zfwn lens"; }
 zfwh=$(fwhyper); fwm a $(hx $zfwh); zrc=$?
 if [ $zrc = 0 ]; then zfw=1; log meter fw on hyper $zfwh av ${zav:-none} samp $zsamp labels $(echo $zlbc | busybox wc -w); else log meter fw load $zrc; fi; zfwav=$zav
 zx6=; for zv6 in $(rdn @SITEADDRS@ @CAVEHEAD@); do zx6="$zx6 $(hx $zv6)"; done; log meter fw sites$zx6; }
meter_step() {
 [ "$zfw" = 1 ] || { zsl 1000000; return; }
 set -- $(rdn $zfwr); [ $# = $(echo $zfwr | busybox wc -w) ] || { log meter fw read $#; zsl 1000000; return; }
 [ "$*" != "$zfwl" ] && { zfwl="$*"; fwlog "$@"; }
 if [ "$zav" != "$zfwav" ]; then zfwav=$zav; zfwh=$(fwhyper); fwm h $(hx $zfwh); log meter fw hyper $zfwh av ${zav:-none} rc $?; fi
 isaf $(( $3 & 255 )) && [ -n "$5" ] && [ "$5" -gt 0 ] && [ "$5" -lt 1000000 ] && fwlabel $5 $4
 zsl @FWSTEPUS@; }
meter_leave() { [ "$zfw" = 1 ] && { fwm o; log meter fw off rc $?; }; zfw=; pbstop; fwscan ${zfwsc}b; }
"""
FW_STEP_MS = 200
# SAMP.BIN "w" takes at most 8 words besides its own 7 (af_debug_card SAMP_S). Camera run 22 asked for 9:
# every read was refused ("meter fw read 0").
CB_READ = ["on", "hyper"]
SAMP_MAX_EXTRAS = 8
READ_WORDS = len(CB_READ) + 3                        # + focus, snap cm, lens


FWSCAN = "fwscan() { for zsc in @SCANAREAS@;"


def sh_mode(scan=True):
    """SH_MODE; without the scan (the public card) fwscan does nothing and SCAN.BIN is not on the card."""
    if scan:
        return SH_MODE
    line = next(l for l in SH_MODE.splitlines(True) if l.startswith(FWSCAN))
    return SH_MODE.replace(line, "fwscan() { :; }\n")


def subs():
    return {"@CBWORDS@": " ".join(f"{CAVE + CB[n]:x}" for n in CB_READ), "@CBNAMES@": " ".join(CB_READ),
            "@FWSTEPUS@": str(FW_STEP_MS * 1000),
            "@SCANAREAS@": " ".join(f"{a:x}:{n:x}" for a, n in SCAN_AREAS),
            "@SITEADDRS@": " ".join(f"{a:x}" for a, _, _ in SITES),
            "@CAVEHEAD@": " ".join(f"{CAVE + o:x}" for o in (CB["magic"], CB["on"], ENTRY["distance"]))}


def check():
    """The hook sites against the stock image (the camera's build is checked on the camera: exit 5)."""
    import rtos_analysis as r
    bad = [f"{a:#x}: {r.u32(a):#x}, not {w:#x}" for a, w in STOCK.items() if r.u32(a) != w]
    bad += [f"{a:#x}: no {w:#x} (identity)" for a, w in [(card.RTOS_IDENTITY, card.GR3X_160)] if r.u32(a) != w]
    return bad


# SCAN.BIN: where the RTOS RAM past the image is in use. "SCAN.BIN START PAGES" maps each 4 KB page
# read-only and writes, per page, the number of nonzero words (u16, 0..1024) to stdout. Exit 0, 1 open,
# 9 bad arguments (START page-aligned, 1..0x1000 pages, inside 0x53000000..0x5ff00000).
SCAN_S = r"""    .syntax unified
    .arm
    .text
    .global _start
_start:
    ldr     r0, [sp]
    cmp     r0, #3
    bne     bad
    ldr     r0, [sp, #8]
    adr     lr, got1
    b       hex
got1:
    cmp     r1, #0
    beq     bad
    mov     r6, r0                  @ start
    ldr     r0, [sp, #12]
    adr     lr, got2
    b       hex
got2:
    cmp     r1, #0
    beq     bad
    mov     r8, r0                  @ pages
    cmp     r8, #0
    beq     bad
    cmp     r8, #0x1000
    bhi     bad
    ldr     r1, =0xfff
    tst     r6, r1
    bne     bad
    ldr     r1, =0x53000000
    cmp     r6, r1
    blo     bad
    ldr     r1, =0x5ff00000
    add     r2, r6, r8, lsl #12
    cmp     r2, r1
    bhi     bad
    adr     r0, dev
    ldr     r1, =0x101000           @ O_RDONLY | O_SYNC
    mov     r7, #5
    svc     #0
    cmn     r0, #4096
    movhi   r0, #1
    bhi     quit
    mov     r4, r0
    sub     sp, sp, #8
1:
    mov     r0, #0
    mov     r1, #4096
    mov     r2, #1
    mov     r3, #1
    lsr     r5, r6, #12
    mov     r7, #192
    svc     #0
    mov     r9, #0xffff             @ a page that does not map: 0xffff
    cmn     r0, #4096
    bhi     3f
    mov     r10, r0
    mov     r9, #0
    mov     r2, #0
2:
    ldr     r3, [r10, r2]
    cmp     r3, #0
    addne   r9, r9, #1
    add     r2, r2, #4
    cmp     r2, #4096
    blo     2b
    mov     r0, r10
    mov     r1, #4096
    mov     r7, #91                 @ munmap
    svc     #0
3:
    strh    r9, [sp]
    mov     r0, #1
    mov     r1, sp
    mov     r2, #2
    mov     r7, #4
    svc     #0
    add     r6, r6, #4096
    subs    r8, r8, #1
    bne     1b
    mov     r0, #0
quit:
    mov     r7, #1
    svc     #0
bad:
    mov     r0, #9
    b       quit
hex:
    mov     r2, #0
    mov     r1, #0
4:
    ldrb    r3, [r0], #1
    cmp     r3, #0
    beq     6f
    sub     r12, r3, #48
    cmp     r12, #10
    blo     5f
    orr     r12, r3, #0x20
    sub     r12, r12, #97
    cmp     r12, #6
    bhs     7f
    add     r12, r12, #10
5:
    add     r1, r1, #1
    cmp     r1, #8
    bhi     7f
    orr     r2, r12, r2, lsl #4
    b       4b
6:
    mov     r0, r2
    bx      lr
7:
    mov     r1, #0
    bx      lr
dev:
    .asciz  "/dev/mem"
    .balign 4
    .ltorg
"""
# What the watcher scans on the meter mode (start, pages), before the load and after the unload: the block's
# page and its neighbours. Run 21 scanned 0x540b5000..0x55000000 (3915 pages, 38 s) and 0x53000000..+16 KB.
SCAN_AREAS = [(0x53000000, 4)]


def scan_bin():
    return card.arm_elf(SCAN_S)


def scan_decode(data, start):
    """SCAN.BIN's output -> [(page address, nonzero words)]."""
    import struct
    return [(start + 0x1000 * i, v) for i, (v,) in enumerate(struct.iter_unpack("<H", data))]


def card_files(watch_dir, scan=True):
    files = {f"{watch_dir}/FWM.BIN": loader_bin()}
    if scan:
        files[f"{watch_dir}/SCAN.BIN"] = scan_bin()
    return files


def scan_report(files):
    """The card's SCAN<n><a|b>-<start>.BIN files: per area, the ranges of all-zero pages in every scan, the
    pages that changed between scans, and what the hook block's page held."""
    import re
    by_area = {}
    for f in sorted(files):
        m = re.search(r"SCAN(\w+)-([0-9a-f]+)\.BIN$", str(f))
        if m:
            by_area.setdefault(int(m.group(2), 16), []).append((m.group(1), scan_decode(Path(f).read_bytes(), int(m.group(2), 16))))
    for start, scans in sorted(by_area.items()):
        print(f"area {start:#x}: scans {' '.join(n for n, _ in scans)}")
        pages = [p for p, _ in scans[0][1]]
        zero = [all(sc[1][i][1] == 0 for _, sc in enumerate(scans) if i < len(sc[1])) for i in range(len(pages))]
        changed = [pages[i] for i in range(len(pages)) if len({sc[1][i][1] for sc in scans if i < len(sc[1])}) > 1]
        runs, i = [], 0
        while i < len(pages):
            if zero[i]:
                j = i
                while j < len(pages) and zero[j]:
                    j += 1
                runs.append((pages[i], pages[j - 1] + 0x1000))
                i = j
            else:
                i += 1
        print(f"  zero in every scan: {sum(zero)} of {len(pages)} pages")
        for a, b in runs:
            print(f"    {a:#x}..{b:#x} ({(b - a) >> 10} KB)")
        print(f"  changed between scans: {len(changed)} pages" + (": " + " ".join(f"{p:#x}" for p in changed[:20]) if changed else ""))
        for name, sc in scans:
            hit = [v for p, v in sc if p == CAVE & ~0xFFF]
            if hit:
                print(f"  scan {name}: the block's page {CAVE & ~0xFFF:#x} has {hit[0]} nonzero words")


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "scan":
        scan_report(sys.argv[2:])
    else:
        sys.exit("usage: meter_fw.py scan <card>/SCRIPT/RECIPE/SCAN*.BIN")

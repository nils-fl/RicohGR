"""The public snap meter cards (tools/focus/snap_meter_release.py): what is in the zips, what is left out, and both
variants' WATCH.SH run against watch_harness's mocks. Needs the decoded 1.60 image."""
import io
import zipfile

import pytest

import watch_harness as wh
from watch_harness import card, fw, mfw

import snap_meter_release as rel

V = "9.9"
COMMON = {"README.txt", "1-turn-scripts-on/00078490.609", "1-turn-scripts-on/DEVELOP.MOD", "remove/00078490.609",
          "remove/DEVELOP.MOD", "2-snap-meter/SCRIPT/STARTUP.TTL", "2-snap-meter/SCRIPT/RECIPE/MARK.SH",
          "2-snap-meter/SCRIPT/RECIPE/REMOTE.SH", "2-snap-meter/SCRIPT/RECIPE/WATCH.SH",
          "2-snap-meter/SCRIPT/RECIPE/WATCH/PEEK.BIN", "2-snap-meter/SCRIPT/RECIPE/WATCH/SAMP.BIN"}
COMMON |= {f"2-snap-meter/SCRIPT/RECIPE/WATCH/LB{n}.BIN" for n in range(1, 7)}
EXPECT = {"auto": COMMON | {f"2-snap-meter/SCRIPT/RECIPE/WATCH/TS{j}.BIN" for j in range(7)},
          "fn": COMMON | {"2-snap-meter/SCRIPT/RECIPE/WATCH/FWM.BIN"}}


def names(variant):
    data = rel.zip_bytes(rel.zip_entries(variant, V))
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        top = f"snap-meter-{variant}-{V}/"
        assert all(n.startswith(top) for n in z.namelist())
        return {n[len(top):] for n in z.namelist()}


def watch(variant):
    return rel.card_files(variant)["SCRIPT/RECIPE/WATCH.SH"].decode()


def on_card(variant):
    """The WATCH/ file names the card carries, for the harness."""
    return {k.rsplit("/", 1)[1] for k in rel.card_files(variant) if "/WATCH/" in k}


@pytest.mark.parametrize("variant", rel.VARIANTS)
def test_the_zip_holds_exactly_the_card_and_the_mode_set_files(variant):
    assert names(variant) == EXPECT[variant]


@pytest.mark.parametrize("variant", rel.VARIANTS)
def test_the_zip_is_the_same_every_time(variant):
    assert rel.zip_bytes(rel.zip_entries(variant, V)) == rel.zip_bytes(rel.zip_entries(variant, V))


def test_the_mode_set_files_turn_scripts_on_and_off():
    e = rel.zip_entries("auto", V)
    top = f"snap-meter-auto-{V}"
    assert e[f"{top}/1-turn-scripts-on/{card.MODESET_FILE}"] == card.SCRIPTS_ON
    assert e[f"{top}/remove/{card.MODESET_FILE}"] == card.SCRIPTS_OFF


@pytest.mark.parametrize("variant", rel.VARIANTS)
def test_no_wifi_endpoint_no_tag_no_tracer_no_scan(variant):
    files = rel.card_files(variant)
    remote, ttl, s = (files["SCRIPT/RECIPE/REMOTE.SH"].decode(), files["SCRIPT/STARTUP.TTL"].decode(), watch(variant))
    assert "httpd" not in remote and "cgi-bin/shell" not in remote and "HTTPD.DEAD" not in ttl
    assert "PULL.SH" in remote and "WATCH.SH" in remote and "PULL.SH" in ttl         # the relay and the watcher
    assert fw.TAG_START not in s and fw.NO_TAG_START in s
    assert "${ztrn:-0} -lt 0 ]" in s                                                  # the tracer never starts
    assert "SCAN.BIN" not in s and not any(k.endswith(("CPTAG.BIN", "CPEMPTY.BIN", "SCAN.BIN")) for k in files)
    assert "ZMACRO=-; ZMETER=U2" in s


@pytest.mark.parametrize("variant", rel.VARIANTS)
def test_the_identity_guard_comes_before_anything_is_sent(variant):
    s = watch(variant)
    main = s[s.index("log watch start"):]
    guard = f"zid=$(num {card.RTOS_IDENTITY:x}); [ \"$zid\" = {card.GR3X_160} ] ||"
    assert guard in main and main.index(guard) < main.index("while :; do")


@pytest.mark.parametrize("variant", rel.VARIANTS)
def test_the_readme_says_what_it_needs_and_how_to_remove_it(variant):
    r = rel.readme(variant, V)
    assert "GR IIIx" in r and "1.60" in r and "U2" in r and "REMOVING IT" in r and rel.TESTED[variant] in r
    assert r.isascii()


@pytest.mark.parametrize("variant", rel.VARIANTS)
def test_the_shell_scripts_parse(variant):
    assert rel.sh_check(rel.card_files(variant)) == []


def test_auto_goes_to_snap_without_touching_the_copyright(tmp_path):
    rows = [(1, "U2", "2.8", 7000, 2500, 1, 100), (2, "U2", "2.8", 7000, 1330, 1, 101),
            (3, "U2", "2.8", 7000, 1330, 1, 102), (4, "U2", "2.8", 7000, 1330, 10, 103), (5, "P", "2.8", 7000, 1330, 10, 104)]
    log, relay, patch = wh.run_watch(tmp_path, rows, limit=6, script=watch("auto"), files=on_card("auto"))
    assert "meter subject 1330 av 2.8 snap 1330" in log
    assert relay.count("StillFocus Snap'") == 1 and "SetupCopyright" not in relay
    assert "CPTAG" not in patch and "CPEMPTY" not in patch and " tr " not in log and "tag " not in log


def test_fn_loads_the_hook_and_takes_it_out_again(tmp_path):
    from test_meter_fw import fw_rows
    log, relay, fwm, _ = wh.run_watch(tmp_path, fw_rows(), meter_fw=True, lang=0, script=watch("fn"), files=on_card("fn"))
    calls = fwm.split("\n")
    assert calls[0].startswith("a ") and calls[-2] == "o", fwm
    assert "meter fw on hyper" in log and "meter fw off rc 0" in log and "scan" not in log
    assert relay == ""


@pytest.mark.parametrize("variant", rel.VARIANTS)
def test_another_camera_gets_five_blinks_and_nothing_else(tmp_path, variant):
    rows = [(1, "U2", "2.8", 7000, 2500, 1, 100), (2, "U2", "2.8", 7000, 1330, 1, 101), (3, "U2", "2.8", 7000, 1330, 1, 102)]
    out = wh.run_watch(tmp_path, rows, limit=4, meter_fw=variant == "fn", script=watch(variant), ident=0x110B3C02,
                       files=on_card(variant))
    log, relay = out[0], out[1]
    assert f"watch off not GR IIIx 1.60 id {0x110B3C02}" in log
    assert "UserData" not in relay and relay.count("Af_Led_On") == 5
    assert not (tmp_path / "fwm.txt").exists() and "watch mode" not in log


def test_the_download_page_matches_the_zips():
    import hashlib
    page = (rel.SITE / "index.html").read_text()
    for variant in rel.VARIANTS:
        hrefs = set(__import__("re").findall(rf'href="(snap-meter-{variant}-[0-9.]+\.zip)"', page))
        assert len(hrefs) == 1
        name = hrefs.pop()
        version = name[len(f"snap-meter-{variant}-"):-len(".zip")]
        sha = hashlib.sha256(rel.zip_bytes(rel.zip_entries(variant, version))).hexdigest()
        assert f'<code id="sha-{variant}">{sha}</code>' in page, "run snap_meter_release.py --site"
        assert (rel.SITE / name).read_bytes() == rel.zip_bytes(rel.zip_entries(variant, version))


def test_site_page_rewrites_names_and_hashes():
    page = (rel.SITE / "index.html").read_text()
    new = rel.site_page(page, "fn", "snap-meter-fn-2.0.zip", "ab" * 32)
    assert 'href="snap-meter-fn-2.0.zip"' in new and f'<code id="sha-fn">{"ab" * 32}</code>' in new
    assert new.count("snap-meter-auto-") == page.count("snap-meter-auto-")


@pytest.mark.parametrize("variant", rel.VARIANTS)
def test_a_failed_props_request_is_no_mode(tmp_path, variant):
    """/v1/props failing gives "none": with the macro stack left out that must not be a mode (photos taken
    meanwhile would otherwise start a bracket)."""
    rows = [(1, "none", "2.8", 7000, 2500, 1, 100), (2, "none", "2.8", 7001, 1330, 1, 101),
            (3, "none", "2.8", 7002, 900, 1, 102), (4, "none", "2.8", 7003, 900, 1, 103)]
    out = wh.run_watch(tmp_path, rows, limit=5, meter_fw=variant == "fn", script=watch(variant), files=on_card(variant))
    log, relay = out[0], out[1]
    assert "macro near" not in log and "bracket" not in log and relay == ""


def test_a_dial_turn_stops_snap_from_going_into_the_new_mode(tmp_path):
    """The camera takes Snap back (back-up not 13) just as the dial turns to P: nothing is sent into P."""
    rows = [(1, "U2", "2.8", 7000, 2500, 1, 100), (2, "U2", "2.8", 7000, 1330, 1, 101),
            (3, "U2", "2.8", 7000, 1330, 1, 102), (4, "P", "2.8", 7000, 1330, 1, 103), (5, "P", "2.8", 7000, 1330, 1, 104)]
    log, relay, _ = wh.run_watch(tmp_path, rows, limit=6, revert=1, script=watch("auto"), files=on_card("auto"))
    assert "meter subject 1330" in log
    assert relay.count("StillFocus Snap'") == 1, log                 # the first Snap only, never into P

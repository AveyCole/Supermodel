"""Stage Supermodel 3.08 verified images and update flasher/docs metadata."""
from pathlib import Path
import hashlib
import json
import re
import shutil

ROOT = Path(__file__).resolve().parents[1]
BUILD_DIR = ROOT / "build" / "release308"
FLASHER = ROOT / "docs" / "flasher"
OPTIONAL = ROOT / "docs" / "flasher-optional"

OLD_STAMP = "2026-12-01-308-flasher-fix"
NEW_STAMP = "2026-12-01-308-verified"
OLD_ASSET_COMMIT = "d52a85f57e84d486d1e14902e46c582cb9a2aa6e"
OLD_VER = "3.08"
NEW_VER = "3.08"
DATE = "2026-12-01"

CHANGE_EN = (
    "Fixed the low-level digital noise floor in Delay, Ping Pong, HALL, ROOM, and RING MOD so tails decay cleanly to silence without double-STOP (#125). "
    "Restored Sample Wizard playback mode menu on tapping SETTINGS + MACHINES while keeping SETTINGS + MACHINES + SWEEP for the filter selector (#127). "
    "Gated Trig Select (TRACK + PAGE) to Grid Record mode so stock Fill Latch works when Grid Record is off (#128). "
    "Fixed Sequencer Directions so cycling Track direction preserves Pattern direction. "
    "Updated Cheddar Butt boot hashes and Machine Optional flasher recipe for 3.08."
)
CHANGE_FR = (
    "Correction du souffle numérique résiduel dans Delay, Ping Pong, HALL, ROOM et RING MOD pour une décroissance propre vers le silence sans double STOP (#125). "
    "Rétablissement du menu de mode Sample Wizard par appui court SETTINGS + MACHINES tout en conservant SETTINGS + MACHINES + SWEEP pour le filtre (#127). "
    "Trig Select (TRACK + PAGE) limité au mode Grid Record afin de restaurer Fill Latch hors édition de grille (#128). "
    "Sens du séquenceur : changer le sens d'une piste conserve le sens du pattern. "
    "Mise à jour de Cheddar Butt et du flasheur Machine Optional pour 3.08."
)

RELEASE_ENTRY = {
    "version": NEW_VER,
    "date": DATE,
    "changes": [{"en": CHANGE_EN, "fr": CHANGE_FR}],
}


def update_edition_meta(entry, info):
    entry["release"] = NEW_VER
    entry["file"] = info["file"]
    entry["syxSha256"] = info["syxSha256"]
    entry["mainOsSha"] = info["mainOsSha"]
    entry["startup_title"] = info["startup_title"]
    entry["build_revision"] = "308-fixes"
    entry["delay_tail_noise_fixed"] = True
    entry["wizard_mode_tap_restored"] = True
    entry["trig_select_grid_only"] = True
    entry["hardware_verified"] = False


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage-only", action="store_true")
    ap.add_argument("--asset-commit", default=OLD_ASSET_COMMIT)
    args = ap.parse_args()

    manifest = json.loads((BUILD_DIR / "manifest.json").read_text(encoding="utf-8"))

    # 1. Copy 4 verified 3.08 .syx images into docs/flasher/ + update legacy Full alias
    for key, info in manifest.items():
        shutil.copy2(BUILD_DIR / info["file"], FLASHER / info["file"])
    shutil.copy2(BUILD_DIR / manifest["full"]["file"], FLASHER / "all-features-usb-2ch-default.syx")

    # 2. Create docs/flasher/release308-assets.json
    assets = json.loads((FLASHER / "release307-assets.json").read_text(encoding="utf-8"))
    assets["release"] = NEW_VER
    assets["build_revision"] = "308-fixes"
    update_edition_meta(assets["editions"]["main"]["full"], manifest["full"])
    update_edition_meta(assets["editions"]["main"]["lite"], manifest["lite"])
    update_edition_meta(assets["editions"]["optional"]["full"], manifest["optional_full"])
    update_edition_meta(assets["editions"]["optional"]["lite"], manifest["optional_lite"])
    (FLASHER / "release308-assets.json").write_text(json.dumps(assets, indent=2) + "\n", encoding="utf-8")

    if args.stage_only:
        print("Staged 3.08 .syx images + release308-assets.json")
        return

    # 3. Update docs/flasher/BUILD.json
    main_build = json.loads((FLASHER / "BUILD.json").read_text(encoding="utf-8"))
    main_build["stamp"] = NEW_STAMP
    main_build["release"] = NEW_VER
    main_build["fixed_image"] = manifest["full"]["file"]
    main_build["fixed_image_legacy"] = manifest["full"]["file"]
    main_build["fixed_image_sha256"] = manifest["full"]["syxSha256"]
    main_build["main_os_sha256"] = manifest["full"]["mainOsSha"]
    main_build["approved_source"] = manifest["full"]["file"]
    main_build["approved_source_sha256"] = manifest["full"]["syxSha256"]
    main_build["release_notes"] = f"release-notes-{NEW_VER}.html"
    main_build["title_screen"] = manifest["full"]["startup_title"]
    main_build["delay_tail_noise_fixed"] = True
    main_build["wizard_mode_tap_restored"] = True
    main_build["trig_select_grid_only"] = True
    update_edition_meta(main_build["editions"]["full"], manifest["full"])
    update_edition_meta(main_build["editions"]["lite"], manifest["lite"])
    mb_txt = json.dumps(main_build, indent=2).replace(OLD_ASSET_COMMIT, args.asset_commit) + "\n"
    (FLASHER / "BUILD.json").write_text(mb_txt, encoding="utf-8")

    # 4. Update docs/flasher/fixed-main-image.js
    fmi = (FLASHER / "fixed-main-image.js").read_text(encoding="utf-8")
    cat_start = fmi.index("const catalogue=")
    cat_end = fmi.index(";\n for(const meta of Object.values(catalogue))")
    new_cat = "const catalogue=" + json.dumps(main_build["editions"], indent=2)
    fmi = fmi[:cat_start] + new_cat + fmi[cat_end:]
    fmi = fmi.replace(OLD_STAMP, NEW_STAMP).replace(OLD_ASSET_COMMIT, args.asset_commit)
    (FLASHER / "fixed-main-image.js").write_text(fmi, encoding="utf-8")

    # 5. Update docs/flasher-optional/BUILD.json, editions.js, machinedrum-data.js, optional-ui.js
    opt_build = json.loads((OPTIONAL / "BUILD.json").read_text(encoding="utf-8"))
    old_opt_full_sha = opt_build["base_editions"]["full"]["syxSha256"]
    opt_build["stamp"] = NEW_STAMP
    opt_build["release"] = NEW_VER
    opt_build["release_notes"] = f"release-notes-{NEW_VER}.html"
    update_edition_meta(opt_build["base_editions"]["full"], manifest["optional_full"])
    update_edition_meta(opt_build["base_editions"]["lite"], manifest["optional_lite"])
    ob_txt = json.dumps(opt_build, indent=2).replace(OLD_ASSET_COMMIT, args.asset_commit) + "\n"
    (OPTIONAL / "BUILD.json").write_text(ob_txt, encoding="utf-8")

    (OPTIONAL / "editions.js").write_text(
        "window.MCOptionalBaseEditions=" + json.dumps(opt_build["base_editions"]) + ";\n",
        encoding="utf-8",
    )

    md_js = (OPTIONAL / "machinedrum-data.js").read_text(encoding="utf-8")
    md_obj = json.loads(md_js[len("window.MCOptionalMDData="):].rstrip().rstrip(";"))
    md_obj["source_sha256"] = manifest["optional_full"]["syxSha256"]
    md_obj["release"] = NEW_VER
    md_obj["title"] = manifest["optional_full"]["startup_title"]
    (OPTIONAL / "machinedrum-data.js").write_text(
        "window.MCOptionalMDData=" + json.dumps(md_obj, separators=(",", ":")) + ";\n",
        encoding="utf-8", newline="\n",
    )

    rec_js = (OPTIONAL / "recipe.js").read_text(encoding="utf-8")
    rec_obj = json.loads(rec_js[len("window.MCOptionalRecipe="):].rstrip().rstrip(";"))
    rec_obj["source_sha256"] = manifest["optional_full"]["syxSha256"]
    rec_obj["lite_sha256"] = manifest["optional_lite"]["syxSha256"]
    rec_obj["release"] = NEW_VER
    (OPTIONAL / "recipe.js").write_text(
        "window.MCOptionalRecipe=" + json.dumps(rec_obj, separators=(",", ":")) + ";\n",
        encoding="utf-8", newline="\n",
    )

    opt_ui = (OPTIONAL / "optional-ui.js").read_text(encoding="utf-8")
    opt_ui = opt_ui.replace(OLD_ASSET_COMMIT, args.asset_commit).replace(OLD_STAMP, NEW_STAMP)
    (OPTIONAL / "optional-ui.js").write_text(opt_ui, encoding="utf-8", newline="\n")

    # 6. Prepend 3.08 to release.js files
    for rel_path in [
        ROOT / "docs/assets/release.js",
        FLASHER / "midi-machine-release.js",
        OPTIONAL / "release.js",
    ]:
        txt = rel_path.read_text(encoding="utf-8")
        prefix = "window.MC_RELEASES="
        assert txt.startswith(prefix)
        semi = txt.rstrip().endswith(";")
        arr = json.loads(txt[len(prefix):].rstrip().rstrip(";"))
        if arr and arr[0].get("version") == NEW_VER:
            arr[0] = RELEASE_ENTRY
        else:
            arr.insert(0, RELEASE_ENTRY)
        rel_path.write_text(prefix + json.dumps(arr, ensure_ascii=False) + (";\n" if semi else "\n"), encoding="utf-8")

    # 7. Create release-notes-3.08.html (main + optional)
    for folder in (FLASHER, OPTIONAL):
        old_rn = (folder / f"release-notes-{OLD_VER}.html").read_text(encoding="utf-8")
        new_rn = old_rn.replace(f"Supermodel {OLD_VER}", f"Supermodel {NEW_VER}")
        new_rn = new_rn.replace(
            "<h2>What changed in this version…</h2><ul>",
            f"<h2>What changed in this version…</h2><ul><li>{CHANGE_EN}</li>",
            1,
        )
        new_rn = new_rn.replace(
            '<h2 lang="fr">Changements de cette version…</h2><ul>',
            f'<h2 lang="fr">Changements de cette version…</h2><ul><li lang="fr">{CHANGE_FR}</li>',
            1,
        )
        (folder / f"release-notes-{NEW_VER}.html").write_text(new_rn, encoding="utf-8")

    # 8. Update HTML files (preserving protected blurb in docs/flasher/index.html!)
    for html_path in [FLASHER / "index.html", OPTIONAL / "index.html", ROOT / "docs/index.html"]:
        html = html_path.read_text(encoding="utf-8")
        html = html.replace(OLD_STAMP, NEW_STAMP)
        html = html.replace(f"release-notes-{OLD_VER}.html", f"release-notes-{NEW_VER}.html")
        if html_path == ROOT / "docs/index.html":
            html = html.replace(f">{OLD_VER}<", f">{NEW_VER}<")
        elif html_path == OPTIONAL / "index.html":
            html = html.replace(f">{OLD_VER}: ", f">{NEW_VER}: ")
        html_path.write_text(html, encoding="utf-8", newline="\n")

    # Verify protected blurb hash in docs/flasher/index.html
    f_html = (FLASHER / "index.html").read_text(encoding="utf-8")
    blurb = f_html[f_html.index('<div class="fixed-features">') : f_html.index('<div class="super-toolbar">')]
    blurb_sha = hashlib.sha256(blurb.encode("utf-8")).hexdigest()
    assert blurb_sha == "a335af74470da1d999e3c833b0635a2565388662d4cee3deb72626ae6cafc97a", blurb_sha

    # 9. Update delivery & release history tests
    t_del = (ROOT / "tools/test_fixed_main_delivery.js").read_text(encoding="utf-8")
    t_del = t_del.replace(f"assert.equal(meta.release,'{OLD_VER}')", f"assert.equal(meta.release,'{NEW_VER}')")
    t_del = re.sub(
        r'const pinned=\{[^}]+\};',
        f'const pinned={{"full": "{manifest["full"]["syxSha256"]}", "lite": "{manifest["lite"]["syxSha256"]}"}};',
        t_del,
    )
    (ROOT / "tools/test_fixed_main_delivery.js").write_text(t_del, encoding="utf-8")

    t_hist = (ROOT / "tools/test_release_history.js").read_text(encoding="utf-8")
    t_hist = t_hist.replace(f"'{OLD_VER}'", f"'{NEW_VER}'")
    (ROOT / "tools/test_release_history.js").write_text(t_hist, encoding="utf-8")

    print("Staged Supermodel 3.08 successfully! Protected blurb SHA verified:", blurb_sha)


if __name__ == "__main__":
    main()

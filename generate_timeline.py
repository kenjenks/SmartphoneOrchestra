# generate_timeline.py
#
# Creates the multi-movement visual_timeline.json file from show_manifest.json
# and per-movement manifests/configs without modifying client code.
#
# Asset types written into each movement's MASTER_MEDIA_SYNC cue:
#   instrument  audio_assets + visual_assets pair, spatial params from instrument_config
#   pillar      audio_assets_pillars (pillars self-identify; no spatial params)
#   light_only  light_assets
#
# Positions: venue files (pillar_config.json, seat_config) are in metres. Show design files
# (instrument_config_*.json) may instead give positions as percentages of the pillar
# rectangle, so one design fits any theater:
#   origin_pct [x, y], dest_pct [x, y]   0,0 = PILLAR_FL, 100,0 = PILLAR_FR,
#                                        0,100 = PILLAR_BL, 100,100 = PILLAR_BR
#                                        (values outside 0-100 reach past the pillars)
#   path_pct [[t, x, y], ...]            a multi-point path: seconds from the stem's start, x%, y%.
#                                        The sound moves in straight lines between points (phones
#                                        recompute each seat's level as it moves). Written as
#                                        path [[t, xm, ym], ...] plus originX/originY = first point.
#   radius_pct                           percent of the room diagonal (FL-BR / FR-BL average)
# They are converted to metres (originX/originY, destX/destY, radius) here, by blending
# between the four real pillar positions in this venue's pillar_config.json, so the
# timeline and every device page stay in metres. Metre fields still work as before;
# when both are given, the percentage wins (with a warning).
#
# Choosing the venue (first match wins):
#   python generate_timeline.py --venue "../Theaters/Home Test"
#   show_manifest.json  "venue": "<folder with pillar_config.json>"
#   show_manifest.json  "pillar_config": "<path to pillar_config.json>"
#   pillar_config.json beside show_manifest.json
#
#   patron      patron_assets (storm movements): rain detail variants, lightning crack,
#               lightning / rain control CSVs and their parameters. Consumed by patron
#               and house devices (devicedist.html); devices compute their own falloff
#               from seat position, so no spatial params here either.

import json
import math
import os
from typing import Any, Dict, List, Optional


def _resolve_path(base_dir: str, maybe_rel_path: Optional[str]) -> Optional[str]:
    if not maybe_rel_path:
        return None
    if os.path.isabs(maybe_rel_path):
        return maybe_rel_path
    return os.path.normpath(os.path.join(base_dir, maybe_rel_path))


def _normalize_color(color: Any, fallback: str = "#ffffff") -> str:
    if isinstance(color, str) and color.strip():
        return color.strip()
    if isinstance(color, (list, tuple)) and len(color) == 3:
        r, g, b = (max(0, min(255, int(round(c)))) for c in color)
        return f"#{r:02x}{g:02x}{b:02x}"
    return fallback


def _load_json_if_exists(path: Optional[str], label: str, warnings: List[str]) -> Dict[str, Any]:
    if not path:
        return {}
    if not os.path.exists(path):
        warnings.append(f"{label} not found: {path}")
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


# ---------- venue geometry: percent -> metres ----------
PILLAR_KEYS = ("PILLAR_FL", "PILLAR_FR", "PILLAR_BL", "PILLAR_BR")


def load_venue(pillar_config_path: Optional[str], warnings: List[str]) -> Optional[Dict[str, Any]]:
    """Pillar corners (metres) from pillar_config.json, or None if unavailable."""
    if not pillar_config_path or not os.path.exists(pillar_config_path):
        return None
    try:
        with open(pillar_config_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception as exc:
        warnings.append(f"pillar_config unreadable ({pillar_config_path}): {exc}")
        return None
    raw = cfg.get("pillars", [])
    pillars = raw if isinstance(raw, list) else list(raw.values())
    corners: Dict[str, tuple] = {}
    for p in pillars:
        try:
            corners[p["id"]] = (float(p["x"]), float(p["y"]))
        except (KeyError, TypeError, ValueError):
            continue
    missing = [k for k in PILLAR_KEYS if k not in corners]
    if missing:
        warnings.append(f"pillar_config lacks {', '.join(missing)}: percentage positions can't be converted")
        return None
    fl, fr, bl, br = (corners[k] for k in PILLAR_KEYS)
    diag = (math.dist(fl, br) + math.dist(fr, bl)) / 2.0
    return {"path": pillar_config_path, "corners": corners, "diag": diag}


def pct_to_m(venue: Dict[str, Any], xy_pct) -> tuple:
    """Bilinear blend of the four pillar positions. x: FL->FR, y: FL->BL, in percent."""
    u, v = float(xy_pct[0]) / 100.0, float(xy_pct[1]) / 100.0
    c = venue["corners"]
    fl, fr, bl, br = (c[k] for k in PILLAR_KEYS)
    x = (1 - u) * (1 - v) * fl[0] + u * (1 - v) * fr[0] + (1 - u) * v * bl[0] + u * v * br[0]
    y = (1 - u) * (1 - v) * fl[1] + u * (1 - v) * fr[1] + (1 - u) * v * bl[1] + u * v * br[1]
    return round(x, 3), round(y, 3)


def apply_spatial(asset: Dict[str, Any], spatial: Dict[str, Any], venue: Optional[Dict[str, Any]],
                  label: str, warnings: List[str], fields=("originX", "originY", "destX", "destY",
                                                          "radius", "rolloff", "duration", "path")) -> bool:
    """Copy metre fields, then convert any *_pct fields. False if a needed conversion failed."""
    for field in fields:
        if field in spatial:
            asset[field] = spatial[field]
    pct_keys = [k for k in ("origin_pct", "dest_pct", "radius_pct", "path_pct") if k in spatial]
    if not pct_keys:
        return True
    if venue is None:
        warnings.append(f"{label}: uses {', '.join(pct_keys)} but no usable pillar_config.json; skipped")
        return False
    pairs = (("origin_pct", "originX", "originY"), ("dest_pct", "destX", "destY"))
    for key, fx, fy in pairs:
        if key not in spatial:
            continue
        val = spatial[key]
        if not (isinstance(val, (list, tuple)) and len(val) == 2 and all(isinstance(n, (int, float)) for n in val)):
            warnings.append(f"{label}: {key} should be [x, y] in percent, got {val!r}; skipped")
            return False
        if fx in spatial or fy in spatial:
            warnings.append(f"{label}: both {key} and {fx}/{fy} given; using {key}")
        asset[fx], asset[fy] = pct_to_m(venue, val)
    if "path_pct" in spatial:
        raw = spatial["path_pct"]
        pts = []
        ok = isinstance(raw, list) and len(raw) >= 1
        for pt in (raw if ok else []):
            if not (isinstance(pt, (list, tuple)) and len(pt) == 3 and all(isinstance(n, (int, float)) for n in pt)):
                ok = False
                break
            xm, ym = pct_to_m(venue, (pt[1], pt[2]))
            pts.append([round(float(pt[0]), 3), xm, ym])
        if not ok:
            warnings.append(f"{label}: path_pct should be [[seconds, x%, y%], ...]; skipped")
            return False
        pts.sort(key=lambda q: q[0])
        if "path" in spatial or "origin_pct" in spatial or "originX" in spatial:
            warnings.append(f"{label}: path_pct overrides path/origin")
        asset["path"] = pts
        asset["originX"], asset["originY"] = pts[0][1], pts[0][2]   # older pages: start point
        asset.pop("destX", None)
        asset.pop("destY", None)
    if "radius_pct" in spatial:
        r = spatial["radius_pct"]
        if not isinstance(r, (int, float)) or r <= 0:
            warnings.append(f"{label}: radius_pct should be a positive number, got {r!r}; skipped")
            return False
        if "radius" in spatial:
            warnings.append(f"{label}: both radius_pct and radius given; using radius_pct")
        asset["radius"] = round(venue["diag"] * float(r) / 100.0, 3)
    return True


def generate_multi_movement_timeline(
    manifest_path: str = "show_manifest.json",
    default_inst_path: str = "instrument_config.json",
    output_path: Optional[str] = None,
    strict: bool = False,
    venue_dir: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    manifest_abs = os.path.abspath(manifest_path)
    base_dir = os.path.dirname(manifest_abs)

    if not os.path.exists(manifest_abs):
        print(f"Error: {manifest_path} not found.")
        return None

    with open(manifest_abs, "r", encoding="utf-8") as f:
        show_manifest = json.load(f)

    warnings: List[str] = []
    # Venue: --venue folder, else show_manifest "venue" folder, else show_manifest "pillar_config"
    # file, else pillar_config.json beside show_manifest.json.
    venue_folder = venue_dir or show_manifest.get("venue")
    if venue_folder:
        venue_folder = venue_dir if venue_dir else _resolve_path(base_dir, venue_folder)
        if not os.path.isdir(venue_folder):
            print(f"Error: venue folder not found: {venue_folder}")
            return None
        pillar_cfg_path = os.path.join(venue_folder, "pillar_config.json")
        if not os.path.exists(pillar_cfg_path):
            warnings.append(f"No pillar_config.json in venue folder {venue_folder}")
    else:
        pillar_cfg_path = _resolve_path(base_dir, show_manifest.get("pillar_config") or "pillar_config.json")
    venue = load_venue(pillar_cfg_path, warnings)
    if venue:
        c = venue["corners"]
        print(f"Venue: {os.path.basename(os.path.dirname(os.path.abspath(venue['path']))) or '.'}  FL{c['PILLAR_FL']} FR{c['PILLAR_FR']} "
              f"BL{c['PILLAR_BL']} BR{c['PILLAR_BR']}  diagonal {venue['diag']:.2f} m")

    final_timeline: Dict[str, Any] = {
        "show_title": show_manifest.get("show_title", "Unnamed Production"),
        "movements": [],
    }
    if venue:
        # Which venue the metre positions were computed for (devices ignore this key)
        final_timeline["venue"] = os.path.basename(os.path.dirname(os.path.abspath(venue["path"])))

    for idx, mov_entry in enumerate(show_manifest.get("movements", [])):
        mov_id = mov_entry.get("movement_id") or f"movement_{idx + 1}"
        mov_name = mov_entry.get("movement_name") or mov_id

        m_path = _resolve_path(base_dir, mov_entry.get("manifest_file"))
        inst_raw = mov_entry.get("instrument_config") or default_inst_path
        inst_path = _resolve_path(base_dir, inst_raw)

        if not m_path or not os.path.exists(m_path):
            msg = f"[{mov_id}] Movement manifest not found: {mov_entry.get('manifest_file')}"
            warnings.append(msg)
            print(f"Warning: {msg}. Skipping.")
            continue

        with open(m_path, "r", encoding="utf-8") as f:
            m_data = json.load(f)

        inst_config = _load_json_if_exists(inst_path, f"[{mov_id}] Instrument config", warnings)
        sections = inst_config.get("sections", {})

        movement_assets: List[Dict[str, Any]] = []
        seen_visual_urls: Dict[str, str] = {}

        # --- STANDARD INSTRUMENT ASSETS ---
        audio_map = m_data.get("audio_assets", {}) or {}
        visual_map = m_data.get("visual_assets", {}) or {}

        all_keys = list(dict.fromkeys([*audio_map.keys(), *visual_map.keys()]))
        for section_key in all_keys:
            audio_url = (audio_map.get(section_key) or "").strip() or None
            lsq_url = (visual_map.get(section_key) or "").strip() or None
            spatial = sections.get(section_key, {}) or {}

            if lsq_url:
                if lsq_url in seen_visual_urls:
                    warnings.append(
                        f"[{mov_id}] Duplicate visual_assets URL for '{section_key}' "
                        f"(already used by '{seen_visual_urls[lsq_url]}'): {lsq_url}"
                    )
                else:
                    seen_visual_urls[lsq_url] = section_key

            if not audio_url or not lsq_url:
                warnings.append(
                    f"[{mov_id}] Incomplete instrument pair for '{section_key}' "
                    f"(audio={'ok' if audio_url else 'MISSING'}, lsq={'ok' if lsq_url else 'MISSING'})"
                )
                continue

            asset: Dict[str, Any] = {
                "id": section_key,
                "lsq_url": lsq_url,
                "audio_url": audio_url,
                "type": "instrument",
            }

            if not apply_spatial(asset, spatial, venue, f"[{mov_id}] {section_key}", warnings):
                continue
            if "originX" not in asset or "originY" not in asset or "radius" not in asset:
                warnings.append(f"[{mov_id}] {section_key}: no position (originX/originY/radius or "
                                f"origin_pct/radius_pct); phones will skip it")

            asset["color"] = _normalize_color(spatial.get("color"))
            movement_assets.append(asset)

        # --- PILLAR ASSETS (no spatial params; self-identify at runtime) ---
        pillar_audio_map = m_data.get("audio_assets_pillars", {}) or {}
        for pillar_id, pillar_url in pillar_audio_map.items():
            clean_url = (pillar_url or "").strip()
            if clean_url:
                movement_assets.append({
                    "id": pillar_id,
                    "lsq_url": None,
                    "audio_url": clean_url,
                    "type": "pillar",
                })

        # --- LIGHT-ONLY ASSETS ---
        light_only = m_data.get("light_assets", {}) or {}
        for light_id, light_data in light_only.items():
            light_data = light_data or {}
            spatial = sections.get(light_id, {}) or {}
            lsq_url = (light_data.get("lsq_url") or "").strip() or None
            if not lsq_url:
                warnings.append(f"[{mov_id}] Light-only asset '{light_id}' missing lsq_url.")
                continue

            asset = {
                "id": light_id,
                "lsq_url": lsq_url,
                "audio_url": None,
                "type": "light_only",
            }
            if not apply_spatial(asset, spatial, venue, f"[{mov_id}] {light_id}", warnings,
                                 fields=("originX", "originY", "destX", "destY", "radius", "duration", "path")):
                continue

            raw_color = spatial.get("color") if "color" in spatial else light_data.get("color")
            asset["color"] = _normalize_color(raw_color)
            movement_assets.append(asset)


        # --- PATRON ASSETS (storm movements) ---
        patron_map = m_data.get("patron_assets", {}) or {}
        patron_count = 0

        # Rain detail: one asset holding all mono variants.
        # Each device picks variants[hash(seatId) % len(variants)].
        rain_variants = [u.strip() for u in (patron_map.get("rain_detail_variants") or [])
                         if isinstance(u, str) and u.strip()]
        if patron_map.get("rain_detail_variants") is not None and not rain_variants:
            warnings.append(f"[{mov_id}] patron_assets.rain_detail_variants is empty.")
        if rain_variants:
            movement_assets.append({
                "id": "PATRON_RAIN_DETAIL",
                "type": "patron",
                "subtype": "rain_detail",
                "variants": rain_variants,
                "mono": True,
                "loop": True,
            })
            patron_count += 1

        # Lightning crack: mono one-shot played on each lightning cue.
        crack = (patron_map.get("lightning_crack") or "").strip()
        if crack:
            movement_assets.append({
                "id": "PATRON_LIGHTNING_CRACK",
                "type": "patron",
                "subtype": "lightning_crack",
                "audio_url": crack,
                "mono": True,
            })
            patron_count += 1

        # Control CSVs: lightning cues (t,x,y,intensity) and rain gain curve (t,x,y,rain).
        for key, asset_id, subtype in (
            ("lightning_csv", "PATRON_LIGHTNING_CSV", "lightning_csv"),
            ("rain_control_csv", "PATRON_RAIN_CONTROL", "rain_control_csv"),
        ):
            url = (patron_map.get(key) or "").strip()
            if url:
                movement_assets.append({"id": asset_id, "type": "patron",
                                        "subtype": subtype, "csv_url": url})
                patron_count += 1

        # Parameters: lightning (radius_m, brightness_gain, crack_gain_db) and
        # rain detail (floor_gain, radius_m).
        for key, asset_id, subtype in (
            ("lightning_params", "PATRON_LIGHTNING_PARAMS", "lightning_params"),
            ("rain_detail_params", "PATRON_RAIN_PARAMS", "rain_detail_params"),
        ):
            params = patron_map.get(key)
            if params is None:
                continue
            if not isinstance(params, dict):
                warnings.append(f"[{mov_id}] patron_assets.{key} should be an object, got {type(params).__name__}.")
                continue
            movement_assets.append({"id": asset_id, "type": "patron",
                                    "subtype": subtype, "params": params})
            patron_count += 1

        # Pieces that only work together
        if crack and not (patron_map.get("lightning_csv") or "").strip():
            warnings.append(f"[{mov_id}] patron lightning_crack has no lightning_csv: devices won't know when to play it.")
        if rain_variants and not (patron_map.get("rain_control_csv") or "").strip():
            warnings.append(f"[{mov_id}] patron rain_detail has no rain_control_csv: devices can't shape the rain.")
        unknown = set(patron_map) - {"rain_detail_variants", "lightning_crack", "lightning_csv",
                                     "rain_control_csv", "lightning_params", "rain_detail_params"}
        if unknown:
            warnings.append(f"[{mov_id}] Unknown patron_assets keys ignored: {', '.join(sorted(unknown))}")

        try:
            buffer_s = float(mov_entry.get("buffer_s", 1.0))
        except (TypeError, ValueError):
            warnings.append(f"[{mov_id}] Invalid buffer_s={mov_entry.get('buffer_s')!r}; defaulting to 1.0")
            buffer_s = 1.0

        final_timeline["movements"].append({
            "movement_id": mov_id,
            "movement_name": mov_name,
            "planned_start": mov_entry.get("planned_start"),
            "buffer_s": buffer_s,
            "cues": [
                {
                    "time": 0.0,
                    "label": m_data.get("movement_title", "Start"),
                    "type": "MASTER_MEDIA_SYNC",
                    "assets": movement_assets,
                }
            ],
        })
        print(f"  Added Movement: {mov_name} ({len(movement_assets)} assets"
              f"{f', {patron_count} patron' if patron_count else ''})")

    out_file = output_path or os.path.join(base_dir, "visual_timeline.json")
    os.makedirs(os.path.dirname(os.path.abspath(out_file)), exist_ok=True)
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(final_timeline, f, indent=2)

    total_instruments = 0
    total_pillars = 0
    total_patron = 0
    for mov in final_timeline["movements"]:
        for cue in mov["cues"]:
            for asset in cue["assets"]:
                t = asset.get("type")
                if t == "pillar":
                    total_pillars += 1
                elif t == "patron":
                    total_patron += 1
                else:
                    total_instruments += 1

    print(f"\nWrote {out_file} ({len(final_timeline['movements'])} movements, "
          f"{total_instruments} instrument/light assets, {total_pillars} pillars, "
          f"{total_patron} patron assets).")

    if warnings:
        print("\nWarnings:")
        for w in warnings:
            print(f"  - {w}")
        if strict:
            raise RuntimeError(f"Timeline validation failed with {len(warnings)} warning(s).")

    return final_timeline


if __name__ == "__main__":
    import sys
    # Exit code 1 on any problem, so run_something.bat's errorlevel check stops the build.
    import argparse
    ap = argparse.ArgumentParser(description="Build visual_timeline.json from show_manifest.json.")
    ap.add_argument("--manifest", default="show_manifest.json")
    ap.add_argument("--venue", default=None,
                    help="venue folder with pillar_config.json (percent positions are converted for it)")
    ap.add_argument("--out", default=None, help="output path (default: beside show_manifest.json)")
    args = ap.parse_args()
    try:
        ok = generate_multi_movement_timeline(args.manifest, output_path=args.out, strict=True,
                                              venue_dir=args.venue) is not None
    except RuntimeError as e:
        print(f"ERROR: {e}")
        ok = False
    sys.exit(0 if ok else 1)

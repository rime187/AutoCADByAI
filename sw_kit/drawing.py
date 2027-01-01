"""SolidWorks 2021-2026 2D engineering drawing engine (DrawingBuilder, GB auto-layout/reflow, STEP auto-import, BOM/AutoBalloon, and lossless PDF merger)."""
from __future__ import annotations

import datetime, math, os, re, tempfile, zlib
from contextlib import suppress
from pathlib import Path
from typing import Any, Sequence

from . import com_safe, compat, export, inspect, render, session
from .com_safe import (
    MM,
    byref_i4,
    call_method,
    call_or_get,
    empty_dispatch,
    ensure_graphics_on,
    get_val,
    norm_path,
    set_props,
    to_list,
    variant_r8_array,
)

# GB/T 14689 Landscape sheet dimensions in mm: (width_mm, height_mm, swDwgPaperSizes_e)
SHEET_ORDER: tuple[str, ...] = ("A4", "A3", "A2", "A1", "A0")
SHEET_SPECS_MM: dict[str, tuple[float, float, int]] = {
    "A4": (297.0, 210.0, com_safe.SW_PAPER_A4),
    "A3": (420.0, 297.0, com_safe.SW_PAPER_A3),
    "A2": (594.0, 420.0, com_safe.SW_PAPER_A2),
    "A1": (841.0, 594.0, com_safe.SW_PAPER_A1),
    "A0": (1189.0, 841.0, com_safe.SW_PAPER_A0),
}

# GB/T 14690 Standard scales expressed as exact integer pairs (1:2.5 -> (2, 5)) for COM safety
GB_SCALES: tuple[tuple[int, int], ...] = (
    (5, 1),
    (2, 1),
    (1, 1),
    (1, 2),
    (2, 5),   # 1:2.5
    (1, 5),
    (1, 10),
    (1, 20),
    (1, 50),
)

# Multi-view isometric reference scale multiplier (compact enough to give >=10mm right frame breathing room)
ISO_VIEW_SCALE_RATIO: float = 0.80

DEFAULT_PART_NOTES_GB: tuple[str, ...] = (
    "1. 未注尺寸公差按 GB/T 1804-m 执行；",
    "2. 未注形位公差按 GB/T 1184-K 执行；",
    "3. 锐边倒钝，去除毛刺飞边。",
)
DEFAULT_ASM_NOTES_GB: tuple[str, ...] = (
    "1. 装配前零件须清理干净，不得有毛刺、飞边及切屑；",
    "2. 各配合面涂适量润滑油，装配后配合可靠、无干涉；",
    "3. 紧固件应均匀拧紧，符合总装检验规范。",
)
DEFAULT_PART_NOTES_EN: tuple[str, ...] = (
    "1. General dimensional tolerances per ISO 2768-mK;",
    "2. Break all sharp edges and remove burrs.",
)
DEFAULT_ASM_NOTES_EN: tuple[str, ...] = (
    "1. Clean all components free of burrs and chips prior to assembly;",
    "2. Verify smooth fit and zero interference across mating parts.",
)


def parse_scale_ratio(scale_spec: str | tuple[int | float, int | float]) -> tuple[int, int]:
    """Parse scale string ('1:1', '1:2.5', '2:5', '2:1') into exact integer ratio (num, den)."""
    if isinstance(scale_spec, (tuple, list)) and len(scale_spec) == 2:
        a, b = float(scale_spec[0]), float(scale_spec[1])
    else:
        s = str(scale_spec or "1:1").strip()
        if ":" in s:
            p1, p2 = s.split(":", 1)
            a, b = float(p1.strip()), float(p2.strip())
        elif "/" in s:
            p1, p2 = s.split("/", 1)
            a, b = float(p1.strip()), float(p2.strip())
        else:
            a, b = float(s), 1.0
    if a <= 0.0 or b <= 0.0 or not (math.isfinite(a) and math.isfinite(b)):
        raise ValueError(f"Invalid drawing scale {scale_spec!r}; numerator and denominator must be > 0")
    # Multiply by 1000 and reduce via GCD so fractional scales like 1:2.5 become (2, 5)
    ni, di = int(round(a * 1000.0)), int(round(b * 1000.0))
    if ni <= 0 or di <= 0:
        raise ValueError(f"Invalid drawing scale {scale_spec!r}")
    g = math.gcd(ni, di)
    return ni // g, di // g


def format_scale_label(num: float, den: float) -> str:
    """Format (num, den) into canonical GB/ISO scale notation (e.g. (2, 5) -> '1:2.5')."""
    return inspect._format_scale_ratio(float(num), float(den))


def resolve_projection(standard: str = "gb", projection: str | None = None) -> tuple[str, bool]:
    """Resolve ('first_angle' | 'third_angle', first_angle_bool) from standard & explicit override."""
    if projection:
        p = str(projection).strip().lower()
        if p in ("first_angle", "first", "1st"): return "first_angle", True
        if p in ("third_angle", "third", "3rd"): return "third_angle", False
        raise ValueError(f"Unsupported projection {projection!r}; expected 'first_angle' or 'third_angle'")
    std = str(standard or "gb").strip().lower()
    if std == "ansi": return "third_angle", False
    return "first_angle", True


# ---------------------------------------------------------------------------
# Geometry Classification (Assembly / Axisymmetric / Prismatic)
# ---------------------------------------------------------------------------

def collect_part_face_stats(doc: Any, candidate_axis: str | None = None) -> dict[str, Any]:
    """Collect B-Rep surface type & area breakdown to distinguish revolved shafts from square blocks."""
    ax_idx = {"X": 0, "Y": 1, "Z": 2}.get((candidate_axis or "").upper(), -1)
    cyl_cone_count = convex_cyl_count = concave_cyl_count = side_planar_count = axial_planar_count = other_count = 0
    cyl_cone_area = planar_area = other_area = 0.0
    step_radii_mm: list[float] = []
    bodies = to_list(call_method(doc, "GetBodies2", com_safe.SW_BODY_SOLID, True))
    for body in bodies:
        for face in to_list(get_val(body, "GetFaces")):
            area = 0.0
            with suppress(Exception): area = max(0.0, float(get_val(face, "GetArea") or 0.0))
            surf = get_val(face, "GetSurface")
            if surf is None: continue
            is_cyl = bool(get_val(surf, "IsCylinder"))
            is_cone = (not is_cyl) and bool(get_val(surf, "IsCone"))
            if is_cyl or is_cone:
                cyl_cone_count += 1
                cyl_cone_area += area
                if is_cyl:
                    with suppress(Exception):
                        cyl = [float(v) for v in to_list(get_val(surf, "CylinderParams"))]
                        uv = [float(v) for v in to_list(get_val(face, "GetUVBounds"))]
                        if len(cyl) == 7 and len(uv) == 4:
                            smp = to_list(call_method(surf, "Evaluate", (uv[0] + uv[1]) * 0.5, (uv[2] + uv[3]) * 0.5, 1, 1))
                            orient = inspect.cylinder_orientation(cyl, smp, bool(get_val(face, "FaceInSurfaceSense")))
                            if math.isfinite(orient):
                                if orient > 0:
                                    convex_cyl_count += 1
                                    step_radii_mm.append(round(cyl[6] / MM, 3))
                                elif orient < 0:
                                    concave_cyl_count += 1
            elif bool(get_val(surf, "IsPlane")):
                planar_area += area
                is_axial_cap = False
                if ax_idx >= 0:
                    with suppress(Exception):
                        pp = [float(v) for v in to_list(get_val(surf, "PlaneParams"))]
                        if len(pp) >= 3 and abs(abs(pp[ax_idx]) - 1.0) <= 1e-3:
                            is_axial_cap = True
                if is_axial_cap: axial_planar_count += 1
                else: side_planar_count += 1
            else:
                other_count += 1
                other_area += area
    total_area = cyl_cone_area + planar_area + other_area
    return {
        "cyl_cone_count": cyl_cone_count,
        "convex_cyl_count": convex_cyl_count,
        "concave_cyl_count": concave_cyl_count,
        "side_planar_count": side_planar_count,
        "axial_planar_count": axial_planar_count,
        "other_count": other_count,
        "cyl_cone_area_ratio": round(cyl_cone_area / total_area, 4) if total_area > 0 else 0.0,
        "step_diameters_mm": sorted({round(2.0 * r, 3) for r in step_radii_mm}, reverse=True),
    }


def classify_geometry(inspect_data: dict[str, Any], face_stats: dict[str, Any] | None = None, span_tol_mm: float = 0.1) -> dict[str, Any]:
    """Classify 3D model into 'assembly', 'axisymmetric' (with revolution axis & bore flag), or 'prismatic'."""
    kind = str(inspect_data.get("kind") or "").lower()
    if kind == "assembly":
        return {"geometry_class": "assembly", "axis": None, "has_coaxial_bore": False}
    if int(inspect_data.get("body_count") or 0) != 1:
        return {"geometry_class": "prismatic", "axis": None, "has_coaxial_bore": False}

    span = inspect_data.get("span_mm")
    if not span or len(span) != 3:
        return {"geometry_class": "prismatic", "axis": None, "has_coaxial_bore": False}
    sx, sy, sz = float(span[0]), float(span[1]), float(span[2])
    if min(sx, sy, sz) <= 0.0:
        return {"geometry_class": "prismatic", "axis": None, "has_coaxial_bore": False}

    # Check pairs of equal principal bbox spans within 0.1 mm
    candidates: list[tuple[str, float, float]] = []  # (axis_name, diam_mm, length_mm)
    if abs(sx - sy) <= span_tol_mm: candidates.append(("Z", (sx + sy) * 0.5, sz))
    if abs(sy - sz) <= span_tol_mm: candidates.append(("X", (sy + sz) * 0.5, sx))
    if abs(sx - sz) <= span_tol_mm: candidates.append(("Y", (sx + sz) * 0.5, sy))
    if not candidates:
        return {"geometry_class": "prismatic", "axis": None, "has_coaxial_bore": False}

    # If all 3 spans are equal (e.g. cube or L==D cylinder), prefer axis matching holes or Z
    holes = inspect_data.get("holes") or []
    hole_axes = {str(h.get("axis") or "").upper() for h in holes}
    candidates.sort(key=lambda item: (item[0] in hole_axes, item[2] >= item[1]), reverse=True)
    cand_axis, diam_mm, len_mm = candidates[0]

    fs = face_stats if face_stats is not None else inspect_data.get("face_stats")
    is_revolved = False
    if isinstance(fs, dict):
        cyl_cnt = int(fs.get("cyl_cone_count", 0))
        convex_cnt = int(fs.get("convex_cyl_count", cyl_cnt))
        side_planes = int(fs.get("side_planar_count", 0))
        area_ratio = float(fs.get("cyl_cone_area_ratio", 0.0))
        # Revolved parts have outer cylindrical/conical surfaces dominating non-axial side planes
        if cyl_cnt >= 1 and convex_cnt >= 1 and (side_planes == 0 or area_ratio >= 0.45):
            is_revolved = True
    else:
        # Pure-dict analytical fallback (when B-Rep face_stats unavailable in unit tests)
        feats = inspect_data.get("features") or []
        has_rev_feat = any("rev" in str(f.get("type") or "").lower() for f in feats)
        vol = inspect_data.get("volume_mm3")
        box_vol = sx * sy * sz
        cyl_bound = math.pi * ((diam_mm * 0.5) ** 2) * len_mm
        hole_vol_sum = sum(math.pi * ((float(h.get("diameter_mm", 0.0)) * 0.5) ** 2) * len_mm for h in holes if str(h.get("axis", "")).upper() == cand_axis)
        if has_rev_feat:
            is_revolved = True
        elif vol is not None and box_vol > 0:
            # Square block minus holes has vol ~= box_vol - hole_vol_sum; revolved shaft has vol <= cyl_bound (~0.785 * box_vol)
            est_block_vol = box_vol - hole_vol_sum
            if float(vol) <= cyl_bound * 1.02 and abs(float(vol) - est_block_vol) > 0.08 * box_vol:
                is_revolved = True

    if not is_revolved:
        return {"geometry_class": "prismatic", "axis": None, "has_coaxial_bore": False}

    bbox = inspect_data.get("bbox_mm")
    box_center = [(float(bbox[i]) + float(bbox[3 + i])) * 0.5 for i in range(3)] if (bbox and len(bbox) == 6) else [0.0, 0.0, 0.0]
    perp_indices = [i for i, a in enumerate(("X", "Y", "Z")) if a != cand_axis]
    has_coaxial_bore = False
    for h in holes:
        if str(h.get("axis") or "").upper() == cand_axis:
            hc = h.get("center_mm") or [0.0, 0.0, 0.0]
            radial_err = math.hypot(float(hc[perp_indices[0]]) - box_center[perp_indices[0]], float(hc[perp_indices[1]]) - box_center[perp_indices[1]])
            if radial_err <= 0.25:
                has_coaxial_bore = True
                break
    if not has_coaxial_bore and isinstance(fs, dict) and int(fs.get("concave_cyl_count", 0)) >= 1 and not holes:
        has_coaxial_bore = True
    return {"geometry_class": "axisymmetric", "axis": cand_axis, "has_coaxial_bore": has_coaxial_bore}


# ---------------------------------------------------------------------------
# GB Sheet & Scale Selection + Non-Overlapping Quadrant Layout Solver (Defense Line 1)
# ---------------------------------------------------------------------------

def boxes_overlap_mm(a: Sequence[float], b: Sequence[float], gap_mm: float = 0.0) -> bool:
    """Return True if 2D bounding boxes [xmin, ymin, xmax, ymax] overlap within gap_mm."""
    return not (
        float(a[2]) + gap_mm <= float(b[0])
        or float(b[2]) + gap_mm <= float(a[0])
        or float(a[3]) + gap_mm <= float(b[1])
        or float(b[3]) + gap_mm <= float(a[1])
    )


def reserved_zones_mm(
    sheet_size: str,
    is_assembly: bool = False,
    bom_rows: int = 0,
    bom_height_mm: float | None = None,
) -> dict[str, list[float]]:
    """Compute forbidden sheet regions [xmin, ymin, xmax, ymax] in mm for Title Block and BOM."""
    w, h, _ = SHEET_SPECS_MM[sheet_size]
    # Standard GB title block is 180 x 56 mm inside 10 mm right/bottom frame -> [W-190, 0, W, 66]
    tb_w = min(190.0, w * 0.64)
    zones: dict[str, list[float]] = {"title_block": [w - tb_w, 0.0, w, 66.0]}
    if is_assembly:
        est_bom_h = bom_height_mm if (bom_height_mm is not None and bom_height_mm > 0) else (18.0 + max(2, int(bom_rows)) * 8.5)
        zones["bom"] = [w - tb_w, 66.0, w, min(h - 45.0, 66.0 + est_bom_h)]
    return zones


def solve_sheet_layout_mm(
    sheet_size: str,
    view_sizes_mm: dict[str, tuple[float, float]],
    first_angle: bool = True,
    is_assembly: bool = False,
    bom_rows: int = 0,
    bom_height_mm: float | None = None,
    has_notes: bool = True,
    dim_pad_mm: float = 13.0,
) -> dict[str, Any]:
    """Compute balanced, centered, non-overlapping view centers (mm) & note anchor on sheet."""
    w, h, _ = SHEET_SPECS_MM[sheet_size]
    margin_l, margin_r, margin_b, margin_t = 26.0, 12.0, 12.0, 12.0
    usable_w = (w - margin_r) - margin_l
    zones = reserved_zones_mm(sheet_size, is_assembly=is_assembly, bom_rows=bom_rows, bom_height_mm=bom_height_mm)
    right_stack_top = max(z[3] for z in zones.values())
    right_stack_left = min(z[0] for z in zones.values())

    mw, mh = view_sizes_mm.get("main", (60.0, 40.0))
    has_top = "top" in view_sizes_mm
    has_side = "side" in view_sizes_mm
    has_sec = "section" in view_sizes_mm
    has_det = "detail" in view_sizes_mm
    has_iso = "iso" in view_sizes_mm
    tw, th = view_sizes_mm.get("top", (0.0, 0.0))
    sw, sh = view_sizes_mm.get("side", (0.0, 0.0))

    # Required gap between orthographic views exceeds 2 * dim_pad_mm so padded dimension envelopes never collide
    pad = dim_pad_mm
    base_gap = max(32.0, 2.0 * pad + 8.0)
    sec_pad = pad * 0.8
    det_pad = pad * 0.6
    iso_pad = 6.0  # Iso pictorial view has no dimensions
    # Keep iso outline comfortably clear of visible GB inner frame (w - 15mm on A3+, i.e. >= 10mm inner breathing room)
    iso_right_clear = 13.0 if w >= 350.0 else 9.0
    iso_right_pad_extra = max(2.0, iso_right_clear - iso_pad)

    def _put(
        centers_d: dict[str, tuple[float, float]],
        boxes_d: dict[str, list[float]],
        key: str,
        cx: float,
        cy: float,
        vw: float,
        vh: float,
        p: float,
    ) -> None:
        centers_d[key] = (round(cx, 3), round(cy, 3))
        boxes_d[key] = [
            round(cx - vw * 0.5 - p, 3),
            round(cy - vh * 0.5 - p, 3),
            round(cx + vw * 0.5 + p, 3),
            round(cy + vh * 0.5 + p, 3),
        ]

    def _validate(boxes_d: dict[str, list[float]]) -> list[str]:
        errs: list[str] = []
        for k, b in boxes_d.items():
            max_right = (w - margin_r - iso_right_pad_extra + 1.5) if k == "iso" else (w - margin_r + 2.0)
            if b[0] < margin_l - 2.0 or b[1] < margin_b - 2.0 or b[2] > max_right or b[3] > h - margin_t + 2.0:
                errs.append(
                    f"view '{k}' box {[round(v, 1) for v in b]} exceeds {sheet_size} safe frame "
                    f"[{margin_l}, {margin_b}, {w - margin_r}, {h - margin_t}]"
                )
            for zk, zb in zones.items():
                if boxes_overlap_mm(b, zb, 1.0):
                    errs.append(f"view '{k}' overlaps {zk}")
        keys = list(boxes_d)
        for i in range(len(keys)):
            for j in range(i + 1, len(keys)):
                if boxes_overlap_mm(boxes_d[keys[i]], boxes_d[keys[j]], 1.5):
                    errs.append(f"view '{keys[i]}' overlaps view '{keys[j]}'")
        return errs

    def _place_detail(
        centers_d: dict[str, tuple[float, float]],
        boxes_d: dict[str, list[float]],
    ) -> None:
        if not has_det:
            return
        det_w, det_h = view_sizes_mm["detail"]
        aux_x = max((b[2] for b in boxes_d.values()), default=margin_l + 40.0) + 8.0
        cands = [
            (
                min(w - margin_r - det_w * 0.5 - det_pad - 2.0, aux_x + det_w * 0.5 + det_pad),
                min(h - margin_t - det_h * 0.5 - det_pad - 2.0, max(right_stack_top + 4.0 + det_h * 0.5 + det_pad, margin_b + 75.0)),
            ),
        ]
        if "top" in boxes_d:
            upper_bot = boxes_d["side"][1] if "side" in boxes_d else boxes_d["main"][1]
            cands.append(
                (
                    boxes_d["top"][2] + det_w * 0.5 + det_pad + 6.0,
                    min(upper_bot - det_h * 0.5 - det_pad - 3.0, right_stack_top + det_h * 0.5 + det_pad + 4.0),
                )
            )
        chosen_det = cands[0]
        for cdx, cdy in cands:
            dbox = [cdx - det_w * 0.5 - det_pad, cdy - det_h * 0.5 - det_pad, cdx + det_w * 0.5 + det_pad, cdy + det_h * 0.5 + det_pad]
            if (
                dbox[0] >= margin_l - 1.0
                and dbox[1] >= margin_b - 1.0
                and dbox[2] <= w - margin_r + 1.0
                and dbox[3] <= h - margin_t + 1.0
                and not any(boxes_overlap_mm(dbox, zb, 1.0) for zb in zones.values())
                and not any(boxes_overlap_mm(dbox, vb, 1.5) for vb in boxes_d.values())
            ):
                chosen_det = (cdx, cdy)
                break
        _put(centers_d, boxes_d, "detail", chosen_det[0], chosen_det[1], det_w, det_h, det_pad)

    def _layout_3view(iso_mode: str) -> tuple[dict[str, tuple[float, float]], dict[str, list[float]], list[str]]:
        c_d: dict[str, tuple[float, float]] = {}
        b_d: dict[str, list[float]] = {}
        col1_w = max(mw, tw)
        upper_h = max(mh, sh if has_side else 0.0)
        sec_extra_w = (view_sizes_mm["section"][0] + 2.0 * sec_pad + 12.0) if has_sec else 0.0
        left_ext = col1_w * 0.5 + pad

        def _right_ext(gx: float) -> float:
            return max(col1_w * 0.5, (mw * 0.5 + gx + sw) if has_side else 0.0) + pad

        def _ortho_w(gx: float) -> float:
            return left_ext + _right_ext(gx) + sec_extra_w

        def _up_dn(gy: float) -> tuple[float, float]:
            if first_angle:
                return upper_h * 0.5 + pad, mh * 0.5 + gy + th + pad
            return mh * 0.5 + gy + th + pad, upper_h * 0.5 + pad

        # Horizontal zone for the orthographic cluster (balanced space left for iso on the right)
        zone_x0 = margin_l
        if has_iso and iso_mode == "upper_right":
            iw, _ = view_sizes_mm["iso"]
            iso_full_w = iw + 2.0 * iso_pad
            min_total_w = _ortho_w(base_gap) + iso_full_w + iso_right_pad_extra + 4.0
            spare_total_x = max(0.0, usable_w - min_total_w)
            iso_right_margin = max(iso_right_pad_extra, min(22.0, spare_total_x * 0.16))
            iso_sep = min(14.0, max(4.0, spare_total_x * 0.10))
            iso_reserve = iso_full_w + iso_right_margin + iso_sep
            zone_x1 = max(zone_x0 + _ortho_w(base_gap), (w - margin_r) - iso_reserve)
        else:
            zone_x1 = w - margin_r

        zone_w = zone_x1 - zone_x0
        spare_x0 = max(0.0, zone_w - _ortho_w(base_gap))
        gap_x = base_gap + (min(22.0, spare_x0 * 0.18) if has_side else 0.0)
        min_cx = zone_x0 + left_ext
        max_cx = max(min_cx, zone_x1 - _right_ext(gap_x) - sec_extra_w)

        if has_iso and iso_mode == "lower_right":
            iw, _ = view_sizes_mm["iso"]
            iso_x_cap = (w - margin_r - iso_right_pad_extra) - (iw + 2.0 * iso_pad + 4.0) - (tw * 0.5 + pad)
            if iso_x_cap >= min_cx:
                max_cx = min(max_cx, iso_x_cap)
        elif has_iso and iso_mode == "bottom_center":
            iw, _ = view_sizes_mm["iso"]
            iso_x_cap = (right_stack_left - 2.0) - (iw + 2.0 * iso_pad + 4.0) - (tw * 0.5 + pad)
            if iso_x_cap >= min_cx:
                max_cx = min(max_cx, iso_x_cap)

        cx_main = min_cx + (max_cx - min_cx) * 0.48

        # Vertical zone for the orthographic cluster
        zone_y1 = h - margin_t
        zone_y0 = margin_b + 4.0
        top_max_cx = right_stack_left - 1.5 - (tw * 0.5 + pad)

        if first_angle:
            # If top view cannot fit to the left of the title block/BOM, place the ortho cluster cleanly above them
            if top_max_cx < min_cx:
                zone_y0 = right_stack_top + 2.0
        else:
            # Third-Angle: main + side are on the bottom row
            u0, d0 = _up_dn(base_gap)
            if (zone_y1 - (right_stack_top + 2.0)) >= (u0 + d0):
                zone_y0 = right_stack_top + 2.0
            else:
                low_max_cx = right_stack_left - 1.5 - _right_ext(base_gap)
                if low_max_cx >= min_cx:
                    # Shrink gap_x if needed so bottom row stays left of title block/BOM
                    max_gap_for_low = right_stack_left - 1.5 - (min_cx + mw * 0.5 + sw + pad) if has_side else gap_x
                    gap_x = max(base_gap, min(gap_x, max_gap_for_low))
                    low_max_cx_eff = right_stack_left - 1.5 - _right_ext(gap_x)
                    cx_main = min_cx + max(0.0, min(max_cx, low_max_cx_eff) - min_cx) * 0.48

        u0, d0 = _up_dn(base_gap)
        avail_h = zone_y1 - zone_y0
        spare_y0 = max(0.0, avail_h - (u0 + d0))
        gap_y = base_gap + min(22.0, spare_y0 * 0.18)
        up_ext, dn_ext = _up_dn(gap_y)
        extra_y = max(0.0, avail_h - (up_ext + dn_ext))
        # Optical vertical balance: slightly above mathematical center (46% top / 54% bottom)
        cy_main = (zone_y1 - extra_y * 0.46) - up_ext
        cy_top = (
            cy_main - (mh * 0.5 + gap_y + th * 0.5)
            if first_angle
            else cy_main + (mh * 0.5 + gap_y + th * 0.5)
        )

        if first_angle:
            # Guard 1: Keep bottom 'top' view clear of bottom-right title block / BOM
            if (cy_top - th * 0.5 - pad) < right_stack_top + 1.5 and (cx_main + tw * 0.5 + pad) > right_stack_left - 1.5:
                if top_max_cx >= min_cx:
                    eff_max_cx = min(max_cx, top_max_cx)
                    cx_main = min_cx + max(0.0, eff_max_cx - min_cx) * 0.48

            # Guard 2: Keep 'side' view above BOM / title block when side extends past right_stack_left
            if has_side:
                side_pad_right = cx_main + mw * 0.5 + gap_x + sw + pad
                side_pad_bot = cy_main - sh * 0.5 - pad
                if side_pad_right > right_stack_left - 1.5 and side_pad_bot < right_stack_top + 2.0:
                    need_up = (right_stack_top + 2.0) - side_pad_bot
                    max_up = (zone_y1 - 1.0) - (cy_main + up_ext)
                    if max_up > 0.0:
                        shift = min(need_up, max_up)
                        cy_main += shift
                        cy_top += shift

            # Guard 3: For fallback lower-right / bottom-center iso, lift upper row cleanly if needed
            if has_iso and iso_mode in ("lower_right", "bottom_center"):
                _, ih = view_sizes_mm["iso"]
                iso_floor = (right_stack_top + 2.0) if iso_mode == "lower_right" else (margin_b + 2.0)
                upper_row_bot = cy_main - (sh if has_side else mh) * 0.5 - pad
                needed_bot = iso_floor + ih + 2.0 * iso_pad + 3.0
                if upper_row_bot < needed_bot:
                    need_up = needed_bot - upper_row_bot
                    max_up = (zone_y1 - 1.0) - (cy_main + up_ext)
                    if max_up > 0.0:
                        shift = min(need_up, max_up)
                        cy_main += shift
                        cy_top += shift
                        max_gap_y = base_gap + 16.0
                        if (cy_main - mh * 0.5) - (cy_top + th * 0.5) > max_gap_y:
                            cy_top = cy_main - (mh * 0.5 + max_gap_y + th * 0.5)
                        top_bot_now = cy_top - th * 0.5 - pad
                        if top_bot_now < zone_y0:
                            cy_top += zone_y0 - top_bot_now
                        if (cy_top - th * 0.5 - pad) < right_stack_top + 1.5 and (cx_main + tw * 0.5 + pad) > right_stack_left - 1.5:
                            if top_max_cx >= min_cx:
                                cx_main = min_cx + max(0.0, min(max_cx, top_max_cx) - min_cx) * 0.48

        _put(c_d, b_d, "main", cx_main, cy_main, mw, mh, pad)
        _put(c_d, b_d, "top", cx_main, cy_top, tw, th, pad)
        if has_side:
            cx_side = cx_main + mw * 0.5 + gap_x + sw * 0.5
            _put(c_d, b_d, "side", cx_side, cy_main, sw, sh, pad)

        if has_sec:
            sec_w, sec_h = view_sizes_mm["section"]
            aux_x = max(b[2] for b in b_d.values()) + 10.0
            cx_sec = aux_x + sec_w * 0.5 + sec_pad
            cy_sec = cy_main
            if cx_sec + sec_w * 0.5 + sec_pad > right_stack_left - 1.5:
                cy_sec = max(cy_sec, right_stack_top + 2.0 + sec_h * 0.5 + sec_pad)
            cy_sec = min(cy_sec, h - margin_t - sec_h * 0.5 - sec_pad - 1.0)
            _put(c_d, b_d, "section", cx_sec, cy_sec, sec_w, sec_h, sec_pad)

        _place_detail(c_d, b_d)

        if has_iso:
            iw, ih = view_sizes_mm["iso"]
            iso_right_limit = (w - margin_r) - iso_right_pad_extra
            if iso_mode == "upper_right":
                right_ortho_edge = max((b_d[k][2] for k in ("main", "side", "section", "detail") if k in b_d), default=margin_l)
                iso_x_lo = right_ortho_edge + iw * 0.5 + iso_pad + 3.0
                iso_x_hi = iso_right_limit - iw * 0.5 - iso_pad
                cx_iso = max(iso_x_lo, min(iso_x_hi, (right_ortho_edge + iso_right_limit) * 0.5))
                iso_y_lo = right_stack_top + ih * 0.5 + iso_pad + 3.0
                iso_y_hi = h - margin_t - ih * 0.5 - iso_pad - 2.0
                cy_iso = max(iso_y_lo, min(iso_y_hi, cy_main))
            elif iso_mode == "lower_right":
                x_lo = b_d["top"][2] + iw * 0.5 + iso_pad + 3.0
                x_hi = iso_right_limit - iw * 0.5 - iso_pad
                y_lo = right_stack_top + ih * 0.5 + iso_pad + 2.0
                upper_bot = b_d["side"][1] if "side" in b_d else b_d["main"][1]
                y_hi = upper_bot - ih * 0.5 - iso_pad - 2.0
                cx_iso = (x_lo + x_hi) * 0.5 if x_hi >= x_lo else x_hi
                cy_iso = (y_lo + y_hi) * 0.5 if y_hi >= y_lo else y_lo
            else:
                x_lo = b_d["top"][2] + iw * 0.5 + iso_pad + 3.0
                x_hi = right_stack_left - iw * 0.5 - iso_pad - 2.0
                y_lo = margin_b + ih * 0.5 + iso_pad + 2.0
                upper_bot = b_d["side"][1] if "side" in b_d else b_d["main"][1]
                y_hi = upper_bot - ih * 0.5 - iso_pad - 2.0
                cx_iso = (x_lo + x_hi) * 0.5 if x_hi >= x_lo else x_hi
                cy_iso = (y_lo + y_hi) * 0.5 if y_hi >= y_lo else y_lo
            _put(c_d, b_d, "iso", cx_iso, cy_iso, iw, ih, iso_pad)

        return c_d, b_d, _validate(b_d)

    def _layout_2view(iso_mode: str) -> tuple[dict[str, tuple[float, float]], dict[str, list[float]], list[str]]:
        c_d: dict[str, tuple[float, float]] = {}
        b_d: dict[str, list[float]] = {}
        row_h = max(mh, sh if has_side else 0.0) + 2.0 * pad
        notes_top = 52.0 if has_notes else (margin_b + 4.0)
        lower_floor = max(right_stack_top + 4.0, notes_top)

        def _ortho_w(gx: float) -> float:
            return mw + (gx + sw if has_side else 0.0) + 2.0 * pad

        if iso_mode == "upper_right" and has_iso and not has_sec:
            iw, ih = view_sizes_mm["iso"]
            iso_full_h = ih + 2.0 * iso_pad
            avail_h = (h - margin_t) - lower_floor
            extra_v = max(0.0, avail_h - (row_h + iso_full_h + 4.0))
            cy_iso = (h - margin_t) - extra_v * 0.40 - iso_full_h * 0.5
            mid_band_hi = (cy_iso - iso_full_h * 0.5) - 4.0
            cy_main = (lower_floor + mid_band_hi) * 0.5

            spare_x0 = max(0.0, usable_w - _ortho_w(base_gap))
            gap_x = base_gap + (min(22.0, spare_x0 * 0.18) if has_side else 0.0)
            extra_x = max(0.0, usable_w - _ortho_w(gap_x))
            cx_main = margin_l + pad + mw * 0.5 + extra_x * 0.48

            _put(c_d, b_d, "main", cx_main, cy_main, mw, mh, pad)
            if has_side:
                _put(c_d, b_d, "side", cx_main + mw * 0.5 + gap_x + sw * 0.5, cy_main, sw, sh, pad)
            _place_detail(c_d, b_d)

            iso_right_pad = max(iso_right_pad_extra, min(18.0, (usable_w - (iw + 2.0 * iso_pad)) * 0.08))
            cx_iso = max(margin_l + iw * 0.5 + iso_pad + 2.0, (w - margin_r) - iso_right_pad - iw * 0.5 - iso_pad)
            _put(c_d, b_d, "iso", cx_iso, cy_iso, iw, ih, iso_pad)
            return c_d, b_d, _validate(b_d)

        # Primary side-by-side shaft layout: main + end centered across left/center, iso balanced on right
        if has_iso:
            iw, _ = view_sizes_mm["iso"]
            iso_full_w = iw + 2.0 * iso_pad
            min_total_w = _ortho_w(base_gap) + iso_full_w + iso_right_pad_extra + 4.0
            spare_total_x = max(0.0, usable_w - min_total_w)
            iso_right_margin = max(iso_right_pad_extra, min(22.0, spare_total_x * 0.16))
            iso_sep = min(14.0, max(4.0, spare_total_x * 0.10))
            iso_reserve = iso_full_w + iso_right_margin + iso_sep
            zone_w = max(_ortho_w(base_gap), usable_w - iso_reserve)
        else:
            zone_w = usable_w

        spare_x0 = max(0.0, zone_w - _ortho_w(base_gap))
        gap_x = base_gap + (min(22.0, spare_x0 * 0.18) if has_side else 0.0)
        extra_x = max(0.0, zone_w - _ortho_w(gap_x))
        cx_main = margin_l + pad + mw * 0.5 + extra_x * 0.48

        cy_sec: float | None = None
        if not has_sec:
            avail_h = (h - margin_t) - lower_floor
            extra_y = max(0.0, avail_h - row_h)
            cy_main = lower_floor + row_h * 0.5 + extra_y * 0.50
        else:
            sec_w, sec_h = view_sizes_mm["section"]
            up_ext = max(mh, sh if has_side else 0.0) * 0.5 + pad
            dn_ext_0 = mh * 0.5 + base_gap + sec_h + sec_pad
            avail_h = (h - margin_t) - lower_floor
            if up_ext + dn_ext_0 <= avail_h:
                gap_y = base_gap + min(20.0, (avail_h - (up_ext + dn_ext_0)) * 0.18)
                dn_ext = mh * 0.5 + gap_y + sec_h + sec_pad
                extra_y = max(0.0, avail_h - (up_ext + dn_ext))
                cy_main = (h - margin_t - extra_y * 0.46) - up_ext
                cy_sec = cy_main - (mh * 0.5 + gap_y + sec_h * 0.5)
            else:
                # Tight sheet (e.g. hollow bushing on A4): keep main/side above title block, section left of it
                min_cx = margin_l + pad + mw * 0.5
                sec_max_cx = right_stack_left - 1.5 - (sec_w * 0.5 + sec_pad)
                if sec_max_cx >= min_cx:
                    cx_main = min(cx_main, min_cx + (sec_max_cx - min_cx) * 0.48)
                sec_floor = margin_b + 4.0
                avail_h2 = (h - margin_t) - sec_floor
                gap_y = base_gap + min(16.0, max(0.0, avail_h2 - (up_ext + dn_ext_0)) * 0.18)
                dn_ext = mh * 0.5 + gap_y + sec_h + sec_pad
                extra_y = max(0.0, avail_h2 - (up_ext + dn_ext))
                cy_main = (h - margin_t - extra_y * 0.46) - up_ext
                min_cy_main = right_stack_top + 2.0 + up_ext
                if cy_main < min_cy_main:
                    cy_main = min(min_cy_main, h - margin_t - up_ext - 1.0)
                cy_sec = cy_main - (mh * 0.5 + gap_y + sec_h * 0.5)

        _put(c_d, b_d, "main", cx_main, cy_main, mw, mh, pad)
        if has_side:
            _put(c_d, b_d, "side", cx_main + mw * 0.5 + gap_x + sw * 0.5, cy_main, sw, sh, pad)
        if has_sec and cy_sec is not None:
            sec_w, sec_h = view_sizes_mm["section"]
            _put(c_d, b_d, "section", cx_main, cy_sec, sec_w, sec_h, sec_pad)

        _place_detail(c_d, b_d)

        if has_iso:
            iw, ih = view_sizes_mm["iso"]
            iso_right_limit = (w - margin_r) - iso_right_pad_extra
            right_ortho_edge = max((b_d[k][2] for k in ("main", "side", "detail") if k in b_d), default=margin_l)
            iso_x_lo = right_ortho_edge + iw * 0.5 + iso_pad + 3.0
            iso_x_hi = iso_right_limit - iw * 0.5 - iso_pad
            cx_iso = max(iso_x_lo, min(iso_x_hi, (right_ortho_edge + iso_right_limit) * 0.5))
            iso_y_lo = right_stack_top + ih * 0.5 + iso_pad + 3.0
            iso_y_hi = h - margin_t - ih * 0.5 - iso_pad - 2.0
            cy_iso = max(iso_y_lo, min(iso_y_hi, cy_main))
            _put(c_d, b_d, "iso", cx_iso, cy_iso, iw, ih, iso_pad)

        return c_d, b_d, _validate(b_d)

    if has_top:
        centers, boxes, issues = _layout_3view("upper_right")
        if issues and has_iso and first_angle:
            for alt_mode in ("lower_right", "bottom_center"):
                ac, ab, ai = _layout_3view(alt_mode)
                if not ai:
                    centers, boxes, issues = ac, ab, ai
                    break
    else:
        centers, boxes, issues = _layout_2view("right")
        if issues and has_iso and not has_sec:
            ac, ab, ai = _layout_2view("upper_right")
            if not ai:
                centers, boxes, issues = ac, ab, ai

    # Choose collision-free anchor (top-left x, y in mm) for "技术要求" note block (~88 x 30 mm)
    note_xy_mm: tuple[float, float] | None = None
    if has_notes:
        nw, nh = max(56.0, min(84.0, right_stack_left - (margin_l + 6.0))), 28.0
        note_cands = [
            (28.0, 48.0),                                                      # Bottom-left (ideal for A3/A2 & shafts)
            (28.0, 40.0),                                                      # Compact bottom-left when top sits low
            (max(28.0, boxes.get("top", [0, 0, 28, 0])[2] + 8.0), 50.0),       # Between Top view & Title block
            (max(28.0, right_stack_left - nw - 6.0), 48.0),                    # Bottom-center left of Title block
            (w - 182.0, right_stack_top + nh + 6.0),                           # Directly above Title block (or BOM)
        ]
        for ncx, ncy in note_cands:
            nbox = [ncx, ncy - nh, ncx + nw, ncy]
            if nbox[0] >= margin_l - 2.0 and nbox[1] >= margin_b - 2.0 and nbox[2] <= w - margin_r and nbox[3] <= h - margin_t:
                if not any(boxes_overlap_mm(nbox, z, 1.0) for z in zones.values()) and not any(boxes_overlap_mm(nbox, vb, 1.0) for vb in boxes.values()):
                    note_xy_mm = (round(ncx, 2), round(ncy, 2))
                    break
        if note_xy_mm is None:
            note_xy_mm = (30.0, 42.0)

    return {
        "fits": not issues,
        "sheet_size": sheet_size,
        "width_mm": w,
        "height_mm": h,
        "centers_mm": centers,
        "boxes_mm": boxes,
        "reserved_mm": zones,
        "note_xy_mm": note_xy_mm,
        "issues": issues,
    }


def estimate_unscaled_view_spans_mm(
    span_mm: Sequence[float],
    geometry_class: str,
    axis: str | None = None,
) -> dict[str, tuple[float, float]]:
    """Estimate 1:1 2D view (width_mm, height_mm) from 3D bounding spans [sx, sy, sz]."""
    sx, sy, sz = (float(span_mm[0]), float(span_mm[1]), float(span_mm[2])) if (span_mm and len(span_mm) == 3) else (80.0, 60.0, 50.0)
    iso_w = round((sx + sz) * 0.75, 2)
    iso_h = round(sy * 0.82 + (sx + sz) * 0.36, 2)
    if geometry_class == "axisymmetric":
        if axis == "Z":
            length, diam = sz, max(sx, sy)
        elif axis == "X":
            length, diam = sx, max(sy, sz)
        else:
            length, diam = sy, max(sx, sz)
        return {"main": (length, diam), "side": (diam, diam), "iso": (max(diam, length * 0.75), max(diam, (length + diam) * 0.52))}
    # Standard Front (X, Y), Top (X, Z), Left/Right (Z, Y)
    return {"main": (sx, sy), "top": (sx, sz), "side": (sz, sy), "iso": (iso_w, iso_h)}


def build_reflow_ladder(
    sheet_size: str = "auto",
    scale: str = "auto",
    is_assembly: bool = False,
    max_span_mm: float = 100.0,
) -> list[tuple[str, tuple[int, int]]]:
    """Build ordered (sheet_size, (scale_num, scale_den)) candidate ladder for auto-selection & collision reflow."""
    sz_norm = str(sheet_size or "auto").strip().upper()
    sc_norm = str(scale or "auto").strip().lower()
    min_idx = 1 if is_assembly else 0  # Assemblies with BOM use at least A3 in auto mode
    sheets = list(SHEET_ORDER[min_idx:]) if sz_norm == "AUTO" else [sz_norm]
    for s in sheets:
        if s not in SHEET_SPECS_MM:
            raise ValueError(f"Unsupported sheet_size {sheet_size!r}; expected 'auto' or one of {list(SHEET_ORDER)}")

    if sc_norm != "auto":
        fixed_sc = parse_scale_ratio(scale)
        return [(s, fixed_sc) for s in sheets]

    if sz_norm != "AUTO":
        # Fixed sheet, step through GB scales (allow 2:1 only for small parts <= 35mm)
        scales = [sc for sc in GB_SCALES if (sc[0] <= sc[1]) or (not is_assembly and max_span_mm <= 35.0 and sc == (2, 1))]
        return [(sz_norm, sc) for sc in scales]

    # Both sheet_size and scale are 'auto': parts prefer 1:1 on A4/A3 before reducing scale; tiny parts may use 2:1
    ladder: list[tuple[str, tuple[int, int]]] = []
    if not is_assembly and max_span_mm <= 28.0:
        ladder.append(("A4", (2, 1)))
    if not is_assembly:
        ladder.extend([("A4", (1, 1)), ("A3", (1, 1)), ("A4", (1, 2)), ("A3", (1, 2)), ("A2", (1, 1))])
    else:
        ladder.extend([("A3", (1, 1)), ("A2", (1, 1)), ("A3", (1, 2)), ("A1", (1, 1))])
    for sc in ((2, 5), (1, 5), (1, 10), (1, 20), (1, 50)):
        for s in sheets:
            pair = (s, sc)
            if pair not in ladder:
                ladder.append(pair)
    for s in sheets:
        for sc in ((1, 2), (2, 5)):
            if (s, sc) not in ladder:
                ladder.insert(min(len(ladder), 6), (s, sc))
    # Deduplicate preserving order
    dedup: list[tuple[str, tuple[int, int]]] = []
    seen: set[tuple[str, tuple[int, int]]] = set()
    for item in ladder:
        if item not in seen:
            seen.add(item)
            dedup.append(item)
    return dedup


def plan_initial_sheet_and_scale(
    unscaled_views_mm: dict[str, tuple[float, float]],
    sheet_size: str = "auto",
    scale: str = "auto",
    first_angle: bool = True,
    is_assembly: bool = False,
    bom_rows: int = 0,
    has_notes: bool = True,
) -> tuple[str, tuple[int, int], dict[str, Any], list[tuple[str, tuple[int, int]]]]:
    """Select the first clean (sheet_size, scale_pair) on the GB ladder and return remaining ladder for live reflow."""
    max_span = max((max(w, h) for w, h in unscaled_views_mm.values()), default=80.0)
    ladder = build_reflow_ladder(sheet_size=sheet_size, scale=scale, is_assembly=is_assembly, max_span_mm=max_span)
    chosen_idx = len(ladder) - 1
    chosen_layout = None
    for idx, (cand_sheet, cand_sc) in enumerate(ladder):
        r = cand_sc[0] / cand_sc[1]
        # Iso view uses ISO_VIEW_SCALE_RATIO (0.80x) for clean right-border breathing room without forcing scale drops
        scaled = {k: (vw * (r * ISO_VIEW_SCALE_RATIO if k == "iso" else r), vh * (r * ISO_VIEW_SCALE_RATIO if k == "iso" else r)) for k, (vw, vh) in unscaled_views_mm.items()}
        lay = solve_sheet_layout_mm(cand_sheet, scaled, first_angle=first_angle, is_assembly=is_assembly, bom_rows=bom_rows, has_notes=has_notes)
        if lay["fits"]:
            chosen_idx, chosen_layout = idx, lay
            break
    if chosen_layout is None:
        cs, csc = ladder[-1]
        r = csc[0] / csc[1]
        scaled = {k: (vw * (r * ISO_VIEW_SCALE_RATIO if k == "iso" else r), vh * (r * ISO_VIEW_SCALE_RATIO if k == "iso" else r)) for k, (vw, vh) in unscaled_views_mm.items()}
        chosen_layout = solve_sheet_layout_mm(cs, scaled, first_angle=first_angle, is_assembly=is_assembly, bom_rows=bom_rows, has_notes=has_notes)
    return ladder[chosen_idx][0], ladder[chosen_idx][1], chosen_layout, ladder[chosen_idx:]


# ---------------------------------------------------------------------------
# Pure-Python Lossless Multi-Page PDF Merger (PDF 1.3 - 1.7 + ObjStm support)
# ---------------------------------------------------------------------------

_OBJ_HDR_RE = re.compile(rb"(?:^|[\r\n\s])(\d+)\s+(\d+)\s+obj\b")
_STREAM_KW_RE = re.compile(rb"stream(?:\r\n|\n)")
_ENDOBJ_RE = re.compile(rb"\bendobj\b")
_DIRECT_LEN_RE = re.compile(rb"/Length\s+(\d+)(?!\s+\d+\s+R)\b")
_REF_RE = re.compile(rb"\b(\d+)\s+(\d+)\s+R\b")


def _apply_png_predictor(raw: bytes, columns: int, predictor: int) -> bytes:
    if predictor < 10 or columns <= 0: return raw
    stride = columns + 1
    if len(raw) % stride != 0: return raw
    out = bytearray()
    prev = bytearray(columns)
    for off in range(0, len(raw), stride):
        ftype = raw[off]
        row = bytearray(raw[off + 1 : off + stride])
        if ftype == 1:  # Sub
            for i in range(1, columns): row[i] = (row[i] + row[i - 1]) & 0xFF
        elif ftype == 2:  # Up
            for i in range(columns): row[i] = (row[i] + prev[i]) & 0xFF
        prev = row
        out.extend(row)
    return bytes(out)


def _scan_raw_pdf_objects(data: bytes) -> dict[int, tuple[bytes, bytes | None]]:
    """Parse PDF into {obj_id: (header_or_body_bytes, raw_stream_bytes_or_None)} without corrupting binary streams."""
    objs: dict[int, tuple[bytes, bytes | None]] = {}
    pos, n = 0, len(data)
    while pos < n:
        m = _OBJ_HDR_RE.search(data, pos)
        if m is None: break
        oid = int(m.group(1))
        body_start = m.end()
        m_endobj = _ENDOBJ_RE.search(data, body_start)
        m_stream = _STREAM_KW_RE.search(data, body_start)
        if m_stream is not None and (m_endobj is None or m_stream.start() < m_endobj.start()):
            hdr = data[body_start : m_stream.start()].strip()
            s_start = m_stream.end()
            s_end = -1
            if (ml := _DIRECT_LEN_RE.search(hdr)) is not None:
                cand_len = int(ml.group(1))
                if s_start + cand_len <= n and b"endstream" in data[s_start + cand_len : s_start + cand_len + 24]:
                    s_end = s_start + cand_len
            if s_end < 0:
                idx_es = data.find(b"endstream", s_start)
                if idx_es < 0: break
                s_end = idx_es
                if s_end >= 2 and data[s_end - 2 : s_end] == b"\r\n": s_end -= 2
                elif s_end >= 1 and data[s_end - 1 : s_end] in (b"\n", b"\r"): s_end -= 1
            raw_stream = data[s_start:s_end]
            m_eo = _ENDOBJ_RE.search(data, s_end)
            pos = m_eo.end() if m_eo is not None else (s_end + 9)
            objs[oid] = (hdr, raw_stream)
        else:
            if m_endobj is None: break
            objs[oid] = (data[body_start : m_endobj.start()].strip(), None)
            pos = m_endobj.end()

    # Unpack PDF 1.5+ /Type /ObjStm compressed object streams
    objstm_ids = [oid for oid, (hdr, st) in objs.items() if st is not None and re.search(rb"/Type\s*/ObjStm\b", hdr)]
    for oid in objstm_ids:
        hdr, st = objs[oid]
        assert st is not None
        mn = re.search(rb"/N\s+(\d+)", hdr)
        mf = re.search(rb"/First\s+(\d+)", hdr)
        if not (mn and mf): continue
        count_n, first_off = int(mn.group(1)), int(mf.group(1))
        decomp = zlib.decompress(st)
        mpred = re.search(rb"/Predictor\s+(\d+)", hdr)
        mcols = re.search(rb"/Columns\s+(\d+)", hdr)
        if mpred and mcols:
            decomp = _apply_png_predictor(decomp, int(mcols.group(1)), int(mpred.group(1)))
        tokens = decomp[:first_off].split()
        pairs = [(int(tokens[2 * i]), int(tokens[2 * i + 1])) for i in range(min(count_n, len(tokens) // 2))]
        for idx, (e_id, rel_off) in enumerate(pairs):
            start_b = first_off + rel_off
            end_b = (first_off + pairs[idx + 1][1]) if (idx + 1 < len(pairs)) else len(decomp)
            if e_id not in objs:
                objs[e_id] = (decomp[start_b:end_b].strip(), None)
    return objs


def _extract_pdf_dict_entry(dict_bytes: bytes, key: bytes) -> bytes | None:
    """Extract balanced value token/array/dict/ref for `/Key` from a PDF dictionary."""
    m = re.search(re.escape(key) + rb"(?![A-Za-z0-9_])", dict_bytes)
    if m is None: return None
    i, n = m.end(), len(dict_bytes)
    while i < n and dict_bytes[i : i + 1] in (b" ", b"\t", b"\r", b"\n"): i += 1
    if i >= n: return None
    start = i
    if dict_bytes[i : i + 2] == b"<<":
        depth = 0
        while i < n:
            if dict_bytes[i : i + 2] == b"<<": depth += 1; i += 2
            elif dict_bytes[i : i + 2] == b">>":
                depth -= 1; i += 2
                if depth == 0: return dict_bytes[start:i]
            else: i += 1
        return dict_bytes[start:]
    if dict_bytes[i : i + 1] == b"[":
        depth = 0
        while i < n:
            ch = dict_bytes[i : i + 1]
            if ch == b"[": depth += 1
            elif ch == b"]":
                depth -= 1
                if depth == 0: return dict_bytes[start : i + 1]
            i += 1
        return dict_bytes[start:]
    m_ref = re.match(rb"\d+\s+\d+\s+R\b", dict_bytes[i:])
    if m_ref: return dict_bytes[i : i + m_ref.end()]
    m_tok = re.match(rb"(?:/[^\s/<>\[\]()]+|[^\s/<>\[\]()]+)", dict_bytes[i:])
    return dict_bytes[i : i + m_tok.end()] if m_tok else None


def _inject_pdf_dict_keys(dict_bytes: bytes, additions: dict[bytes, bytes]) -> bytes:
    idx = dict_bytes.rfind(b">>")
    if idx < 0: return dict_bytes
    extra = b"".join(f" {k.decode('ascii')} ".encode("ascii") + v for k, v in additions.items())
    return dict_bytes[:idx] + extra + b" >>"


def _remap_pdf_refs_outside_strings(hdr: bytes, id_map: dict[int, int]) -> bytes:
    """Rewrite `N G R` indirect references outside PDF literal strings `(...)`."""
    out = bytearray()
    i, n = 0, len(hdr)
    while i < n:
        if hdr[i : i + 1] == b"(":
            start, depth = i, 1
            i += 1
            while i < n and depth > 0:
                if hdr[i : i + 1] == b"\\": i += 2; continue
                if hdr[i : i + 1] == b"(": depth += 1
                elif hdr[i : i + 1] == b")": depth -= 1
                i += 1
            out.extend(hdr[start:i])
        else:
            nxt_paren = hdr.find(b"(", i)
            end_seg = nxt_paren if nxt_paren >= 0 else n
            seg = hdr[i:end_seg]
            out.extend(_REF_RE.sub(lambda m: f"{id_map.get(int(m.group(1)), int(m.group(1)))} 0 R".encode("ascii"), seg))
            i = end_seg
    return bytes(out)


def merge_pdfs(pdf_paths: Sequence[str | Path], out_path: str | Path) -> dict[str, Any]:
    """Losslessly merge multiple single- or multi-page vector PDFs into one multi-page PDF pack."""
    if not pdf_paths:
        raise ValueError("merge_pdfs requires at least one input PDF")
    resolved_inputs = [Path(p).resolve() for p in pdf_paths]
    for p in resolved_inputs:
        if not p.is_file():
            raise FileNotFoundError(f"Input PDF for merge not found: {p}")

    # Object 1 = unified /Catalog, Object 2 = unified /Pages
    next_id = 3
    merged_objs: dict[int, tuple[bytes, bytes | None]] = {}
    merged_page_ids: list[int] = []

    for pdf_file in resolved_inputs:
        data = pdf_file.read_bytes()
        if not data[:16].lstrip().startswith(b"%PDF-"):
            raise ValueError(f"Invalid PDF header in {pdf_file}")
        objs = _scan_raw_pdf_objects(data)

        # Find Catalog object ID
        root_id: int | None = None
        for m_tr in re.finditer(rb"/Root\s+(\d+)\s+\d+\s+R\b", data):
            cand = int(m_tr.group(1))
            if cand in objs: root_id = cand
        if root_id is None:
            for oid, (hdr, _) in objs.items():
                if re.search(rb"/Type\s*/Catalog\b", hdr):
                    root_id = oid; break
        if root_id is None or root_id not in objs:
            raise ValueError(f"Could not locate PDF /Catalog in {pdf_file}")

        cat_hdr = objs[root_id][0]
        m_pages = re.search(rb"/Pages\s+(\d+)\s+\d+\s+R\b", cat_hdr)
        if m_pages is None:
            raise ValueError(f"PDF /Catalog missing /Pages reference in {pdf_file}")
        pages_root_id = int(m_pages.group(1))

        interior_pages_nodes: set[int] = set()
        leaf_pages: list[tuple[int, dict[bytes, bytes]]] = []

        def _walk_pages(node_id: int, inherited: dict[bytes, bytes], visited: set[int]) -> None:
            if node_id in visited or node_id not in objs: return
            visited.add(node_id)
            nhdr = objs[node_id][0]
            cur_inh = dict(inherited)
            for ikey in (b"/Resources", b"/MediaBox", b"/CropBox", b"/Rotate"):
                if (val := _extract_pdf_dict_entry(nhdr, ikey)) is not None:
                    cur_inh[ikey] = val
            if re.search(rb"/Type\s*/Pages\b", nhdr):
                interior_pages_nodes.add(node_id)
                kids_raw = _extract_pdf_dict_entry(nhdr, b"/Kids") or b""
                for km in _REF_RE.finditer(kids_raw):
                    _walk_pages(int(km.group(1)), cur_inh, visited)
            elif re.search(rb"/Type\s*/Page(?![A-Za-z])", nhdr):
                leaf_pages.append((node_id, cur_inh))

        _walk_pages(pages_root_id, {}, set())
        if not leaf_pages:
            for oid, (hdr, _) in sorted(objs.items()):
                if re.search(rb"/Type\s*/Page(?![A-Za-z])", hdr):
                    leaf_pages.append((oid, {}))
        if not leaf_pages:
            raise ValueError(f"No /Type /Page objects found in {pdf_file}")

        skip_ids = {root_id, *interior_pages_nodes}
        for oid, (hdr, st) in objs.items():
            if st is not None and re.search(rb"/Type\s*/(?:XRef|ObjStm)\b", hdr):
                skip_ids.add(oid)

        id_map: dict[int, int] = {}
        for oid in sorted(objs):
            if oid not in skip_ids:
                id_map[oid] = next_id
                next_id += 1

        leaf_inh_map = {pid: inh for pid, inh in leaf_pages}
        for old_id, new_id in id_map.items():
            hdr, st = objs[old_id]
            if old_id in leaf_inh_map:
                missing_inh = {k: v for k, v in leaf_inh_map[old_id].items() if _extract_pdf_dict_entry(hdr, k) is None}
                if missing_inh:
                    hdr = _inject_pdf_dict_keys(hdr, missing_inh)
            remapped = _remap_pdf_refs_outside_strings(hdr, id_map)
            if old_id in leaf_inh_map:
                if re.search(rb"/Parent\s+\d+\s+\d+\s+R\b", remapped):
                    remapped = re.sub(rb"/Parent\s+\d+\s+\d+\s+R\b", b"/Parent 2 0 R", remapped)
                else:
                    remapped = _inject_pdf_dict_keys(remapped, {b"/Parent": b"2 0 R"})
            if st is not None:
                if re.search(rb"/Length\s+\d+(?:\s+\d+\s+R)?\b", remapped):
                    remapped = re.sub(rb"/Length\s+\d+(?:\s+\d+\s+R)?\b", f"/Length {len(st)}".encode("ascii"), remapped, count=1)
                else:
                    remapped = _inject_pdf_dict_keys(remapped, {b"/Length": str(len(st)).encode("ascii")})
            merged_objs[new_id] = (remapped, st)

        for pid, _ in leaf_pages:
            if pid in id_map:
                merged_page_ids.append(id_map[pid])

    kids_str = " ".join(f"{pid} 0 R" for pid in merged_page_ids).encode("ascii")
    merged_objs[1] = (b"<< /Type /Catalog /Pages 2 0 R >>", None)
    merged_objs[2] = (b"<< /Type /Pages /Count " + str(len(merged_page_ids)).encode("ascii") + b" /Kids [ " + kids_str + b" ] >>", None)

    max_id = max(merged_objs)
    buf = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    offsets: dict[int, int] = {}
    for oid in range(1, max_id + 1):
        if oid not in merged_objs: continue
        offsets[oid] = len(buf)
        hdr, st = merged_objs[oid]
        buf.extend(f"{oid} 0 obj\n".encode("ascii"))
        buf.extend(hdr)
        if st is not None:
            buf.extend(b"\nstream\n")
            buf.extend(st)
            buf.extend(b"\nendstream")
        buf.extend(b"\nendobj\n")

    xref_offset = len(buf)
    buf.extend(f"xref\n0 {max_id + 1}\n".encode("ascii"))
    buf.extend(b"0000000000 65535 f \n")
    for oid in range(1, max_id + 1):
        if oid in offsets:
            buf.extend(f"{offsets[oid]:010d} 00000 n \n".encode("ascii"))
        else:
            buf.extend(b"0000000000 65535 f \n")
    buf.extend(f"trailer\n<< /Size {max_id + 1} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n".encode("ascii"))

    target = Path(out_path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(bytes(buf))
    chk = export.verify_pdf_file(target)
    if not chk["passed"]:
        raise RuntimeError(f"Merged PDF pack failed verification: {chk['summary']}")
    return {"path": str(target), "page_count": len(merged_page_ids), "source_count": len(resolved_inputs), "drawing_check": chk}


# ---------------------------------------------------------------------------
# STEP Auto-Import (.step / .stp -> <task_dir>/models/<stem>.SLDPRT|.SLDASM)
# ---------------------------------------------------------------------------

_SAFE_STEM_RE = re.compile(r"[^A-Za-z0-9_-]+")
_PLACEHOLDER_PROP_TOKENS: tuple[str, ...] = (
    "图样代号",
    "图样名称",
    "not specified",
    "未指定",
    "sw-material",
    "<none>",
)


def clean_prop_value(val: Any) -> str:
    """Strip quotes/whitespace and filter SolidWorks template placeholder strings (e.g. '“图样代号”', 'Material <not specified>')."""
    if val is None:
        return ""
    s = str(val).strip().strip("\"'“”‘’").strip()
    if not s:
        return ""
    low = s.lower()
    if any(tok in low for tok in _PLACEHOLDER_PROP_TOKENS):
        return ""
    return s


_MASS_NUM_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*(kg|g)?", re.IGNORECASE)


def _parse_mass_kg(val: Any) -> float | None:
    """Parse a positive mass value in kg from float or string ('0.209', '0.209 kg', '209 g')."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        fv = float(val)
        return fv if (math.isfinite(fv) and fv > 0.0) else None
    s = clean_prop_value(val)
    if not s:
        return None
    m = _MASS_NUM_RE.search(s)
    if m is None:
        return None
    fv = float(m.group(1))
    unit = (m.group(2) or "").lower()
    if unit == "g":
        fv *= 0.001
    return fv if (math.isfinite(fv) and fv > 0.0) else None


def _format_mass_kg_num(mass_kg: float | None, fallback_raw: Any = "") -> str:
    """Format mass in kg as a pure numeric string ('0.209') so GB BOM equations (={2}`Weight`/1) evaluate cleanly."""
    v = _parse_mass_kg(mass_kg)
    if v is None:
        v = _parse_mass_kg(fallback_raw)
    if v is None or v <= 0.0:
        return ""
    return f"{v:.3f}"


def _format_bom_weight_cell(mass_kg: float) -> str:
    """Format a positive BOM weight cell in kg (2 decimals when >= 0.01 kg, 3 decimals for tiny parts)."""
    return f"{mass_kg:.2f}" if mass_kg >= 0.01 else f"{mass_kg:.3f}"


def _set_bom_cell_text(tbl: Any, r: int, c: int, text: str) -> bool:
    """Write text into an ITableAnnotation cell across COM late-binding and test stubs."""
    sval = str(text)
    if callable(getattr(tbl, "SetCellText", None)):
        with suppress(Exception):
            tbl.SetCellText(int(r), int(c), sval)
            return True
    ole = getattr(tbl, "_oleobj_", None)
    if ole is not None:
        try:
            import pythoncom
            with suppress(Exception):
                dispid = ole.GetIDsOfNames("Text")
                ole.Invoke(dispid, 0, pythoncom.DISPATCH_PROPERTYPUT, 0, int(r), int(c), sval)
                return True
            with suppress(Exception):
                dispid2 = ole.GetIDsOfNames("Text2")
                ole.Invoke(dispid2, 0, pythoncom.DISPATCH_PROPERTYPUT, 0, int(r), int(c), False, sval)
                return True
        except Exception:
            pass
    return False


def placeholder_replacement(key_name: str, raw_val: str, code_val: str, title_val: str, mat_val: str) -> str | None:
    """Return exact replacement ONLY for code/title/material template placeholders; never touch other fields (校核/审核/版本/etc.)."""
    if not raw_val or clean_prop_value(raw_val):
        return None
    kl, vl = str(key_name or "").strip().lower(), str(raw_val or "").strip().lower()
    if any(t in vl for t in ("图样代号",)) or (kl in ("代号", "图号", "图样代号", "partno", "drawingno", "number") and any(t in vl for t in _PLACEHOLDER_PROP_TOKENS)):
        return code_val or None
    if any(t in vl for t in ("图样名称",)) or (kl in ("名称", "图名", "图样名称", "description", "title") and any(t in vl for t in _PLACEHOLDER_PROP_TOKENS)):
        return title_val or None
    if any(t in vl for t in ("not specified", "未指定", "sw-material")) or kl in ("材料", "material"):
        return mat_val or None
    return None


def _set_doc_and_config_props(doc: Any, props: dict[str, Any], cfg_name: str = "") -> None:
    """Write custom properties (using DeleteAndAdd=1) to file-level ('') and all configurations so $PRPSHEET and BOM resolve cleanly."""
    if doc is None or not props:
        return
    ext = None
    with suppress(Exception): ext = get_val(doc, "Extension")
    if ext is None:
        return
    cfgs = [""]
    if cfg_name:
        cfgs.append(str(cfg_name))
    with suppress(Exception):
        for c in to_list(get_val(doc, "GetConfigurationNames")):
            if (cs := str(c or "").strip()): cfgs.append(cs)
    with suppress(Exception):
        ac = str(get_val(get_val(get_val(doc, "ConfigurationManager"), "ActiveConfiguration"), "Name") or "").strip()
        if ac: cfgs.append(ac)

    title_val = str(props.get("名称") or props.get("Title") or "")
    code_val = str(props.get("代号") or props.get("DrawingNo") or "")
    mat_val = str(props.get("材料") or props.get("Material") or "")

    for c in dict.fromkeys(cfgs):
        with suppress(Exception):
            cpm = ext.CustomPropertyManager(c)
            if cpm is None:
                continue
            with suppress(Exception):
                for ek in [str(n) for n in to_list(get_val(cpm, "GetNames"))]:
                    cur_v = ""
                    with suppress(Exception): cur_v = str(call_method(cpm, "Get", ek) or "")
                    rep = placeholder_replacement(ek, cur_v, code_val, title_val, mat_val)
                    if rep:
                        with suppress(Exception): call_method(cpm, "Delete2", ek)
                        call_method(cpm, "Add3", ek, com_safe.SW_CUSTOM_INFO_TEXT, rep, 1)
            for k, v in props.items():
                sval = "" if v is None else str(v)
                res = call_method(cpm, "Add3", str(k), com_safe.SW_CUSTOM_INFO_TEXT, sval, 1)
                if res not in (0, None, True):
                    with suppress(Exception): call_method(cpm, "Delete2", str(k))
                    call_method(cpm, "Add3", str(k), com_safe.SW_CUSTOM_INFO_TEXT, sval, com_safe.SW_CUSTOM_PROP_REPLACE)


def cluster_projected_circle_arcs(
    raw_arcs: Sequence[tuple[float, float, float, float, Any]],
) -> list[tuple[float, float, float, Any, bool]]:
    """Group full circles and split AP214 STEP semicircular arcs (combined span >= 1.85*pi) while rejecting partial corner fillets."""
    clusters: dict[tuple[int, int, int], list[tuple[float, float, float, float, Any]]] = {}
    for cx_s, cy_s, diam_mm, span_rad, ed in raw_arcs:
        key = (int(round((cx_s / MM) * 10.0)), int(round((cy_s / MM) * 10.0)), int(round(diam_mm * 50.0)))
        clusters.setdefault(key, []).append((cx_s, cy_s, diam_mm, span_rad, ed))
    out: list[tuple[float, float, float, Any, bool]] = []
    for items in clusters.values():
        max_single = max(it[3] for it in items)
        total_span = sum(it[3] for it in items)
        if abs(max_single - 2.0 * math.pi) <= 0.1 or total_span >= 1.85 * math.pi:
            best = max(items, key=lambda it: it[3])
            is_split = max_single < 1.9 * math.pi
            out.append((best[0], best[1], best[2], best[4], is_split))
    return out


def sanitize_stem(raw_stem: str) -> str:
    clean = _SAFE_STEM_RE.sub("_", str(raw_stem or "").strip()).strip("_")
    return (clean[:48] if clean and clean.isascii() else "imported_model") or "imported_model"


def import_step_to_native(sw_app: Any, step_path: str | Path, models_dir: str | Path) -> dict[str, Any]:
    """Silently import an external .STEP/.STP file via LoadFile4 (with OpenDoc6 fallback) and save native .SLDPRT/.SLDASM."""
    abs_step = Path(step_path).resolve()
    if not abs_step.is_file():
        raise FileNotFoundError(f"STEP file not found: {abs_step}")
    mdir = Path(models_dir).resolve()
    mdir.mkdir(parents=True, exist_ok=True)
    stem = abs_step.stem if abs_step.stem.isascii() else sanitize_stem(abs_step.stem)

    # Temporarily force default templates + disable 3D Interconnect virtual links so multi-part STEP imports silently
    saved_toggles: list[tuple[int, bool]] = []
    saved_strs: list[tuple[int, str]] = []
    for t_key, target_val in (
        (com_safe.SW_PREF_TOGGLE_ALWAYS_USE_DEFAULT_TEMPLATES, True),
        (com_safe.SW_PREF_TOGGLE_ENABLE_3D_INTERCONNECT, False),
    ):
        with suppress(Exception):
            cur = bool(call_method(sw_app, "GetUserPreferenceToggle", t_key))
            if cur != target_val:
                call_method(sw_app, "SetUserPreferenceToggle", t_key, target_val)
                saved_toggles.append((t_key, cur))
    for s_key, kind in (
        (com_safe.SW_PREF_STR_DEFAULT_TEMPLATE_PART, "part"),
        (com_safe.SW_PREF_STR_DEFAULT_TEMPLATE_ASSEMBLY, "assembly"),
    ):
        with suppress(Exception):
            cur_s = str(call_method(sw_app, "GetUserPreferenceStringValue", s_key) or "").strip()
            if not cur_s or not os.path.isfile(cur_s):
                resolved_tpl = compat.resolve_default_template(sw_app, kind)
                if resolved_tpl and os.path.isfile(resolved_tpl):
                    call_method(sw_app, "SetUserPreferenceStringValue", s_key, resolved_tpl)
                    saved_strs.append((s_key, cur_s))

    with suppress(Exception):
        call_method(sw_app, "SetCurrentWorkingDirectory", str(mdir))

    doc = None
    try:
        import_data = None
        with suppress(Exception):
            import_data = call_method(sw_app, "GetImportFileData", str(abs_step))
            if import_data is not None:
                with suppress(Exception): import_data.MapConfigurationData = True
        for arg_str in ("r", ""):
            err = byref_i4(0)
            with suppress(Exception):
                doc = call_method(sw_app, "LoadFile4", str(abs_step), arg_str, import_data if import_data is not None else empty_dispatch(), err)
            if doc is not None: break

        if doc is None:
            head_txt = abs_step.read_bytes()[:65536].decode("latin-1", errors="ignore")
            guess_type = com_safe.SW_DOC_ASSEMBLY if "NEXT_ASSEMBLY_USAGE_OCCURRENCE" in head_txt else com_safe.SW_DOC_PART
            err, warn = byref_i4(0), byref_i4(0)
            doc = call_method(sw_app, "OpenDoc6", str(abs_step), guess_type, com_safe.SW_OPEN_SILENT, "", err, warn)
    finally:
        for s_key, prev_s in reversed(saved_strs):
            with suppress(Exception): call_method(sw_app, "SetUserPreferenceStringValue", s_key, prev_s)
        for t_key, prev_b in reversed(saved_toggles):
            with suppress(Exception): call_method(sw_app, "SetUserPreferenceToggle", t_key, prev_b)

    if doc is None:
        raise RuntimeError(f"SolidWorks LoadFile4 / OpenDoc6 failed to import STEP file: {abs_step}")

    dtype = com_safe.SW_DOC_PART
    with suppress(Exception): dtype = int(get_val(doc, "GetType") or com_safe.SW_DOC_PART)
    is_asm = dtype == com_safe.SW_DOC_ASSEMBLY
    native_ext = ".SLDASM" if is_asm else ".SLDPRT"
    native_path = mdir / f"{stem}{native_ext}"

    with suppress(Exception): call_method(doc, "ForceRebuild3", True)
    saved_components: list[str] = []
    # Save virtual/unsaved/temp-cached child components into models_dir (leaf parts first, then sub-assemblies)
    if is_asm:
        mdir_norm = norm_path(mdir)
        mdir_prefix = mdir_norm + os.sep
        tmp_prefix = norm_path(tempfile.gettempdir()) + os.sep
        raw_comps: list[tuple[int, int, Any]] = []
        with suppress(Exception):
            for idx, comp in enumerate(to_list(call_method(doc, "GetComponents", False)), 1):
                sup = False
                with suppress(Exception): sup = bool(get_val(comp, "IsSuppressed"))
                if sup: continue
                cdoc = None
                with suppress(Exception): cdoc = get_val(comp, "GetModelDoc2")
                ctype = com_safe.SW_DOC_PART
                if cdoc is not None:
                    with suppress(Exception): ctype = int(get_val(cdoc, "GetType") or com_safe.SW_DOC_PART)
                # Process leaf parts (0) before sub-assemblies (1)
                raw_comps.append((1 if ctype == com_safe.SW_DOC_ASSEMBLY else 0, idx, comp))
        raw_comps.sort(key=lambda it: (it[0], it[1]))

        saved_by_doc_key: dict[str, str] = {}
        used_targets: set[str] = {norm_path(native_path)}
        for _, idx, comp in raw_comps:
            with suppress(Exception):
                cpath = str(get_val(comp, "GetPathName") or "")
                is_virtual = False
                with suppress(Exception): is_virtual = bool(get_val(comp, "IsVirtual"))
                cp_norm = norm_path(cpath) if cpath else ""
                in_mdir = bool(cp_norm) and (cp_norm == mdir_norm or cp_norm.startswith(mdir_prefix))
                in_os_temp = bool(cp_norm) and cp_norm.startswith(tmp_prefix) and not in_mdir
                if cpath and os.path.isfile(cpath) and not is_virtual and not in_os_temp:
                    if cp_norm not in saved_components:
                        saved_components.append(str(Path(cpath).resolve()))
                    continue

                cdoc = get_val(comp, "GetModelDoc2")
                if cdoc is None and not is_virtual:
                    continue
                raw_title = ""
                if cdoc is not None:
                    with suppress(Exception): raw_title = str(get_val(cdoc, "GetTitle") or "").strip()
                if not raw_title:
                    with suppress(Exception): raw_title = str(get_val(comp, "Name2") or "").split("/")[0].split("-")[0].strip()
                doc_key = cp_norm or (f"title:{raw_title.lower()}" if raw_title else f"comp:{idx}")
                if doc_key in saved_by_doc_key:
                    continue

                ctype = com_safe.SW_DOC_PART
                if cdoc is not None:
                    with suppress(Exception): ctype = int(get_val(cdoc, "GetType") or com_safe.SW_DOC_PART)
                c_ext = ".SLDASM" if ctype == com_safe.SW_DOC_ASSEMBLY else ".SLDPRT"
                base_stem = sanitize_stem(Path(raw_title or f"part_{idx}").stem.split("^")[0])
                cand_stem = base_stem
                suffix_n = 2
                while norm_path(mdir / f"{cand_stem}{c_ext}") in used_targets:
                    cand_stem = f"{base_stem[:42]}_{suffix_n}"
                    suffix_n += 1
                c_target = mdir / f"{cand_stem}{c_ext}"
                used_targets.add(norm_path(c_target))

                c_saved: str | None = None
                if is_virtual:
                    with suppress(Exception):
                        if bool(call_method(comp, "SaveVirtualComponent", str(c_target))) and c_target.is_file():
                            c_saved = str(c_target.resolve())
                if c_saved is None and cdoc is not None:
                    c_saved = com_safe.save_as(cdoc, c_target, options=com_safe.SW_SAVE_OPT_SILENT, sw_app=sw_app)
                if c_saved:
                    saved_by_doc_key[doc_key] = c_saved
                    saved_components.append(c_saved)

    saved = com_safe.save_as(doc, native_path, options=com_safe.SW_SAVE_OPT_SILENT, sw_app=sw_app)
    com_safe.park_saved_doc(sw_app, doc, saved, close=True, visible=True)
    return {
        "native_path": saved,
        "kind": "assembly" if is_asm else "part",
        "imported_from_step": True,
        "component_paths": saved_components,
    }


# ---------------------------------------------------------------------------
# DrawingBuilder: High-level 2D Drawing Primitives & Smart Annotations
# ---------------------------------------------------------------------------

def _view_outline_mm(view: Any) -> list[float] | None:
    with suppress(Exception):
        raw = [float(v) / MM for v in to_list(get_val(view, "GetOutline"))]
        if len(raw) == 4 and all(math.isfinite(x) for x in raw):
            return raw
    return None


def _view_pos_mm(view: Any) -> tuple[float, float] | None:
    with suppress(Exception):
        raw = [float(v) / MM for v in to_list(get_val(view, "Position"))]
        if len(raw) >= 2:
            return (raw[0], raw[1])
    return None


def _shift_view_box_center_mm(view: Any, target_cx_mm: float | None, target_cy_mm: float | None) -> None:
    out = _view_outline_mm(view)
    pos = _view_pos_mm(view)
    if out is None or pos is None: return
    cur_cx, cur_cy = (out[0] + out[2]) * 0.5, (out[1] + out[3]) * 0.5
    nx = pos[0] + (target_cx_mm - cur_cx) if target_cx_mm is not None else pos[0]
    ny = pos[1] + (target_cy_mm - cur_cy) if target_cy_mm is not None else pos[1]
    view.Position = variant_r8_array([nx * MM, ny * MM])


def _xf_model_to_sheet_m(xf_arr: Sequence[float], pt_m: Sequence[float]) -> tuple[float, float, float]:
    """Apply SolidWorks IView::ModelToViewTransform (16-double row-vector + scale) to a model point in meters."""
    s = float(xf_arr[12]) if len(xf_arr) > 12 and abs(float(xf_arr[12])) > 1e-12 else 1.0
    x = s * (pt_m[0] * xf_arr[0] + pt_m[1] * xf_arr[3] + pt_m[2] * xf_arr[6]) + xf_arr[9]
    y = s * (pt_m[0] * xf_arr[1] + pt_m[1] * xf_arr[4] + pt_m[2] * xf_arr[7]) + xf_arr[10]
    z = s * (pt_m[0] * xf_arr[2] + pt_m[1] * xf_arr[5] + pt_m[2] * xf_arr[8]) + xf_arr[11]
    return (x, y, z)


def _xf_vec_to_sheet(xf_arr: Sequence[float], vec: Sequence[float]) -> tuple[float, float, float]:
    vx = vec[0] * xf_arr[0] + vec[1] * xf_arr[3] + vec[2] * xf_arr[6]
    vy = vec[0] * xf_arr[1] + vec[1] * xf_arr[4] + vec[2] * xf_arr[7]
    vz = vec[0] * xf_arr[2] + vec[1] * xf_arr[5] + vec[2] * xf_arr[8]
    ln = math.sqrt(vx * vx + vy * vy + vz * vz) or 1.0
    return (vx / ln, vy / ln, vz / ln)


class DrawingBuilder:
    """High-level SolidWorks 2021-2026 2D engineering drawing builder (always visible=True)."""

    def __init__(self, sw_app: Any, doc: Any = None) -> None:
        self.sw_app = sw_app
        self.doc = doc
        self.sheet_size = "A3"
        self.standard = "gb"
        self.first_angle = True
        self.scale_pair: tuple[int, int] = (1, 1)
        self.views: dict[str, Any] = {}
        self.bom_table: Any = None
        self._slddrt_path: str | None = None
        self._custom_template: str | None = None
        self._saved_path: str | None = None
        self._synced_comp_stems: list[str] = []
        self._synced_comp_masses_kg: dict[str, float] = {}
        self._synced_tb_meta: dict[str, str] = {}

    def __enter__(self) -> "DrawingBuilder":
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        self.close()

    def close(self) -> None:
        """Park (if saved on disk) or close the active DrawingDoc without leaking open handles."""
        if self.doc is None:
            return
        doc = self.doc
        self.doc = None
        cur_path = self._saved_path or ""
        if not cur_path:
            with suppress(Exception):
                cur_path = str(get_val(doc, "GetPathName") or "")
        if cur_path and os.path.isfile(cur_path):
            com_safe.park_saved_doc(self.sw_app, doc, cur_path, close=True, visible=True)
        else:
            com_safe.close_doc(self.sw_app, doc)

    def new_drawing(
        self,
        sheet_size: str = "A3",
        standard: str = "gb",
        scale: str | tuple[int, int] = (1, 1),
        projection: str | None = None,
        custom_template: str | Path | None = None,
    ) -> Any:
        sz = str(sheet_size or "A3").strip().upper()
        if sz not in SHEET_SPECS_MM: sz = "A3"
        self.sheet_size = sz
        self.standard = str(standard or "gb").strip().lower()
        _, self.first_angle = resolve_projection(self.standard, projection)
        self.scale_pair = parse_scale_ratio(scale)
        self._custom_template = str(custom_template) if custom_template else None

        w_mm, h_mm, paper_enum = SHEET_SPECS_MM[sz]
        drwdot, slddrt = compat.resolve_drawing_template_and_format(
            self.sw_app, sheet_size=sz, standard=self.standard, custom_template=custom_template
        )
        self._slddrt_path = slddrt
        # Ensure DrawingDoc visibility is strictly True
        with suppress(Exception):
            call_method(self.sw_app, "DocumentVisible", True, com_safe.SW_DOC_DRAWING)
        doc = call_method(self.sw_app, "NewDocument", drwdot, int(paper_enum), w_mm * MM, h_mm * MM)
        if doc is None:
            raise RuntimeError(f"NewDocument returned None for drawing template: {drwdot}")
        self.doc = doc
        self.views.clear()
        self.bom_table = None
        self._saved_path = None
        self._synced_comp_stems.clear()
        self._synced_comp_masses_kg.clear()
        self._synced_tb_meta.clear()
        with suppress(Exception):
            call_method(doc, "SetUserPreferenceIntegerValue", com_safe.SW_PREF_INT_UNITS_LINEAR, com_safe.SW_LENGTH_UNIT_MM)
        self.configure_sheet(sz, self.scale_pair, first_angle=self.first_angle, drwdot_used=drwdot)
        return doc

    def _require_doc(self) -> Any:
        if self.doc is None:
            raise RuntimeError("No active DrawingDoc; call new_drawing() first")
        return self.doc

    def configure_sheet(
        self,
        sheet_size: str,
        scale: str | tuple[int, int],
        first_angle: bool | None = None,
        drwdot_used: str | None = None,
    ) -> None:
        doc = self._require_doc()
        sz = str(sheet_size).strip().upper()
        w_mm, h_mm, paper_enum = SHEET_SPECS_MM[sz]
        sc_num, sc_den = parse_scale_ratio(scale)
        if first_angle is not None:
            self.first_angle = bool(first_angle)
        self.sheet_size, self.scale_pair = sz, (sc_num, sc_den)

        with suppress(Exception):
            call_method(
                doc,
                "SetUserPreferenceIntegerValue",
                com_safe.SW_PREF_INT_DRAWING_PROJECTION_TYPE,
                com_safe.SW_FIRST_ANGLE_PROJECTION if self.first_angle else com_safe.SW_THIRD_ANGLE_PROJECTION,
            )

        sheet = get_val(doc, "GetCurrentSheet")
        sname = str(get_val(sheet, "GetName") or "Sheet1") if sheet is not None else "Sheet1"
        _, slddrt = compat.resolve_drawing_template_and_format(
            self.sw_app, sheet_size=sz, standard=self.standard, custom_template=self._custom_template
        )
        self._slddrt_path = slddrt

        # Check if newly opened .drwdot already matches exact target sheet dimensions & standard
        already_matching_drwdot = False
        if drwdot_used and sheet is not None:
            stem_low = Path(drwdot_used).stem.lower()
            sprops = [float(x) for x in to_list(get_val(sheet, "GetProperties2"))]
            if (
                stem_low == f"{self.standard}_{sz.lower()}"
                and len(sprops) >= 7
                and abs(sprops[5] / MM - w_mm) <= 3.0
                and abs(sprops[6] / MM - h_mm) <= 3.0
            ):
                already_matching_drwdot = True
                with suppress(Exception):
                    call_method(sheet, "SetProperties2", int(round(sprops[0])), int(round(sprops[1])), float(sc_num), float(sc_den), bool(self.first_angle), sprops[5], sprops[6], True)
                    call_method(sheet, "SetScale", float(sc_num), float(sc_den), False, False)

        if not already_matching_drwdot:
            tpl_in = com_safe.SW_TEMPLATE_CUSTOM if slddrt else com_safe.SW_TEMPLATE_NONE
            ok = False
            with suppress(Exception):
                ok = bool(
                    call_method(
                        doc, "SetupSheet5", sname, int(paper_enum), int(tpl_in),
                        float(sc_num), float(sc_den), bool(self.first_angle),
                        slddrt or "", w_mm * MM, h_mm * MM, "Default", True,
                    )
                )
            if not ok and sheet is not None:
                with suppress(Exception):
                    if slddrt: call_method(sheet, "SetTemplateName", slddrt); call_method(sheet, "ReloadTemplate", False)
                    call_method(sheet, "SetProperties2", int(paper_enum), int(tpl_in), float(sc_num), float(sc_den), bool(self.first_angle), w_mm * MM, h_mm * MM, True)
            if sheet is not None:
                with suppress(Exception):
                    call_method(sheet, "SetScale", float(sc_num), float(sc_den), False, False)

        # Propagate scale to existing views during reflow (keep pictorial iso at ISO_VIEW_SCALE_RATIO in multi-view layouts)
        ratio = sc_num / sc_den
        for key, v in self.views.items():
            if key == "detail" or key.startswith("detail_"): continue
            v_ratio = ratio * ISO_VIEW_SCALE_RATIO if (key == "iso" and len(self.views) >= 2) else ratio
            with suppress(Exception):
                v.ScaleDecimal = float(v_ratio)
        with suppress(Exception):
            call_method(doc, "ForceRebuild3", False)

    def _resolve_view_ref(self, ref: Any) -> Any | None:
        """Resolve a view COM object or slot alias ('main'/'front', 'side'/'left'/'right', etc.)."""
        if ref is None:
            return None
        if not isinstance(ref, str):
            return ref
        key = ref.strip()
        low = key.lower()
        for cand in (
            key,
            low,
            *(("front", "main") if low in ("main", "front") else ()),
            *(("side", "left", "right") if low in ("side", "left", "right") else ()),
            *(("iso", "isometric") if low in ("iso", "isometric") else ()),
        ):
            if cand in self.views:
                return self.views[cand]
        return next((v for k, v in self.views.items() if k != "iso"), None) or next(iter(self.views.values()), None)

    def _resolve_view_name(self, model_doc: Any, view_key: str) -> str:
        avail = [str(n) for n in to_list(get_val(model_doc, "GetModelViewNames"))]
        with suppress(Exception):
            return render.resolve_standard_view_from_names(avail, view_key)
        vk = "iso" if str(view_key).strip().lower() == "isometric" else str(view_key).strip().lower()
        cands = render.STANDARD_VIEW_CANDIDATES.get(vk, ["*Front"])
        return cands[0]

    def place_model_view(
        self,
        model_path: str | Path,
        view_key: str,
        x_mm: float,
        y_mm: float,
        slot_name: str | None = None,
        display_mode: int = com_safe.SW_DISPLAY_HIDDEN_GREYED,
        rotate_rad: float = 0.0,
        model_doc: Any = None,
    ) -> Any:
        doc = self._require_doc()
        abs_model = str(Path(model_path).resolve())
        if not os.path.isfile(abs_model):
            raise FileNotFoundError(f"3D model file not found: {abs_model}")
        raw_vk = str(view_key).strip()
        norm_vk = "iso" if raw_vk.lower() == "isometric" else raw_vk.lower()
        vname = raw_vk if raw_vk.startswith("*") else (
            self._resolve_view_name(model_doc, norm_vk) if model_doc is not None else render.STANDARD_VIEW_CANDIDATES.get(norm_vk, ["*Front"])[0]
        )
        view = call_method(doc, "CreateDrawViewFromModelView3", abs_model, vname, float(x_mm) * MM, float(y_mm) * MM, 0.0)
        if view is None and not raw_vk.startswith("*"):
            for cand in render.STANDARD_VIEW_CANDIDATES.get(norm_vk, []):
                if cand == vname: continue
                view = call_method(doc, "CreateDrawViewFromModelView3", abs_model, cand, float(x_mm) * MM, float(y_mm) * MM, 0.0)
                if view is not None: break
        if view is None:
            raise RuntimeError(f"CreateDrawViewFromModelView3 returned None for {Path(abs_model).name} view={view_key!r}")
        if abs(rotate_rad) > 1e-6:
            with suppress(Exception): view.Angle = float(rotate_rad)
        self._apply_view_display_mode(view, display_mode)
        eff_slot = slot_name or norm_vk
        with suppress(Exception):
            v_ratio = float(self.scale_pair[0] / self.scale_pair[1])
            if eff_slot == "iso" and len(self.views) >= 1:
                v_ratio *= ISO_VIEW_SCALE_RATIO
            view.ScaleDecimal = v_ratio
        self.views[eff_slot] = view
        return view

    def place_unfolded_view(
        self,
        parent_view: Any,
        x_mm: float,
        y_mm: float,
        slot_name: str | None = None,
        display_mode: int = com_safe.SW_DISPLAY_HIDDEN_GREYED,
    ) -> Any:
        doc = self._require_doc()
        resolved_parent = self._resolve_view_ref(parent_view)
        if resolved_parent is None:
            raise ValueError(f"Parent view {parent_view!r} not found in DrawingBuilder")
        pname = str(get_val(resolved_parent, "GetName2") or "")
        eff_slot = slot_name or f"unfolded_{len(self.views) + 1}"
        call_method(doc, "ClearSelection2", True)
        call_method(get_val(doc, "Extension"), "SelectByID2", pname, "DRAWINGVIEW", 0.0, 0.0, 0.0, False, 0, empty_dispatch(), 0)
        view = call_method(doc, "CreateUnfoldedViewAt3", float(x_mm) * MM, float(y_mm) * MM, 0.0, False)
        call_method(doc, "ClearSelection2", True)
        if view is None:
            raise RuntimeError(f"CreateUnfoldedViewAt3 returned None for slot={eff_slot!r} from parent={pname!r}")
        self._apply_view_display_mode(view, display_mode)
        self.views[eff_slot] = view
        return view

    def _apply_view_display_mode(self, view: Any, mode: int) -> None:
        applied = False
        for mname, args in (
            ("SetDisplayMode3", (False, int(mode), False, True)),
            ("SetDisplayMode2", (int(mode), False, True)),
            ("SetDisplayMode", (int(mode),)),
        ):
            with suppress(Exception):
                call_method(view, mname, *args)
                applied = True
                break
        if not applied:
            with suppress(Exception): view.SetDisplayMode(int(mode))

    def add_section_view(
        self,
        parent_slot: str | Any = "main",
        orientation: str = "horizontal",
        offset_mm: float = 0.0,
        label: str = "A",
        place_xy_mm: tuple[float, float] | None = None,
        slot_name: str | None = None,
    ) -> Any | None:
        doc = self._require_doc()
        parent = self._resolve_view_ref(parent_slot)
        if parent is None: return None
        pname = str(get_val(parent, "GetName2") or "")
        out = _view_outline_mm(parent)
        pos = _view_pos_mm(parent)
        sc = float(get_val(parent, "ScaleDecimal") or (self.scale_pair[0] / self.scale_pair[1]))
        if out is None or pos is None or sc <= 0: return None
        # View sketch space coordinates are in model meters relative to view Position
        cx_v = ((out[0] + out[2]) * 0.5 - pos[0]) / sc
        cy_v = ((out[1] + out[3]) * 0.5 - pos[1]) / sc
        hw = ((out[2] - out[0]) * 0.62) / sc
        hh = ((out[3] - out[1]) * 0.62) / sc
        call_method(doc, "ClearSelection2", True)
        with suppress(Exception): call_method(doc, "ActivateView", pname)
        sm = get_val(doc, "SketchManager")
        seg = None
        with suppress(Exception): sm.AddToDB = True
        try:
            if str(orientation).strip().lower().startswith("v"):
                x_cut = (cx_v + float(offset_mm)) * MM
                seg = call_method(sm, "CreateLine", x_cut, (cy_v - hh) * MM, 0.0, x_cut, (cy_v + hh) * MM, 0.0)
                default_xy = (out[2] + (out[2] - out[0]) * 0.75 + 24.0, (out[1] + out[3]) * 0.5)
            else:
                y_cut = (cy_v + float(offset_mm)) * MM
                seg = call_method(sm, "CreateLine", (cx_v - hw) * MM, y_cut, 0.0, (cx_v + hw) * MM, y_cut, 0.0)
                default_xy = ((out[0] + out[2]) * 0.5, out[1] - (out[3] - out[1]) * 0.75 - 24.0)
        finally:
            with suppress(Exception): sm.AddToDB = False
        if seg is None: return None
        with suppress(Exception): call_method(seg, "Select4", False, empty_dispatch())
        px, py = place_xy_mm if place_xy_mm is not None else default_xy
        opts = com_safe.SW_SECTION_SCALE_WITH_MODEL
        sec_view = None
        with suppress(Exception):
            sec_view = call_method(doc, "CreateSectionViewAt5", px * MM, py * MM, 0.0, str(label or "A"), opts, empty_dispatch(), 0.0)
        if sec_view is None:
            with suppress(Exception):
                sec_view = call_method(doc, "CreateSectionViewAt4", px * MM, py * MM, 0.0, str(label or "A"), opts, empty_dispatch())
        call_method(doc, "ClearSelection2", True)
        if sec_view is not None:
            self._apply_view_display_mode(sec_view, com_safe.SW_DISPLAY_HIDDEN_GREYED)
            eff_slot = slot_name or ("section" if "section" not in self.views else f"section_{str(label or len(self.views) + 1).lower()}")
            self.views[eff_slot] = sec_view
        return sec_view

    def add_detail_view(
        self,
        parent_slot: str | Any = "main",
        center_uv_mm: Sequence[float] = (0.0, 0.0),
        radius_mm: float = 12.0,
        scale_factor: float = 2.0,
        label: str = "B",
        place_xy_mm: tuple[float, float] | None = None,
        slot_name: str | None = None,
    ) -> Any | None:
        doc = self._require_doc()
        parent = self._resolve_view_ref(parent_slot)
        if parent is None: return None
        pname = str(get_val(parent, "GetName2") or "")
        out = _view_outline_mm(parent)
        pos = _view_pos_mm(parent)
        sc = float(get_val(parent, "ScaleDecimal") or (self.scale_pair[0] / self.scale_pair[1]))
        if out is None or pos is None or sc <= 0: return None
        cx_v = ((out[0] + out[2]) * 0.5 - pos[0]) / sc + float(center_uv_mm[0])
        cy_v = ((out[1] + out[3]) * 0.5 - pos[1]) / sc + float(center_uv_mm[1])
        call_method(doc, "ClearSelection2", True)
        with suppress(Exception): call_method(doc, "ActivateView", pname)
        sm = get_val(doc, "SketchManager")
        with suppress(Exception): sm.AddToDB = True
        try:
            circ = call_method(sm, "CreateCircleByRadius", cx_v * MM, cy_v * MM, 0.0, max(2.0, float(radius_mm)) * MM)
        finally:
            with suppress(Exception): sm.AddToDB = False
        if circ is None: return None
        with suppress(Exception): call_method(circ, "Select4", False, empty_dispatch())
        px, py = place_xy_mm if place_xy_mm is not None else (out[2] + 45.0, out[1] + 25.0)
        d_num, d_den = parse_scale_ratio((self.scale_pair[0] * max(1.5, float(scale_factor)), self.scale_pair[1]))
        det_view = None
        with suppress(Exception):
            det_view = call_method(doc, "CreateDetailViewAt4", px * MM, py * MM, 0.0, 0, float(d_num), float(d_den), str(label or "B"), 0, True, False, False, 1)
        if det_view is None:
            with suppress(Exception):
                det_view = call_method(doc, "CreateDetailViewAt3", px * MM, py * MM, 0.0, 0, float(d_num), float(d_den), str(label or "B"), 0, True)
        call_method(doc, "ClearSelection2", True)
        if det_view is not None:
            self._apply_view_display_mode(det_view, com_safe.SW_DISPLAY_HIDDEN_GREYED)
            eff_slot = slot_name or ("detail" if "detail" not in self.views else f"detail_{str(label or len(self.views) + 1).lower()}")
            self.views[eff_slot] = det_view
        return det_view

    def insert_centerlines_and_marks(self) -> None:
        doc = self._require_doc()
        ext = get_val(doc, "Extension")
        cm_types = com_safe.SW_CENTERMARK_HOLE | com_safe.SW_CENTERMARK_SLOTS
        cm_opts = com_safe.SW_CENTERMARK_LINEAR_LINES | com_safe.SW_CENTERMARK_CIRCULAR_LINES
        for key, v in self.views.items():
            if key == "iso": continue
            with suppress(Exception):
                call_method(v, "AutoInsertCenterMarks2", cm_types, cm_opts, True, True, True, 0.002, 0.001, True, True, 0.0)
            with suppress(Exception):
                call_method(v, "AutoInsertCenterMarks", cm_types, cm_opts, True, True, True, 0.002, True, True, 0.0)
            vname = str(get_val(v, "GetName2") or "")
            if vname:
                with suppress(Exception):
                    call_method(doc, "ClearSelection2", True)
                    if bool(call_method(ext, "SelectByID2", vname, "DRAWINGVIEW", 0.0, 0.0, 0.0, False, 0, empty_dispatch(), 0)):
                        try: call_method(doc, "InsertCenterLine2")
                        except Exception: call_method(doc, "InsertCenterLine")
        with suppress(Exception): call_method(doc, "ClearSelection2", True)

    def _refresh_drawing_live(self, top_only: bool = True) -> None:
        """Evaluate BOM equations / linked custom properties and repaint live SolidWorks GUI."""
        doc = self._require_doc()
        with suppress(Exception): call_method(doc, "EditRebuild3")
        with suppress(Exception): call_method(doc, "ForceRebuild3", bool(top_only))
        with suppress(Exception): call_method(doc, "GraphicsRedraw2")

    def _choose_balloon_layout(self, main_v: Any, requested: int | None = None) -> int:
        """Prefer TOP perimeter balloons (clear of bottom width & left height dims); use RIGHT if top border is tight."""
        if requested is not None:
            return int(requested)
        _, h_mm, _ = SHEET_SPECS_MM[self.sheet_size]
        out = _view_outline_mm(main_v)
        if out is not None and (h_mm - 15.0 - out[3]) < 18.0:
            return com_safe.SW_BALLOON_LAYOUT_RIGHT
        return com_safe.SW_BALLOON_LAYOUT_TOP

    def insert_bom_and_balloons(
        self,
        model_doc: Any = None,
        balloon_layout: int | None = None,
    ) -> tuple[Any, int]:
        doc = self._require_doc()
        main_v = self._resolve_view_ref("main")
        if main_v is None: return None, 0
        # Ensure child part custom properties (代号/名称/Material/numeric Weight) are synced BEFORE BOM creation
        # so the live SOLIDWORKS GUI never flashes template placeholders or 0.00 weights.
        if model_doc is not None and not self._synced_comp_masses_kg:
            with suppress(Exception):
                m_stem = Path(str(get_val(model_doc, "GetPathName") or get_val(model_doc, "GetTitle") or "assembly")).stem
                self.sync_model_and_component_properties(stem=m_stem, is_assembly=True, model_doc=model_doc)

        w_mm, _, _ = SHEET_SPECS_MM[self.sheet_size]
        bom_tpl = ""
        with suppress(Exception):
            bom_tpl = compat.resolve_bom_template(self.sw_app, standard=self.standard)
        cfg_name = ""
        if model_doc is not None:
            with suppress(Exception):
                cfg_name = str(get_val(get_val(get_val(model_doc, "ConfigurationManager"), "ActiveConfiguration"), "Name") or "")

        # Anchor BottomRight at (W - 10mm, 66mm) directly on top of GB 56mm title block + 10mm bottom margin
        ax_m, ay_m = (w_mm - 10.0) * MM, 66.0 * MM
        tbl = None
        for mname, args in (
            ("InsertBomTable4", (False, ax_m, ay_m, com_safe.SW_BOM_ANCHOR_BOTTOM_RIGHT, com_safe.SW_BOM_TYPE_TOP_LEVEL_ONLY, cfg_name, bom_tpl, False, com_safe.SW_INDENTED_BOM_NOT_SET, False)),
            ("InsertBomTable3", (False, ax_m, ay_m, com_safe.SW_BOM_ANCHOR_BOTTOM_RIGHT, com_safe.SW_BOM_TYPE_TOP_LEVEL_ONLY, cfg_name, bom_tpl, False)),
            ("InsertBomTable2", (False, ax_m, ay_m, com_safe.SW_BOM_ANCHOR_BOTTOM_RIGHT, com_safe.SW_BOM_TYPE_TOP_LEVEL_ONLY, cfg_name, bom_tpl)),
        ):
            with suppress(Exception):
                tbl = call_method(main_v, mname, *args)
                if tbl is not None: break
        self.bom_table = tbl
        if tbl is not None:
            # Immediately rebuild & sanitize BOM cells (placeholders + real non-zero 单重/总重) in the live GUI
            self._refresh_drawing_live(top_only=True)
            self._sanitize_bom_table_placeholders(
                comp_stems=self._synced_comp_stems,
                comp_masses_kg=self._synced_comp_masses_kg,
            )
            self._refresh_drawing_live(top_only=True)

        # Run AutoBalloon5 along TOP (or RIGHT when top is tight) so balloons NEVER sit on bottom width dimension
        eff_layout = self._choose_balloon_layout(main_v, requested=balloon_layout)
        vname = str(get_val(main_v, "GetName2") or "")
        balloons: list[Any] = []
        call_method(doc, "ClearSelection2", True)
        if vname and bool(call_method(get_val(doc, "Extension"), "SelectByID2", vname, "DRAWINGVIEW", 0.0, 0.0, 0.0, False, 0, empty_dispatch(), 0)):
            with suppress(Exception):
                opts = call_method(doc, "CreateAutoBalloonOptions")
                if opts is not None:
                    with suppress(Exception): opts.Layout = eff_layout
                    with suppress(Exception): opts.IgnoreMultiple = True
                    with suppress(Exception): opts.Style = com_safe.SW_BALLOON_STYLE_CIRCULAR
                    with suppress(Exception): opts.Size = com_safe.SW_BALLOON_FIT_2CHARS
                    with suppress(Exception): opts.UpperTextContent = com_safe.SW_BALLOON_TEXT_ITEM_NUMBER
                    with suppress(Exception): opts.LeaderAttachmentToFaces = False
                    with suppress(Exception): opts.InsertMagneticLine = True
                    balloons = to_list(call_method(doc, "AutoBalloon5", opts))
            if not balloons:
                with suppress(Exception):
                    balloons = to_list(call_method(doc, "AutoBalloon4", eff_layout, True, com_safe.SW_BALLOON_STYLE_CIRCULAR, com_safe.SW_BALLOON_FIT_2CHARS, com_safe.SW_BALLOON_TEXT_ITEM_NUMBER, "", com_safe.SW_BALLOON_TEXT_QUANTITY, "", "", False))
            if not balloons:
                with suppress(Exception):
                    balloons = to_list(call_method(doc, "AutoBalloon3", eff_layout, True, com_safe.SW_BALLOON_STYLE_CIRCULAR, com_safe.SW_BALLOON_FIT_2CHARS, com_safe.SW_BALLOON_TEXT_ITEM_NUMBER, "", com_safe.SW_BALLOON_TEXT_QUANTITY, "", ""))
        call_method(doc, "ClearSelection2", True)
        return tbl, len(balloons)

    def estimate_bom_height_mm(self, fallback_rows: int = 2) -> float:
        if self.bom_table is not None:
            with suppress(Exception):
                rc = int(get_val(self.bom_table, "TotalRowCount") or 0)
                if rc > 0:
                    total_m = sum(float(call_method(self.bom_table, "GetRowHeight", r) or 0.008) for r in range(rc))
                    if total_m > 0: return round(total_m / MM + 4.0, 2)
        return 18.0 + max(2, fallback_rows) * 8.5

    def reflow_views_to_safe_layout(
        self,
        ladder: Sequence[tuple[str, tuple[int, int]]],
        is_assembly: bool = False,
        bom_rows: int = 0,
        has_notes: bool = True,
    ) -> tuple[int, dict[str, Any]]:
        """Defense Line 1: read live IView::GetOutline() boxes, reposition views, and step down scale/up sheet if needed."""
        doc = self._require_doc()
        attempts = 0
        last_layout: dict[str, Any] = {}
        bom_h = self.estimate_bom_height_mm(bom_rows) if is_assembly else None

        for idx, (cand_sheet, cand_sc) in enumerate(ladder):
            attempts = idx + 1
            if cand_sheet != self.sheet_size or cand_sc != self.scale_pair:
                self.configure_sheet(cand_sheet, cand_sc, first_angle=self.first_angle)
                if is_assembly and self.bom_table is not None:
                    # Re-anchor BOM table to new sheet's bottom-right title block top
                    w_mm, _, _ = SHEET_SPECS_MM[cand_sheet]
                    with suppress(Exception):
                        ann = get_val(self.bom_table, "GetAnnotation")
                        if ann is not None: call_method(ann, "SetPosition2", (w_mm - 10.0) * MM, 66.0 * MM, 0.0)

            with suppress(Exception): call_method(doc, "ForceRebuild3", False)
            slot_to_canon: dict[str, str] = {}
            live_sizes: dict[str, tuple[float, float]] = {}
            for key, v in self.views.items():
                ck = "main" if (key == "front" and "main" not in self.views) else (
                    "side" if (key in ("left", "right") and "side" not in self.views and "side" not in slot_to_canon.values()) else key
                )
                slot_to_canon[key] = ck
                out = _view_outline_mm(v)
                if out is not None and (out[2] - out[0]) > 0.1 and (out[3] - out[1]) > 0.1:
                    live_sizes[ck] = (out[2] - out[0], out[3] - out[1])
                else:
                    live_sizes[ck] = (40.0, 30.0)

            lay = solve_sheet_layout_mm(
                self.sheet_size,
                live_sizes,
                first_angle=self.first_angle,
                is_assembly=is_assembly,
                bom_rows=bom_rows,
                bom_height_mm=bom_h,
                has_notes=has_notes,
            )
            centers = lay["centers_mm"]
            canon_to_view = {ck: self.views[sk] for sk, ck in slot_to_canon.items()}
            # Move main view FIRST (aligned Top shifts X and aligned Side shifts Y automatically)
            for ck in ("main", "top", "side", "section", "detail", "iso"):
                if ck in canon_to_view and ck in centers:
                    _shift_view_box_center_mm(canon_to_view[ck], centers[ck][0], centers[ck][1])

            with suppress(Exception): call_method(doc, "ForceRebuild3", False)
            # Re-verify actual post-move outlines against sheet margins & reserved zones
            w_mm, h_mm, _ = SHEET_SPECS_MM[self.sheet_size]
            zones = reserved_zones_mm(self.sheet_size, is_assembly=is_assembly, bom_rows=bom_rows, bom_height_mm=bom_h)
            actual_boxes: dict[str, list[float]] = {}
            post_issues: list[str] = []
            for key, v in self.views.items():
                out = _view_outline_mm(v)
                if out is None: continue
                actual_boxes[key] = out
                if out[0] < 18.0 or out[1] < 8.0 or out[2] > w_mm - 8.0 or out[3] > h_mm - 8.0:
                    post_issues.append(f"view '{key}' outline {[round(x, 1) for x in out]} exceeds {self.sheet_size} border")
                for zk, zb in zones.items():
                    if boxes_overlap_mm(out, zb, 2.0):
                        post_issues.append(f"view '{key}' outline overlaps {zk}")
            akeys = list(actual_boxes)
            for i in range(len(akeys)):
                for j in range(i + 1, len(akeys)):
                    if boxes_overlap_mm(actual_boxes[akeys[i]], actual_boxes[akeys[j]], 4.0):
                        post_issues.append(f"view '{akeys[i]}' outline overlaps '{akeys[j]}'")
            lay["post_issues"] = post_issues
            lay["fits"] = lay["fits"] and not post_issues
            last_layout = lay
            if lay["fits"]:
                break

        return max(0, attempts - 1), last_layout

    def _visible_components(self, model_doc: Any, is_assembly: bool) -> list[Any]:
        if not is_assembly or model_doc is None:
            return [empty_dispatch()]
        comps = [c for c in to_list(call_method(model_doc, "GetComponents", False)) if not bool(get_val(c, "IsSuppressed"))]
        return comps if comps else [empty_dispatch()]

    def _collect_view_projected_geometry(self, view: Any, comps: Sequence[Any]) -> dict[str, Any]:
        """Project visible B-Rep vertices and circular/linear edges into sheet meters via ModelToViewTransform."""
        xf_arr: list[float] = []
        with suppress(Exception):
            if (xf := get_val(view, "ModelToViewTransform")) is not None:
                xf_arr = [float(v) for v in to_list(get_val(xf, "ArrayData"))]
        if len(xf_arr) < 13:
            return {"vertices": [], "circles": [], "edges": []}

        verts: list[tuple[float, float, Any]] = []
        raw_arcs: list[tuple[float, float, float, float, Any]] = []  # (sx_m, sy_m, diam_mm, span_rad, edge)
        edges_pts: list[tuple[float, float, float, float, Any]] = []
        sc = float(xf_arr[12]) if abs(float(xf_arr[12])) > 1e-12 else 1.0

        for comp in comps:
            with suppress(Exception):
                for vtx in to_list(call_method(view, "GetVisibleEntities2", comp, com_safe.SW_VIEW_ENTITY_VERTEX)):
                    pt = [float(c) for c in to_list(get_val(vtx, "GetPoint"))]
                    if len(pt) == 3:
                        sx, sy, _ = _xf_model_to_sheet_m(xf_arr, pt)
                        verts.append((sx, sy, vtx))
            for etype in (com_safe.SW_VIEW_ENTITY_EDGE, com_safe.SW_VIEW_ENTITY_SILHOUETTE_EDGE):
                with suppress(Exception):
                    for ed in to_list(call_method(view, "GetVisibleEntities2", comp, etype)):
                        curve = get_val(ed, "GetCurve")
                        if curve is None: continue
                        if bool(get_val(curve, "IsCircle")):
                            cp = [float(c) for c in to_list(get_val(curve, "CircleParams"))]
                            if len(cp) == 7 and cp[6] > 0:
                                ax_s = _xf_vec_to_sheet(xf_arr, cp[3:6])
                                cx_s, cy_s, _ = _xf_model_to_sheet_m(xf_arr, cp[0:3])
                                r_s = cp[6] * sc
                                if abs(ax_s[2]) >= 0.96:
                                    span = 2.0 * math.pi
                                    with suppress(Exception):
                                        cp3 = get_val(ed, "GetCurveParams3")
                                        s_cand = abs(float(get_val(cp3, "UMaxValue")) - float(get_val(cp3, "UMinValue")))
                                        if s_cand > 1e-4: span = s_cand
                                    if etype == com_safe.SW_VIEW_ENTITY_EDGE:
                                        raw_arcs.append((cx_s, cy_s, round((2.0 * cp[6]) / MM, 3), span, ed))
                                    edges_pts.append((cx_s - r_s, cy_s - r_s, cx_s + r_s, cy_s + r_s, ed))
                                else:
                                    dx_p = abs(ax_s[1]) * r_s
                                    dy_p = abs(ax_s[0]) * r_s
                                    edges_pts.append((cx_s - dx_p, cy_s - dy_p, cx_s + dx_p, cy_s + dy_p, ed))
                        else:
                            with suppress(Exception):
                                cp3 = get_val(ed, "GetCurveParams3")
                                sp = [float(c) for c in to_list(get_val(cp3, "StartPoint"))]
                                ep = [float(c) for c in to_list(get_val(cp3, "EndPoint"))]
                                if len(sp) == 3 and len(ep) == 3:
                                    x1, y1, _ = _xf_model_to_sheet_m(xf_arr, sp)
                                    x2, y2, _ = _xf_model_to_sheet_m(xf_arr, ep)
                                    edges_pts.append((min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2), ed))
        circles = cluster_projected_circle_arcs(raw_arcs)
        return {"vertices": verts, "circles": circles, "edges": edges_pts}

    def _add_span_dim_on_view(self, view: Any, geom: dict[str, Any], horizontal: bool, tier: int = 1) -> bool:
        doc = self._require_doc()
        out = _view_outline_mm(view)
        if out is None: return False
        vname = str(get_val(view, "GetName2") or "")
        verts = geom["vertices"]
        edges = geom["edges"]
        e1 = e2 = None
        if len(verts) >= 2:
            key_fn = (lambda it: it[0]) if horizontal else (lambda it: it[1])
            vmin, vmax = min(verts, key=key_fn), max(verts, key=key_fn)
            if abs(key_fn(vmax) - key_fn(vmin)) > 0.5 * MM:
                e1, e2 = vmin[2], vmax[2]
        if (e1 is None or e2 is None) and len(edges) >= 2:
            e1 = min(edges, key=(lambda it: it[0]) if horizontal else (lambda it: it[1]))[4]
            e2 = max(edges, key=(lambda it: it[2]) if horizontal else (lambda it: it[3]))[4]
        if e1 is None or e2 is None or e1 is e2:
            return False

        offset_mm = 7.5 + max(0, tier - 1) * 7.5
        tx_m = ((out[0] + out[2]) * 0.5) * MM if horizontal else (out[0] - offset_mm) * MM
        ty_m = (out[1] - offset_mm) * MM if horizontal else ((out[1] + out[3]) * 0.5) * MM

        call_method(doc, "ClearSelection2", True)
        if vname:
            with suppress(Exception): call_method(doc, "ActivateView", vname)
        ok1 = bool(call_method(e1, "Select4", False, empty_dispatch()))
        ok2 = bool(call_method(e2, "Select4", True, empty_dispatch()))
        dd = None
        if ok1 and ok2:
            mname = "AddHorizontalDimension2" if horizontal else "AddVerticalDimension2"
            with suppress(Exception): dd = call_method(doc, mname, tx_m, ty_m, 0.0)
            if dd is None:
                with suppress(Exception): dd = call_method(doc, "AddDimension2", tx_m, ty_m, 0.0)
        call_method(doc, "ClearSelection2", True)
        return dd is not None

    def _ensure_diam_prefix(self, dd: Any, count: int = 1) -> None:
        with suppress(Exception): dd.Diametric = True
        with suppress(Exception):
            cur = str(call_method(dd, "GetText", com_safe.SW_DIM_TEXT_PREFIX) or "")
            has_sym = any(tok in cur for tok in ("<MOD-DIAM>", "⌀", "Φ", "Ø"))
            sym = "" if has_sym else "<MOD-DIAM>"
            cnt_pfx = f"{count}x" if count > 1 and f"{count}x" not in cur else ""
            if cnt_pfx or sym:
                call_method(dd, "SetText", com_safe.SW_DIM_TEXT_PREFIX, f"{cnt_pfx}{sym}{cur}")

    def _add_circle_dims_on_view(self, view: Any, geom: dict[str, Any], existing_diam_vals: set[float], max_circles: int = 3) -> int:
        doc = self._require_doc()
        out = _view_outline_mm(view)
        if out is None or not geom["circles"]: return 0
        vname = str(get_val(view, "GetName2") or "")
        # Group identical diameter circles/split-arcs in this view (e.g. 4x Phi 8 mounting holes)
        grouped: dict[float, list[tuple[float, float, float, Any, bool]]] = {}
        for item in geom["circles"]:
            d_key = round(item[2], 2)
            grouped.setdefault(d_key, []).append(item)

        added = 0
        angles = (math.radians(48.0), math.radians(132.0), math.radians(-48.0), math.radians(-132.0))
        for d_val, items in sorted(grouped.items(), key=lambda kv: kv[0], reverse=True):
            if added >= max_circles: break
            if any(abs(d_val - ex) <= 0.05 for ex in existing_diam_vals):
                continue
            cx_s, cy_s, _, edge, is_split = items[0]
            ang = angles[added % len(angles)]
            rad_off_m = max((out[2] - out[0]), (out[3] - out[1])) * 0.5 * MM + (8.0 + added * 6.5) * MM
            tx_m = cx_s + math.cos(ang) * rad_off_m
            ty_m = cy_s + math.sin(ang) * rad_off_m
            call_method(doc, "ClearSelection2", True)
            if vname:
                with suppress(Exception): call_method(doc, "ActivateView", vname)
            dd = None
            if bool(call_method(edge, "Select4", False, empty_dispatch())):
                for dm in ("AddDiameterDimension2", "AddDimension2"):
                    with suppress(Exception):
                        dd = call_method(doc, dm, tx_m, ty_m, 0.0)
                        if dd is not None: break
            call_method(doc, "ClearSelection2", True)
            if dd is not None:
                if is_split or len(items) > 1:
                    self._ensure_diam_prefix(dd, count=len(items))
                existing_diam_vals.add(d_val)
                added += 1
        return added

    def _add_stepped_shaft_dims(
        self,
        view: Any,
        geom: dict[str, Any],
        existing_linear_vals: set[float],
        existing_diam_vals: set[float],
        target_diameters_mm: Sequence[float] = (),
    ) -> int:
        """Add step shoulder length AND un-dimensioned step cylinder diameter dimensions along horizontal axisymmetric main view."""
        doc = self._require_doc()
        out = _view_outline_mm(view)
        if out is None or len(geom["edges"]) < 2: return 0
        vname = str(get_val(view, "GetName2") or "")
        sc = float(get_val(view, "ScaleDecimal") or 1.0)
        if sc <= 0: return 0

        # 1. Vertical shoulder / end-cap edges (where xmin ~= xmax in projected view)
        vertical_edges: list[tuple[float, float, Any]] = []  # (x_mm, height_model_mm, edge)
        horiz_edges: list[tuple[float, float, float, Any]] = []  # (x0_mm, x1_mm, y_mm, edge)
        for x0, y0, x1, y1, ed in geom["edges"]:
            if abs(x1 - x0) <= 0.25 * MM and (y1 - y0) >= 1.0 * MM:
                xm = round((x0 + x1) * 0.5 / MM, 2)
                hm = round(((y1 - y0) / MM) / sc, 2)
                vertical_edges.append((xm, hm, ed))
            elif abs(y1 - y0) <= 0.25 * MM and (x1 - x0) >= 1.0 * MM:
                horiz_edges.append((round(x0 / MM, 2), round(x1 / MM, 2), round((y0 + y1) * 0.5 / MM, 2), ed))

        dedup_x: list[tuple[float, Any]] = []
        for xm, hm, ed in sorted(vertical_edges, key=lambda it: (it[0], -it[1])):
            if not any(abs(xm - ex_x) <= 0.4 for ex_x, _ in dedup_x):
                dedup_x.append((xm, ed))

        added = 0
        len_added = 0
        max_step_lens = max(0, len(dedup_x) - 2)  # N-1 step lengths alongside overall length avoids over-constraining
        if len(dedup_x) >= 3:
            for idx in range(len(dedup_x) - 1):
                if len_added >= min(2, max_step_lens): break
                x_a, ed_a = dedup_x[idx]
                x_b, ed_b = dedup_x[idx + 1]
                model_len = round(abs(x_b - x_a) / sc, 2)
                if model_len <= 0.5 or any(abs(model_len - ev) <= 0.1 for ev in existing_linear_vals):
                    continue
                call_method(doc, "ClearSelection2", True)
                if vname:
                    with suppress(Exception): call_method(doc, "ActivateView", vname)
                dd = None
                if bool(call_method(ed_a, "Select4", False, empty_dispatch())) and bool(call_method(ed_b, "Select4", True, empty_dispatch())):
                    tx_m = ((x_a + x_b) * 0.5) * MM
                    ty_m = (out[3] + 7.5 + len_added * 6.5) * MM
                    with suppress(Exception): dd = call_method(doc, "AddHorizontalDimension2", tx_m, ty_m, 0.0)
                call_method(doc, "ClearSelection2", True)
                if dd is not None:
                    existing_linear_vals.add(model_len)
                    len_added += 1
                    added += 1

        # 2. Supplement un-dimensioned cylinder step diameters (checked against existing_diam_vals, NOT linear lengths!)
        cy_mid = (out[1] + out[3]) * 0.5
        diam_added = 0
        step_pairs: list[tuple[float, float, Any, Any]] = []  # (diam_model_mm, x_mid_mm, ed_top, ed_bot)
        for i in range(len(horiz_edges)):
            xa0, xa1, ya, eda = horiz_edges[i]
            if ya <= cy_mid + 0.2: continue
            for j in range(len(horiz_edges)):
                xb0, xb1, yb, edb = horiz_edges[j]
                if yb >= cy_mid - 0.2: continue
                overlap_x = min(xa1, xb1) - max(xa0, xb0)
                if overlap_x >= 1.0 and abs((ya - cy_mid) - (cy_mid - yb)) <= 0.4:
                    d_cand = round((ya - yb) / sc, 2)
                    x_mid = (max(xa0, xb0) + min(xa1, xb1)) * 0.5
                    step_pairs.append((d_cand, x_mid, eda, edb))

        wanted_diams = list(target_diameters_mm) if target_diameters_mm else sorted({p[0] for p in step_pairs} | {v[1] for v in vertical_edges}, reverse=True)
        for d_target in wanted_diams:
            if diam_added >= 3: break
            if d_target <= 0.5 or any(abs(d_target - ev) <= 0.12 for ev in existing_diam_vals):
                continue
            dd = None
            pair_hit = next((p for p in step_pairs if abs(p[0] - d_target) <= 0.2), None)
            if pair_hit is not None:
                _, x_mid, ed_t, ed_b = pair_hit
                on_left = abs(x_mid - out[0]) <= abs(out[2] - x_mid)
                tx_m = ((out[0] - 8.5 - diam_added * 7.5) if on_left else (out[2] + 8.5 + diam_added * 7.5)) * MM
                call_method(doc, "ClearSelection2", True)
                if vname:
                    with suppress(Exception): call_method(doc, "ActivateView", vname)
                if bool(call_method(ed_t, "Select4", False, empty_dispatch())) and bool(call_method(ed_b, "Select4", True, empty_dispatch())):
                    with suppress(Exception): dd = call_method(doc, "AddVerticalDimension2", tx_m, cy_mid * MM, 0.0)
                call_method(doc, "ClearSelection2", True)
            if dd is None:
                v_hit = next((v for v in vertical_edges if abs(v[1] - d_target) <= 0.2), None)
                if v_hit is not None:
                    xm, _, ed_v = v_hit
                    on_left = abs(xm - out[0]) <= abs(out[2] - xm)
                    tx_m = ((out[0] - 8.5 - diam_added * 7.5) if on_left else (out[2] + 8.5 + diam_added * 7.5)) * MM
                    call_method(doc, "ClearSelection2", True)
                    if vname:
                        with suppress(Exception): call_method(doc, "ActivateView", vname)
                    if bool(call_method(ed_v, "Select4", False, empty_dispatch())):
                        with suppress(Exception): dd = call_method(doc, "AddVerticalDimension2", tx_m, cy_mid * MM, 0.0)
                    call_method(doc, "ClearSelection2", True)
            if dd is not None:
                self._ensure_diam_prefix(dd, count=1)
                existing_diam_vals.add(d_target)
                diam_added += 1
                added += 1
        return added

    def _clean_and_stagger_dimensions(self) -> tuple[int, set[float], set[float]]:
        """Remove 360-deg revolve clutter, push dims outside view outlines, and return (count, linear_vals_mm, diam_vals_mm)."""
        doc = self._require_doc()
        total_kept = 0
        linear_vals_mm: set[float] = set()
        diam_vals_mm: set[float] = set()
        for key, v in self.views.items():
            if key == "iso": continue
            out = _view_outline_mm(v)
            dds: list[Any] = []
            with suppress(Exception):
                dd = get_val(v, "GetFirstDisplayDimension5")
                while dd is not None:
                    dds.append(dd)
                    dd = get_val(dd, "GetNext5")
            # Collect BOM balloon positions on this view so dimensions NEVER collide with balloons
            balloon_pts: list[tuple[float, float]] = []
            with suppress(Exception):
                nt = get_val(v, "GetFirstNote")
                while nt is not None:
                    is_bal = False
                    with suppress(Exception):
                        is_bal = bool(get_val(nt, "IsBomBalloon")) or bool(get_val(nt, "HasBalloon"))
                    if is_bal:
                        bann = None
                        with suppress(Exception): bann = get_val(nt, "GetAnnotation")
                        if bann is not None:
                            bpos = [float(c) / MM for c in to_list(get_val(bann, "GetPosition"))]
                            if len(bpos) >= 2:
                                balloon_pts.append((bpos[0], bpos[1]))
                    nt = get_val(nt, "GetNext")
            placed_pts: list[tuple[float, float]] = []
            for dd in dds:
                remove_360 = False
                is_diam = False
                with suppress(Exception): is_diam = bool(get_val(dd, "Diametric"))
                if not is_diam:
                    with suppress(Exception):
                        pfx = str(call_method(dd, "GetText", com_safe.SW_DIM_TEXT_PREFIX) or "")
                        if any(tok in pfx for tok in ("<MOD-DIAM>", "⌀", "Φ", "Ø")): is_diam = True
                if not is_diam:
                    with suppress(Exception): is_diam = bool(get_val(dd, "IsHoleCallout"))
                with suppress(Exception):
                    dim = call_method(dd, "GetDimension2", 0)
                    if dim is not None:
                        ptype = int(get_val(dim, "GetType"))
                        vals = to_list(call_method(dim, "GetSystemValue3", com_safe.SW_IN_THIS_CONFIGURATION, None))
                        if vals:
                            raw = float(vals[0])
                            if ptype == com_safe.SW_DIM_PARAM_ANGULAR and abs(math.degrees(raw) - 360.0) <= 1e-2:
                                remove_360 = True
                            elif ptype == com_safe.SW_DIM_PARAM_LINEAR:
                                v_mm = round(raw / MM, 3)
                                if is_diam: diam_vals_mm.add(v_mm)
                                else: linear_vals_mm.add(v_mm)
                ann = None
                with suppress(Exception): ann = get_val(dd, "GetAnnotation")
                if remove_360 and ann is not None:
                    with suppress(Exception):
                        call_method(doc, "ClearSelection2", True)
                        if bool(call_method(ann, "Select3", False, empty_dispatch())):
                            call_method(doc, "EditDelete")
                            continue
                total_kept += 1
                if ann is None or out is None: continue
                pos_raw: list[float] = []
                with suppress(Exception): pos_raw = [float(c) / MM for c in to_list(get_val(ann, "GetPosition"))]
                if len(pos_raw) < 2: continue
                px, py = pos_raw[0], pos_raw[1]
                moved = False
                if (out[0] + 1.5) < px < (out[2] - 1.5) and (out[1] + 1.5) < py < (out[3] - 1.5):
                    dists = [
                        (abs(py - out[1]), px, out[1] - 8.0),
                        (abs(out[3] - py), px, out[3] + 8.0),
                        (abs(px - out[0]), out[0] - 10.0, py),
                        (abs(out[2] - px), out[2] + 10.0, py),
                    ]
                    _, px, py = min(dists, key=lambda it: it[0])
                    moved = True
                for _ in range(5):
                    hit_dim = any(abs(px - ox) < 13.0 and abs(py - oy) < 6.5 for ox, oy in placed_pts)
                    hit_bal = any(abs(px - bx) < 16.0 and abs(py - by) < 12.0 for bx, by in balloon_pts)
                    if not hit_dim and not hit_bal:
                        break
                    if hit_bal:
                        # Push dimension cleanly past the balloon band (or outward away from view outline)
                        if py <= out[1]: py -= 11.0
                        elif py >= out[3]: py += 11.0
                        elif px <= out[0]: px -= 12.0
                        else: px += 12.0
                    else:
                        if py <= out[1]: py -= 7.0
                        elif py >= out[3]: py += 7.0
                        elif px <= out[0]: px -= 9.0
                        else: py += 7.0
                    moved = True
                if moved:
                    with suppress(Exception): call_method(ann, "SetPosition2", px * MM, py * MM, 0.0)
                placed_pts.append((px, py))
        return total_kept, linear_vals_mm, diam_vals_mm

    def annotate_smart(
        self,
        model_doc: Any = None,
        geometry_class: str = "prismatic",
        imported_from_step: bool = False,
        step_diameters_mm: Sequence[float] = (),
    ) -> int:
        """Apply layered centerlines/marks, InsertModelAnnotations3 (native parts), and B-Rep geometric dimensions."""
        doc = self._require_doc()
        is_asm = geometry_class == "assembly"
        self.insert_centerlines_and_marks()

        if not is_asm and not imported_from_step:
            types = com_safe.SW_INSERT_DIMENSIONS | com_safe.SW_INSERT_DIMS_MARKED | com_safe.SW_INSERT_DIMS_UNMARKED | com_safe.SW_INSERT_HOLE_CALLOUT
            with suppress(Exception):
                call_method(doc, "InsertModelAnnotations3", com_safe.SW_IMPORT_ITEMS_ENTIRE_MODEL, types, True, True, False, False)

        dim_cnt, existing_linear_vals, existing_diam_vals = self._clean_and_stagger_dimensions()
        comps = self._visible_components(model_doc, is_asm)
        main_v = self.views.get("main") or self.views.get("front")
        top_v = self.views.get("top") or self.views.get("bottom")
        side_v = self.views.get("side") or self.views.get("left") or self.views.get("right")

        # For axisymmetric parts, dimension End view visible circles first so Main view supplements any occluded step diameters
        if geometry_class == "axisymmetric" and side_v is not None:
            g_side_ax = self._collect_view_projected_geometry(side_v, comps)
            self._add_circle_dims_on_view(side_v, g_side_ax, existing_diam_vals, max_circles=2)

        # Supplement overall bounding dimensions & B-Rep hole/step diameters
        if main_v is not None:
            g_main = self._collect_view_projected_geometry(main_v, comps)
            out_m = _view_outline_mm(main_v)
            sc_m = float(get_val(main_v, "ScaleDecimal") or 1.0)
            if out_m is not None and sc_m > 0:
                w_model = round((out_m[2] - out_m[0]) / sc_m, 2)
                h_model = round((out_m[3] - out_m[1]) / sc_m, 2)
                if not any(abs(w_model - v) <= 0.15 for v in existing_linear_vals):
                    if self._add_span_dim_on_view(main_v, g_main, horizontal=True, tier=1):
                        existing_linear_vals.add(w_model)
                if geometry_class != "axisymmetric" and not any(abs(h_model - v) <= 0.15 for v in existing_linear_vals):
                    if self._add_span_dim_on_view(main_v, g_main, horizontal=False, tier=1):
                        existing_linear_vals.add(h_model)
            if geometry_class == "axisymmetric":
                self._add_stepped_shaft_dims(main_v, g_main, existing_linear_vals, existing_diam_vals, target_diameters_mm=step_diameters_mm)
            elif not is_asm:
                self._add_circle_dims_on_view(main_v, g_main, existing_diam_vals, max_circles=3)

        if top_v is not None:
            g_top = self._collect_view_projected_geometry(top_v, comps)
            out_t = _view_outline_mm(top_v)
            sc_t = float(get_val(top_v, "ScaleDecimal") or 1.0)
            if out_t is not None and sc_t > 0:
                d_model = round((out_t[3] - out_t[1]) / sc_t, 2)
                if not any(abs(d_model - v) <= 0.15 for v in existing_linear_vals):
                    if self._add_span_dim_on_view(top_v, g_top, horizontal=False, tier=1):
                        existing_linear_vals.add(d_model)
            if not is_asm:
                self._add_circle_dims_on_view(top_v, g_top, existing_diam_vals, max_circles=3)

        if side_v is not None and geometry_class != "axisymmetric":
            g_side = self._collect_view_projected_geometry(side_v, comps)
            out_s = _view_outline_mm(side_v)
            sc_s = float(get_val(side_v, "ScaleDecimal") or 1.0)
            if out_s is not None and sc_s > 0:
                d_model = round((out_s[2] - out_s[0]) / sc_s, 2)
                if not any(abs(d_model - v) <= 0.15 for v in existing_linear_vals):
                    if self._add_span_dim_on_view(side_v, g_side, horizontal=True, tier=1):
                        existing_linear_vals.add(d_model)
            if not is_asm:
                self._add_circle_dims_on_view(side_v, g_side, existing_diam_vals, max_circles=2)

        dim_cnt, _, _ = self._clean_and_stagger_dimensions()

        # Guaranteed fallback for smooth freeform B-Reps with 0 vertices
        if dim_cnt == 0 and main_v is not None:
            mv = main_v
            out_m = _view_outline_mm(mv)
            pos_m = _view_pos_mm(mv)
            sc_m = float(get_val(mv, "ScaleDecimal") or 1.0)
            if out_m is not None and pos_m is not None and sc_m > 0:
                with suppress(Exception):
                    call_method(doc, "ActivateView", str(get_val(mv, "GetName2") or ""))
                    sm = get_val(doc, "SketchManager")
                    x0 = ((out_m[0] - pos_m[0]) / sc_m) * MM
                    x1 = ((out_m[2] - pos_m[0]) / sc_m) * MM
                    y0 = ((out_m[1] - pos_m[1]) / sc_m) * MM
                    p1 = p2 = None
                    sm.AddToDB = True
                    try:
                        p1 = call_method(sm, "CreatePoint", x0, y0, 0.0)
                        p2 = call_method(sm, "CreatePoint", x1, y0, 0.0)
                    finally:
                        with suppress(Exception): sm.AddToDB = False
                    if p1 is not None and p2 is not None:
                        call_method(p1, "Select4", False, empty_dispatch())
                        call_method(p2, "Select4", True, empty_dispatch())
                        call_method(doc, "AddHorizontalDimension2", ((out_m[0] + out_m[2]) * 0.5) * MM, (out_m[1] - 8.0) * MM, 0.0)
                    call_method(doc, "ClearSelection2", True)
                dim_cnt, _, _ = self._clean_and_stagger_dimensions()
        return dim_cnt

    auto_dimension = annotate_smart

    def _sanitize_bom_table_placeholders(
        self,
        comp_stems: Sequence[str] = (),
        comp_masses_kg: dict[str, float] | None = None,
    ) -> None:
        """Replace template placeholders ('“图样代号”', '“图样名称”', 'Material <not specified>') and zero weights in BOM cells."""
        tbl = self.bom_table
        if tbl is None:
            return
        mass_lookup = {str(k).strip().lower(): float(v) for k, v in (comp_masses_kg or self._synced_comp_masses_kg).items() if v and v > 0}
        stems_list = list(comp_stems) if comp_stems else list(self._synced_comp_stems)
        with suppress(Exception):
            rc = int(get_val(tbl, "TotalRowCount") or 0)
            cc = int(get_val(tbl, "TotalColumnCount") or 0)
            if rc <= 0 or cc <= 0:
                return
            hdr_style = int(get_val(tbl, "GetHeaderStyle") or 1)
            hdr_row = (rc - 1) if hdr_style == 2 else 0
            col_titles = [str(call_or_get(tbl, "DisplayedText", hdr_row, c) or "").strip().lower() for c in range(cc)]
            qty_col = next((c for c, ht in enumerate(col_titles) if any(k in ht for k in ("数量", "qty", "quantity"))), -1)
            part_idx = 0
            for r in range(rc):
                if r == hdr_row:
                    continue
                is_part_row = True
                with suppress(Exception):
                    is_part_row = int(call_method(tbl, "GetComponentsCount", r)) > 0
                if not is_part_row:
                    continue
                row_vals = [str(call_or_get(tbl, "DisplayedText", r, c) or "").strip() for c in range(cc)]
                # Resolve row's real component stem from ITableAnnotation::GetComponents2 first, else non-placeholder cells / stems_list
                row_comp_stems: list[str] = []
                with suppress(Exception):
                    for rcomp in to_list(call_method(tbl, "GetComponents2", r)):
                        rp = str(get_val(rcomp, "GetPathName") or "")
                        if rp:
                            row_comp_stems.append(Path(rp).stem)
                fallback_stem = (
                    row_comp_stems[0]
                    if row_comp_stems
                    else (stems_list[part_idx] if part_idx < len(stems_list) else f"PART_{part_idx + 1}")
                )
                for rv in row_vals:
                    cv = clean_prop_value(rv)
                    if cv and not cv.isdigit() and len(cv) >= 2 and _parse_mass_kg(cv) is None:
                        if not row_comp_stems:
                            fallback_stem = cv
                        break

                # Resolve quantity and evaluated unit mass (kg) for this BOM row
                qty = 1
                if qty_col >= 0:
                    with suppress(Exception):
                        q_parsed = int(round(float(row_vals[qty_col])))
                        if q_parsed > 0:
                            qty = q_parsed
                unit_mass_kg: float | None = None
                for cand_key in (*row_comp_stems, fallback_stem, *(clean_prop_value(rv) for rv in row_vals)):
                    ck = str(cand_key or "").strip().lower()
                    if ck and ck in mass_lookup:
                        unit_mass_kg = mass_lookup[ck]
                        break

                for c in range(cc):
                    raw_cell = row_vals[c]
                    ht = col_titles[c]
                    is_total_wt = any(k in ht for k in ("总重", "total weight", "total mass"))
                    is_unit_wt = (not is_total_wt) and any(k in ht for k in ("单重", "unit weight", "重量", "质量", "weight", "mass"))
                    if is_unit_wt or is_total_wt:
                        cur_m = _parse_mass_kg(raw_cell)
                        if (cur_m is None or cur_m <= 0.0) and unit_mass_kg is not None and unit_mass_kg > 0.0:
                            val_kg = (unit_mass_kg * qty) if is_total_wt else unit_mass_kg
                            _set_bom_cell_text(tbl, r, c, _format_bom_weight_cell(val_kg))
                        continue
                    if raw_cell and not clean_prop_value(raw_cell):
                        if any(k in ht for k in ("材", "mat")):
                            rep = "45钢" if self.standard == "gb" else "Steel 45"
                        elif any(k in ht for k in ("代号", "图号", "part", "no", "number")):
                            rep = fallback_stem.upper()
                        else:
                            rep = fallback_stem
                        _set_bom_cell_text(tbl, r, c, rep)
                part_idx += 1

    def _sanitize_template_placeholders(self, drw_no: str, title: str, mat: str) -> None:
        """Sanitize ONLY explicit Title Block placeholder notes ('“图样代号”', '“图样名称”', 'Material <not specified>')."""
        doc = self._require_doc()
        with suppress(Exception):
            call_method(doc, "EditTemplate")
            try:
                sv = get_val(doc, "GetFirstView")
                nt = get_val(sv, "GetFirstNote") if sv is not None else None
                while nt is not None:
                    txt = str(get_val(nt, "GetText") or "").strip()
                    rep = placeholder_replacement("", txt, drw_no, title, mat)
                    if rep:
                        call_method(nt, "SetText", rep)
                    nt = get_val(nt, "GetNext")
            finally:
                call_method(doc, "EditSheet")

    def sync_model_and_component_properties(
        self,
        stem: str,
        is_assembly: bool,
        model_doc: Any = None,
        model_props: dict[str, str] | None = None,
        mass_kg: float | None = None,
        material_name: str = "",
        title_block: dict[str, Any] | None = None,
    ) -> dict[str, str]:
        """Sync clean DrawingDoc, model_doc, and assembly child part custom properties (including numeric Weight for GB BOM)."""
        doc = self._require_doc()
        tb = dict(title_block or {})
        mp = {k: clean_prop_value(v) for k, v in (model_props or {}).items()}
        clean_mat = clean_prop_value(material_name)
        default_mat = "-" if is_assembly else ("45钢" if self.standard == "gb" else "Steel 45")

        title = clean_prop_value(tb.get("title")) or mp.get("Description") or mp.get("Title") or mp.get("图名") or mp.get("名称") or stem
        drw_no = clean_prop_value(tb.get("drawing_no")) or mp.get("DrawingNo") or mp.get("PartNo") or mp.get("代号") or mp.get("图号") or stem.upper()
        mat = clean_prop_value(tb.get("material")) or clean_mat or mp.get("Material") or mp.get("材料") or default_mat
        designer = clean_prop_value(tb.get("designer")) or mp.get("Designer") or mp.get("设计") or "sworks-mcp"
        company = clean_prop_value(tb.get("company")) or mp.get("Company") or mp.get("单位") or ""
        date_str = clean_prop_value(tb.get("date")) or datetime.date.today().isoformat()
        weight_num = _format_mass_kg_num(mass_kg, mp.get("Weight") or mp.get("重量") or mp.get("单重") or "")
        scale_str = format_scale_label(*self.scale_pair)

        props_to_set = {
            "Title": title, "Description": title, "图名": title, "名称": title, "图样名称": title,
            "DrawingNo": drw_no, "PartNo": drw_no, "Number": drw_no, "代号": drw_no, "图号": drw_no, "图样代号": drw_no,
            "Material": mat, "材料": mat,
            "Weight": weight_num, "Mass": weight_num, "单重": weight_num, "重量": weight_num, "质量": weight_num,
            "Designer": designer, "DrawnBy": designer, "设计": designer, "制图": designer,
            "Date": date_str, "DrawnDate": date_str, "日期": date_str,
            "Scale": scale_str, "比例": scale_str,
        }
        if company:
            props_to_set["Company"] = company
            props_to_set["CompanyName"] = company
            props_to_set["单位"] = company
        # Set on DrawingDoc AND on referenced 3D model_doc (file + active config) so $PRPSHEET Title Block & BOM populate cleanly!
        set_props(doc, props_to_set)
        if model_doc is not None:
            _set_doc_and_config_props(model_doc, props_to_set)

        comp_stems: list[str] = []
        comp_masses_kg: dict[str, float] = {}
        if is_assembly and model_doc is not None:
            with suppress(Exception): call_method(model_doc, "ResolveAllLightWeightComponents", False)
            seen_cdocs: set[int] = set()
            with suppress(Exception):
                for comp in to_list(call_method(model_doc, "GetComponents", False)):
                    if bool(get_val(comp, "IsSuppressed")): continue
                    cpath = str(get_val(comp, "GetPathName") or "")
                    c_cfg = str(get_val(comp, "ReferencedConfiguration") or "")
                    c_stem = Path(cpath).stem if cpath else sanitize_stem(str(get_val(comp, "Name2") or "PART").split("-")[0])
                    if c_stem not in comp_stems:
                        comp_stems.append(c_stem)
                    cdoc = get_val(comp, "GetModelDoc2")
                    if cdoc is None or id(cdoc) in seen_cdocs:
                        continue
                    seen_cdocs.add(id(cdoc))
                    c_is_part = cpath.lower().endswith(".sldprt") if cpath else True
                    c_mp = {k: clean_prop_value(v) for k, v in inspect._read_custom_properties(cdoc).items()}
                    c_mass, c_mat_raw = _read_model_mass_and_material(cdoc, is_part=c_is_part)
                    if c_mass is None or c_mass <= 0.0:
                        c_mass = _parse_mass_kg(c_mp.get("Weight") or c_mp.get("重量") or c_mp.get("单重") or "")
                    c_title = c_mp.get("Description") or c_mp.get("Title") or c_mp.get("图名") or c_mp.get("名称") or c_stem
                    c_no = c_mp.get("DrawingNo") or c_mp.get("PartNo") or c_mp.get("代号") or c_mp.get("图号") or c_stem.upper()
                    c_mat = clean_prop_value(c_mat_raw) or c_mp.get("Material") or c_mp.get("材料") or (("45钢" if self.standard == "gb" else "Steel 45") if c_is_part else "-")
                    # Pure numeric kg string so SolidWorks GB BOM equations (={2}`Weight`/1 and ={2}`Weight`*'数量') evaluate non-zero!
                    c_wt_num = _format_mass_kg_num(c_mass)
                    if c_mass is not None and c_mass > 0.0:
                        for mk in (c_stem, c_no, c_title):
                            if mk:
                                comp_masses_kg[mk.strip().lower()] = float(c_mass)
                    _set_doc_and_config_props(cdoc, {
                        "Title": c_title, "Description": c_title, "图名": c_title, "名称": c_title, "图样名称": c_title,
                        "DrawingNo": c_no, "PartNo": c_no, "Number": c_no, "代号": c_no, "图号": c_no, "图样代号": c_no,
                        "Material": c_mat, "材料": c_mat,
                        "Weight": c_wt_num, "Mass": c_wt_num, "单重": c_wt_num, "重量": c_wt_num, "质量": c_wt_num,
                        "Designer": designer, "设计": designer, "Date": date_str, "日期": date_str,
                    }, cfg_name=c_cfg)

        self._synced_comp_stems = comp_stems
        self._synced_comp_masses_kg = comp_masses_kg
        meta = {"title": title, "drw_no": drw_no, "mat": mat, "date_str": date_str, "scale_str": scale_str}
        self._synced_tb_meta = meta
        return meta

    def populate_title_block_and_notes(
        self,
        stem: str,
        is_assembly: bool,
        model_doc: Any = None,
        model_props: dict[str, str] | None = None,
        mass_kg: float | None = None,
        material_name: str = "",
        title_block: dict[str, Any] | None = None,
        notes: Sequence[str] | None = None,
        note_xy_mm: tuple[float, float] | None = None,
    ) -> None:
        meta = self.sync_model_and_component_properties(
            stem=stem,
            is_assembly=is_assembly,
            model_doc=model_doc,
            model_props=model_props,
            mass_kg=mass_kg,
            material_name=material_name,
            title_block=title_block,
        )
        title, drw_no, mat, date_str, scale_str = meta["title"], meta["drw_no"], meta["mat"], meta["date_str"], meta["scale_str"]

        self._refresh_drawing_live(top_only=True)
        self._sanitize_template_placeholders(drw_no=drw_no, title=title, mat=mat)
        self._refresh_drawing_live(top_only=True)
        if is_assembly and self.bom_table is not None:
            self._sanitize_bom_table_placeholders(
                comp_stems=self._synced_comp_stems,
                comp_masses_kg=self._synced_comp_masses_kg,
            )
            self._refresh_drawing_live(top_only=True)

        # Fallback summary block if running on a bare install without any .slddrt sheet format
        if not self._slddrt_path:
            w_mm, _, _ = SHEET_SPECS_MM[self.sheet_size]
            self._insert_sheet_note(
                f"{title} ({drw_no})\r\nScale: {scale_str}  Sheet: {self.sheet_size}  Date: {date_str}",
                (w_mm - 175.0, 42.0),
                height_mm=3.2,
            )

        if notes is None:
            if self.standard == "gb":
                eff_notes = list(DEFAULT_ASM_NOTES_GB if is_assembly else DEFAULT_PART_NOTES_GB)
            else:
                eff_notes = list(DEFAULT_ASM_NOTES_EN if is_assembly else DEFAULT_PART_NOTES_EN)
        else:
            eff_notes = [str(line).strip() for line in notes if str(line).strip()]

        if eff_notes:
            header = "技术要求" if self.standard == "gb" else "TECHNICAL NOTES"
            note_text = header + "\r\n" + "\r\n".join(eff_notes)
            xy = note_xy_mm if note_xy_mm is not None else (30.0, 45.0)
            self._insert_sheet_note(note_text, xy, height_mm=3.2)

    def _insert_sheet_note(self, text: str, xy_mm: tuple[float, float], height_mm: float = 3.2) -> Any:
        doc = self._require_doc()
        sheet = get_val(doc, "GetCurrentSheet")
        sname = str(get_val(sheet, "GetName") or "Sheet1") if sheet is not None else "Sheet1"
        with suppress(Exception): call_method(doc, "ActivateSheet", sname)
        with suppress(Exception): call_method(doc, "ActivateView", sname)
        call_method(doc, "ClearSelection2", True)
        note = call_method(doc, "InsertNote", str(text))
        if note is not None:
            with suppress(Exception): call_method(note, "SetHeight", float(height_mm) * MM)
            with suppress(Exception): call_method(note, "SetTextJustification", com_safe.SW_TEXT_JUSTIFY_LEFT)
            ann = None
            with suppress(Exception): ann = get_val(note, "GetAnnotation")
            if ann is not None:
                with suppress(Exception): call_method(ann, "SetLeader3", com_safe.SW_LEADER_NONE, 0, False, False, False, False)
                with suppress(Exception): call_method(ann, "SetPosition2", float(xy_mm[0]) * MM, float(xy_mm[1]) * MM, 0.0)
        call_method(doc, "ClearSelection2", True)
        return note

    def add_note(self, text: str, x_mm: float = 30.0, y_mm: float = 45.0, height_mm: float = 3.2) -> Any:
        """Insert a sheet-level leaderless note at (x_mm, y_mm) in mm."""
        return self._insert_sheet_note(text, (float(x_mm), float(y_mm)), height_mm=height_mm)

    def _resolve_cad_dir(self, cad_dir: str | Path | None = None) -> Path:
        if cad_dir is not None:
            return Path(cad_dir).resolve()
        with suppress(Exception):
            return (session.find_repo_root() / ".cad").resolve()
        return (Path(tempfile.gettempdir()) / "sworks_mcp_cad").resolve()

    def _active_src_path(self, fallback_target: Path) -> Path:
        if self._saved_path:
            return Path(self._saved_path)
        if self.doc is not None:
            with suppress(Exception):
                if (p := str(get_val(self.doc, "GetPathName") or "").strip()):
                    return Path(p)
        return fallback_target.with_suffix(".SLDDRW")

    def export_pdf(self, pdf_path: str | Path, verify: bool = True) -> dict[str, Any]:
        """Export the active DrawingDoc to a vector PDF with DrawingCheck verification."""
        doc = self._require_doc()
        target = Path(pdf_path).resolve()
        return export.export_drawing_pdf_doc(self.sw_app, doc, self._active_src_path(target), target, verify=verify)

    def export_dxf(self, dxf_path: str | Path, cad_dir: str | Path | None = None, scale_1to1: bool = True, verify: bool = True) -> dict[str, Any]:
        """Export the active DrawingDoc to a 1:1 DXF with preference backup/restore and DrawingCheck."""
        doc = self._require_doc()
        target = Path(dxf_path).resolve()
        return export.export_drawing_dxf_dwg_doc(
            self.sw_app, doc, self._active_src_path(target), target,
            self._resolve_cad_dir(cad_dir), fmt="dxf", dxf_scale_1to1=scale_1to1, verify=verify,
        )

    def export_dwg(self, dwg_path: str | Path, cad_dir: str | Path | None = None, scale_1to1: bool = True, verify: bool = True) -> dict[str, Any]:
        """Export the active DrawingDoc to a 1:1 DWG with preference backup/restore and DrawingCheck."""
        doc = self._require_doc()
        target = Path(dwg_path).resolve()
        return export.export_drawing_dxf_dwg_doc(
            self.sw_app, doc, self._active_src_path(target), target,
            self._resolve_cad_dir(cad_dir), fmt="dwg", dxf_scale_1to1=scale_1to1, verify=verify,
        )

    def export_png(self, png_path: str | Path, cad_dir: str | Path | None = None, dpi: int = 200, verify: bool = True) -> dict[str, Any]:
        """Export the active DrawingDoc to a 200 DPI full-sheet print-capture PNG with DrawingCheck."""
        doc = self._require_doc()
        target = Path(png_path).resolve()
        return export.export_drawing_png_doc(
            self.sw_app, doc, self._active_src_path(target), target,
            cdir=self._resolve_cad_dir(cad_dir), dpi=dpi, verify=verify,
        )

    def save(self, slddrw_path: str | Path, close: bool = True) -> str:
        doc = self._require_doc()
        ensure_graphics_on(doc, self.sw_app)
        with suppress(Exception): call_method(doc, "ForceRebuild3", False)
        with suppress(Exception): call_method(doc, "ViewZoomtofit2")
        saved = com_safe.save_as(doc, slddrw_path, options=com_safe.SW_SAVE_OPT_SILENT, sw_app=self.sw_app)
        self._saved_path = saved
        if close:
            com_safe.park_saved_doc(self.sw_app, doc, saved, close=True, visible=True)
            self.doc = None
        return saved


# ---------------------------------------------------------------------------
# High-Level Declarative Drawing Orchestrator (`generate_drawings`)
# ---------------------------------------------------------------------------

def _read_model_mass_and_material(doc: Any, is_part: bool) -> tuple[float | None, str]:
    mass_kg = None
    with suppress(Exception):
        ext = get_val(doc, "Extension")
        mp = call_method(ext, "CreateMassProperty2") or call_method(ext, "CreateMassProperty")
        if mp is not None:
            with suppress(Exception): mp.UseSystemUnits = True
            m = float(get_val(mp, "Mass") or 0.0)
            if m > 0: mass_kg = round(m, 4)
    mat_name = ""
    if is_part:
        with suppress(Exception):
            import pythoncom, win32com.client
            db_out = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BSTR, "")
            mat_name = str(call_method(doc, "GetMaterialPropertyName2", "", db_out) or "").strip()
    return mass_kg, mat_name


def _unique_assembly_bom_targets(inspect_data: dict[str, Any]) -> tuple[int, list[Path]]:
    """Count expected unique top-level BOM rows and collect unique unsuppressed child .SLDPRT paths for pack=true."""
    comps = inspect_data.get("components") or []
    unique_bom_keys: set[tuple[str, str]] = set()
    child_parts: list[Path] = []
    seen_parts: set[str] = set()
    for comp in comps:
        if comp.get("suppressed"): continue
        cpath = str(comp.get("path") or "").strip()
        cfg = str(comp.get("configuration") or "").strip().lower()
        if not cpath: continue
        np = norm_path(cpath)
        name_2 = str(comp.get("name") or "")
        # Top-level components have no '/' in Name2
        if "/" not in name_2:
            unique_bom_keys.add((np, cfg))
        if np.endswith(".sldprt") and np not in seen_parts and Path(cpath).is_file():
            seen_parts.add(np)
            child_parts.append(Path(cpath).resolve())
    return len(unique_bom_keys), child_parts


def generate_single_drawing(
    sw_app: Any,
    model_path: str | Path,
    task_dir: str | Path,
    cad_dir: str | Path,
    drawing_id: str | None = None,
    standard: str = "gb",
    projection: str | None = None,
    sheet_size: str = "auto",
    scale: str = "auto",
    template: str | Path | None = None,
    views: str | Sequence[str] | None = "auto",
    sections: Sequence[dict[str, Any]] | None = None,
    details: Sequence[dict[str, Any]] | None = None,
    formats: Sequence[str] | None = None,
    dxf_scale_1to1: bool = True,
    title_block: dict[str, Any] | None = None,
    notes: Sequence[str] | None = None,
    imported_from_step: bool = False,
) -> dict[str, Any]:
    """Generate a complete 2D engineering drawing bundle (.SLDDRW + PDF/1:1 DXF/DWG/PNG) with 3-line quality defense."""
    tdir, cdir = Path(task_dir).resolve(), Path(cad_dir).resolve()
    drawings_dir = (tdir / "drawings").resolve()
    exports_dir = (tdir / "exports").resolve()
    images_dir = (tdir / "images").resolve()
    for d in (drawings_dir, exports_dir, images_dir):
        d.mkdir(parents=True, exist_ok=True)

    abs_model = Path(model_path).resolve()
    if abs_model.suffix.lower() in (".step", ".stp"):
        imp = import_step_to_native(sw_app, abs_model, tdir / "models")
        abs_model = Path(imp["native_path"]).resolve()
        imported_from_step = True

    stem = str(drawing_id or abs_model.stem).strip()
    is_part = abs_model.suffix.lower() == ".sldprt"
    req_formats = [str(f).strip().lower() for f in (formats or ["slddrw", "pdf", "dxf", "png"]) if str(f).strip()]
    if not req_formats:
        req_formats = ["slddrw", "pdf", "dxf", "png"]

    # Keep 3D source model open, writable & visible while building drawing views, syncing $PRPSHEET properties, and extracting B-Rep stats
    opts = com_safe.SW_OPEN_SILENT | com_safe.SW_OPEN_OVERRIDE_LIGHTWEIGHT
    with com_safe.borrow_doc(sw_app, abs_model, options=opts, writable=True, visible=True) as model_doc:
        insp = inspect._inspect_doc(model_doc, str(abs_model), is_part=is_part, include_interferences=False)
        face_stats = None
        if is_part:
            # Determine candidate equal-span axis first for accurate axial cap detection
            prelim = classify_geometry(insp, face_stats={"cyl_cone_count": 1, "convex_cyl_count": 1, "side_planar_count": 0, "cyl_cone_area_ratio": 1.0})
            face_stats = collect_part_face_stats(model_doc, candidate_axis=prelim.get("axis"))
        g_info = classify_geometry(insp, face_stats=face_stats)
        geom_class = g_info["geometry_class"]
        rev_axis = g_info["axis"]
        has_coaxial_bore = bool(g_info["has_coaxial_bore"])
        is_asm = geom_class == "assembly"

        mass_kg, mat_name = _read_model_mass_and_material(model_doc, is_part=is_part)
        expected_bom_rows, child_parts = _unique_assembly_bom_targets(insp) if is_asm else (0, [])

        proj_name, first_angle = resolve_projection(standard=standard, projection=projection)
        has_notes = (notes is None) or (len(list(notes)) > 0)
        unscaled_views = estimate_unscaled_view_spans_mm(insp.get("span_mm") or [80.0, 60.0, 50.0], geom_class, axis=rev_axis)
        if sections or (geom_class == "axisymmetric" and has_coaxial_bore and not sections):
            unscaled_views["section"] = unscaled_views["main"]
        if details:
            r0 = float((details[0] or {}).get("radius_mm", 12.0)) * float((details[0] or {}).get("scale_factor", 2.0)) * 2.0
            unscaled_views["detail"] = (r0, r0)

        init_sheet, init_scale, init_layout, ladder = plan_initial_sheet_and_scale(
            unscaled_views,
            sheet_size=sheet_size,
            scale=scale,
            first_angle=first_angle,
            is_assembly=is_asm,
            bom_rows=expected_bom_rows,
            has_notes=has_notes,
        )

        db = DrawingBuilder(sw_app)
        db.new_drawing(sheet_size=init_sheet, standard=standard, scale=init_scale, projection=proj_name, custom_template=template)
        slddrw_path = drawings_dir / f"{stem}.SLDDRW"
        try:
            # Pre-sync DrawingDoc, 3D model, and assembly child component properties BEFORE placing views & BOM
            # so live SOLIDWORKS GUI Title Block and BOM immediately evaluate real codes, names, materials, and non-zero weights!
            pre_meta = db.sync_model_and_component_properties(
                stem=stem,
                is_assembly=is_asm,
                model_doc=model_doc,
                model_props=insp.get("properties"),
                mass_kg=mass_kg,
                material_name=mat_name,
                title_block=title_block,
            )
            db._sanitize_template_placeholders(drw_no=pre_meta["drw_no"], title=pre_meta["title"], mat=pre_meta["mat"])

            centers = init_layout["centers_mm"]
            explicit_views = None if (views is None or views == "auto" or list(views) == ["auto"]) else [str(v).strip().lower() for v in views if str(v).strip() and str(v).strip().lower() != "auto"]

            if explicit_views:
                slot_keys = ("main", "top", "side", "iso")
                for idx_v, vk in enumerate(explicit_views):
                    slot = "iso" if vk in ("iso", "isometric") else (slot_keys[idx_v] if idx_v < 3 else f"view_{idx_v + 1}")
                    cxy = centers.get(slot) or (80.0 + idx_v * 70.0, 150.0)
                    dmode = com_safe.SW_DISPLAY_SHADED_EDGES if slot == "iso" else com_safe.SW_DISPLAY_HIDDEN_GREYED
                    db.place_model_view(abs_model, vk, cxy[0], cxy[1], slot_name=slot, display_mode=dmode, model_doc=model_doc)
            elif geom_class == "axisymmetric":
                # Orient shaft axis horizontally as Main view + circular End view + top-right Isometric view
                main_vk, rot = ("right", 0.0) if rev_axis == "Z" else (("front", 0.0) if rev_axis == "X" else ("front", math.pi * 0.5))
                cm = centers["main"]
                cs = centers.get("side", (cm[0] + 80.0, cm[1]))
                ci = centers.get("iso", (cm[0] + 150.0, cm[1] + 50.0))
                mv = db.place_model_view(abs_model, main_vk, cm[0], cm[1], slot_name="main", display_mode=com_safe.SW_DISPLAY_HIDDEN_GREYED, rotate_rad=rot, model_doc=model_doc)
                if abs(rot) < 1e-6:
                    db.place_unfolded_view(mv, cs[0], cs[1], slot_name="side", display_mode=com_safe.SW_DISPLAY_HIDDEN_GREYED)
                else:
                    db.place_model_view(abs_model, "top", cs[0], cs[1], slot_name="side", display_mode=com_safe.SW_DISPLAY_HIDDEN_GREYED, model_doc=model_doc)
                db.place_model_view(abs_model, "iso", ci[0], ci[1], slot_name="iso", display_mode=com_safe.SW_DISPLAY_SHADED_EDGES, model_doc=model_doc)
                if has_coaxial_bore and not sections:
                    db.add_section_view(parent_slot="side", orientation="horizontal", offset_mm=0.0, label="A")
            else:
                # Prismatic part or Assembly: Main + Top + Left/Right + Isometric
                cm = centers["main"]
                ct = centers["top"]
                cs = centers["side"]
                ci = centers["iso"]
                mv = db.place_model_view(abs_model, "front", cm[0], cm[1], slot_name="main", display_mode=com_safe.SW_DISPLAY_HIDDEN_GREYED, model_doc=model_doc)
                db.place_unfolded_view(mv, ct[0], ct[1], slot_name="top", display_mode=com_safe.SW_DISPLAY_HIDDEN_GREYED)
                db.place_unfolded_view(mv, cs[0], cs[1], slot_name="side", display_mode=com_safe.SW_DISPLAY_HIDDEN_GREYED)
                db.place_model_view(abs_model, "iso", ci[0], ci[1], slot_name="iso", display_mode=com_safe.SW_DISPLAY_SHADED_EDGES, model_doc=model_doc)

            for idx_s, sec in enumerate(sections or ()):
                p_raw = str(sec.get("parent_view", "main")).strip().lower()
                p_slot = "main" if p_raw in ("front", "main") else p_raw
                db.add_section_view(
                    parent_slot=p_slot,
                    orientation=str(sec.get("orientation", "horizontal")),
                    offset_mm=float(sec.get("offset_mm", 0.0)),
                    label=str(sec.get("label") or chr(ord("A") + idx_s)),
                )
            for idx_d, det in enumerate(details or ()):
                p_raw = str(det.get("parent_view", "main")).strip().lower()
                p_slot = "main" if p_raw in ("front", "main") else p_raw
                db.add_detail_view(
                    parent_slot=p_slot,
                    center_uv_mm=det.get("center_uv_mm") or (0.0, 0.0),
                    radius_mm=float(det.get("radius_mm", 12.0)),
                    scale_factor=float(det.get("scale_factor", 2.0)),
                    label=str(det.get("label") or chr(ord("B") + idx_d)),
                )

            if is_asm:
                db.insert_bom_and_balloons(model_doc=model_doc)

            # Defense Line 1: Live outline collision check & auto-reflow across GB scale/sheet ladder
            reflow_attempts, final_layout = db.reflow_views_to_safe_layout(
                ladder, is_assembly=is_asm, bom_rows=expected_bom_rows, has_notes=has_notes
            )

            # Populate 3D model + child component + DrawingDoc custom properties BEFORE/WITH BOM & Title Block rebuild
            db.populate_title_block_and_notes(
                stem=stem,
                is_assembly=is_asm,
                model_doc=model_doc,
                model_props=insp.get("properties"),
                mass_kg=mass_kg,
                material_name=mat_name,
                title_block=title_block,
                notes=notes,
                note_xy_mm=final_layout.get("note_xy_mm"),
            )
            step_diams = (face_stats or {}).get("step_diameters_mm") or ()
            db.annotate_smart(
                model_doc=model_doc,
                geometry_class=geom_class,
                imported_from_step=imported_from_step,
                step_diameters_mm=step_diams,
            )

            # Save native .SLDDRW
            saved_slddrw = db.save(slddrw_path, close=False)
            drw_inspect = inspect._inspect_drawing_doc(db.doc, saved_slddrw)

            # Export requested formats & run Defense Line 3 DrawingCheck
            exports_map: dict[str, str] = {}
            format_checks: dict[str, dict[str, Any]] = {}
            issues: list[str] = []

            if "slddrw" in req_formats:
                exports_map["slddrw"] = saved_slddrw
                ok_sld = Path(saved_slddrw).is_file() and Path(saved_slddrw).stat().st_size > 0
                format_checks["slddrw"] = {"passed": ok_sld, "format": "slddrw", "path": saved_slddrw, "issues": [] if ok_sld else ["SLDDRW missing or empty"]}
                if not ok_sld: issues.append("SLDDRW missing or empty")

            if "pdf" in req_formats:
                pdf_res = export.export_drawing_pdf_doc(sw_app, db.doc, slddrw_path, exports_dir / f"{stem}.pdf", verify=False)
                exports_map["pdf"] = pdf_res["path"]
                format_checks["pdf"] = pdf_res["drawing_check"]
                if not pdf_res["drawing_check"]["passed"]: issues.extend(pdf_res["drawing_check"]["issues"])

            for cad_fmt in ("dxf", "dwg"):
                if cad_fmt in req_formats:
                    d_res = export.export_drawing_dxf_dwg_doc(
                        sw_app, db.doc, slddrw_path, exports_dir / f"{stem}.{cad_fmt}",
                        cdir, fmt=cad_fmt, dxf_scale_1to1=dxf_scale_1to1, verify=False,
                    )
                    exports_map[cad_fmt] = d_res["path"]
                    format_checks[cad_fmt] = d_res["drawing_check"]
                    if not d_res["drawing_check"]["passed"]: issues.extend(d_res["drawing_check"]["issues"])

            if "png" in req_formats:
                png_res = export.export_drawing_png_doc(sw_app, db.doc, slddrw_path, images_dir / f"{stem}_drw.png", cdir=cdir, width=1920, height=1357, verify=False)
                exports_map["png"] = png_res["path"]
                format_checks["png"] = png_res["drawing_check"]
                if not png_res["drawing_check"]["passed"]: issues.extend(png_res["drawing_check"]["issues"])

            # Defense Line 2: Non-empty views & BOM reconciliation
            views_non_empty = drw_inspect["view_count"] >= 1 and all(
                bool(v.get("model_path")) and (
                    int(v.get("visible_edge_count") or 0) > 0
                    or (v.get("outline_mm") is not None and (v["outline_mm"][2] - v["outline_mm"][0]) > 0.5)
                )
                for v in drw_inspect["views"]
            )
            if not views_non_empty:
                issues.append("Defense Line 2 failed: one or more drawing views have empty geometry or unlinked model")

            bom_rows_actual = int(drw_inspect.get("bom_part_row_count") or 0)
            bom_reconciled = True
            if is_asm:
                bom_reconciled = (bom_rows_actual == expected_bom_rows and bom_rows_actual >= 1) if expected_bom_rows > 0 else (bom_rows_actual >= 1)
                if not bom_reconciled:
                    issues.append(f"Defense Line 2 BOM mismatch: BOM part rows={bom_rows_actual}, expected top-level unique components={expected_bom_rows}")

            layout_clean = bool(final_layout.get("fits", True))
            checks_summary = {
                "layout_no_collision": layout_clean,
                "views_non_empty": views_non_empty,
                "bom_reconciled": bom_reconciled,
                "formats": {k: bool(v["passed"]) for k, v in format_checks.items()},
            }
            drw_passed = views_non_empty and bom_reconciled and all(bool(v["passed"]) for v in format_checks.values())
        finally:
            if db.doc is not None:
                if Path(slddrw_path).is_file():
                    com_safe.park_saved_doc(sw_app, db.doc, str(slddrw_path), close=True, visible=True)
                else:
                    com_safe.close_doc(sw_app, db.doc)
                db.doc = None

    return {
        "id": stem,
        "source_file": str(abs_model),
        "kind": "assembly" if is_asm else "part",
        "geometry_class": geom_class,
        "slddrw_path": str(slddrw_path),
        "sheet_size": drw_inspect["sheet_size"],
        "scale": drw_inspect["scale"],
        "projection": drw_inspect["projection"],
        "standard": str(standard or "gb").strip().lower(),
        "reflow_attempts": reflow_attempts,
        "view_count": drw_inspect["view_count"],
        "views": drw_inspect["views"],
        "dimension_count": drw_inspect["dimension_count"],
        "balloon_count": drw_inspect["balloon_count"],
        "bom_row_count": bom_rows_actual,
        "exports": exports_map,
        "drawing_check": {
            "passed": drw_passed,
            "checks": checks_summary,
            "issues": issues,
        },
        "_child_parts": [str(p) for p in child_parts],
    }


def generate_drawings(
    sw_app: Any,
    file_arg: str | Path,
    task_dir: str | Path,
    cad_dir: str | Path,
    spec: dict[str, Any] | None = None,
    pack: bool = False,
    standard: str = "gb",
    projection: str | None = None,
    sheet_size: str = "auto",
    scale: str = "auto",
    template: str | Path | None = None,
    views: str | Sequence[str] | None = "auto",
    sections: Sequence[dict[str, Any]] | None = None,
    details: Sequence[dict[str, Any]] | None = None,
    formats: Sequence[str] | None = None,
    dxf_scale_1to1: bool = True,
    title_block: dict[str, Any] | None = None,
    notes: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Top-level dual-mode (Spec-linked & Standalone Spec-free) 2D drawing & pack=true cascade orchestrator."""
    tdir, cdir = Path(task_dir).resolve(), Path(cad_dir).resolve()
    mode = "spec" if spec is not None else "standalone"
    raw_file = str(file_arg).strip()
    default_bundle = ["slddrw", "pdf", "dxf", "png"]
    caller_explicit_fmts = formats is not None and [str(f).strip().lower() for f in formats if str(f).strip()] != default_bundle
    req_formats = [str(f).strip().lower() for f in (formats or default_bundle) if str(f).strip()] or list(default_bundle)
    if pack and "pdf" not in req_formats:
        req_formats = [*req_formats, "pdf"]

    def _merge_sd_opts(sd: dict[str, Any]) -> tuple[str, str, list[str]]:
        did = str(sd["id"])
        sd_sz = str(sd.get("sheet_size") or "auto")
        s_sz = sd_sz if (str(sheet_size or "auto").strip().lower() == "auto" and sd_sz.lower() != "auto") else sheet_size
        sd_fmts = [str(f).strip().lower() for f in (sd.get("formats") or ()) if str(f).strip()]
        if formats is None and sd_fmts:
            fmts = list(sd_fmts)
        elif not caller_explicit_fmts and sd_fmts:
            fmts = list(dict.fromkeys([*req_formats, *sd_fmts]))
        else:
            fmts = list(req_formats)
        if pack and "pdf" not in fmts:
            fmts.append("pdf")
        return did, s_sz, fmts

    targets: list[tuple[Path, str | None, str, list[str], bool]] = []  # (model_path, drw_id, sheet_sz, fmts, from_step)
    source_kind = "part"

    if raw_file.lower() == "all":
        if spec is None:
            raise ValueError("file='all' requires an active spec.json (--spec)")
        source_kind = "all"
        models_dir = (tdir / "models").resolve()
        spec_drws = list(spec.get("drawings") or [])
        if spec_drws:
            for sd in spec_drws:
                tk = str(sd.get("target_kind", "part")).strip().lower()
                ext = ".SLDASM" if tk == "assembly" else ".SLDPRT"
                mp = (models_dir / f"{sd['target_id']}{ext}").resolve()
                if not mp.is_file():
                    raise FileNotFoundError(f"Target 3D model for drawing '{sd['id']}' not found: {mp}")
                did, s_sz, fmts = _merge_sd_opts(sd)
                targets.append((mp, did, s_sz, fmts, False))
        else:
            for pt in spec.get("parts", []):
                pid = str(pt["id"])
                mp = (models_dir / f"{pid}.SLDPRT").resolve()
                if not mp.is_file():
                    raise FileNotFoundError(f"Declared part model '{pid}' not found for file='all': {mp}")
                targets.append((mp, pid, sheet_size, list(req_formats), False))
            for asm in spec.get("assemblies", []):
                aid = str(asm["id"])
                mp = (models_dir / f"{aid}.SLDASM").resolve()
                if not mp.is_file():
                    raise FileNotFoundError(f"Declared assembly model '{aid}' not found for file='all': {mp}")
                targets.append((mp, aid, sheet_size, list(req_formats), False))

        if not targets:
            raise FileNotFoundError(f"No built 3D models found in {models_dir} for file='all'")
    else:
        src_path = Path(raw_file).resolve()
        if not src_path.is_file():
            for cand in ((tdir / "models" / raw_file), (tdir / raw_file)):
                if cand.is_file():
                    src_path = cand.resolve(); break
        if not src_path.is_file():
            raise FileNotFoundError(f"3D model file not found: {raw_file}")
        ext = src_path.suffix.lower()
        if ext not in (".sldprt", ".sldasm", ".step", ".stp"):
            raise ValueError(f"Unsupported 3D source extension {ext!r}; expected .SLDPRT, .SLDASM, .STEP, or .STP")
        from_step = ext in (".step", ".stp")
        if from_step:
            imp = import_step_to_native(sw_app, src_path, tdir / "models")
            native_p = Path(imp["native_path"]).resolve()
            source_kind = "step"
        else:
            native_p = src_path
            source_kind = "assembly" if ext == ".sldasm" else "part"

        drw_id: str | None = native_p.stem
        eff_sheet = sheet_size
        eff_fmts = list(req_formats)
        if spec is not None:
            for sd in (spec.get("drawings") or []):
                if str(sd.get("target_id", "")).lower() == native_p.stem.lower() or str(sd.get("id", "")).lower() == native_p.stem.lower():
                    drw_id, eff_sheet, eff_fmts = _merge_sd_opts(sd)
                    break
        targets.append((native_p, drw_id, eff_sheet, eff_fmts, from_step))

    results: list[dict[str, Any]] = []
    pack_pdf_path: str | None = None

    for mp, did, s_sz, fmts, f_step in targets:
        eff_did = str(did or mp.stem).strip()
        if any(r["id"].lower() == eff_did.lower() and norm_path(r["source_file"]) == norm_path(mp) for r in results):
            continue
        res = generate_single_drawing(
            sw_app, mp, tdir, cdir,
            drawing_id=eff_did, standard=standard, projection=projection,
            sheet_size=s_sz, scale=scale, template=template,
            views=views, sections=sections, details=details,
            formats=fmts, dxf_scale_1to1=dxf_scale_1to1,
            title_block=title_block, notes=notes, imported_from_step=f_step,
        )
        child_parts = [Path(p) for p in res.pop("_child_parts", [])]
        results.append(res)

        if pack and res["kind"] == "assembly":
            pdf_pack_inputs: list[Path] = []
            if "pdf" in res["exports"]:
                pdf_pack_inputs.append(Path(res["exports"]["pdf"]))
            for cp in child_parts:
                # Avoid regenerating if already built in this batch
                existing = next((r for r in results if norm_path(r["source_file"]) == norm_path(cp)), None)
                if existing is None:
                    c_res = generate_single_drawing(
                        sw_app, cp, tdir, cdir,
                        drawing_id=cp.stem, standard=standard, projection=projection,
                        sheet_size="auto" if sheet_size == "auto" else sheet_size,
                        scale="auto" if scale == "auto" else scale,
                        template=template, views="auto", sections=None, details=None,
                        formats=fmts, dxf_scale_1to1=dxf_scale_1to1,
                        title_block=None, notes=notes, imported_from_step=f_step,
                    )
                    c_res.pop("_child_parts", None)
                    results.append(c_res)
                    if "pdf" in c_res["exports"]:
                        pdf_pack_inputs.append(Path(c_res["exports"]["pdf"]))
                elif "pdf" in existing["exports"]:
                    pdf_pack_inputs.append(Path(existing["exports"]["pdf"]))

            if pdf_pack_inputs:
                merged = merge_pdfs(pdf_pack_inputs, (tdir / "exports" / f"{res['id']}_pack.pdf").resolve())
                pack_pdf_path = merged["path"]

    return {
        "mode": mode,
        "source_file": str(Path(raw_file).resolve()) if raw_file.lower() != "all" and Path(raw_file).exists() else raw_file,
        "source_kind": source_kind,
        "task_dir": str(tdir),
        "pack": bool(pack),
        "pack_pdf": pack_pdf_path,
        "drawings": results,
    }

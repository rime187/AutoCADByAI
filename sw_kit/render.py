"""Multi-view PNG rendering (fast SaveBMP->zlib PNG) and interference-highlight focused rendering."""
from __future__ import annotations

import json, os, re, struct, zlib
from contextlib import suppress
from pathlib import Path
from typing import Any, Sequence

from . import com_safe
from .com_safe import call_method, empty_dispatch, ensure_graphics_on, get_val, to_list

STANDARD_VIEW_CANDIDATES: dict[str, list[str]] = {
    "front": ["*Front", "*前视", "*正面", "*Vorne", "*Face"], "back": ["*Back", "*后视", "*背面", "*Hinten", "*Arrière"],
    "left": ["*Left", "*左视", "*左面", "*Links", "*Gauche"], "right": ["*Right", "*右视", "*右面", "*Rechts", "*Droite"],
    "top": ["*Top", "*上视", "*平面", "*Oben", "*Dessus"], "bottom": ["*Bottom", "*下视", "*底面", "*Unten", "*Dessous"],
    "iso": ["*Isometric", "*等轴测", "*等角投影", "*Isometrisch", "*Isométrique"],
}
def _standard_view_id(view_key: str) -> int:
    key = "iso" if (k := str(view_key).strip().lower()) == "isometric" else k
    ids = {"front": com_safe.SW_VIEW_FRONT, "back": com_safe.SW_VIEW_BACK, "left": com_safe.SW_VIEW_LEFT, "right": com_safe.SW_VIEW_RIGHT, "top": com_safe.SW_VIEW_TOP, "bottom": com_safe.SW_VIEW_BOTTOM, "iso": com_safe.SW_VIEW_ISO}
    if key not in ids: raise ValueError(f"Unsupported view key {view_key!r}; expected one of {list(STANDARD_VIEW_CANDIDATES)}")
    return ids[key]

def _show_standard_view(doc: Any, view_key: str, view_names: Sequence[str] | None = None) -> str:
    """Use language-independent swStandardViews_e (SW 2021-2026) with GetModelViewNames fallback."""
    vid = _standard_view_id(view_key)
    try:
        call_method(doc, "ShowNamedView2", "", vid)
        return f"swStandardViews_e({vid})"
    except Exception:
        resolved = resolve_standard_view_from_names(view_names if view_names is not None else to_list(get_val(doc, "GetModelViewNames")), view_key)
        call_method(doc, "ShowNamedView2", resolved, -1)
        return resolved
_SAFE_TAG_RE = re.compile(r"[^A-Za-z0-9_.-]+")

def _safe_tag(text: str, max_len: int = 24) -> str:
    return (_SAFE_TAG_RE.sub("_", str(text or "").replace("/", "_")).strip("_") or "comp")[:max_len]

def _png_chunk(tag: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)

def _bmp_to_png(bmp_path: str, png_path: str) -> None:
    data = Path(bmp_path).read_bytes()
    if len(data) < 54 or data[:2] != b"BM": raise ValueError("Invalid BMP header")
    pix_off, (w, h_s), (bpp, comp) = struct.unpack_from("<I", data, 10)[0], struct.unpack_from("<ii", data, 18), struct.unpack_from("<HI", data, 28)
    h, top_down = abs(h_s), h_s < 0
    if w <= 0 or h <= 0 or bpp not in (24, 32) or comp not in (0, 3): raise ValueError(f"Unsupported BMP format w={w} h={h} bpp={bpp} comp={comp}")
    step, stride = bpp // 8, ((w * (bpp // 8)) + 3) & ~3
    if pix_off + stride * h > len(data): raise ValueError("Truncated BMP pixel buffer")
    mv, row_out = memoryview(data), w * 3
    raw = bytearray(h * (1 + row_out))
    for y in range(h):
        so = pix_off + (y if top_down else (h - 1 - y)) * stride
        row, do = mv[so : so + w * step], y * (1 + row_out) + 1
        raw[do : do + row_out : 3] = row[2::step]
        raw[do + 1 : do + row_out : 3] = row[1::step]
        raw[do + 2 : do + row_out : 3] = row[0::step]
    Path(png_path).write_bytes(b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + _png_chunk(b"IDAT", zlib.compress(raw, 1)) + _png_chunk(b"IEND", b""))

def _capture_png(sw_app: Any, doc: Any, png_path: str) -> None:
    tmp_bmp = str(Path(png_path).with_suffix(".tmp.bmp"))
    try:
        if bool(call_method(doc, "SaveBMP", tmp_bmp, 1280, 720)) and os.path.isfile(tmp_bmp):
            _bmp_to_png(tmp_bmp, png_path); return
    except Exception:
        pass
    finally:
        with suppress(OSError):
            if os.path.exists(tmp_bmp): os.remove(tmp_bmp)
    com_safe.save_as(doc, png_path, options=com_safe.SW_SAVE_OPT_SILENT, sw_app=sw_app)

def _prep_render_doc(sw_app: Any, doc: Any, abs_path: str) -> None:
    ensure_graphics_on(doc, sw_app)
    com_safe.activate_doc(sw_app, doc, abs_path)
    if Path(abs_path).suffix.lower() == ".sldasm" and com_safe.get_warm_pool() is None:
        with suppress(Exception): call_method(doc, "ResolveAllLightWeightComponents", False)
    call_method(doc, "ViewDisplayShaded")

def resolve_standard_view_from_names(available_names: Sequence[str], requested_key: str) -> str:
    key = "iso" if (k := str(requested_key).strip().lower()) == "isometric" else k
    if key not in STANDARD_VIEW_CANDIDATES: raise ValueError(f"Unsupported view key {requested_key!r}; expected one of {list(STANDARD_VIEW_CANDIDATES)}")
    avail = [str(n) for n in available_names]
    for cand in STANDARD_VIEW_CANDIDATES[key]:
        if cand in avail: return cand
    raise RuntimeError(f"Standard view '{key}' not found in GetModelViewNames()={avail}; expected one of {STANDARD_VIEW_CANDIDATES[key]}")

def resolve_standard_view(doc: Any, requested_key: str) -> str:
    return resolve_standard_view_from_names(to_list(get_val(doc, "GetModelViewNames")), requested_key)

def render_views(sw_app: Any, file_path: str | Path, out_dir: str | Path, views: Sequence[str] | None = None) -> dict[str, Any]:
    abs_file, out_path = str(Path(file_path).resolve()), Path(out_dir).resolve()
    out_path.mkdir(parents=True, exist_ok=True)
    req_views = [s for v in (views or ["iso", "front", "top", "right"]) if (s := str(v).strip().lower())]
    stem, images = Path(abs_file).stem, []
    with com_safe.borrow_doc(sw_app, abs_file, visible=True) as doc:
        _prep_render_doc(sw_app, doc, abs_file)
        view_names = to_list(get_val(doc, "GetModelViewNames"))
        for view_key in req_views:
            call_method(doc, "ClearSelection2", True)
            resolved = _show_standard_view(doc, view_key, view_names)
            call_method(doc, "ViewZoomtofit2"); call_method(doc, "GraphicsRedraw2")
            png_path = str(out_path / f"{stem}_{view_key}.png")
            _capture_png(sw_app, doc, png_path)
            images.append({"view": view_key, "resolved_view": resolved, "path": png_path})
    return {"file": abs_file, "out_dir": str(out_path), "images": images}

def focus_interferences(sw_app: Any, asm_path: str | Path, interferences: Sequence[dict[str, Any]], out_dir: str | Path, max_shots: int = 8) -> tuple[list[str], str | None]:
    if not interferences or max_shots <= 0: return [], None
    abs_asm, out_path = str(Path(asm_path).resolve()), Path(out_dir).resolve()
    out_path.mkdir(parents=True, exist_ok=True)
    asm_stem, shots, rows, orig_vis = Path(abs_asm).stem, [], [], []
    with com_safe.borrow_doc(sw_app, abs_asm, options=com_safe.SW_OPEN_SILENT | com_safe.SW_OPEN_OVERRIDE_LIGHTWEIGHT, writable=True, visible=True) as doc:
        try:
            _prep_render_doc(sw_app, doc, abs_asm)
            by_name = {}
            for c in to_list(call_method(doc, "GetComponents", False)):
                if (cname := str(get_val(c, "Name2") or "")): by_name.setdefault(cname.lower(), c)
                orig_vis.append((c, int(get_val(c, "Visible"))))
            for idx, itf in enumerate(sorted(interferences, key=lambda x: float(x.get("volume_mm3", 0.0)), reverse=True)[:max_shots], 1):
                na, nb = str(itf.get("name_a", "")), str(itf.get("name_b", ""))
                ca, cb = by_name.get(na.lower()), by_name.get(nb.lower())
                if ca is None and cb is None: continue
                keep: set[str] = set()
                for comp in (ca, cb):
                    cur = comp
                    while cur is not None:
                        try: keep.add(str(get_val(cur, "Name2") or "").lower()); cur = get_val(cur, "GetParent")
                        except Exception: break
                for comp, _ in orig_vis:
                    comp.Visible = com_safe.SW_COMPONENT_VISIBLE if str(get_val(comp, "Name2") or "").lower() in keep else com_safe.SW_COMPONENT_HIDDEN
                call_method(doc, "ClearSelection2", True)
                sel = (ca is not None and bool(call_method(ca, "Select4", False, empty_dispatch(), False)))
                sel = (cb is not None and bool(call_method(cb, "Select4", sel, empty_dispatch(), False))) or sel
                _show_standard_view(doc, "iso")
                try: call_method(doc, "ViewZoomToSelection" if sel else "ViewZoomtofit2")
                except Exception: call_method(doc, "ViewZoomtofit2")
                call_method(doc, "GraphicsRedraw2")
                png_path = str(out_path / f"{asm_stem}_interf_{idx:02d}_{_safe_tag(na)}__{_safe_tag(nb)}.png")
                _capture_png(sw_app, doc, png_path); shots.append(png_path)
                rows.append({"file": Path(png_path).name, "path": png_path, "assembly": asm_stem, "name_a": na, "name_b": nb, "volume_mm3": round(float(itf.get("volume_mm3", 0.0)), 3)})
        finally:
            with suppress(Exception): call_method(doc, "ClearSelection2", True)
            for comp, vis in orig_vis:
                with suppress(Exception): comp.Visible = vis
            with suppress(Exception): call_method(doc, "GraphicsRedraw2")
    manifest_path = None
    if rows:
        mf, merged = out_path / "interferences_manifest.json", []
        if mf.is_file():
            with suppress(Exception): merged = [r for r in json.loads(mf.read_text(encoding="utf-8")).get("items", []) if str(r.get("assembly", "")).lower() != asm_stem.lower()]
        merged.extend(rows)
        mf.write_text(json.dumps({"total": len(merged), "items": merged}, indent=2, ensure_ascii=False), encoding="utf-8")
        manifest_path = str(mf)
    return shots, manifest_path

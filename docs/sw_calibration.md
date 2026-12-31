# SolidWorks 2021–2026 API & Runtime Calibration (`sworks-mcp`)

> **Supported Versions**: SolidWorks **2021 (`29.x`) through 2026 (`34.x`)** (`RevisionNumber major = Year - 1992`), dynamically calibrated via `<solidworks_dir>\swconst.tlb`, with live end-to-end verification on SolidWorks 2023 (`31.5.0`) and official API alignment against `help.solidworks.com` for 2021–2026.  
> **Scope**: Full **3D + 2D engineering loop** — parametric 3D parts (`.SLDPRT`), assemblies (`.SLDASM`), geometry/interference/drawing verification (`cad_verify`), multi-view renders (`cad_render`), AP214 STEP / STL export (`StepCheck`), GB/ISO/ANSI 2D engineering drawings (`.SLDDRW`, `cad_drawing`, `DrawingBuilder`), BOM & `AutoBalloon5`, `pack=true` multi-page PDF drawing packs, `1:1` DXF/DWG & PDF export (`DrawingCheck`), and direct `.STEP/.STP` import-to-2D drawing generation. External STEP reverse-engineering into parametric 3D feature trees remains out of scope.

---

## 0. Multi-Version Support Matrix (SolidWorks 2021–2026, `sw_kit/compat.py` & `src/config.rs`)

| Release | Major Rev | Version-Specific ProgID | Registry Setup Key (`HKLM`) | User Templates (`HKCU`) | Notes |
|---|---:|---|---|---|---|
| **SOLIDWORKS 2021** | `29` | `SldWorks.Application.29` | `SOFTWARE\SolidWorks\SOLIDWORKS 2021\Setup` | `Software\SolidWorks\SOLIDWORKS 2021\Document Templates` | Supports `SaveAs3`, `CreateMassProperty2`, `FeatureLinearPattern5` |
| **SOLIDWORKS 2022** | `30` | `SldWorks.Application.30` | `SOFTWARE\SolidWorks\SOLIDWORKS 2022\Setup` | `Software\SolidWorks\SOLIDWORKS 2022\Document Templates` | Adds Custom Property upgrade API |
| **SOLIDWORKS 2023** | `31` | `SldWorks.Application.31` | `SOFTWARE\SolidWorks\SOLIDWORKS 2023\Setup` | `Software\SolidWorks\SOLIDWORKS 2023\Document Templates` | Live-verified baseline host (`31.5.0`) |
| **SOLIDWORKS 2024** | `32` | `SldWorks.Application.32` | `SOFTWARE\SolidWorks\SOLIDWORKS 2024\Setup` | `Software\SolidWorks\SOLIDWORKS 2024\Document Templates` | Adds `IAdvancedSaveAsOptions::SaveAsPreviousVersion` (2023/2022) |
| **SOLIDWORKS 2025** | `33` | `SldWorks.Application.33` | `SOFTWARE\SolidWorks\SOLIDWORKS 2025\Setup` | `Software\SolidWorks\SOLIDWORKS 2025\Document Templates` | Reload/component perf updates; `SaveAsPreviousVersion` (2024/2023) |
| **SOLIDWORKS 2026** | `34` | `SldWorks.Application.34` | `SOFTWARE\SolidWorks\SOLIDWORKS 2026\Setup` | `Software\SolidWorks\SOLIDWORKS 2026\Document Templates` | Adds `IDSPBRMaterial`; `SaveAsPreviousVersion` (2025/2024) |

- **Runtime `swconst.tlb` Enum Loading**: On config load, `sw_kit/compat.py` reads `<solidworks_dir>\swconst.tlb` via `pythoncom.LoadTypeLib` (~2 ms, cached) to populate exact enum integers (`swInputDimValOnCreate`, `swStepAP`, `swSTLComponentsIntoOneFile`, `swViewAnimationSpeed`, `swStandardViews_e`, etc.) for whichever 2021–2026 release is installed.
- **Official Active APIs with Fallbacks**:
  - `IModelDocExtension::SaveAs3` (7 args, active across 2021–2026, both `ExportData` and `AdvancedSaveAsOptions` marshaled as `VT_DISPATCH(None)`), falling back to 6-arg `SaveAs` only if absent.
  - `IModelDocExtension::CreateMassProperty2` (`IMassProperty2`, `UseSystemUnits=True`), falling back to `CreateMassProperty` if needed.
  - Language-independent `ShowNamedView2("", swStandardViews_e)` (`1..7`), falling back to `GetModelViewNames()` localized matching.
  - `AddMate5` (`err == swAddMateError_NoError == 1`), with `CreateMateData` + `CreateMate` fallback.
  - `DocumentVisible(False)` safety boundary: **SAFE** for part inspect, `AssemblyBuilder.build_fixed`, and STEP export; **UNSAFE** for `PartBuilder` sketching (`ActiveSketch` returns `None`), `DrawingDoc` (`.SLDDRW` view outlines, `AutoBalloon5`, `inspect`, and `PDF`/`DXF`/`PNG` export), `InterferenceDetectionManager` (returns `None`), `render`, and `.STL` `SaveAs3` (hard-crashes with `0x800706BE` `RPC_S_CALL_FAILED`).
  - Assembly STL export temporarily enables `swSTLComponentsIntoOneFile` (`72`) and restores in `finally` so assemblies output a single `<stem>.stl`.

---

## 1. 3D Part Modeling & Sketching (`sw_kit/part.py`)

### 1.1 Units & Reference Planes
- SolidWorks COM APIs operate in **meters (`m`)** and **radians (`rad`)**. All `sw_kit` builders accept **millimeters (`mm`)** and **degrees (`deg`)**, converting with `MM = 0.001`.
- Standard reference planes must be resolved by feature traversal of the first 3 `RefPlane` features (language-independent) rather than hardcoded localized names:
  - `plane_idx = 0` → Front / XY (normal `+Z`)
  - `plane_idx = 1` → Top / XZ (normal `+Y`)
  - `plane_idx = 2` → Right / YZ (normal `+X`)
- **Offset planes**: Positive offset moves along the plane normal; negative offset requires `OptionFlip` in `InsertRefPlane`.

### 1.2 Sketch Coordinate Mapping & `AddToDB`
- Verified plane sketch coordinate mapping `(u, v)` in mm to local sketch coordinates `(lx, ly)` in meters:
  - `plane_idx == 0` (Front XY): `(X, Y) → (X, Y)`
  - `plane_idx == 1` (Top XZ): `(X, Z) → (X, -Z)`
  - `plane_idx == 2` (Right YZ): `(Z, Y) → (-Z, Y)`
  - `arc(uc, vc, u1, v1, u2, v2, direction)`: flip `direction` (`-direction`) when `plane_idx > 0`.
- **`SketchManager.AddToDB = True`**:
  - Must be enabled during programmatic sketch creation to bypass interactive snap/inferencing and auto-merge endpoints cleanly.
  - Disable (`AddToDB = False`), capture `SketchManager.ActiveSketch` (especially important when trailing features exist), and call `InsertSketch(True)` to exit cleanly.
- **Planar face sketching (`Sk.OnFace`)**:
  - Verify `face.GetSurface().IsPlane()`, select face, call `InsertSketch(True)` with `AddToDB = True`, and project model 3D coordinates `(x, y, z)` to sketch 2D coordinates via `Sketch.ModelToSketchTransform`.

### 1.3 Features, Cuts, Dimensions & Patterns
- **Extrude / Cut direction flags**: `FeatureCut4` `Flip` is opposite to boss extrusion (`Flip = False` cuts along `-normal`).
- **Two-sided Through-All cut (`cut_thru(dir=0)`)**:
  - **CRITICAL**: Must pass `Sd = False` (both directions) with `T1 = swEndCondThroughAll` and `T2 = swEndCondThroughAll`. Passing `Sd = True` with `ThroughAllBoth` **silently fails** in SolidWorks 2023.
- **Scoped multi-body cut (`FeatureCut4`)**:
  - Select sketch with `Mark = 0` and target `Body2` with **`Mark = 8`** (`Body2.Select2` + `SelectData.Mark = 8`); set `UseFeatScope = True`, `UseAutoSelect = False`. (`Mark = 1/2/4` returns `null`). Re-acquire `Body2` references after cuts because feature operations can rename bodies.
- **Dimension readback & unit enum (`IDimension.GetType()`)**:
  - `IDimension.GetType()` returns **`swDimensionParamType_e`** (`0 = DoubleLinear → mm`, `1 = DoubleAngular → deg`, `2 = Integer → count`), **NOT** `swDimensionType_e` (which is only for `IDisplayDimension.Type2`). Misusing `swDimensionType_e` leaves lengths in meters or treats angles as millimeters.
  - After `SetSystemValue3`, read back and verify `|actual - expected| <= 1e-6`.
- **Feature selection marks**:
  - `FeatureLinearPattern5`: `dir1` Mark `1`, `dir2` Mark `2`, seed features Mark `4`.
  - `FeatureCircularPattern4`: axis/cylindrical face Mark `1`, seed features Mark `4`.
  - `InsertMirrorFeature2`: seed features Mark `1`, mirror plane/face Mark `2`.
  - `InsertFeatureChamfer`: edges Mark `0` (`swChamferAngleDistance = 1`).
  - `FeatureFillet3`: edges Mark `1`.
- **Cylindrical face axis selection (`AxisFromCylinder`)**:
  - Do not use coordinate-based `SelectByID2` (sensitive to viewport camera orientation). Enumerate `Body2.GetFaces()` and match `Surface.CylinderParams` `(origin, axis, radius)` directly.
- **Instant3D `GetTypeName2()` compatibility**:
  - When `Feature.GetTypeName2()` returns `"ICE"` (Instant3D wrapper), fall back to `Feature.GetTypeName()` for the underlying feature type (e.g., `"Cut"`).
- **Custom properties & material**:
  - Unregistered `.sldmat` files cannot be loaded via API; assign a library material, optionally apply `MassProperty.SetOverrideMassValue` + `OverrideMass = True`, and write custom properties (`Code`/`Name`/`Material`) **before** saving so they persist to disk.
- **Occasional null feature returns**:
  - SolidWorks COM feature APIs do **not** throw exceptions on invalid geometry or transient state; they return `null` or silently do nothing. Enforce the 3+1 lines of defense (Section 6).

---

## 2. 3D Assembly & Mates (`sw_kit/assembly.py`)

- **Transform matrix convention (`Xf`)**:
  - `ArrayData[0..2]` is the **local X axis** in parent coordinates (**row-vector convention**, NOT column-vector):
    `[Xx, Xy, Xz,  Yx, Yy, Yz,  Zx, Zy, Zz,  Tx_m, Ty_m, Tz_m,  1.0, 0.0, 0.0, 0.0]`
  - `Tx, Ty, Tz` are in **meters**.
- **Batch transform assembly (`AddComponents3`)**:
  - Does not require referenced `.SLDPRT` files to be pre-opened in memory, avoiding the ~34 open-document ceiling.
  - Note: the 3rd array argument is `CoordinateSystemNames` (`""` per component), NOT configuration names.
  - Save the new `.SLDASM` at its target path prior to or during build so component paths resolve cleanly.
- **Mandatory `FixComponent` readback (`EnsureFixed`)**:
  - Bulk-selecting all components and calling `FixComponent()` occasionally leaves some components unfixed. Always iterate `GetComponents(True)` after fixing, check `c.IsFixed()`, individually re-select (`c.Select4(False, None, False)`) and re-fix any unfixed components, and fail if still unfixed.
- **Top-level rebuild only (`ForceRebuild3(True)`)**:
  - **CRITICAL**: Never call `ForceRebuild3(False)` on assemblies; full rebuild refreshes in-memory rebuild stamps on referenced parts without saving them, causing `NeedsRegen` warnings when reopening. Always call `ForceRebuild3(True)`.
- **Mate-based assembly (`AddComponent5` + `AddMate5`)**:
  - Referenced parts **must be pre-opened** (`OpenDoc6`) before `AddComponent5`.
  - Always call `ActivateDoc3` on the assembly before `SelectByID2` and `AddMate5` (they operate on the active document).
  - **`AddMate5` success code**: `swAddMateError_NoError == 1` (NOT `0`!). Always compare `err == 1`.
- **Floating component criterion**:
  - A component is considered floating when it is top-level, unsuppressed, `not c.IsFixed()`, and `len(c.GetMates() or []) == 0`.
- **Interference detection (`InterferenceDetectionManager`)**:
  - Set `TreatCoincidenceAsInterference = False`, `TreatSubAssembliesAsComponents = False`, `IncludeMultibodyPartInterferences = False`.
  - `GetInterferences()` may return `None` when zero interferences exist; always call `idm.Done()` in `finally`.

---

## 3. Concave Cylindrical Hole Readback & Inspection (`sw_kit/inspect.py`)

- **Do NOT** rely solely on `FaceInSurfaceSense()` or heuristic bounding boxes for holes:
  1. Enumerate solid bodies (`GetBodies2(0, True)`) → `GetFaces()`, filtering `Surface.IsCylinder()`.
  2. Read `CylinderParams` `[ox, oy, oz, ax, ay, az, r]` (meters) and `Face2.GetUVBounds()` `[u0, u1, v0, v1]`.
  3. Evaluate surface at midpoint `(u, v) = ((u0+u1)/2, (v0+v1)/2)` via `Surface.Evaluate(u, v, 1, 1)`, which returns **15 floats**: `pt = eval[0..2]` (m), derivatives `eval[3..11]`, and unit surface normal `n = eval[12..14]`.
  4. Compute radial vector `radial = (pt - origin) - dot(pt - origin, axis_hat) * axis_hat`, and inward/outward orientation:
     `orientation = dot(radial, n) * (-1.0 if face.FaceInSurfaceSense() else 1.0)`
  5. Require `orientation < -1e-12` to confirm a **concave** cylindrical hole wall (not an external boss/shaft).
  6. Enumerate `face.GetEdges()`, skipping seam line edges (`Curve.IsLine()`), and require circular edges (`Curve.IsCircle()`) whose `GetCurveParams3()` angular span satisfies `||umax - umin| - 2*pi| < 1e-5` (full closed circle, avoiding split/partial cylinder ambiguity).
  7. Require two circular end edges at distinct axial projections (`|proj1 - proj0| > 1e-6 m`), compute `center_mm = (end0 + end1) / 2`, axis (`"X"`, `"Y"`, `"Z"`, or `"CUSTOM"`), and `diameter_mm = 2 * r_mm`.
- **Bounding box guard**: Only call `GetPartBox(True)` when `body_count > 0`.

---

## 4. COM Marshaling, Rendering Views & AP214 STEP Export (`com_safe.py`, `render.py`, `export.py`)

### 4.1 Python `win32com` / `VARIANT` Rules
- **Apartment**: Wrap every COM worker lifecycle with `pythoncom.CoInitialize()` / `CoUninitialize()`.
- **Explicit `VARIANT` marshaling**:
  - `ref int` / `out int` → `VARIANT(VT_BYREF | VT_I4, 0)`.
  - `out bool` (e.g., `IFeature::GetErrorCode2`) → `VARIANT(VT_BYREF | VT_BOOL, False)`.
  - `ExportData` / `ImportData` in `IModelDocExtension.SaveAs` / `OpenDoc6` → **`VARIANT(VT_DISPATCH, None)`** (`empty_dispatch()`). Passing raw Python `None` can marshal as `VT_EMPTY` and trigger `DISP_E_TYPEMISMATCH`, causing silent fallback or exporting the wrong active document!
  - Typed arrays → `VARIANT(VT_ARRAY | VT_R8, ...)` for transforms/floats; `VARIANT(VT_ARRAY | VT_BSTR, ...)` for string lists.
- **Document activation & `CloseDoc` retry**:
  - Activate the target document (`ActivateDoc3`) and verify `doc.GetPathName()` before exporting.
  - `CloseDoc` may require trying title, file stem, and full filename if `GetOpenDocumentByName(path)` remains non-None.

### 4.2 Standard Views (`render.py`)
- Primary language-independent path across SolidWorks 2021–2026: call `doc.ShowNamedView2("", view_id)` using `swStandardViews_e` (`*Front = 1`, `*Back = 2`, `*Left = 3`, `*Right = 4`, `*Top = 5`, `*Bottom = 6`, `*Isometric = 7`).
- Fallback path: SolidWorks 2023 on Chinese-UI Windows hosts still returns English names from `GetModelViewNames()` (`*Front`, `*Back`, `*Left`, `*Right`, `*Top`, `*Bottom`, `*Isometric`), whereas some localized configurations expose localized view names. Never hardcode `*前视` alone — query `doc.GetModelViewNames()` and resolve each view key against both English and localized candidates (`["*Front", "*前视"]`, `["*Isometric", "*等轴测"]`, etc.), failing loudly if neither succeeds.

### 4.3 AP214 STEP Export & `StepCheck` (`export.py`)
- **AP214 color/appearance export**:
  - AP203 does not retain colors. Temporarily set user preferences `swStepAP = 214`, `swStepExportFaceEdgeProps = True`, `swStepExportAppearances = True`, backing up original values to `.cad/sw_export_prefs_orig.json` and restoring + readback-verifying in `finally`.
- **Hidden components**: SolidWorks omits hidden assembly components from STEP output. Open assembly non-readonly (`swOpenDocOptions_Silent`), resolve lightweight components (`ResolveAllLightWeightComponents(False)`), ensure visibility before export, export with `swSaveAsOptions_Silent | swSaveAsOptions_Copy` (`3`), and close **without saving**.
- **STEP Unicode escapes & `StepCheck`**:
  - SolidWorks encodes non-ASCII product names in STEP using `\X2\<UTF-16BE hex>\X0\` and doubles apostrophes (`''`).
  - `StepCheck` reads the exported `.step` file (`latin-1`), verifies `ISO-10303-21` header, checks `MANIFOLD_SOLID_BREP` count > 0, decodes `PRODUCT('...')` names, and verifies the root stem and all referenced assembly component stems (with exact `stem` or `stem_config` matching, no loose prefix matching).

---

## 5. Session Lifecycle, ROT Matching & Host Hazards (`session.py`, `src/config.rs`)

### 5.1 Dedicated Instance & ROT Attachment
- **Never attach to user SolidWorks windows**: Launch a dedicated `SLDWORKS.exe` and record **`PID` + Win32 process creation time (`GetProcessTimes` `lpCreationTime`)** in `.cad/sw_pid.txt`. Both PID and creation time (plus executable path) must match before attaching, recycling, or shutting down (prevents PID reuse collisions).
- **ROT integer matching**: Enumerate `GetRunningObjectTable(0)`, match `r"SolidWorks_PID_(\d+)(?!\d)"`, and compare `int(m.group(1)) == pid` (**never** use substring matching, which confuses `PID_123` with `PID_1234`).
- **Detached launch (no pipe inheritance)**: Launch `SLDWORKS.exe` detached (`DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP`, `stdin/stdout/stderr = DEVNULL`, `close_fds=True`, equivalent to C# `UseShellExecute = true`) so SolidWorks outliving short-lived CLI/Python runners does not hold stdout/stderr pipes open.

### 5.2 User Preferences, Directory Locks & Memory Recycling
- **Python discovery & `WindowsApps` stub filtering**: Never invoke the `%LOCALAPPDATA%\Microsoft\WindowsApps\python.exe` Microsoft Store stub (returns exit code 49/9009 in non-interactive shells). With `"python": "auto"` in `sworks.json` (default), `src/config.rs` discovers a real 64-bit Python 3.x interpreter via `HKCU`/`HKLM` `PythonCore` registry keys and standard install locations while explicitly filtering out `Microsoft\WindowsApps\`; you may also pin an explicit Python executable path in `sworks.json`.
- **User preference backup/restore**: Suppress dimension input popups (`swInputDimValOnCreate`, `.cad/sw_pref_orig.txt`), view/sketch animations (`.cad/sw_anim_prefs_orig.json`), STEP AP214 settings (`.cad/sw_export_prefs_orig.json`), `1:1` DXF output settings (`.cad/sw_dxf_prefs_orig.json`), and drawing print-capture PNG settings (`.cad/sw_img_prefs_orig.json`) during automation; restore + readback-verify + **delete** all backup files on finalize/shutdown.
- **Working directory lock release (`ReleaseDir`)**: SolidWorks locks the current working directory of opened/saved files against deletion/renaming. Call `sw_app.SetCurrentWorkingDirectory(tempfile.gettempdir())` before deleting run/scratch directories or disconnecting.
- **Memory recycle threshold**: Long sessions grow private memory until `0x800706BA` RPC crash; recycle dedicated SolidWorks proactively above configured threshold (`sw_memory_recycle_gb = 3.5` in `sworks.json`).

### 5.3 Host-Specific Hazards (GBK `MAX_PATH` & Wintun Leak)
- **GBK `MAX_PATH` limit**: SolidWorks 2023 internal routines can hang (`GetPolylines7`/view ops) when model paths reach `>= 260` bytes under ANSI CP936 (GBK). Keep repository root shallow; pre-check longest predicted `.SLDPRT`/`.SLDASM` path bytes using `GetACP()` + `WideCharToMultiByte` (`>= 260` fail, `223..259` warn, `<= 222` verified safe).
- **Wintun / macless virtual adapter leak (~150 MB/s)**: On startup, SolidWorks `SLDMFCU.dll` queries WMI `Win32_NetworkAdapterConfiguration WHERE IPEnabled=TRUE` for `Description` and `MACAddress`. Active macless Layer-3 `wintun` / TUN virtual adapters (`IF_TYPE=53`, `MACAddress=NULL`) can trigger a 100% CPU loop in `fastprox.dll` leaking ~150 MB/s. `cad doctor` and `session.start()` detect active macless IP adapters and warn before launch.

---

## 6. The 3+1 Lines of Defense Against Silent COM Failures

Because SolidWorks COM feature methods return `null` or no-op silently on invalid inputs, `sw_kit` and `cad_verify` enforce:
1. **Per-feature volume check**: Boss extrudes/additive revolves must strictly increase volume (`v1 > v0 + 1e-3`); cuts/chamfers must strictly decrease volume (`v1 < v0 - 1e-3`).
2. **Orphan sketch check**: Pre-save validation rejects any unsuppressed `ProfileFeature` sketch with zero child features.
3. **Body count & feature error check**: Pre-save validation verifies `body_count` matches design expectation and every feature has `GetErrorCode2() == 0`.
4. **Assembly interference + geometry & 2D drawing readback (`cad_verify`)**: Independent readback verifies part volume, bbox spans, unordered 1-to-1 concave hole centers/axes/diameters, assembly component counts, zero floating components, zero unintended interferences, and optional `drawings[]` contracts (view count, dimension count, BOM rows, balloons, and `DrawingCheck`).

---

## 7. 2D Engineering Drawings, BOM/Balloons & 1:1 DXF/PDF Export (`sw_kit/drawing.py`, `export.py`, `inspect.py`)

### 7.1 `DocumentVisible(True)` Mandatory for `DrawingDoc`
- **CRITICAL**: Never call `DocumentVisible(False, swDocDRAWING)` when creating, inspecting, or exporting `.SLDDRW` documents. Under `DocumentVisible(False)`, SolidWorks fails to evaluate `IView::GetOutline()` sheet bounding boxes reliably, skips `AutoBalloon5` magnetic leader layout, and produces blank or stale `SaveAs3` print-capture PNG / `SaveBMP` / DXF / PDF projections.
- Keep `visible=True` throughout `DrawingDoc` creation, inspection, and export, using `fast_ui` / disabled view animation preferences to suppress unnecessary viewport redraw overhead.

### 7.2 Sheet Templates, `SetupSheet5` & First-Angle vs Third-Angle Projection
- Resolve drawing templates (`gb_a4`..`gb_a0.drwdot` or `swDefaultTemplateDrawing`) and sheet formats (`lang\*\sheetformat\a4 - gb.slddrt`..`a0 - gb.slddrt`, `iso`, `ansi`, `din`) dynamically across SolidWorks 2021–2026 installations.
- Configure paper size (`A4` `297×210` mm, `A3` `420×297` mm, `A2` `594×420` mm, `A1` `841×594` mm, `A0` `1189×841` mm), scale numerator/denominator (representing fractional GB scales such as `1:2.5` as integer ratio `(2, 5)` so COM integer/float parameters marshal exact ratios), and projection standard via `IDrawingDoc::SetupSheet5` / `ISheet::SetProperties2`:
  - Explicitly enforce `swFirstAngleProjection` (`1`) for `"gb"` and `"iso"` standards, and `swThirdAngleProjection` (`2`) for `"ansi"` (unless explicitly overridden via `projection="first_angle"|"third_angle"`), ensuring deterministic orthographic unfolding (`CreateDrawViewFromModelView3` + `CreateUnfoldedViewAt3`) even when falling back to an English blank template.

### 7.3 `IView::GetOutline()` Collision Detection & GB Scale/Sheet Auto-Reflow
- Query `IView::GetOutline()` (`[xmin, ymin, xmax, ymax]` in meters in sheet coordinates) for every placed orthographic, isometric, section (`CreateSectionViewAt5`), and detail (`CreateDetailViewAt4`) view.
- Validate non-overlapping clearances across all view outlines, sheet borders, the bottom-right title block, the GB BOM table, and the `"技术要求"` notes block.
- When any outline overflows the drawable safe zone or collides with another region, automatically reflow by stepping down along the GB standard scale sequence (`5:1, 2:1, 1:1, 1:2, 1:2.5, 1:5, 1:10, 1:20, 1:50`) or upgrading the paper format (`A4 -> A3 -> A2 -> A1 -> A0`; BOM assemblies start at `>= A3`).

### 7.4 `InsertModelAnnotations3` + B-Rep Fallback Dimensioning & STEP Auto-Import
- **Native `.SLDPRT` models**: Insert centermarks and centerlines automatically, import deduplicated driving feature and hole callout annotations via `IModelDocExtension::InsertModelAnnotations3`, supplement missing X/Y/Z overall envelope dimensions, and stagger dimension text bounding boxes outward by layer to prevent label overlap.
- **External `.STEP`/`.STP` inputs & B-Rep fallback**: Silently import `.step`/`.stp` files via `ISldWorks::GetImportFileData` + `ISldWorks::LoadFile4` (with `OpenDoc6` fallback) into native `.SLDPRT`/`.SLDASM` working files, then dimension directly from B-Rep topology (overall bounding box spans, concave cylindrical through-hole diameters/centers, and axisymmetric stepped cylinder diameters/segment lengths).

### 7.5 `InsertBomTable4` + `AutoBalloon5` & BOM Component Reconciliation
- Resolve BOM table templates (`<solidworks_dir>\lang\*\gb-bom-material.sldbomtbt` with fallback to `bom-standard.sldbomtbt`), anchor top-level BOM tables (`swBomType_TopLevelOnly`, `swBOMConfigurationAnchor_BottomRight`) directly above the title block via `IView::InsertBomTable4`, and place aligned callout balloons via `IDrawingDoc::AutoBalloon5`.
- Reconcile `bom_part_row_count` against unique top-level unsuppressed components in the referenced `.SLDASM`, and verify non-zero projected `visible_edge_count` on orthographic views (`inspect.py` reads back sheet metadata, view outlines/edge counts, dimensions, balloons, notes, and `ITableAnnotation` BOM rows).

### 7.6 `1:1` DXF & Print-Capture PNG Preference Backup/Restore (`.cad/sw_dxf_prefs_orig.json`, `.cad/sw_img_prefs_orig.json`) & `DrawingCheck`
- **Full-Sheet Print-Capture PNG (`SaveAs3`)**: Calling `doc.SaveBMP` on a `DrawingDoc` captures the MDI viewport shifted by the left FeatureManager pane, clipping ~12% off the right side of the sheet. Always export `_drw.png` via `IModelDocExtension::SaveAs3` in **print-capture mode** (`swTiffScreenOrPrintCapture = 1`, `swTiffImageType = 1` RGB, `swTiffPrintDPI = 200`, `swTiffPrintUseSheetSize = True`, `swTiffPrintScaleToFit = True`, `swTiffPrintAllSheets = False`), backing up original image preferences to `.cad/sw_img_prefs_orig.json` and restoring/unlinking in `finally` (note: restore `swTiffPrintDPI` only when saved `orig_dpi >= 50` and before resetting `swTiffScreenOrPrintCapture = 0`; keep `SaveBMP` solely as fallback).
- **`1:1` DXF/DWG Preference Hygiene**: Before exporting `.SLDDRW` to `.dxf` or `.dwg`, back up user DXF preferences (`swDxfOutput1To1Scale` / `swDxfOutputNoScale`, `swDxfVersion`, `swDxfMultiSheetOption`) to `.cad/sw_dxf_prefs_orig.json`, force `1:1` true-millimeter geometry output (`dxf_scale_1to1=True`), and restore + readback-verify + delete `.cad/sw_dxf_prefs_orig.json` in `finally` (as well as during `cad_finalize` and `cad_session(shutdown)`).
- **`DrawingCheck`** verifies every exported 2D artifact before returning `ok: true`:
  - `.pdf` (exported via `GetExportFileData(swExportPdfData)` and merged losslessly into `<asm_stem>_pack.pdf` when `pack=True`): valid `%PDF-` header and `/Type /Page` count `>= 1`.
  - `.dxf`: valid `SECTION` structure with a non-empty `ENTITIES` section containing geometric entity primitives (`LINE`, `ARC`, `CIRCLE`, `LWPOLYLINE`, `POLYLINE`, `SPLINE`, `ELLIPSE`, `INSERT`).
  - `_drw.png`: full-sheet unclipped 200 DPI `SaveAs3` print-capture PNG (`SaveBMP` fallback) with valid PNG signature and dimensions.

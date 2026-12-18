# GI PLACE dashboard prototype

Local prototype of the FGCU GI PLACE dashboard for green infrastructure planning in Lee County, Florida.

**Current stage: D plus Step 1 (existing conditions) and Step 2 (feasibility, all 16 runoff-source/BMP combinations), both run on the server.**
- A: layout, street/satellite basemaps, project/study boundary, map framing (git tag `stage-a`).
- B: draw / replace / clear one rectangle; the server reports full acres and acres inside the study boundary (tag `stage-b`).
- C: GIS input overlays clipped on the server to the area of interest (AOI = selected rectangle ∩ study boundary), with legends, opacity, AOI statistics, attribute popups, and "Zoom to selection" (tag `stage-c`).
- D: BMP configuration panel: runoff source, BMP, storm event, Step 2 feasibility thresholds per BMP, Step 3 priority breaks and AHP comparisons, Step 1 existing-condition thresholds, validation, resets and a configuration summary.
- Step 1: **Run existing conditions** calculates the six PLACE Step 1 layers for the selected area on the server, using the four existing-condition settings, and shows them on the map with legends, opacity and acreage.
- Step 2: **Run feasibility** finds feasible locations for any of the 16 runoff-source/BMP combinations of the Step 2 notebook, using that BMP's own thresholds and (except for the three at-source BMPs) the current Step 1 result for the same selection, and shows them on the map with an on-map legend and acreage.

**Not implemented:** prioritization (Step 3) and AI explanations. The prioritization controls (including storm event and storage depth) are kept but disabled and labelled "Not implemented yet"; they do not affect feasibility.

## Setup

Needs Python 3.11 and the prepared GIS inputs. The inputs are not in this repository; ask the project team for them.

```bash
python3.11 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

Put the input files in `data/Inputs` (git-ignored), or set `GI_PLACE_INPUT_DIR` to their folder. If a `GI_Dashboard` folder with `Inputs` and `.venv` sits beside this repository, both are found without any settings.

## Run

```bash
./start.sh
```

Open <http://127.0.0.1:8001>. Stop the server with `Ctrl+C`.

### Settings (environment variables)

| Variable | Default | Purpose |
|---|---|---|
| `GI_PLACE_INPUT_DIR` | `data/Inputs`, else `../GI_Dashboard/Inputs` | Prepared GIS inputs (read-only) |
| `GI_PLACE_BOUNDARY_FILE` | `PROJECT_BOUNDARY.shp` | Boundary file inside the input folder |
| `GI_PLACE_PYTHON` | `.venv/bin/python`, else `../GI_Dashboard/.venv/bin/python` | Python interpreter |
| `GI_PLACE_PORT` | `8001` | Port |
| `GI_PLACE_BOUNDARY_SIMPLIFY_FT` | `5` | Simplification of the boundary outline for display, in feet |
| `GI_PLACE_RESULTS_DIR` | `<prototype>/results` | Where each run is saved: `step1/<run id>/` (six GeoTIFFs + `summary.json`) and `step2/<run id>/` (one feasibility GeoTIFF + `summary.json`). Empty string disables saving. Git-ignored. |
| `GI_PLACE_MAX_BUFFER_FT` | `500` | Largest riparian or drainage buffer accepted, in feet |
| `GI_PLACE_REFERENCE_DIR` | `data/reference`, else `../Step2_reference_verification_20261117` | Notebook reference outputs (tests only; tests that need them are skipped if absent) |

Example: `GI_PLACE_PORT=8002 ./start.sh`

## Tests

```bash
./run_tests.sh
```
`tests/test_area.py` checks area results against independently known areas: a closed-form ellipsoid formula, an exact 1 km² equal-area square, and planar EPSG:2882. Also checks that the inside area never exceeds the full area, and that invalid requests are rejected. `tests/test_layers.py` checks that overlays are clipped to the AOI, that raster statistics match an independent `rasterio.mask` clip, that the notebook colours are used, and that coverage limits are reported. `tests/test_step1.py` checks Step 1 against the notebook's own output GeoTIFFs and against an independent re-implementation of the notebook rules (see *Existing conditions* below). `tests/test_step2.py` checks Step 2 against the local Step 2 notebook run (see *Feasibility* below); its API tests call the route handlers directly, so they need no server. The Step 1 and area API tests run only while the server is up; to include them, start the server first (or point `GI_PLACE_TEST_SERVER` / `GI_PLACE_TEST_URL` at another port).

*Note:* the independent sampler in `tests/test_step1.py` reads only the in-bounds part of each raster window and pads it with nodata. `ds.read(boundless=True)` gives the same values, but it crashed Python (segfault, GDAL 3.10.3 / rasterio 1.4.4) once the backend had run in the same process. The app code is unaffected.

## Layout

```
backend/    Starlette app: JSON API + static file server
  app.py      routes: /api/health, /api/boundary, POST /api/selection/area,
              GET /api/layers, POST /api/layers/{id}/aoi, and the frontend
  gis.py      boundary loading and selection area calculations
  layers.py   AOI-clipped overlays (definitions/colours from the Inputs notebook)
  step1.py    Step 1 existing conditions for one selection (functions extracted from the notebook)
  step2.py    Step 2 feasibility for one selection and BMP (all 16 combinations; rules from the notebook)
  config.py   environment-based settings
  inputs.py   which input files the app needs (health check, scripts/stage_inputs.py)
frontend/   plain HTML/CSS/JS (js/step1.js and js/step2.js: run panels and result overlays;
            js/map-legend.js: on-map legend of the result layers shown)
  vendor/leaflet/   Leaflet 1.9.4, bundled locally (SRI hashes verified)
start.sh    local launcher (not used in the container)
scripts/    stage_inputs.py: collects the inputs for the data image
Dockerfile, Dockerfile.data, cloudbuild.yaml, requirements.lock   container build (see Hosting)
results/    saved Step 1 runs (created on first run; not versioned)
reference/  project reference material (not used at runtime)
```

## Sidebar layout

The sidebar is 380 px wide (was 340 px), so the Step 1 settings fit two per row with readable labels. At 1280 px the map keeps 900 px; below 720 px the sidebar stacks above the map as before.

The sidebar has three tabs. Above them, a **Selected area** strip shows the current selection's full acreage and the acreage inside the boundary on every tab.

- **Site:** study boundary, rectangle controls (Draw / Replace / Clear) and acreage results.
- **Layers:** basemap and GIS overlays.
- **BMP settings:** first **Existing conditions** (the four Step 1 settings, the *Run existing conditions* button and the results; see *Step 1 panel* below), then runoff source and BMP type, then **Feasibility** (this BMP's own thresholds, *Run feasibility* and the results; see *Feasibility* below). **Prioritization** (marked "Not implemented yet"; its controls, the storm event and the storage depth / cistern capacity are disabled and do not affect feasibility), the configuration summary and reference notes are collapsed by default.

Switching tabs only hides the other panels, so the selection, layer states and edited BMP values are kept. Each tab keeps its own scroll position. Only the tab content scrolls; the map never moves. Arrow keys, Home and End move between tabs.

## GIS layers (Stage C, compacted in D)

(On the **Layers** tab.) Each layer shows its name and checkbox. When on, it shows any warning (e.g. "No valid data"), its legend and an opacity slider. Source file, cell size, statistics and longer notes are under **Details**. List order is drawing order: vectors above rasters, and higher in the list draws on top.


Layer definitions, colormaps, HSG colours, the 2nd–98th percentile stretch and legends come from the map-preview helper in `00_PLACE_Download_and_Prepare_Inputs_EPSG2882_Interactive_Maps.ipynb`. The notebook was read, not run.

- **Rasters** (DEM, slope, groundwater depth, Ksat, design rainfall, NAIP): only the AOI window is read from disk. It is reprojected to Web Mercator, masked to the AOI, and sent as a PNG. Statistics come from the native 16.4 ft (5 m) cells inside the AOI. The colour stretch is computed within the AOI, so colours are not comparable between different selections; compare the legend numbers instead.
- **Vectors** (soils/HSG, FEMA floodplains, wetlands, drainage, buildings): read with a bounding-box filter, clipped to the AOI, and simplified for display only (about AOI width / 4000). Click a feature to see its attributes. Above 5,000 features or 250,000 vertices, the layer switches to a rasterized coverage overview, as the notebook does for large layers.
- **NAIP** (3.3 ft / 1 m pixels) loads only for selections up to about 5 × 5 miles.
- **Data coverage, measured from the files:**
  - DEM and Slope cover 100% of the study area.
  - Groundwater depth covers about 76%; values are feet (FDEP metadata).
  - `wetlands.shp` has 17,261 NWI polygons, including freshwater wetlands (see *Input datasets*).
  - When natural drainage or NWI wetlands show "No features inside this selection", the message adds a short reason from the file itself, and **Details** gives the file's feature count and contents.
- **Not offered as input overlays:** NAIP classified land cover and tree canopy (in Inputs and used by Step 1, but not drawn as input layers); the binary building, parking/road and combined impervious rasters (in Inputs since November 17, 2026, from the sponsor, and used by Step 2, but not drawn as input layers); open-water polygons (not in Inputs).
- `Soil_HSG.shp` stores the hydrologic soil group in a field named `hy`, which the notebook's field search did not include. It is added here.
- Map draw order: basemap < GIS rasters (410) < GIS vectors (420) < study boundary (450) < selection outline (550). While any overlay is shown, the selection is drawn as an outline only.

## BMP configuration (Stage D)

Values come from `reference/PLACE_Editable_Criteria_All_BMPs.docx`, checked against the PLACE Step 1–3 notebooks and the HTML prototype in `reference/PLACE_Complete_Dashboard_Source/` (read, not run). All documented values live in `frontend/js/bmp-criteria.js`, with their sources noted in comments.

- **Runoff source → BMP:** Roof (5 BMPs), Parking/road (5) and Pervious surfaces on site (6). Each BMP shows only its documented thresholds, with operators (>, <, ≥). "At source" BMPs (green roof, rainwater harvesting, pervious pavement) have no numeric thresholds.
- **Edits are kept per BMP for the session.** Switching BMP or source and back keeps them; reloading the page resets everything. Each runoff source remembers its last BMP.
- **Storage:** each BMP has a storage depth in cm (shown in ft). Rainwater harvesting uses a cistern capacity in litres, as in Step 3. Shown in the disabled Prioritization section, since only Step 3 uses it.
- **Step 3 is shared by all BMPs**, as in the notebook:
  - two breaks per criterion, giving Low 0.50 / Moderate 0.75 / High 1.00, using the notebook's class rules (lower slope ranks higher; drainage distance in ft);
  - 10 AHP pairwise comparisons; weights are the principal eigenvector, with a consistency ratio (warning at 0.10 or more);
  - green roof drops Ksat and renormalises the other weights.
- **Validation:** numbers only, no negatives, distance min < max, Break 1 < Break 2, percentages ≤ 100, AHP judgments from 1/9 to 9 (fractions accepted), storage > 0. Invalid entries are marked and not applied; the summary reports them.
- **Resets:** Reset this BMP, Reset prioritization, Reset existing conditions, Reset all to defaults.
- **Slider ranges** are interface ranges only, not documented limits; any nonnegative value can be typed.

User-facing labels are plain. Notebook variable names, file names and implementation details appear only under **Reference notes**, which also lists the analysis variable names for the selected BMP.

**Conflicts and gaps in the references** (also listed in the app under *Reference notes*):

1. The Step 2 notebook uses one variable per source for several BMPs (e.g. `ROOF_DIST_MIN_FT`). This panel keeps independent per-BMP values, as decided; each feasibility run uses only the selected BMP's values, so this does not affect results. The notebook could not represent diverging values without changes (noted under Reference notes).
2. Final priority classes: the notebook uses 3 quartile classes with no setting for the count. Slide 11 shows 4 classes and suggests the count might be selectable. Shown read-only.
3. Storm event: only the 2-year, 24-hour grid exists in Inputs and is used by Step 3. The 100-year event on slide 11 is listed but unavailable.
4. Slide 11's "Exclude sensitive areas" switch has no documented rule, so it is not included.
5. Drainage-distance units: feet, as in the notebook. The prototype notes that the manuscript table labels metres.

## Existing conditions (Step 1)

Reference: `GI_Dashboard/Step1_Existing_Condition_Characterization.ipynb`. Its calculations are extracted into `backend/step1.py`; the notebook is not executed. Inputs, references and the notebook's `Outputs/` are never modified.

**Workflow.** Draw a rectangle (Site tab), open **BMP settings → Existing conditions**, adjust the settings, press **Run existing conditions**. The run needs a selection that overlaps the study boundary and valid settings. It computes the selection ∩ study boundary only.

| Setting | Default | Rule (as in the notebook) |
|---|---|---|
| Riparian buffer | 100 ft | (NAIP open water ∪ wetlands ∪ FEMA Zone A) buffered by this distance |
| Drainage buffer | 100 ft | natural drainage lines buffered by this distance (flat ends, mitred joins) |
| Tree canopy threshold | 50 % | tree/forest where canopy **>** threshold |
| Steep slope threshold | 25 % | steep where slope **>** threshold |

Groundwater recharge = soil group exactly A or B, minus impervious land cover. Residual pervious = known non-impervious land cover (codes 2–4) not in any other layer. Buffers are limited to 500 ft (`GI_PLACE_MAX_BUFFER_FT`; 5,280 ft until December 18, 2026, lowered because of memory, see *Hosting*) and selections to about 10 × 10 miles (processing limits of this prototype, not documented values). A typical 1–2 square-mile selection takes 2–3 s; ~90 square miles about 30 s.

**Grid and data reads.** All inputs are EPSG:2882. The analysis grid is the DEM grid itself (16.404 ft = 5 m cells, same origin), so cells line up exactly with the notebook's output GeoTIFFs. Only a window around the selection is read: rasters are extended by the riparian buffer (water outside the selection buffers into it); vectors are read with a bounding box extended by each buffer (5 × for mitred drainage joins). Land cover, canopy and slope are sampled by nearest neighbour as in the notebook. Results are clipped to the selection at the end. Acreage counts whole 5 m cells.

**Step 1 panel.** Modelled on `reference/PLACE_3Step_Dashboard_With_BMP_Depths.html`: a two-column grid with label, operator, value and unit for each setting; an *i* button that shows each setting's default, rule and limits; a collapsed list of the six layers with their colours and rules; then **Run existing conditions**, **Reset** (restores the four defaults) and **Cancel** while running. A cell shows "Edited · default …" only when its value differs from the default. Status lines are one sentence; a failed run shows "Run failed: <first sentence>", with the full server message, response code, time and settings sent under **Error details**. The overlap and draw-order explanations are under *Details and data limitations*; layer opacity sliders are under *Layer opacity*. Export buttons from the reference are not used: the panel runs the calculation on the server instead.

**Results.** Six layers in the notebook figure's colours, each with a checkbox, opacity, acres and share of the analysed area. Categories overlap, so their acreages must not be summed (the panel says so). State rules: changing a setting marks results *Outdated* (they become *Current* again if the run values are restored); replacing the selection removes the overlays and asks for a new run; clearing removes the results; a failed or cancelled rerun labels earlier results *Not current*; responses from superseded runs are ignored (sequence number, selection version, request abort, and a server-side cancel).

**Where the app differs from the notebook (deliberate fixes):**
1. *Residual pervious* requires a known non-impervious land-cover code. The notebook used `landcover != 1`, which also counts missing land cover (0) as pervious.
2. *Missing tree canopy.* `Tree_Canopy_Final.tif` contains rows of nodata (255). GDAL's nearest-neighbour warp in the notebook copied 255 into the output instead of writing 0, so these cells were counted as > 50 % canopy: 1,077 cells (6.7 acres) in the notebook's `trees_forests.tif`. The app maps nodata to 0 explicitly.
3. Missing or unusable CRS raises an error rather than being replaced by the boundary CRS.
4. A selection without NAIP water is allowed (the notebook stops if the whole study area has none).

**Verification** (`tests/test_step1.py`): at the default settings, the six layers match the notebook reference layers cell for cell in three areas (FEMA Zone A, a drainage line, a coastal area crossing the boundary), except for the cells explained by fixes 1–2 (132 tree and 13 pervious cells there). The notebook reference for the current inputs is the isolated notebook reproduction (see *Input datasets*). An independent implementation (point sampling at cell centres, STRtree distances instead of polygon buffers) checks every layer at the defaults and with each setting changed both ways. It agrees everywhere except 8 riparian cells in one test area, recorded as a known issue (see *Known issue: riparian buffer overreach* below); those 8 cells are the only exception allowed, for exactly that area and buffer. Also tested: strict `>` thresholds, sources beyond the selection edge, independence from selection size, partial overlap with the boundary, missing land cover/canopy, invalid settings, and cancellation.

**Known issue: riparian buffer overreach** (recorded November 18, 2026; kept for notebook compatibility in this milestone).

- *Demonstrated.* In the FEMA Zone A test area (`-81.832, 26.452, -81.816, 26.468`) at the default 100 ft riparian buffer, 8 cells (DEM-grid rows/cols 5867/3902 to 5888/3916, one diagonal line) are riparian in the dashboard and in the notebook reference, although their true distance to the nearest riparian source (a Riverine NWI polygon) is 100.54–103.94 ft. The buffer polygon built from the merged sources (open water ∪ wetlands ∪ FEMA Zone A, buffered once, as in the notebook) has a 632.6 ft straight edge whose ends are 99.9 ft from the wetlands and whose middle reaches 104.5 ft. Buffering that Riverine polygon alone with the same distance does not reach these cells. The same 8 cells appear with every canopy, steep-slope and drainage setting tested; riparian buffers of 0 and 250 ft, and the drainage-line and coastal test areas, show no such cells. Countywide extent is not measured.
- *Not confirmed.* Why the merged-geometry buffer produces that edge. It is consistent with the geometry library (GEOS 3.14.1, via shapely 2.2.0) simplifying or approximating the boundary of a large merged shape, but that has not been verified in the library code. It is not a dashboard-only error: the dashboard matches the notebook's output cell for cell there.
- *Tests.* `tests/test_step1.py`: `KNOWN_RIPARIAN_OVERREACH` lists the 8 cells for exactly that area and buffer, and the independent check fails on any other disagreement; `KnownIssueRiparianOverreach.test_example_is_reproducible` pins the example and evidence; `test_riparian_matches_exact_distance_at_default_buffer` is a strict expected failure (an unexpected pass fails the run, so a fix or a data change must be reviewed).
- *Question for the sponsors.* "With the full NWI wetlands, the notebook's riparian buffer (merge sources, then buffer once) occasionally extends a few feet beyond 100 ft: in one test area 8 cells at 100.5–103.9 ft count as riparian. Should the dashboard keep matching the notebook exactly, or compute riparian areas by exact distance (which would differ from the notebook in such cells)?"

**Known source-data limitations (shown under "Details and data limitations"):** wetlands come from the 17,261-polygon NWI file (reference-matching candidate; see *Input datasets*); FEMA contributes Zone A only (4 polygons; AE/AH/VE excluded); recharge counts only exact HSG A or B, so the dual groups A/D and B/D (the most common soils here) are excluded; canopy (3.3 ft) and land cover (6.6 ft) are sampled, not averaged, onto 16.4 ft cells; per-selection acres of missing data and dual-group soils are reported.

## Feasibility (Step 2): all 16 runoff-source/BMP combinations

Reference: `GI_Dashboard/reference/Step2_Binary_Feasibility_Screening_Oct_27_2026.ipynb`, sections 2–7. Its rules are reproduced in `backend/step2.py`, one function per notebook function with the same expressions; the notebook is not executed.

**Workflow.** Draw a rectangle; for BMPs that use existing conditions, run **Existing conditions**; choose the runoff source and BMP; adjust that BMP's thresholds (each BMP keeps its own values for the session); press **Run feasibility**. Only the settings that the BMP's notebook rule uses are shown, sent and accepted (the server refuses others).

| # | BMP | Notebook function | Rule (defaults; distances in ft, slope in %) | Existing conditions |
|---|---|---|---|---|
| 01, 03 | Roof bioswale, roof bioretention | roof_bioswale_or_bioretention | distance to buildings > 10 and < 50, slope < 5, groundwater ≥ 2 or no data, pervious | pervious |
| 02, 04 | Green roof, rainwater harvesting | at_source_buildings | building cell | none |
| 05 | Roof trees | roof_trees | distance to buildings > 10 and < 50, pervious (no slope, no groundwater) | pervious |
| 06 | Parking infiltration trench | parking_infiltration_trench | distance to parking/roads > 1 and < 50, slope < 5, groundwater ≥ 4 or no data, pervious | pervious |
| 07, 09 | Parking bioswale, parking bioretention | parking_bioswale_or_bioretention | distance to parking/roads > 1 and < 50, slope < 5, groundwater ≥ 2 or no data, pervious | pervious |
| 08 | Pervious pavement | at_source_parking | parking/road cell | none |
| 10 | Parking trees | parking_trees | distance to parking/roads < 50, slope < 5, pervious (no minimum, no groundwater) | pervious |
| 11 | Site bioswale | site_bioswale | distance to all impervious > 50, slope < 5, groundwater ≥ 2 or no data, pervious, riparian setback ≥ 1 | pervious, riparian |
| 12, 13, 16 | Constructed wetland, dry pond, wet pond | site_constructed_wetland (= site_dry_pond), site_wet_pond | distance to all impervious > 50, slope < 15, groundwater ≥ 4 or no data, pervious, setback ≥ 1 | pervious, riparian |
| 14 | Infiltration basin | site_infiltration_basin | distance to all impervious > 50, slope < 5, groundwater ≥ 4 or no data, pervious, setback ≥ 1 | pervious, riparian |
| 15 | Site trees | site_trees | distance to all impervious > 50, slope < 15, pervious, setback ≥ 1 (no groundwater) | pervious, riparian |

Operators are the notebook's: strict `>`/`<` for distance and slope, inclusive `≥` for groundwater and setback; groundwater NoData passes; a cell must have valid data for every input its rule checks (roof trees does not check slope). Inputs: `buildings.tif`, `Imp_Praking_Roads.tif`, `Imp_combined.tif` (verified to be buildings ∪ parking/roads), `Slope.tif`, `Water_Depth_SAS.tif`, all on the DEM grid (inputs on another grid are refused rather than resampled). Values are float32 with NoData as NaN and thresholds are compared in the grid's own feet, as in the notebook. The source rasters store NoData as **3**; NoData cells are never treated as sources.

**Existing conditions.** At-source BMPs (02, 04, 08) do not use Step 1: they run with just a selection, and Step 1 changes never make their results Outdated. All others need a **current** existing-conditions result for the same selection and settings: the button stays disabled until there is one, and the server checks the Step 1 run id (it ends in a hash of the selection and settings) and refuses a mismatch. Countywide notebook outputs are never used. If the Step 1 arrays are no longer in memory, the server recalculates them with the same code and settings.

**Distances.** Exact Euclidean distances between 16.4 ft cell centres (`scipy.ndimage.distance_transform_edt`), on a window that extends beyond the selection by the largest distance threshold plus two cells, so sources just outside the rectangle count. Every distance up to that threshold is exact; farther distances are at least the true ones, so the screening decision is the same. Where the window contains no source at all (valid background), cells get an internal placeholder just above the window margin: it gives the true decision (`> min` passes, `< max` fails) and is never shown as a measured distance. Source NoData stays invalid, as in the notebook. **Difference from WhiteboxTools** (the notebook's tool): in about 2.6 million sampled cells of the notebook's distance rasters, WhiteboxTools equalled the exact distance for every cell closer than 67.6 ft and, beyond that, sometimes reported a larger distance (never a smaller one). This is sampled evidence, not a guaranteed cut-off; the tests investigate every differing cell at each tested threshold instead of assuming it.

**Riparian setback (site BMPs).** Measured from the existing-conditions riparian areas (NAIP water, wetlands and FEMA Zone A buffered by the Step 1 riparian buffer, default 100 ft), clipped to the study boundary like the notebook's raster, **including riparian areas outside the selection**: the server runs the Step 1 riparian rule (`step1.riparian_window`) on a window extended by the setback; inside the selection it equals the Step 1 layer (tested). The setback is therefore counted from the edge of the buffered area, roughly buffer + setback from the water, and changing the Step 1 buffer changes both the pervious areas and the setback reference. Residual pervious areas exclude riparian cells (Step 1 rule), so a setback shorter than one cell is expected to remove nothing; the amount removed is reported for every run.

**Panel.** Same layout and state rules as Step 1: *Current*, *Outdated* (settings, BMP or, where used, existing conditions changed since the run), *Not current* (last run failed or was cancelled), *Recalculating*; superseded responses are ignored; replacing or clearing the selection removes the result. Results show feasible acres and share of the analysed area, one orange overlay above the Step 1 layers and an entry in the on-map legend. The summary lists the **feasibility settings used** as reported by the server (the browser rejects a response whose settings differ from those sent), marking edited values with their defaults, and whether existing conditions were used. **Details** holds the rule breakdown (acres left after each rule), the Step 1 run used, the shared-rule note (e.g. dry pond = constructed wetland), data limitations and run information. Distance limits and the setback are capped at 1,000 ft (prototype processing limit).

**Verification** (`tests/test_step2.py`, against the isolated notebook reproduction for the current inputs in `Step2_reference_verification_20261117`; see *Input datasets*):
- *Notebook inputs* (the notebook's own Step 1 pervious and riparian layers given to the backend), defaults, four areas (FEMA Zone A, drainage line, coast crossing the boundary, dense urban): all 16 combinations equal the notebook's 01–16 GeoTIFFs cell for cell (64 comparisons, 0 differing cells).
- *Production* (dashboard Step 1): at-source BMPs identical; others differ only where the dashboard's pervious layer differs from the notebook's; every such pervious difference is one of the documented Step 1 fixes (missing tree canopy counted as trees by the notebook, missing land cover). Riparian layers are identical.
- *Changed settings*, 15 cases covering every rule family (distances 0–60 ft, slope 2–15 %, groundwater 1–5 ft, setback 17–50 ft): equal to the notebook's expressions applied to the notebook's saved WhiteboxTools distance rasters. *Larger thresholds* (100–200 ft, five families): 2 cells differ, each a cell where WhiteboxTools' distance is larger than the exact one and falls on the other side of the threshold.
- Riparian outside the selection removes edge cells (case found and tested); setback removes exactly the candidates closer than the setback; a larger Step 1 buffer moves it; no source within reach passes `> min` and fails `< max`; selection-size independence for every family; sources outside the rectangle; operators at exact thresholds per family; NoData handling (groundwater passes; slope irrelevant for roof trees; NoData 3 never a source); defaults and file→function mapping read from the notebook source; frontend values and Step 1 needs equal the backend's; inapplicable settings refused; settings shown = sent = used for all 16; at source without Step 1; empty results; cancellation.

**Limitations (also under Details in the app):**
1. *Sponsor reference.* With the current (reference-matching) inputs, the notebook rules reproduce the sponsor's saved countywide counts for 11 of 16 BMPs exactly and the rest within 4 cells; the remainder traces to the 209-cell drainage difference (see *Input datasets*). These are notebook reference counts; the dashboard's own results also apply the two Step 1 NoData fixes and exact distances, so they differ slightly. Thresholds were not changed.
2. *Groundwater* is the FDEP estimated depth to water table (feet, per the FDEP metadata), a 30 m grid resampled to 16.4 ft; FDEP reports an average error of 6.58 ft. Cells without groundwater data pass, as in the notebook; the acres affected are reported.
3. *Slope.tif* is percent slope according to the preparation code; it is the file that the preparation run logged (maximum 165 %). It matches the slope calculated from `DEM.tif` (see *Input datasets*).
4. *Distances above about 67 ft* can differ slightly from the notebook (see above).
5. *Wetlands:* `wetlands.shp` is the 17,261-polygon NWI file; the notebook's merged-buffer method can extend riparian areas a few feet beyond 100 ft in places (see *Known issue: riparian buffer overreach*).
6. The 1,000 ft distance/setback cap and the ~10 × 10 mile selection size are processing limits of this prototype.

## Sessions and runs (several users on one server)

`backend/runs.py`. Each page load creates a random session id (a UUID) in memory and sends it in the `X-GI-Session` header with every run and cancel request; each run also carries a random run token. Because the id is never stored, a reloaded page, a duplicated tab or a tab opened from another tab always gets its own session.

- **Isolation, not authentication.** There are no accounts; anyone with the link can use the dashboard. A session id is a bearer identifier: whoever knows it could cancel or supersede that session's runs, so it is never logged or returned in responses.
- **Ownership.** A new run supersedes only the same session's previous run of the same step. Cancel stops only the run whose token it names, in the requesting session; a late cancel cannot stop a newer run. Step 2 accepts only a Step 1 run issued to the same session (409 otherwise, e.g. after a server restart: run existing conditions again). Results are cached by selection and settings and shared, since identical inputs give identical results.
- **Mandatory on the API.** The four run/cancel endpoints reject a missing or malformed session id or run token (400). Direct Python calls (tests) use an internal session name that is not a valid UUID, so it cannot be used over HTTP.
- **Limits bound concurrency, not measured memory.** One Step 1/Step 2 calculation at a time (`GI_PLACE_MAX_RUNS`, default 1) with up to 4 queued (`GI_PLACE_MAX_QUEUED`); two layer overlays at a time (`GI_PLACE_MAX_OVERLAYS`) with up to 6 queued (`GI_PLACE_MAX_OVERLAYS_QUEUED`). Beyond that the server answers 503 ("busy; try again"). The slot is taken before large arrays are allocated; Step 2's internal Step 1 work runs inside Step 2's slot and never takes another. For measured memory see *Hosting*.
- **Cleanup.** Sessions without running or queued work expire after 2 hours (`GI_PLACE_SESSION_TTL_S`). At most 500 sessions are kept (`GI_PLACE_MAX_SESSIONS`): an idle one is dropped to make room, a busy one never; if none is idle, new sessions get 503. Everything is in memory and per process (single-process deployment).

## Hosting (Cloud Run)

Status: the container files are prepared. The image has not been built or deployed yet.

**Two images.** The data image holds only the input files the app reads, tagged by date. The app image copies from it, so each app version is tied to one data version. Run from the repository root:

```bash
# 1. Collect the inputs (about 1.8 GB instead of the 47 GB folder; originals are only read)
.venv/bin/python scripts/stage_inputs.py ~/gi-inputs --recompress

# 2. Build locally with Docker ...
docker build --platform linux/amd64 -t gi-inputs:DATE ~/gi-inputs
docker build --platform linux/amd64 --build-arg INPUTS_IMAGE=gi-inputs:DATE -t gi-place .
docker run --rm -p 8080:8080 --memory=4g gi-place

# ... or in Cloud Build (REPO = REGION-docker.pkg.dev/PROJECT/REPOSITORY)
gcloud builds submit ~/gi-inputs --tag REPO/gi-inputs:DATE
gcloud builds submit . --config cloudbuild.yaml --substitutions _INPUTS_IMAGE=REPO/gi-inputs:DATE,_IMAGE=REPO/gi-place:TAG
```

- **NAIP imagery** (6 GB, one optional layer) is left out; the app lists it as unavailable. To offer it, mount a read-only Cloud Storage bucket that contains `NAIP_Training/LeeCounty_NAIP_2023.tif` at `/data/Inputs/GeoAI`.
- **Service settings:** 2 vCPU, 8 GiB, request timeout 900 s, minimum instances 0, **maximum instances 1** (sessions, queues and caches are in one process). Use `/api/health` as the startup probe: it returns 503 and the missing file names until all required inputs are present.
- **Results are not saved** in the container (`GI_PLACE_RESULTS_DIR=""`): its disk uses the instance's memory and is lost on restart, and the app runs as a non-root user without write access to `/app`.
- **Memory** (peak, measured on macOS, not yet in the container): five of the largest Step 1 runs in a row at 500 ft buffers, the last one alongside four whole-area raster overlays: 2.6 GiB. The previous limits reached 4.7 GiB (one run at 5,280 ft buffers). Keep 8 GiB until this is confirmed in the Linux container; 4 GiB may then be enough. If `GI_PLACE_MAX_BUFFER_FT` is raised to 1,000, allow at least 8 GiB.
- **Before the first deployment:** run the test suite in the Linux image (the geometry libraries there are different builds), and repeat the memory measurements with `--memory`.

## Input datasets (updated December 18, 2026)

Four inputs in `GI_Dashboard/Inputs` were replaced with **reference-matching candidates**: the files that reproduce the sponsor's Step 1–2 reference with the notebooks' own rules (`Step2_reference_verification_20261117/REPORT.md`). Sponsor confirmation that they are authoritative is still pending. Calculation rules, thresholds, layout and styling did not change.

| Dataset | Now | Source | Previous |
|---|---|---|---|
| `wetlands.*` | 17,261 NWI polygons incl. freshwater types | sponsor OneDrive `Inputs/` | 462 Estuarine/Marine Deepwater polygons |
| `Slope.tif` | percent slope, max 165.25 % (the file the preparation run logged) | sponsor OneDrive `Inputs/` (downloaded copy) | max 149 %, undocumented source |
| `Soil_HSG.*` | same 7,951 features and HSG values; polygons differ slightly | sponsor OneDrive `Inputs/` (+ downloaded `.cpg`) | earlier copy |
| `Natural_Drain_Line_300000.*` | 120 lines (200,000-cell threshold) | sponsor OneDrive `Inputs/` (+ downloaded `.cpg`) | 112 lines, different network |

Exact sources, sizes and SHA-1 checksums of the old and new files: `GI_Dashboard_input_backups/2026-11-18_pre_reference_inputs/MANIFEST.json`. The other inputs were not changed in that update; `DEM.tif`, `Ksat_inch.tif` and `RF_24hr_2yr_Grid.tif` were replaced on December 18, 2026 (below).

**December 18, 2026: DEM, Ksat and rainfall.** Three rasters were replaced with the sponsor's OneDrive copies. All are on the same grid (9,005 × 9,055 cells, EPSG:2882, nodata -9999) and cover 100% of the study area.

| Dataset | What changed |
|---|---|
| `DEM.tif` | Complete, with the boundary mask applied (the previous file covered 18%). Slope calculated from it equals `Slope.tif` in 99.8% of cells; the rest, along the boundary, differ by at most 0.00025 percentage points. |
| `Ksat_inch.tif` | Differences of at most 0.014 in/hr inside the study area. |
| `RF_24hr_2yr_Grid.tif` | Differences of at most 0.00001 in inside the study area. |

Step 1 (six layers) and Step 2 (all 16 BMPs) were identical before and after in five test areas at the default settings. The previous files, SHA-256 checksums and `restore.sh` are in `GI_Dashboard_input_backups/2026-12-18_pre_sponsor_rasters`.

**What the verification showed** (notebook rules, default settings, whole study area): riparian, trees, steep slopes and recharge equal the sponsor's Step 1 counts exactly; drainage is 209 cells (0.018 %) short, cause unknown (likely geometry-library version or a slightly different file version); residual pervious +10 cells. Step 2: 11 of 16 counts exact, the rest within 4 cells, consistent with the drainage remainder. These notebook reference counts are stored in `backend/step2.py` (`countywide.notebook_reference`) and are distinct from dashboard results, which also apply the two Step 1 NoData fixes and exact distances.

**Test references.** `tests/test_step1.py` and `tests/test_step2.py` compare with the isolated notebook reproduction for these inputs (`step1_layers_alt_onedrive_soils` and `step2/alt_onedrive_soils`); building/parking/impervious distance rasters still come from `GI_Dashboard/Outputs/Step2_Binary_Feasibility_Screening/Distance_Rasters` (inputs unchanged). The previous notebook outputs in `GI_Dashboard/Outputs` are preserved; set `GI_PLACE_NOTEBOOK_OUT`, `GI_PLACE_NOTEBOOK1_LAYERS`, `GI_PLACE_NOTEBOOK2_OUT` to use them (only meaningful with the old inputs).

**Restore the previous inputs** (from the repository root, on the machine that has the `GI_Dashboard_input_backups` folder beside it; this covers the November 18 update only).
1. Stop the dashboard (Ctrl+C in its terminal).
2. Run `../GI_Dashboard_input_backups/2026-11-18_pre_reference_inputs/restore.sh` (copies the 16 original files back and checks every SHA-1).
3. To also undo the code, test and documentation edits made for this update only: `git apply -R ../GI_Dashboard_input_backups/2026-11-18_pre_reference_inputs/update_code_changes.patch` from the repository root (it reverses just those hunks and refuses if they were changed since).
4. Start the dashboard again (`./start.sh`); restarting clears all cached data.

## Input data findings (data audit, November 2026)

These concern whether the inputs are complete, separately from how the app displays them. Written before the input update of November 18, 2026 (see *Input datasets*); counts below describe the previous files unless stated.

**Display: empty drainage and wetlands layers are valid results.** Both files are EPSG:2882, every feature lies inside the study boundary, and the overlay returns exactly the features an independent clip finds (`tests/test_layers.py`). A whole-boundary selection shows every drainage line and wetland polygon (now 120 and 17,261; previously 112 and 462). The vector clipping code is unchanged since Stage C. Empty results come from the source files:
- *Natural drainage* (`Natural_Drain_Line_300000.shp`): 112 main flow paths (about 298 miles) for the 495 square-mile study area. In a test of 2,000 random 0.75-mile squares, 45% contained a line.
- *NWI wetlands* (`wetlands.shp`): 462 polygons, all *Estuarine and Marine Deepwater* (`E1UBL`) near the south-west coast. Only 2.4% of the random squares contained one.

**Completeness: open questions for the data owner.**
1. *Wetlands* (resolved Nov 18, 2026, pending sponsor confirmation). The preparation notebook logged 17,261 clipped features of mixed types; the previous `Inputs` file had 462 of one type. The 17,261-feature file on the sponsor's OneDrive is now in `Inputs`.
2. *DEM* (resolved Dec 18, 2026). The previous `DEM.tif` had values for about 18% of the study area because a preparation run stopped early: about 285 of 1,426 tiles written and the boundary mask not applied. It was replaced with the sponsor's complete file (see *Input datasets*). Steps 1 and 2 use only the DEM's grid, so their results did not change.
3. *Drainage threshold.* The preparation log confirms a 200,000-cell threshold (5 km² contributing area) written to the file named 300,000. The current file (120 lines, from the same preparation run as the slope) is that output.

## Notes

- **Inputs are never modified.** The app only reads them.
- **Area method:** a drawn rectangle is a latitude/longitude box. The server densifies its edges and intersects it with the **full-resolution** boundary. It then measures area **geodesically on the WGS84 ellipsoid**, so neither Web Mercator nor the simplified display outline affects acreage. The study-area total is measured the same way: 317,100 acres, versus 317,068 planar in EPSG:2882, a 0.01% difference caused by that projection's scale factor.
- The boundary outline drawn on the map is simplified to within 5 ft. It is used for display only.
- The boundary file's `NAME` attribute is "Lee County", but the polygon covers about 317,000 acres, which is only part of the county. The UI labels it "Project / study boundary".
- Basemaps: OpenStreetMap (street) and Esri World Imagery (satellite). Neither needs an API key, but both need internet access.
- The virtual environment was created before the folders were renamed, so scripts in `.venv/bin` such as `pip` and `uvicorn` point to the old path. Always run tools as `.venv/bin/python -m <tool>`, e.g. `-m pip install ...`.
- Dependencies are listed in `requirements.txt` and were already installed in the existing venv. Nothing new was installed.

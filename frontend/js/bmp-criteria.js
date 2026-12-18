/* Documented PLACE criteria for the BMP configuration (Stage D). Data only; no calculations.
 *
 * Sources (all in reference/):
 *   [DOC]  PLACE_Editable_Criteria_All_BMPs.docx (Steps 1-3 tables and AHP comparisons)
 *   [S1]   notebooks/Step1_Existing_Condition_Characterization.ipynb
 *   [S2]   notebooks/Step2_Binary_Feasibility_Screening_GW_NoData_Pass.ipynb
 *   [S3]   notebooks/Step3_Multicriteria_Prioritization_Configurable.ipynb
 *   [PROTO] PLACE_Complete_Dashboard_Source (HTML prototype, README, example_settings)
 *   [SLIDE] Dashboard_presentation-2.pptx, slide 11
 */
window.PLACE_CRITERIA = (function () {
  "use strict";

  // Step 1 existing-condition thresholds [DOC] = [S1]. The buffer maximum is a processing limit of
  // this prototype (backend/config.py MAX_BUFFER_FT), not a documented value; step1.js replaces it with the server's value.
  var STEP1 = [
    { key: "RIPARIAN_BUFFER_FT", label: "Riparian buffer", short: "Riparian buffer", unit: "ft", def: 100, max: 500, maxReason: "processing limit",
      help: "Distance around NAIP open water, wetlands and FEMA Zone A." },
    { key: "DRAINAGE_BUFFER_FT", label: "Drainage buffer", short: "Drainage buffer", unit: "ft", def: 100, max: 500, maxReason: "processing limit",
      help: "Distance around natural drainage lines." },
    { key: "TREE_CANOPY_THRESHOLD_PCT", label: "Tree canopy threshold", short: "Tree canopy", unit: "%", def: 50, max: 100, op: ">",
      help: "Tree/forest where canopy cover is greater than this value." },
    { key: "STEEP_SLOPE_THRESHOLD_PCT", label: "Steep slope threshold", short: "Steep slope", unit: "%", def: 25, op: ">",
      help: "Steep where slope is greater than this value." }
  ];

  var SOURCES = [
    { id: "roof", name: "Roof" },
    { id: "parking", name: "Parking/road" },
    { id: "site", name: "Pervious surfaces on site" }
  ];

  // Screening parameter kinds. Slider ranges are interface ranges only, not documented limits;
  // any nonnegative value can be typed.
  var PARAMS = {
    dist_min: { label: "Distance from source, min", unit: "ft", slider: [0, 200, 1] },
    dist_max: { label: "Distance from source, max", unit: "ft", slider: [0, 200, 1] },
    slope_max: { label: "Slope, max", unit: "%", slider: [0, 30, 0.5] },
    gw_min: { label: "Groundwater depth, min", unit: "ft", slider: [0, 10, 0.5] },
    rip_min: { label: "Riparian setback, min", unit: "ft", slider: [0, 50, 0.5] }
  };

  function p(param, op, def, notebookVar) {
    return { param: param, op: op, def: def, notebookVar: notebookVar };
  }

  var LOC_ROOF = "Pervious area adjacent to a proposed or existing building";
  var LOC_PARK = "Pervious area adjacent to a proposed or existing parking lot or road";
  var LOC_SITE = "Pervious area on site, away from combined impervious sources";

  // Step 2 feasibility rules [DOC] tables; operators and notebook variables from [S2]/[PROTO].
  // "At source" BMPs have no numeric screening thresholds [DOC].
  // runnable: the feasibility run is implemented on the server (backend/step2.py BMPS; all 16).
  // step1: the existing-condition layers the run uses (none for at-source BMPs); must match backend/step2.py.
  var BMPS = [
    { id: "01_roof_bioswale", runnable: true, step1: ["pervious"], source: "roof", name: "Bioswale", depthType: "bioswale", location: LOC_ROOF,
      screens: [p("dist_min", ">", 10, "ROOF_DIST_MIN_FT"), p("dist_max", "<", 50, "ROOF_DIST_MAX_FT"),
                p("slope_max", "<", 5, "ROOF_MAX_SLOPE_PCT"), p("gw_min", "≥", 2, "ROOF_MIN_GW_DEPTH_FT")] },
    { id: "02_roof_green_roof", runnable: true, step1: [], source: "roof", name: "Green roof", depthType: "green_roof", atSource: true,
      location: "On the proposed or existing building footprint", screens: [], excludes: ["infil"] },
    { id: "03_roof_bioretention_rain_garden", runnable: true, step1: ["pervious"], source: "roof", name: "Bioretention (rain garden)", depthType: "bioretention", location: LOC_ROOF,
      screens: [p("dist_min", ">", 10, "ROOF_DIST_MIN_FT"), p("dist_max", "<", 50, "ROOF_DIST_MAX_FT"),
                p("slope_max", "<", 5, "ROOF_MAX_SLOPE_PCT"), p("gw_min", "≥", 2, "ROOF_MIN_GW_DEPTH_FT")] },
    { id: "04_roof_rainwater_harvesting", runnable: true, step1: [], source: "roof", name: "Rainwater harvesting", cistern: true, atSource: true,
      location: "On the proposed or existing building footprint", screens: [] },
    { id: "05_roof_trees", runnable: true, step1: ["pervious"], source: "roof", name: "Trees", depthType: "tree", location: LOC_ROOF, note: "No slope limit (all slopes).",
      screens: [p("dist_min", ">", 10, "ROOF_DIST_MIN_FT"), p("dist_max", "<", 50, "ROOF_DIST_MAX_FT")] },

    { id: "06_parking_infiltration_trench", runnable: true, step1: ["pervious"], source: "parking", name: "Infiltration trench", depthType: "infiltration_trench", location: LOC_PARK,
      screens: [p("dist_min", ">", 1, "PARK_DIST_MIN_FT"), p("dist_max", "<", 50, "PARK_DIST_MAX_FT"),
                p("slope_max", "<", 5, "PARK_MAX_SLOPE_PCT"), p("gw_min", "≥", 4, "PARK_MIN_GW_TRENCH_FT")] },
    { id: "07_parking_bioswale", runnable: true, step1: ["pervious"], source: "parking", name: "Bioswale", depthType: "bioswale", location: LOC_PARK,
      screens: [p("dist_min", ">", 1, "PARK_DIST_MIN_FT"), p("dist_max", "<", 50, "PARK_DIST_MAX_FT"),
                p("slope_max", "<", 5, "PARK_MAX_SLOPE_PCT"), p("gw_min", "≥", 2, "PARK_MIN_GW_BIO_FT")] },
    { id: "08_parking_pervious_pavement", runnable: true, step1: [], source: "parking", name: "Pervious pavement", depthType: "pervious_pavement", atSource: true,
      location: "On the proposed or existing parking lot or road footprint", screens: [] },
    { id: "09_parking_bioretention_rain_garden", runnable: true, step1: ["pervious"], source: "parking", name: "Bioretention (rain garden)", depthType: "bioretention", location: LOC_PARK,
      screens: [p("dist_min", ">", 1, "PARK_DIST_MIN_FT"), p("dist_max", "<", 50, "PARK_DIST_MAX_FT"),
                p("slope_max", "<", 5, "PARK_MAX_SLOPE_PCT"), p("gw_min", "≥", 2, "PARK_MIN_GW_BIO_FT")] },
    { id: "10_parking_trees", runnable: true, step1: ["pervious"], source: "parking", name: "Trees", depthType: "tree", location: LOC_PARK, note: "No minimum distance.",
      screens: [p("dist_max", "<", 50, "PARK_DIST_MAX_FT"), p("slope_max", "<", 5, "PARK_MAX_SLOPE_PCT")] },

    { id: "11_site_bioswale", runnable: true, step1: ["pervious", "riparian"], source: "site", name: "Bioswale", depthType: "bioswale", location: LOC_SITE, riparian: true,
      screens: [p("dist_min", ">", 50, "SITE_DIST_MIN_FT"), p("slope_max", "<", 5, "SITE_MAX_SLOPE_5_PCT"),
                p("gw_min", "≥", 2, "SITE_MIN_GW_2_FT"), p("rip_min", "≥", 1, "RIPARIAN_MIN_DIST_FT")] },
    { id: "12_site_constructed_wetland", runnable: true, step1: ["pervious", "riparian"], source: "site", name: "Constructed wetland", depthType: "constructed_wetland", location: LOC_SITE, riparian: true,
      screens: [p("dist_min", ">", 50, "SITE_DIST_MIN_FT"), p("slope_max", "<", 15, "SITE_MAX_SLOPE_15_PCT"),
                p("gw_min", "≥", 4, "SITE_MIN_GW_4_FT"), p("rip_min", "≥", 1, "RIPARIAN_MIN_DIST_FT")] },
    { id: "13_site_dry_pond", runnable: true, step1: ["pervious", "riparian"], source: "site", name: "Dry pond", depthType: "dry_pond", location: LOC_SITE, riparian: true,
      screens: [p("dist_min", ">", 50, "SITE_DIST_MIN_FT"), p("slope_max", "<", 15, "SITE_MAX_SLOPE_15_PCT"),
                p("gw_min", "≥", 4, "SITE_MIN_GW_4_FT"), p("rip_min", "≥", 1, "RIPARIAN_MIN_DIST_FT")] },
    { id: "14_site_infiltration_basin", runnable: true, step1: ["pervious", "riparian"], source: "site", name: "Infiltration basin", depthType: "infiltration_basin", location: LOC_SITE, riparian: true,
      screens: [p("dist_min", ">", 50, "SITE_DIST_MIN_FT"), p("slope_max", "<", 5, "SITE_MAX_SLOPE_5_PCT"),
                p("gw_min", "≥", 4, "SITE_MIN_GW_4_FT"), p("rip_min", "≥", 1, "RIPARIAN_MIN_DIST_FT")] },
    { id: "15_site_trees", runnable: true, step1: ["pervious", "riparian"], source: "site", name: "Trees", depthType: "tree", location: LOC_SITE, riparian: true,
      screens: [p("dist_min", ">", 50, "SITE_DIST_MIN_FT"), p("slope_max", "<", 15, "SITE_MAX_SLOPE_15_PCT"),
                p("rip_min", "≥", 1, "RIPARIAN_MIN_DIST_FT")] },
    { id: "16_site_wet_pond", runnable: true, step1: ["pervious", "riparian"], source: "site", name: "Wet pond", depthType: "wet_pond", location: LOC_SITE, riparian: true,
      screens: [p("dist_min", ">", 50, "SITE_DIST_MIN_FT"), p("slope_max", "<", 15, "SITE_MAX_SLOPE_15_PCT"),
                p("gw_min", "≥", 4, "SITE_MIN_GW_4_FT"), p("rip_min", "≥", 1, "RIPARIAN_MIN_DIST_FT")] }
  ];

  // BMP storage depths, cm [S3] DEPTH_CM = [PROTO] example_settings. Rainwater harvesting uses a
  // cistern volume instead [S3] LITERS_PER_CISTERN.
  var DEPTH_CM = { bioswale: 30.48, green_roof: 6.10, bioretention: 53.34, infiltration_trench: 36.58,
                   pervious_pavement: 36.58, constructed_wetland: 60.96, dry_pond: 60.96,
                   infiltration_basin: 30.48, tree: 2.54, wet_pond: 60.96 };
  var CISTERN_LITERS = 1892.71;

  // Storm events. Step 3 uses RF_24hr_2yr_Grid.tif only [S3]; slide 11 shows "100-year (24-hr)"
  // as an example, but no grid for it exists in Inputs.
  var STORMS = [
    { id: "2yr_24hr", name: "2-year, 24-hour", file: "RF_24hr_2yr_Grid.tif", available: true },
    { id: "100yr_24hr", name: "100-year, 24-hour", available: false,
      reason: "Shown on slide 11, but no 100-year rainfall grid exists in Inputs and the Step 3 notebook only reads the 2-year grid." }
  ];

  // Step 3 priority criteria [DOC]; class rules from [S3] (scores: Low 0.50, Moderate 0.75, High 1.00).
  var CRITERIA = [
    { key: "runoff", name: "Runoff generation potential", short: "Runoff", unit: "%", def: [50, 75], maxPct: true,
      rule: ["< B1", "B1 – B2", "> B2"] },
    { key: "infil", name: "Saturated hydraulic conductivity", short: "Ksat", unit: "in/hr", def: [1.42, 5.67],
      rule: ["< B1", "B1 – B2", "> B2"] },
    { key: "stor", name: "Storage adequacy", short: "Storage", unit: "%", def: [50, 75], maxPct: true,
      rule: ["< B1", "B1 – B2", "> B2"] },
    { key: "drain", name: "Distance to natural drainage", short: "Drainage", unit: "ft", def: [75, 100],
      rule: ["≤ B1", "> B1 – ≤ B2", "> B2"],
      note: "Distance in feet." },
    { key: "slope", name: "Slope suitability", short: "Slope", unit: "%", def: [2, 5], inverse: true,
      rule: ["≥ B2", "≥ B1 – < B2", "< B1"], note: "Lower slopes rank higher; exactly B2 is Low." }
  ];

  // AHP pairwise comparisons [DOC] = [S3] AHP_MATRIX (row criterion relative to column criterion).
  var AHP_DEFAULT = { "runoff|infil": 1, "runoff|stor": 2, "runoff|drain": 3, "runoff|slope": 5,
                      "infil|stor": 2, "infil|drain": 3, "infil|slope": 4,
                      "stor|drain": 2, "stor|slope": 3, "drain|slope": 2 };

  // Final priority classes [S3] classify_priority: quartiles of the weighted index within feasible cells.
  var PRIORITY_CLASSES = [
    { name: "Low", rule: "index ≤ 25th percentile" },
    { name: "Moderate", rule: "25th < index ≤ 75th percentile" },
    { name: "High", rule: "index > 75th percentile" }
  ];

  // Places where the references disagree or are silent; shown in the interface.
  var REFERENCE_NOTES = [
    "Values come from PLACE_Editable_Criteria_All_BMPs.docx, checked against the PLACE Step 1–3 notebooks and the HTML prototype.",
    "Step 2 notebook uses one variable per runoff source for several BMPs (for example ROOF_DIST_MIN_FT for roof bioswale, bioretention and trees). Here each BMP keeps its own values; if they differ, the current notebook cannot represent them without changes.",
    "Final priority classes: the Step 3 notebook makes 3 classes from the 25th and 75th percentiles and has no class-count setting. Slide 11 shows 4 classes (Very High, High, Moderate, Low) and suggests the number of classes might be selectable; that is not documented, so it is shown read-only.",
    "Storm event: only the 2-year, 24-hour rainfall grid (RF_24hr_2yr_Grid.tif) is used by the Step 3 notebook and present in Inputs. The 100-year event on slide 11 has no data.",
    "Priority scores: Low 0.50, Moderate 0.75, High 1.00 for each criterion (Step 3 notebook class_to_score).",
    "Distance to natural drainage is in feet, as implemented in the Step 3 notebook; the HTML prototype notes that the manuscript table labels metres.",
    "Slide 11 shows an \"Exclude sensitive areas\" switch; no rule for it is documented in the criteria document or notebooks, so it is not included.",
    "Criterion weights are derived from the AHP pairwise comparisons (eigenvector method, consistency ratio threshold 0.10), as in Step 3; weights are not typed directly.",
    "Green roof excludes saturated hydraulic conductivity; the remaining four weights are renormalised (Step 3 notebook).",
    "Missing groundwater data pass the groundwater screen (Step 2 notebook). The riparian setback is measured from the existing-condition riparian areas (water, wetlands and FEMA Zone A buffered by the riparian buffer), including those outside the selection.",
    "Existing conditions are calculated on the server with the Step 1 notebook rules (Run existing conditions). Feasibility screening runs on the server for all 16 runoff-source/BMP combinations with the Step 2 notebook rules. Prioritization (Step 3) is not implemented yet; its settings, the storm event and storage depths do not affect feasibility."
  ];

  return { STEP1: STEP1, SOURCES: SOURCES, PARAMS: PARAMS, BMPS: BMPS, DEPTH_CM: DEPTH_CM, CISTERN_LITERS: CISTERN_LITERS,
           STORMS: STORMS, CRITERIA: CRITERIA, AHP_DEFAULT: AHP_DEFAULT, PRIORITY_CLASSES: PRIORITY_CLASSES,
           REFERENCE_NOTES: REFERENCE_NOTES };
})();

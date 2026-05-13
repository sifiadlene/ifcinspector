# ifcinspector

Config-driven extractor that reads an IFC file and emits a structured JSON report covering project info, an optional representation-context coordinate check, site geolocation, and **unique observed values** for the property names listed in [config.json](config.json) (case-insensitive, including type-inherited property sets).

## Features

- **Configurable**: property names and (optionally) the expected coordinate point are read from [config.json](config.json) — no code changes needed to add or remove fields. If `CoordinatePoint` is omitted, the WCS check is skipped.
- **Representation-context WCS check** *(only when `CoordinatePoint` is configured)*: compares every `IfcGeometricRepresentationContext.WorldCoordinateSystem.Location` to the configured `IFCCARTESIANPOINT` within ε=1e-6. Reports each context's coordinate verbatim and an aggregate `all_match` verdict. Explicitly **not** a survey/georeferencing pass — only a WCS sanity check.
- **Site geolocation**: decodes `IfcSite.RefLatitude` / `RefLongitude` from the IFC compound-plane-angle integer tuple (`(deg, min, sec, micro-sec)`) into decimal degrees. Surfaced as informational only.
- **Unique-value extraction with type inheritance**: scans every `IfcElement` occurrence including property sets inherited via `IfcRelDefinesByType → IfcTypeObject.HasPropertySets`. Identical values are collapsed into a single record per code with `occurrence_count`, `element_count`, and the list of carrying `element_guids`. Identical values surfaced from both occurrence and type psets are merged.
- **Case-insensitive matching**: `Uniclass_SLCode` and `Uniclass_SlCode` collapse to the canonical name. Observed casings are recorded under `casings_observed` per unique-value record and aggregated under `gaps.casing_variants`.
- **Robust IFC value normalization**: handles `IfcPropertySingleValue`, `IfcPropertyEnumeratedValue`, `IfcPropertyListValue`, `IfcPropertyBoundedValue`, and `IfcPropertyReferenceValue`. `IfcPropertyTableValue` is skipped explicitly. Each value carries its raw IFC type (`IfcLabel`, `IfcText`, `IfcIdentifier`, …).
- **Classification warning channel**: scans `IfcRelAssociatesClassification` for Uniclass-flavored references (source name matches `/uniclass/i` or identification starts with `Co_`, `En_`, `SL_`, `SS_`, `EF_`, `Pr_`). Surfaces them under `classification_warnings` so Uniclass data living outside property sets is not silently ignored.
- **Gap analysis**: per-code `presence_count`, `distinct_value_count`, codes absent from the file, and casing variants — with an explicit `denominator_note` documenting how the counts are computed.
- **Single-file CLI**: one [extract.py](extract.py), no package, no test harness.

## Requirements

- Python 3.10+ (developed on 3.12).
- [`ifcopenshell`](https://pypi.org/project/ifcopenshell/) ≥ 0.8.

The repo ships an [`uv`](https://docs.astral.sh/uv/)-managed virtualenv at `.venv/`.

## Installation

```bash
# Recommended: uv-managed venv
uv venv --python 3.12 .venv
source .venv/bin/activate
uv pip install ifcopenshell

# Or with stock Python
python3 -m venv .venv
source .venv/bin/activate
pip install ifcopenshell
```

## Usage

```bash
# Default: read data/QTMP-PDT-TMBBUAR00-M3D-MA5111.ifc with config.json, write to stdout
python extract.py

# Specify everything explicitly
python extract.py \
  --ifc data/QTMP-WSP-TSWCIDD00-M3D-MA0111.ifc \
  --config config.json \
  --out report-MA0111.json
```

### CLI options

| Flag | Default | Description |
|---|---|---|
| `--ifc` | `data/QTMP-PDT-TMBBUAR00-M3D-MA5111.ifc` | Path to the `.ifc` (STEP) file. |
| `--config` | `config.json` | Path to the config file. |
| `--out` | `-` (stdout) | Output JSON path. Use `-` to write to stdout. |

## Configuration

[config.json](config.json) holds the rules the extractor evaluates against the IFC file.

```json
{
  "Default": {
    "UniclassCodes": [
      "TfNSW_UniclassAssetLocationCode",
      "TfNSW_UniclassAssetLocationTitle",
      "Uniclass_CoCode",
      "Uniclass_CoTitle",
      "Uniclass_EnCode",
      "Uniclass_EnTitle",
      "Uniclass_SLCode"
    ]
  },
  "Custom": {}
}
```

| Key | Type | Description |
|---|---|---|
| `Default.UniclassCodes` | list of strings | Property names (case-insensitive) to extract from every `IfcElement`. |
| `Default.CoordinatePoint` | string (optional) | An `IFCCARTESIANPOINT((x, y, z));` literal — whitespace and trailing `;` tolerant. When present, every project-level WCS is compared against it. When omitted, the WCS check is skipped entirely. |
| `Custom` | object | Shallow-merged over `Default` (Custom wins). Useful for per-deployment overrides. |

The match is case-insensitive but the output preserves the canonical casing from `config.json`. Original file casings are aggregated under each unique-value record's `casings_observed` and surfaced under `gaps.casing_variants`.

## Output schema

Top-level keys of the emitted JSON:

| Key | Description |
|---|---|
| `source` | `ifc_path`, IFC `schema` (e.g. `IFC4`, `IFC4X3`), and the raw `FILE_NAME` header line. |
| `project` | `IfcProject` `guid`, `name`, `long_name`. |
| `coordinate_point` *(optional)* | Configured tuple, ε, per-context actual coordinates, aggregate `all_match`, and a clarifying `note`. Only emitted when `CoordinatePoint` is set in config. |
| `site_geolocation` | List of sites with DMS-decoded `ref_latitude_decimal` / `ref_longitude_decimal`, `ref_elevation`, plus the raw integer tuples. |
| `uniclass_codes_configured` | Echo of the canonical code list. |
| `unique_values_per_code` | For every configured code, an array of unique observed values (see record shape below). Codes with zero occurrences map to an empty array. |
| `gaps` | `presence_count_per_code` (distinct elements carrying the code), `distinct_value_count_per_code` (unique values seen), `codes_not_present_in_file`, `casing_variants`, with a `denominator_note`. |
| `classification_warnings` | Uniclass-flavored `IfcRelAssociatesClassification` references (informational). |
| `summary` | Quick counts: total elements scanned, elements with ≥1 configured code, distinct codes found, total unique values across codes, classification-warning count. |

### Unique-value record shape

```json
{
  "value": "SL_80_35_13",
  "raw_type": "IfcLabel",
  "occurrence_count": 247,
  "element_count": 247,
  "casings_observed": ["Uniclass_SlCode"],
  "source_psets": ["Uniclass_Location"],
  "sources": ["occurrence"],
  "element_guids": ["3ksYU49m508R0HnRWxLOtI", "..."]
}
```

- `occurrence_count` — total times this exact value was seen (a single element can contribute multiple times if the property appears in multiple psets).
- `element_count` — distinct elements carrying this value.
- `sources` — some subset of `["occurrence", "type"]`; `"type"` means inherited via `IfcRelDefinesByType`.
- Records are sorted by `element_count` descending so the dominant value appears first.

## Sample run

Two IFC files ship under [data/](data) for demonstration. Generated reports:

| File | Schema | Elements | Distinct codes hit | Unique values | Notable observation |
|---|---|---:|---:|---:|---|
| [report-MA5111.json](report-MA5111.json) (Revit / Autodesk) | IFC4X3 | 224 | 0 | 0 | None of the 7 configured codes are present. The file uses Uniformat (via `IfcClassificationReference`) and `Uniclass2015*` property names not listed in this config. |
| [report-MA0111.json](report-MA0111.json) (WSP) | IFC4 | 247 | 5 | 5 | All 247 elements share the **same** Uniclass values, so the dedup output is just 5 records (one per `Uniclass_Co/En/SL` field), each with 247 GUIDs. Casing variant `Uniclass_SlCode` is collapsed to canonical `Uniclass_SLCode`. `TfNSW_*` codes are absent. |

```bash
python extract.py --ifc data/QTMP-PDT-TMBBUAR00-M3D-MA5111.ifc --out report-MA5111.json
python extract.py --ifc data/QTMP-WSP-TSWCIDD00-M3D-MA0111.ifc --out report-MA0111.json
```

## Design notes and limitations

- **Scope is strict to property names listed in `config.json`.** If a file carries Uniclass under a different naming convention (e.g. `Uniclass2015Code`), it will be reported as absent. Add the names to `config.json` to surface them.
- **Coordinate verdict is WCS-only.** A `coordinate_point.all_match: true` does **not** mean the model is correctly georeferenced. It only means the representation contexts' world coordinate system origin equals the configured value within ε. Survey alignment, project base point, and shared-coordinates logic require additional checks not in scope here.
- **Postal address is intentionally NOT used for lat/long.** `IfcPostalAddress` fields are arbitrary strings; geolocation is read only from `IfcSite.RefLatitude` / `RefLongitude`.
- **Property-table values are skipped** with `value: null`, `raw_type: "IfcPropertyTableValue (skipped)"`.
- **Classification refs are informational only.** Even if a Uniclass-flavored `IfcRelAssociatesClassification` is present, it is **not** merged into the `elements` payload — only surfaced under `classification_warnings`. The configured codes are interpreted as property names by design.

## Project layout

```
ifcinspector/
├── config.json            # extraction rules
├── extract.py             # single-file CLI
├── README.md              # this file
├── data/
│   ├── QTMP-PDT-TMBBUAR00-M3D-MA5111.ifc
│   └── QTMP-WSP-TSWCIDD00-M3D-MA0111.ifc
├── report-MA5111.json     # generated
├── report-MA0111.json     # generated
└── .venv/                 # uv-managed virtualenv
```

#!/usr/bin/env python3
"""Extract config-driven information from an IFC file.

Driven by ``config.json``:

* ``Default.CoordinatePoint`` — an ``IFCCARTESIANPOINT((x, y, z));`` literal
  that is compared to every ``IfcGeometricRepresentationContext``
  ``WorldCoordinateSystem`` in the file. This is a representation-context
  check, not a survey/georeferencing verdict.
* ``Default.UniclassCodes`` — property names (case-insensitive) to extract
  from every ``IfcElement`` occurrence, including type-inherited psets.

Usage::

    pip install ifcopenshell
    python extract.py --ifc data/QTMP-PDT-TMBBUAR00-M3D-MA5111.ifc \\
        --config config.json --out report.json

Outputs a single structured JSON document. See README/plan for shape.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

import ifcopenshell
import ifcopenshell.util.element as ifc_elem


# ---------------------------------------------------------------------------
# Config loader
# ---------------------------------------------------------------------------

_CART_RE = re.compile(
    r"IFCCARTESIANPOINT\s*\(\s*\(\s*"
    r"([-+0-9.eE]+)\s*,\s*([-+0-9.eE]+)\s*,\s*([-+0-9.eE]+)\s*\)\s*\)\s*;?\s*",
    re.IGNORECASE,
)


def load_config(path: Path) -> dict[str, Any]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    default = raw.get("Default", {}) or {}
    custom = raw.get("Custom", {}) or {}
    merged = {**default, **custom}  # shallow Custom-wins

    cp: tuple[float, float, float] | None = None
    cp_str = (merged.get("CoordinatePoint") or "").strip()
    if cp_str:
        m = _CART_RE.search(cp_str)
        if not m:
            raise ValueError(
                f"CoordinatePoint must look like 'IFCCARTESIANPOINT((x, y, z));'; "
                f"got {cp_str!r}"
            )
        cp = (float(m.group(1)), float(m.group(2)), float(m.group(3)))

    codes_raw = merged.get("UniclassCodes") or []
    if not isinstance(codes_raw, list):
        raise ValueError("UniclassCodes must be a list of property names")
    lookup: dict[str, str] = {}
    for c in codes_raw:
        if not isinstance(c, str) or not c:
            raise ValueError(f"UniclassCodes entries must be non-empty strings; got {c!r}")
        lookup[c.lower()] = c

    return {
        "coordinate_point": cp,
        "uniclass_codes": list(codes_raw),
        "uniclass_lookup": lookup,
    }


# ---------------------------------------------------------------------------
# Phase 3 — Representation-context WCS check
# ---------------------------------------------------------------------------

EPS = 1e-6


def _coords_or_origin(point) -> tuple[float, float, float]:
    if point is None:
        return (0.0, 0.0, 0.0)
    coords = getattr(point, "Coordinates", None) or ()
    out = [float(c) for c in coords]
    while len(out) < 3:
        out.append(0.0)
    return (out[0], out[1], out[2])


def project_info(model) -> dict[str, Any]:
    project = next(iter(model.by_type("IfcProject")), None)
    if project is None:
        return {"guid": None, "name": None, "long_name": None}
    return {
        "guid": project.GlobalId,
        "name": project.Name,
        "long_name": project.LongName,
    }


def check_wcs(model, configured: tuple[float, float, float]) -> dict[str, Any]:
    project = next(iter(model.by_type("IfcProject")), None)
    contexts: list[dict[str, Any]] = []
    rep_contexts = []
    if project is not None and project.RepresentationContexts:
        rep_contexts = list(project.RepresentationContexts)

    for ctx in rep_contexts:
        # Only top-level geometric contexts; skip subcontexts.
        if not ctx.is_a("IfcGeometricRepresentationContext"):
            continue
        if ctx.is_a("IfcGeometricRepresentationSubContext"):
            continue
        wcs = getattr(ctx, "WorldCoordinateSystem", None)
        location = getattr(wcs, "Location", None) if wcs is not None else None
        actual = _coords_or_origin(location)
        matches = all(abs(a - c) <= EPS for a, c in zip(actual, configured))
        contexts.append(
            {
                "context_identifier": ctx.ContextIdentifier,
                "context_type": ctx.ContextType,
                "actual": list(actual),
                "matches_config": matches,
            }
        )

    all_match = bool(contexts) and all(c["matches_config"] for c in contexts)

    return {
        "configured": list(configured),
        "epsilon": EPS,
        "note": (
            "Representation-context WCS check only. This does NOT verify "
            "survey/georeferencing or shared-coordinates alignment."
        ),
        "contexts": contexts,
        "all_match": all_match,
    }


# ---------------------------------------------------------------------------
# Phase 3 (cont) — Site geolocation
# ---------------------------------------------------------------------------


def _dms_to_decimal(dms) -> float | None:
    """IfcCompoundPlaneAngleMeasure: (deg, min, sec, [millionths]) ints."""
    if not dms:
        return None
    parts = list(dms) + [0, 0, 0]
    deg, minutes, seconds, micro = parts[0], parts[1], parts[2], parts[3]
    sign = -1.0 if deg < 0 or minutes < 0 or seconds < 0 or micro < 0 else 1.0
    deg, minutes, seconds, micro = abs(deg), abs(minutes), abs(seconds), abs(micro)
    return sign * (deg + minutes / 60.0 + (seconds + micro / 1_000_000.0) / 3600.0)


def site_geolocation(model) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for site in model.by_type("IfcSite"):
        out.append(
            {
                "guid": site.GlobalId,
                "name": site.Name,
                "ref_latitude_decimal": _dms_to_decimal(site.RefLatitude),
                "ref_longitude_decimal": _dms_to_decimal(site.RefLongitude),
                "ref_elevation": site.RefElevation,
                "raw_ref_latitude": list(site.RefLatitude) if site.RefLatitude else None,
                "raw_ref_longitude": list(site.RefLongitude) if site.RefLongitude else None,
            }
        )
    return out


# ---------------------------------------------------------------------------
# Phase 4 — Uniclass property extraction
# ---------------------------------------------------------------------------


def _normalize_value(prop) -> dict[str, Any]:
    """Normalize an IfcProperty subtype to {value, raw_type}."""
    if prop is None:
        return {"value": None, "raw_type": None}
    cls = prop.is_a()

    if cls == "IfcPropertySingleValue":
        nv = prop.NominalValue
        if nv is None:
            return {"value": None, "raw_type": None}
        wrapped = getattr(nv, "wrappedValue", None)
        return {"value": wrapped, "raw_type": nv.is_a()}

    if cls == "IfcPropertyEnumeratedValue":
        vals = prop.EnumerationValues or ()
        return {
            "value": [getattr(v, "wrappedValue", None) for v in vals],
            "raw_type": "IfcPropertyEnumeratedValue",
        }

    if cls == "IfcPropertyListValue":
        vals = prop.ListValues or ()
        return {
            "value": [getattr(v, "wrappedValue", None) for v in vals],
            "raw_type": "IfcPropertyListValue",
        }

    if cls == "IfcPropertyBoundedValue":
        return {
            "value": {
                "lower": getattr(prop.LowerBoundValue, "wrappedValue", None)
                if prop.LowerBoundValue
                else None,
                "upper": getattr(prop.UpperBoundValue, "wrappedValue", None)
                if prop.UpperBoundValue
                else None,
                "set_point": getattr(prop.SetPointValue, "wrappedValue", None)
                if getattr(prop, "SetPointValue", None)
                else None,
            },
            "raw_type": "IfcPropertyBoundedValue",
        }

    if cls == "IfcPropertyTableValue":
        return {"value": None, "raw_type": "IfcPropertyTableValue (skipped)"}

    if cls == "IfcPropertyReferenceValue":
        ref = prop.PropertyReference
        return {
            "value": str(ref) if ref is not None else None,
            "raw_type": "IfcPropertyReferenceValue",
        }

    return {"value": None, "raw_type": cls}


def _collect_psets_from_element(elem, *, inherited: bool) -> list:
    """Return list of (source, IfcPropertySet) pairs visible from elem.

    inherited=True: include those inherited via IfcRelDefinesByType.
    inherited=False: occurrence-only.
    """
    psets: list = []

    # Occurrence-level via IfcRelDefinesByProperties
    for rel in getattr(elem, "IsDefinedBy", None) or ():
        if rel.is_a("IfcRelDefinesByProperties"):
            pdef = rel.RelatingPropertyDefinition
            if pdef is not None and pdef.is_a("IfcPropertySet"):
                psets.append(("occurrence", pdef))

    if inherited:
        for rel in getattr(elem, "IsTypedBy", None) or ():
            if rel.is_a("IfcRelDefinesByType"):
                tobj = rel.RelatingType
                if tobj is None:
                    continue
                for tps in getattr(tobj, "HasPropertySets", None) or ():
                    if tps.is_a("IfcPropertySet"):
                        psets.append(("type", tps))
    return psets


def _value_signature(value: Any) -> str:
    """Stable JSON signature for grouping unique values."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def extract_unique_values(model, lookup: dict[str, str]) -> dict[str, Any]:
    """For each configured code, collect unique observed values.

    Returns ``{canonical_code: [unique_value_record, ...]}``. Each record:
        {
            "value": <unwrapped>,
            "raw_type": "IfcLabel" | ...,
            "occurrence_count": int,            # times this exact value was seen
            "element_count": int,                # distinct elements carrying it
            "casings_observed": [...],           # property-name casings in file
            "source_psets": [...],               # distinct pset names
            "sources": ["occurrence" | "type"],  # distinct sources
            "element_guids": [...],              # distinct element GlobalIds
        }

    Per-element duplicates (same code on same element via multiple psets) are
    counted as multiple occurrences but a single element. Identical values
    surfaced from both occurrence and type psets collapse into one record.
    """
    # buckets[code][value_signature] = aggregator dict
    buckets: dict[str, dict[str, dict[str, Any]]] = {c: {} for c in lookup.values()}

    for elem in model.by_type("IfcElement"):
        elem_guid = elem.GlobalId
        for source, pset in _collect_psets_from_element(elem, inherited=True):
            pset_name = pset.Name
            for prop in pset.HasProperties or ():
                pname = prop.Name or ""
                canonical = lookup.get(pname.lower())
                if not canonical:
                    continue
                normalized = _normalize_value(prop)
                value = normalized["value"]
                raw_type = normalized["raw_type"]
                key = f"{raw_type}::{_value_signature(value)}"
                rec = buckets[canonical].get(key)
                if rec is None:
                    rec = {
                        "value": value,
                        "raw_type": raw_type,
                        "occurrence_count": 0,
                        "element_count": 0,
                        "casings_observed": set(),
                        "source_psets": set(),
                        "sources": set(),
                        "element_guids": set(),
                    }
                    buckets[canonical][key] = rec
                rec["occurrence_count"] += 1
                if elem_guid not in rec["element_guids"]:
                    rec["element_count"] += 1
                rec["element_guids"].add(elem_guid)
                rec["casings_observed"].add(pname)
                rec["source_psets"].add(pset_name)
                rec["sources"].add(source)

    # Freeze sets to sorted lists for JSON output.
    out: dict[str, list[dict[str, Any]]] = {}
    for code in lookup.values():
        records = list(buckets.get(code, {}).values())
        # Sort: most-occurring value first, then by string value for stability.
        records.sort(key=lambda r: (-r["element_count"], _value_signature(r["value"])))
        for r in records:
            r["casings_observed"] = sorted(r["casings_observed"])
            r["source_psets"] = sorted(r["source_psets"])
            r["sources"] = sorted(r["sources"])
            r["element_guids"] = sorted(r["element_guids"])
        out[code] = records
    return out


# ---------------------------------------------------------------------------
# Phase 4b — Classification association warning channel
# ---------------------------------------------------------------------------

_UNICLASS_TABLE_PREFIXES = ("Co_", "En_", "SL_", "SS_", "EF_", "Pr_", "Sl_", "Ss_")


def classification_warnings(model) -> list[dict[str, Any]]:
    warnings: list[dict[str, Any]] = []
    for rel in model.by_type("IfcRelAssociatesClassification"):
        rc = rel.RelatingClassification
        if rc is None:
            continue
        ident = getattr(rc, "Identification", None) or getattr(rc, "ItemReference", None)
        rname = getattr(rc, "Name", None)
        ref_src = getattr(rc, "ReferencedSource", None)
        src_name = getattr(ref_src, "Name", None) if ref_src is not None else None

        looks_uniclass = False
        if isinstance(src_name, str) and "uniclass" in src_name.lower():
            looks_uniclass = True
        if isinstance(ident, str) and ident.startswith(_UNICLASS_TABLE_PREFIXES):
            looks_uniclass = True

        if not looks_uniclass:
            continue

        warnings.append(
            {
                "source_classification": src_name,
                "identification": ident,
                "name": rname,
                "related_object_guids": [
                    getattr(o, "GlobalId", None) for o in (rel.RelatedObjects or ())
                ],
            }
        )
    return warnings


# ---------------------------------------------------------------------------
# Phase 5 — Gap analysis
# ---------------------------------------------------------------------------


def gap_analysis(
    unique_values: dict[str, list[dict[str, Any]]],
    configured_codes: list[str],
    total_elements_scanned: int,
) -> dict[str, Any]:
    presence_count: dict[str, int] = {}
    distinct_value_count: dict[str, int] = {}
    canonical_to_observed_casings: dict[str, set[str]] = {}
    elements_with_any_code: set[str] = set()

    for code in configured_codes:
        records = unique_values.get(code, [])
        distinct_value_count[code] = len(records)
        elements_for_code: set[str] = set()
        casings: set[str] = set()
        for r in records:
            elements_for_code.update(r["element_guids"])
            casings.update(r["casings_observed"])
        presence_count[code] = len(elements_for_code)
        elements_with_any_code.update(elements_for_code)
        non_canonical = {c for c in casings if c != code}
        if non_canonical:
            canonical_to_observed_casings[code] = non_canonical

    codes_not_present = [c for c, n in presence_count.items() if n == 0]
    casing_variants = {c: sorted(v) for c, v in canonical_to_observed_casings.items() if v}

    return {
        "denominator_note": (
            "presence_count = distinct elements carrying the code; "
            "distinct_value_count = number of unique (raw_type, value) tuples "
            "observed for that code across all elements."
        ),
        "total_elements_scanned": total_elements_scanned,
        "elements_with_any_code": len(elements_with_any_code),
        "presence_count_per_code": presence_count,
        "distinct_value_count_per_code": distinct_value_count,
        "codes_not_present_in_file": codes_not_present,
        "casing_variants": casing_variants,
    }


# ---------------------------------------------------------------------------
# Phase 6 — Output assembly
# ---------------------------------------------------------------------------


def _read_file_name_header(path: Path) -> str | None:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for _ in range(20):
                line = f.readline()
                if not line:
                    break
                if line.startswith("FILE_NAME"):
                    return line.strip()
    except OSError:
        return None
    return None


def build_report(ifc_path: Path, config_path: Path) -> dict[str, Any]:
    cfg = load_config(config_path)
    model = ifcopenshell.open(str(ifc_path))

    proj = project_info(model)
    cp_block: dict[str, Any] | None = None
    if cfg["coordinate_point"] is not None:
        cp_block = check_wcs(model, cfg["coordinate_point"])

    site = site_geolocation(model)

    unique_values = extract_unique_values(model, cfg["uniclass_lookup"])
    total_elements = sum(1 for _ in model.by_type("IfcElement"))

    gaps = gap_analysis(unique_values, cfg["uniclass_codes"], total_elements)
    cls_warn = classification_warnings(model)

    report: dict[str, Any] = {
        "source": {
            "ifc_path": str(ifc_path),
            "schema": model.schema,
            "file_name_header": _read_file_name_header(ifc_path),
        },
        "project": proj,
    }
    if cp_block is not None:
        report["coordinate_point"] = cp_block
    report["site_geolocation"] = site
    report["uniclass_codes_configured"] = cfg["uniclass_codes"]
    report["unique_values_per_code"] = unique_values
    report["gaps"] = gaps
    report["classification_warnings"] = cls_warn
    report["summary"] = {
        "total_elements_scanned": total_elements,
        "elements_with_any_configured_code": gaps["elements_with_any_code"],
        "distinct_codes_found": sum(1 for n in gaps["presence_count_per_code"].values() if n),
        "total_unique_values": sum(
            n for n in gaps["distinct_value_count_per_code"].values()
        ),
        "classification_warning_count": len(cls_warn),
    }
    return report


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _json_default(obj):
    # ifcopenshell wrappedValue can produce non-JSON types occasionally.
    return str(obj)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument(
        "--ifc",
        default="data/QTMP-PDT-TMBBUAR00-M3D-MA5111.ifc",
        help="Path to the IFC file (STEP/.ifc).",
    )
    parser.add_argument("--config", default="config.json", help="Path to config.json.")
    parser.add_argument(
        "--out",
        default="-",
        help="Output JSON path; '-' for stdout (default).",
    )
    args = parser.parse_args(argv)

    ifc_path = Path(args.ifc)
    config_path = Path(args.config)
    if not ifc_path.is_file():
        parser.error(f"IFC file not found: {ifc_path}")
    if not config_path.is_file():
        parser.error(f"Config file not found: {config_path}")

    report = build_report(ifc_path, config_path)
    text = json.dumps(report, indent=2, ensure_ascii=False, default=_json_default)

    if args.out == "-":
        sys.stdout.write(text + "\n")
    else:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

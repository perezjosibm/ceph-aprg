#!/usr/bin/env python3
"""Merge the FIO correlation dashboard into the generated Crimson OSD dashboard.

Why a merge tool instead of editing JSON by hand
------------------------------------------------
``prometheus/crimson-osd.json`` is *generated*: it is a byte-for-byte copy of
``ceph/monitoring/crimson/crimson-osd.json``, whose README says "Change the
dashboard here, not in the JSON" (the generator is ``gen_dashboard.py``).
Hand-editing the copy would be silently discarded the next time anyone
regenerates it.

The FIO panels are not upstreamable either: ``fio_iops`` and friends come from
a Prometheus Pushgateway that only exists in this lab stack, so they do not
belong in the Ceph tree's dashboard.

So the two stay separate and this script composes them.  Re-run it whenever
the Crimson dashboard is regenerated.

Usage
-----
    ./merge_fio_crimson_dashboard.py                      # uses the defaults below
    ./merge_fio_crimson_dashboard.py --base <crimson.json> \
        --overlay <fio.json> --output <merged.json>

The FIO rows are placed at the top, because the client-side numbers are what
you read first; the whole Crimson dashboard follows underneath, unchanged.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
from typing import Dict, List

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROM_DIR = os.path.join(os.path.dirname(SCRIPT_DIR), "prometheus")

DEFAULT_BASE = os.path.join(PROM_DIR, "crimson-osd.json")
DEFAULT_OVERLAY = os.path.join(PROM_DIR, "ceph_fio_correlation_dashboard.json")
DEFAULT_OUTPUT = os.path.join(PROM_DIR, "crimson-fio-correlation.json")

# The Crimson dashboard drives every panel from a datasource variable named DS
# (gen_dashboard.py: DS = {"type": "prometheus", "uid": "${DS}"}), while the FIO
# dashboard uses DS_PROMETHEUS. Collapse the two so the merged dashboard has a
# single datasource picker.
BASE_DS_VAR = "DS"
OVERLAY_DS_VAR = "DS_PROMETHEUS"

MERGED_TITLE = "Crimson OSD + FIO Correlation"
MERGED_UID = "crimson-fio-correlation"

# Panels whose queries need a metrics source this stack does not scrape by
# default get a warning prepended to their description rather than being
# dropped: they are correct, they just need the right job enabled.
CLASSIC_METRIC_PREFIXES = ("ceph_osd_",)
CLASSIC_NOTE = (
    "NOTE: this panel queries classic ceph_osd_* metrics, which come from the "
    "mgr/prometheus module or ceph_osd_exporter.py -- not from crimson's "
    "native Seastar endpoint (osd_*). It stays empty unless the "
    "ceph_osd_metrics scrape job is up."
)


def load(path: str) -> dict:
    with open(path, "r") as fh:
        return json.load(fh)


def retarget_datasource(node, old_var: str, new_var: str):
    """Rewrite every ``${old_var}`` datasource uid to ``${new_var}``, in place."""
    if isinstance(node, dict):
        if (
            node.get("uid") == "${%s}" % old_var
            and node.get("type") == "prometheus"
        ):
            node["uid"] = "${%s}" % new_var
        for value in node.values():
            retarget_datasource(value, old_var, new_var)
    elif isinstance(node, list):
        for item in node:
            retarget_datasource(item, old_var, new_var)


def panel_uses_classic_metrics(panel: dict) -> bool:
    exprs = " ".join(
        str(t.get("expr", "")) for t in (panel.get("targets") or [])
    )
    return any(prefix in exprs for prefix in CLASSIC_METRIC_PREFIXES)


def overlay_height(panels: List[dict]) -> int:
    """Rows occupied by the overlay, so the base can be pushed below it."""
    if not panels:
        return 0
    return max(p["gridPos"]["y"] + p["gridPos"]["h"] for p in panels)


def merge_templating(base: dict, overlay: dict) -> dict:
    """Base variables first, then the overlay's, minus its datasource picker."""
    merged = copy.deepcopy(base.get("templating", {}).get("list", []))
    seen = {v.get("name") for v in merged}
    for var in overlay.get("templating", {}).get("list", []):
        name = var.get("name")
        # The overlay's own datasource variable is redundant: everything now
        # points at the base's DS.
        if name == OVERLAY_DS_VAR or name in seen:
            continue
        var = copy.deepcopy(var)
        var["datasource"] = {"type": "prometheus", "uid": "${%s}" % BASE_DS_VAR}
        merged.append(var)
        seen.add(name)
    return {"list": merged}


def merge_annotations(base: dict, overlay: dict) -> dict:
    """Keep every annotation query; de-duplicate by name."""
    merged = copy.deepcopy(base.get("annotations", {}).get("list", []))
    seen = {a.get("name") for a in merged}
    for ann in overlay.get("annotations", {}).get("list", []):
        if ann.get("name") in seen:
            continue
        merged.append(copy.deepcopy(ann))
        seen.add(ann.get("name"))
    return {"list": merged}


def merge_panels(base: dict, overlay: dict) -> List[dict]:
    """Overlay panels on top, base panels shifted below, ids made unique."""
    over = copy.deepcopy(overlay.get("panels", []))
    retarget_datasource(over, OVERLAY_DS_VAR, BASE_DS_VAR)

    for panel in over:
        if panel_uses_classic_metrics(panel):
            desc = panel.get("description", "")
            panel["description"] = (desc + "\n\n" if desc else "") + CLASSIC_NOTE

    shift = overlay_height(over)
    base_panels = copy.deepcopy(base.get("panels", []))
    for panel in base_panels:
        panel["gridPos"]["y"] += shift
        # Panels nested inside a collapsed row carry their own grid positions
        for child in panel.get("panels", []) or []:
            child["gridPos"]["y"] += shift

    combined = over + base_panels

    # Renumber so the two id spaces cannot collide (both start at 1).
    next_id = 1
    for panel in combined:
        panel["id"] = next_id
        next_id += 1
        for child in panel.get("panels", []) or []:
            child["id"] = next_id
            next_id += 1
    return combined


def merge(base: dict, overlay: dict) -> dict:
    merged = copy.deepcopy(base)
    merged["title"] = MERGED_TITLE
    merged["uid"] = MERGED_UID
    merged["templating"] = merge_templating(base, overlay)
    merged["annotations"] = merge_annotations(base, overlay)
    merged["panels"] = merge_panels(base, overlay)
    tags = list(dict.fromkeys(list(base.get("tags", [])) + list(overlay.get("tags", [])) + ["fio", "crimson"]))
    merged["tags"] = tags
    return merged


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", default=DEFAULT_BASE,
                        help=f"generated Crimson dashboard (default: {DEFAULT_BASE})")
    parser.add_argument("--overlay", default=DEFAULT_OVERLAY,
                        help=f"FIO correlation dashboard (default: {DEFAULT_OVERLAY})")
    parser.add_argument("--output", default=DEFAULT_OUTPUT,
                        help=f"merged dashboard (default: {DEFAULT_OUTPUT})")
    args = parser.parse_args()

    for path in (args.base, args.overlay):
        if not os.path.exists(path):
            print(f"error: no such file: {path}", file=sys.stderr)
            return 1

    merged = merge(load(args.base), load(args.overlay))
    with open(args.output, "w") as fh:
        json.dump(merged, fh, indent=2)
        fh.write("\n")

    rows = sum(1 for p in merged["panels"] if p.get("type") == "row")
    print(
        f"{args.output}: {len(merged['panels'])} panels ({rows} rows), "
        f"{len(merged['templating']['list'])} variables, "
        f"{len(merged['annotations']['list'])} annotation queries"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

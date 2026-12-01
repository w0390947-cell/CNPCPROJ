"""Synthetic two-region network for contract and catalog tests."""

import json
from pathlib import Path

from oilfield_energy.bootstrap.adapters.research_catalog import ResearchCatalog, freeze_network
from oilfield_energy.workflows.research_case.contracts_inventory import NetworkCaseEntry, NetworkResearchCase


def seed_legacy_case(directory: Path, case_id: str, case: NetworkResearchCase) -> NetworkCaseEntry:
    """Install a record from before runnable inputs were required."""
    digest, raw = freeze_network(case)
    with ResearchCatalog(directory).connection() as db:
        db.execute("INSERT INTO cases VALUES (?, ?, ?, ?, ?)", (case_id, digest, case.title, digest, raw))
        db.execute("INSERT INTO network_case_index VALUES (?, ?)", (case_id, json.dumps(case.network.members)))
    return NetworkCaseEntry(case_id=case_id, title=case.title, input_sha256=digest, regions=case.network.members)


def catalog():
    def region(key, devices):
        return {
            "id": key,
            "title": key,
            "boundary": "synthetic boundary",
            "notes": [],
            "nodes": [{"id": "bus", "station": key, "name": "bus", "voltage_kv": 10}],
            "branches": [],
            "resources": devices,
            "impedances": [],
            "meters": [],
            "diagram_png": "iVBORw0KGgo=",
            "diagram_caption": "Synthetic fixture",
            "diagram_width": 1,
            "diagram_height": 1,
        }

    devices = [
        {
            "id": key,
            "name": key,
            "node": "bus",
            "kind": kind,
            "capacity": 1,
            "energy_mwh": 2 if kind == "storage" else None,
            "source": "synthetic",
        }
        for key, kind in (
            ("pv_a", "pv"),
            ("pv_b", "pv"),
            ("pcs_a", "storage"),
            ("pcs_b", "storage"),
        )
    ]
    return {
        "version": "network-inventory-v1",
        "title": "fixture",
        "members": ["a", "b"],
        "regions": [region("a", devices), region("b", [])],
        "sources": [{"filename": "fixture", "sha256": "0" * 64}],
        "ties": [
            {
                "name": "tie",
                "first_region": "a",
                "first_node": "bus",
                "second_region": "b",
                "second_node": "bus",
                "source": "synthetic",
            }
        ],
    }

# SPDX-FileCopyrightText: Copyright (C) 2021-2026 Software Radio Systems Limited
# SPDX-FileCopyrightText: Copyright (C) 2026 OCUDU contributors
# SPDX-License-Identifier: BSD-3-Clause-Open-MPI

"""cu_cp.logical_cells and the NRCellCU objects of the datastore, both ways (``yaml_to_netconf``,
``netconf_to_yaml``).

The CU-CP keeps an administrative state and a barred state per cell in cu_cp.logical_cells. In the datastore
each cell is an NRCellCU whose ocudu_nrcellcu_extensions carries the two. In-process, no server: a config is
overlaid onto the netconf image's bundled gNB or CU-CP config, parsed the way a get-config reply is, and read
back with the functions the adapter renders its config file and addresses its cell commands with.
"""

import os
from pathlib import Path

import xmltodict
import yaml
from pytest import fixture

SEEDS = Path(__file__).resolve().parent.parent / "configs" / "seed"
SCAFFOLDS = Path(os.getenv("NETCONF_CONFIGS_SRC", "/opt/netconf/configs"))

# The standalone CU-CP of the seed tests: gNB 411 (22 bits) on PLMN 90170, sector 2 locked and sector 1 barred.
CUCP_YAML = yaml.safe_load((SEEDS / "cucp_logical_cells.yaml").read_text(encoding="utf-8"))
MOBILITY = {
    "cells": [
        {"nr_cell_id": (411 << 14) | 1, "ncells": [{"nr_cell_id": (411 << 14) | 5}]},
        {"nr_cell_id": (411 << 14) | 5},
    ]
}


@fixture(scope="module")
def seed(o1_adapter_src):
    """(the seed's NRCellCU objects by cellLocalId, the get-config reply it parses to) of a CU-CP or gNB config."""
    _ = o1_adapter_src
    from render_config import load_raw_config  # pylint: disable=import-outside-toplevel
    from yaml_to_netconf import build_netconf  # pylint: disable=import-outside-toplevel

    def run(config, profile="cucp"):
        xml = build_netconf(config, (SCAFFOLDS / f"config_{profile}.xml").read_text(encoding="utf-8"))
        cells = xmltodict.parse(xml)["ManagedElement"]["GNBCUCPFunction"].get("NRCellCU") or []
        cells = cells if isinstance(cells, list) else [cells]
        return {int(cell["attributes"]["cellLocalId"]): cell for cell in cells}, load_raw_config(xml)

    return run


def _state(cell):
    ext = cell["attributes"].get("ocudu_nrcellcu_extensions")
    return None if ext is None else (ext["admin_state"], ext["cell_barred"])


def test_each_logical_cell_is_an_nrcellcu_with_its_state(seed):
    """One NRCellCU per entry, cellLocalId its sector_id; a key the entry leaves out is written at OCUDU's
    default, and admin_state in the case the model has."""
    cells, _ = seed(CUCP_YAML)
    assert {local_id: _state(cell) for local_id, cell in cells.items()} == {
        1: ("unlocked", "true"),
        2: ("locked", "false"),
    }


def test_the_cells_serve_the_plmn_of_the_cu_cp(seed):
    """The NRCellCU carries the PLMN the CU-CP serves, not the bundled config's: it is the PLMN of the cgi the
    adapter addresses the cell with."""
    from netconf_to_yaml import extract_cell_states  # pylint: disable=import-outside-toplevel

    cells, raw_config = seed(CUCP_YAML)
    for cell in cells.values():
        plmn_info = cell["attributes"]["pLMNInfoList"]
        assert (plmn_info["mcc"], plmn_info["mnc"]) == ("901", "70")
    assert extract_cell_states(raw_config) == {
        ("90170", (411 << 14) | 1): {"locked": False, "barred": True},
        ("90170", (411 << 14) | 2): {"locked": True, "barred": False},
    }


def test_a_mobility_cell_that_is_declared_is_one_nrcellcu(seed):
    """A cell in cu_cp.mobility and in cu_cp.logical_cells is one NRCellCU with its relations and its state; a
    mobility cell that is not declared carries no state."""
    config = {**CUCP_YAML, "cu_cp": {**CUCP_YAML["cu_cp"], "mobility": MOBILITY}}
    cells, _ = seed(config)
    assert sorted(cells) == [1, 2, 5]
    assert _state(cells[1]) == ("unlocked", "true") and "NRCellRelation" in cells[1]
    assert _state(cells[5]) is None


def test_the_list_comes_back_ordered_and_complete(seed):
    """The render names every NRCellCU once one carries the extension, a cell without it at OCUDU's defaults,
    ordered by sector_id: a CU-CP that is given the list activates only the cells in it."""
    from netconf_to_yaml import extract_logical_cells  # pylint: disable=import-outside-toplevel

    config = {**CUCP_YAML, "cu_cp": {**CUCP_YAML["cu_cp"], "mobility": MOBILITY}}
    _, raw_config = seed(config)
    assert extract_logical_cells(raw_config) == [
        {"sector_id": 1, "admin_state": "unlocked", "cell_barred": "true"},
        {"sector_id": 2, "admin_state": "locked", "cell_barred": "false"},
        {"sector_id": 5, "admin_state": "unlocked", "cell_barred": "false"},
    ]


def test_a_gnb_lists_the_cells_of_its_du_too(seed):
    """On a gNB the list also names the DU's cells that have no NRCellCU."""
    from netconf_to_yaml import extract_logical_cells  # pylint: disable=import-outside-toplevel

    config = {
        "ru_dummy": {},
        "cell_cfg": {"dl_arfcn": 632628, "band": 78, "channel_bandwidth_MHz": 20, "common_scs": 30},
        "cells": [{"pci": 1}, {"pci": 2}],
        "cu_cp": {"amf": {"no_core": True}, "logical_cells": [{"sector_id": 1, "admin_state": "locked"}]},
    }
    _, raw_config = seed(config, "gnb")
    assert [(cell["sector_id"], cell["admin_state"]) for cell in extract_logical_cells(raw_config)] == [
        (0, "unlocked"),
        (1, "locked"),
    ]


def test_a_cell_declared_with_nothing_set_is_still_declared(seed):
    """The extension is a presence container: a cell that carries it with both leaves at their defaults comes
    from the server with an empty element, and is in the list like any declared cell."""
    from netconf_to_yaml import extract_cell_states, extract_logical_cells  # pylint: disable=import-outside-toplevel

    _, raw_config = seed(CUCP_YAML)
    for cell in raw_config["data"]["ManagedElement"]["GNBCUCPFunction"]["NRCellCU"]:
        cell["attributes"]["ocudu_nrcellcu_extensions"] = None
    assert extract_logical_cells(raw_config) == [
        {"sector_id": 1, "admin_state": "unlocked", "cell_barred": "false"},
        {"sector_id": 2, "admin_state": "unlocked", "cell_barred": "false"},
    ]
    assert all(state == {"locked": False, "barred": False} for state in extract_cell_states(raw_config).values())


def test_no_declared_cell_renders_no_list(seed, o1_adapter_src):
    """Without the extension on any NRCellCU the config file has no cu_cp.logical_cells, as before."""
    from config_manager import render_yaml  # pylint: disable=import-outside-toplevel
    from netconf_to_yaml import extract_cell_states, extract_logical_cells  # pylint: disable=import-outside-toplevel

    config = {**CUCP_YAML, "cu_cp": {"amf": CUCP_YAML["cu_cp"]["amf"], "mobility": MOBILITY}}
    _, raw_config = seed(config)
    assert extract_logical_cells(raw_config) == [] and extract_cell_states(raw_config) == {}
    templates = str(Path(o1_adapter_src).parent / "templates")
    assert "logical_cells" not in yaml.safe_load(render_yaml(raw_config, "cucp", "cucp.yaml", templates))["cu_cp"]

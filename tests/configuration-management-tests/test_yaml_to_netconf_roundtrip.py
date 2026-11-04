# SPDX-FileCopyrightText: Copyright (C) 2021-2026 Software Radio Systems Limited
# SPDX-FileCopyrightText: Copyright (C) 2026 OCUDU contributors
# SPDX-License-Identifier: BSD-3-Clause-Open-MPI

"""The YAML -> NETCONF -> YAML round trip of a standalone DU config (``yaml_to_netconf``,
``render_config``).

A seed built from a DU's YAML with ``yaml_to_netconf`` must render back, through the
adapter's own forward path (``config_manager.render_yaml``, the context ``write_full_config``
uses), to the config it came from. In-process, no server: the seed is overlaid onto the
bundled DU scaffold (``tests/configs/du/du_config_1.xml``), parsed the way a get-config reply
is, and rendered with the DU template. The parts proven here are the ones a DU config
cannot do without: the gNB identity, the F1 endpoints, one ``cellLocalId`` per cell, the
cell's standard attributes and channel blocks, the flat sections.
"""

from pathlib import Path

import xmltodict
import yaml
from pytest import fixture

SCAFFOLD = Path(__file__).parent.parent / "configs" / "du" / "du_config_1.xml"

DU_YAML = {
    "gnb_id": 411,
    "gnb_id_bit_length": 22,
    "gnb_du_id": 1,
    "f1ap": {"addrs": "cu-cp.example.invalid", "bind_addrs": "0.0.0.0"},
    "f1u": {"socket": [{"bind_addr": "0.0.0.0"}], "bind_port": 2153, "peer_port": 2152},
    "cells": [
        {
            "sector_id": 1,
            "pci": 7,
            "dl_arfcn": 632628,
            "channel_bandwidth_MHz": 10,
            "common_scs": 30,
            "band": 78,
            "plmn": "90170",
            "tac": 7,
            "nof_antennas_dl": 1,
            "nof_antennas_ul": 1,
            "ssb": {"ssb_block_power_dbm": -10},
            "prach": {"prach_config_index": 159, "zero_correlation_zone": 0, "prach_root_sequence_index": 1},
            "pdsch": {"mcs_table": "qam256"},
            "pusch": {"mcs_table": "qam256"},
        }
    ],
    "ru_sdr": {"device_driver": "uhd", "device_args": "type=b200", "srate": 23.04, "tx_gain": 80, "rx_gain": 40},
    "log": {"filename": "/tmp/du.log", "all_level": "warning"},
    "metrics": {"enable_json": True, "layers": {"enable_sched": True}},
    "remote_control": {"enabled": True, "bind_addr": "0.0.0.0", "port": 8001},
}


@fixture(scope="module")
def roundtrip(o1_adapter_src):
    """(yaml -> xml -> yaml) of a DU config through the adapter's two directions."""
    from config_manager import render_yaml  # pylint: disable=import-outside-toplevel
    from render_config import load_raw_config  # pylint: disable=import-outside-toplevel
    from yaml_to_netconf import build_netconf  # pylint: disable=import-outside-toplevel

    templates = str(Path(o1_adapter_src).parent / "templates")

    def run(du_yaml):
        xml = build_netconf(du_yaml, SCAFFOLD.read_text(encoding="utf-8"))
        back = yaml.safe_load(render_yaml(load_raw_config(xml), "du", "du.yaml", templates))
        return xml, back

    return run


def test_identity_and_f1_come_back(roundtrip):
    """gnb_id / gnb_id_bit_length / gnb_du_id and the DU's F1-C peer, F1-C bind and F1-U bind survive."""
    _, back = roundtrip(DU_YAML)
    assert (back["gnb_id"], back["gnb_id_bit_length"], back["gnb_du_id"]) == (411, 22, 1)
    assert back["f1ap"] == {"addrs": "cu-cp.example.invalid", "bind_addrs": "0.0.0.0"}
    assert back["f1u"]["socket"] == [{"bind_addr": "0.0.0.0"}]
    assert (back["f1u"]["bind_port"], back["f1u"]["peer_port"]) == (2153, 2152)


def test_one_cell_with_its_sector_id_and_attributes(roundtrip):
    """The YAML's single cell comes back alone, with its cellLocalId as sector_id and its attributes."""
    xml, back = roundtrip(DU_YAML)
    assert len(back["cells"]) == 1, "the scaffold's second cell must be pruned away"
    cell = back["cells"][0]
    assert cell["sector_id"] == 1
    assert (cell["pci"], cell["dl_arfcn"], cell["channel_bandwidth_MHz"], cell["common_scs"]) == (7, 632628, 10, 30)
    assert cell["band"] == 78, "the band survives: the scaffold's base extension names the leaf"
    assert (str(cell["plmn"]), cell["tac"]) == ("90170", 7)
    assert cell["ssb"]["ssb_block_power_dbm"] == -10
    assert cell["prach"]["prach_config_index"] == 159
    assert cell["pdsch"]["mcs_table"] == "qam256"
    managed = xmltodict.parse(xml)["ManagedElement"]
    assert managed["GNBDUFunction"]["NRCellDU"]["attributes"]["cellLocalId"] == "1"


def test_two_cells_keep_distinct_sector_ids(roundtrip):
    """Two cells with sector_id 3 and 5 are two NRCellDU with cellLocalId 3 and 5, and come back so."""
    du_yaml = dict(DU_YAML)
    first = dict(DU_YAML["cells"][0])
    second = dict(first, sector_id=5, pci=8)
    du_yaml["cells"] = [dict(first, sector_id=3), second]
    xml, back = roundtrip(du_yaml)
    cells = xmltodict.parse(xml)["ManagedElement"]["GNBDUFunction"]["NRCellDU"]
    assert [c["attributes"]["cellLocalId"] for c in cells] == ["3", "5"]
    assert [(c["sector_id"], c["pci"]) for c in back["cells"]] == [(3, 7), (5, 8)]


def test_flat_sections_and_log_come_back(roundtrip):
    """ru_sdr, log, metrics and remote_control round-trip through their function extensions."""
    _, back = roundtrip(DU_YAML)
    assert back["ru_sdr"]["tx_gain"] == 80 and back["ru_sdr"]["device_driver"] == "uhd"
    assert back["log"]["all_level"] == "warning"
    assert back["metrics"]["enable_json"] is True and back["metrics"]["layers"]["enable_sched"] is True
    assert back["remote_control"]["port"] == 8001


def test_identity_keeps_no_untouched_function_alive(roundtrip):
    """A DU-only YAML carrying gnb_id leaves the seed with the DU function only."""
    xml, _ = roundtrip(DU_YAML)
    managed = xmltodict.parse(xml)["ManagedElement"]
    assert "GNBDUFunction" in managed
    assert "GNBCUCPFunction" not in managed and "GNBCUUPFunction" not in managed
    assert managed["GNBDUFunction"]["attributes"]["gNBId"] == "411"
    assert managed["GNBDUFunction"]["attributes"]["gNBDUId"] == "1"


def test_a_cloned_cell_without_sector_id_takes_its_index(roundtrip):
    """Cells beyond the scaffold's count and without a sector_id are numbered by position."""
    du_yaml = dict(DU_YAML)
    bare = {k: v for k, v in DU_YAML["cells"][0].items() if k != "sector_id"}
    du_yaml["cells"] = [bare, bare, dict(bare, pci=9)]
    xml, back = roundtrip(du_yaml)
    cells = xmltodict.parse(xml)["ManagedElement"]["GNBDUFunction"]["NRCellDU"]
    # the first two reuse the scaffold's cells (0 and 1); the third is a clone numbered by its index
    assert [c["attributes"]["cellLocalId"] for c in cells] == ["0", "1", "2"]
    assert [c["sector_id"] for c in back["cells"]] == [0, 1, 2]


def test_a_cells_less_yaml_describes_its_one_cell_through_cell_cfg(roundtrip):
    """The gNB's one-cell form (no cells list, the cell in cell_cfg) seeds one NRCellDU and
    comes back as that cell."""
    du_yaml = {k: v for k, v in DU_YAML.items() if k != "cells"}
    du_yaml["cell_cfg"] = dict(DU_YAML["cells"][0], tac=7, plmn="90170")
    xml, back = roundtrip(du_yaml)
    cells = xmltodict.parse(xml)["ManagedElement"]["GNBDUFunction"]["NRCellDU"]
    assert isinstance(cells, dict), "exactly one NRCellDU"
    assert (cells["attributes"]["nRPCI"], cells["attributes"]["cellLocalId"]) == ("7", "1")
    assert len(back["cells"]) == 1 and back["cells"][0]["pci"] == 7 and back["cells"][0]["sector_id"] == 1


def test_a_cell_starts_from_cell_cfg_and_its_own_values_win(roundtrip):
    """Every cells entry inherits from cell_cfg: a value only cell_cfg carries reaches the cell,
    a nested block merges key by key, and the cell's own value wins."""
    cell = dict(DU_YAML["cells"][0])
    arfcn = cell.pop("dl_arfcn")
    du_yaml = dict(DU_YAML, cells=[cell])
    du_yaml["cell_cfg"] = {
        "dl_arfcn": arfcn,
        "pci": 1,
        "prach": {"prach_frequency_start": 2, "zero_correlation_zone": 5},
    }
    _, back = roundtrip(du_yaml)
    assert len(back["cells"]) == 1
    got = back["cells"][0]
    assert got["dl_arfcn"] == arfcn, "only cell_cfg carries it"
    assert got["pci"] == 7, "the cell's own value wins"
    assert got["prach"]["prach_frequency_start"] == 2 and got["prach"]["zero_correlation_zone"] == 0
    assert got["prach"]["prach_config_index"] == 159

# SPDX-FileCopyrightText: Copyright (C) 2021-2026 Software Radio Systems Limited
# SPDX-FileCopyrightText: Copyright (C) 2026 OCUDU contributors
# SPDX-License-Identifier: BSD-3-Clause-Open-MPI

"""The cell identity in the ssb_set payload (``netconf_to_yaml.extract_ssb_runtime_config``).

The gNB looks up the cell of an ssb_set by PLMN and NCI, so the adapter must send
NCI = (gNBId << (36 - gNBIdLength)) | cellLocalId (3GPP TS 38.300). In-process, no server:
the datastore is a seed built from a DU YAML over the bundled DU scaffold.
"""

from pathlib import Path

from pytest import mark

SCAFFOLD = Path(__file__).parent.parent / "configs" / "du" / "du_config_1.xml"

CELL = {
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
}


def _ssb_payload(gnb_id, gnb_id_bit_length, sector_ids):
    from netconf_to_yaml import extract_ssb_runtime_config  # pylint: disable=import-outside-toplevel
    from render_config import load_raw_config  # pylint: disable=import-outside-toplevel
    from yaml_to_netconf import build_netconf  # pylint: disable=import-outside-toplevel

    du_yaml = {
        "gnb_id": gnb_id,
        "gnb_id_bit_length": gnb_id_bit_length,
        "gnb_du_id": 1,
        "cells": [dict(CELL, sector_id=sector_id, pci=7 + i) for i, sector_id in enumerate(sector_ids)],
    }
    return extract_ssb_runtime_config(load_raw_config(build_netconf(du_yaml, SCAFFOLD.read_text(encoding="utf-8"))))


@mark.timeout(60)
@mark.parametrize(
    "gnb_id, gnb_id_bit_length, sector_ids, expected",
    [
        (411, 32, [0], [6576]),
        (411, 22, [3, 5], [(411 << 14) | 3, (411 << 14) | 5]),
    ],
)
def test_ssb_set_carries_the_ts_38_300_nci(o1_adapter_src, gnb_id, gnb_id_bit_length, sector_ids, expected):
    """Each cell's ssb_set entry carries its NCI from gNBId, gNBIdLength and cellLocalId."""
    payload = _ssb_payload(gnb_id, gnb_id_bit_length, sector_ids)
    assert [cell["nci"] for cell in payload] == expected
    assert all(cell["plmn"] == "90170" for cell in payload)

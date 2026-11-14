# SPDX-FileCopyrightText: Copyright (C) 2021-2026 Software Radio Systems Limited
# SPDX-FileCopyrightText: Copyright (C) 2026 OCUDU contributors
# SPDX-License-Identifier: BSD-3-Clause-Open-MPI

"""Low-level endpoint numerology tests for the M-plane client.

scs, cp-length, cp-length-other and offset-to-absolute-frequency-center are
derived from frame_structure and num_prb.
"""

import re

from pytest import mark, raises

ENDPOINT_BASE = {"iq_bitwidth": 9, "compression_type": "STATIC"}


def _render(endpoint_config):
    from ru_config import RuConfig

    controller = RuConfig(None, "running")
    sent = []
    controller.edit_config = lambda xml_request, description="": sent.append((description, xml_request))
    controller.set_oran_uplane_tx_endpoints(dict(endpoint_config))
    controller.set_oran_uplane_rx_endpoints(dict(endpoint_config))
    return dict(sent)


def _endpoints(xml_request):
    """{name: {leaf: [values]}} for each low-level endpoint in an edit."""
    endpoints = {}
    for body in re.findall(r"<low-level-[rt]x-endpoints>(.*?)</low-level-[rt]x-endpoints>", xml_request, re.S):
        leaves = {}
        for leaf, value in re.findall(r"<([a-z-]+)>([^<]*)</\1>", body):
            leaves.setdefault(leaf, []).append(value)
        endpoints[leaves["name"][0]] = leaves
    return endpoints


@mark.timeout(60)
@mark.parametrize(
    "frame_structure, num_prb, expected",
    [
        (193, 273, ("KHZ_30", 88, 72, -3276)),
        (161, 51, ("KHZ_30", 88, 72, -612)),
        (176, 106, ("KHZ_15", 160, 144, -1272)),
        (176, 25, ("KHZ_15", 160, 144, -300)),
    ],
)
def test_endpoint_numerology(o1_adapter_src, frame_structure, num_prb, expected):
    """TS 38.211 5.3.1 normal CP in Ts, freqOffset in half subcarriers."""
    from ofh_config_builder import compute_endpoint_numerology

    _ = o1_adapter_src
    numerology = compute_endpoint_numerology(frame_structure, num_prb)
    assert (
        numerology["scs"],
        numerology["cp_length"],
        numerology["cp_length_other"],
        numerology["offset_to_absolute_frequency_center"],
    ) == expected


@mark.timeout(60)
def test_30khz_273prb_renders_legacy_values(o1_adapter_src):
    """The default 30 kHz / 273 PRB layout renders the former hardcoded leaves."""
    _ = o1_adapter_src
    edits = _render({**ENDPOINT_BASE, "num_prb": 273, "frame_structure": 193})
    for description in ("ORAN Uplane Tx endpoints elements", "ORAN Uplane Rx endpoints elements"):
        for name, leaves in _endpoints(edits[description]).items():
            assert leaves["cp-length"] == ["88"], name
            assert leaves["cp-length-other"] == ["72"], name
            assert leaves["offset-to-absolute-frequency-center"] == ["-3276"], name
            assert set(leaves["scs"]) == {"KHZ_30"}, name


@mark.timeout(60)
def test_15khz_long_prach_endpoints(o1_adapter_src):
    """FDD 15 kHz data endpoints with a long (1.25 kHz) PRACH."""
    _ = o1_adapter_src
    edits = _render(
        {
            **ENDPOINT_BASE,
            "num_prb": 106,
            "frame_structure": 176,
            "prach_frame_structure": 188,
            "prach_num_prb": 70,
            "prach_endpoints": [{"name": "PRACH-0", "eaxc_id": 4}],
        }
    )
    tx = _endpoints(edits["ORAN Uplane Tx endpoints elements"])
    rx = _endpoints(edits["ORAN Uplane Rx endpoints elements"])
    for name, leaves in {**tx, **rx}.items():
        assert leaves["cp-length"] == ["160"], name
        assert leaves["cp-length-other"] == ["144"], name
        assert leaves["offset-to-absolute-frequency-center"] == ["-1272"], name
    for leaves in tx.values():
        assert leaves["scs"] == ["KHZ_15"]
    prach = rx.pop("PRACH-0")
    assert prach["scs"] == ["KHZ_1_25", "KHZ_1_25"], "PRACH scs follows its own frame structure"
    for leaves in rx.values():
        assert leaves["scs"] == ["KHZ_15", "KHZ_15"]


@mark.timeout(60)
def test_invalid_numerology_rejected(o1_adapter_src):
    """Inconsistent frame structures raise instead of rendering edits the O-RU rejects."""
    from ofh_config_builder import compute_endpoint_numerology

    _ = o1_adapter_src
    for frame_structure, num_prb in ((188, 70), (161, 106), (165, 51), (300, 10), ("x", 10), (176, 0)):
        with raises(ValueError):
            compute_endpoint_numerology(frame_structure, num_prb)
    with raises(ValueError):
        _render({**ENDPOINT_BASE, "num_prb": 106, "frame_structure": 176, "prach_frame_structure": 0x85})

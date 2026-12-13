# SPDX-FileCopyrightText: Copyright (C) 2021-2026 Software Radio Systems Limited
# SPDX-FileCopyrightText: Copyright (C) 2026 OCUDU contributors
# SPDX-License-Identifier: BSD-3-Clause-Open-MPI

"""RU performance management tests for the M-plane client.

Requires the ru profile to load o-ran-performance-management; the pm_module
fixture asserts the mock RU advertises it, so a mock that drops the module
fails the suite rather than skipping it. The sim stores the activation config
but produces no measurement results — result reporting is exercised against
real hardware or a future PM state simulator.
"""

import logging
import re

from ncclient.operations import rpc as rpc_ops
from pytest import fixture, mark

logger = logging.getLogger(__name__)

_DELETE_PM = """<config xmlns="urn:ietf:params:xml:ns:netconf:base:1.0">
 <performance-measurement-objects xmlns="urn:o-ran:performance-management:1.0"
  xmlns:nc="urn:ietf:params:xml:ns:netconf:base:1.0" nc:operation="delete"/></config>"""

_PM_CARRIER = "Rx-Array-Carrier-PM"
_CREATE_PM_CARRIER = f"""<config xmlns="urn:ietf:params:xml:ns:netconf:base:1.0">
 <user-plane-configuration xmlns="urn:o-ran:uplane-conf:1.0"><rx-array-carriers>
  <name>{_PM_CARRIER}</name><type>NR</type><absolute-frequency-center>640000</absolute-frequency-center>
  <center-of-channel-bandwidth>3600000000</center-of-channel-bandwidth><channel-bandwidth>100000000</channel-bandwidth>
  <downlink-radio-frame-offset>0</downlink-radio-frame-offset><downlink-sfn-offset>0</downlink-sfn-offset>
  <gain-correction>0.0000</gain-correction><n-ta-offset>25600</n-ta-offset>
 </rx-array-carriers></user-plane-configuration></config>"""
_DELETE_PM_CARRIER = f"""<config xmlns="urn:ietf:params:xml:ns:netconf:base:1.0">
 <user-plane-configuration xmlns="urn:o-ran:uplane-conf:1.0" xmlns:nc="urn:ietf:params:xml:ns:netconf:base:1.0">
  <rx-array-carriers nc:operation="delete"><name>{_PM_CARRIER}</name></rx-array-carriers>
 </user-plane-configuration></config>"""


def _as_list(node):
    if node is None:
        return []
    return node if isinstance(node, list) else [node]


@fixture(scope="session")
def pm_module(ru_config, o1_adapter_src):
    """The RU's o-ran-performance-management capability entry (revision, features)."""
    from ofh_config_builder import parse_module_capabilities

    capabilities = parse_module_capabilities(ru_config.get_yang_library().get("yang-library", {}))
    assert "o-ran-performance-management" in capabilities, (
        "mock RU does not advertise o-ran-performance-management: the ru profile must load it"
    )
    return capabilities["o-ran-performance-management"]


@mark.timeout(90)
def test_pm_activation_roundtrip(ru_config, mock_ru_ssh_manager, pm_module):
    """Default activation lands the rx-window counters in the RU running config."""
    try:
        ru_config.configure_perf_measurement({"rx_window_interval": 30})
        pm = ru_config.get_perf_measurement_config().get("performance-measurement-objects", {})
        assert pm.get("rx-window-measurement-interval") == "30"
        assert pm.get("notification-interval") == "60"
        assert pm.get("enable-file-upload") == "false"

        # the client's own readback uses with-defaults report-all, so unwritten
        # defaults appear there; "never written" is asserted in explicit mode
        import xmltodict

        raw = mock_ru_ssh_manager.get_config(
            source="running",
            filter=("subtree", '<performance-measurement-objects xmlns="urn:o-ran:performance-management:1.0"/>'),
        )
        explicit = xmltodict.parse(
            raw.xml,
            process_namespaces=True,
            namespaces={"urn:o-ran:performance-management:1.0": None, "urn:ietf:params:xml:ns:netconf:base:1.0": None},
        )
        explicit_pm = (explicit.get("rpc-reply", {}).get("data") or {}).get("performance-measurement-objects") or {}
        assert "enable-SFTP-upload" not in explicit_pm, "deprecated leaves must no longer be written"

        objects = {entry["measurement-object"]: entry for entry in _as_list(pm.get("rx-window-measurement-objects"))}
        assert set(objects) == {
            "RX_ON_TIME", "RX_EARLY", "RX_LATE", "RX_CORRUPT", "RX_DUPL", "RX_TOTAL",
            "RX_ON_TIME_C", "RX_EARLY_C", "RX_LATE_C",
        }
        assert all(entry["active"] == "true" and entry["object-unit"] == "RU" for entry in objects.values())
    finally:
        mock_ru_ssh_manager.edit_config(target="running", config=_DELETE_PM)
    # after cleanup only YANG defaults may remain in the report-all view
    residue = ru_config.get_perf_measurement_config().get("performance-measurement-objects") or {}
    assert "rx-window-measurement-objects" not in residue
    assert "rx-window-measurement-interval" not in residue
    assert "notification-interval" not in residue


@mark.timeout(60)
def test_pm_custom_object_subset(ru_config, mock_ru_ssh_manager, pm_module):
    """A caller-provided object subset is honoured verbatim."""
    try:
        ru_config.configure_perf_measurement({"rx_window_objects": ["RX_TOTAL", "RX_LATE"]})
        pm = ru_config.get_perf_measurement_config().get("performance-measurement-objects", {})
        objects = {entry["measurement-object"] for entry in _as_list(pm.get("rx-window-measurement-objects"))}
        assert objects == {"RX_TOTAL", "RX_LATE"}
    finally:
        mock_ru_ssh_manager.edit_config(target="running", config=_DELETE_PM)


@mark.timeout(60)
def test_pm_other_groups_roundtrip(ru_config, mock_ru_ssh_manager, pm_module):
    """The RU's schema takes the transceiver, tx and epe edits — transceiver
    per PORT_NUMBER, epe with the object-unit left to the O-RU — and activates them."""
    try:
        ru_config.configure_perf_measurement(
            {
                "rx_window_objects": [],
                "transceiver_objects": ["RX_POWER"],
                "tx_objects": ["TX_TOTAL"],
                "epe_objects": ["TEMPERATURE"],
            }
        )
        pm = ru_config.get_perf_measurement_config().get("performance-measurement-objects", {})
        for list_name, name in (
            ("transceiver-measurement-objects", "RX_POWER"),
            ("tx-measurement-objects", "TX_TOTAL"),
            ("epe-measurement-objects", "TEMPERATURE"),
        ):
            entries = _as_list(pm.get(list_name))
            assert [entry["measurement-object"] for entry in entries] == [name], list_name
            assert entries[0]["active"] == "true", list_name
        assert pm.get("tx-measurement-interval") == "60"
    finally:
        mock_ru_ssh_manager.edit_config(target="running", config=_DELETE_PM)


@mark.timeout(60)
def test_pm_measurement_groups_roundtrip(ru_config, mock_ru_ssh_manager, pm_module):
    """The RU's schema takes the per-group edits, symbol-rssi on a carrier the test creates."""
    mock_ru_ssh_manager.edit_config(target="running", config=_CREATE_PM_CARRIER)
    carriers = [carrier["name"] for group, carrier in ru_config.get_array_carriers() if group == "rx-array-carriers"]
    try:
        active = ru_config.configure_perf_measurement(
            {
                "rx_window_objects": [],
                "symbol_rssi_objects": ["ALL-UL-SYMBOLS"],
                "symbol_rssi_period": 10,
                "tssi_objects": ["TSSI-IQ-POWER-LEVEL"],
                "rssi_objects": ["RSSI"],
                "tx_antenna_objects": ["VSWR"],
                "tx_antenna_object_unit": "CONNECTOR_BAND",
                "tx_output_power_objects": ["TX-OUTPUT-POWER"],
                "tx_output_power_report_info": ["AVERAGE"],
                "ethernet_objects": ["IN-OCTETS", "OUT-OCTETS"],
                "ethernet_interval": 120,
            }
        )
        assert _PM_CARRIER in carriers and len(active) == 6
        pm = ru_config.get_perf_measurement_config().get("performance-measurement-objects", {})
        for group, names, unit in (
            ("tssi", ["TSSI-IQ-POWER-LEVEL"], "CARRIER_ARRAY_ELEMENT"),
            ("rssi", ["RSSI"], "CARRIER_ARRAY_ELEMENT"),
            ("tx-antenna", ["VSWR"], "CONNECTOR_BAND"),
            ("tx-output-power", ["TX-OUTPUT-POWER"], "TX-ARRAY-CARRIER"),
            ("ethernet", ["IN-OCTETS", "OUT-OCTETS"], "ETH_INTERFACE"),
        ):
            entries = _as_list(pm.get(f"{group}-measurement-objects"))
            assert {entry["measurement-object"] for entry in entries} == set(names), group
            assert all(entry["active"] == "true" and entry["object-unit"] == unit for entry in entries), group
        assert pm.get("ethernet-measurement-interval") == "120"
        assert _as_list(pm["tx-output-power-measurement-objects"])[0]["report-info"] == "AVERAGE"
        assert set(_as_list(pm["tssi-measurement-objects"])[0]["report-info"]) == {"MINIMUM", "MAXIMUM", "AVERAGE"}
        per_carrier = _as_list(pm["symbol-rssi-measurement-objects"]["per-rx-array-carrier-configuration"])
        assert {entry["rx-array-carrier"] for entry in per_carrier} == set(carriers)
        assert all(entry["active"] == "true" and entry["period"] == "10" for entry in per_carrier)
    finally:
        mock_ru_ssh_manager.edit_config(target="running", config=_DELETE_PM)
        mock_ru_ssh_manager.edit_config(target="running", config=_DELETE_PM_CARRIER)


@mark.timeout(60)
def test_pm_invalid_object_rejected(ru_config, pm_module):
    """An unknown measurement-object enum is rejected by the RU's schema."""
    assert ru_config.configure_perf_measurement({"rx_window_objects": ["RX_BANANAS"]}) == {}


@mark.timeout(60)
def test_pm_two_phase_sequencing(o1_adapter_src):
    """Measurement objects are configured while inactive, then activated in a
    separate edit-config, so parameter changes never coincide with an active
    measurement. Client-side sequencing check — no RU needed."""
    from ru_config import RuConfig

    controller = RuConfig(None, "running")
    sent = []
    controller.edit_config = lambda xml_request, description="": sent.append(xml_request)

    controller.configure_perf_measurement({"rx_window_objects": ["RX_TOTAL"], "rx_window_interval": 30})

    assert len(sent) == 2, "expected configure + activate edit-configs"
    configure, activate = sent
    assert "<active>false</active>" in configure
    assert "<rx-window-measurement-interval>30</rx-window-measurement-interval>" in configure
    assert "<report-info>COUNT</report-info>" in configure
    assert "<active>true</active>" in activate
    assert "<measurement-object>RX_TOTAL</measurement-object>" in activate
    assert "report-info" not in activate, "activation must not re-send object parameters"
    assert "measurement-interval" not in activate


class _StubRpcError(rpc_ops.RPCError):
    """RPCError stand-in that skips the base class's rpc-reply XML parsing."""

    def __init__(self, message):  # pylint: disable=super-init-not-called
        Exception.__init__(self, message)


def _reject_objects(unsupported):
    """An edit_config stub that rpc-errors any edit naming an unsupported object.

    Mirrors how a partial-support O-RU rejects the measurement edit — it names
    the offending object in the error ("RX_CORRUPT measurement object not
    supported"), one at a time.
    """

    def _edit(xml_request, description=""):  # noqa: ARG001 - matches edit_config's signature
        for obj in unsupported:
            if re.search(rf"\b{obj}\b", xml_request):
                raise _StubRpcError(f"{obj} measurement object not supported")

    return _edit


@mark.timeout(60)
def test_configure_perf_measurement_degrades_past_unsupported(o1_adapter_src, caplog):
    """Generic degrade path: drop whatever measurement object the O-RU rejects
    and retry, converging on its supported subset — no per-RU list needed."""
    from ru_config import RuConfig

    _ = o1_adapter_src
    controller = RuConfig(None, "running")
    controller.edit_config = _reject_objects(["RX_DUPL", "RX_CORRUPT"])

    with caplog.at_level(logging.INFO):
        active = controller.configure_perf_measurement()

    assert set(active) == {"rx_window_objects"}
    assert "RX_DUPL" not in active["rx_window_objects"] and "RX_CORRUPT" not in active["rx_window_objects"]
    assert "RX_ON_TIME" in active["rx_window_objects"] and "RX_TOTAL" in active["rx_window_objects"]
    assert "retrying without them" in caplog.text


@mark.timeout(60)
def test_configure_perf_measurement_word_boundary(o1_adapter_src):
    """Rejecting the _C variant must not also drop the base object — whole-word
    match, since '_' is a word character."""
    from ru_config import RuConfig

    _ = o1_adapter_src
    controller = RuConfig(None, "running")
    controller.edit_config = _reject_objects(["RX_ON_TIME_C"])

    active = controller.configure_perf_measurement({"rx_window_objects": ["RX_ON_TIME", "RX_ON_TIME_C"]})
    assert active == {"rx_window_objects": ["RX_ON_TIME"]}


@mark.timeout(60)
def test_configure_perf_measurement_all_unsupported(o1_adapter_src):
    """If the O-RU supports none of the objects, PM ends inactive (empty dict),
    not an infinite loop."""
    from ru_config import RuConfig

    _ = o1_adapter_src
    controller = RuConfig(None, "running")
    controller.edit_config = _reject_objects(["RX_ON_TIME", "RX_TOTAL"])

    assert controller.configure_perf_measurement({"rx_window_objects": ["RX_ON_TIME", "RX_TOTAL"]}) == {}


@mark.timeout(60)
def test_rejected_group_does_not_stop_the_others(o1_adapter_src):
    """A group rejected without naming an object does not stop the groups after it."""
    from ru_config import RuConfig

    _ = o1_adapter_src
    controller = RuConfig(None, "running")

    def _reject_transceiver(xml_request, description=""):  # noqa: ARG001
        if "transceiver-measurement-objects" in xml_request:
            raise _StubRpcError("report-info not supported")

    controller.edit_config = _reject_transceiver
    pm_config = {
        "rx_window_objects": ["RX_ON_TIME"],
        "transceiver_objects": ["RX_POWER"],
        "tssi_objects": ["TSSI-IQ-POWER-LEVEL"],
        "rssi_objects": ["RSSI"],
    }
    assert controller.configure_perf_measurement(pm_config) == {
        "rx_window_objects": ["RX_ON_TIME"],
        "tssi_objects": ["TSSI-IQ-POWER-LEVEL"],
        "rssi_objects": ["RSSI"],
    }
    assert controller.pm_skipped == ["transceiver_objects"]


@mark.timeout(60)
def test_measurement_group_rejection_skips_that_group(o1_adapter_src, caplog, rpc_error):
    """A group rejected without naming an object is skipped, a held lock propagates."""
    from ncclient.operations import RPCError
    from pytest import raises
    from ru_config import RuConfig

    _ = o1_adapter_src
    controller = RuConfig(None, "running")
    sent = []

    def _reject_tssi(xml_request, description=""):  # noqa: ARG001
        if "tssi-measurement-objects" in xml_request:
            raise _StubRpcError("invalid-value")
        sent.append(xml_request)

    controller.edit_config = _reject_tssi
    pm_config = {"rx_window_objects": ["RX_ON_TIME"], "tssi_objects": ["TSSI-IQ-POWER-LEVEL"], "rssi_objects": ["RSSI"]}
    with caplog.at_level(logging.WARNING):
        active = controller.configure_perf_measurement(pm_config)
    assert active == {"rx_window_objects": ["RX_ON_TIME"], "rssi_objects": ["RSSI"]}
    assert len(sent) == 4, "configure + activate for rx-window and for rssi"
    assert "rx-window-measurement-objects" in sent[0] and "rssi-measurement-objects" in sent[2]
    assert "O-RU rejected tssi PM measurement object(s) ['TSSI-IQ-POWER-LEVEL']; group skipped" in caplog.text

    def _locked(xml_request, description=""):  # noqa: ARG001
        if "tssi-measurement-objects" in xml_request:
            raise rpc_error("lock-denied")

    controller.edit_config = _locked
    with raises(RPCError):
        controller.configure_perf_measurement(pm_config)


@mark.timeout(60)
def test_measurement_group_drops_the_rejected_object(o1_adapter_src):
    """A group drops the object its rpc-error names and keeps the rest."""
    from ru_config import RuConfig

    _ = o1_adapter_src
    controller = RuConfig(None, "running")
    controller.edit_config = _reject_objects(["OUT-OCTETS"])

    active = controller.configure_perf_measurement(
        {"rx_window_objects": [], "ethernet_objects": ["IN-OCTETS", "OUT-OCTETS"]}
    )
    assert active == {"ethernet_objects": ["IN-OCTETS"]}


@mark.timeout(60)
def test_pm_all_groups_two_phase(o1_adapter_src):
    """transceiver, tx and epe objects get a two-phase edit each, with the content
    the shared edit had; a group's interval is written only when it has objects,
    60 when omitted."""
    from xml.etree import ElementTree as ET

    from ru_config import RuConfig

    _ = o1_adapter_src
    controller = RuConfig(None, "running")
    sent = []
    controller.edit_config = lambda xml_request, description="": sent.append(xml_request)

    controller.configure_perf_measurement(
        {
            "rx_window_objects": [],
            "transceiver_objects": ["RX_POWER", "TEMPERATURE"],
            "tx_objects": ["TX_TOTAL"],
            "epe_objects": ["TEMPERATURE"],
            "tx_interval": 30,
            "notification_interval": 30,
        }
    )

    assert len(sent) == 6
    for xml_request in sent:
        ET.fromstring(xml_request)
    (transceiver, transceiver_on), (tx, tx_on), (epe, epe_on) = sent[0:2], sent[2:4], sent[4:6]
    assert not any("rx-window" in xml_request for xml_request in sent)
    assert "<transceiver-measurement-interval>60</transceiver-measurement-interval>" in transceiver
    assert transceiver.count("<object-unit>PORT_NUMBER</object-unit>") == 2
    assert transceiver.count("<transceiver-measurement-objects>") == 2
    assert "<tx-measurement-interval>30</tx-measurement-interval>" in tx and "<object-unit>RU</object-unit>" in tx
    assert "<epe-measurement-interval>60</epe-measurement-interval>" in epe and "object-unit" not in epe
    assert epe.count("<epe-measurement-objects>") == 1
    for activate, count in ((transceiver_on, 2), (tx_on, 1), (epe_on, 1)):
        assert activate.count("<active>true</active>") == count
        assert "report-info" not in activate and "object-unit" not in activate


@mark.timeout(60)
def test_symbol_rssi_per_rx_array_carrier(o1_adapter_src, caplog):
    """symbol-rssi is written and activated per rx-array-carrier, and skipped
    while the O-RU has none."""
    from ru_config import RuConfig

    _ = o1_adapter_src
    controller = RuConfig(None, "running")
    sent = []
    controller.edit_config = lambda xml_request, description="": sent.append(xml_request)
    controller.get_array_carriers = lambda: [
        ("tx-array-carriers", {"name": "Tx-Array-Carrier-00"}),
        ("rx-array-carriers", {"name": "Rx-Array-Carrier-00"}),
        ("rx-array-carriers", {"name": "Rx-Array-Carrier-01"}),
    ]
    pm_config = {"rx_window_objects": [], "symbol_rssi_objects": ["ALL-UL-SYMBOLS"], "symbol_rssi_period": 10}
    assert controller.configure_perf_measurement(pm_config) == {"symbol_rssi_objects": ["ALL-UL-SYMBOLS"]}
    configure, activate = sent
    assert configure.count("<per-rx-array-carrier-configuration>") == 2 and "Tx-Array-Carrier" not in configure
    assert configure.count("<period>10</period>") == 2 and configure.count("<active>false</active>") == 2
    assert "<object-unit>RX-ARRAY-CARRIER</object-unit>" in configure
    assert activate.count("<active>true</active>") == 2 and "period" not in activate

    sent.clear()
    controller.get_array_carriers = lambda: []
    with caplog.at_level(logging.INFO):
        assert controller.configure_perf_measurement(pm_config) == {}
    assert controller.pm_skipped == ["symbol_rssi_objects"]
    assert not sent and "No rx-array-carriers read" in caplog.text


@mark.timeout(60)
def test_measurement_groups_render_object_unit_and_report_info(o1_adapter_src):
    """A new group writes its first preferred object-unit, the report-info pm_config
    names or the client's, and the notification interval when its own is omitted."""
    from xml.etree import ElementTree as ET

    from ru_config import RuConfig

    _ = o1_adapter_src
    controller = RuConfig(None, "running")
    sent = []
    controller.edit_config = lambda xml_request, description="": sent.append(xml_request)
    controller.configure_perf_measurement(
        {
            "rx_window_objects": [],
            "tx_output_power_objects": ["TX-OUTPUT-POWER"],
            "tx_output_power_object_unit": ["CONNECTOR", "TX-ARRAY-CARRIER"],
            "pim_objects": ["PIM_LEVEL", "PIM_CANCELLED"],
            "pim_report_info": ["AVERAGE"],
            "pim_interval": 300,
            "notification_interval": 120,
        }
    )
    assert len(sent) == 4
    for xml_request in sent:
        ET.fromstring(xml_request)
    power, _, pim, _ = sent
    assert "<object-unit>CONNECTOR</object-unit>" in power and power.count("<report-info>") == 3
    assert "<tx-output-power-measurement-interval>120</tx-output-power-measurement-interval>" in power
    assert "<pim-measurement-interval>300</pim-measurement-interval>" in pim
    assert pim.count("<object-unit>CARRIER_ARRAY_ELEMENT</object-unit>") == 2
    assert pim.count("<report-info>AVERAGE</report-info>") == 2 and "MINIMUM" not in pim


@mark.timeout(60)
def test_configure_perf_measurement_drops_across_groups(o1_adapter_src):
    """Reject-and-retry spans every group: a rejected object leaves its own
    group, and a group the O-RU rejected entirely drops out of the result."""
    from ru_config import RuConfig

    _ = o1_adapter_src
    controller = RuConfig(None, "running")
    controller.edit_config = _reject_objects(["RX_POWER", "TX_TOTAL"])

    active = controller.configure_perf_measurement(
        {
            "rx_window_objects": ["RX_ON_TIME"],
            "transceiver_objects": ["RX_POWER", "VOLTAGE"],
            "tx_objects": ["TX_TOTAL"],
        }
    )
    assert active == {"rx_window_objects": ["RX_ON_TIME"], "transceiver_objects": ["VOLTAGE"]}


# The measurement-capabilitites an O-RU reported in ocudu_o1_adapter#5
_ISSUE_CAPABILITIES = """<data xmlns="urn:ietf:params:xml:ns:netconf:base:1.0">
<performance-measurement-objects xmlns="urn:o-ran:performance-management:1.0">
 <measurement-capabilitites>
  <transceiver-objects><measurement-object>RX_POWER</measurement-object></transceiver-objects>
  <transceiver-objects><measurement-object>TX_POWER</measurement-object></transceiver-objects>
  <transceiver-objects><measurement-object>TX_BIAS_COUNT</measurement-object></transceiver-objects>
  <transceiver-objects><measurement-object>VOLTAGE</measurement-object></transceiver-objects>
  <transceiver-objects><measurement-object>TEMPERATURE</measurement-object></transceiver-objects>
  <rx-window-objects><measurement-object>RX_ON_TIME</measurement-object></rx-window-objects>
  <rx-window-objects><measurement-object>RX_EARLY</measurement-object></rx-window-objects>
  <rx-window-objects><measurement-object>RX_LATE</measurement-object></rx-window-objects>
  <rx-window-objects><measurement-object>RX_CORRUPT</measurement-object></rx-window-objects>
  <rx-window-objects><measurement-object>RX_TOTAL</measurement-object></rx-window-objects>
  <rx-window-objects><measurement-object>RX_ON_TIME_C</measurement-object></rx-window-objects>
  <rx-window-objects><measurement-object>RX_EARLY_C</measurement-object></rx-window-objects>
  <rx-window-objects><measurement-object>RX_LATE_C</measurement-object></rx-window-objects>
  <tx-stats-objects><measurement-object>TX_TOTAL</measurement-object></tx-stats-objects>
  <epe-stats-objects><measurement-object>TEMPERATURE</measurement-object></epe-stats-objects>
  <epe-stats-objects><measurement-object>POWER</measurement-object></epe-stats-objects>
 </measurement-capabilitites>
 <max-bin-count>0</max-bin-count>
</performance-measurement-objects></data>"""


def _issue_ru(edit_config):
    """A dry-run client reading _ISSUE_CAPABILITIES and advertising the PM module."""
    import xmltodict
    from ru_config import RuConfig

    controller = RuConfig(None, "running")
    data = xmltodict.parse(
        _ISSUE_CAPABILITIES,
        process_namespaces=True,
        namespaces={"urn:o-ran:performance-management:1.0": None, "urn:ietf:params:xml:ns:netconf:base:1.0": None},
    )["data"]
    controller.get_perf_measurement_config = lambda operational=False: data
    controller.get_module_capabilities_map = lambda strict=False: {"o-ran-performance-management": {}}
    controller.edit_config = edit_config
    return controller


@mark.timeout(60)
def test_requested_pm_config_narrows_every_group(o1_adapter_src):
    """Each group requests what the O-RU advertises: all of it when the
    profile names none, the profile's set minus the unadvertised otherwise,
    nothing for a group the profile turned off."""
    from ru_pm_bridge import SKIP, requested_pm_config

    _ = o1_adapter_src
    controller = _issue_ru(lambda xml_request, description="": None)

    requested = requested_pm_config(controller, {"rx_window_objects": ["RX_ON_TIME", "RX_DUPL"], "tx_objects": []})
    assert requested["rx_window_objects"] == ["RX_ON_TIME"]
    assert requested["transceiver_objects"] == ["RX_POWER", "TX_POWER", "TX_BIAS_COUNT", "VOLTAGE", "TEMPERATURE"]
    assert requested["tx_objects"] == []
    assert requested["epe_objects"] == ["TEMPERATURE", "POWER"]

    nothing = {key: [] for key in ("rx_window_objects", "transceiver_objects", "tx_objects", "epe_objects")}
    assert requested_pm_config(controller, nothing) is SKIP


@mark.timeout(60)
def test_bridge_converges_on_the_accepted_objects(o1_adapter_src):
    """An object the O-RU advertises but still rejects is dropped from its
    group, and later cycles request exactly the converged set."""
    from ru_pm_bridge import RuPmBridge

    _ = o1_adapter_src
    sent = []
    reject = _reject_objects(["TX_BIAS_COUNT"])

    def _edit(xml_request, description=""):
        reject(xml_request, description)
        sent.append(xml_request)

    bridge = RuPmBridge(None, configure=True)
    bridge.configure(_issue_ru(_edit))

    assert bridge.pm_config["transceiver_objects"] == ["RX_POWER", "TX_POWER", "VOLTAGE", "TEMPERATURE"]
    assert bridge.pm_config["tx_objects"] == ["TX_TOTAL"]
    assert bridge.pm_config["epe_objects"] == ["TEMPERATURE", "POWER"]
    assert len(bridge.pm_config["rx_window_objects"]) == 8
    assert len(sent) == 8, "configure + activate per group"
    assert "TX_BIAS_COUNT" not in "".join(sent)

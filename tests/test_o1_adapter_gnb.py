# SPDX-FileCopyrightText: Copyright (C) 2021-2026 Software Radio Systems Limited
# SPDX-FileCopyrightText: Copyright (C) 2026 OCUDU contributors
# SPDX-License-Identifier: BSD-3-Clause-Open-MPI

import asyncio
import gzip
import io
import json
import logging
import os
from pathlib import Path
from pytest import mark, raises, skip
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

import paramiko
import requests
import websockets
from ncclient.operations import RPCError

logger = logging.getLogger(__name__)


def _update_ssb_block_power(manager, value: int):
    logger.info("Send a NETCONF edit-config to update the SSB block power.")
    manager.edit_config(
        target="running",
        config=f"""
        <config xmlns="urn:ietf:params:xml:ns:netconf:base:1.0">
          <ManagedElement xmlns="urn:3gpp:sa5:_3gpp-common-managed-element">
            <id>ran1</id>
            <GNBDUFunction xmlns="urn:3gpp:sa5:_3gpp-nr-nrm-gnbdufunction">
              <id>du1</id>
              <NRCellDU xmlns="urn:3gpp:sa5:_3gpp-nr-nrm-nrcelldu">
                <id>nrcelldu1</id>
                <attributes>
                  <ocudu_nrcelldu_extensions xmlns="urn:ocudu-nrcelldu-extension:1.0">
                    <ocudu_nrcelldu_ssb_extensions>
                      <ssb_block_power_dbm>{value}</ssb_block_power_dbm>
                    </ocudu_nrcelldu_ssb_extensions>
                  </ocudu_nrcelldu_extensions>
                </attributes>
              </NRCellDU>
            </GNBDUFunction>
          </ManagedElement>
        </config>
        """,
    )


def _update_cell_pci(manager, value: int):
    logger.info("Send a NETCONF edit-config to update the NR PCI (nRPCI).")
    manager.edit_config(
        target="running",
        config=f"""
        <config xmlns="urn:ietf:params:xml:ns:netconf:base:1.0">
          <ManagedElement xmlns="urn:3gpp:sa5:_3gpp-common-managed-element">
            <id>ran1</id>
            <GNBDUFunction xmlns="urn:3gpp:sa5:_3gpp-nr-nrm-gnbdufunction">
              <id>du1</id>
              <NRCellDU xmlns="urn:3gpp:sa5:_3gpp-nr-nrm-nrcelldu">
                <id>nrcelldu1</id>
                <attributes>
                  <nRPCI>{value}</nRPCI>
                </attributes>
              </NRCellDU>
            </GNBDUFunction>
          </ManagedElement>
        </config>
        """,
    )


def _update_rrm_policy_min_ratio(manager, value: int):
    logger.info("Send a NETCONF edit-config to update the RRM policy min ratio.")
    manager.edit_config(
        target="running",
        config=f"""
        <config xmlns="urn:ietf:params:xml:ns:netconf:base:1.0">
          <ManagedElement xmlns="urn:3gpp:sa5:_3gpp-common-managed-element">
            <id>ran1</id>
            <GNBDUFunction xmlns="urn:3gpp:sa5:_3gpp-nr-nrm-gnbdufunction">
              <id>du1</id>
              <NRCellDU xmlns="urn:3gpp:sa5:_3gpp-nr-nrm-nrcelldu">
                <id>nrcelldu1</id>
                <RRMPolicyRatio xmlns="urn:3gpp:sa5:_3gpp-nr-nrm-rrmpolicy">
                  <id>rrm_policy1</id>
                  <attributes>
                    <rRMPolicyMinRatio>{value}</rRMPolicyMinRatio>
                  </attributes>
                </RRMPolicyRatio>
              </NRCellDU>
            </GNBDUFunction>
          </ManagedElement>
        </config>
        """,
    )


@mark.timeout(180)
def test_initial_configuration_written(
    config_path: Path, load_config, assert_qos_srbs_rendered, assert_cu_up_ngu_rendered, running_main_pool
):
    logger.info("Ensure the adapter writes the initial configuration file.")
    config = load_config()
    assert "cells" in config, "cells section not found in config"
    assert config["cells"], "no cells defined in config"
    first_cell = config["cells"][0]
    assert "ssb" in first_cell, "ssb section missing in first cell"
    assert "ssb_block_power_dbm" in first_cell["ssb"], "ssb block power missing"
    assert "warn_on_drop" in config.get("du", {}), "warn_on_drop missing under du"
    assert {"enable_du_e2", "enable_cu_cp_e2", "enable_cu_up_e2", "addrs", "port"} <= set(config["e2"]), "e2 section incomplete"
    if os.getenv("CURRENT_CONFIG_NAME") == "gnb_config_1":
        # The fixture sets non-default values, so a dropped or rewritten leaf fails here.
        assert config["e2"] == {
            "enable_du_e2": True,
            "enable_cu_cp_e2": True,
            "enable_cu_up_e2": True,
            "addrs": ["10.10.0.1"],
            "port": 36500,
            "bind_addrs": ["127.0.0.1"],
            "e2sm_kpm_enabled": True,
        }
    assert_qos_srbs_rendered(config)
    assert_cu_up_ngu_rendered(config)
    assert "nof_segments" in config.get("buffer_pool", {}), "nof_segments missing under buffer_pool"
    main_pool = config.get("expert_execution", {}).get("threads", {}).get("main_pool")
    assert main_pool, "main_pool missing under expert_execution.threads"
    assert {key: str(value) for key, value in main_pool.items()} == running_main_pool, (
        "main_pool differs from the running config"
    )


@mark.timeout(240)
def test_rendered_configuration_accepts_dryrun(dryrun_result):
    logger.info("Ensure the rendered config can be loaded by the component in dry-run mode.")
    assert dryrun_result["status_code"] == 0, (
        f"dry-run failed:\n{dryrun_result['logs']}"
    )


# Rendered cells[0].ntn per config in tests/configs/gnb/. The dryrun alone passes when the
# adapter drops a leaf, so pin the whole section.
_EXPECTED_NTN_CELL = {
    "gnb_ntn_geo": {
        "satellite_idx": 0,
        "cell_specific_koffset": 150,
        "k_mac": 2,
        "ntn_ul_sync_validity_dur": 900,
        "ta_report": True,
        "ta_report_offset_threshold": 2.0,
        "ta_report_sr_enabled": True,
        "ue_specific_koffset_enabled": True,
        "ue_specific_koffset_margin": 3,
        "use_state_vector": True,
        "t_service": 1796083200000,  # 2026-12-01T00:00:00Z
        "reference_location": {"latitude": 53.3498, "longitude": -6.2603},
        "moving_ref_location": {"latitude": 48.8566, "longitude": 2.3522},
        "sat_switch_with_resync": {
            "satellite_idx": 1,
            "t_service_start": 1796083140000,  # 2026-11-30T23:59:00Z
            "polarization": {"dl": "lhcp"},
        },
        # The XML lists idx 1 first: the list must come out in idx order, without idx.
        "ncells": [
            {"satellite_idx": 0, "pci": 2, "polarization": {"dl": "rhcp"}},
            {"satellite_idx": 1, "pci": 3, "polarization": {}},
        ],
    },
    # TN cell that only advertises an NTN neighbour.
    "gnb_tn_ntn_ncells": {"ncells": [{"satellite_idx": 1, "pci": 5}]},
}


@mark.timeout(60)
def test_rendered_ntn_cell(load_config):
    # Look the config up by name: skipping on a missing ntn section would hide a dropped section.
    expected = _EXPECTED_NTN_CELL.get(os.getenv("CURRENT_CONFIG_NAME"))
    if expected is None:
        skip("config has no NTN cell")
    logger.info("Ensure the adapter renders the NTN section of the first cell.")
    assert load_config()["cells"][0].get("ntn") == expected


@mark.timeout(60)
def test_netconf_over_tls_rfc_7589(tls_netconf_manager):
    logger.info("Connect over mutual TLS and verify the running config is fetchable.")
    reply = tls_netconf_manager.get_config(source="running")
    xml = reply.data_xml
    assert xml and "<" in xml


@mark.timeout(240)
def test_runtime_ssb_update_sends_ws_command(
    netconf_manager, load_config, o1_adapter_base_url, wait_for
):
    logger.info("Runtime SSB power change should update config without requiring a restart.")
    session = requests.Session()
    config = load_config()
    initial_value = int(config["cells"][0]["ssb"]["ssb_block_power_dbm"])
    new_value = initial_value - 3 if initial_value > -20 else initial_value + 3

    try:
        _update_ssb_block_power(netconf_manager, new_value)

        def _ssb_updated():
            current = int(load_config()["cells"][0]["ssb"]["ssb_block_power_dbm"])
            return current == new_value

        wait_for(_ssb_updated, timeout=90)

        response = wait_for(
            lambda: session.get(f"{o1_adapter_base_url}/config-healthy", timeout=5),
            timeout=30,
        )
        assert response.status_code == 200, response.text
    finally:
        if new_value != initial_value:
            _update_ssb_block_power(netconf_manager, initial_value)
            wait_for(
                lambda: int(load_config()["cells"][0]["ssb"]["ssb_block_power_dbm"])
                == initial_value,
                timeout=90,
            )


@mark.timeout(240)
def test_non_runtime_change_triggers_restart_request(
    netconf_manager, load_config, o1_adapter_base_url, wait_for
):
    logger.info("Changing non-runtime parameters should request a restart and update config.")
    session = requests.Session()
    config = load_config()
    initial_pci = int(config["cells"][0]["pci"])
    new_pci = (initial_pci + 1) % 504  # keep within valid PCI range

    try:
        _update_cell_pci(netconf_manager, new_pci)

        def _pci_updated():
            current = int(load_config()["cells"][0]["pci"])
            return current == new_pci

        wait_for(_pci_updated, timeout=90)

        def _restart_requested():
            resp = session.get(f"{o1_adapter_base_url}/config-healthy", timeout=5)
            if resp.status_code == 400:
                return {"response": resp}
            return None

        response_payload = wait_for(_restart_requested, timeout=90)
        response = response_payload["response"]
        assert response.status_code == 400
    finally:
        if new_pci != initial_pci:
            _update_cell_pci(netconf_manager, initial_pci)
            wait_for(
                lambda: int(load_config()["cells"][0]["pci"]) == initial_pci,
                timeout=90,
            )
        # Clear restart flag for subsequent tests
        session.post(f"{o1_adapter_base_url}/restarted", timeout=5)
        # Ensure adapter returns to healthy state
        wait_for(
            lambda: session.get(
                f"{o1_adapter_base_url}/config-healthy", timeout=5
            ).status_code
            == 200,
            timeout=60,
        )


_NC_NS = "urn:ietf:params:xml:ns:netconf:base:1.0"
_DU_PARENT = """
<ManagedElement xmlns="urn:3gpp:sa5:_3gpp-common-managed-element">
  <id>ran1</id>
  <GNBDUFunction xmlns="urn:3gpp:sa5:_3gpp-nr-nrm-gnbdufunction">
    <id>du1</id>
    {}
  </GNBDUFunction>
</ManagedElement>
"""


def _edit_running(manager, tree: str):
    manager.edit_config(target="running", config=f'<config xmlns="{_NC_NS}">{tree}</config>')


@mark.timeout(180)
def test_perf_metric_job_create_and_delete_without_restart(
    netconf_manager, config_path, o1_adapter_base_url, read_ws_events, wait_for
):
    logger.info("Creating or deleting a PerfMetricJob is a runtime change and must not restart the gNB.")
    # GNBDUFunction has no PerfMetricJob in the seed, so the adapter sees the whole node added/removed.
    job = _DU_PARENT.format(
        "<PerfMetricJob><id>runtime_job</id><attributes>"
        "<administrativeState>UNLOCKED</administrativeState>"
        "<performanceMetrics>DRB.MaxActiveUeDl</performanceMetrics>"
        "<granularityPeriod>1</granularityPeriod>"
        "<streamTarget>http://ocudu-mock-smo:9560/json</streamTarget>"
        "</attributes></PerfMetricJob>"
    )
    removal = _DU_PARENT.format(
        f'<PerfMetricJob xmlns:nc="{_NC_NS}" nc:operation="remove"><id>runtime_job</id></PerfMetricJob>'
    )

    def _count(cmd):
        return sum(1 for e in read_ws_events() if e.get("cmd") == cmd)

    def _apply(tree):
        """Edit running and wait until the adapter has processed it: it rewrites the gNB config on every change."""
        mtime = config_path.stat().st_mtime_ns
        _edit_running(netconf_manager, tree)
        wait_for(lambda: config_path.stat().st_mtime_ns != mtime, timeout=60)

    quits, subscribes = _count("quit"), _count("metrics_subscribe")
    try:
        _apply(job)
        # A newly active job makes the adapter re-subscribe to the gNB metrics.
        wait_for(lambda: _count("metrics_subscribe") > subscribes, timeout=30)
        _apply(removal)
        assert _count("quit") == quits, "a PerfMetricJob change must not restart the gNB"
        assert requests.get(f"{o1_adapter_base_url}/config-healthy", timeout=5).status_code == 200
    finally:
        _edit_running(netconf_manager, removal)


_NRCELLCU1 = """
<ManagedElement xmlns="urn:3gpp:sa5:_3gpp-common-managed-element">
  <id>ran1</id>
  <GNBCUCPFunction xmlns="urn:3gpp:sa5:_3gpp-nr-nrm-gnbcucpfunction">
    <id>cucp1</id>
    <NRCellCU xmlns="urn:3gpp:sa5:_3gpp-nr-nrm-nrcellcu">
      <id>nrcellcu1</id>
      {}
    </NRCellCU>
  </GNBCUCPFunction>
</ManagedElement>
"""
_NRCELLRELATION_NS = "urn:3gpp:sa5:_3gpp-nr-nrm-nrcellrelation"
# Both NRCellRelations of nrcellcu1, as in the seed config.
_NRCELLCU1_RELATIONS = _NRCELLCU1.format(
    f"""
      <NRCellRelation xmlns="{_NRCELLRELATION_NS}">
        <id>rel-0-to-1</id>
        <attributes>
          <nRFreqRelationRef>NRFreqRelation=intra-freq</nRFreqRelationRef>
          <adjacentNRCellRef>ManagedElement=ran1,GNBCUCPFunction=cucp1,NRCellCU=nrcellcu2</adjacentNRCellRef>
          <isENDCAllowed>false</isENDCAllowed>
          <isMLBAllowed>true</isMLBAllowed>
          <ocudu_nrcellrelation_mobility_extensions xmlns="urn:ocudu-gnbcucpfunction-mobility-extension:1.0">
            <report_config_refs>2</report_config_refs>
            <report_config_refs>3</report_config_refs>
            <report_config_refs>4</report_config_refs>
            <report_config_refs>5</report_config_refs>
          </ocudu_nrcellrelation_mobility_extensions>
        </attributes>
      </NRCellRelation>
      <NRCellRelation xmlns="{_NRCELLRELATION_NS}">
        <id>rel-0-to-2</id>
        <attributes>
          <nRFreqRelationRef>NRFreqRelation=intra-freq</nRFreqRelationRef>
          <adjacentNRCellRef>ManagedElement=ran1,GNBCUCPFunction=cucp1,NRCellCU=nrcellcu3</adjacentNRCellRef>
          <isENDCAllowed>false</isENDCAllowed>
          <isMLBAllowed>true</isMLBAllowed>
          <ocudu_nrcellrelation_mobility_extensions xmlns="urn:ocudu-gnbcucpfunction-mobility-extension:1.0">
            <report_config_refs>2</report_config_refs>
          </ocudu_nrcellrelation_mobility_extensions>
        </attributes>
      </NRCellRelation>
    """
)


def _ws_commands(read_ws_events, cmd):
    return [event for event in read_ws_events() if event.get("cmd") == cmd]


@mark.timeout(300)
def test_neighbour_relation_changes_are_applied_live(
    netconf_manager, load_config, o1_adapter_base_url, read_ws_events, wait_for
):
    logger.info("Removing and adding NRCellRelations must reach the gNB as mobility commands, without a restart.")
    session = requests.Session()

    def _ncells():
        # nrcellcu1 is NCI 0x1000.
        cells = load_config()["cu_cp"]["mobility"]["cells"]
        return next((len(c.get("ncells") or []) for c in cells if c["nr_cell_id"] == 0x1000), 0)

    def _neighbour_commands(cmd):
        return {event["neighbor_nci"] for event in _ws_commands(read_ws_events, cmd) if event.get("nci") == 0x1000}

    quits = len(_ws_commands(read_ws_events, "quit"))
    removals, additions = len(_ws_commands(read_ws_events, "mobility_neighbor_remove")), len(
        _ws_commands(read_ws_events, "mobility_neighbor_add")
    )
    removal = "".join(
        f'<NRCellRelation xmlns="{_NRCELLRELATION_NS}" xmlns:nc="{_NC_NS}" nc:operation="delete"><id>{rel}</id>'
        "</NRCellRelation>"
        for rel in ("rel-0-to-1", "rel-0-to-2")
    )
    _edit_running(netconf_manager, _NRCELLCU1.format(removal))
    try:
        wait_for(lambda: len(_ws_commands(read_ws_events, "mobility_neighbor_remove")) >= removals + 2, timeout=90)
        assert _neighbour_commands("mobility_neighbor_remove") >= {0x1001, 0x1002}
        wait_for(lambda: _ncells() == 0, timeout=90)
    finally:
        _edit_running(netconf_manager, _NRCELLCU1_RELATIONS)
    wait_for(lambda: len(_ws_commands(read_ws_events, "mobility_neighbor_add")) >= additions + 2, timeout=90)
    wait_for(lambda: _ncells() == 2, timeout=90)
    assert len(_ws_commands(read_ws_events, "quit")) == quits, "a neighbour change must not restart the gNB"
    assert session.get(f"{o1_adapter_base_url}/config-healthy", timeout=5).status_code == 200


_CUCP_XNAP = """
<ManagedElement xmlns="urn:3gpp:sa5:_3gpp-common-managed-element">
  <id>ran1</id>
  <GNBCUCPFunction xmlns="urn:3gpp:sa5:_3gpp-nr-nrm-gnbcucpfunction">
    <id>cucp1</id>
    <ocudu_gnbcucpfunction_extensions xmlns="urn:ocudu-gnbcucpfunction-extension:1.0">
      <xnap{}>
        <procedure_timeout>6000</procedure_timeout>
      </xnap>
    </ocudu_gnbcucpfunction_extensions>
  </GNBCUCPFunction>
</ManagedElement>
"""


@mark.timeout(300)
def test_added_non_runtime_node_triggers_restart_request(
    netconf_manager, load_config, o1_adapter_base_url, read_ws_events, wait_for
):
    logger.info("Adding a node that isn't runtime-updatable must restart the gNB, and the restart then completes.")
    session = requests.Session()

    def _restarted(quits, has_xnap):
        # quit goes out, the mock gNB exits and comes back, and its new session completes the restart
        wait_for(lambda: len(_ws_commands(read_ws_events, "quit")) > quits, timeout=90)
        wait_for(lambda: ("xnap" in (load_config().get("cu_cp") or {})) == has_xnap, timeout=90)
        wait_for(lambda: session.get(f"{o1_adapter_base_url}/config-healthy", timeout=5).status_code == 200, timeout=90)

    quits = len(_ws_commands(read_ws_events, "quit"))
    _edit_running(netconf_manager, _CUCP_XNAP.format(""))
    try:
        _restarted(quits, True)
    finally:
        quits = len(_ws_commands(read_ws_events, "quit"))
        _edit_running(netconf_manager, _CUCP_XNAP.format(f' xmlns:nc="{_NC_NS}" nc:operation="delete"'))
    _restarted(quits, False)


_NRCELLDU1_SIB2 = """
<ManagedElement xmlns="urn:3gpp:sa5:_3gpp-common-managed-element">
  <id>ran1</id>
  <GNBDUFunction xmlns="urn:3gpp:sa5:_3gpp-nr-nrm-gnbdufunction">
    <id>du1</id>
    <NRCellDU xmlns="urn:3gpp:sa5:_3gpp-nr-nrm-nrcelldu">
      <id>nrcelldu1</id>
      <attributes>
        <ocudu_nrcelldu_extensions xmlns="urn:ocudu-nrcelldu-extension:1.0">
          <ocudu_nrcelldu_sib_extensions>
            <sib2{}>
              <q_hyst>4</q_hyst>
              <q_rx_lev_min>-70</q_rx_lev_min>
            </sib2>
          </ocudu_nrcelldu_sib_extensions>
        </ocudu_nrcelldu_extensions>
      </attributes>
    </NRCellDU>
  </GNBDUFunction>
</ManagedElement>
"""


@mark.timeout(300)
def test_sib2_change_is_applied_live(netconf_manager, load_config, o1_adapter_base_url, read_ws_events, wait_for):
    logger.info("A SIB2 change must reach the gNB as sib_update, without a restart.")
    session = requests.Session()

    def _sib2():
        return ((load_config()["cells"][0].get("sib") or {}).get("sib2")) or {}

    quits = len(_ws_commands(read_ws_events, "quit"))
    updates = len(_ws_commands(read_ws_events, "sib_update"))
    _edit_running(netconf_manager, _NRCELLDU1_SIB2.format(""))
    try:
        wait_for(lambda: len(_ws_commands(read_ws_events, "sib_update")) > updates, timeout=90)
        cell = _ws_commands(read_ws_events, "sib_update")[-1]["cells"][0]
        assert cell["sib"]["type"] == "sib2"
        # sib_update takes q_rx_lev_min in the 2 dB steps of the broadcast field
        assert cell["sib"]["content"]["q_hyst_db"] == 4
        assert cell["sib"]["content"]["q_rx_lev_min"] == -35
        wait_for(lambda: _sib2().get("q_hyst") == 4, timeout=90)
    finally:
        updates = len(_ws_commands(read_ws_events, "sib_update"))
        _edit_running(netconf_manager, _NRCELLDU1_SIB2.format(f' xmlns:nc="{_NC_NS}" nc:operation="delete"'))
    wait_for(lambda: len(_ws_commands(read_ws_events, "sib_update")) > updates, timeout=90)
    wait_for(lambda: not _sib2(), timeout=90)
    assert len(_ws_commands(read_ws_events, "quit")) == quits, "a SIB2 change must not restart the gNB"
    assert session.get(f"{o1_adapter_base_url}/config-healthy", timeout=5).status_code == 200


@mark.timeout(240)
def test_rrm_policy_ratio_update_sends_ws_command(
    netconf_manager,
    load_config,
    o1_adapter_base_url,
    ws_event_log_path,
    read_ws_events,
    wait_for,
):
    logger.info("Changing RRM policy ratios should emit a WS command without requiring a restart.")

    if ws_event_log_path.exists():
        ws_event_log_path.unlink()

    session = requests.Session()
    config = load_config()
    slicing_cfg = config["cell_cfg"]["slicing"][0]
    initial_ratio = int(slicing_cfg["sched_cfg"]["min_prb_policy_ratio"])
    new_ratio = initial_ratio - 5 if initial_ratio > 10 else initial_ratio + 5

    try:
        _update_rrm_policy_min_ratio(netconf_manager, new_ratio)

        def _rrm_event_received():
            events = [
                evt
                for evt in read_ws_events()
                if evt.get("cmd") == "rrm_policy_ratio_set"
            ]
            for event in reversed(events):
                policies = event.get("policies")
                candidate = None
                if isinstance(policies, dict):
                    candidate = policies.get("min_prb_policy_ratio")
                elif isinstance(policies, list) and policies:
                    first = policies[0]
                    if isinstance(first, dict):
                        candidate = first.get("min_prb_policy_ratio")
                try:
                    if int(candidate) == new_ratio:
                        return event
                except (TypeError, ValueError):
                    continue
            return None

        # validates that adapter sent a runtime WS command
        wait_for(_rrm_event_received, timeout=90)

        # validates config-file propagation
        wait_for(
            lambda: int(
                load_config()["cell_cfg"]["slicing"][0]["sched_cfg"][
                    "min_prb_policy_ratio"
                ]
            )
            == new_ratio,
            timeout=90,
        )

        health_resp = session.get(f"{o1_adapter_base_url}/config-healthy", timeout=5)
        assert health_resp.status_code == 200
    finally:
        if new_ratio != initial_ratio:
            _update_rrm_policy_min_ratio(netconf_manager, initial_ratio)
            wait_for(
                lambda: int(
                    load_config()["cell_cfg"]["slicing"][0]["sched_cfg"][
                        "min_prb_policy_ratio"
                    ]
                )
                == initial_ratio,
                timeout=90,
            )
        wait_for(
            lambda: session.get(
                f"{o1_adapter_base_url}/config-healthy", timeout=5
            ).status_code
            == 200,
            timeout=60,
        )


def _report_config_value(cfg: dict, report_cfg_id: int, leaf: str):
    """Return the value of `leaf` on the report_configs entry with id `report_cfg_id`, or None."""
    for rc in cfg.get("cu_cp", {}).get("mobility", {}).get("report_configs", []) or []:
        if rc.get("report_cfg_id") == report_cfg_id:
            return rc.get(leaf)
    return None


def _report_config_set(event, report_cfg_id, key, value):
    """A mobility_report_config_set for one report config carrying the expected value."""
    return (
        event.get("cmd") == "mobility_report_config_set"
        and event.get("report_cfg_id") == report_cfg_id
        and event.get(key) == value
    )


@getattr(mark, "MVP-FUNC-SMO-17-1-a")
@mark.timeout(240)
def test_smo_closed_loop_changes_ho_threshold(run_smo_closed_loop):
    logger.info("SMO closed-loop sets meas_trigger_quantity_threshold_db to -20 on report_configs[report_cfg_id=3]. Mobility: adapter applies it with mobility_report_config_set, without restart.")
    run_smo_closed_loop(
        payload_file="set_ho_threshold.xml",
        runtime=True,
        check_applied=lambda c: _report_config_value(c, 3, "meas_trigger_quantity_threshold_db") == -20,
        ws_check=lambda e: _report_config_set(e, 3, "meas_trigger_quantity_threshold_db", -20),
        pm_filter=["DLLat_gNB-DU"],
    )


@getattr(mark, "MVP-FUNC-SMO-17-1-b")
@mark.timeout(240)
def test_smo_closed_loop_changes_pci(run_smo_closed_loop):
    logger.info("SMO closed-loop sets NRCellDU/nRPCI to 200. Non-runtime parameter — adapter requests a full restart.")
    run_smo_closed_loop(
        payload_file="set_nrpci.xml",
        runtime=False,
        check_applied=lambda c: int(c["cells"][0]["pci"]) == 200,
        pm_filter=["DlUeThroughput_Cell", "UlUeThroughput_Cell"],
    )


@getattr(mark, "MVP-FUNC-SMO-17-1-c")
@mark.timeout(240)
def test_smo_closed_loop_changes_ho_hysteresis(run_smo_closed_loop):
    logger.info("SMO closed-loop sets hysteresis_db to 5 on report_configs[report_cfg_id=2]. Mobility: adapter applies it with mobility_report_config_set, without restart.")
    run_smo_closed_loop(
        payload_file="set_hysteresis.xml",
        runtime=True,
        check_applied=lambda c: _report_config_value(c, 2, "hysteresis_db") == 5,
        ws_check=lambda e: _report_config_set(e, 2, "hysteresis_db", 5),
        pm_filter=["DLRelPSR_Uu", "ULRelPSR_Uu"],
    )


@getattr(mark, "MVP-FUNC-SMO-17-1-d")
@mark.timeout(240)
def test_smo_closed_loop_changes_time_to_trigger(run_smo_closed_loop):
    logger.info("SMO closed-loop sets time_to_trigger_ms to 256 on report_configs[report_cfg_id=2]. Mobility: adapter applies it with mobility_report_config_set, without restart.")
    run_smo_closed_loop(
        payload_file="set_time_to_trigger.xml",
        runtime=True,
        check_applied=lambda c: _report_config_value(c, 2, "time_to_trigger_ms") == 256,
        ws_check=lambda e: _report_config_set(e, 2, "time_to_trigger_ms", 256),
        pm_filter=["cells.cell_metrics.average_latency"],
    )


@getattr(mark, "MVP-FUNC-SMO-17-1-e")
@mark.timeout(240)
def test_smo_closed_loop_changes_ssb_tx_power(run_smo_closed_loop):
    logger.info("SMO closed-loop sets ssb_block_power_dbm to -10. Runtime-updatable leaf: adapter applies in place without restart.")
    run_smo_closed_loop(
        payload_file="set_ssb_block_power.xml",
        runtime=True,
        check_applied=lambda c: int(c["cells"][0]["ssb"]["ssb_block_power_dbm"]) == -10,
        pm_filter=["cells.ue_list.cqi", "cells.ue_list.dl_brate"],
    )


@getattr(mark, "MVP-FUNC-SMO-17-1-f")
@mark.timeout(240)
def test_smo_closed_loop_changes_preamble_format(run_smo_closed_loop):
    logger.info("SMO closed-loop sets prach_config_index to 100. Non-runtime parameter — adapter requests a full restart.")
    run_smo_closed_loop(
        payload_file="set_prach_config_index.xml",
        runtime=False,
        check_applied=lambda c: int(c["cells"][0]["prach"]["prach_config_index"]) == 100,
        pm_filter=["rlc_metrics.tx.num_sdus", "rlc_metrics.rx.num_pdus"],
    )


_MEAS_COLLEC_NS = {"m": "http://www.3gpp.org/ftp/specs/archive/32_series/32.435#measCollec"}


def _set_pm_reporting(manager, reporting_ctrl: str):
    """Set a reportingCtrl leaf on cucp1's defaulttrace job; the server drops the other case."""
    manager.edit_config(
        target="running",
        config=f"""
        <config xmlns="urn:ietf:params:xml:ns:netconf:base:1.0">
          <ManagedElement xmlns="urn:3gpp:sa5:_3gpp-common-managed-element">
            <id>ran1</id>
            <GNBCUCPFunction xmlns="urn:3gpp:sa5:_3gpp-nr-nrm-gnbcucpfunction">
              <id>cucp1</id>
              <PerfMetricJob>
                <id>defaulttrace</id>
                <attributes>{reporting_ctrl}</attributes>
              </PerfMetricJob>
            </GNBCUCPFunction>
          </ManagedElement>
        </config>
        """,
    )


@mark.timeout(300)
def test_pm_file_reporting_announces_and_serves_file(
    netconf_manager,
    configure_mock_smo,
    read_smo_events,
    set_pm_admin_state,
    set_pm_performance_metrics,
    wait_for,
):
    logger.info("A file-reporting PM job yields a 32.435 file, announced over VES and served over SFTP.")
    pm_target = ("GNBCUCPFunction", "cucp1")
    metrics = ["DLRelPSR_Uu", "rlc_metrics.tx.num_sdus"]
    try:
        set_pm_admin_state(netconf_manager, *pm_target, "LOCKED")
        set_pm_performance_metrics(netconf_manager, *pm_target, metrics)
        configure_mock_smo("", clear_log=True)
        _set_pm_reporting(netconf_manager, "<fileReportingPeriod>1</fileReportingPeriod>")
        set_pm_admin_state(netconf_manager, *pm_target, "UNLOCKED")

        def _file_ready():
            for evt in read_smo_events():
                ves = evt.get("event")  # a str on the mock's own entries
                if isinstance(ves, dict) and ves.get("stndDefinedFields", {}).get("data", {}).get(
                    "notificationType"
                ) == "notifyFileReady":
                    return ves
            return None

        # Files close on minute boundaries; an empty first file is skipped.
        event = wait_for(_file_ready, timeout=180)
        assert event["commonEventHeader"]["stndDefinedNamespace"] == "3GPP-PerformanceAssurance"
        info = event["stndDefinedFields"]["data"]["fileInfoList"][0]
        assert info["fileCompression"] == "gzip"
        assert info["fileDataType"] == "Performance"

        url = urlsplit(info["fileLocation"])
        assert url.scheme == "sftp"
        transport = paramiko.Transport((url.hostname, url.port or 22))
        try:
            transport.connect(username=url.username, password="pm")
            buffer = io.BytesIO()
            paramiko.SFTPClient.from_transport(transport).getfo(url.path, buffer)
        finally:
            transport.close()
        content = buffer.getvalue()
        assert len(content) == info["fileSize"]

        root = ET.fromstring(gzip.decompress(content))
        meas_infos = root.findall("m:measData/m:measInfo", _MEAS_COLLEC_NS)
        assert meas_infos, "measCollec file holds no measInfo"
        for meas_info in meas_infos:
            assert meas_info.find("m:job", _MEAS_COLLEC_NS).get("jobId") == "defaulttrace"
            assert meas_info.find("m:granPeriod", _MEAS_COLLEC_NS).get("duration") == "PT1S"
            names = {t.text for t in meas_info.findall("m:measType", _MEAS_COLLEC_NS)}
            assert names and names <= set(metrics), names
    finally:
        set_pm_admin_state(netconf_manager, *pm_target, "LOCKED")
        _set_pm_reporting(netconf_manager, "<streamTarget>http://ocudu-mock-smo:9560/json</streamTarget>")


_CES_NS = "urn:3gpp:sa5:_3gpp-nr-nrm-cesmanagementfunction"
_CES_PARENT = """
<ManagedElement xmlns="urn:3gpp:sa5:_3gpp-common-managed-element">
  <id>ran1</id>
  <GNBCUCPFunction xmlns="urn:3gpp:sa5:_3gpp-nr-nrm-gnbcucpfunction">
    <id>cucp1</id>
    <NRCellCU xmlns="urn:3gpp:sa5:_3gpp-nr-nrm-nrcellcu">
      <id>nrcellcu1</id>
      {}
    </NRCellCU>
  </GNBCUCPFunction>
</ManagedElement>
"""
# nrcellcu1: gNBId 1 (24 bits) and cellLocalId 0
_ES_CGI = {"plmn": "00101", "nci": (1 << 12) | 0}
_ES_CES_DN = "ManagedElement=ran1/GNBCUCPFunction=cucp1/NRCellCU=nrcellcu1/CESManagementFunction=1"
_ES_DU_DN = "ManagedElement=ran1/GNBDUFunction=du1/NRCellDU=nrcelldu1"


def _set_energy_saving_control(manager, control: str):
    ces = (
        f'<CESManagementFunction xmlns="{_CES_NS}"><id>1</id>'
        f"<attributes><energySavingControl>{control}</energySavingControl></attributes></CESManagementFunction>"
    )
    manager.edit_config(
        target="running",
        config=f'<config xmlns="urn:ietf:params:xml:ns:netconf:base:1.0">{_CES_PARENT.format(ces)}</config>',
    )


def _remove_energy_saving_function(manager):
    ces = (
        f'<CESManagementFunction xmlns="{_CES_NS}" xmlns:nc="urn:ietf:params:xml:ns:netconf:base:1.0" '
        'nc:operation="remove"><id>1</id></CESManagementFunction>'
    )
    manager.edit_config(
        target="running",
        config=f'<config xmlns="urn:ietf:params:xml:ns:netconf:base:1.0">{_CES_PARENT.format(ces)}</config>',
    )


def _energy_saving_state(manager):
    data = manager.get_config(
        source="running", filter=("subtree", _CES_PARENT.format(f'<CESManagementFunction xmlns="{_CES_NS}"/>'))
    ).data_xml
    node = ET.fromstring(data).find(f".//{{{_CES_NS}}}energySavingState")
    return None if node is None else node.text


def _attribute_value_changes(read_smo_events) -> list:
    """(MOI path, new attribute values) of every notifyMOIAttributeValueChanges the SMO received, in order."""
    changes = []
    for evt in read_smo_events():
        ves = evt.get("event")  # a str on the mock's own entries
        if not isinstance(ves, dict):
            continue
        data = ves.get("stndDefinedFields", {}).get("data", {})
        if data.get("notificationType") == "notifyMOIAttributeValueChanges":
            assert ves["commonEventHeader"]["stndDefinedNamespace"] == "3GPP-Provisioning"
            changes.append((data["href"].split("/", 3)[3], data["attributeListValueChanges"][0]))
    return changes


async def _restart_mock_gnb():
    """Make the mock gNB exit; docker restarts it with every cell up again, like a restarted gNB."""
    async with websockets.connect("ws://ocudu-mock-gnb:8001") as ws:
        await ws.send(json.dumps({"cmd": "quit"}))


@mark.timeout(300)
def test_energy_saving_switches_cell_off_and_on(
    netconf_manager,
    o1_adapter_base_url,
    configure_mock_smo,
    read_smo_events,
    ws_event_log_path,
    read_ws_events,
    wait_for,
):
    logger.info("energySavingControl switches the cell off/on at runtime and reports the result to the SMO.")
    ws_event_log_path.unlink(missing_ok=True)
    configure_mock_smo("", clear_log=True)

    def _commands(cmd):
        return [e for e in read_ws_events() if e.get("cmd") == cmd]

    try:
        # Switch-off: cell_lock, then energySavingState in the datastore and both attribute changes over VES.
        _set_energy_saving_control(netconf_manager, "toBeEnergySaving")
        wait_for(lambda: _energy_saving_state(netconf_manager) == "isEnergySaving", timeout=60)
        assert [e["cgi"] for e in _commands("cell_lock")] == [_ES_CGI]
        assert not _commands("quit"), "energy saving must not restart the gNB"
        wait_for(lambda: len(_attribute_value_changes(read_smo_events)) >= 2, timeout=30)
        assert _attribute_value_changes(read_smo_events)[:2] == [
            (_ES_CES_DN, {"energySavingState": "isEnergySaving"}),
            (_ES_DU_DN, {"cellState": "IDLE"}),
        ]

        # A restarted gNB brings the cell back up: the adapter switches it off again on reconnect.
        asyncio.run(_restart_mock_gnb())
        wait_for(lambda: len(_commands("cell_lock")) == 2, timeout=90)

        # Switch-on.
        _set_energy_saving_control(netconf_manager, "toBeNotEnergySaving")
        wait_for(lambda: _energy_saving_state(netconf_manager) == "isNotEnergySaving", timeout=60)
        assert [e["cgi"] for e in _commands("cell_unlock")] == [_ES_CGI]
        wait_for(lambda: (_ES_DU_DN, {"cellState": "ACTIVE"}) in _attribute_value_changes(read_smo_events), timeout=30)
        assert len(_commands("quit")) == 1, "only the test's own restart may quit the gNB"
        assert requests.get(f"{o1_adapter_base_url}/config-healthy", timeout=5).status_code == 200
    finally:
        _remove_energy_saving_function(netconf_manager)


_NRCELLCU_EXT_NS = "urn:ocudu-gnbcucpfunction-extension:1.0"
_NRCELLCU_NS = "urn:3gpp:sa5:_3gpp-nr-nrm-nrcellcu"
# The NRCellCU of every gNB config here and the sector_id of each; the NCI of a cell is 0x1000 + sector_id.
_ALL_CELLS = {"nrcellcu1": 0, "nrcellcu2": 1, "nrcellcu3": 2}
_NRCELLCUS = """
<ManagedElement xmlns="urn:3gpp:sa5:_3gpp-common-managed-element">
  <id>ran1</id>
  <GNBCUCPFunction xmlns="urn:3gpp:sa5:_3gpp-nr-nrm-gnbcucpfunction">
    <id>cucp1</id>
    {}
  </GNBCUCPFunction>
</ManagedElement>
"""


def _cell_state_xml(**leaves):
    """The attributes of an NRCellCU with admin_state and/or cell_barred (ocudu_nrcellcu_extensions)."""
    body = "".join(f"<{leaf}>{value}</{leaf}>" for leaf, value in leaves.items())
    return (
        f'<attributes><ocudu_nrcellcu_extensions xmlns="{_NRCELLCU_EXT_NS}">{body}</ocudu_nrcellcu_extensions>'
        "</attributes>"
    )


def _edit_cells(manager, cells, body: str):
    """One edit that puts body under each of the NRCellCU named."""
    _edit_running(
        manager,
        _NRCELLCUS.format(
            "".join(f'<NRCellCU xmlns="{_NRCELLCU_NS}"><id>{cell}</id>{body}</NRCellCU>' for cell in cells)
        ),
    )


def _set_cell_state(manager, cells=("nrcellcu1",), **leaves):
    """Set admin_state and/or cell_barred of nrcellcu1, or of every NRCellCU named, in one edit."""
    _edit_cells(manager, cells, _cell_state_xml(**leaves))


def _remove_cell_state(manager, cells=("nrcellcu1",)):
    _edit_cells(
        manager,
        cells,
        f'<attributes><ocudu_nrcellcu_extensions xmlns="{_NRCELLCU_EXT_NS}" xmlns:nc="{_NC_NS}" '
        'nc:operation="remove"/></attributes>',
    )


def _set_cell_state_and_energy_saving(manager, admin_state: str, control: str):
    """Set admin_state and energySavingControl of nrcellcu1 in one edit."""
    _edit_running(
        manager,
        _NRCELLCU1.format(
            f'<attributes><ocudu_nrcellcu_extensions xmlns="{_NRCELLCU_EXT_NS}"><admin_state>{admin_state}'
            "</admin_state></ocudu_nrcellcu_extensions></attributes>"
            f'<CESManagementFunction xmlns="{_CES_NS}"><id>1</id>'
            f"<attributes><energySavingControl>{control}</energySavingControl></attributes></CESManagementFunction>"
        ),
    )


def _command_fate(event):
    """What became of a command, as the mock gNB's event log marks it: refused by the CU-CP, undone by the
    DU's failure, or held."""
    return "refused" if event.get("refused") else "undone" if event.get("undone") else "held"


def _mock_cell_state(read_ws_events, sector_id=0):
    """(admin_state, cell_barred) of the cell of nrcellcu1, or of the cell with another sector_id, in the mock
    gNB, replayed from the commands that held since the event log was cleared. The mock stops when a client
    disconnects, so a test cannot ask it. The cell is up and unbarred when a test starts and after a restart
    of the mock (quit)."""
    cgi = dict(_ES_CGI, nci=_ES_CGI["nci"] + sector_id)
    locked = barred = False
    for event in read_ws_events():
        cmd = event.get("cmd")
        if _command_fate(event) != "held":
            continue
        if cmd == "quit":
            locked = barred = False
        elif event.get("cgi") == cgi and cmd in ("cell_lock", "cell_unlock"):
            locked = cmd == "cell_lock"
        elif event.get("cgi") == cgi and cmd in ("cell_bar", "cell_unbar"):
            barred = cmd == "cell_bar"
    return ("locked" if locked else "unlocked"), barred


def _list_cell(ws_event_log_path, name: str, listed: bool):
    """Put the cell of nrcellcu1 on one of the mock gNB's lists, or take it off: the mock reads each list from
    a file next to its event log."""
    path = ws_event_log_path.with_name(f"mock_gnb_cells_{name}.json")
    if listed:
        path.write_text(json.dumps([_ES_CGI["nci"]]), encoding="utf-8")
    else:
        path.unlink(missing_ok=True)


def _set_cell_away(ws_event_log_path, away: bool, declared: bool = False):
    """Tell the mock gNB that the DU of the cell of nrcellcu1 has not connected (or has). declared: the CU-CP
    was started with the cell (cu_cp.logical_cells), so it has the cell without its DU and refuses every
    command for it. That is a list of its own."""
    _list_cell(ws_event_log_path, "declared_away" if declared else "away", away)


def _set_du_failing(ws_event_log_path, failing: bool):
    """Tell the mock gNB that the DU of the cell of nrcellcu1 fails every update (or no longer does): the CU-CP
    takes a command for the cell and has the new state at once, and the old state is back two seconds later."""
    _list_cell(ws_event_log_path, "du_failing", failing)


def _declared_cell(load_config, sector_id=0):
    """The cu_cp.logical_cells entry of the cell of nrcellcu1, or of the cell with another sector_id, in the
    config file, None without one. The adapter writes the file once it has dealt with an edit, so the entry
    shows that an edit has been processed."""
    cells = (load_config().get("cu_cp") or {}).get("logical_cells") or []
    return next((cell for cell in cells if cell.get("sector_id") == sector_id), None)


def _no_declared_cell(load_config):
    return "logical_cells" not in (load_config().get("cu_cp") or {})


def _restore_cell_state(manager, ws_event_log_path, read_ws_events, load_config, wait_for, cells=("nrcellcu1",)):
    """Leave the cell unlocked and unbarred and nrcellcu1 without the extension, as the other tests find it
    (cells: every NRCellCU a test gave a state). Returns once the adapter has processed both edits, so that
    the next test starts with an idle adapter."""
    _set_cell_away(ws_event_log_path, False)
    _set_cell_away(ws_event_log_path, False, declared=True)
    _set_du_failing(ws_event_log_path, False)
    _set_cell_state(manager, cells, admin_state="unlocked", cell_barred="false")
    wait_for(
        lambda: all(
            _mock_cell_state(read_ws_events, sector_id) == ("unlocked", False)
            and _declared_cell(load_config, sector_id)
            == {"sector_id": sector_id, "admin_state": "unlocked", "cell_barred": False}
            for sector_id in (_ALL_CELLS[cell] for cell in cells)
        ),
        timeout=90,
    )
    _remove_cell_state(manager, cells)
    wait_for(lambda: _no_declared_cell(load_config), timeout=60)


def _cell_commands(read_ws_events, fate=None):
    """The lock and bar commands the mock gNB received for the cell of nrcellcu1, in order. fate: only the
    ones that were "refused", "undone" or "held" (_command_fate)."""
    return [
        event["cmd"]
        for event in read_ws_events()
        if event.get("cmd") in ("cell_lock", "cell_unlock", "cell_bar", "cell_unbar")
        and event.get("cgi") == _ES_CGI
        and fate in (None, _command_fate(event))
    ]


@mark.timeout(400)
def test_cell_lock_and_bar_at_runtime(
    netconf_manager, load_config, o1_adapter_base_url, ws_event_log_path, read_ws_events, wait_for
):
    logger.info("An NRCellCU's admin_state and cell_barred lock and bar the cell at runtime and reach the config file.")
    ws_event_log_path.unlink(missing_ok=True)

    def _quits():
        return len([e for e in read_ws_events() if e.get("cmd") == "quit"])

    try:
        # Bar before lock, each sent once, without a restart.
        _set_cell_state(netconf_manager, admin_state="locked", cell_barred="true")
        wait_for(lambda: _mock_cell_state(read_ws_events) == ("locked", True), timeout=60)
        assert _cell_commands(read_ws_events) == ["cell_bar", "cell_lock"]
        assert not _quits(), "a lock or a bar must not restart the gNB"

        # The config file carries the state, so a restarted CU-CP starts with it. The list names every cell:
        # a CU-CP that is given it activates only the cells in it.
        wait_for(lambda: (load_config().get("cu_cp") or {}).get("logical_cells"), timeout=30)
        config = load_config()
        logical = {cell["sector_id"]: cell for cell in config["cu_cp"]["logical_cells"]}
        assert logical[0] == {"sector_id": 0, "admin_state": "locked", "cell_barred": True}
        assert {cell.get("sector_id", 0) for cell in config.get("cells") or []} <= set(logical)
        assert all(
            (cell["admin_state"], cell["cell_barred"]) == ("unlocked", False)
            for sector_id, cell in logical.items()
            if sector_id != 0
        )

        # The mock reads no config file: after its restart the cell is up again, and the adapter applies both again.
        asyncio.run(_restart_mock_gnb())
        wait_for(lambda: _cell_commands(read_ws_events) == ["cell_bar", "cell_lock"] * 2, timeout=120)

        _set_cell_state(netconf_manager, admin_state="unlocked", cell_barred="false")
        wait_for(lambda: _mock_cell_state(read_ws_events) == ("unlocked", False), timeout=60)
        assert _cell_commands(read_ws_events)[4:] == ["cell_unbar", "cell_unlock"]
        assert _quits() == 1, "only the test's own restart may quit the gNB"
        assert requests.get(f"{o1_adapter_base_url}/config-healthy", timeout=5).status_code == 200

        # Without the extension on any NRCellCU the config file has no list again.
        _remove_cell_state(netconf_manager)
        wait_for(lambda: _no_declared_cell(load_config), timeout=60)
    finally:
        _restore_cell_state(netconf_manager, ws_event_log_path, read_ws_events, load_config, wait_for)


@mark.timeout(400)
def test_cell_lock_and_energy_saving_share_one_lock(
    netconf_manager, load_config, ws_event_log_path, read_ws_events, wait_for
):
    logger.info("A cell stays locked while its admin_state or energy saving asks for it.")
    ws_event_log_path.unlink(missing_ok=True)

    def _count(cmd):
        return _cell_commands(read_ws_events).count(cmd)

    def _admin_state(admin_state):
        """Set admin_state and wait until the adapter has processed it: it then writes it into the config file."""
        _set_cell_state(netconf_manager, admin_state=admin_state)
        wait_for(lambda: (_declared_cell(load_config) or {}).get("admin_state") == admin_state, timeout=60)

    try:
        # Energy saving first: the administrative lock finds the cell locked and sends nothing.
        _set_energy_saving_control(netconf_manager, "toBeEnergySaving")
        wait_for(lambda: _energy_saving_state(netconf_manager) == "isEnergySaving", timeout=60)
        _admin_state("locked")
        assert _count("cell_lock") == 1

        # The end of energy saving leaves the administratively locked cell locked.
        _set_energy_saving_control(netconf_manager, "toBeNotEnergySaving")
        wait_for(lambda: _energy_saving_state(netconf_manager) == "isNotEnergySaving", timeout=60)
        assert _count("cell_unlock") == 0 and _mock_cell_state(read_ws_events)[0] == "locked"

        # The administrative unlock is the last reason to go: the cell comes back.
        _admin_state("unlocked")
        wait_for(lambda: _mock_cell_state(read_ws_events)[0] == "unlocked", timeout=60)
        assert _count("cell_unlock") == 1

        # The other order: the administrative lock first, then energy saving, which sends nothing.
        _admin_state("locked")
        wait_for(lambda: _mock_cell_state(read_ws_events)[0] == "locked", timeout=60)
        _set_energy_saving_control(netconf_manager, "toBeEnergySaving")
        wait_for(lambda: _energy_saving_state(netconf_manager) == "isEnergySaving", timeout=60)
        assert _count("cell_lock") == 2

        # The administrative unlock leaves the cell that is saving energy locked.
        _admin_state("unlocked")
        assert _count("cell_unlock") == 1 and _mock_cell_state(read_ws_events)[0] == "locked"

        # The end of energy saving is the last reason to go.
        _set_energy_saving_control(netconf_manager, "toBeNotEnergySaving")
        wait_for(lambda: _mock_cell_state(read_ws_events)[0] == "unlocked", timeout=60)
        assert _count("cell_unlock") == 2
    finally:
        _remove_energy_saving_function(netconf_manager)
        _restore_cell_state(netconf_manager, ws_event_log_path, read_ws_events, load_config, wait_for)


@mark.timeout(300)
def test_cell_state_waits_for_the_du_of_the_cell(
    netconf_manager, load_config, ws_event_log_path, read_ws_events, wait_for
):
    logger.info("A lock for a cell whose DU has not connected is applied once the CU-CP has the cell.")
    ws_event_log_path.unlink(missing_ok=True)

    def _asked():
        """How often the adapter has asked the mock gNB for the state of the cell."""
        return len([e for e in read_ws_events() if e.get("cmd") == "cell_status" and e.get("cgi") == _ES_CGI])

    try:
        # The adapter asks for the cell's state, is told there is no such cell, and writes the config file.
        _set_cell_away(ws_event_log_path, True)
        _set_cell_state(netconf_manager, admin_state="locked", cell_barred="true")
        wait_for(
            lambda: _declared_cell(load_config) == {"sector_id": 0, "admin_state": "locked", "cell_barred": True},
            timeout=60,
        )
        asked = _asked()
        assert asked >= 1, "the adapter reads the cell's state before it sends anything"
        assert _cell_commands(read_ws_events) == [], "the CU-CP does not have the cell yet"
        assert not [e for e in read_ws_events() if e.get("cmd") == "quit"], "a waiting cell must not restart the gNB"

        # The adapter looks at such a cell again every 30 seconds.
        _set_cell_away(ws_event_log_path, False)
        wait_for(lambda: _mock_cell_state(read_ws_events) == ("locked", True), timeout=120)
        assert _cell_commands(read_ws_events) == ["cell_bar", "cell_lock"]
        assert _asked() > asked, "the lock follows a later read of the cell's state"
    finally:
        _restore_cell_state(netconf_manager, ws_event_log_path, read_ws_events, load_config, wait_for)


@mark.timeout(400)
def test_cell_state_the_cu_cp_refuses_is_sent_again(
    netconf_manager, load_config, ws_event_log_path, read_ws_events, wait_for
):
    logger.info("A lock or a bar the CU-CP refuses is sent again until the CU-CP takes it.")
    ws_event_log_path.unlink(missing_ok=True)

    def _refused():
        return _cell_commands(read_ws_events, fate="refused")

    def _taken():
        return _cell_commands(read_ws_events, fate="held")

    try:
        # A CU-CP that was started with the cell has it before its DU connects: it answers for the cell and
        # refuses every command for it. So the adapter reads the cell as unlocked and sends a lock, which is
        # refused, and the config file carries the state all the same.
        _set_cell_away(ws_event_log_path, True, declared=True)
        _set_cell_state(netconf_manager, admin_state="locked")
        wait_for(
            lambda: _refused() and (_declared_cell(load_config) or {}).get("admin_state") == "locked", timeout=60
        )
        assert _mock_cell_state(read_ws_events) == ("unlocked", False)
        assert not [e for e in read_ws_events() if e.get("cmd") == "quit"], "a refused command must not restart the gNB"

        # The DU connects. The adapter sends a refused command again every 30 seconds, and the CU-CP takes it.
        _set_cell_away(ws_event_log_path, False, declared=True)
        wait_for(lambda: _mock_cell_state(read_ws_events) == ("locked", False), timeout=120)
        assert _taken() == ["cell_lock"] and set(_refused()) == {"cell_lock"}

        # The same for a bar, on the cell that is locked now and needs no other command.
        _set_cell_away(ws_event_log_path, True, declared=True)
        _set_cell_state(netconf_manager, cell_barred="true")
        wait_for(lambda: "cell_bar" in _refused(), timeout=60)
        assert _mock_cell_state(read_ws_events) == ("locked", False)
        _set_cell_away(ws_event_log_path, False, declared=True)
        wait_for(lambda: _mock_cell_state(read_ws_events) == ("locked", True), timeout=120)
        assert _taken() == ["cell_lock", "cell_bar"] and set(_refused()) == {"cell_lock", "cell_bar"}
    finally:
        _restore_cell_state(netconf_manager, ws_event_log_path, read_ws_events, load_config, wait_for)


@mark.timeout(500)
def test_cell_state_the_du_fails_is_sent_again(
    netconf_manager, load_config, ws_event_log_path, read_ws_events, wait_for
):
    logger.info("A bar or an unlock the CU-CP takes and the DU then fails is sent again until it holds.")
    ws_event_log_path.unlink(missing_ok=True)

    def _undone():
        return _cell_commands(read_ws_events, fate="undone")

    try:
        # The CU-CP answers a command when it is scheduled and has the new state at once; it puts the old
        # state back when the DU fails the update. The reply says nothing of that, so the adapter reads a
        # cell again 30 seconds after a command: it finds the cell unbarred and sends the bar again.
        _set_du_failing(ws_event_log_path, True)
        _set_cell_state(netconf_manager, cell_barred="true")
        wait_for(lambda: _undone() and (_declared_cell(load_config) or {}).get("cell_barred") is True, timeout=60)
        assert _mock_cell_state(read_ws_events) == ("unlocked", False)
        _set_du_failing(ws_event_log_path, False)
        wait_for(lambda: _mock_cell_state(read_ws_events) == ("unlocked", True), timeout=120)

        # The same for an unlock, which the CU-CP shows as done until the DU's failure arrives.
        _set_cell_state(netconf_manager, admin_state="locked")
        wait_for(lambda: _mock_cell_state(read_ws_events) == ("locked", True), timeout=60)
        _set_du_failing(ws_event_log_path, True)
        _set_cell_state(netconf_manager, admin_state="unlocked")
        wait_for(lambda: "cell_unlock" in _undone(), timeout=60)
        assert _mock_cell_state(read_ws_events) == ("locked", True)
        _set_du_failing(ws_event_log_path, False)
        wait_for(lambda: _mock_cell_state(read_ws_events) == ("unlocked", True), timeout=120)
        assert _cell_commands(read_ws_events, fate="held") == ["cell_bar", "cell_lock", "cell_unlock"]
        assert set(_undone()) == {"cell_bar", "cell_unlock"}
        assert not _ws_commands(read_ws_events, "quit"), "a command the DU fails must not restart the gNB"
    finally:
        _restore_cell_state(netconf_manager, ws_event_log_path, read_ws_events, load_config, wait_for)


@mark.timeout(500)
def test_cell_states_of_every_cell_change_in_one_edit(
    netconf_manager, load_config, o1_adapter_base_url, ws_event_log_path, read_ws_events, wait_for
):
    logger.info("An edit that bars or locks every cell, or a cell along with a mobility change, restarts nothing.")
    ws_event_log_path.unlink(missing_ok=True)

    def _states():
        return [_mock_cell_state(read_ws_events, sector_id) for sector_id in _ALL_CELLS.values()]

    def _cells_sent(cmd):
        """The sector_id of the cells the mock gNB received cmd for."""
        return sorted(event["cgi"]["nci"] - _ES_CGI["nci"] for event in _ws_commands(read_ws_events, cmd))

    relations_removed = "".join(
        f'<NRCellRelation xmlns="{_NRCELLRELATION_NS}" xmlns:nc="{_NC_NS}" nc:operation="delete"><id>{rel}</id>'
        "</NRCellRelation>"
        for rel in ("rel-0-to-1", "rel-0-to-2")
    )
    try:
        # Every cell barred in one edit, on cells that carry no state yet, then every cell locked in one
        # edit: one command per cell each time.
        _set_cell_state(netconf_manager, _ALL_CELLS, cell_barred="true")
        wait_for(lambda: _states() == [("unlocked", True)] * 3, timeout=60)
        _set_cell_state(netconf_manager, _ALL_CELLS, admin_state="locked")
        wait_for(lambda: _states() == [("locked", True)] * 3, timeout=90)
        assert _cells_sent("cell_bar") == _cells_sent("cell_lock") == sorted(_ALL_CELLS.values())

        # A cell's state along with a mobility change in one edit: the cell is unbarred with cell_unbar and
        # loses its neighbours with mobility_neighbor_remove.
        _edit_running(netconf_manager, _NRCELLCU1.format(_cell_state_xml(cell_barred="false") + relations_removed))
        wait_for(
            lambda: _mock_cell_state(read_ws_events) == ("locked", False)
            and len(_ws_commands(read_ws_events, "mobility_neighbor_remove")) >= 2,
            timeout=90,
        )

        # The neighbours back. The adapter deals with the edits in turn, so a restart that one of the edits
        # above asked for has reached the gNB by the time this one shows.
        _edit_running(netconf_manager, _NRCELLCU1_RELATIONS)
        wait_for(lambda: len(_ws_commands(read_ws_events, "mobility_neighbor_add")) >= 2, timeout=90)
        assert not _ws_commands(read_ws_events, "quit"), "none of these edits may restart the gNB"
        assert requests.get(f"{o1_adapter_base_url}/config-healthy", timeout=5).status_code == 200
    finally:
        _edit_running(netconf_manager, _NRCELLCU1_RELATIONS)
        _restore_cell_state(netconf_manager, ws_event_log_path, read_ws_events, load_config, wait_for, _ALL_CELLS)


@mark.timeout(400)
def test_cell_without_its_extension_goes_back_to_the_defaults(
    netconf_manager, load_config, ws_event_log_path, read_ws_events, wait_for
):
    logger.info("A locked and barred cell whose NRCellCU loses the extension is unbarred and unlocked.")
    ws_event_log_path.unlink(missing_ok=True)

    def _lock_and_bar():
        _set_cell_state(netconf_manager, admin_state="locked", cell_barred="true")
        wait_for(
            lambda: _mock_cell_state(read_ws_events) == ("locked", True)
            and _declared_cell(load_config) == {"sector_id": 0, "admin_state": "locked", "cell_barred": True},
            timeout=60,
        )

    try:
        # The config file says nothing of the cell any more, which a CU-CP reads as unlocked and not barred:
        # the running one is brought there without a restart.
        _lock_and_bar()
        _remove_cell_state(netconf_manager)
        wait_for(lambda: _mock_cell_state(read_ws_events) == ("unlocked", False), timeout=60)
        assert _cell_commands(read_ws_events) == ["cell_bar", "cell_lock", "cell_unbar", "cell_unlock"]
        wait_for(lambda: _no_declared_cell(load_config), timeout=60)

        # A cell whose DU is away when the extension goes is brought there once the CU-CP has the cell.
        _lock_and_bar()
        _set_cell_away(ws_event_log_path, True)
        _remove_cell_state(netconf_manager)
        wait_for(lambda: _no_declared_cell(load_config), timeout=60)
        assert _cell_commands(read_ws_events)[4:] == ["cell_bar", "cell_lock"], "the CU-CP does not have the cell"
        _set_cell_away(ws_event_log_path, False)
        wait_for(lambda: _mock_cell_state(read_ws_events) == ("unlocked", False), timeout=120)
        assert _cell_commands(read_ws_events)[6:] == ["cell_unbar", "cell_unlock"]
        assert not [e for e in read_ws_events() if e.get("cmd") == "quit"], "no restart for a removed extension"
    finally:
        _restore_cell_state(netconf_manager, ws_event_log_path, read_ws_events, load_config, wait_for)


@mark.timeout(400)
def test_cell_lock_and_energy_saving_change_in_one_edit(
    netconf_manager, load_config, configure_mock_smo, read_smo_events, ws_event_log_path, read_ws_events, wait_for
):
    logger.info("An edit that changes admin_state and energySavingControl of a cell sends one lock or unlock at most.")
    ws_event_log_path.unlink(missing_ok=True)
    configure_mock_smo("", clear_log=True)

    def _count(cmd):
        return _cell_commands(read_ws_events).count(cmd)

    def _cell_states_told():
        """The cellState values of the cell's NRCellDU that the SMO was told, in order."""
        return [new["cellState"] for dn, new in _attribute_value_changes(read_smo_events) if dn == _ES_DU_DN]

    def _edit(admin_state, control, energy_saving_state):
        """Set both in one edit and wait until the adapter has dealt with it. The energy-saving state shows
        well within the 30 seconds a switch waits for its cell: a switch that waits for a lock nobody sends,
        or whose lock is refused, is only reported after its retry."""
        _set_cell_state_and_energy_saving(netconf_manager, admin_state, control)
        wait_for(lambda: _energy_saving_state(netconf_manager) == energy_saving_state, timeout=20)
        wait_for(lambda: (_declared_cell(load_config) or {}).get("admin_state") == admin_state, timeout=60)

    try:
        # Locked and switched off: one lock serves both.
        _edit("locked", "toBeEnergySaving", "isEnergySaving")
        assert (_count("cell_lock"), _count("cell_unlock")) == (1, 0)
        assert _mock_cell_state(read_ws_events)[0] == "locked"

        # Unlocked and switched on: one unlock.
        _edit("unlocked", "toBeNotEnergySaving", "isNotEnergySaving")
        wait_for(lambda: _mock_cell_state(read_ws_events)[0] == "unlocked", timeout=60)
        assert (_count("cell_lock"), _count("cell_unlock")) == (1, 1)

        # Unlocked and switched off, on a cell that is administratively locked: it is off already and stays
        # so. The CU-CP refuses a lock for a locked cell, so none is sent.
        _set_cell_state(netconf_manager, admin_state="locked")
        wait_for(lambda: (_declared_cell(load_config) or {}).get("admin_state") == "locked", timeout=60)
        wait_for(lambda: _mock_cell_state(read_ws_events)[0] == "locked", timeout=60)
        _edit("unlocked", "toBeEnergySaving", "isEnergySaving")
        assert (_count("cell_lock"), _count("cell_unlock")) == (2, 1)
        assert _mock_cell_state(read_ws_events)[0] == "locked"
        # The SMO is told that the cell is off although the switch sent it no lock: only a cell that is
        # administratively locked at its switch is left out of the report.
        wait_for(lambda: _cell_states_told()[-1:] == ["IDLE"], timeout=30)

        # Locked and switched on: the cell keeps its lock for the other reason.
        _edit("locked", "toBeNotEnergySaving", "isNotEnergySaving")
        assert (_count("cell_lock"), _count("cell_unlock")) == (2, 1)
        assert _mock_cell_state(read_ws_events)[0] == "locked"

        # The administrative unlock is the last reason to go.
        _set_cell_state(netconf_manager, admin_state="unlocked")
        wait_for(lambda: _mock_cell_state(read_ws_events)[0] == "unlocked", timeout=60)
        assert (_count("cell_lock"), _count("cell_unlock")) == (2, 2)
        assert not [e for e in read_ws_events() if e.get("cmd") == "quit"], "none of these edits may restart the gNB"
    finally:
        _remove_energy_saving_function(netconf_manager)
        _restore_cell_state(netconf_manager, ws_event_log_path, read_ws_events, load_config, wait_for)


@mark.timeout(60)
@mark.parametrize(("leaf", "value"), [("admin_state", "shutting_down"), ("cell_barred", "yes")])
def test_cell_state_edit_rejected(netconf_manager, leaf, value):
    logger.info("The NRCellCU extension takes only the states a logical cell can be configured with.")
    with raises(RPCError):
        _set_cell_state(netconf_manager, **{leaf: value})


@mark.timeout(60)
@mark.parametrize(
    ("function", "body", "reason"),
    [
        ("cucp", "<addrs>127.0.0.1</addrs><addrs>127.0.0.2</addrs>", "multi-homing"),
        ("cucp", "<bind_addrs>127.0.0.1</bind_addrs><bind_addrs>127.0.0.2</bind_addrs>", "multi-homing"),
        ("du", "<addrs>127.0.0.2</addrs>", "When condition"),
        ("cuup", "<port>30000</port>", "When condition"),
    ],
)
def test_e2_edit_rejected(edit_e2, function, body, reason):
    logger.info("The e2 YANG rejects multi-homing and RIC connection leaves outside the CU-CP.")
    with raises(RPCError) as exc_info:
        edit_e2(function, body)
    assert reason in str(exc_info.value)

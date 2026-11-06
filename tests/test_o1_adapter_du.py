# SPDX-FileCopyrightText: Copyright (C) 2021-2026 Software Radio Systems Limited
# SPDX-FileCopyrightText: Copyright (C) 2026 OCUDU contributors
# SPDX-License-Identifier: BSD-3-Clause-Open-MPI

import logging
import os
from pathlib import Path
from pytest import mark, raises

import requests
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


@getattr(mark, "MVP-ARCH-INTF-5")
@mark.timeout(180)
def test_initial_configuration_written(config_path: Path, load_config, assert_qos_srbs_rendered, running_main_pool):
    logger.info("Ensure the adapter writes the initial configuration file.")
    config = load_config()
    assert "cells" in config, "cells section not found in config"
    assert config["cells"], "no cells defined in config"
    first_cell = config["cells"][0]
    assert "ssb" in first_cell, "ssb section missing in first cell"
    assert "ssb_block_power_dbm" in first_cell["ssb"], "ssb block power missing"
    assert "warn_on_drop" in config.get("du", {}), "warn_on_drop missing under du"
    assert {"enable_du_e2", "addrs", "port"} <= set(config["e2"]), "e2 section incomplete"
    if os.getenv("CURRENT_CONFIG_NAME") == "du_config_1":
        # The fixture sets non-default values, so a dropped or rewritten leaf fails here.
        assert config["e2"] == {
            "enable_du_e2": True,
            "addrs": ["10.10.0.1"],
            "port": 36500,
            "bind_addrs": ["127.0.0.1"],
            "e2sm_kpm_enabled": True,
        }
    assert_qos_srbs_rendered(config)
    assert "nof_segments" in config.get("buffer_pool", {}), "nof_segments missing under buffer_pool"
    main_pool = config.get("expert_execution", {}).get("threads", {}).get("main_pool")
    assert main_pool, "main_pool missing under expert_execution.threads"
    assert {key: str(value) for key, value in main_pool.items()} == running_main_pool, (
        "main_pool differs from the running config"
    )


@getattr(mark, "MVP-ARCH-INTF-5")
@mark.timeout(240)
def test_rendered_configuration_accepts_dryrun(dryrun_result):
    logger.info("Ensure the rendered config can be loaded by the component in dry-run mode.")
    assert (
        dryrun_result["status_code"] == 0
    ), f"dry-run failed:\n{dryrun_result['logs']}"


@getattr(mark, "MVP-ARCH-INTF-5")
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


@getattr(mark, "MVP-ARCH-INTF-5")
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


@getattr(mark, "MVP-SEC-O-DU-07")
@getattr(mark, "MVP-SEC-O-DU-08")
@getattr(mark, "MVP-SEC-O-DU-09")
@mark.timeout(60)
def test_netconf_over_tls_rfc_7589(tls_netconf_manager):
    logger.info("Connect to the O1 NETCONF endpoint over mutual TLS and verify the running config is fetchable.")
    reply = tls_netconf_manager.get_config(source="running")
    xml = reply.data_xml
    assert xml and "<" in xml


@getattr(mark, "MVP-SEC-O-DU-03a")
@getattr(mark, "MVP-SEC-O-DU-04")
@mark.timeout(60)
def test_mplane_mtls(mock_ru_tls_manager):
    logger.info("Mutual TLS to the RU's M-Plane endpoint; running config is fetchable.")
    reply = mock_ru_tls_manager.get_config(source="running")
    assert reply.data_xml and "<" in reply.data_xml


@getattr(mark, "MVP-SEC-O-DU-03b")
@mark.timeout(60)
def test_mplane_ssh(mock_ru_ssh_manager):
    logger.info("NETCONF over SSH v2 to the RU's M-Plane endpoint; running config is fetchable.")
    reply = mock_ru_ssh_manager.get_config(source="running")
    assert reply.data_xml and "<" in reply.data_xml


@getattr(mark, "MVP-SEC-O-DU-05")
@mark.timeout(60)
def test_mplane_nacm_read_allowed(mock_ru_tls_manager):
    logger.info("NACM permits read for the M-Plane client; get-config succeeds.")
    reply = mock_ru_tls_manager.get_config(source="running")
    assert reply.data_xml and "<" in reply.data_xml


@getattr(mark, "MVP-SEC-O-DU-05")
@mark.timeout(60)
def test_mplane_nacm_write_denied(mock_ru_tls_manager):
    logger.info("NACM denies write for the M-Plane client; edit-config returns access-denied.")
    # clock-classes value must not already be in the loaded RU config — sysrepo
    # skips the NACM check when the merge produces no diff.
    with raises(RPCError) as exc_info:
        mock_ru_tls_manager.edit_config(
            target="running",
            config="""
            <config xmlns="urn:ietf:params:xml:ns:netconf:base:1.0">
              <sync xmlns="urn:o-ran:sync:1.0">
                <ptp-config>
                  <accepted-clock-classes>
                    <clock-classes>165</clock-classes>
                  </accepted-clock-classes>
                </ptp-config>
              </sync>
            </config>
            """,
        )
    assert exc_info.value.tag == "access-denied"


_NACM_TEST_RULE_LIST = "o1-tests-deny-nrcelldu"


@mark.timeout(60)
def test_default_tls_client_subject_to_nacm(tls_netconf_manager, load_config):
    logger.info("NACM governs the default TLS client; a deny rule for its group refuses the write.")
    # The deny is scoped to one module: a deny-all would also block removing it again,
    # and the SSH user shares the o1-admin group, so nothing could recover the server.
    tls_netconf_manager.edit_config(
        target="running",
        config=f"""
        <config xmlns="urn:ietf:params:xml:ns:netconf:base:1.0">
          <nacm xmlns="urn:ietf:params:xml:ns:yang:ietf-netconf-acm"
                xmlns:yang="urn:ietf:params:xml:ns:yang:1">
            <rule-list yang:insert="first">
              <name>{_NACM_TEST_RULE_LIST}</name>
              <group>o1-admin</group>
              <rule>
                <name>deny-nrcelldu-write</name>
                <module-name>_3gpp-nr-nrm-nrcelldu</module-name>
                <access-operations>create update delete</access-operations>
                <action>deny</action>
              </rule>
            </rule-list>
          </nacm>
        </config>
        """,
    )
    initial_pci = int(load_config()["cells"][0]["pci"])
    refused = False
    try:
        # A new PCI value, since sysrepo skips the NACM check when the merge produces no diff.
        with raises(RPCError) as exc_info:
            _update_cell_pci(tls_netconf_manager, (initial_pci + 1) % 504)
        refused = True
        # The recovery user (CN=root) bypasses NACM, so the edit above would succeed.
        assert exc_info.value.tag == "access-denied"
    finally:
        tls_netconf_manager.edit_config(
            target="running",
            config=f"""
            <config xmlns="urn:ietf:params:xml:ns:netconf:base:1.0"
                    xmlns:nc="urn:ietf:params:xml:ns:netconf:base:1.0">
              <nacm xmlns="urn:ietf:params:xml:ns:yang:ietf-netconf-acm">
                <rule-list nc:operation="remove">
                  <name>{_NACM_TEST_RULE_LIST}</name>
                </rule-list>
              </nacm>
            </config>
            """,
        )
        if not refused:
            _update_cell_pci(tls_netconf_manager, initial_pci)


@getattr(mark, "MVP-ARCH-INTF-5")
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

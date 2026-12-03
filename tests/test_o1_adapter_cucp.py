# SPDX-FileCopyrightText: Copyright (C) 2021-2026 Software Radio Systems Limited
# SPDX-FileCopyrightText: Copyright (C) 2026 OCUDU contributors
# SPDX-License-Identifier: BSD-3-Clause-Open-MPI

import logging
from pathlib import Path
from pytest import mark

import requests

logger = logging.getLogger(__name__)

@getattr(mark, "MVP-ARCH-INTF-8")
@mark.timeout(180)
def test_initial_configuration_written(config_path: Path, load_config):
    logger.info("Ensure the adapter writes the initial CU-CP configuration file.")
    config = load_config()
    assert "cu_cp" in config, "cu_cp section not found in config"
    assert "amf" in config["cu_cp"], "amf section missing under cu_cp"
    assert "e1ap" in config["cu_cp"], "e1ap section missing under cu_cp"
    assert "f1ap" in config["cu_cp"], "f1ap section missing under cu_cp"
    assert {"enable_cu_cp_e2", "addrs", "port"} <= set(config["e2"]), "e2 section incomplete"

@getattr(mark, "MVP-ARCH-INTF-8")
@mark.timeout(240)
def test_rendered_configuration_accepts_dryrun(dryrun_result):
    logger.info("Ensure the rendered config can be loaded by the component in dry-run mode.")
    assert dryrun_result["status_code"] == 0, (
        f"dry-run failed:\n{dryrun_result['logs']}"
    )

@getattr(mark, "MVP-ARCH-INTF-8")
@getattr(mark, "MVP-SEC-O-CU-03")
@getattr(mark, "MVP-SEC-O-CU-05")
@getattr(mark, "MVP-SEC-O-CU-06")
@mark.timeout(60)
def test_netconf_over_tls_rfc_7589(tls_netconf_manager):
    logger.info("Connect to the O1 NETCONF endpoint over mutual TLS and verify the running config is fetchable.")
    reply = tls_netconf_manager.get_config(source="running")
    xml = reply.data_xml
    assert xml and "<" in xml


@mark.timeout(240)
def test_e2_multihoming_rendered(edit_e2, load_config, o1_adapter_base_url, wait_for):
    logger.info("A standalone CU-CP accepts several E2 addrs/bind_addrs and renders them as lists.")
    session = requests.Session()
    try:
        # Both lists repeat 127.0.0.1: a config may leave them at their default, and merging a
        # single entry would replace that default instead of adding to it.
        edit_e2(
            "cucp",
            "<addrs>127.0.0.1</addrs><addrs>127.0.0.2</addrs>"
            "<bind_addrs>127.0.0.1</bind_addrs><bind_addrs>127.0.0.2</bind_addrs>",
        )
        wait_for(
            lambda: load_config()["e2"]["addrs"] == ["127.0.0.1", "127.0.0.2"]
            and load_config()["e2"]["bind_addrs"] == ["127.0.0.1", "127.0.0.2"],
            timeout=90,
        )
    finally:
        edit_e2(
            "cucp",
            '<addrs nc:operation="remove">127.0.0.2</addrs>'
            '<bind_addrs nc:operation="remove">127.0.0.2</bind_addrs>',
        )
        wait_for(lambda: load_config()["e2"]["addrs"] == ["127.0.0.1"], timeout=90)
        session.post(f"{o1_adapter_base_url}/restarted", timeout=5)
        wait_for(
            lambda: session.get(f"{o1_adapter_base_url}/config-healthy", timeout=5).status_code == 200,
            timeout=60,
        )

# SPDX-FileCopyrightText: Copyright (C) 2021-2026 Software Radio Systems Limited
# SPDX-FileCopyrightText: Copyright (C) 2026 OCUDU contributors
# SPDX-License-Identifier: BSD-3-Clause-Open-MPI

import logging
import os
from pathlib import Path
from pytest import mark

import requests

logger = logging.getLogger(__name__)

@getattr(mark, "MVP-ARCH-INTF-8")
@mark.timeout(180)
def test_initial_configuration_written(config_path: Path, load_config, assert_qos_srbs_rendered, running_main_pool):
    logger.info("Ensure the adapter writes the initial CU-CP configuration file.")
    config = load_config()
    assert "cu_cp" in config, "cu_cp section not found in config"
    assert "amf" in config["cu_cp"], "amf section missing under cu_cp"
    assert "e1ap" in config["cu_cp"], "e1ap section missing under cu_cp"
    assert "f1ap" in config["cu_cp"], "f1ap section missing under cu_cp"
    assert {"enable_cu_cp_e2", "addrs", "port"} <= set(config["e2"]), "e2 section incomplete"
    if os.getenv("CURRENT_CONFIG_NAME") == "cucp_config_1":
        # The fixture sets non-default values, so a dropped or rewritten leaf fails here.
        assert config["e2"] == {
            "enable_cu_cp_e2": True,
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
    before = load_config()["e2"]
    # A list left at its YANG default is not rendered. Send the default too, because merging a
    # single entry would replace the default instead of adding to it.
    addrs = before.get("addrs", ["127.0.0.1"]) + ["127.0.0.2"]
    bind_addrs = before.get("bind_addrs", ["127.0.0.1"]) + ["127.0.0.2"]
    try:
        edit_e2(
            "cucp",
            "".join(f"<addrs>{a}</addrs>" for a in addrs)
            + "".join(f"<bind_addrs>{a}</bind_addrs>" for a in bind_addrs),
        )
        wait_for(
            lambda: load_config()["e2"]["addrs"] == addrs and load_config()["e2"]["bind_addrs"] == bind_addrs,
            timeout=90,
        )
    finally:
        # Remove only what the edit added, so a list that was at its default goes back to it.
        edit_e2(
            "cucp",
            "".join(f'<addrs nc:operation="remove">{a}</addrs>' for a in addrs if a not in before.get("addrs", []))
            + "".join(
                f'<bind_addrs nc:operation="remove">{a}</bind_addrs>'
                for a in bind_addrs
                if a not in before.get("bind_addrs", [])
            ),
        )
        wait_for(
            lambda: load_config()["e2"].get("addrs") == before.get("addrs")
            and load_config()["e2"].get("bind_addrs") == before.get("bind_addrs"),
            timeout=90,
        )
        session.post(f"{o1_adapter_base_url}/restarted", timeout=5)
        wait_for(
            lambda: session.get(f"{o1_adapter_base_url}/config-healthy", timeout=5).status_code == 200,
            timeout=60,
        )

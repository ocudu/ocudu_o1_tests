# SPDX-FileCopyrightText: Copyright (C) 2021-2026 Software Radio Systems Limited
# SPDX-FileCopyrightText: Copyright (C) 2026 OCUDU contributors
# SPDX-License-Identifier: BSD-3-Clause-Open-MPI

import logging
import os
from pathlib import Path
from pytest import mark, raises

from ncclient.operations import RPCError

logger = logging.getLogger(__name__)


@mark.timeout(180)
def test_initial_configuration_written(
    config_path: Path, load_config, assert_qos_srbs_rendered, assert_cu_up_ngu_rendered, running_main_pool
):
    logger.info("Ensure the adapter writes the initial CU configuration file.")
    config = load_config()
    assert "cu_cp" in config, "cu_cp section not found in config"
    assert "cu_up" in config, "cu_up section not found in config"
    assert "amf" in config["cu_cp"], "amf section missing under cu_cp"
    assert "f1ap" in config["cu_cp"], "f1ap section missing under cu_cp"
    assert {"enable_cu_cp_e2", "enable_cu_up_e2", "addrs", "port"} <= set(config["e2"]), "e2 section incomplete"
    if os.getenv("CURRENT_CONFIG_NAME") == "cu_config_1":
        # The fixture sets non-default values, so a dropped or rewritten leaf fails here.
        assert config["e2"] == {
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


@getattr(mark, "MVP-SEC-O-CU-05")
@getattr(mark, "MVP-SEC-O-CU-06")
@getattr(mark, "MVP-SEC-O-CU-07")
@getattr(mark, "MVP-SEC-O-CU-08")
@mark.timeout(60)
def test_netconf_over_tls_rfc_7589(tls_netconf_manager):
    logger.info(
        "Connect to the O1 NETCONF endpoint over mutual TLS and verify the running config is fetchable. "
        "The combined CU runs CU-CP and CU-UP in the same component, so this single "
        "mTLS test covers the O1 security requirements for both halves."
    )
    reply = tls_netconf_manager.get_config(source="running")
    xml = reply.data_xml
    assert xml and "<" in xml


@mark.timeout(60)
@mark.parametrize(
    ("function", "body", "reason"),
    [
        ("cucp", "<bind_addrs>127.0.0.1</bind_addrs><bind_addrs>127.0.0.2</bind_addrs>", "multi-homing"),
        ("cuup", "<addrs>127.0.0.2</addrs>", "When condition"),
    ],
)
def test_e2_edit_rejected(edit_e2, function, body, reason):
    logger.info("The e2 YANG rejects multi-homing and RIC connection leaves outside the CU-CP.")
    with raises(RPCError) as exc_info:
        edit_e2(function, body)
    assert reason in str(exc_info.value)

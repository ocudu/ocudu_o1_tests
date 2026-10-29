# SPDX-FileCopyrightText: Copyright (C) 2021-2026 Software Radio Systems Limited
# SPDX-FileCopyrightText: Copyright (C) 2026 OCUDU contributors
# SPDX-License-Identifier: BSD-3-Clause-Open-MPI

import logging
import os
from pathlib import Path
from pytest import mark

logger = logging.getLogger(__name__)


@mark.timeout(180)
def test_initial_configuration_written(config_path: Path, load_config, assert_qos_srbs_rendered, running_main_pool):
    logger.info("Ensure the adapter writes the initial CU-UP configuration file.")
    config = load_config()
    assert "cu_up" in config, "cu_up section not found in config"
    assert "e1ap" in config["cu_up"], "e1ap section missing under cu_up"
    assert "ngu" in config["cu_up"], "ngu section missing under cu_up"
    assert "f1u" in config["cu_up"], "f1u section missing under cu_up"
    assert {"enable_cu_up_e2", "addrs", "port"} <= set(config["e2"]), "e2 section incomplete"
    if os.getenv("CURRENT_CONFIG_NAME") == "cuup_config_1":
        # The fixture sets non-default values, so a dropped or rewritten leaf fails here.
        assert config["e2"] == {
            "enable_cu_up_e2": True,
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
    assert "warn_on_drop" in config["cu_up"], "warn_on_drop missing under cu_up"
    assert "no_core" in config["cu_up"]["ngu"], "no_core missing under cu_up.ngu"
    assert "gtpu" in config["cu_up"]["ngu"], "gtpu section missing under cu_up.ngu"


@mark.timeout(240)
def test_rendered_configuration_accepts_dryrun(dryrun_result):
    logger.info("Ensure the rendered config can be loaded by the component in dry-run mode.")
    assert (
        dryrun_result["status_code"] == 0
    ), f"dry-run failed:\n{dryrun_result['logs']}"


@getattr(mark, "MVP-SEC-O-CU-04")
@getattr(mark, "MVP-SEC-O-CU-07")
@getattr(mark, "MVP-SEC-O-CU-08")
@mark.timeout(60)
def test_netconf_over_tls_rfc_7589(tls_netconf_manager):
    logger.info("Connect to the O1 NETCONF endpoint over mutual TLS and verify the running config is fetchable.")
    reply = tls_netconf_manager.get_config(source="running")
    xml = reply.data_xml
    assert xml and "<" in xml

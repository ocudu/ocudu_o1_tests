# SPDX-FileCopyrightText: Copyright (C) 2021-2026 Software Radio Systems Limited
# SPDX-FileCopyrightText: Copyright (C) 2026 OCUDU contributors
# SPDX-License-Identifier: BSD-3-Clause-Open-MPI

"""A gNB/CU/DU YAML config seeds the netconf server: yaml_to_netconf turns it into an initial NETCONF config
that renders back to the same config and that the server loads.

Each input under configs/seed/<profile>_<name>.yaml is converted over the netconf image's bundled config of its
profile. The round trip must change, drop or add nothing (seed_check), and the keys the model has no place for
must be exactly the expected residual. The load test starts the netconf image of this run with the seed as its
--custom-config and waits for the server to start: the server refuses a seed its YANG does not accept.
"""

import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest
import yaml
from pytest import mark

SEEDS = Path(__file__).resolve().parent.parent / "configs" / "seed"
SCAFFOLDS = Path(os.getenv("NETCONF_CONFIGS_SRC", "/opt/netconf/configs"))
NETCONF_IMAGE = os.getenv("NETCONF_IMAGE", "")

# input -> the keys the model has no place for (the residual), as YAML key paths
CASES = {
    "gnb_qos_srbs.yaml": set(),
    "gnb_sib_mobility.yaml": set(),
    "gnb_no_amf.yaml": set(),
    "gnb_logical_cells.yaml": set(),
    "cucp_logical_cells.yaml": set(),
    "cu_list_addresses.yaml": {
        "cu_cp.xnap.gateways[0].bind_addrs",
        "cu_cp.xnap.gateways[0].connections[0].peer_addrs",
    },
    "cu_qos.yaml": set(),
    "cucp_qos.yaml": set(),
    "cuup_split.yaml": set(),
    "du_ofh.yaml": {"f1ap.retry_connection"},
}


def _profile(name: str) -> str:
    return name.split("_", 1)[0]


def _seed(name: str):
    """(seed XML, seed_check report) of one input."""
    import seed_check  # pylint: disable=import-outside-toplevel
    import yaml_to_netconf  # pylint: disable=import-outside-toplevel

    yaml_text = (SEEDS / name).read_text(encoding="utf-8")
    scaffold = (SCAFFOLDS / f"config_{_profile(name)}.xml").read_text(encoding="utf-8")
    xml = yaml_to_netconf.build_netconf(yaml.safe_load(yaml_text), scaffold)
    assert yaml_to_netconf.scaffold_profile(scaffold) == _profile(name)
    return xml, yaml_to_netconf.check_seed(yaml_text, xml, _profile(name)), seed_check


@mark.timeout(60)
@mark.parametrize("name", sorted(CASES))
def test_seed_renders_back_to_its_yaml(o1_adapter_src, name):
    """The seed renders back to its YAML: nothing changed, dropped or added, and the residual is the expected one."""
    _ = o1_adapter_src
    _, report, seed_check = _seed(name)
    assert report.errors == []
    assert {seed_check.show(path) for path in report.residual_keys} == CASES[name]


@mark.timeout(60)
def test_seed_inputs_are_all_covered():
    """Every input under configs/seed has its expected residual listed here."""
    assert {path.name for path in SEEDS.glob("*.yaml")} == set(CASES)


@mark.timeout(240)
@mark.parametrize("name", sorted(CASES))
def test_seed_loads_into_netconf(o1_adapter_src, name):
    """The netconf server of this run starts with the seed as its initial config."""
    _ = o1_adapter_src
    if not NETCONF_IMAGE or not shutil.which("docker"):
        pytest.skip("needs NETCONF_IMAGE and the docker CLI")
    xml, _, _ = _seed(name)
    container = f"seed-load-{uuid.uuid4().hex[:8]}"
    # The seed goes in on stdin: the daemon may not see this container's file system.
    command = [
        "docker", "run", "-i", "--rm", "--name", container, "--entrypoint", "sh", NETCONF_IMAGE, "-c",
        f"cat > /tmp/seed.xml && exec /usr/local/bin/entrypoint.sh --config {_profile(name)} "
        "--custom-config /tmp/seed.xml",
    ]  # fmt: skip
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    ) as proc:
        proc.stdin.write(xml)
        proc.stdin.close()
        output = []
        try:
            for line in proc.stdout:
                output.append(line)
                if "Starting netconf server" in line:
                    break
        finally:
            subprocess.run(["docker", "rm", "-f", container], check=False, capture_output=True)
    log = "".join(output)
    assert "Starting netconf server" in log, log[-3000:]

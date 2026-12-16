#!/usr/bin/env python3

# SPDX-FileCopyrightText: Copyright (C) 2021-2026 Software Radio Systems Limited
# SPDX-FileCopyrightText: Copyright (C) 2026 OCUDU contributors
# SPDX-License-Identifier: BSD-3-Clause-Open-MPI

"""
Utility script to execute the O1 adapter integration tests inside docker-compose.

For a given netconf profile (gnb|cu|cucp|cuup|du), this runs the suite once
with the profile's bundled config (built into the netconf image), then once per
XML under ``tests/configs/<profile>/``. The shared volume is wiped between runs
so stale artifacts don't leak.

Usage:
    python run_tests.py <profile>
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree as ET

PROFILES = ("gnb", "cu", "cucp", "cuup", "du")


def component_commit(name: str, submodule: Path) -> str:
    """
    Commit of the component under test: of the checkout ``<name>_DIR`` points to, else of
    the submodule. The o1_integration image has no git metadata and records its own commit
    and those of its submodules in ``<name>_PINNED_COMMIT``.
    """
    directory = os.environ.get(f"{name}_DIR")
    pinned = os.environ.get(f"{name}_PINNED_COMMIT")
    if pinned and not directory:
        return pinned
    return subprocess.check_output(
        ["git", "-C", directory or str(submodule), "rev-parse", "HEAD"], text=True
    ).strip()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=PROFILES)
    parser.add_argument("--build", action="store_true")
    args = parser.parse_args()
    profile: str = args.profile

    compose_file = Path(__file__).resolve().parent / "docker-compose.yml"
    compose_dir = compose_file.parent
    configs_dir = compose_dir / "tests" / "configs" / profile

    if not configs_dir.is_dir():
        print(f"Configs dir for profile '{profile}' not found: {configs_dir}", file=sys.stderr)
        return 1

    custom_configs = sorted(configs_dir.glob("*.xml"))

    # First entry is the bundled in-image config (no --custom-config); the rest
    # mount and reference each XML from tests/configs/<profile>/.
    runs: list[tuple[str, Path | None]] = [("bundled", None)]
    runs.extend((cfg.stem, cfg) for cfg in custom_configs)

    up_cmd = [
        "docker",
        "compose",
        "-f",
        str(compose_file),
        "--profile",
        "test",
        "up",
        "--abort-on-container-exit",
        "--exit-code-from",
        "o1_tests",
        "o1_tests",
    ]

    if args.build:
        up_cmd.insert(up_cmd.index("up") + 1, "--build")

    down_cmd = [
        "docker",
        "compose",
        "-f",
        str(compose_file),
        "--profile",
        "test",
        "down",
        "--volumes",
        "--remove-orphans",
    ]

    netconf_sha = component_commit("NETCONF", compose_dir / "ocudu_elements" / "ocudu_netconf")
    adapter_sha = component_commit("O1_ADAPTER", compose_dir / "ocudu_elements" / "ocudu_o1_adapter")

    base_env = os.environ.copy()
    base_env.setdefault("O1_ADAPTER_WS_HOST", "ocudu-mock-gnb")
    base_env.setdefault("O1_ADAPTER_WS_PORT", "8001")
    base_env.setdefault("MOCK_GNB_EVENT_LOG", "/tmp/mock_gnb_events.jsonl")
    base_env.setdefault("MOCK_SMO_EVENT_LOG", "/tmp/mock_smo_events.jsonl")
    base_env.setdefault(
        "NETCONF_IMAGE_REPO",
        "registry.gitlab.com/ocudu/ocudu_elements/ocudu_oran_apps/ocudu_netconf/netconf_amd64",
    )
    base_env["NETCONF_COMMIT"] = netconf_sha
    base_env["O1_ADAPTER_COMMIT"] = adapter_sha
    base_env["NETCONF_CONFIGS_DIR"] = str(configs_dir.resolve())
    base_env["O1_ADAPTER_PROFILE"] = profile

    # get used ocudu commit from spdx of the the yaml_validator container
    base_env["OCUDU_COMMIT"] = ""
    try:
        namespace = subprocess.check_output(
            ["docker", "compose", "-f", str(compose_file), "--profile", "test", "run",
             "--rm", "--no-deps", "--entrypoint", "sh", "yaml_validator",
             "-c", "grep -m1 '^DocumentNamespace:' /usr/local/share/ocudu.spdx"],
            cwd=compose_dir, env=base_env, text=True, stderr=subprocess.DEVNULL,
        )
        if "ocudu-" in namespace:
            base_env["OCUDU_COMMIT"] = namespace.rsplit("ocudu-", 1)[-1].strip()
    except subprocess.CalledProcessError:
        pass

    print(f"ocudu_o1_tests:   {component_commit('O1_TESTS', compose_dir)}")
    print(f"ocudu_netconf:    {netconf_sha}")
    print(f"ocudu_o1_adapter: {adapter_sha}")
    print(f"ocudu:            {base_env['OCUDU_COMMIT'] or 'unknown'}", flush=True)

    results_dir = os.environ.get("O1_TEST_RESULTS_DIR")
    if results_dir:
        os.makedirs(results_dir, exist_ok=True)

    overall_rc = 0
    results: list[tuple[str, int]] = []

    for label, cfg in runs:
        banner = f"=== Running tests: profile={profile}, config={label} ==="
        print("\n" + "=" * len(banner))
        print(banner)
        print("=" * len(banner), flush=True)

        env = base_env.copy()
        netconf_args = f"--config {profile}"
        if cfg is not None:
            netconf_args += f" --custom-config /config/{cfg.name}"
        netconf_args += " --enable-tls"
        env["NETCONF_ARGS"] = netconf_args
        env["CURRENT_CONFIG_NAME"] = label
        test_files = f"test_o1_adapter_{profile}.py test_netconf_hostkey.py"
        if profile == "du":
            # The O-RU configuration-management suite (the direct M-plane
            # client, ru_config), the resident session, supervision loop
            # and rpc log suites, the provision-on-connect suite, the
            # fault-management suites and the performance suite ride the du
            # job; pytest collects the folders.
            test_files += (
                " configuration-management-tests mplane-session-tests"
                " provisioning-tests fault-management-tests performance-management-tests"
            )
            # The mock RU also dials the test container's call-home listener
            # (RFC 8071) by the container's name on the smo network, and
            # MOCK_RU_CALLHOME_PORT tells test_mplane_session.py which port to
            # bind for the accept; without it the call-home check is skipped.
            env["MOCK_RU_EXTRA_ARGS"] = "--enable-callhome ocudu-o1-tests:4334"
            env["MOCK_RU_CALLHOME_PORT"] = "4334"
        else:
            # The other jobs' mock RU dials nobody and their suites skip the
            # call-home check: drop the variables in case the operator's shell
            # carries them, since compose reads them from our environment.
            env.pop("MOCK_RU_EXTRA_ARGS", None)
            env.pop("MOCK_RU_CALLHOME_PORT", None)
        env["PYTEST_ADDOPTS"] = (
            f"--junitxml=./log/out_{profile}_{label}.xml "
            f"-o junit_suite_name={profile}-{label} "
            f"{test_files}"
        )

        up_proc = subprocess.run(up_cmd, cwd=compose_dir, check=False, env=env)
        if results_dir:
            # Save the adapter-generated config, named per netconf config, before
            # `down --volumes` wipes it, so CI can publish it as an artifact.
            subprocess.run(
                ["docker", "cp", "ocudu-o1-adapter:/tmp/config.yaml",
                 f"{results_dir}/config_{profile}_{label}.yaml"],
                cwd=compose_dir, check=False, env=env,
            )
        subprocess.run(down_cmd, cwd=compose_dir, check=False, env=env)

        results.append((f"{profile}/{label}", up_proc.returncode))
        if up_proc.returncode != 0 and overall_rc == 0:
            overall_rc = up_proc.returncode

    print("\n=== Summary ===")
    for name, rc in results:
        status = "PASS" if rc == 0 else f"FAIL (exit {rc})"
        print(f"  {name}: {status}")

    if results_dir:
        merge_junit_reports(Path(results_dir), profile)

    return overall_rc


def merge_junit_reports(out_dir: Path, profile: str) -> None:
    paths = sorted(out_dir.glob(f"out_{profile}_*.xml"))
    if not paths:
        return
    merged = ET.Element("testsuites")
    for p in paths:
        root = ET.parse(p).getroot()
        suites = root.findall("testsuite") if root.tag == "testsuites" else [root]
        merged.extend(suites)
    ET.ElementTree(merged).write(
        out_dir / "out.xml", xml_declaration=True, encoding="utf-8"
    )


if __name__ == "__main__":
    sys.exit(main())

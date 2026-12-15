# SPDX-FileCopyrightText: Copyright (C) 2021-2026 Software Radio Systems Limited
# SPDX-FileCopyrightText: Copyright (C) 2026 OCUDU contributors
# SPDX-License-Identifier: BSD-3-Clause-Open-MPI

"""Covers the provisioned SSH host key and the o1 adapter's verification of it.

The netconf server installs an ed25519 key mounted at ``/etc/netconf-ssh`` instead of the one
generated in its image, and the o1 adapter verifies what the server presents against the matching
``known_hosts``. Both come from the ``netconf_hostkey`` compose service.
"""

import os
import socket
import subprocess
import sys
from pathlib import Path

import paramiko
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from paramiko.hostkeys import HostKeyEntry
from pytest import fail, fixture, mark

KNOWN_HOSTS = Path(os.getenv("NETCONF_KNOWN_HOSTS", "/etc/netconf-ssh/known_hosts"))
NETCONF_HOST = os.getenv("NETCONF_HOST", "ocudu-netconf")
NETCONF_PORT = int(os.getenv("NETCONF_PORT", "830"))
# The ssh_config the adapter writes on every start. This container shares /tmp with the compose adapter.
ADAPTER_SSH_CONFIG = Path("/tmp/netconf_ssh_config")

pytestmark = mark.skipif(
    not KNOWN_HOSTS.is_file(),
    reason=f"no provisioned host key at {KNOWN_HOSTS} (run via run_tests.py)",
)


@fixture(autouse=True, scope="module")
def _netconf_server_up(netconf_manager):
    """Wait until the netconf server accepts sessions, so the file passes when it runs first."""


def _provisioned_host_key() -> paramiko.PKey:
    """Return the key known_hosts records for the netconf server."""
    for line in KNOWN_HOSTS.read_text(encoding="utf-8").splitlines():
        entry = HostKeyEntry.from_line(line) if line.strip() else None
        if entry and f"[{NETCONF_HOST}]:{NETCONF_PORT}" in entry.hostnames:
            return entry.key
    raise AssertionError(f"{KNOWN_HOSTS} has no entry for [{NETCONF_HOST}]:{NETCONF_PORT}")


@fixture
def run_adapter(o1_adapter_src, tmp_path):
    """Start an adapter that verifies the netconf server against a given known_hosts; return its log reader."""
    saved_ssh_config = ADAPTER_SSH_CONFIG.read_bytes() if ADAPTER_SSH_CONFIG.exists() else None
    procs = []

    def start(known_hosts: Path):
        log_path = tmp_path / f"adapter-{len(procs)}.log"
        with open(log_path, "w", encoding="utf-8") as log:
            # From the adapter root: the templates are looked up relative to the working directory.
            # --ws_host and --ves_host keep their localhost defaults, where nothing listens.
            procs.append(
                subprocess.Popen(
                    [
                        sys.executable, "src/o1_adapter.py", "--profile", "gnb",
                        "--netconf_host", NETCONF_HOST, "--netconf_port", str(NETCONF_PORT),
                        "--netconf_username", os.getenv("NETCONF_USERNAME", "o1test"),
                        "--netconf_password", os.getenv("NETCONF_PASSWORD", "o1test"),
                        "--netconf_known_hosts", str(known_hosts),
                        "--ves_username", "o1test", "--ves_password", "o1test",
                        "--config", str(tmp_path / f"config-{len(procs)}.yaml"),
                    ],
                    cwd=Path(o1_adapter_src).parent,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
            )
        proc = procs[-1]

        def read_log() -> str:
            # fail() raises past wait_for, which swallows Exception, so an exited adapter fails at once.
            if proc.poll() is not None:
                fail(f"adapter exited {proc.returncode}:\n{log_path.read_text(encoding='utf-8')[-4000:]}")
            return log_path.read_text(encoding="utf-8", errors="replace")

        return read_log

    yield start
    for proc in procs:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
    if saved_ssh_config is not None:
        ADAPTER_SSH_CONFIG.write_bytes(saved_ssh_config)


@mark.timeout(60)
def test_server_presents_the_provisioned_host_key():
    """Fails if setup_ssh_hostkey.sh left the server on the key built into the image."""
    provisioned = _provisioned_host_key()
    with socket.create_connection((NETCONF_HOST, NETCONF_PORT), timeout=10) as sock:
        transport = paramiko.Transport(sock)
        try:
            transport.start_client(timeout=10)
            presented = transport.get_remote_server_key()
        finally:
            transport.close()
    # Fingerprints, not blobs: a mismatch reads as two hashes instead of a byte diff.
    assert presented.fingerprint == provisioned.fingerprint


@mark.timeout(120)
def test_adapter_refuses_a_different_host_key(run_adapter, wait_for, tmp_path):
    """With another ed25519 key in known_hosts, the adapter never opens a session."""
    assert _provisioned_host_key().get_name() == "ssh-ed25519", "the wrong key must match the provisioned type"
    wrong_key = Ed25519PrivateKey.generate().public_key().public_bytes(Encoding.OpenSSH, PublicFormat.OpenSSH)
    known_hosts = tmp_path / "known_hosts"
    known_hosts.write_text(f"[{NETCONF_HOST}]:{NETCONF_PORT} {wrong_key.decode()}\n", encoding="utf-8")

    read_log = run_adapter(known_hosts)

    def refused():
        log = read_log()
        if "Connected to NETCONF server" in log:
            fail("the adapter connected although known_hosts records another key")
        return "NETCONF unknown host key" in log

    wait_for(refused, timeout=90)


@mark.timeout(120)
def test_adapter_connects_with_the_provisioned_host_key(run_adapter, wait_for):
    """The same adapter with the provisioned known_hosts connects: the refusal above is about the key."""
    read_log = run_adapter(KNOWN_HOSTS)
    wait_for(lambda: "Connected to NETCONF server" in read_log(), timeout=90)

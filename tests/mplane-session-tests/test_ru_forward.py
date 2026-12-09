# SPDX-FileCopyrightText: Copyright (C) 2021-2026 Software Radio Systems Limited
# SPDX-FileCopyrightText: Copyright (C) 2026 OCUDU contributors
# SPDX-License-Identifier: BSD-3-Clause-Open-MPI

"""--ru_forward together with a rendering profile.

With --profile du (or gnb) --ru_forward the adapter renders ManagedElement for the
DU and forwards the O-RAN nodes of the same netconf-server to the O-RU. A second
adapter runs in this container in that mode, against the du job's netconf-server
(the source) and mock RU (the target).

The test owns TDD pattern 9 on both servers. It is put on the source before the
adapter starts, so only the startup forward can bring it to the RU; then it is
edited on the source, so only a forwarded change notification can update it.
"""

import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from pytest import fail, fixture, mark

UPLANE_NS = "urn:o-ran:uplane-conf:1.0"
PATTERN_ID = 9
STARTUP_OFFSET = 4564114
EDITED_OFFSET = 4739657


def _pattern_config(frame_offset=None):
    """Pattern PATTERN_ID with one switching point at frame_offset, or its removal without one."""
    if frame_offset is None:
        body = f'<configurable-tdd-patterns nc:operation="remove"><tdd-pattern-id>{PATTERN_ID}</tdd-pattern-id>'
    else:
        body = (
            f"<configurable-tdd-patterns><tdd-pattern-id>{PATTERN_ID}</tdd-pattern-id>"
            "<switching-points><switching-point-id>1</switching-point-id><direction>GP</direction>"
            f"<frame-offset>{frame_offset}</frame-offset></switching-points>"
        )
    return (
        '<config xmlns="urn:ietf:params:xml:ns:netconf:base:1.0" xmlns:nc="urn:ietf:params:xml:ns:netconf:base:1.0">'
        f'<user-plane-configuration xmlns="{UPLANE_NS}">{body}</configurable-tdd-patterns>'
        "</user-plane-configuration></config>"
    )


def _frame_offset(session):
    """The frame-offset of pattern PATTERN_ID on session's running datastore, or None."""
    reply = session.get_config(
        source="running",
        filter=(
            "subtree",
            f'<user-plane-configuration xmlns="{UPLANE_NS}"><configurable-tdd-patterns>'
            f"<tdd-pattern-id>{PATTERN_ID}</tdd-pattern-id></configurable-tdd-patterns></user-plane-configuration>",
        ),
    )
    offset = ET.fromstring(reply.data_xml).findtext(f".//{{{UPLANE_NS}}}frame-offset")
    return int(offset) if offset else None


@fixture
def forwarding_adapter(o1_adapter_src, netconf_manager, mock_ru_ssh_manager, tmp_path):
    """Start a --profile du --ru_forward adapter after seeding the pattern on the source; yield it and its log path."""
    username = os.getenv("NETCONF_USERNAME", "o1test")
    password = os.getenv("NETCONF_PASSWORD", "o1test")
    log_path = tmp_path / "adapter.log"
    proc = None
    try:
        for session in (netconf_manager, mock_ru_ssh_manager):
            session.edit_config(target="running", config=_pattern_config())
        netconf_manager.edit_config(target="running", config=_pattern_config(STARTUP_OFFSET))

        with open(log_path, "w", encoding="utf-8") as log:
            # From the adapter root: the templates are looked up relative to the working directory.
            # --ws_host and --ves_host keep their localhost defaults, where nothing listens.
            proc = subprocess.Popen(
                [
                    sys.executable, "src/o1_adapter.py", "--profile", "du", "--ru_forward",
                    "--netconf_host", os.getenv("NETCONF_HOST", "ocudu-netconf"),
                    "--netconf_username", username, "--netconf_password", password, "--netconf_no_hostkey_verify",
                    "--ru_netconf_host", os.getenv("MOCK_RU_HOST", "ocudu-mock-ru"),
                    "--ru_netconf_username", username, "--ru_netconf_password", password, "--ru_no_hostkey_verify",
                    "--ves_username", "o1test", "--ves_password", "o1test",
                    "--config", str(tmp_path / "config.yaml"),
                ],
                cwd=Path(o1_adapter_src).parent,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        yield proc, log_path
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        mock_ru_ssh_manager.edit_config(target="running", config=_pattern_config())
        # The startup sync copied the RU's user-plane-configuration onto the source, which had none.
        netconf_manager.edit_config(
            target="running",
            config=(
                '<config xmlns="urn:ietf:params:xml:ns:netconf:base:1.0" '
                'xmlns:nc="urn:ietf:params:xml:ns:netconf:base:1.0">'
                f'<user-plane-configuration xmlns="{UPLANE_NS}" nc:operation="remove"/></config>'
            ),
        )


@mark.timeout(240)
def test_ru_forward_with_rendering_profile(forwarding_adapter, netconf_manager, mock_ru_ssh_manager, wait_for):
    """The startup forward and a later source edit both reach the RU, next to the DU's rendered config."""
    proc, log_path = forwarding_adapter

    def forwarded(offset):
        # fail() raises past wait_for, which swallows Exception, so an exited adapter fails at once.
        if proc.poll() is not None:
            fail(f"adapter exited {proc.returncode}")
        return _frame_offset(mock_ru_ssh_manager) == offset

    try:
        wait_for(lambda: forwarded(STARTUP_OFFSET), timeout=90)

        netconf_manager.edit_config(target="running", config=_pattern_config(EDITED_OFFSET))
        wait_for(lambda: forwarded(EDITED_OFFSET), timeout=60)
    finally:
        log = log_path.read_text(encoding="utf-8", errors="replace")
        print(log[-4000:])

    assert "No top-level config nodes left after filters" not in log
    assert "Generating " in log, "the du profile did not render the ManagedElement config"

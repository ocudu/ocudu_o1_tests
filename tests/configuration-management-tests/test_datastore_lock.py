# SPDX-FileCopyrightText: Copyright (C) 2021-2026 Software Radio Systems Limited
# SPDX-FileCopyrightText: Copyright (C) 2026 OCUDU contributors
# SPDX-License-Identifier: BSD-3-Clause-Open-MPI

"""Datastore locking and commit around every O-RU edit-config (MP-DU-033).

O-RAN WG4 M-plane specification, clauses 9.1.5 and 9.1.6: the O-RU Controller
locks the target datastore before it edits it and waits and retries when another
client holds the lock. It edits only the candidate datastore and commits it when
the O-RU supports candidate, and it releases the lock afterwards. With
candidate it locks running first, then candidate (RFC 6241, Appendix E.1.1), so
a client holding running cannot fail the commit with in-use.

The stub tests pin the RPC sequence of ``RuConfig.edit_config``. The mock RU
test holds a real lock from a second session, as the SMO does in a hybrid
deployment, and proves that the hybrid-odu client waits for it and then commits.
"""

import logging
import threading

from ncclient.operations import RPCError
from ncclient.xml_ import to_ele
from pytest import fixture, mark, raises, skip

_CANDIDATE = "urn:ietf:params:netconf:capability:candidate:1.0"
_WRITABLE_RUNNING = "urn:ietf:params:netconf:capability:writable-running:1.0"
_ROLLBACK = "urn:ietf:params:netconf:capability:rollback-on-error:1.0"

_PATTERN_7 = {
    "scs_khz": 30,
    "dl_ul_tx_period": 10,
    "nof_dl_slots": 8,
    "nof_dl_symbols": 10,
    "nof_ul_slots": 1,
    "nof_ul_symbols": 2,
    "tdd_pattern_id": 7,
}
_PATTERN_7_FILTER = """<user-plane-configuration xmlns="urn:o-ran:uplane-conf:1.0">
 <configurable-tdd-patterns><tdd-pattern-id>7</tdd-pattern-id></configurable-tdd-patterns></user-plane-configuration>"""
_DELETE_PATTERN_7 = """<config xmlns="urn:ietf:params:xml:ns:netconf:base:1.0">
 <user-plane-configuration xmlns="urn:o-ran:uplane-conf:1.0">
  <configurable-tdd-patterns xmlns:nc="urn:ietf:params:xml:ns:netconf:base:1.0" nc:operation="delete">
   <tdd-pattern-id>7</tdd-pattern-id></configurable-tdd-patterns></user-plane-configuration></config>"""


def _rpc_error(tag):
    return RPCError(
        to_ele(
            '<rpc-error xmlns="urn:ietf:params:xml:ns:netconf:base:1.0"><error-type>protocol</error-type>'
            f"<error-tag>{tag}</error-tag><error-severity>error</error-severity></rpc-error>"
        )
    )


class _RecordingManager:
    """ncclient manager stub that records the RPC sequence and fails the RPCs it is told to."""

    def __init__(self, capabilities, lock_denials=None, fail=None):
        self.server_capabilities = capabilities
        self.calls = []
        self._lock_denials = dict(lock_denials or {})  # datastore -> how many locks to deny
        self._fail = fail or {}

    def _call(self, *call):
        self.calls.append(call)
        if call[0] in self._fail:
            raise self._fail[call[0]]

    def lock(self, target):
        self.calls.append(("lock", target))
        if self._lock_denials.get(target):
            self._lock_denials[target] -= 1
            raise _rpc_error("lock-denied")

    def edit_config(self, config, format, target, default_operation, error_option):  # noqa: A002, ARG002
        self._call("edit-config", target, error_option)

    def commit(self):
        self._call("commit")

    def discard_changes(self):
        self._call("discard-changes")

    def unlock(self, target):
        self._call("unlock", target)


@fixture
def no_retry_wait(o1_adapter_src, monkeypatch):
    import ru_config

    monkeypatch.setattr(ru_config, "LOCK_RETRY_INTERVAL_S", 0)
    return ru_config


def _edit(manager):
    from ru_config import RuConfig

    RuConfig(manager, "running").edit_config("<config/>", "test edit")


@mark.timeout(60)
def test_candidate_is_locked_edited_committed_and_unlocked(o1_adapter_src):
    manager = _RecordingManager((_CANDIDATE, _WRITABLE_RUNNING, _ROLLBACK))
    _edit(manager)
    assert manager.calls == [
        ("lock", "running"),
        ("lock", "candidate"),
        ("edit-config", "candidate", None),
        ("commit",),
        ("unlock", "candidate"),
        ("unlock", "running"),
    ]


@mark.timeout(60)
def test_running_is_locked_and_edited_with_rollback_on_error(o1_adapter_src):
    manager = _RecordingManager((_WRITABLE_RUNNING, _ROLLBACK))
    _edit(manager)
    assert manager.calls == [
        ("lock", "running"),
        ("edit-config", "running", "rollback-on-error"),
        ("unlock", "running"),
    ]

    manager = _RecordingManager((_WRITABLE_RUNNING,))
    _edit(manager)
    assert ("edit-config", "running", None) in manager.calls


@mark.timeout(60)
@mark.parametrize(
    "failing, sent",
    [
        ("edit-config", [("edit-config", "candidate", None)]),
        ("commit", [("edit-config", "candidate", None), ("commit",)]),
    ],
)
def test_failed_candidate_edit_is_discarded_and_unlocked(o1_adapter_src, failing, sent):
    manager = _RecordingManager((_CANDIDATE,), fail={failing: _rpc_error("invalid-value")})
    with raises(RPCError):
        _edit(manager)
    assert manager.calls == [
        ("lock", "running"),
        ("lock", "candidate"),
        *sent,
        ("discard-changes",),
        ("unlock", "candidate"),
        ("unlock", "running"),
    ]


@mark.timeout(60)
@mark.parametrize("datastore", ["running", "candidate"])
def test_lock_denied_is_retried(no_retry_wait, caplog, datastore):
    manager = _RecordingManager((_CANDIDATE,), lock_denials={datastore: 2})
    with caplog.at_level(logging.WARNING):
        _edit(manager)
    assert manager.calls.count(("lock", datastore)) == 3
    assert manager.calls[-2:] == [("unlock", "candidate"), ("unlock", "running")]
    assert caplog.text.count("locked by another client") == 2


@mark.timeout(60)
def test_lock_denied_gives_up_without_editing(no_retry_wait):
    manager = _RecordingManager((_CANDIDATE,), lock_denials={"running": no_retry_wait.LOCK_ATTEMPTS})
    with raises(RPCError):
        _edit(manager)
    assert manager.calls == [("lock", "running")] * no_retry_wait.LOCK_ATTEMPTS


@mark.timeout(60)
def test_denied_candidate_lock_releases_running(no_retry_wait):
    """Running is locked, candidate stays denied: nothing is edited, running is released."""
    manager = _RecordingManager((_CANDIDATE,), lock_denials={"candidate": no_retry_wait.LOCK_ATTEMPTS})
    with raises(RPCError) as denied:
        _edit(manager)
    assert manager.calls == [
        ("lock", "running"),
        *[("lock", "candidate")] * no_retry_wait.LOCK_ATTEMPTS,
        ("unlock", "running"),
    ]
    from xml_utils import lock_contended

    assert lock_contended(denied.value)


@mark.timeout(60)
@mark.parametrize("held", ["running", "candidate"])
def test_hybrid_odu_waits_for_another_clients_lock(o1_adapter_src, mock_ru_ssh_manager, hybrid_odu_tls_manager, held):
    """The SSH session (the SMO) holds running or candidate locked; the
    hybrid-odu client retries, then locks, edits and commits once the lock is
    released. A held running lock must not fail the commit with in-use."""
    from ru_config import ROLE_HYBRID_ODU, RuConfig

    client = RuConfig(hybrid_odu_tls_manager, "running", role=ROLE_HYBRID_ODU)
    if held == "candidate" and ":candidate" not in hybrid_odu_tls_manager.server_capabilities:
        skip("the mock RU does not advertise :candidate")
    mock_ru_ssh_manager.lock(target=held)
    threading.Timer(3, mock_ru_ssh_manager.unlock, kwargs={"target": held}).start()
    try:
        assert client.set_oran_uplane_tdd_pattern(_PATTERN_7) is True
        reply = mock_ru_ssh_manager.get_config(source="running", filter=("subtree", _PATTERN_7_FILTER))
        assert "<tdd-pattern-id>7</tdd-pattern-id>" in reply.data_xml
        # the client released its lock, so the SMO can take it again
        mock_ru_ssh_manager.lock(target=held)
        mock_ru_ssh_manager.unlock(target=held)
    finally:
        mock_ru_ssh_manager.edit_config(target="running", config=_DELETE_PATTERN_7)

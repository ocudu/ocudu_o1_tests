# SPDX-FileCopyrightText: Copyright (C) 2021-2026 Software Radio Systems Limited
# SPDX-FileCopyrightText: Copyright (C) 2026 OCUDU contributors
# SPDX-License-Identifier: BSD-3-Clause-Open-MPI

import json
import os
import shutil
import ssl
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Optional
from xml.etree import ElementTree as ET

import pytest
import requests
import yaml
from ncclient import manager
from ncclient.operations import RPCError
from ncclient.transport.errors import TransportError
from ncclient.xml_ import to_ele


def pytest_collection_modifyitems(items):
    """Record all markers as JUnit XML properties."""
    for item in items:
        markers = []
        for marker in item.iter_markers():
            if marker.name in ("parametrize", "skip", "skipif", "xfail", "usefixtures", "filterwarnings", "timeout"):
                continue
            markers.append(marker.name)
        item.user_properties.append(("markers", ";".join(markers)))


@pytest.fixture(autouse=True, scope="session")
def _junit_suite_properties(record_testsuite_property):
    """Stamp CI provenance onto the JUnit <testsuite> (values forwarded from the host via docker-compose)."""
    record_testsuite_property("ocudu_commit", os.getenv("OCUDU_COMMIT", ""))
    record_testsuite_property("netconf_commit", os.getenv("NETCONF_COMMIT", ""))
    record_testsuite_property("o1_adapter_commit", os.getenv("O1_ADAPTER_COMMIT", ""))
    record_testsuite_property("test_commit", os.getenv("CI_COMMIT_SHA", ""))
    record_testsuite_property("url", os.getenv("CI_JOB_URL", ""))


def _wait_for(condition: Callable[[], Optional[object]], timeout: int = 120, interval: float = 1.0):
    """Wait until condition returns a truthy value or timeout expires."""
    deadline = time.time() + timeout
    last_error = None
    while time.time() < deadline:
        try:
            result = condition()
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            result = None
        if result:
            return result
        time.sleep(interval)
    raise TimeoutError(f"Condition not met within {timeout} seconds: {last_error}")


def _connect_ssh(host: str, port: int) -> manager.Manager:
    """Open a NETCONF-over-SSH session as the test user."""
    return manager.connect(
        host=host,
        port=port,
        username=os.getenv("NETCONF_USERNAME", "o1test"),
        password=os.getenv("NETCONF_PASSWORD", "o1test"),
        hostkey_verify=False,
        allow_agent=False,
        look_for_keys=False,
        timeout=10,
    )


@pytest.fixture(autouse=True, scope="session")
def _no_idle_timeout():
    """Stop the netconf server and the mock RU from dropping idle sessions.

    netopeer2 drops a session idle for idle-timeout (180 s by default), and a long run leaves the
    session-scoped connections idle that long between the tests that use them.
    """
    config = """
    <config xmlns="urn:ietf:params:xml:ns:netconf:base:1.0">
      <netconf-server xmlns="urn:ietf:params:xml:ns:yang:ietf-netconf-server">
        <listen><idle-timeout>0</idle-timeout></listen>
      </netconf-server>
    </config>"""
    servers = (
        (os.getenv("NETCONF_HOST", "ocudu-netconf"), int(os.getenv("NETCONF_PORT", "830"))),
        (os.getenv("MOCK_RU_HOST", "ocudu-mock-ru"), int(os.getenv("MOCK_RU_SSH_PORT", "830"))),
    )
    for host, port in servers:
        with _wait_for(lambda: _connect_ssh(host, port), timeout=120) as conn:
            conn.edit_config(target="running", config=config)


@pytest.fixture
def wait_for():
    """Expose the polling helper to test modules."""
    return _wait_for


@pytest.fixture
def rpc_error():
    """Build an ncclient RPCError carrying one protocol rpc-error with the given error-tag."""

    def build(tag: str) -> RPCError:
        return RPCError(
            to_ele(
                '<rpc-error xmlns="urn:ietf:params:xml:ns:netconf:base:1.0"><error-type>protocol</error-type>'
                f"<error-tag>{tag}</error-tag><error-severity>error</error-severity></rpc-error>"
            )
        )

    return build


@pytest.fixture(scope="session")
def config_path() -> Path:
    """Return the path to the generated O1 adapter config file, waiting for it to appear."""
    path = Path(os.getenv("CONFIG_PATH", "/tmp/config.yaml"))
    _wait_for(lambda: path.exists() and path.stat().st_size > 0)
    return path


@pytest.fixture(scope="session")
def load_config(config_path: Path):
    """Return a callable to load the current adapter configuration."""

    def _loader() -> dict:
        with config_path.open("r", encoding="utf-8") as handle:
            return yaml.safe_load(handle)

    return _loader


@pytest.fixture
def edit_e2(netconf_manager):
    """Return a callable that edits ocudu_e2_extensions on one function ("cucp", "cuup" or "du")."""
    functions = {
        "cucp": ("GNBCUCPFunction", "gnbcucpfunction", "cucp1"),
        "cuup": ("GNBCUUPFunction", "gnbcuupfunction", "cuup1"),
        "du": ("GNBDUFunction", "gnbdufunction", "du1"),
    }

    def _edit(function: str, body: str):
        node, module, fid = functions[function]
        netconf_manager.edit_config(
            target="running",
            config=f"""
            <config xmlns="urn:ietf:params:xml:ns:netconf:base:1.0"
                    xmlns:nc="urn:ietf:params:xml:ns:netconf:base:1.0">
              <ManagedElement xmlns="urn:3gpp:sa5:_3gpp-common-managed-element">
                <id>ran1</id>
                <{node} xmlns="urn:3gpp:sa5:_3gpp-nr-nrm-{module}">
                  <id>{fid}</id>
                  <ocudu_{module}_extensions xmlns="urn:ocudu-{module}-extension:1.0">
                    <ocudu_e2_extensions>{body}</ocudu_e2_extensions>
                  </ocudu_{module}_extensions>
                </{node}>
              </ManagedElement>
            </config>
            """,
        )

    return _edit


@pytest.fixture(scope="session")
def running_main_pool(netconf_manager) -> dict:
    """Return the main_pool leaves of the running config as text; the YANG allows one per ManagedElement."""
    root = ET.fromstring(netconf_manager.get_config(source="running").data_xml)
    pool = next((el for el in root.iter() if _localname(el.tag) == "main_pool"), [])
    return {_localname(leaf.tag): (leaf.text or "").strip() for leaf in pool}


@pytest.fixture(scope="session")
def o1_adapter_base_url():
    """Return the base URL for the O1 adapter REST API."""
    host = os.getenv("O1_ADAPTER_HOST", "ocudu-o1-adapter")
    port = int(os.getenv("O1_ADAPTER_PORT", "5000"))
    base_url = f"http://{host}:{port}"
    session = requests.Session()
    _wait_for(lambda: session.get(f"{base_url}/status", timeout=5).ok)
    return base_url


@pytest.fixture(scope="session")
def netconf_manager():
    """Create a NETCONF manager connection with retries."""
    host = os.getenv("NETCONF_HOST", "ocudu-netconf")
    port = int(os.getenv("NETCONF_PORT", "830"))

    conn = _wait_for(lambda: _connect_ssh(host, port), timeout=120)
    yield conn
    try:
        conn.close_session()
    except TransportError:
        pass


@pytest.fixture(scope="session")
def tls_netconf_manager():
    """Connect to the netopeer2 TLS endpoint with the test client cert."""
    cert_dir = Path(os.getenv("NETCONF_TLS_CERT_DIR", "/etc/netconf-tls-client"))
    host = os.getenv("NETCONF_HOST", "ocudu-netconf")
    port = int(os.getenv("NETCONF_TLS_PORT", "6513"))

    def _connect():
        return manager.connect_tls(
            host=host,
            port=port,
            keyfile=str(cert_dir / "client.key"),
            certfile=str(cert_dir / "client.crt"),
            ca_certs=str(cert_dir / "ca.crt"),
            protocol=ssl.PROTOCOL_TLS_CLIENT,
            check_hostname=False,
        )

    conn = _wait_for(_connect, timeout=120)
    yield conn
    try:
        conn.close_session()
    except TransportError:
        pass


@pytest.fixture(scope="session")
def mock_ru_ssh_manager():
    """Connect to the mock RU's NETCONF-over-SSH endpoint."""
    host = os.getenv("MOCK_RU_HOST", "ocudu-mock-ru")
    port = int(os.getenv("MOCK_RU_SSH_PORT", "830"))

    conn = _wait_for(lambda: _connect_ssh(host, port), timeout=120)
    yield conn
    conn.close_session()


@pytest.fixture(scope="session")
def mock_ru_tls_manager():
    """Connect to the mock RU's NETCONF-over-TLS endpoint with mTLS."""
    cert_dir = Path(os.getenv("MOCK_RU_TLS_CERT_DIR", "/etc/mock-ru-tls-client"))
    host = os.getenv("MOCK_RU_HOST", "ocudu-mock-ru")
    port = int(os.getenv("MOCK_RU_TLS_PORT", "6513"))

    def _connect():
        return manager.connect_tls(
            host=host,
            port=port,
            keyfile=str(cert_dir / "client.key"),
            certfile=str(cert_dir / "client.crt"),
            ca_certs=str(cert_dir / "ca.crt"),
            protocol=ssl.PROTOCOL_TLS_CLIENT,
            check_hostname=False,
        )

    conn = _wait_for(_connect, timeout=120)
    yield conn
    conn.close_session()


@pytest.fixture(scope="session")
def hybrid_odu_tls_manager():
    """Connect to the mock RU's TLS endpoint as the hybrid-odu identity.

    Same CA and cert dir as mock_ru_tls_manager, but the second client cert the
    mock's TLS bootstrap issues (CN=hybrid-odu): the username the ru profile's
    NACM places in the hybrid-odu group (O-RAN WG4 M-plane Table 6.5-1).
    """
    cert_dir = Path(os.getenv("MOCK_RU_TLS_CERT_DIR", "/etc/mock-ru-tls-client"))
    host = os.getenv("MOCK_RU_HOST", "ocudu-mock-ru")
    port = int(os.getenv("MOCK_RU_TLS_PORT", "6513"))

    def _connect():
        return manager.connect_tls(
            host=host,
            port=port,
            keyfile=str(cert_dir / "client-hybrid-odu.key"),
            certfile=str(cert_dir / "client-hybrid-odu.crt"),
            ca_certs=str(cert_dir / "ca.crt"),
            protocol=ssl.PROTOCOL_TLS_CLIENT,
            check_hostname=False,
        )

    conn = _wait_for(_connect, timeout=120)
    yield conn
    conn.close_session()


@pytest.fixture(scope="session")
def ws_event_log_path() -> Path:
    """Return the path used by the mock gNB to persist WebSocket events."""
    return Path(os.getenv("MOCK_GNB_EVENT_LOG", "/tmp/mock_gnb_events.jsonl"))


def _read_jsonl(path: Path) -> list:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


@pytest.fixture()
def read_ws_events(ws_event_log_path: Path):
    """Provide a callable that loads all WebSocket events emitted so far."""
    return lambda: _read_jsonl(ws_event_log_path)


@pytest.fixture(scope="session")
def mock_smo_event_log_path() -> Path:
    """Path used by the mock SMO to persist received PM envelopes + closed-loop actions."""
    return Path(os.getenv("MOCK_SMO_EVENT_LOG", "/tmp/mock_smo_events.jsonl"))


@pytest.fixture(scope="session")
def mock_smo_base_url() -> str:
    """Base URL for the mock SMO HTTP control surface."""
    host = os.getenv("MOCK_SMO_HOST", "ocudu-mock-smo")
    port = int(os.getenv("MOCK_SMO_PORT", "9560"))
    return f"http://{host}:{port}"


@pytest.fixture()
def configure_mock_smo(mock_smo_base_url):
    """Return a callable that swaps the SMO's trigger payload and (by default) clears its event log."""

    def _configure(payload_file: str, clear_log: bool = True) -> None:
        resp = requests.post(
            f"{mock_smo_base_url}/configure",
            json={"payload_file": payload_file, "clear_log": clear_log},
            timeout=5,
        )
        resp.raise_for_status()

    return _configure


@pytest.fixture()
def read_smo_events(mock_smo_event_log_path: Path):
    """Provide a callable that loads all mock SMO event log entries written so far."""
    return lambda: _read_jsonl(mock_smo_event_log_path)


_NF_FUNCTION_NS = {
    "GNBCUCPFunction": "urn:3gpp:sa5:_3gpp-nr-nrm-gnbcucpfunction",
    "GNBDUFunction": "urn:3gpp:sa5:_3gpp-nr-nrm-gnbdufunction",
}


@pytest.fixture()
def set_pm_admin_state():
    """Return a callable that flips PerfMetricJob[id=defaulttrace] administrativeState via NETCONF."""

    def _set(manager, nf_function: str, function_id: str, state: str):
        manager.edit_config(
            target="running",
            config=f"""
            <config xmlns="urn:ietf:params:xml:ns:netconf:base:1.0">
              <ManagedElement xmlns="urn:3gpp:sa5:_3gpp-common-managed-element">
                <id>ran1</id>
                <{nf_function} xmlns="{_NF_FUNCTION_NS[nf_function]}">
                  <id>{function_id}</id>
                  <PerfMetricJob>
                    <id>defaulttrace</id>
                    <attributes>
                      <administrativeState>{state}</administrativeState>
                    </attributes>
                  </PerfMetricJob>
                </{nf_function}>
              </ManagedElement>
            </config>
            """,
        )

    return _set


def _localname(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _find_pm_attributes(root: ET.Element):
    """Return the <attributes> element under PerfMetricJob[id=defaulttrace], or None."""
    for job in root.iter():
        if _localname(job.tag) != "PerfMetricJob":
            continue
        job_id = next((c for c in job if _localname(c.tag) == "id"), None)
        if job_id is None or (job_id.text or "").strip() != "defaulttrace":
            continue
        return next((c for c in job if _localname(c.tag) == "attributes"), None)
    return None


def _pm_job_subtree_filter(nf_function: str, function_id: str) -> str:
    return f"""
        <ManagedElement xmlns="urn:3gpp:sa5:_3gpp-common-managed-element">
          <id>ran1</id>
          <{nf_function} xmlns="{_NF_FUNCTION_NS[nf_function]}">
            <id>{function_id}</id>
            <PerfMetricJob>
              <id>defaulttrace</id>
            </PerfMetricJob>
          </{nf_function}>
        </ManagedElement>
    """


@pytest.fixture()
def set_pm_performance_metrics():
    """Replace PerfMetricJob[id=defaulttrace].performanceMetrics via netconf R-M-W.

    The edit_config itself is atomic (one transaction replacing <attributes>, so sibling
    leafs administrativeState/granularityPeriod/streamTarget/... are preserved); the
    get-then-edit pair is not — a concurrent writer between the two would be clobbered.
    Test-only helper.
    """

    def _set(manager, nf_function: str, function_id: str, names: list[str]) -> None:
        reply = manager.get_config(
            source="running",
            filter=("subtree", _pm_job_subtree_filter(nf_function, function_id)),
        )
        root = ET.fromstring(reply.data_xml)
        attrs = _find_pm_attributes(root)
        if attrs is None:
            raise RuntimeError("PerfMetricJob[id=defaulttrace] not found in running config")

        siblings = [
            (_localname(el.tag), (el.text or "").strip())
            for el in attrs
            if _localname(el.tag) != "performanceMetrics"
        ]
        sibling_xml = "\n              ".join(f"<{tag}>{value}</{tag}>" for tag, value in siblings)
        metrics_xml = "\n              ".join(
            f"<performanceMetrics>{name}</performanceMetrics>" for name in names
        )

        manager.edit_config(
            target="running",
            config=f"""
            <config xmlns="urn:ietf:params:xml:ns:netconf:base:1.0"
                    xmlns:nc="urn:ietf:params:xml:ns:netconf:base:1.0">
              <ManagedElement xmlns="urn:3gpp:sa5:_3gpp-common-managed-element">
                <id>ran1</id>
                <{nf_function} xmlns="{_NF_FUNCTION_NS[nf_function]}">
                  <id>{function_id}</id>
                  <PerfMetricJob>
                    <id>defaulttrace</id>
                    <attributes nc:operation="replace">
                      {sibling_xml}
                      {metrics_xml}
                    </attributes>
                  </PerfMetricJob>
                </{nf_function}>
              </ManagedElement>
            </config>
            """,
        )

    return _set


def _yaml_tree(element: ET.Element):
    """An XML subtree as the gNB reads it from YAML: containers as mappings, leaves as YAML scalars."""
    if len(element):
        return {_localname(child.tag): _yaml_tree(child) for child in element}
    return yaml.safe_load(element.text) if (element.text or "").strip() else {}


@pytest.fixture()
def assert_qos_srbs_rendered(netconf_manager):
    """Return a callable that checks the rendered qos and srbs lists against the running datastore.

    Each function models only its own subsections of a qos entry, so the expected entries are
    merged over the functions by five_qi; srbs sits on the DU only and is keyed by srb_id.
    """

    def _assert(config: dict) -> None:
        root = ET.fromstring(netconf_manager.get_config(source="running").data_xml)
        qos, srbs = {}, {}
        for ext in root.iter():
            if not _localname(ext.tag).endswith("function_extensions"):
                continue
            for child in ext:
                if _localname(child.tag) == "qos":
                    entry = _yaml_tree(child)
                    qos.setdefault(entry["five_qi"], {}).update(entry)
                elif _localname(child.tag) == "srbs":
                    entry = _yaml_tree(child)
                    srbs[entry["srb_id"]] = entry

        assert {e["five_qi"]: e for e in config.get("qos", [])} == qos, "rendered qos differs from NETCONF"
        assert {e["srb_id"]: e for e in config.get("srbs", [])} == srbs, "rendered srbs differs from NETCONF"

    return _assert


@pytest.fixture()
def assert_cu_up_ngu_rendered(netconf_manager):
    """Return a callable that checks cu_up.warn_on_drop and the NG-U no_core and gtpu against the running datastore."""

    def _assert(config: dict) -> None:
        root = ET.fromstring(netconf_manager.get_config(source="running").data_xml)
        extensions = {
            name: _yaml_tree(element)
            for element in root.iter()
            if (name := _localname(element.tag)) in ("ocudu_gnbcuupfunction_extensions", "ocudu_ep_ngu_extensions")
        }
        warn_on_drop = extensions.get("ocudu_gnbcuupfunction_extensions", {}).get("warn_on_drop")
        cu_up = config["cu_up"]
        ngu = {key: value for key, value in cu_up.get("ngu", {}).items() if key in ("no_core", "gtpu")}

        assert cu_up.get("warn_on_drop") == warn_on_drop, "rendered cu_up.warn_on_drop differs from NETCONF"
        assert ngu == extensions.get("ocudu_ep_ngu_extensions", {}), "rendered cu_up.ngu differs from NETCONF"

    return _assert


_SMO_PAYLOAD_ROOT = "/opt/mock-smo/payloads"


@pytest.fixture()
def run_smo_closed_loop(
    netconf_manager,
    o1_adapter_base_url,
    load_config,
    read_smo_events,
    read_ws_events,
    ws_event_log_path,
    wait_for,
    set_pm_admin_state,
    set_pm_performance_metrics,
    configure_mock_smo,
):
    """Drive the SMO closed-loop pattern shared by MVP-FUNC-SMO-17-1-a..f tests."""

    def _run(
        *,
        payload_file: str,
        runtime: bool,
        check_applied: Callable[[dict], bool],
        pm_filter: list[str],
        ws_check: Callable[[dict], bool] | None = None,
    ):
        session = requests.Session()
        if not runtime:
            ws_event_log_path.unlink(missing_ok=True)

        pm_target = ("GNBCUCPFunction", "cucp1")

        def _ws_matches() -> int:
            return sum(1 for e in read_ws_events() if ws_check(e))

        # Events already in the log come from earlier tests.
        ws_before = _ws_matches() if ws_check is not None else 0
        try:
            # Stop PM streaming while swapping in this test's metric filter.
            set_pm_admin_state(netconf_manager, *pm_target, "LOCKED")
            set_pm_performance_metrics(netconf_manager, *pm_target, pm_filter)

            # Arm the SMO trigger only after the expected PM filter is active.
            configure_mock_smo(f"{_SMO_PAYLOAD_ROOT}/{payload_file}", clear_log=True)
            set_pm_admin_state(netconf_manager, *pm_target, "UNLOCKED")

            wait_for(
                lambda: any(e.get("event") == "netconf_edit_sent" for e in read_smo_events()),
                timeout=90,
            )

            if runtime:
                wait_for(lambda: check_applied(load_config()), timeout=90)
                if ws_check is not None:
                    # the change reached the gNB as a remote command
                    wait_for(lambda: _ws_matches() > ws_before, timeout=90)
                health_resp = session.get(f"{o1_adapter_base_url}/config-healthy", timeout=5)
                assert health_resp.status_code == 200, health_resp.text
            else:
                wait_for(
                    lambda: session.get(f"{o1_adapter_base_url}/config-healthy", timeout=5).status_code == 400,
                    timeout=90,
                )
                wait_for(lambda: check_applied(load_config()), timeout=90)
                wait_for(lambda: any(e.get("cmd") == "quit" for e in read_ws_events()), timeout=90)
        finally:
            set_pm_admin_state(netconf_manager, *pm_target, "LOCKED")
            if not runtime:
                session.post(f"{o1_adapter_base_url}/restarted", timeout=5)
                wait_for(
                    lambda: session.get(f"{o1_adapter_base_url}/config-healthy", timeout=5).status_code == 200,
                    timeout=60,
                )

    return _run


@pytest.fixture(scope="session")
def dryrun_result():
    """Return the result of the YAML validator sidecar dry-run check."""
    result_path = Path("/tmp/dryrun.result")
    _wait_for(
        lambda: result_path.exists() and result_path.stat().st_size > 0,
        timeout=240,
    )

    lines = result_path.read_text(encoding="utf-8", errors="replace").splitlines()
    return {
        "status_code": int(lines[0]),
        "logs": "\n".join(lines[1:]),
    }


@pytest.fixture(scope="session")
def o1_adapter_src() -> str:
    """Put the (read-only mounted) o1_adapter sources on sys.path for in-process imports."""
    src = os.getenv("O1_ADAPTER_SRC", "/opt/o1_adapter/src")
    if src not in sys.path:
        sys.path.insert(0, src)
    return src


@pytest.fixture(scope="session")
def ru_config(o1_adapter_src, mock_ru_ssh_manager):
    """The adapter's M-plane NETCONF client (ru_config.RuConfig) bound to the mock RU."""
    from ru_config import RuConfig

    return RuConfig(mock_ru_ssh_manager, "running")


MOCK_RU_CONTAINER = os.getenv("MOCK_RU_CONTAINER")

# Tests that make the mock RU emit notifications need docker access to its
# container: the compose file mounts the daemon socket and names the container,
# so they run in the du job (and in CI); elsewhere set MOCK_RU_CONTAINER or they skip.
needs_ru_injection = pytest.mark.skipif(
    not (MOCK_RU_CONTAINER and shutil.which("docker")),
    reason="notification injection needs docker access to the mock RU container (set MOCK_RU_CONTAINER)",
)


@pytest.fixture(scope="session")
def inject_ru_notification():
    """Return a callable that makes the mock RU emit a NETCONF notification.

    Runs `sysrepocfg --notification` inside the mock RU container; only usable
    where docker can reach it (see needs_ru_injection).
    """

    def _inject(payload_xml: str) -> None:
        subprocess.run(
            ["docker", "exec", "-i", MOCK_RU_CONTAINER, "sysrepocfg", "--notification", "--format=xml"],
            input=payload_xml.encode(),
            check=True,
            capture_output=True,
        )

    return _inject


@pytest.fixture()
def fresh_ru_manager():
    """A dedicated function-scoped NETCONF session to the mock RU.

    create-subscription puts a session into notification mode, so subscription
    tests must never share the session-scoped managers.
    """
    conn = _connect_ssh(os.getenv("MOCK_RU_HOST", "ocudu-mock-ru"), int(os.getenv("MOCK_RU_SSH_PORT", "830")))
    yield conn
    try:
        conn.close_session()
    except Exception:  # noqa: BLE001 - the session may already be gone
        pass

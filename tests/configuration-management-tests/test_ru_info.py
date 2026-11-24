# SPDX-FileCopyrightText: Copyright (C) 2021-2026 Software Radio Systems Limited
# SPDX-FileCopyrightText: Copyright (C) 2026 OCUDU contributors
# SPDX-License-Identifier: BSD-3-Clause-Open-MPI

"""Retrieval of O-RU information (O-RAN WG4 M-plane specification, clause 15.1).

RuConfig.get_ru_info reads the O-RU's ietf-hardware component (with the
o-ran-hardware product-code), the o-ran-operations declarations and
operational state, and the o-ran-sync sync-state. All of them are config
false, so every read must be an operational <get>.
"""

from types import SimpleNamespace

from pytest import mark

_REPLY = '<rpc-reply xmlns="urn:ietf:params:xml:ns:netconf:base:1.0"><data>{}</data></rpc-reply>'

_HARDWARE = """
<hardware xmlns="urn:ietf:params:xml:ns:yang:ietf-hardware" xmlns:o-ran-hw="urn:o-ran:hardware:1.0">
  <component><name>chassis</name><class>iana-hardware:chassis</class><mfg-name>Other</mfg-name></component>
  <component>
    <name>ru-module</name>
    <class>o-ran-hw:O-RAN-RADIO</class>
    <software-rev>2.1.0</software-rev>
    <serial-num>FR1918010111</serial-num>
    <mfg-name>VendorA</mfg-name>
    <model-name>ORUAA100</model-name>
    <o-ran-hw:product-code>ORUAA100-P</o-ran-hw:product-code>
  </component>
</hardware>
"""

_OPERATIONS = """
<operational-info xmlns="urn:o-ran:operations:1.0">
  <declarations>
    <ru-instance-id>VendorA_ORUAA100_FR1918010111</ru-instance-id>
    <supported-mplane-version>22.0.0</supported-mplane-version>
    <supported-cusplane-version>19.0.0</supported-cusplane-version>
    <supported-header-mechanism><protocol>ECPRI</protocol><protocol-version>1.0</protocol-version>
    </supported-header-mechanism>
  </declarations>
  <operational-state>
    <restart-cause>SUPERVISION-WATCHDOG</restart-cause>
    <restart-datetime>2026-10-30T12:15:41Z</restart-datetime>
  </operational-state>
</operational-info>
"""

_SYNC = '<sync xmlns="urn:o-ran:sync:1.0"><sync-status><sync-state>LOCKED</sync-state></sync-status></sync>'


class _RuManager:
    """Stub manager answering each operational <get> by the filter's namespace."""

    server_capabilities = ()

    def __init__(self, replies):
        self.replies = replies

    def get(self, filter=None, with_defaults=None):  # noqa: A002 - ncclient signature
        body = next((xml for namespace, xml in self.replies.items() if namespace in filter[1]), "")
        return SimpleNamespace(xml=_REPLY.format(body))

    def get_config(self, source=None, filter=None, with_defaults=None):  # noqa: A002
        raise AssertionError("O-RU information is config false: it must be read with <get>")


@mark.timeout(60)
def test_ru_info_reads_the_clause_15_1_leaves(o1_adapter_src):
    """The O-RU is the component with the product-code, not the first one."""
    from ru_config import RuConfig

    _ = o1_adapter_src
    manager = _RuManager({"ietf-hardware": _HARDWARE, "urn:o-ran:operations": _OPERATIONS, "urn:o-ran:sync": _SYNC})
    assert RuConfig(manager, "running").get_ru_info() == {
        "mfg_name": "VendorA",
        "model_name": "ORUAA100",
        "serial_num": "FR1918010111",
        "software_rev": "2.1.0",
        "product_code": "ORUAA100-P",
        "ru_instance_id": "VendorA_ORUAA100_FR1918010111",
        "supported_mplane_version": "22.0.0",
        "supported_cusplane_version": "19.0.0",
        "supported_header_mechanism": [{"protocol": "ECPRI", "protocol_version": "1.0"}],
        "restart_cause": "SUPERVISION-WATCHDOG",
        "restart_datetime": "2026-10-30T12:15:41Z",
        "sync_state": "LOCKED",
    }


@mark.timeout(60)
def test_ru_info_without_data_is_all_none(o1_adapter_src):
    """An O-RU that exposes none of the modules yields None leaves, not a crash."""
    from ru_config import RuConfig

    _ = o1_adapter_src
    info = RuConfig(_RuManager({}), "running").get_ru_info()
    assert info.pop("supported_header_mechanism") == []
    assert set(info.values()) == {None}


@mark.timeout(60)
def test_ru_info_on_sim(ru_config):
    """The sim implements the modules: the read completes with every key present."""
    info = ru_config.get_ru_info(strict=True)
    assert "product_code" in info and "restart_cause" in info and "sync_state" in info


@mark.timeout(60)
def test_ru_info_without_product_code_reports_no_component(o1_adapter_src):
    """Without a product-code no component is the O-RU: the chassis's leaves are not reported as its."""
    from ru_config import RuConfig

    _ = o1_adapter_src
    hardware = _HARDWARE.replace("<o-ran-hw:product-code>ORUAA100-P</o-ran-hw:product-code>", "")
    info = RuConfig(_RuManager({"ietf-hardware": hardware}), "running").get_ru_info()
    assert info["mfg_name"] is None and info["serial_num"] is None


@mark.timeout(60)
def test_ru_info_freerun_has_no_restart_datetime(o1_adapter_src):
    """An O-RU in FREERUN may report an invalid restart-datetime: it is not reported."""
    from ru_config import RuConfig

    _ = o1_adapter_src
    replies = {"urn:o-ran:operations": _OPERATIONS, "urn:o-ran:sync": _SYNC.replace("LOCKED", "FREERUN")}
    info = RuConfig(_RuManager(replies), "running").get_ru_info()
    assert info["restart_cause"] == "SUPERVISION-WATCHDOG"
    assert info["restart_datetime"] is None

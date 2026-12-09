import asyncio
import socket
from datetime import datetime, timedelta, timezone

import pytest
from pysnmp.carrier.asyncio.dgram import udp
from pysnmp.entity import config
from pysnmp.entity.rfc3413 import cmdrsp, context
from pysnmp.hlapi.v3arch import asyncio as hlapi
from pysnmp.proto.rfc1902 import Counter32, Counter64, Gauge32, Integer32, OctetString, TimeTicks
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.adapters.snmp import EXTENDED, IF_TABLE, ORDINARY, SnmpAdapter
from backend.collectors.interface_samples import counter_delta, store_interface_sample
from backend.collectors.snmp import collect_snmp
from backend.database import Base
from backend.models.entities import NetworkInterface, Router, RouterCredentials, TrafficMetric
from backend.security.crypto import encrypt_secret
from backend.services.telemetry import traffic_summaries


def install_interface(engine, enterprise):
    builder = engine.get_mib_builder()
    table, table_row, column, instance = builder.import_symbols(
        "SNMPv2-SMI", "MibTable", "MibTableRow", "MibTableColumn", "MibScalarInstance",
    )
    description, object_id = builder.import_symbols("__SNMPv2-MIB", "sysDescr", "sysObjectID")
    description.syntax = description.syntax.clone("Test firmware")
    object_id.syntax = object_id.syntax.clone(f"1.3.6.1.4.1.{enterprise}.1")
    values = {
        f"{IF_TABLE}.1": Integer32(7),
        ORDINARY["description"]: OctetString("Uplink interface"),
        ORDINARY["status"]: Integer32(1),
        ORDINARY["speed"]: Gauge32(1_000_000_000),
        ORDINARY["input32"]: Counter32(1234),
        ORDINARY["output32"]: Counter32(4321),
        EXTENDED["name"]: OctetString("wan0"),
        EXTENDED["input64"]: Counter64(5_000_000_000),
        EXTENDED["output64"]: Counter64(4_500_000_000),
        EXTENDED["discontinuity"]: TimeTicks(0),
    }
    for index, prefix in enumerate((IF_TABLE, EXTENDED["name"].rsplit(".", 1)[0])):
        base = tuple(map(int, prefix.split(".")))
        builder.export_symbols("NETSCOPE-TEST", **{f"table{index}": table(base[:-1]), f"row{index}": table_row(base)})
    for index, (oid, value) in enumerate(values.items()):
        base = tuple(map(int, oid.split(".")))
        builder.export_symbols("NETSCOPE-TEST", **{
            f"column{index}": column(base, value).setMaxAccess("read-only"),
            f"port{index}": instance(base, (7,), value),
        })


@pytest.mark.filterwarnings("ignore:isFixedLength is deprecated:DeprecationWarning")
@pytest.mark.parametrize(("version", "enterprise", "manufacturer"), [
    ("v1", 171, "D-Link"), ("v2c", 11863, "TP-Link"), ("v3", 171, "D-Link"),
])
def test_snmp_protocol_reads_a_loopback_agent(monkeypatch, version, enterprise, manufacturer):
    async def exercise():
        engine = hlapi.SnmpEngine()
        wire = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        wire.bind(("127.0.0.1", 0))
        port = wire.getsockname()[1]
        config.add_transport(engine, udp.DOMAIN_NAME, udp.UdpTransport().open_server_mode(sock=wire))
        config.add_v1_system(engine, "test", "read-only-test")
        config.add_vacm_user(engine, 1, "test", "noAuthNoPriv", (1, 3, 6, 1, 2, 1))
        config.add_vacm_user(engine, 2, "test", "noAuthNoPriv", (1, 3, 6, 1, 2, 1))
        config.add_v3_user(engine, "monitor", hlapi.usmHMACSHAAuthProtocol, "auth-test-key",
                           hlapi.usmAesCfb128Protocol, "privacy-test-key")
        config.add_vacm_user(engine, 3, "monitor", "authPriv", (1, 3, 6, 1, 2, 1))
        install_interface(engine, enterprise)
        agent = context.SnmpContext(engine)
        cmdrsp.GetCommandResponder(engine, agent)
        cmdrsp.NextCommandResponder(engine, agent)
        cmdrsp.BulkCommandResponder(engine, agent)
        create = hlapi.UdpTransportTarget.create

        async def local_transport(address, **options):
            return await create((address[0], port), **options)

        monkeypatch.setattr(hlapi.UdpTransportTarget, "create", local_transport)
        adapter = SnmpAdapter("127.0.0.1", {
            "snmp_version": version, "snmp_community": "read-only-test",
            "snmp_user": "monitor", "snmp_auth_key": "auth-test-key", "snmp_privacy_key": "privacy-test-key",
            "snmp_use_privacy": True,
        })
        try:
            result = await adapter.connect()
            assert result.supported, result.reason
            assert result.data["manufacturer"] == manufacturer
            interfaces = await adapter.get_interfaces()
            assert interfaces.supported, interfaces.reason
            row = interfaces.data[0]
            assert row["index"] == 7 and row["status"] == "up"
            assert row["input"] == ((1234, 32) if version == "v1" else (5_000_000_000, 64))
            assert row["name"] == ("Uplink interface" if version == "v1" else "wan0")
            if version == "v2c":
                database = create_engine("sqlite://")
                try:
                    Base.metadata.create_all(database)
                    with Session(database) as db:
                        router = Router(
                            name="Test router", host="127.0.0.1", protocol="snmp",
                            snmp_options={"snmp_wan": "wan0"},
                            credentials=RouterCredentials(snmp_version="v2c", snmp_community_encrypted=encrypt_secret("read-only-test")),
                        )
                        db.add(router)
                        db.commit()
                        assert await collect_snmp(db, router)
                        db.commit()
                        assert router.manufacturer == "TP-Link"
                        assert router.capabilities["snmp_wan_status"] == "Link up"
                        assert db.scalar(select(NetworkInterface)).name == "wan0"
                        assert db.scalar(select(TrafficMetric)).interface_name == "WAN"
                finally:
                    database.dispose()
        finally:
            await adapter.disconnect()
            engine.close_dispatcher()

    asyncio.run(exercise())


def test_snmp_counter_wrap_ambiguity_and_reset():
    assert counter_delta([2**32 - 10, 32], (20, 32), 2, 100_000_000) == 30
    assert counter_delta([20, 32], (80, 32), 60, 1_000_000_000) is None
    assert counter_delta([20, 64], (1, 64), 2, 100_000_000) is None
    assert counter_delta([20, 32], (100, 64), 2, 100_000_000) is None
    assert counter_delta([20, 32], (80, 32), 30, 1_000_000_000) == 60


def test_snmp_counter_origins_do_not_mix_traffic():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        router = Router(name="Fixture", host="192.0.2.1", protocol="snmp")
        db.add(router)
        db.flush()
        row = NetworkInterface(router_id=router.id, name="wan0")
        db.add(row)
        now = datetime.now(timezone.utc)
        sample = {"index": 7, "name": "wan0", "description": None, "status": "up", "speed_bps": 1000000000,
                  "discontinuity": 0, "input": (2**32 - 10, 32), "output": None}
        db.add(TrafficMetric(router_id=router.id, interface_name="WAN",
                             recorded_at=now - timedelta(seconds=3), total_download_bytes=900))
        store_interface_sample(db, row, sample, 5000, now, "WAN", source="snmp")
        store_interface_sample(db, row, {**sample, "input": (20, 32)}, 5200, now + timedelta(seconds=2), "WAN", source="snmp")
        store_interface_sample(db, row, {**sample, "input": (40, 32)}, 5, now + timedelta(seconds=4), "WAN", source="snmp")
        db.commit()
        samples = db.scalars(select(TrafficMetric).order_by(TrafficMetric.recorded_at)).all()
        assert [point.download_bps for point in samples] == [None, None, 120, None]
        assert samples[-1].counter_origin != samples[-2].counter_origin
        wan, _ = traffic_summaries(db, router.id, None)
        assert wan["download_bytes"] == 30

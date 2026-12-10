import base64
import datetime

import pytest
from fastapi.testclient import TestClient

from swarmit.testbed.controller import ControllerSettings
from swarmit.testbed.protocol import StatusType
from swarmit.testbed.webserver import api, init_api, mount_frontend
from swarmit.tests.utils import (
    MarilibSerialAdapterMock,
    SwarmitNode,
)


def public_key_not_found():
    raise FileNotFoundError("public.pem not found")


@pytest.fixture
def client(monkeypatch, tmp_path, capsys):
    def fake_jwt_encode(*args, **kwargs):
        return "FAKE_TOKEN"

    def fake_jwt_decode(*args, **kwargs):
        return {"user": "ok"}

    monkeypatch.setattr("swarmit.testbed.controller.COMMAND_TIMEOUT", 0.3)
    monkeypatch.setattr("swarmit.testbed.controller.INACTIVE_TIMEOUT", 0.3)
    monkeypatch.setattr("swarmit.testbed.controller.STATUS_TIMEOUT", 0.3)
    monkeypatch.setattr(
        "swarmit.testbed.controller.COMMAND_ATTEMPT_DELAY", 0.3
    )
    monkeypatch.setattr(
        "swarmit.testbed.webserver.jwt.encode", fake_jwt_encode
    )
    monkeypatch.setattr(
        "swarmit.testbed.webserver.jwt.decode", fake_jwt_decode
    )
    monkeypatch.setattr(
        "swarmit.testbed.adapter.MarilibSerialAdapter",
        MarilibSerialAdapterMock,
    )
    monkeypatch.setattr("swarmit.testbed.webserver.DATA_DIR", f"{tmp_path}")
    monkeypatch.setattr(
        "swarmit.testbed.webserver.API_DB_URL",
        f"sqlite:///{tmp_path}/database.db",
    )

    public_key_path = tmp_path / "public.pem"
    private_key_path = tmp_path / "private.pem"
    public_key_path.write_text("PUBLIC_KEY")
    private_key_path.write_text("PRIVATE_KEY")

    controller = init_api(
        api,
        ControllerSettings(
            network_id=999, adapter="edge", adapter_wait_timeout=0.1
        ),
    )
    mount_frontend(api)
    capsys.readouterr()  # clear init_api output

    test_adapter = controller.interface.mari.serial_interface
    node1 = SwarmitNode(address=0x01, adapter=test_adapter)
    node2 = SwarmitNode(address=0x02, adapter=test_adapter)
    node3 = SwarmitNode(
        address=0x03, status=StatusType.Running, adapter=test_adapter
    )
    nodes = [node1, node2, node3]
    for node in nodes:
        test_adapter.add_node(node)

    with TestClient(api) as c:
        yield c


def test_status_endpoint(client):
    res = client.get("/status")
    assert res.status_code == 200
    assert "response" in res.json()


def test_settings_endpoint(client):
    res = client.get("/settings")
    assert res.status_code == 200
    assert res.json() == {
        "network_id": 999,
        "areas": [{"x": 0, "y": 0, "w": 2000, "h": 2000}],
        "reference_points": [],
        "auth_mode": "jwt",
    }


def test_start_endpoint(client):
    res = client.post(
        "/start",
        json={"devices": "00000002"},
        headers={"Authorization": "Bearer FAKE_TOKEN"},
    )
    assert res.status_code == 200
    assert res.json() == {"response": "done"}


def test_start_no_public_key(client, monkeypatch):
    monkeypatch.setattr(
        "swarmit.testbed.webserver.get_public_key", public_key_not_found
    )
    res = client.post(
        "/start",
        json={"devices": "00000002"},
        headers={"Authorization": "Bearer FAKE_TOKEN"},
    )
    assert res.status_code == 500
    assert "public.pem not found" in res.json()["detail"]


def test_start_token_expired(client, monkeypatch):
    import jwt

    def token_expired(*args, **kwargs):
        raise jwt.ExpiredSignatureError("Token has expired")

    monkeypatch.setattr("swarmit.testbed.webserver.jwt.decode", token_expired)
    res = client.post(
        "/start",
        json={"devices": "00000002"},
        headers={"Authorization": "Bearer FAKE_TOKEN"},
    )
    assert res.status_code == 401
    assert res.json()["detail"] == "Token expired"


def test_start_token_invalid(client, monkeypatch):
    import jwt

    def token_invalid(*args, **kwargs):
        raise jwt.InvalidTokenError("Invalid token")

    monkeypatch.setattr("swarmit.testbed.webserver.jwt.decode", token_invalid)
    res = client.post(
        "/start",
        json={"devices": "00000002"},
        headers={"Authorization": "Bearer FAKE_TOKEN"},
    )
    assert res.status_code == 401
    assert res.json()["detail"] == "Invalid token"


def test_start_devices_none(client):
    """A null device list starts the whole fleet.

    Asserted on the payloads that went out rather than on captured stdout:
    the HTTP route has no terminal, and the command no longer renders one.
    """
    controller = client.app.state.controller

    res = client.post(
        "/start",
        json={"devices": None},
        headers={"Authorization": "Bearer FAKE_TOKEN"},
    )

    assert res.status_code == 200
    assert res.json() == {"response": "done"}
    assert [n.status for n in controller.status_data.values()] == [
        StatusType.Running
    ] * 3


def test_start_devices_not_string(client):
    res = client.post(
        "/start",
        json={"devices": 12345},
        headers={"Authorization": "Bearer FAKE_TOKEN"},
    )
    assert res.status_code == 422
    assert (
        res.json()["detail"][0]['msg']
        == "Value error, devices must be a string or list of strings"
    )


def test_start_devices_not_list_of_strings(client):
    res = client.post(
        "/start",
        json={"devices": [123, "456"]},
        headers={"Authorization": "Bearer FAKE_TOKEN"},
    )
    assert res.status_code == 422
    assert (
        res.json()["detail"][0]['msg']
        == "Value error, devices must be a list of strings"
    )


def test_stop_endpoint(client):
    res = client.post(
        "/stop",
        json={"devices": ["00000003"]},
        headers={"Authorization": "Bearer FAKE_TOKEN"},
    )
    assert res.status_code == 200
    assert res.json() == {"response": "done"}


def test_stop_no_public_key(client, monkeypatch):
    monkeypatch.setattr(
        "swarmit.testbed.webserver.get_public_key", public_key_not_found
    )
    res = client.post(
        "/stop",
        json={"devices": "00000003"},
        headers={"Authorization": "Bearer FAKE_TOKEN"},
    )
    assert res.status_code == 500
    assert "public.pem not found" in res.json()["detail"]


def test_flash_firmware_success(client):
    fw = base64.b64encode(b"hello").decode()
    res = client.post(
        "/flash",
        json={"firmware_b64": fw, "devices": ["00000001"]},
        headers={"Authorization": "Bearer FAKE_TOKEN"},
    )
    assert res.status_code == 200
    assert res.json() == {"response": "success"}


def test_flash_no_public_key(client, monkeypatch):
    monkeypatch.setattr(
        "swarmit.testbed.webserver.get_public_key", public_key_not_found
    )
    fw = base64.b64encode(b"hello").decode()
    res = client.post(
        "/flash",
        json={"firmware_b64": fw, "devices": ["00000001"]},
        headers={"Authorization": "Bearer FAKE_TOKEN"},
    )
    assert res.status_code == 500
    assert "public.pem not found" in res.json()["detail"]


def test_flash_firmware_invalid_base64(client):
    res = client.post(
        "/flash",
        json={"firmware_b64": "***notbase64***"},
        headers={"Authorization": "Bearer FAKE_TOKEN"},
    )
    assert res.status_code == 400
    assert "invalid firmware encoding" in res.json()["detail"]


def test_flash_when_device_not_ready(client):
    fw = base64.b64encode(b"abc").decode()
    res = client.post(
        "/flash",
        json={"firmware_b64": fw, "devices": ["00000003"]},
        headers={"Authorization": "Bearer FAKE_TOKEN"},
    )
    assert res.status_code == 400
    assert res.json()["detail"] == "no ready devices to flash"


def test_flash_missing_start_ota(client, monkeypatch):
    def fake_start_ota(
        self, fw, devices=None, image_name="", image_version=""
    ):
        return {"missed": ["00000001"], "acked": []}

    monkeypatch.setattr(
        "swarmit.testbed.controller.Controller.start_ota", fake_start_ota
    )

    fw = base64.b64encode(b"abc").decode()
    res = client.post(
        "/flash",
        json={"firmware_b64": fw, "devices": ["00000001"]},
        headers={"Authorization": "Bearer FAKE_TOKEN"},
    )
    assert res.status_code == 400
    assert "acknowledgments are missing" in res.json()["detail"]


def test_flash_transfer_failed(client, monkeypatch):
    from swarmit.testbed.controller import TransferDataStatus

    def fake_transfer(self, fw, devices=None):
        return {
            "00000001": TransferDataStatus(success=False),
        }

    monkeypatch.setattr(
        "swarmit.testbed.controller.Controller.transfer", fake_transfer
    )

    fw = base64.b64encode(b"abc").decode()
    res = client.post(
        "/flash",
        json={"firmware_b64": fw, "devices": ["00000001"]},
        headers={"Authorization": "Bearer FAKE_TOKEN"},
    )
    assert res.status_code == 400
    assert res.json()["detail"] == "transfer failed"


def test_issue_jwt(client):
    start_time = (
        datetime.datetime.now(datetime.timezone.utc)
        + datetime.timedelta(minutes=10)
    ).isoformat()
    res = client.post("/issue_jwt", json={"start": start_time})
    assert res.status_code == 200
    assert "data" in res.json()
    assert res.json()["data"] == "FAKE_TOKEN"

    res = client.get("/records")
    assert res.status_code == 200
    assert len(res.json()) == 1


def test_issue_same_jwt_twice(client):
    start_time = (
        datetime.datetime.now(datetime.timezone.utc)
        + datetime.timedelta(minutes=10)
    ).isoformat()
    res = client.post("/issue_jwt", json={"start": start_time})
    assert res.status_code == 200
    assert "data" in res.json()
    assert res.json()["data"] == "FAKE_TOKEN"

    res = client.post("/issue_jwt", json={"start": start_time})
    assert res.status_code == 400
    assert res.json()["detail"] == "Timeslot already full"


def test_issue_jwt_no_private_key(client, monkeypatch):
    def private_key_not_found():
        raise FileNotFoundError("private.pem not found")

    monkeypatch.setattr(
        "swarmit.testbed.webserver.get_private_key", private_key_not_found
    )
    res = client.post("/issue_jwt", json={"start": "2024-01-01T00:00:00Z"})
    assert res.status_code == 500
    assert "private.pem not found" in res.json()["detail"]


def test_issue_jwt_invalid_format(client):
    res = client.post("/issue_jwt", json={"start": "BAD_FORMAT"})
    assert res.status_code == 400
    assert "Invalid 'start' time format" in res.json()["detail"]


def test_public_key_success(client):
    res = client.get("/public_key")
    assert res.status_code == 200
    assert "data" in res.json()
    assert res.json()["data"] == "PUBLIC_KEY"


def test_public_key_not_found(client, monkeypatch):
    monkeypatch.setattr(
        "swarmit.testbed.webserver.get_public_key", public_key_not_found
    )
    res = client.get("/public_key")
    assert res.status_code == 500
    assert "public.pem not found" in res.json()["detail"]


def test_frontend_not_exists(client, capsys, monkeypatch):
    monkeypatch.setattr("os.path.isdir", lambda path: False)
    mount_frontend(client.app)
    assert "Warning: dashboard directory not found" in capsys.readouterr().out


def test_events_snapshot_drops_the_device_info_wire_bytes():
    """310 hex characters per device, twice a second, that nothing reads.

    `/status` keeps them because `info --raw` reads that route once per
    invocation; the stream cannot afford them.
    """
    from swarmit.testbed.controller import DeviceInfo, NodeStatus
    from swarmit.testbed.webserver import _serialise_node

    node = NodeStatus(info=DeviceInfo(info_gen=3, raw="8f01" * 77))

    streamed = _serialise_node(node, include_device_info_raw=False)
    assert streamed["info"]["raw"] == ""
    # Everything else survives - only the hex blob is dropped.
    assert streamed["info"]["info_gen"] == 3

    fetched = _serialise_node(node)
    assert fetched["info"]["raw"] == "8f01" * 77


def test_serialise_node_tolerates_a_device_that_never_answered():
    from swarmit.testbed.controller import NodeStatus
    from swarmit.testbed.webserver import _serialise_node

    out = _serialise_node(NodeStatus(), include_device_info_raw=False)
    assert out["info"] is None


def test_serialise_node_carries_the_display_strings_the_cli_renders():
    """An HTTP client should not have to reimplement swarmit's vocabulary.

    `lh2_summary` is the one that forces this: it is a property, so `asdict`
    drops it and a client can only rebuild it by copying the flag bits and the
    wording, which then drifts the next time either changes.
    """
    from swarmit.testbed.controller import (
        DeviceInfo,
        NodeStatus,
        format_reset_cause,
    )
    from swarmit.testbed.webserver import _serialise_node

    node = NodeStatus(
        reset_reason=1 << 25,  # watchdog1 = a commanded stop
        info=DeviceInfo(
            lh2_station_mask=0b11,
            lh2_flags=0b11,  # valid + from flash
            image_state=0,
            image_result=1,
        ),
    )
    out = _serialise_node(node)

    assert out["reset_cause"] == "stopped" == format_reset_cause(node)
    assert out["fault_name"] == "NoFault"
    assert (
        out["info"]["lh2_summary"]
        == "stations 0, 1 (channels 1, 2; valid, from flash)"
    )
    assert out["info"]["image_state_name"] == "Idle"
    assert out["info"]["image_result_name"] == "Success"
    # The raw fields stay: the strings are additive, not a replacement.
    assert out["reset_reason"] == 1 << 25
    assert out["info"]["lh2_flags"] == 0b11


def test_serialise_node_falls_back_to_the_raw_value_for_an_unknown_enum():
    """A device running ahead of the host must not 500 the status route."""
    from swarmit.testbed.controller import DeviceInfo, NodeStatus
    from swarmit.testbed.webserver import _serialise_node

    out = _serialise_node(NodeStatus(info=DeviceInfo(image_result=99)))

    assert out["info"]["image_result_name"] == "99"


def test_autostart_endpoint(client):
    res = client.post(
        "/autostart",
        json={"policy": "power-on", "devices": "00000001"},
        headers={"Authorization": "Bearer FAKE_TOKEN"},
    )
    assert res.status_code == 200
    assert res.json() == {"response": "done"}


def test_autostart_endpoint_refuses_an_unknown_policy(client):
    res = client.post(
        "/autostart",
        json={"policy": "always"},
        headers={"Authorization": "Bearer FAKE_TOKEN"},
    )
    assert res.status_code == 400

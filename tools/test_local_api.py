"""Disposable Linux integration tests; never connect to a physical hub."""
import hashlib
import http.client
import json
import os
from pathlib import Path
import signal
import socket
import struct
import subprocess
import tempfile
import threading
import time
import fcntl

ROOT = Path(__file__).resolve().parents[1]

def check_resources(request, cookie, csrf, resources):
    devices_path = resources / "DeviceList.json"
    protocols_path = resources / "ProtocolList.json"
    stock_command = {"Id-": 40, "Name": "Old", "KeyCode": "original", "Raw": None,
                     "ProtocolId": 20, "StockExtension": {"keep": [1, "quoted\\\" value"]}}
    target = {"Device": {"Id-": 12, "Name": "Stock", "Manufacturer": "LG", "Model": "C5",
                         "DeviceTypeDisplayName": "Television", "StockField": {"keep": True}},
              "Commands": [stock_command], "DeviceFeatures": [{"keep": True}]}
    neighbor = {"Device": {"Id-": 123, "Name": "Other", "Manufacturer": "LG", "Model": "Other",
                           "DeviceTypeDisplayName": "Television"},
                "Commands": [{"Id-": 400, "Name": "Other"}]}
    fixture = {"UnknownTopLevel": {"keep": "Device and Commands are not delimiters"}, "DevicesWithFeatures": [neighbor, target]}
    devices_path.write_text(json.dumps(fixture, indent=2))
    protocols_path.write_text(json.dumps({"Metadata": {"keep": True}, "Protocols": [{"Id-": 20, "Name": "Other"}]}, indent=2))

    def mutate(path, **body):
        revision = request("configuration", cookie=cookie)[1]["revision"]
        return request(path, dict(body, revision=revision), cookie, csrf)

    def saved():
        return json.loads(devices_path.read_text())

    def command(**values):
        return mutate("commands/save", deviceId="12", **values)

    result = request("devices", cookie=cookie)[1]
    assert result["deviceCount"] == 2 and result["totalCommandCount"] == 2
    assert {item["id"] for item in result["devices"]} == {"12", "123"}
    assert mutate("devices", action="update", deviceId="12", name="Renamed", manufacturer="LG", model="C5", type="Television")[0] == 200
    current = saved()
    assert current["DevicesWithFeatures"][0] == neighbor, "ID 12 must not match 123"
    assert current["DevicesWithFeatures"][1]["Device"]["StockField"] == {"keep": True}
    assert current["UnknownTopLevel"] == fixture["UnknownTopLevel"]
    assert command(oldName="Old", name="Off", mode="nec", protocol="2", nec="20DFA35C")[0] == 200
    current = saved()
    updated = current["DevicesWithFeatures"][1]["Commands"][0]
    assert updated["Id-"] == 40 and updated["StockExtension"] == stock_command["StockExtension"]
    assert updated["ProtocolId"] == 2
    protocols = json.loads(protocols_path.read_text())
    assert sorted(p["Id-"] for p in protocols["Protocols"]) == [2, 20], "protocol 20 must not satisfy protocol 2"
    assert protocols["Metadata"] == {"keep": True}
    assert command(name="Off", mode="raw", raw="F9470P100S100P100S100")[0] == 400
    assert mutate("commands/import", deviceId="12", payload="Off|raw|F9470P100S100P100S100\nNew|raw|F9470P100S100P100S100\nNew|raw|F9470P100S100P100S100")[0] == 200
    commands = saved()["DevicesWithFeatures"][1]["Commands"]
    assert [c["Name"] for c in commands] == ["Off", "New"]
    assert commands[1]["Id-"] > 400
    before = devices_path.read_bytes()
    assert command(oldName="Off", name="New", mode="nec", nec="20DF10EF")[0] == 400
    assert devices_path.read_bytes() == before
    assert command(action="delete", name="Off")[0] == 200
    assert [c["Name"] for c in saved()["DevicesWithFeatures"][1]["Commands"]] == ["New"]

    # Escapes, whitespace, reordered fields and unknown nested values survive a rewrite.
    current = saved()
    current["DevicesWithFeatures"][1]["Commands"][0]["Name"] = 'Quoted "name" \\ path'
    current["DevicesWithFeatures"][1]["Commands"][0]["StockExtension"] = {"keep": [1, 2]}
    devices_path.write_text(json.dumps(current, indent=4, sort_keys=True))
    inventory = request("devices", cookie=cookie)[1]
    assert inventory["devices"][1]["commands"][0]["name"] == 'Quoted "name" \\ path'
    assert mutate("devices", action="update", deviceId="12", name="TV", manufacturer="LG", model="C5", type="Television")[0] == 200
    assert saved()["DevicesWithFeatures"][1]["Commands"] == current["DevicesWithFeatures"][1]["Commands"]

    # Invalid resource files are rejected without silently starting a replacement configuration.
    for invalid in ['{"DevicesWithFeatures":[],"DevicesWithFeatures":[]}', '{"DevicesWithFeatures":{}}', '{broken']:
        devices_path.write_text(invalid)
        assert request("devices", cookie=cookie)[1]["ok"] is False
        assert mutate("devices", action="create", transport="ir", name="New", manufacturer="LG", model="C5", type="Television")[0] == 400
        assert devices_path.read_text() == invalid

    current["DevicesWithFeatures"][1]["Commands"] = [{"Id-": n+1, "Name": f"C{n}"} for n in range(2048)]
    devices_path.write_text(json.dumps(current))
    before = devices_path.read_bytes()
    assert command(name="Too many", mode="raw", raw="F9470P100S100P100S100")[0] == 400
    assert devices_path.read_bytes() == before
    # A near-limit file must not grow past the resource budget on write.
    current["DevicesWithFeatures"][1]["Commands"] = []
    raw = json.dumps(current)
    current["Padding"] = "x" * (2 * 1024 * 1024 - len(raw) - 64)
    devices_path.write_text(json.dumps(current))
    assert devices_path.stat().st_size < 2 * 1024 * 1024
    before = devices_path.read_bytes()
    assert command(name="Too large", mode="raw", raw="F9470P100S100P100S100")[0] == 400
    assert devices_path.read_bytes() == before
    devices_path.write_text(json.dumps(fixture))
    assert mutate("devices", action="delete", deviceId="12")[0] == 200
    assert saved()["DevicesWithFeatures"] == [neighbor]
    assert mutate("devices", action="create", transport="bluetooth", name="Keyboard", type="btkeyboard", bdaddr="01:23:45:67:89:AB")[0] == 200
    bt_id = request("bluetooth/devices", cookie=cookie)[1]["devices"][0]["id"]
    script = 'TEXT "quoted" \\ path\nKEY ENTER'
    assert mutate("commands/save", transport="bluetooth", deviceId=bt_id, name="Text", script=script, delayMs=50)[0] == 200
    bt = request("bluetooth/devices", cookie=cookie)[1]["devices"][0]
    assert bt["commands"] == [{"name": "Text", "script": script, "delayMs": 50}]
    assert mutate("devices", action="delete", transport="bluetooth", deviceId=bt_id)[0] == 200
    assert request("bluetooth/devices", cookie=cookie)[1]["devices"] == []
    # Guided setup is one recoverable transaction, not three independent writes.
    before = saved()
    setup = dict(action="create-profile", transport="ir", name="Receiver", manufacturer="Pioneer", model="VSX-LX52", type="Audio",
                 source="Pioneer/VSX-52.ir", payload="VOL+|raw|F9470P100S100P100S100\nVOL-|raw|F9470P100S100P100S100",
                 layout=[{"slot": "volumeup", "label": "Volume up", "command": "VOL+"}])
    for invalid in [dict(payload="broken"), dict(payload=setup["payload"]+"\nVOL+|raw|F9470P100S100P100S100"),
                    dict(layout=[{"slot": "volumeup", "command": "missing"}])]:
        config_before = request("configuration", cookie=cookie)[1]
        assert mutate("devices", **dict(setup, **invalid))[0] == 400
        assert saved() == before, "failed setup left an empty or partial device"
        assert request("configuration", cookie=cookie)[1] == config_before
    status, created, _ = mutate("devices", **setup)
    assert status == 200, created
    new_id = created["deviceId"]
    config = request("configuration", cookie=cookie)[1]
    assert config["layouts"][new_id] == setup["layout"]
    assert config["deviceSetup"][new_id] == {"status": "untested", "source": setup["source"], "testedCommand": ""}
    assert saved()["DevicesWithFeatures"][:-1] == before["DevicesWithFeatures"]
    assert len(saved()["DevicesWithFeatures"][-1]["Commands"]) == 2
    assert mutate("devices", action="delete", deviceId=new_id)[0] == 200
    assert new_id not in request("configuration", cookie=cookie)[1]["deviceSetup"]
    assert new_id not in request("configuration", cookie=cookie)[1]["layouts"]
    assert saved() == before
    print("Guided setup: atomic device/commands/layout, untested provenance and failed-import rollback passed")
    for invalid in [{"action": "connect", "type": "unknown"}, {"action": "connect", "type": "btkeyboard", "bdaddr": "invalid"}]:
        assert request("bluetooth/pair", invalid, cookie, csrf)[1]["ok"] is False
    print("Stock resources: exact IDs, JSON formatting/escapes, preserved fields, CRUD/import, malformed files and storage limits passed")


def check_ip(request, cookie, csrf, resources):
    """Local listeners record the exact bytes each IP protocol puts on the wire."""
    store = resources / "ip-devices.json"
    sockets = []

    def tcp(reply=b"", port=0):
        listener = socket.socket()
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", port))
        listener.listen(1)
        chunks = []
        def serve():
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            try:
                conn.settimeout(3)
                if reply: conn.sendall(reply)
                while True:
                    data = conn.recv(8192)
                    if not data: break
                    chunks.append(data)
            except OSError:
                pass
            finally:
                conn.close(); listener.close()
        threading.Thread(target=serve, daemon=True).start()
        return listener.getsockname()[1], chunks

    def udp():
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        packets = []
        def serve():
            sock.settimeout(5)
            try:
                while True: packets.append(sock.recvfrom(2048)[0])
            except OSError:
                pass
        threading.Thread(target=serve, daemon=True).start()
        sockets.append(sock)
        return sock.getsockname()[1], packets

    def stalled(parts, gap):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        def serve():
            try:
                conn, _ = listener.accept()
                for part in parts:
                    time.sleep(gap)
                    conn.sendall(part)
                time.sleep(4)
                conn.close()
            except OSError:
                pass
        threading.Thread(target=serve, daemon=True).start()
        sockets.append(listener)
        return listener.getsockname()[1]

    def heard(chunks, expected):
        deadline, data = time.time() + 4, b""
        while time.time() < deadline:
            data = b"".join(chunks)
            if data == expected: return data
            time.sleep(.05)
        raise AssertionError(f"listener heard {data!r}, expected {expected!r}")

    def transcript(chunks, parts):
        deadline = time.time() + 4
        while True:
            text = b"".join(chunks).decode("utf-8", "replace")
            if all(part in text for part in parts): return text
            if time.time() > deadline: raise AssertionError(f"listener heard {text!r}")
            time.sleep(.05)

    def datagram(packets, expected, times=1):
        deadline = time.time() + 4
        while time.time() < deadline:
            if packets.count(expected) >= times: return expected
            time.sleep(.05)
        raise AssertionError(f"udp listener heard {packets!r}")

    def revision():
        return request("configuration", cookie=cookie)[1]["revision"]

    def mutate(path, **body):
        return request(path, dict(body, revision=revision()), cookie, csrf)

    def create(**device):
        status, reply, _ = mutate("devices", action="create", transport="ip", **device)
        assert status == 200, reply
        return reply["deviceId"]

    def save(device_id, name, payload, **extra):
        status, reply = mutate("commands/save", transport="ip", deviceId=device_id, name=name, payload=payload, **extra)[:2]
        assert status == 200, reply

    def sent(device_id, command, **extra):
        status, op, _ = request("commands/send", dict(deviceId=device_id, command=command, transport="ip", **extra), cookie, csrf)
        assert status == 202, op
        started = time.time()
        for _ in range(120):
            result = request("operations?id=" + op["id"], cookie=cookie)[1]
            if result["state"] in ("completed", "failed"):
                assert time.time() - started < 4, "an ip command must not block the worker"
                return result
            time.sleep(.05)
        raise AssertionError("ip operation did not finish")

    def listed(who):
        return request("ip/devices", cookie=who)[1]

    def entry(who, device_id):
        found = [item for item in listed(who)["devices"] if item["id"] == device_id]
        assert len(found) == 1, listed(who)
        return found[0]

    # Two devices created back to back get distinct ids that safe_bt_store_id still accepts.
    pair = [create(name="Alpha", protocol="denon", host="127.0.0.1"), create(name="Beta", protocol="denon", host="127.0.0.1")]
    assert (store.stat().st_mode & 0o777) == 0o600, oct(store.stat().st_mode)
    assert len(set(pair)) == 2, pair
    assert all(0 < len(item) <= 36 for item in pair), pair
    for device_id in pair:
        assert mutate("devices", action="delete", transport="ip", deviceId=device_id)[0] == 200

    # Denon uses telnet on port 23 and the iPhone form on every other port.
    telnet, telnet_bytes = tcp(port=23)
    receiver = create(name="Receiver", protocol="denon", host="127.0.0.1")
    assert entry(cookie, receiver)["port"] == 23 and entry(cookie, receiver)["host"] == "127.0.0.1"
    save(receiver, "Power on", "PWON")
    assert sent(receiver, "Power on")["state"] == "completed"
    assert heard(telnet_bytes, b"PWON\r")

    port, wire = tcp(reply=b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")
    streamer = create(name="Streamer", protocol="denon", host="127.0.0.1", port=port)
    save(streamer, "Zone", "PW 10 ZONE")
    assert sent(streamer, "Zone")["state"] == "completed"
    transcript(wire, ["GET /goform/formiPhoneAppDirect.xml?PW%2010%20ZONE HTTP/1.1", f"Host: 127.0.0.1:{port}", "Connection: close"])

    port, wire = tcp()
    amplifier = create(name="Amplifier", protocol="onkyo", host="127.0.0.1", port=port)
    save(amplifier, "Volume up", "MVL20")
    assert sent(amplifier, "Volume up")["state"] == "completed"
    heard(wire, b"ISCP" + struct.pack(">II", 16, 8) + b"\x01\x00\x00\x00" + b"!1MVL20\r")

    port, wire = tcp(reply=b"HTTP/1.1 204 No Content\r\n\r\n")
    player = create(name="Player", protocol="roku", host="127.0.0.1", port=port)
    save(player, "Home", "keypress/Home")
    assert sent(player, "Home")["state"] == "completed"
    transcript(wire, ["POST /keypress/Home HTTP/1.1", f"Host: 127.0.0.1:{port}", "Content-Length: 0", "Connection: close"])

    port, wire = tcp(reply=b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")
    television = create(name="Television", protocol="bravia", host="127.0.0.1", port=port, key="test-psk")
    save(television, "Power", "AAAAAgAAAAE=")
    assert sent(television, "Power")["state"] == "completed"
    head, _, body = transcript(wire, ["POST /sony/IRCC HTTP/1.1", 'SOAPACTION: "urn:schemas-sony-com:service:IRCC:1#X_SendIRCC"',
                                      "X-Auth-PSK: test-psk", "<IRCCCode>AAAAAgAAAAE=</IRCCCode>"]).partition("\r\n\r\n")
    assert "Content-Type: text/xml; charset=UTF-8" in head and f"Content-Length: {len(body)}" in head

    port, packets = udp()
    nas = create(name="NAS", protocol="wol", host="127.0.0.1", port=port, mac="AA:BB:CC:DD:EE:FF")
    save(nas, "Wake", "")
    assert sent(nas, "Wake")["state"] == "completed"
    magic = b"\xff" * 6 + bytes.fromhex("aabbccddeeff") * 16
    datagram(packets, magic, 3)
    assert all(len(packet) == 102 for packet in packets[:3]), packets
    assert create(name="Laptop", protocol="wol", host="127.0.0.1", port=port, mac="aa-bb-cc-dd-ee-ff")

    port, wire = tcp(reply=b"HTTP/1.1 204 No Content\r\n\r\n")
    lamp = create(name="Lamp", protocol="http", host="127.0.0.1", port=port)
    save(lamp, "Set", 'PUT /light\n{"on": true}')
    assert sent(lamp, "Set")["state"] == "completed"
    head, _, body = transcript(wire, ["PUT /light HTTP/1.1", "Content-Type: application/json"]).partition("\r\n\r\n")
    assert head.startswith("PUT /light HTTP/1.1") and body == '{"on": true}'

    port, wire = tcp()
    projector = create(name="Projector", protocol="tcp", host="127.0.0.1", port=port)
    save(projector, "Ping", "POW\\x01\\r\\n")
    assert sent(projector, "Ping")["state"] == "completed"
    heard(wire, b"POW\x01\r\n")

    port, packets = udp()
    speaker = create(name="Speaker", protocol="udp", host="127.0.0.1", port=port)
    save(speaker, "Pulse", "\\x02\\x03\\x04")
    assert sent(speaker, "Pulse")["state"] == "completed"
    datagram(packets, b"\x02\x03\x04")

    # A refused port and a bad status fail the operation instead of hanging it.
    unused = socket.socket()
    unused.bind(("127.0.0.1", 0))
    dead_port = unused.getsockname()[1]
    unused.close()
    dark = create(name="Dark", protocol="tcp", host="127.0.0.1", port=dead_port)
    save(dark, "Missing", "PWON")
    result = sent(dark, "Missing")
    assert result["state"] == "failed" and "Connect" in result["result"]["error"], result
    port, _ = tcp(reply=b"HTTP/1.1 500 Internal Server Error\r\n\r\n")
    broken = create(name="Broken", protocol="roku", host="127.0.0.1", port=port)
    save(broken, "Home", "keypress/Home")
    result = sent(broken, "Home")
    assert result["state"] == "failed" and "HTTP status 500" in result["result"]["error"], result

    # Only private IPv4 literals, real ports, sane payloads and a full MAC are accepted.
    for bad in [{"protocol": "denon", "host": "8.8.8.8"}, {"protocol": "denon", "host": "0.0.0.0"},
                {"protocol": "denon", "host": "receiver.example"}, {"protocol": "carrier", "host": "127.0.0.1"},
                {"protocol": "tcp", "host": "127.0.0.1"}, {"protocol": "tcp", "host": "127.0.0.1", "port": 70000},
                {"protocol": "wol", "host": "127.0.0.1"}, {"protocol": "wol", "host": "127.0.0.1", "mac": "aa:bb:cc:dd:ee"},
                {"protocol": "denon", "host": "172.32.0.1"},
                {"protocol": "roku", "host": "127.0.0.1", "key": "k" * 129}]:
        assert mutate("devices", action="create", transport="ip", name="Rejected", **bad)[0] == 400, bad
    for address in ["10.0.0.1", "172.16.0.1", "192.168.1.10", "169.254.1.1"]:
        lan = create(name="LAN " + address, protocol="tcp", host=address, port=4242)
        assert entry(cookie, lan)["host"] == address
        assert mutate("devices", action="delete", transport="ip", deviceId=lan)[0] == 200
    assert mutate("commands/save", transport="ip", deviceId=receiver, name="N" * 128, payload="PWON")[0] == 400
    assert mutate("commands/save", transport="ip", deviceId=receiver, name="N" * 127, payload="PWON")[0] == 200
    assert mutate("commands/save", transport="ip", deviceId=receiver, action="delete", name="N" * 127)[0] == 200
    stub = create(name="Stub", protocol="tcp", host="127.0.0.1", port=4242)
    save(stub, "Cut", "PW\\x")
    result = sent(stub, "Cut")
    assert result["state"] == "failed" and "escape" in result["result"]["error"], result
    assert mutate("commands/save", transport="ip", deviceId=receiver, name="Huge", payload="P" * 513)[0] == 400
    assert mutate("commands/save", transport="ip", deviceId=receiver, name="Control", payload="PW\x01ON")[0] == 400
    assert mutate("commands/save", transport="ip", deviceId=receiver, name="Folded", payload="PWON\r\nPWON")[0] == 400
    assert mutate("commands/save", transport="ip", deviceId=player, name="Spaced", payload="keypress home")[0] == 400
    assert mutate("commands/save", transport="ip", deviceId=receiver, name="Power on", payload="PWGOOD")[0] == 400
    assert request("commands/send", {"deviceId": lamp, "command": "Set", "transport": "ip", "mode": "hold"}, cookie, csrf)[0] == 400
    assert request("commands/send", {"deviceId": lamp, "command": "Set", "transport": "zigbee"}, cookie, csrf)[0] == 400

    # A server that dribbles its status line cannot stretch the operation past its budget.
    idle = create(name="Idle", protocol="roku", host="127.0.0.1", port=stalled([b"H", b"T", b"T", b"P"], 2.0))
    save(idle, "Home", "keypress/Home")
    started = time.time()
    result = sent(idle, "Home")
    assert result["state"] == "failed" and "HTTP status 0" in result["result"]["error"], result
    assert time.time() - started < 4, f"a dribbling server stalled the worker {time.time() - started:.1f}s"

    # The worker does not take the IR lock, so a busy remote cannot stall an ip command.
    port, wire = tcp()
    remote = create(name="Remote", protocol="tcp", host="127.0.0.1", port=port)
    save(remote, "Ping", "PING")
    with (resources.parent / "ir.lock").open("w") as busy:
        fcntl.flock(busy, fcntl.LOCK_EX)
        assert sent(remote, "Ping")["state"] == "completed"
    heard(wire, b"PING")

    # Commands rename, delete and import as one unit.
    assert mutate("commands/save", transport="ip", deviceId=receiver, oldName="Power on", name="Standby", payload="PWSTBY")[0] == 200
    assert [c["name"] for c in entry(cookie, receiver)["commands"]] == ["Standby"]
    assert mutate("commands/save", transport="ip", deviceId=receiver, action="delete", name="Standby")[0] == 200
    assert entry(cookie, receiver)["commands"] == []
    assert mutate("commands/save", transport="ip", deviceId=receiver, action="import",
                  commands=[{"name": "Power on", "payload": "PWON"}, {"name": "Volume up", "payload": "MV20"}])[0] == 200
    assert [c["name"] for c in entry(cookie, receiver)["commands"]] == ["Power on", "Volume up"]
    imported = json.loads(store.read_text())
    assert mutate("commands/save", transport="ip", deviceId=receiver, action="import",
                  commands=[{"name": "Extra", "payload": "PWX"}, {"name": "Empty", "payload": ""}])[0] == 400
    assert json.loads(store.read_text()) == imported

    # The PSK and the command payloads stay away from control-only browsers.
    assert all("key" not in item for item in listed(cookie)["devices"])
    assert "test-psk" not in json.dumps(listed(cookie))
    assert entry(cookie, television)["hasKey"] is True
    assert entry(cookie, lamp)["commands"][0]["payload"] == 'PUT /light\n{"on": true}'
    status, pending, viewer = request("controllers/request", {"name": "IP viewer"})
    assert status == 200
    assert request("controllers", {"id": pending["id"], "action": "approve"}, cookie, csrf)[0] == 200
    assert all("key" not in item for item in listed(viewer)["devices"])
    assert "test-psk" not in json.dumps(listed(viewer))
    assert '"payload"' not in json.dumps(listed(viewer))
    assert entry(viewer, lamp)["commands"][0] == {"name": "Set"}
    assert request("devices", dict(revision=revision(), action="create", transport="ip", name="Intruder",
                                   protocol="denon", host="127.0.0.1"), viewer, pending["csrf"])[0] == 403
    assert request("controllers", {"id": pending["id"], "action": "revoke"}, cookie, csrf)[0] == 200

    # An update with an empty key keeps the stored PSK on the wire.
    port, wire = tcp(reply=b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")
    assert mutate("devices", action="update", transport="ip", deviceId=television, name="Sony TV",
                  protocol="bravia", host="127.0.0.1", port=port, key="")[0] == 200
    assert entry(cookie, television)["hasKey"] is True
    assert sent(television, "Power")["state"] == "completed"
    transcript(wire, ["X-Auth-PSK: test-psk", "<IRCCCode>AAAAAgAAAAE=</IRCCCode>"])

    # Activity steps may name the ip transport, and nothing else new.
    configuration = request("configuration", cookie=cookie)[1]
    configuration["activities"] = [{"id": "movie", "name": "Movie", "steps":
        [{"kind": "command", "transport": "ip", "deviceId": lamp, "command": "Set", "delayMs": 0}], "exitSteps": []}]
    assert request("configuration", {"revision": revision(), "configuration": configuration}, cookie, csrf)[0] == 200
    configuration["activities"][0]["steps"][0]["transport"] = "serial"
    assert request("configuration", {"revision": revision(), "configuration": configuration}, cookie, csrf)[0] == 400

    # Backups carry the ip store, and a backup written before IP control restores as an empty inventory.
    backup = request("backups/portable", cookie=cookie)[1]
    assert len(backup["resources"]["ip-devices.json"]["devices"]) >= 8
    assert '"key"' not in json.dumps(backup["resources"]["ip-devices.json"]), backup["resources"]["ip-devices.json"]
    full = request("backups/full", cookie=cookie)[1]
    assert "test-psk" in json.dumps(full["resources"]["ip-devices.json"])
    assert request("backups/restore", {"revision": revision(), "backup": backup}, cookie, csrf)[0] == 200
    assert len(listed(cookie)["devices"]) == len(backup["resources"]["ip-devices.json"]["devices"])
    for legacy in ["absent", "empty"]:
        restored = dict(backup, resources=dict(backup["resources"]))
        if legacy == "absent": del restored["resources"]["ip-devices.json"]
        else: restored["resources"]["ip-devices.json"] = {}
        assert request("backups/restore", {"revision": revision(), "backup": restored}, cookie, csrf)[0] == 200, legacy
        assert listed(cookie)["devices"] == []
        assert json.loads(store.read_text())["devices"] == []
    for sock in sockets:
        sock.close()
    print("IP control: eight protocols on the wire, private-range limits, owner-only payloads, imports and legacy backups passed")


def run():
    with tempfile.TemporaryDirectory(prefix="harmony-local-") as directory:
        base = Path(directory)
        local, ops, resources, www = [base / n for n in ("local", "operations", "resources", "www")]
        for path in (local, ops, resources, www):
            path.mkdir()
        button_path = base / "input-events"
        os.mkfifo(button_path)
        button_fd = os.open(button_path, os.O_RDWR | os.O_NONBLOCK)
        fixtures = {"DeviceList": {"DevicesWithFeatures": []}, "FunctionList": {"FunctionMaps": []},
                    "ProtocolList": {"Protocols": []}, "ActivityList": {"Activities": []}, "MapList": {"ButtonMaps": []}}
        for name, value in fixtures.items():
            (resources / (name + ".json")).write_text(json.dumps(value))
        (base / "hub_id").write_text("19111956")
        (www / "index.html").write_text("<!doctype html><title>test</title>")
        defs = {"LOCAL_ROOT": local, "LOCAL_OPS": ops, "LOCAL_WWW": www, "LOCAL_BUTTON_DEVICE": button_path,
                "DEVICE_LIST": resources / "DeviceList.json", "FUNCTION_LIST": resources / "FunctionList.json",
                "PROTOCOL_LIST": resources / "ProtocolList.json", "ACTIVITY_LIST": resources / "ActivityList.json",
                "MAP_LIST": resources / "MapList.json", "BT_DEVICE_STORE": resources / "bt-devices.json",
                "IP_DEVICE_STORE": resources / "ip-devices.json",
                "MQTT_CONFIG": base / "mqtt.json", "WPA_CONFIG": base / "wifi.conf", "HUB_ID_FILE": base / "hub_id",
                "RESOURCE_RELOAD_FLAG": base / "reload", "CODEX_BIN_DIR": base / "absent-helpers",
                "IR_SEND_LOCK": base / "ir.lock",
                "LOCAL_UPDATE_STAGE": base / "update", "LOCAL_UPDATE_BACKUP": base / "rollback", "LOCAL_UPDATE_VOLUME": base,
                "LOCAL_CORE_FILE": base / "localcore.lua", "LOCAL_MQTT_FILE": base / "codexmqtt.lua",
                "LOCAL_INIT_FILE": base / "init.sh", "LOCAL_MAINTENANCE_FILE": base / "maintenance.sh"}
        source = ROOT / "payload/source"
        binary = base / "webui"
        subprocess.run([os.environ.get("CC", "gcc"), "-Os", "-DCJSON_NESTING_LIMIT=32", "-DLOCAL_TEST_NO_REBOOT=1",
                        "-DIP_CONTROL_ALLOW_LOOPBACK=1"] +
                       [f'-D{k}="{v}"' for k, v in defs.items()] +
                       [str(source / p) for p in ("codex_webui.c", "vendor/cJSON.c", "vendor/monocypher.c", "vendor/monocypher-ed25519.c")] +
                       ["-o", str(binary)], check=True)
        code = subprocess.check_output([binary, "--claim-code"], text=True).strip()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]
        log = (base / "log").open("w")
        server = subprocess.Popen([binary, str(port)], stdout=log, stderr=log, start_new_session=True)
        coordinator = None

        def request(path, body=None, cookie="", csrf="", extra=None, raw=None):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            headers = {"Host": f"127.0.0.1:{port}", "Cookie": cookie, "X-Harmony-CSRF": csrf}
            headers.update(extra or {})
            text = raw if raw is not None else json.dumps(body) if body is not None else None
            conn.request("POST" if text is not None else "GET", "/api/v1/" + path, text, headers)
            response = conn.getresponse()
            data = response.read(); result = json.loads(data)
            pair_cookie = response.getheader("Set-Cookie", "").split(";")[0]
            status = response.status; conn.close()
            return status, result, pair_cookie

        def button_event(value, code=30, stamp=None, event_type=1):
            stamp = time.time() if stamp is None else stamp
            os.write(button_fd, struct.pack("llHHi", int(stamp), int(stamp % 1 * 1000000), event_type, code, value))
            time.sleep(.03)

        def press(duration=.15):
            stamp = time.time()
            button_event(1, stamp=stamp)
            button_event(0, stamp=stamp + duration)

        def role(cookie):
            return request("session", cookie=cookie)[1]["role"]

        try:
            for _ in range(100):
                try:
                    if request("session")[0] == 200: break
                except OSError: time.sleep(.05)
            else: raise AssertionError("server failed to start")
            assert request("devices")[0] == 401
            assert request("session", extra={"Host": "attacker.example"})[0] == 403
            assert request("activities/state")[0] == 401
            assert request("session")[1]["buttonAvailable"]
            status, first, first_cookie = request("controllers/request", {"name": "Physical owner", "button": True})
            assert status == 200 and role(first_cookie) == "pending"
            assert not request("session")[1]["claimed"]
            press()
            assert role(first_cookie) == "owner"
            assert not (local / "claim.hash").exists()
            # Only disposable state: reset the test registry to exercise code claiming too.
            (local / "controllers.json").unlink()
            code = subprocess.check_output([binary, "--claim-code"], text=True).strip()
            status, owner, cookie = request("controllers/claim", {"name": "Owner", "code": code})
            assert status == 200 and owner["role"] == "owner"
            csrf = owner["csrf"]
            bearer = {"Authorization": "Bearer " + cookie.split("=", 1)[1], "Origin": f"http://127.0.0.1:{port}"}
            assert request("session", extra=bearer)[1]["role"] == "owner"
            assert request("activities/state", extra=bearer)[0] == 200
            assert request("controllers/cancel", {}, csrf=csrf, extra=bearer)[0] == 200
            status, physical, physical_cookie = request("controllers/request", {"name": "Button phone", "button": True})
            assert status == 200 and role(physical_cookie) == "pending"
            assert request("controllers/request", {"name": "Competing phone", "button": True})[0] == 409
            assert request("controllers/cancel", {}, physical_cookie, "wrong")[0] == 403
            button_event(0)  # Release without a fresh press.
            button_event(1, code=31); button_event(0, code=31)
            button_event(2); button_event(0)  # Autorepeat is not a fresh press.
            old = time.time() - 10
            button_event(1, stamp=old); button_event(0, stamp=old + .15)
            press(3)  # Long holds must never approve.
            assert role(physical_cookie) == "pending"
            button_event(1); button_event(0, code=3, event_type=0)  # SYN_DROPPED
            button_event(1); button_event(0); button_event(0, code=0, event_type=0)
            assert role(physical_cookie) == "pending"
            window_path = ops / "pair-window"
            window = json.loads(window_path.read_text()); window["created"] -= 90000
            window_path.write_text(json.dumps(window))
            press(); assert role(physical_cookie) == "pending"
            assert request("controllers/cancel", {}, physical_cookie, physical["csrf"])[0] == 200
            assert role(physical_cookie) == "unpaired"
            status, physical, physical_cookie = request("controllers/request", {"name": "Button phone", "button": True})
            assert status == 200
            button_event(1)
            assert request("controllers/cancel", {}, physical_cookie, physical["csrf"])[0] == 200
            status, physical, physical_cookie = request("controllers/request", {"name": "Replacement phone", "button": True})
            button_event(0, stamp=time.time() + .15)
            assert role(physical_cookie) == "pending", "an old press must not approve a new request"
            press()
            assert role(physical_cookie) == "owner"
            assert request("controllers", cookie=physical_cookie)[0] == 200
            assert request("backups/full", cookie=physical_cookie)[0] == 200
            assert request("controllers", {"id": physical["id"], "action": "revoke"}, cookie, csrf)[0] == 200
            press(); assert role(physical_cookie) == "unpaired"
            print("Physical pairing: full ownership, one request, expiry, cancel, stale/long/wrong/dropped events and revocation passed")
            assert request("controllers/claim", {"name": "Second", "code": code})[0] == 409
            status, pending, second = request("controllers/request", {"name": "Phone"})
            assert status == 200 and pending["role"] == "pending"
            assert request("devices", cookie=second)[0] == 401
            assert request("controllers", {"id": pending["id"], "action": "approve"}, cookie, csrf)[0] == 200
            assert request("devices", cookie=second)[0] == 200
            assert request("backups/full", cookie=second)[0] == 403
            # Existing control-only browsers can gain ownership only after a fresh physical press.
            status, upgrade, upgrade_cookie = request("controllers/request", {"name": "Upgradeable"})
            assert request("controllers", {"id": upgrade["id"], "action": "approve"}, cookie, csrf)[0] == 200
            assert request("controllers/upgrade", {}, upgrade_cookie, "wrong")[0] == 403
            assert request("controllers/upgrade", {}, upgrade_cookie, upgrade["csrf"])[0] == 200
            assert role(upgrade_cookie) == "control" and request("session", cookie=upgrade_cookie)[1]["buttonPending"]
            status, activity, _ = request("activities/state", cookie=upgrade_cookie)
            assert status == 200 and activity == {"activityId": "", "estimated": True}
            assert request("controllers/cancel", {}, upgrade_cookie, upgrade["csrf"])[0] == 200
            press(); assert role(upgrade_cookie) == "control"
            assert request("controllers/upgrade", {}, upgrade_cookie, upgrade["csrf"])[0] == 200
            press(); assert role(upgrade_cookie) == "owner"
            assert request("controllers", cookie=upgrade_cookie)[0] == 200
            assert request("controllers", {"id": upgrade["id"], "action": "revoke"}, cookie, csrf)[0] == 200
            assert request("setup", {"revision": 1, "mode": "keep"}, cookie)[0] == 403
            assert request("setup", {"revision": 1, "mode": "keep"}, cookie, csrf, {"Origin": "http://attacker.example"})[0] == 403
            assert request("setup", cookie=cookie, csrf=csrf, raw='{"revision":1,"revision":1}')[0] == 400
            assert request("setup", {"revision": 1, "mode": "keep"}, cookie, csrf)[0] == 200
            assert request("setup", {"revision": 1, "mode": "keep"}, cookie, csrf)[0] == 409
            assert request("configuration", cookie=cookie)[1]["revision"] == 2
            backup = request("backups/portable", cookie=cookie)[1]
            assert request("backups/restore", {"revision": 2, "backup": backup}, cookie, csrf)[0] == 200
            assert request("configuration", cookie=cookie)[1]["revision"] == 3
            with (base / "ir.lock").open("w") as held:
                fcntl.flock(held, fcntl.LOCK_EX)
                assert request("setup", {"revision": 3, "mode": "keep"}, cookie, csrf)[0] == 409
            configuration = request("configuration", cookie=cookie)[1]
            broken_revision = dict(configuration); broken_revision["revision"] = 3.5
            assert request("configuration", {"revision": 3, "configuration": broken_revision}, cookie, csrf)[0] == 400
            assert request("configuration", cookie=cookie)[1]["revision"] == 3
            invalid = dict(backup); invalid["resources"] = {"DeviceList.json": []}
            assert request("backups/restore", {"revision": 3, "backup": invalid}, cookie, csrf)[0] == 400
            assert request("configuration", cookie=cookie)[1]["revision"] == 3
            # Queue cancellation and revocation cannot be bypassed by another controller.
            status, created, _ = request("devices", {"revision": 3, "action": "create", "transport": "ir", "name": "Test TV", "manufacturer": "LG", "model": "Test", "type": "Television"}, cookie, csrf)
            assert status == 200, created
            device_id = created["deviceId"]
            assert request("commands/save", {"revision": 4, "deviceId": device_id, "name": "PowerOff", "mode": "nec", "protocol": "2", "nec": "20DFA35C"}, cookie, csrf)[0] == 200
            assert request("commands/import", {"revision": 5, "deviceId": device_id, "payload": "VolumeUp|raw|F9470P100S100P100S100"}, cookie, csrf)[0] == 200
            assert request("devices", cookie=cookie)[1]["devices"][0]["commands"][0]["name"] == "PowerOff"
            configuration = request("configuration", cookie=cookie)[1]
            configuration["layouts"][device_id] = [{"slot": "volumeup", "label": "Volume", "command": "VolumeUp"}]
            configuration["activities"] = [{"id": "watch", "name": "Watch TV", "steps": [], "exitSteps": [], "buttons": [{"slot": "volumeup", "deviceId": device_id, "command": "VolumeUp", "label": "Volume"}]}]
            assert request("configuration", {"revision": 6, "configuration": configuration}, cookie, csrf)[0] == 200
            assert request("commands/save", {"revision": 7, "deviceId": device_id, "oldName": "PowerOff", "name": "Off", "mode": "nec", "protocol": "2", "nec": "20DFA35C"}, cookie, csrf)[0] == 200
            assert request("devices", {"revision": 8, "deviceId": device_id, "action": "delete"}, cookie, csrf)[0] == 200
            assert request("devices", cookie=cookie)[1]["devices"] == []
            assert request("backups/restore", {"revision": 9, "backup": backup}, cookie, csrf)[0] == 200
            command = {"deviceId": "123", "command": "VolumeUp", "mode": "hold", "transport": "ir"}
            status, op, _ = request("commands/send", command, second, pending["csrf"])
            assert status == 202
            assert request("operations", {"id": op["id"], "action": "cancel"}, cookie, csrf)[0] == 200
            assert request("controllers", {"id": pending["id"], "action": "revoke"}, cookie, csrf)[0] == 200
            assert request("commands/send", command, second, pending["csrf"])[0] == 401
            coordinator = subprocess.Popen([binary, "--coordinator"], stdout=log, stderr=log, start_new_session=True)
            for _ in range(100):
                result = request("operations?id=" + op["id"], cookie=cookie)[1]
                if result["state"] == "cancelled": break
                time.sleep(.05)
            else: raise AssertionError("revoked operation did not cancel")
            # Valid signature accepted; changed signature/platform/manifest rejected before staging.
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
            from cryptography.hazmat.primitives import serialization
            key = Ed25519PrivateKey.generate()
            (local / "release.pub").write_text(key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex())
            names = ["codex_webui", "codex_hbus", "codex_hal_ltcp", "codex_bthid_keyboard", "codex_portal", "localcore.lua", "codexmqtt.lua", "index.html", "app.css", "app.js", "icons.svg", "profiles.js", "init.sh", "maintenance.sh", "migrations.json"]
            manifest = json.dumps({"schemaVersion": 1, "platform": "pimento-4.15.600", "version": "test-1", "files": [{"name": n, "size": 1, "sha512": hashlib.sha512(b"x").hexdigest()} for n in names]}, separators=(",", ":"))
            signature = key.sign(manifest.encode()).hex()
            assert request("updates/begin", {"manifest": manifest, "signature": "00" * 64}, cookie, csrf)[0] == 403
            assert request("updates/begin", {"manifest": manifest + " ", "signature": signature}, cookie, csrf)[0] == 403
            assert request("updates/begin", {"manifest": manifest, "signature": signature}, cookie, csrf)[0] == 200
            assert request("updates/chunk", {"name": "../../escape", "offset": 0, "hex": "78"}, cookie, csrf)[0] == 400
            assert request("updates/chunk", {"name": "app.js", "offset": 5, "hex": "78"}, cookie, csrf)[0] == 409
            assert request("updates/apply", {}, cookie, csrf)[0] == 403
            contents = {name: b"signed test asset" for name in names}
            contents["migrations.json"] = b'{"from":1,"to":1}'
            release = json.dumps({"schemaVersion": 1, "platform": "pimento-4.15.600", "version": "test-2", "files": [{"name": n, "size": len(raw), "sha512": hashlib.sha512(raw).hexdigest()} for n, raw in contents.items()]}, separators=(",", ":"))
            assert request("updates/begin", {"manifest": release, "signature": key.sign(release.encode()).hex()}, cookie, csrf)[0] == 200
            installed = {}
            for name, raw in contents.items():
                assert request("updates/chunk", {"name": name, "offset": 0, "hex": raw.hex()}, cookie, csrf)[0] == 200
                path = defs["CODEX_BIN_DIR"] / name if name.startswith("codex_") and name != "codexmqtt.lua" else www / name if name in ["index.html", "app.css", "app.js", "icons.svg", "profiles.js"] else local / name if name == "migrations.json" else base / name
                path.parent.mkdir(exist_ok=True); path.write_bytes(b"previous version")
                installed[path] = b"previous version"
            (defs["LOCAL_UPDATE_STAGE"] / "app.js").write_bytes(b"tampered")
            assert request("updates/apply", {}, cookie, csrf)[0] == 403
            (defs["LOCAL_UPDATE_STAGE"] / "app.js").write_bytes(contents["app.js"])
            assert request("updates/apply", {}, cookie, csrf)[0] == 200
            assert all(path.read_bytes() != raw for path, raw in installed.items())
            subprocess.run([binary, "--rollback"], check=True)
            assert all(path.read_bytes() == raw for path, raw in installed.items())
            assert not (local / "update.pending").exists()
            # Duplicate framing, embedded NUL and oversize requests are bounded.
            for headers, body in [("Content-Length: 2\r\nContent-Length: 2\r\n", b"{}"), ("Content-Length: 3\r\n", b"{\0}"), ("Transfer-Encoding: chunked\r\n", b"0\r\n\r\n")]:
                with socket.create_connection(("127.0.0.1", port)) as sock:
                    sock.sendall((f"POST /api/v1/setup HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n" + headers + "\r\n").encode() + body)
                    assert not sock.recv(1024)
            with socket.create_connection(("127.0.0.1", port)) as sock:
                sock.sendall((f"POST /api/v1/setup HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nContent-Length: 524289\r\n\r\n").encode())
                assert b"413 Payload Too Large" in sock.recv(4096)
            # Simulate a crash after native files changed but before transaction commit.
            journal = local / "transaction"
            for i, path in enumerate([local / "config.json", resources / "DeviceList.json", resources / "FunctionList.json", resources / "ProtocolList.json", resources / "bt-devices.json", resources / "ActivityList.json", resources / "MapList.json", resources / "ip-devices.json"]):
                if path.exists(): (journal / str(i)).write_bytes(path.read_bytes())
                else: (journal / (str(i) + ".absent")).write_text("")
            (journal / "pending").write_text("1")
            (resources / "DeviceList.json").write_text("broken")
            subprocess.run([binary, "--internal-key"], check=True)
            assert json.loads((resources / "DeviceList.json").read_text()) == fixtures["DeviceList"]
            assert not (journal / "pending").exists()
            check_resources(request, cookie, csrf, resources)
            check_ip(request, cookie, csrf, resources)
            print("Local API: pairing, approval/revocation, ownership, origin/CSRF, revisions, backups, cancellation, signature/framing validation and crash recovery passed")
        finally:
            for process in (coordinator, server):
                if process:
                    os.killpg(process.pid, signal.SIGTERM); process.wait(timeout=5)
            log.close()
            os.close(button_fd)


if __name__ == "__main__":
    run()

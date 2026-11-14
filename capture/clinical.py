"""Clinical app. One per stack. Subscribes to vitals and publishes config and commands."""

import json
import os
import random
import threading
import time

import paho.mqtt.client as mqtt
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties

import clock

HORIZON = 8 * 24 * 3600
DEVICES = ("cardiac", "dispenser", "air")
APP_SEED = 20261014


def csv_list(name):
    raw = os.environ.get(name, "").strip()
    if not raw:
        raise SystemExit(f"missing {name}")
    items = [part.strip() for part in raw.split(",") if part.strip()]
    if not items:
        raise SystemExit(f"{name} is empty")
    return items


def maybe_list(name):
    raw = os.environ.get(name, "").strip()
    if not raw:
        return []
    return [part.strip() for part in raw.split(",") if part.strip()]


def expand(topic):
    if "{id}" not in topic:
        return [(topic, None)]
    return [(topic.replace("{id}", str(i)), i) for i in range(10)]


def main():
    stack = os.environ["STACK"]
    broker = os.environ["BROKER"]
    _wall, run_mono = clock.read_origin()
    out = open("/logs/clinical.jsonl", "a", encoding="utf-8")
    lock = threading.Lock()

    consume = []
    configs = []
    commands = []
    for device in DEVICES:
        for topic in csv_list(f"{device.upper()}_TOPICS") + [os.environ[f"{device.upper()}_ALARM_TOPIC"].strip()]:
            consume.extend((dest, device) for dest, _ in expand(topic))
        for topic in csv_list(f"{device.upper()}_CONFIG_TOPICS"):
            configs.extend((dest, device, idx) for dest, idx in expand(topic))
        for topic in maybe_list(f"{device.upper()}_COMMAND_TOPICS"):
            commands.extend((dest, device, idx) for dest, idx in expand(topic))
    seen = set()
    consume = [(dest, device) for dest, device in consume if not (dest in seen or seen.add(dest))]

    def write(obj):
        obj.update(clock.stamp())
        with lock:
            out.write(json.dumps(obj) + "\n")
            out.flush()

    seq = 0

    def publish_all(items, kind, pub_qos, retain, probe=None):
        nonlocal seq
        for dest, device, idx in items:
            seq += 1
            body = {
                "seq": seq,
                "send_ts": time.time(),
                "send_mono": time.monotonic(),
                "client_id": "clinical",
                "kind": kind,
                "target": device,
                "stack": stack,
            }
            if idx is not None:
                body["device_index"] = idx
            if probe is not None:
                body["probe"] = probe
            info = client.publish(dest, json.dumps(body), qos=pub_qos, retain=retain)
            rc = info.rc
            write(
                {
                    "ts": time.time(),
                    "event": "publish",
                    "kind": kind,
                    "probe": probe,
                    "seq": seq,
                    "topic": dest,
                    "target": device,
                    "device_index": idx,
                    "rc": int(rc),
                    "rc_name": rc.name if hasattr(rc, "name") else str(rc),
                }
            )

    def on_connect(mqtt_client, userdata, connect_flags, reason_code, properties):
        mqtt_client.subscribe([(topic, 2) for topic, _ in consume])
        write({"ts": time.time(), "event": "connect", "reason": str(reason_code)})

    def on_subscribe(mqtt_client, userdata, mid, reason_code_list, properties):
        granted = [int(getattr(code, "value", code)) for code in reason_code_list]
        write({"ts": time.time(), "event": "subscribe", "granted": granted})

    def on_message(mqtt_client, userdata, msg):
        raw = msg.payload.decode("utf-8", "replace")
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            body = raw
        write(
            {
                "ts": time.time(),
                "event": "recv",
                "topic": msg.topic,
                "qos": msg.qos,
                "retain": bool(msg.retain),
                "payload": body,
            }
        )

    client = mqtt.Client(
        callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
        client_id=f"clinical-{stack}",
        protocol=mqtt.MQTTv5,
    )
    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_message = on_message
    props = Properties(PacketTypes.CONNECT)
    props.SessionExpiryInterval = 3600
    client.connect(broker, 1883, keepalive=30, clean_start=False, properties=props)
    client.loop_start()

    events = []
    t = 20 * 60
    while t < HORIZON:
        events.append((t, "config", None))
        t += 6 * 3600
    t = 15 * 60 + 50
    while t < HORIZON:
        events.append((t, "command", "blackout"))
        t += 12 * 3600
    rng = random.Random(APP_SEED)
    t = 50 * 60
    while t < HORIZON:
        events.append((t, "command", None))
        t += rng.expovariate(1.0 / (4 * 3600))
    events.sort()

    for rel, kind, probe in events:
        deadline = run_mono + rel
        now = time.monotonic()
        if now < deadline:
            clock.sleep_until(deadline)
        elif now - deadline > 2:
            continue
        if kind == "config":
            publish_all(configs, "config", 1, True)
        else:
            publish_all(commands, "command", 1, False, probe)

    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()

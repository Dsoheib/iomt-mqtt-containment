"""Logger. Subscribes to every topic at QoS 2 and writes one JSON line per message."""

import json
import os
import threading
import time

import paho.mqtt.client as mqtt
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties

import clock


def main():
    stack = os.environ["STACK"]
    broker = os.environ["BROKER"]
    out = open("/logs/recv.jsonl", "a", encoding="utf-8")
    lock = threading.Lock()
    ready = False

    def write(obj):
        obj.update(clock.stamp())
        with lock:
            out.write(json.dumps(obj) + "\n")
            out.flush()

    def record(msg):
        raw = msg.payload.decode("utf-8", "replace")
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            body = raw
        write(
            {
                "recv_ts": time.time(),
                "recv_mono": time.monotonic(),
                "topic": msg.topic,
                "qos": msg.qos,
                "retain": bool(msg.retain),
                "payload": body,
            }
        )

    def on_connect(client, userdata, connect_flags, reason_code, properties):
        client.subscribe("#", qos=2)
        write({"recv_ts": time.time(), "event": "logger_connect", "stack": stack, "reason": str(reason_code)})

    def on_subscribe(client, userdata, mid, reason_code_list, properties):
        nonlocal ready
        granted = [int(getattr(code, "value", code)) for code in reason_code_list]
        write({"recv_ts": time.time(), "event": "logger_subscribe", "granted": granted})
        if ready or not granted or any(code >= 128 for code in granted):
            return
        ready = True
        with open("/logs/logger.ready", "w", encoding="utf-8") as handle:
            handle.write("up\n")

    def probe_once(name):
        probe = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=name,
            protocol=mqtt.MQTTv5,
        )

        def on_probe_connect(client, userdata, connect_flags, reason_code, properties):
            client.subscribe("#", qos=2)

        def on_probe_message(client, userdata, msg):
            if msg.retain:
                record(msg)

        probe.on_connect = on_probe_connect
        probe.on_message = on_probe_message
        props = Properties(PacketTypes.CONNECT)
        props.SessionExpiryInterval = 0
        probe.connect(broker, 1883, keepalive=30, clean_start=True, properties=props)
        probe.loop_start()
        time.sleep(15)
        probe.disconnect()
        probe.loop_stop()

    def probes():
        _wall, run_mono = clock.read_origin()
        clock.sleep_until(run_mono + 20)
        probe_once(f"retain-probe-{stack}")
        clock.sleep_until(run_mono + 21 * 60)
        probe_once(f"retain-probe-{stack}-config")

    client = mqtt.Client(
        callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
        client_id=f"logger-{stack}",
        protocol=mqtt.MQTTv5,
    )
    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_message = lambda c, u, msg: record(msg)
    props = Properties(PacketTypes.CONNECT)
    props.SessionExpiryInterval = 3600
    client.connect(broker, 1883, keepalive=30, clean_start=False, properties=props)
    threading.Thread(target=probes, daemon=True).start()
    client.loop_forever()


if __name__ == "__main__":
    main()

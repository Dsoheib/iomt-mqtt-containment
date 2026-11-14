"""One device client. Ten of these run in each device container and share its netem."""

import json
import os
import random
import socket
import threading
import time
from importlib.metadata import version

import paho.mqtt.client as mqtt
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties

import clock

HORIZON = 8 * 24 * 3600
EPISODE_MEAN = 24 * 3600
WITHIN_CYCLE_S = 0.04
TYPE_CODE = {"cardiac": 0, "dispenser": 1, "air": 2}
QUEUE = 10000


def log(obj):
    obj.update(clock.stamp())
    with log.lock:
        print(json.dumps(obj), flush=True)


log.lock = threading.Lock()


def required(name):
    value = os.environ[name].strip()
    if not value:
        raise SystemExit(f"missing {name} in devices.env")
    return value


def csv_list(name):
    items = [part.strip() for part in required(name).split(",") if part.strip()]
    if not items:
        raise SystemExit(f"{name} is empty")
    return items


def expand(topic, index):
    return topic.replace("{id}", str(index))


def schedule_after(rng, first, mean):
    times = [first]
    t = first
    while True:
        t += rng.expovariate(1.0 / mean)
        if t > HORIZON:
            return times
        times.append(t)


def code_value(reason_code):
    return int(getattr(reason_code, "value", reason_code))


def main():
    device = required("DEVICE")
    index = int(required("INDEX"))
    stack = required("STACK")
    broker = required("BROKER")
    topics = [expand(t, index) for t in csv_list("TOPICS")]
    alarm_topic = expand(required("ALARM_TOPIC"), index)
    config_topics = [expand(t, index) for t in csv_list("CONFIG_TOPICS")]
    command_topics = []
    raw_commands = os.environ.get("COMMAND_TOPICS", "").strip()
    if raw_commands:
        command_topics = [expand(t, index) for t in raw_commands.split(",") if t.strip()]
    interval = float(required("INTERVAL"))
    qos = int(required("QOS"))
    sub_qos = int(required("SUB_QOS"))
    ward = required("WARD")
    if qos not in (0, 1, 2) or sub_qos not in (0, 1, 2) or interval <= 0:
        raise SystemExit("QoS must be 0, 1, or 2 and interval must be positive")
    if len(topics) > 1 and interval <= (len(topics) - 1) * WITHIN_CYCLE_S:
        raise SystemExit("cycle interval is shorter than the topic list")

    client_id = f"{device}-{index}"
    seed = 20261014 + 100 * TYPE_CODE[device] + index
    offset = index * (interval / 10.0)
    if device == "cardiac":
        burst_n, burst_gap, isolated_mean = 8, 2.0, 6 * 3600
    else:
        burst_n, burst_gap, isolated_mean = 4, 5.0, 12 * 3600

    rng = random.Random(seed)
    _wall, run_mono = clock.read_origin()
    episodes = schedule_after(rng, 30 * 60 + offset, EPISODE_MEAN)
    isolated = schedule_after(rng, 40 * 60 + offset, isolated_mean)
    sub_topics = config_topics + command_topics

    seq_lock = threading.Lock()
    seq = 0
    subscribed = threading.Event()
    pending = []
    pending_cv = threading.Condition()
    rejected_logged = set()

    def next_seq():
        nonlocal seq
        with seq_lock:
            seq += 1
            return seq

    def log_publish(n, kind, dest, pub_qos, rc):
        log(
            {
                "ts": time.time(),
                "event": "publish",
                "client_id": client_id,
                "kind": kind,
                "seq": n,
                "pub_qos": pub_qos,
                "rc": int(rc),
                "rc_name": rc.name if hasattr(rc, "name") else str(rc),
                "topic": dest,
            }
        )

    def publish(kind, dest, pub_qos, retain=False, alarm=None):
        n = next_seq()
        body = {
            "seq": n,
            "send_ts": time.time(),
            "send_mono": time.monotonic(),
            "client_id": client_id,
            "kind": kind,
            "ward": ward,
        }
        if alarm is not None:
            body["alarm"] = alarm
        payload = json.dumps(body)
        if pub_qos == 0:
            info = client.publish(dest, payload, qos=0, retain=retain)
            log_publish(n, kind, dest, pub_qos, info.rc)
            return n
        with pending_cv:
            pending.append((n, kind, dest, pub_qos, retain, payload))
            pending_cv.notify()
        return n

    def release_pending():
        # QoS 1/2 are held here until the socket is up. Paho 2.1.0 flushes a
        # disconnected QoS 2 backlog in one burst, past the Receive Maximum
        # Mosquitto advertises. The broker then does not deliver every other
        # remaining publish. See repro/RESULTS.md.
        while True:
            with pending_cv:
                if not pending:
                    pending_cv.wait()
                    continue
                if client is None or not client.is_connected():
                    pending_cv.wait(timeout=0.2)
                    continue
                item = pending[0]
            n, kind, dest, pub_qos, retain, payload = item
            info = client.publish(dest, payload, qos=pub_qos, retain=retain)
            name = info.rc.name if hasattr(info.rc, "name") else str(info.rc)
            if "QUEUE_SIZE" in name:
                # Retrying keeps the message, but the rejection must stay visible:
                # the pre-registration treats it as a configuration fault.
                if n not in rejected_logged:
                    rejected_logged.add(n)
                    log(
                        {
                            "event": "publish_rejected",
                            "client_id": client_id,
                            "kind": kind,
                            "seq": n,
                            "pub_qos": pub_qos,
                            "rc_name": name,
                            "topic": dest,
                        }
                    )
                time.sleep(0.2)
                continue
            with pending_cv:
                if pending and pending[0][0] == n:
                    pending.pop(0)
            log_publish(n, kind, dest, pub_qos, info.rc)

    def on_connect(mqtt_client, userdata, connect_flags, reason_code, properties):
        log(
            {
                "ts": time.time(),
                "event": "connect",
                "client_id": client_id,
                "reason": str(reason_code),
                "session_present": bool(getattr(connect_flags, "session_present", False)),
            }
        )
        if code_value(reason_code) == 0:
            mqtt_client.subscribe([(topic, sub_qos) for topic in sub_topics])

    def on_subscribe(mqtt_client, userdata, mid, reason_code_list, properties):
        granted = [code_value(code) for code in reason_code_list]
        log({"ts": time.time(), "event": "subscribe", "client_id": client_id, "granted": granted, "topics": sub_topics})
        if granted and all(code < 128 for code in granted):
            subscribed.set()

    def on_message(mqtt_client, userdata, msg):
        raw = msg.payload.decode("utf-8", "replace")
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            body = raw
        log(
            {
                "ts": time.time(),
                "event": "recv",
                "client_id": client_id,
                "topic": msg.topic,
                "qos": msg.qos,
                "retain": bool(msg.retain),
                "payload": body,
            }
        )

    def on_disconnect(mqtt_client, userdata, disconnect_flags, reason_code, properties):
        log(
            {
                "ts": time.time(),
                "event": "disconnect",
                "client_id": client_id,
                "reason": str(reason_code),
            }
        )

    log(
        {
            "ts": time.time(),
            "event": "library",
            "name": "paho-mqtt",
            "version": version("paho-mqtt"),
            "client_id": client_id,
            "seed": seed,
            "qos": qos,
            "sub_qos": sub_qos,
            "interval": interval,
            "offset": offset,
            "stack": stack,
            "topics": topics,
            "command_topics": command_topics,
            "netem_cluster": f"{stack}:{device}",
            "queue": QUEUE,
            "tcp_nodelay": os.environ.get("TCP_NODELAY", "0") == "1",
        }
    )

    client = mqtt.Client(
        callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
        client_id=client_id,
        protocol=mqtt.MQTTv5,
    )
    client.max_inflight_messages_set(20)
    client.max_queued_messages_set(QUEUE)
    client.reconnect_delay_set(min_delay=1, max_delay=4)
    client.will_set(
        f"{device}/{index}/will",
        json.dumps({"kind": "will", "client_id": client_id, "ward": ward}),
        qos=1,
        retain=False,
    )
    def on_publish(mqtt_client, userdata, mid, reason_code, properties):
        # Log any refusal paho does report. It does NOT report a PUBREC 0x97
        # (quota exceeded): paho 2.1.0 calls this with success for those
        # messages (see repro/RESULTS.md). Only the subscriber's sequence
        # numbers detect that loss.
        value = code_value(reason_code)
        if value >= 0x80:
            log(
                {
                    "event": "publish_refused_by_broker",
                    "client_id": client_id,
                    "mid": mid,
                    "reason_code": value,
                    "reason": str(reason_code),
                }
            )

    def on_socket_open(mqtt_client, userdata, sock):
        # Off unless this run sets TCP_NODELAY=1. The seven-day default leaves Nagle on.
        if os.environ.get("TCP_NODELAY", "0") != "1":
            return
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            # Read it back from the kernel. ss does not report TCP_NODELAY.
            value = 1 if sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY) else 0
        except OSError as err:
            log({"event": "tcp_nodelay", "client_id": client_id, "value": 0, "detail": str(err)})
            return
        log({"event": "tcp_nodelay", "client_id": client_id, "value": value})

    client.on_publish = on_publish
    client.on_socket_open = on_socket_open
    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_message = on_message
    client.on_disconnect = on_disconnect
    threading.Thread(target=release_pending, daemon=True).start()

    props = Properties(PacketTypes.CONNECT)
    props.SessionExpiryInterval = 3600
    client.connect(broker, 1883, keepalive=30, clean_start=False, properties=props)
    client.loop_start()
    if not subscribed.wait(60):
        log({"ts": time.time(), "event": "error", "client_id": client_id, "detail": "subscribe was not acknowledged"})
        raise SystemExit(1)
    publish("status", f"{device}/{index}/status", 1, retain=True)

    def vital_loop():
        slot = run_mono + offset
        now = time.monotonic()
        if now > slot:
            jumps = int((now - slot) / interval) + 1
            slot = slot + jumps * interval
        while True:
            if time.monotonic() < slot:
                clock.sleep_until(slot)
            elif time.monotonic() - slot > interval:
                slot += int((time.monotonic() - slot) / interval) * interval
                continue
            for pos, dest in enumerate(topics):
                publish("vital", dest, qos)
                if pos + 1 < len(topics):
                    time.sleep(WITHIN_CYCLE_S)
            slot += interval

    def alarm_loop():
        bursts = []
        for t0 in episodes:
            for k in range(burst_n):
                bursts.append(t0 + k * burst_gap)
        alarms = [(t, "episode") for t in bursts]
        alarms += [(t, "isolated") for t in isolated]
        alarms.sort()
        for rel_t, label in alarms:
            deadline = run_mono + rel_t
            now = time.monotonic()
            if now < deadline:
                clock.sleep_until(deadline)
            elif now - deadline > 2:
                continue
            publish("alarm", alarm_topic, qos, alarm=label)

    threading.Thread(target=vital_loop, daemon=True).start()
    threading.Thread(target=alarm_loop, daemon=True).start()
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()

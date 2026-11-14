"""One paho 2.1.0 client, one forced disconnect. Counts what arrives.

Uses the library's own queue. No application holding queue.
Recorded results are in RESULTS.md next to this file.

  python3 paho_qos2_repro.py --window 20 --wait 2
  python3 paho_qos2_repro.py --window 20 --wait 30
  python3 paho_qos2_repro.py --window 100 --wait 2
  python3 paho_qos2_repro.py --window 100 --wait 30
  python3 paho_qos2_repro.py --window 20 --qos 1
"""

import collections
import select
import socket
import subprocess
import threading
import time
from pathlib import Path

import paho.mqtt.client as mqtt
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties

BROKER = 18991
PROXY = 18992
N = 40
TOPIC = "repro/qos2"


def start_broker(window):
    conf = Path("/tmp/paho_qos2_mosquitto.conf")
    conf.write_text(
        "listener {port} 127.0.0.1\nallow_anonymous true\npersistence false\n"
        "max_inflight_messages {window}\n".format(port=BROKER, window=window),
        encoding="utf-8",
    )
    proc = subprocess.Popen(
        ["mosquitto", "-c", str(conf)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", BROKER), 0.2).close()
            return proc
        except OSError:
            time.sleep(0.05)
    raise SystemExit("mosquitto did not listen")


def proxy(stop, drop, arm):
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", PROXY))
    server.listen(8)
    server.settimeout(0.2)
    while not stop.is_set():
        try:
            client, _ = server.accept()
        except socket.timeout:
            continue
        upstream = socket.create_connection(("127.0.0.1", BROKER))
        sockets = [client, upstream]
        for sock in sockets:
            sock.setblocking(False)
        while not stop.is_set():
            if drop.is_set() and arm.is_set():
                arm.clear()
                drop.clear()
                break
            readable, _, _ = select.select(sockets, [], [], 0.1)
            dead = False
            for sock in readable:
                try:
                    data = sock.recv(65536)
                except BlockingIOError:
                    continue
                except OSError:
                    dead = True
                    break
                if not data:
                    dead = True
                    break
                other = upstream if sock is client else client
                try:
                    other.sendall(data)
                except OSError:
                    dead = True
                    break
            if dead:
                break
        for sock in sockets:
            try:
                sock.close()
            except OSError:
                pass
    server.close()


def connect_props():
    props = Properties(PacketTypes.CONNECT)
    props.SessionExpiryInterval = 3600
    return props


def run_once(trial, n=N, qos=2, inflight=20, wait_s=2):
    got = []
    lock = threading.Lock()

    def on_message(_c, _u, message):
        with lock:
            got.append(message.payload.decode())

    sub = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=f"repro-sub-{trial}",
        protocol=mqtt.MQTTv5,
    )
    sub.on_message = on_message
    sub.connect("127.0.0.1", BROKER, keepalive=30, clean_start=True, properties=connect_props())
    sub.subscribe(TOPIC, qos=2)
    sub.loop_start()

    ready = threading.Event()
    down = threading.Event()
    back = threading.Event()

    def on_connect(client, _u, _flags, _reason, _props):
        if not ready.is_set():
            ready.set()
        elif down.is_set():
            back.set()

    def on_disconnect(_c, _u, _flags, _reason, _props):
        down.set()

    pub = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=f"repro-pub-{trial}",
        protocol=mqtt.MQTTv5,
    )
    pub.on_connect = on_connect
    pub.on_disconnect = on_disconnect
    pub.reconnect_delay_set(2, 2)
    pub.max_inflight_messages_set(inflight)
    pub.max_queued_messages_set(10000)
    pub.connect("127.0.0.1", PROXY, keepalive=30, clean_start=False, properties=connect_props())
    pub.loop_start()
    if not ready.wait(5):
        raise SystemExit("publisher did not connect")

    arm.set()
    drop.set()
    if not down.wait(5):
        raise SystemExit("publisher did not see the disconnect")

    rcs = collections.Counter()
    for i in range(n):
        info = pub.publish(TOPIC, str(i), qos=qos)
        rcs[getattr(info.rc, "name", str(info.rc))] += 1
    queued = len(pub._out_messages)
    states = collections.Counter(m.state.name for m in pub._out_messages.values())

    if not back.wait(8):
        raise SystemExit("publisher did not reconnect")
    time.sleep(wait_s)

    with lock:
        received = list(got)
    pub.loop_stop()
    pub.disconnect()
    sub.loop_stop()
    sub.disconnect()

    nums = []
    for item in received:
        try:
            nums.append(int(item))
        except ValueError:
            pass
    missing = [i for i in range(n) if i not in nums]
    return rcs, queued, states, sorted(set(nums)), missing, len(received), n


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--window", type=int, default=20)
    parser.add_argument("--wait", type=float, default=2)
    parser.add_argument("--qos", type=int, default=2)
    parser.add_argument("--n", type=int, default=N)
    parser.add_argument("--trials", type=int, default=3)
    args = parser.parse_args()
    broker = start_broker(args.window)
    stop = threading.Event()
    drop = threading.Event()
    arm = threading.Event()
    thread = threading.Thread(target=proxy, args=(stop, drop, arm), daemon=True)
    thread.start()
    time.sleep(0.2)
    try:
        for trial in range(args.trials):
            drop.clear()
            rcs, queued, states, uniq, missing, total, n = run_once(
                trial, n=args.n, qos=args.qos, wait_s=args.wait
            )
            print(
                f"window {args.window} wait {args.wait}s qos {args.qos} trial {trial}: "
                f"rc {dict(rcs)} queued {queued} states {dict(states)} "
                f"unique {len(uniq)}/{n} deliveries {total} missing {missing}"
            )
            time.sleep(0.3)
    finally:
        stop.set()
        broker.terminate()
        broker.wait(timeout=3)

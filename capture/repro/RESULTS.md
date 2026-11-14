paho-mqtt 2.1.0, Mosquitto 2.0.22, one client, QoS 2, the library's own queue, one forced disconnect, 40 publishes. Three trials of each setting, all identical. Run with `paho_qos2_repro.py`.

| Broker window | Wait after reconnect | Delivered | Missing |
| --- | --- | --- | --- |
| 20 | 2 s | 30 of 40 | 20, 22, 24, ..., 38 |
| 20 | 30 s | 30 of 40 | the same ten |
| 100 | 2 s | 40 of 40 | none |
| 100 | 30 s | 40 of 40 | none |

Waiting 30 seconds recovers nothing. The ten messages are lost.

QoS 1, broker window 20, same disconnect: 40 of 40 delivered.

`max_inflight_messages` is the value Mosquitto 2.0.22 writes into CONNACK as Receive Maximum when it is greater than 0 (`src/send_connack.c`). The same value is the incoming quota (`src/context.c`). MQTT-3.3.4-7 forbids the client from having more unacknowledged QoS 1/2 publishes than that, and says the server then disconnects with reason 0x93. MQTT-4.9.0-2 says the client must stop sending QoS 1/2 once its send quota is zero. Paho's reconnect flush sends the whole backlog. When the quota is exhausted, this Mosquitto does not disconnect: `src/handle_publish.c` sends PUBREC reason 0x97 (Quota exceeded) and does not store the publish.

## Wire capture of the same flush (window 20, 16 Oct 2026)

`paho_qos2_wiretap.py` is the same reproduction with the proxy decoding each MQTT packet. Run with `WINDOW=20 WAIT=2`.

| Direction | Packet | Reason code | Count |
| --- | --- | --- | --- |
| client to broker | PUBLISH (QoS 2) |  | 40 |
| broker to client | PUBREC | 0x00 success | 30 |
| broker to client | PUBREC | 0x97 quota exceeded | 10 (packet ids 21, 23, ..., 39) |
| client to broker | PUBREL |  | 40 |
| broker to client | PUBCOMP | 0x00 success | 40 |

paho's `on_publish` callback reported reason code 0 (success) for all 40, including the 10 the broker refused.

Checked against OASIS MQTT 5.0, sections 4.3.3, 4.4, 3.6 and 3.7:

- MQTT-4.3.3-4 requires the sender to send PUBREL only when the PUBREC reason is below 0x80. Section 2.2.1 makes the packet identifier reusable once a PUBREC of 0x80 or greater arrives. MQTT-4.4.0-2 says that PUBLISH is then acknowledged and must not be retransmitted. The footnote to Figure 4.3 says the receiver reports quota failure in the PUBREC, before it accepts ownership. paho 2.1.0 does the opposite of 4.3.3-4: it sends PUBREL for the ten 0x97 refusals and reports `on_publish` success for all 40.
- MQTT-4.3.3-11 still requires some PUBCOMP in reply to a PUBREL. Success, 0x00, means the publication is complete (section 3.7.2.1). 0x92 means the packet identifier is not known. Mosquitto sends 0x00 for the ten it did not store.

The sender's own callback therefore cannot see this loss. The sequence check at a subscriber is what detects it.

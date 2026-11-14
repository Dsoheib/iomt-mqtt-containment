# iomt-mqtt-containment

Code, formal model, frozen scores and the pre-registered analysis plan for

> S. Cherih, S. Lyazid, O. Kazar. *ABAC-Enforced Containment of
> Compromised IoMT Identities: Preserving Clinical Traffic over MQTT.*
> Submitted to the Journal of Medical Systems.

A compromised medical device keeps its credentials. This work bounds what
such an MQTT machine identity can still do. Its vital and alarm topics,
the clinical floor, are never refused, and a Mosquitto plugin enforces a
behaviour envelope written as attribute-based access control rules.

**Frozen files.** Every file that produced a reported number is here in
the exact version that ran. `verify_frozen.py` checks 29 of them against
the SHA-256 hashes that the dated analysis plan recorded before each
result was read:

```
python3 verify_frozen.py        # expect: 29 of 29 frozen files match the plan
```

**Section references.** In the table below, "Methods", "Results" and "OR"
(Online Resource) refer to the article and its supplementary material.

## Layout

| Folder | What it is | Article |
|---|---|---|
| `plan/` | `analysis-plan-20261020.txt` (dated pre-registration: every decision and hash, §1–§11.59) and the original `preregistration.txt` | Methods 2.4; OR 1 |
| `capture/` | The ninety-client impaired capture exactly as it ran: Docker, paho-mqtt clients, logger, netem profiles, `devices.env`, `run_start` | Methods 2.3 |
| `capture/stack-studies/` | Quiet-hour, Nagle-off and netem-off studies behind the per-QoS delay | OR 3 |
| `capture/repro/` | Reproduction of the silent QoS 2 loss between paho-mqtt 2.1.0 and Mosquitto 2.0.22 | OR 3 |
| `scoring/` | Frozen miner and scorers with their tests: E1 (`envelope_rules.py`, `envelope_mine.py`), E2 (`envelope_c1p.py`), confirmation (`envelope_confirm.py`), H5 (`envelope_h5.py`), attacker capacities (`attacker_capacity.py`) | Methods 2.2, 2.4; Results |
| `plugin/` | `contain.c`, the Mosquitto 2.0.22 plugin as measured, and `contain-35cf493e-unbounded.c`, the earlier build used as the negative control | Methods 2.2; Results 3.3 |
| `plugin/testbed/` | Harnesses for A/B latency, containment delay and abuse; broker and netem control; live tests; `h8_confirm.py` (H8) | Results 3.1–3.4 |
| `model/` | `Containment.tla` / `.cfg`, `Silence.tla`, the weakened-rule configs, the TLC logs, and `tla2tools.jar` (TLC2 2026.10.24.013619) | OR 2 |
| `results/scores/` | `run7d-score.txt` (H1, H2), `run10d-confirm.txt` (E1 vs E2), `run10d-h5.txt` (H5), `pilot-20261018-final.txt` (pilot, not a result) | Results 3.1–3.3 |
| `results/testbed/` | In-plugin timing (`h7-*-ns.txt`), A/B summaries per profile, containment and abuse summaries (`cd-out/`), and the hash of the full testbed archive | Results 3.3, 3.4 |
| `figures/` | Figure scripts: `make_figures_jms.py` (Fig. 1–4 as submitted), `make_figures.py` (the charts, from scored counts), and the TikZ sources | Figures |

## Reproduce

**Requirements:**
- Python 3.11+, `paho-mqtt==2.1.0`, `matplotlib`;
- Docker with `tc netem` (Linux or WSL 2);
- Mosquitto 2.0.22 with development headers, and OpenSSL (`libssl-dev`) on
  Linux;
- Java 17+ for TLC;
- [tectonic](https://tectonic-typesetting.github.io) and `pdftops` for
  the figures.

**1. Check the frozen files.**

```
python3 verify_frozen.py
```

**2. Run the unit checks of the scorers.**

```
cd scoring
python3 envelope_mine_test.py        # miner checks passed
python3 attacker_capacity_test.py    # attacker checks passed
```

`envelope_c1p_test.py`, `envelope_confirm_test.py` and
`envelope_h5_test.py` also replay the 25-hour pilot. They need the pilot
logs in `scoring/pilot-20261018/` (see *Data not in this repository*).

**3. Score a capture.** Run these from `scoring/`, with the unpacked
capture beside it. They are the commands that produced the files in
`results/scores/`:

```
python3 envelope_mine.py run7d-20261019 --from-hour 0 --to-hour 168   # run7d-score.txt
python3 envelope_confirm.py run10d-20261019 --confirmation            # run10d-confirm.txt
python3 envelope_h5.py run10d-20261019 --confirmation                 # run10d-h5.txt
```

The confirmation scorers apply the run origin 299276.152731 and exclude
[657105, 664538) themselves.

**4. Run a new capture.** On Linux or WSL 2, from `capture/`:
- `./start_hour.sh` starts the three profiles (light, typical, degraded)
  with the declared netem lines;
- `check_hour.py` checks blackout timing and delivery;
- `lag_report.py` reports logger lag.

**5. Build the plugin and run the testbed.** From `plugin/`:

```
cc -I/usr/include -fPIC -shared contain.c -o contain.so -lcrypto   # Linux
cd testbed && ./make_passwords.sh && ./run_testbed.sh               # many hours
```

For a two-minute smoke run:

```
AB_BLOCK_SEC=60 AB_DROP_SEC=10 AB_SKIP_NETEM=1 CD_REPEATS=1 CD_SKIP_LOAD=1 ./run_testbed.sh smoke
```

`make_passwords.sh` creates testbed-only credentials (`pw-<identity>`).
The generated `passwords` file is not in the repository. The evaluation
broker loads no topic `acl_file`.

**6. Check the model.** From `model/`:

```
java -XX:+UseParallelGC -cp tla2tools.jar tlc2.TLC -workers auto -config Containment.cfg Containment.tla
java -cp tla2tools.jar tlc2.TLC -config configs/bug-skipRead.cfg Containment.tla   # one weakened rule; expect a counterexample
java -cp tla2tools.jar tlc2.TLC -config configs/silence.cfg Silence.tla
```

The cited run explores 14,655,488 distinct states with no violation
(`tlc-logs/Containment-escalate.txt`). The paths printed inside the TLC
logs are those of the machine that ran them.

**7. Make the figures.** From `figures/`:

```
python3 make_figures_jms.py
```

## Data not in this repository

| Data | Size | Access |
|---|---|---|
| Ten-day capture logs (`run10d-20261019.tar.gz`) | about 4.8 GB, compressed | From the corresponding author on reasonable request |
| Pilot logs (`pilot-20261018/`) | 3.8 GB | On request |
| Raw testbed deliveries (`eval-results-final-20261102.tar`) | 81 MB | On request; its SHA-256 is in `results/testbed/` |

## Reading order for a reviewer

All sections below are of `plan/analysis-plan-20261020.txt`.

1. §3–§11.12: what was frozen, and when.
2. `results/scores/run7d-score.txt`, then §11.15: the seven-day score.
3. §11.17–§11.31: E2, the confirmation window and H5, each hashed before
   its data were read.
4. §11.32–§11.38: the testbed, including the catch-up flaw and its fix.

## Licence

- **Code** (`capture/`, `plugin/`, `scoring/`, `figures/`, `model/*.tla`,
  `model/configs/`, `verify_frozen.py`): MIT; see `LICENSE`.
- **Data and documents** (`plan/`, `results/`, `model/tlc-logs/`): CC BY
  4.0; see `LICENSE-DATA`.
- **Third-party file:** `model/tla2tools.jar` is the TLA+ tools
  distribution, redistributed under its own MIT licence.

## Citation

See `CITATION.cff`. Please cite the article once it is published, and
this repository.

## Contact

Soheib Cherih, `souhaib.cherrih@univ-bba.dz`, Intelligent Systems and
Cognitive Computing Laboratory (ISCC), University of Mohamed El Bachir El
Ibrahimi, Bordj Bou Arreridj, Algeria.

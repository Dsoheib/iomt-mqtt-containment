"""Check that every frozen file matches the SHA-256 recorded in plan/analysis-plan-20261020.txt.

Run from this folder:  python3 verify_frozen.py
"""

import hashlib
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

# file in this repository -> (hash recorded in the plan, plan section)
FROZEN = {
    "scoring/envelope_rules.py": ("56665e65707d406716ff306672382be214f64f2d04ce8c5e4f0f25ac5946dc0a", "11.12c"),
    "scoring/envelope_mine.py": ("7bc4c213e815396222bd262cbc40c088e0dc66d02e2ecb847a52bfc15b655530", "11.12c"),
    "scoring/envelope_mine_test.py": ("487f5cc4d392bd2e63cb9ed59569a311c7a39571fbe3344efc5004d699d4f28f", "11.12c"),
    "scoring/envelope_c1p.py": ("ce38dd1bd00003b08e3c8c8df0f25ec14cabc26ea3def760c9cd4d20b090322f", "11.18a"),
    "scoring/envelope_confirm.py": ("b659ae55381c3310f57cd68d732d0c4e1b5c6218415e56c959eee0b61084528b", "11.19a"),
    "scoring/envelope_h5.py": ("7380c250382a9549fabdf072f9705272262d6679f9d81cdd088e7f6d25e0c0de", "11.27e"),
    "scoring/attacker_capacity.py": ("71d0cd7928e87d56d124f642b8c168d1955898d251716f571d71295f4e574fed", "11.41"),
    "plugin/contain.c": ("49008e574a79d4fd3944056ab7b31b9a0c464e2bb4ab73338ebefb40c8f67325", "11.36"),
    "plugin/contain-35cf493e-unbounded.c": ("35cf493e45f711c4f91b52f8a18dd8253c1fc087c1579ac1cb18117dc379ec4b", "11.33"),
    "model/Containment.tla": ("6e85e4e8943a751d0e3ded039f6ef8075855d94e9abeb2d3ae7db5c409e12ecb", "11.25b"),
    "model/Silence.tla": ("a8d2d2d4bed91eea6ea107c87b440fbabfade7c53d078976e0eeace76825b62b", "11.19b"),
    "capture/client.py": ("d8cba4d0d2e199113438e524766a16074c9fc9a4e4746bbe87f040256ffc6513", "11.14b"),
    "capture/logger.py": ("035ac6200b34483808538d956f983f6966ac18901a46800fe21a107c7fc05fc1", "11.14b"),
    "capture/clinical.py": ("7636492cc9eb300f6074e9de714d6f7d74c7f60ffed48268c33debba6ff4cd48", "11.14b"),
    "capture/clock.py": ("be08261f5e947ce11d6759a90f5d4a939bf5c30c30975254137906765efbdb06", "11.14b"),
    "capture/netem.py": ("3e28a977836cd2f4c3c2f9c45baa5f08e36edcce510abd74a433da56e4c3cdac", "11.14b"),
    "capture/entrypoint.sh": ("180dbbca5f4b05b98594f2ddcc3262a1a9ad0ff40ef3aa95b075b50937199359", "11.14b"),
    "capture/Dockerfile": ("aa5528b225680ecbca9cb374dee87777e60cf9f791cf3bed2c10d7c62542e118", "11.14b"),
    "capture/docker-compose.yml": ("39a5003dc050fc37ea9f93c11248768cebcc68add9eccb249e37261220436a6b", "11.14b"),
    "capture/mosquitto.conf": ("4d00600fc947f68a767064fbc6f869ebc7d70433fb460919a744895c4a4b434c", "11.14b"),
    "capture/devices.env": ("b400f112cf072edad9e438cac957d2bd41da696236c00a5f0f1f2e9f1bbe88aa", "11.14b"),
    "results/scores/run7d-score.txt": ("ed397bc254bee7c5ad62cd93847200019868d6d9f581905a365b00db1473e60b", "11.15"),
    "results/scores/run10d-confirm.txt": ("6f11e3faad18a1116421b2514afa76b93f91aa6e7388f60caf9f82ab565b689e", "11.30"),
    "results/scores/run10d-h5.txt": ("c3d012d85d5575dc5e2e04bb9620f52c543514b8188b7f4c6319d244ab1ffa77", "11.31"),
    "results/testbed/h7-20261029-ns.txt": ("684f376a7603961ab14d0fb5abd2742b514a9f680058de116338e2ed892db484", "11.28"),
    "results/testbed/cd-out/typical/abuse_bound_only.json": ("dddd2e01d9ed310b71c3bf3256fdddbcfdfc27877c128783de415f0549230c65", "11.39"),
    "results/testbed/cd-out/typical/abuse_bounded.json": ("b451ae3260074c4e7244fce18706de9b7278b55c0b0f188b27651f4d272aa4ba", "11.39"),
    "plugin/testbed/h8_confirm.py": ("cc733ee6f9c997eaac3e0b8b560a42cad637293b7f9088286878355641fe1a37", "11.61"),
    "results/testbed/cd-out/typical/abuse_unbounded.json": ("cf8ca97235181d910cce7a26dbe70506ca3e6ba38835ce833368582ab58cd5b2", "11.39"),
}


def main():
    bad = 0
    for rel, (want, section) in FROZEN.items():
        path = HERE / rel
        if not path.is_file():
            print(f"MISSING  {rel}")
            bad += 1
            continue
        got = hashlib.sha256(path.read_bytes()).hexdigest()
        ok = got == want
        bad += not ok
        print(f"{'OK      ' if ok else 'MISMATCH'} {rel}  (plan {section})")
    print(f"\n{len(FROZEN) - bad} of {len(FROZEN)} frozen files match the plan.")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()

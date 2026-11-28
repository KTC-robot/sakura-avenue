"""Generate byte and semantic fixtures from the shared JSON.

Usage: generate_vectors.py golden_vectors.json tuning_vectors.json out.hpp
"""

import json
from pathlib import Path
import sys

TUNING_KEYS = ("kp", "ki", "max_current", "speed_fraction", "slew_rpm_s")


def byte_row(hex_text: str) -> str:
    return "{{" + ",".join(str(b) for b in bytes.fromhex(hex_text)) + "}}"


def floats(v: dict, keys) -> str:
    return ",".join(str(float(v[k])) + "f" for k in keys)


vectors = json.loads(Path(sys.argv[1]).read_text())
tuning = json.loads(Path(sys.argv[2]).read_text())
rows = [byte_row(v["hex"]) for v in vectors]
packets = [
    "{"
    + str(v["sequence"])
    + "U,static_cast<sakura::Action>("
    + str(v["action"])
    + "),{"
    + floats(v, ("vx", "vy", "wz"))
    + "}}"
    for v in vectors
]
tuning_rows = [byte_row(v["hex"]) for v in tuning]
tuning_cases = [
    "{"
    + ("true" if v["kind"] == "reply" else "false")
    + ",static_cast<sakura::TuningResult>("
    + str(v["result"])
    + "),{"
    + floats(v, TUNING_KEYS)
    + "}}"
    for v in tuning
]
Path(sys.argv[3]).write_text(
    "constexpr std::array<std::array<uint8_t,20>,"
    + str(len(rows))
    + "> golden = {{"
    + ",".join(rows)
    + "}};\n"
    + "const std::array<sakura::Packet,"
    + str(len(rows))
    + "> expected = {{"
    + ",".join(packets)
    + "}};\n"
    + "struct TuningCase { bool reply; sakura::TuningResult result;"
    + " sakura::Tuning values; };\n"
    + "constexpr std::array<std::array<uint8_t,24>,"
    + str(len(tuning_rows))
    + "> tuning_golden = {{"
    + ",".join(tuning_rows)
    + "}};\n"
    + "const std::array<TuningCase,"
    + str(len(tuning_rows))
    + "> tuning_expected = {{"
    + ",".join(tuning_cases)
    + "}};\n"
)

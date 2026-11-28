"""Generate byte and semantic fixtures from the shared JSON."""

import json
from pathlib import Path
import sys


def array(hex_text: str) -> str:
    return "{" + ",".join(str(b) for b in bytes.fromhex(hex_text)) + "}"


def f32(value) -> str:
    return str(float(value)) + "f"


v = json.loads(Path(sys.argv[1]).read_text())
lines = []
commands = v["commands"]
lines.append(
    f"const std::array<std::array<uint8_t,sakura::command_size>,{len(commands)}>"
    " golden = {{" + ",".join("{" + array(c["hex"]) + "}" for c in commands) + "}};"
)
lines.append(
    f"const std::array<sakura::Packet,{len(commands)}> expected = {{{{"
    + ",".join(
        "{"
        + f"{c['sequence']}U,static_cast<sakura::Action>({c['action']}),"
        + "{"
        + ",".join(f32(c[k]) for k in ("vx", "vy", "wz"))
        + "}}"
        for c in commands
    )
    + "}};"
)
lines.append(
    "struct StatusVector { sakura::State state; uint8_t flags; uint32_t counter;"
)
lines.append(" std::array<uint8_t,sakura::status_size> bytes; };")
lines.append(
    f"const std::array<StatusVector,{len(v['statuses'])}> status_vectors = {{{{"
    + ",".join(
        f"{{static_cast<sakura::State>({s['state']}),{s['flags']},{s['counter']}U,"
        + "{"
        + array(s["hex"])
        + "}}"
        for s in v["statuses"]
    )
    + "}};"
)
lines.append(
    "struct ConfigVector { sakura::ConfigSet set; std::vector<uint8_t> bytes; };"
)
sets = []
for c in v["config_sets"]:
    entries = ",".join(f"{{{p},{f32(x)}}}" for p, x in c["params"])
    sets.append(
        f"{{{{{c['request_id']}U,{len(c['params'])},{{{{{entries}}}}}}},"
        + array(c["hex"])
        + "}"
    )
lines.append(
    f"const std::array<ConfigVector,{len(sets)}> config_vectors = {{{{"
    + ",".join(sets)
    + "}};"
)
lines.append(
    "struct AckVector { uint32_t request_id; sakura::ConfigResult result;"
    " std::array<uint8_t,sakura::config_ack_size> bytes; };"
)
lines.append(
    f"const std::array<AckVector,{len(v['config_acks'])}> ack_vectors = {{{{"
    + ",".join(
        f"{{{a['request_id']}U,static_cast<sakura::ConfigResult>({a['result']}),"
        + "{"
        + array(a["hex"])
        + "}}"
        for a in v["config_acks"]
    )
    + "}};"
)
Path(sys.argv[2]).write_text("#include <vector>\n" + "\n".join(lines) + "\n")

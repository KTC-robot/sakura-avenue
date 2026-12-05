"""オペレータ鍵(DTLS PSK)ファイルの読み書き。

形式はTOML: identity = "...", psk = "<64桁の16進>"。所有者以外が読めるファイルは
拒否する(ssh秘密鍵と同じ扱い)。鍵はリポジトリへ入れない(*.key はignore対象)。
"""

import os
import re
import secrets
import stat
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

PSK_SIZE = 32
# TOMLとC++の文字列リテラルへそのまま埋め込むため、記号を制限する。
IDENTITY = re.compile(r"[A-Za-z0-9._-]{1,64}")


@dataclass(frozen=True)
class OperatorKey:
    """受信側が受け付ける唯一のオペレータのidentityと鍵。"""

    identity: str
    psk: bytes = field(repr=False)

    def __post_init__(self):
        if not IDENTITY.fullmatch(self.identity):
            raise ValueError("identity must be 1..64 of [A-Za-z0-9._-]")
        if len(self.psk) != PSK_SIZE or not any(self.psk):
            raise ValueError("psk must be 32 non-zero bytes")


def load_key(path: str | Path) -> OperatorKey:
    """鍵ファイルを読む。

    Raises:
        PermissionError: グループ・他者に権限がある場合。
        OSError: 読めない場合。
        ValueError: 内容が不正な場合。
    """
    path = Path(path)
    if path.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise PermissionError(f"{path}: permissions too open (chmod 600)")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        return OperatorKey(str(data["identity"]), bytes.fromhex(data["psk"]))
    except (tomllib.TOMLDecodeError, KeyError, TypeError) as e:
        raise ValueError(f"{path}: invalid key file") from e


def write_key(path: str | Path, key: OperatorKey) -> None:
    """鍵ファイルを0600で新規作成する。既存ファイルは上書きしない。"""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(f'identity = "{key.identity}"\npsk = "{key.psk.hex()}"\n')


def generate_key(identity: str) -> OperatorKey:
    """暗号学的乱数で新しい鍵を作る。"""
    return OperatorKey(identity, secrets.token_bytes(PSK_SIZE))


def cpp_config(key: OperatorKey) -> str:
    """config.local.hpp へ貼る2行を返す。"""
    data = ", ".join(f"0x{b:02x}" for b in key.psk)
    return (
        f'constexpr const char *psk_identity = "{key.identity}";\n'
        f"constexpr std::array<uint8_t, 32> psk = {{{data}}};"
    )

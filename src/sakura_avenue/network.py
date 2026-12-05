"""入力処理から独立した、DTLS上の指令送信アダプター。Wi-Fi接続はOSが管理する。"""

from .command import DriveCommand
from .keys import OperatorKey
from .link import DtlsLink
from .protocol import (
    Action,
    ConfigAck,
    Packet,
    Param,
    Status,
    decode,
    encode_command,
    encode_config_set,
)


class UdpTransport:
    """認証セッション上で指令を送る。未確立の間は指令を送らずハンドシェイクを進める。

    連番(COMMAND)とSTATUSの順序はセッションごと。新しいセッションでは1から数え直す。
    """

    def __init__(self, host: str, port: int, key: OperatorKey, link=None):
        """送信先と鍵を設定する。linkはテスト用の差し替え。"""
        self.link = link if link is not None else DtlsLink(host, port, key)
        self._generation = 0
        self._sequence = 0
        self._status = 0

    @property
    def session(self) -> int | None:
        """確立済みセッションの番号(確立のたびに増える)。未確立ならNone。"""
        return self.link.generation if self.link.connected else None

    def _sync(self) -> None:
        if self.link.generation != self._generation:
            self._generation = self.link.generation
            self._sequence = self._status = 0

    def poll(self, now: float) -> list[Status | ConfigAck]:
        """受信とハンドシェイクを進め、届いたSTATUS・CONFIG_ACKを返す。

        古いSTATUS(順序の入れ替わり)と不正なメッセージは捨てる。
        """
        messages = []
        for data in self.link.step(now):
            self._sync()
            message = decode(data)
            if isinstance(message, Status):
                if message.counter <= self._status:
                    continue
                self._status = message.counter
            if message is not None:
                messages.append(message)
        self._sync()
        return messages

    def send(self, action: Action, command: DriveCommand = DriveCommand()) -> bool:
        """指令を送る。セッション未確立ならFalse。連番を使い切ったら張り直す。"""
        self._sync()
        if not self.link.connected:
            return False
        if self._sequence >= 0xFFFFFFFF:
            self.link.reset()
            return False
        packet = Packet(self._sequence + 1, action, command)
        data = encode_command(packet)
        if self.link.send(data):
            self._sequence = packet.sequence
            return True
        return False

    def send_config(self, request_id: int, params: dict[Param, float]) -> bool:
        """設定変更を要求する。受信側はDISARM中だけ受け付ける。"""
        return self.link.connected and self.link.send(
            encode_config_set(request_id, params)
        )

    def reset(self) -> None:
        """今のセッションを捨てて張り直す。"""
        self.link.reset()

    def close(self) -> None:
        """セッションとソケットを閉じる。"""
        self.link.close()

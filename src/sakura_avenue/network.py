"""入力処理から独立したUDP送信アダプター。Wi-Fi接続はOSが管理する。"""

import socket
from .protocol import (
    Packet,
    Status,
    Telemetry,
    Tuning,
    TuningReply,
    decode_status,
    decode_telemetry,
    decode_tuning_reply,
    encode,
    encode_tuning,
)


class UdpTransport:
    """入力処理から独立したUDP送信アダプター。"""

    def __init__(self, host: str, port: int, source_port: int = 0):
        """送信先と送信元ポートを設定する。source_port=0はOSによる自動割り当て。"""
        if not host or not 1 <= port <= 65535:
            raise ValueError("explicit destination required")
        if not 0 <= source_port <= 65535:
            raise ValueError("source port")
        self.destination = (host, port)
        self._replies: list[TuningReply] = []
        self._telemetry: list[Telemetry] = []
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.socket.bind(("0.0.0.0", source_port))
            self.socket.setblocking(False)
        except OSError:
            self.socket.close()
            raise

    def send(self, packet: Packet) -> None:
        """パケットを符号化して送信する。到達は保証しない。"""
        self.socket.sendto(encode(packet), self.destination)

    def send_tuning(self, tuning: Tuning) -> None:
        """調整要求を送信する。到達は保証しないので、応答を見て再送する。"""
        self.socket.sendto(encode_tuning(tuning), self.destination)

    def poll_status(self) -> list[Status]:
        """受信側からのハートビートを取り出す。送信先以外・不正なパケットは捨てる。

        調整応答("SP")は take_replies()、テレメトリ("SR")は take_telemetry() 用に
        保持する。テレメトリは10msごとに届くので、1回に多めに読む。
        """
        statuses = []
        for _ in range(64):
            try:
                data, source = self.socket.recvfrom(64)
            except (BlockingIOError, InterruptedError):
                break
            if source != self.destination:
                continue
            try:
                if data[:2] == b"SP":
                    self._replies.append(decode_tuning_reply(data))
                elif data[:2] == b"SR":
                    self._telemetry.append(decode_telemetry(data))
                else:
                    statuses.append(decode_status(data))
            except ValueError:
                continue
        return statuses

    def take_replies(self) -> list[TuningReply]:
        """poll_status() までに届いた調整応答を取り出す。"""
        replies, self._replies = self._replies, []
        return replies

    def take_telemetry(self) -> list[Telemetry]:
        """poll_status() までに届いたテレメトリを取り出す。"""
        telemetry, self._telemetry = self._telemetry, []
        return telemetry

    def close(self) -> None:
        """ソケットを解放する。"""
        self.socket.close()

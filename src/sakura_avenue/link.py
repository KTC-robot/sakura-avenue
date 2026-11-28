"""受信側(ESP32)とのDTLS 1.2 PSKリンク。ノンブロッキングで、送受信ループから毎周期呼ぶ。

暗号はmbedTLS(python-mbedtls)のDTLSのみ。許可する暗号スイートは
TLS-PSK-WITH-AES-128-GCM-SHA256だけ。ハンドシェイクが進まない・失敗した・
相手が閉じた場合は、新しいソケット(新しい送信元ポート)で張り直す。
"""

import socket
from collections.abc import Callable
import mbedtls.tls as tls
from mbedtls.exceptions import TLSError
from .keys import OperatorKey

CIPHER = "TLS-PSK-WITH-AES-128-GCM-SHA256"
RECORD_MAX = 2048


def configuration(key: OperatorKey) -> tls.DTLSConfiguration:
    """DTLS 1.2・PSK・AES-128-GCMに限定した設定を作る。"""
    return tls.DTLSConfiguration(
        validate_certificates=False,  # 証明書は使わない(PSKで相互認証する)
        ciphers=[CIPHER],
        lowest_supported_version=tls.DTLSVersion.DTLSv1_2,
        highest_supported_version=tls.DTLSVersion.DTLSv1_2,
        pre_shared_key=(key.identity, key.psk),
        anti_replay=True,
        handshake_timeout_min=0.2,
        handshake_timeout_max=1.6,
    )


def _udp(destination: tuple[str, int]) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind(("0.0.0.0", 0))
        sock.connect(destination)  # 送信先以外からのdatagramはOSが捨てる
        sock.setblocking(False)
    except OSError:
        sock.close()
        raise
    return sock


class DtlsLink:
    """DTLSクライアント。step()で受信・ハンドシェイク・再接続を進める。"""

    HANDSHAKE_TIMEOUT_S = 2.0

    def __init__(
        self,
        host: str,
        port: int,
        key: OperatorKey,
        open_socket: Callable[[tuple[str, int]], socket.socket] = _udp,
    ):
        """送信先と鍵を設定する。ソケットは最初のstep()で開く。"""
        if not host or not 1 <= port <= 65535:
            raise ValueError("explicit destination required")
        self.destination = (host, port)
        self._conf = configuration(key)
        self._open_socket = open_socket
        self._sock: socket.socket | None = None
        self._buffer = None
        self._started = 0.0
        self.connected = False
        self.generation = 0  # セッションを確立するたびに1増える

    def reset(self) -> None:
        """今のセッションを捨てる。次のstep()で張り直す。"""
        if self._buffer is not None and self.connected:
            try:
                self._buffer.shutdown()
                self._flush()
            except (TLSError, OSError):
                pass
        if self._sock is not None:
            self._sock.close()
        self._sock, self._buffer, self.connected = None, None, False

    close = reset

    def _flush(self) -> None:
        while True:
            out = self._buffer.peek_outgoing(RECORD_MAX)
            if not out:
                return
            self._buffer.consume_outgoing(len(out))
            try:
                self._sock.send(out)
            except OSError:
                return  # 未到達(ICMP)などは再送・期限に任せる

    def _handshake(self, now: float) -> None:
        try:
            # buffer APIのdo_handshake()は1手順ずつ進む。完了判定は非公開属性に
            # 頼るため、python-mbedtlsは2.10.1に固定している(上げるときは要確認)。
            while self._buffer._handshake_state is not tls.HandshakeStep.HANDSHAKE_OVER:
                self._buffer.do_handshake()
        except (tls.WantReadError, tls.WantWriteError, tls.HelloVerifyRequest):
            self._flush()
            if now - self._started > self.HANDSHAKE_TIMEOUT_S:
                self.reset()
            return
        except TLSError:
            self.reset()  # 鍵違い・相手の拒否
            return
        self._flush()
        self.connected = True
        self.generation += 1

    def _read(self, messages: list[bytes]) -> None:
        while True:
            try:
                data = self._buffer.read(RECORD_MAX)
            except tls.WantReadError:
                return
            except (TLSError, tls.RaggedEOF):
                self.reset()
                return
            if not data:  # 読める分が無い(終了通知はTLSErrorになる)
                return
            messages.append(data)

    def step(self, now: float) -> list[bytes]:
        """受信を処理しハンドシェイクを進める。届いたアプリメッセージを返す。

        Args:
            now: 単調時計[s]。
        """
        if self._sock is None:
            self._sock = self._open_socket(self.destination)
            self._buffer = tls.ClientContext(self._conf).wrap_buffers(None)
            self._started = now
            self.connected = False
        messages: list[bytes] = []
        for _ in range(16):
            if self._sock is None:
                break
            try:
                data = self._sock.recv(RECORD_MAX)
            except (BlockingIOError, InterruptedError):
                break
            except OSError:
                break  # 接続済みUDPのICMP通知。再送・期限に任せる
            self._buffer.receive_from_network(data)
            if self.connected:
                self._read(messages)
            else:
                self._handshake(now)
        if self._sock is not None and not self.connected:
            self._handshake(now)
        if self.connected:
            self._read(messages)  # 最後のハンドシェイクと同じ便で届いた分
        return messages

    def send(self, data: bytes) -> bool:
        """確立済みならアプリメッセージを1レコードで送る。到達は保証しない。"""
        if not self.connected:
            return False
        try:
            self._buffer.write(data)
        except TLSError:
            self.reset()
            return False
        self._flush()
        return True

"""受信側の設定値(PIゲインなど)を、反映が確認されるまで送り直す。

受信側はDISARM中だけ設定変更を受け付ける。反映を確認するまでARMしない。
新しいセッションでは受信側が再起動した可能性があるので、もう一度送る。
"""

import logging
from .protocol import ConfigAck, ConfigResult, Param, check_params

log = logging.getLogger(__name__)


class ConfigSync:
    """設定変更の要求1つ分の送信状態。paramsが空なら何もしない。"""

    RESEND_S = 0.2

    def __init__(self, params: dict[Param, float]):
        """paramsを検査する。範囲外ならValueError。"""
        if params:
            check_params(params)
        self.params = dict(params)
        self.pending = bool(params)
        self.failed = False
        self.request_id = 0
        self._last = float("-inf")

    def on_session(self) -> None:
        """新しいセッション。要求番号を変えて送り直す。"""
        if self.params:
            self.pending, self.failed = True, False
            self.request_id = (self.request_id + 1) & 0xFFFFFFFF
            self._last = float("-inf")

    def due(self, now: float) -> bool:
        """今回送るべきならTrue(送信時刻も記録する)。"""
        if not self.pending or self.failed or now - self._last < self.RESEND_S:
            return False
        self._last = now
        return True

    def on_ack(self, ack: ConfigAck) -> None:
        """受信側の応答を反映する。今の要求番号以外は無視する。"""
        if not self.pending or ack.request_id != self.request_id:
            return
        if ack.result == ConfigResult.APPLIED:
            self.pending = False
            log.info(
                "設定を反映しました: %s",
                " ".join(f"{p.name}={v:g}" for p, v in self.params.items()),
            )
        elif ack.result == ConfigResult.NOT_DISARMED:
            log.debug("受信側がDISARMでないため設定は保留されました")
        else:
            self.failed = True
            log.error("受信側が設定を拒否しました(%s)。ARMしません", ack.result.name)

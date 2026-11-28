from types import SimpleNamespace
import pytest
from sakura_avenue.command import DriveCommand
from sakura_avenue.keys import OperatorKey


class FakeTransport:
    """UdpTransportの代わり。送った指令を記録し、inbound(now)の結果を受信として返す。"""

    def __init__(self, inbound=None, session=1):
        self.inbound = inbound or (lambda now: [])
        self.session = session
        self.sent, self.configs, self.released = [], [], []
        self.resets = 0

    def __call__(self, *args):  # UdpTransport(host, port, key) の代わり
        return self

    def poll(self, now):
        return self.inbound(now)

    def send(self, action, command=DriveCommand()):
        if self.session is None:
            return False
        self.sent.append((action, command))
        return True

    def send_config(self, request_id, params):
        self.configs.append((request_id, dict(params)))
        return self.session is not None

    def reset(self):
        self.resets += 1

    def close(self):
        self.released.append("transport")

    @property
    def actions(self):
        return [a for a, _ in self.sent]


@pytest.fixture
def run_pilot(monkeypatch):
    """main()を偽のコントローラー・偽のトランスポート・偽の時計で動かす。"""

    def run(transport, argv, ticks, dt=0.02, released=None):
        import sakura_avenue.main as pilot

        clock, calls = {"t": 100.0}, {"n": 0}
        released = released if released is not None else []

        def read_events(timeout):
            calls["n"] += 1
            if calls["n"] > ticks:
                raise KeyboardInterrupt
            return []

        fake = SimpleNamespace(
            axis_info={},
            read_events=read_events,
            close=lambda: released.append("device"),
        )
        monkeypatch.setattr(pilot, "find_controller", lambda: fake)
        monkeypatch.setattr(pilot, "UdpTransport", transport)
        monkeypatch.setattr(
            pilot, "load_key", lambda path: OperatorKey("operator", b"\1" * 32)
        )
        monkeypatch.setattr(pilot.time, "monotonic", lambda: clock["t"])
        monkeypatch.setattr(
            pilot.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + dt)
        )
        base = ["sakura-pilot", "--host", "127.0.0.1", "--port", "50000"]
        monkeypatch.setattr("sys.argv", base + ["--key-file", "op.key"] + argv)
        pilot.main()
        return pilot, calls

    return run

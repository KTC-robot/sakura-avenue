#include "network/control_loop.hpp"
#include <cmath>
#include <stdexcept>
namespace sakura {
namespace {
constexpr float max_dt_s = 0.05f; ///< 制御間隔の上限[s]。
} // namespace
void ControlLoop::transport_fault() {
  receiver_.safety.fault();
  receiver_.demand = {};
  chassis_.reset();
}
CanFrame ControlLoop::step(uint64_t now, float dt, bool wifi_ok, bool can_ok,
                           bool interlock_ok) {
  bool healthy = wifi_ok && can_ok && interlock_ok && feedback_.fresh(now) &&
                 std::isfinite(dt) && dt > 0 && dt <= max_dt_s;
  receiver_.tick(now, healthy);
  Four measured{};
  for (int i = 0; i < 4; i++)
    measured[i] = feedback_.rpm[i];
  Safety &safety = receiver_.safety;
  if (safety.braking) {
    bool stopped = true;
    for (float v : measured)
      stopped &= std::fabs(v) < brake_release_rpm;
    // 異常時はtick()がFAULTにしてbrakingを消す。ここでは停止と時間で解除する。
    if (!healthy || stopped || now < safety.brake_since ||
        now - safety.brake_since >= brake_max_ms)
      safety.braking = false;
  }
  if (safety.braking) {
    if (!braking_)
      chassis_.begin_brake();
    braking_ = true;
    return current_frame(chassis_.brake(measured, dt));
  }
  braking_ = false;
  bool allowed = healthy && receiver_.safety.state == State::Armed;
  try {
    auto currents = chassis_.update(receiver_.demand, measured, dt, allowed);
    return current_frame(currents);
  } catch (const std::invalid_argument &) {
    transport_fault();
    return current_frame({});
  }
}
} // namespace sakura

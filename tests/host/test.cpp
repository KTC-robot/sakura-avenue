#include "control/chassis.hpp"
#include "control/vehicle_config.hpp"
#include "device/c620.hpp"
#include "network/control_loop.hpp"
#include "network/receiver.hpp"
#include "protocol/protocol.hpp"
#include "vectors.hpp"
#include <cassert>
#include <cmath>
#include <iostream>
#include <limits>
using namespace sakura;
bool near(float a, float b) { return std::abs(a - b) < 0.02f; }
// Synthetic geometry ONLY. Four drive directions 0, pi/2, pi, -pi/2.
std::array<WheelConfig, 4> fixture() {
  return {{{0, -1, 0, .1, 2, 1, 2},
           {1, 0, 1.57079632679f, .1, 2, 1, 0},
           {0, 1, 3.14159265359f, .1, 2, -1, 3},
           {-1, 0, -1.57079632679f, .1, 2, 1, 1}}};
}
// 実機の車体設定(vehicle_config.hpp)の回帰テスト。
void vehicle_config_test() {
  using namespace sakura::vehicle;
  Omni omni(wheels()); // rank 3を満たし、例外にならない
  Limits lim = kLimits;
  // 正規化1.0の各軸が、モーター最大RPM以内に収まる(スケールで潰れない)。
  float peak = 0;
  for (DriveCommand c : {DriveCommand{lim.vx, 0, 0}, DriveCommand{0, lim.vy, 0},
                         DriveCommand{0, 0, lim.wz}})
    for (float v : omni.motor_rpm(c))
      peak = std::max(peak, std::abs(v));
  assert(peak <= lim.max_motor_rpm * 1.05f);
  // 全開で最高速の80%が出る。過速度の閾値は最高速以上、電流上限は変えない。
  assert(near(lim.max_motor_rpm, kMotorMaxRpm * 0.8f));
  assert(peak >= lim.max_motor_rpm * 0.95f);
  assert(kOverspeedRpm >= kMotorMaxRpm);
  // 取り付け符号を外し、接線(反時計回り)方向の値で比べる。index = ID-1。
  auto tangential = [&](DriveCommand c) {
    auto r = omni.motor_rpm(c);
    for (auto &s : kSlots)
      r[s.id - 1] *= s.sign;
    return r;
  };
  // 位置角は前=+X、左=+Yの座標系と一致する(前左は x>0, y>0)。
  auto w = wheels();
  assert(w[0].x_m > 0 && w[0].y_m > 0);
  assert(w[1].x_m > 0 && w[1].y_m < 0);
  assert(w[2].x_m < 0 && w[2].y_m > 0);
  assert(w[3].x_m < 0 && w[3].y_m < 0);
  // 前進: 左2輪(ID3,ID2)は負、右2輪(ID1,ID4)は正、大きさは等しい。
  auto f = tangential({0.08f, 0, 0});
  assert(f[2] < 0 && f[1] < 0 && f[0] > 0 && f[3] > 0);
  assert(near(std::abs(f[0]), std::abs(f[1])));
  // 旋回は4輪が同符号で等しい大きさ(接線駆動)。
  auto y = tangential({0, 0, 0.32f});
  for (int i = 1; i < 4; i++)
    assert(y[i] * y[0] > 0 && near(std::abs(y[i]), std::abs(y[0])));
  // 左移動: 前2輪(ID3,ID1)は正、後2輪(ID2,ID4)は負。
  auto l = tangential({0, 0.08f, 0});
  assert(l[2] > 0 && l[0] > 0 && l[1] < 0 && l[3] < 0);
  // 全IDがちょうど1度ずつ使われる。
  bool used[4] = {};
  for (auto &s : kSlots)
    used[s.id - 1] = true;
  assert(used[0] && used[1] && used[2] && used[3]);
}
// ハートビート(状態通知)の固定バイト列。protocol/specification.md と同じ値。
void status_test() {
  std::array<uint8_t, status_size> b{};
  encode_status(State::Armed,
                status_wifi | status_can | status_feedback | status_interlock,
                0x01020304U, b);
  const uint8_t armed[] = {'S', 'T', 1, 1, 0x0f, 0, 1, 2, 3, 4};
  for (size_t i = 0; i < b.size(); i++)
    assert(b[i] == armed[i]);
  encode_status(State::Fault, status_wifi, 0, b);
  const uint8_t fault[] = {'S', 'T', 1, 3, 0x01, 0, 0, 0, 0, 0};
  for (size_t i = 0; i < b.size(); i++)
    assert(b[i] == fault[i]);
}
// テレメトリの固定バイト列。protocol/specification.md と tests/test_telemetry.py
// と同じ値。
void telemetry_test() {
  std::array<uint8_t, telemetry_size> b{};
  encode_telemetry(State::Armed, false, 0x01020304U, {100, -100, 0, 7326},
                   {90, -95, 1, -1}, {500, -500, 0, -3000}, b);
  const uint8_t armed[] = {'S',  'R',  1,    1,    1,    2,    3,    4,
                           0x00, 0x64, 0xff, 0x9c, 0x00, 0x00, 0x1c, 0x9e,
                           0x00, 0x5a, 0xff, 0xa1, 0x00, 0x01, 0xff, 0xff,
                           0x01, 0xf4, 0xfe, 0x0c, 0x00, 0x00, 0xf4, 0x48};
  for (size_t i = 0; i < b.size(); i++)
    assert(b[i] == armed[i]);
  encode_telemetry(State::Disarm, true, 7, {}, {}, {}, b);
  assert(b[3] == telemetry_braking && b[7] == 7 && b[8] == 0);
}
// 調整値の範囲・速度上限への変換・可変電流上限のanti-windup。
void tuning_test() {
  using namespace sakura::vehicle;
  Tuning d = default_tuning();
  assert(valid_tuning(d));
  assert(d.kp == kSpeedKp && d.ki == kSpeedKi && d.max_current == kMaxCurrent);
  auto with = [&](float Tuning::*field, float value) {
    Tuning t = d;
    t.*field = value;
    return valid_tuning(t);
  };
  assert(with(&Tuning::kp, 20));
  assert(!with(&Tuning::kp, 20.01f));
  assert(!with(&Tuning::ki, -0.01f));
  assert(!with(&Tuning::ki, NAN));
  assert(!with(&Tuning::max_current, 99));
  assert(with(&Tuning::max_current, 3000));
  assert(!with(&Tuning::max_current, 3001));
  // 速度・加減速は既定値より上げられない。
  assert(!with(&Tuning::speed_fraction, 0.81f));
  assert(!with(&Tuning::speed_fraction, 0.04f));
  assert(!with(&Tuning::slew_rpm_s, kSlewRpmPerS + 1));
  assert(!with(&Tuning::slew_rpm_s, 499));
  Tuning half = d;
  half.speed_fraction = kSpeedFraction / 2;
  half.slew_rpm_s = 1000;
  Limits l = tuned_limits(half);
  assert(near(l.max_motor_rpm, kLimits.max_motor_rpm / 2));
  assert(near(l.vx, kLimits.vx / 2) && near(l.wz, kLimits.wz / 2));
  assert(l.slew_rpm_s == 1000 && l.deadzone == kLimits.deadzone);
  // 範囲外は適用せず例外。chassisの上限は変わらない。
  Chassis body(wheels(), kLimits);
  Tuning bad = d;
  bad.kp = 100;
  bool threw = false;
  try {
    apply_tuning(bad, body);
  } catch (const std::invalid_argument &) {
    threw = true;
  }
  assert(threw);
  apply_tuning(half, body);
  // 電流上限1500では、出力が1500に張り付いた後は積分が増えない。
  SpeedController pi;
  pi.setCurrentLimit(1500);
  auto first = pi.update(10000, 0, 1);
  assert(first.currentCommand == 1500 && near(first.integral, 0));
  pi.reset();
  pi.setCurrentLimit(10000); // 参考上限3000を超える指定は3000に丸める
  assert(pi.update(10000, 0, 1).currentCommand == 3000);
}
// 調整要求/応答の固定バイト列と、受信器での受理条件。
void tuning_protocol_test() {
  for (size_t i = 0; i < tuning_golden.size(); i++) {
    const auto &want = tuning_expected[i];
    std::array<uint8_t, tuning_size> out{};
    if (want.reply) {
      encode_tuning_reply(want.result, want.values, out);
    } else {
      encode_tuning(want.values, out);
      Tuning got{};
      assert(decode_tuning(tuning_golden[i].data(), tuning_size, got));
      assert(got.kp == want.values.kp && got.ki == want.values.ki &&
             got.max_current == want.values.max_current &&
             got.speed_fraction == want.values.speed_fraction &&
             got.slew_rpm_s == want.values.slew_rpm_s);
      assert(!decode_tuning(tuning_golden[i].data(), tuning_size - 1, got));
    }
    assert(out == tuning_golden[i]);
  }
  auto request = tuning_golden[0];
  auto send = [](Receiver &rx, const uint8_t *b, size_t n, uint64_t now) {
    return rx.receive("127.0.0.1", 1234, b, n, now, true);
  };
  auto command = [&](Receiver &rx, Packet p, uint64_t now) {
    std::array<uint8_t, 20> b{};
    assert(encode(p, b));
    return send(rx, b.data(), b.size(), now);
  };
  Receiver rx("127.0.0.1", 1234);
  // 起動直後(DISARM)は受理。安全状態・連番・受信期限は変えない。
  send(rx, request.data(), request.size(), 0);
  assert(rx.tuning && rx.tuning->result == TuningResult::Applied);
  assert(rx.tuning->values.speed_fraction == 0.5f);
  rx.tuning.reset();
  command(rx, {0, Action::Disarm, {}}, 1);
  send(rx, request.data(), request.size(), 150);
  rx.tick(182, true); // 最後の指令(1ms)から181ms。SGは期限を延ばさない。
  assert(rx.safety.state == State::Fault);
  // ARMED中は拒否する。
  Receiver armed("127.0.0.1", 1234);
  command(armed, {0, Action::Disarm, {}}, 0);
  assert(command(armed, {1, Action::Arm, {}}, 1));
  send(armed, request.data(), request.size(), 2);
  assert(armed.tuning && armed.tuning->result == TuningResult::NotDisarmed);
  assert(armed.safety.state == State::Armed);
  // ブレーキ中も拒否する。
  command(armed, {2, Action::Brake, {}}, 3);
  assert(armed.safety.braking && armed.safety.state == State::Disarm);
  send(armed, request.data(), request.size(), 4);
  assert(armed.tuning->result == TuningResult::NotDisarmed);
  // 範囲外は拒否するがFAULTにはしない。
  Receiver range("127.0.0.1", 1234);
  Tuning high = default_tuning();
  high.kp = 1000;
  std::array<uint8_t, tuning_size> b{};
  encode_tuning(high, b);
  send(range, b.data(), b.size(), 0);
  assert(range.tuning && range.tuning->result == TuningResult::OutOfRange);
  assert(range.safety.state == State::Disarm);
  // 長さ・予約の不正はFAULT。
  Receiver malformed("127.0.0.1", 1234);
  send(malformed, request.data(), request.size() - 1, 0);
  assert(malformed.safety.state == State::Fault && !malformed.tuning);
  Receiver reserved("127.0.0.1", 1234);
  auto r = request;
  r[3] = 1;
  send(reserved, r.data(), r.size(), 0);
  assert(reserved.safety.state == State::Fault);
}
// 強制停止: 状態遷移、ブレーキ電流の向き、解除条件。
void brake_test() {
  Safety s;
  // ARMED以外ではブレーキしない。FAULTはBRAKEで解除しない。
  s.accept({0, Action::Brake, {}}, 0, true);
  assert(s.state == State::Disarm && !s.braking);
  s.fault();
  s.accept({1, Action::Brake, {}}, 1, true);
  assert(s.state == State::Fault && !s.braking);
  s.accept({2, Action::Disarm, {}}, 2, true);
  assert(s.accept({3, Action::Arm, {}}, 3, true));
  s.accept({4, Action::Brake, {}}, 4, true);
  assert(s.state == State::Disarm && s.braking && s.brake_since == 4);
  // ブレーキ後はニュートラルDISARMを経ないとARMできない。
  assert(!s.accept({5, Action::Arm, {}}, 5, true));
  s.accept({6, Action::Disarm, {}}, 6, true);
  assert(s.braking); // DISARMではブレーキを止めない
  assert(s.accept({7, Action::Arm, {}}, 7, true));
  assert(!s.braking);
  s.accept({8, Action::Brake, {}}, 8, true);
  s.tick(200, true); // 受信が途絶えたらFAULT、ブレーキも終わる
  assert(s.state == State::Fault && !s.braking);
  // STOP中のBRAKEはブレーキしない。
  Safety st;
  st.accept({0, Action::Disarm, {}}, 0, true);
  assert(st.accept({1, Action::Arm, {}}, 1, true));
  st.accept({2, Action::Stop, {}}, 2, true);
  st.accept({3, Action::Brake, {}}, 3, true);
  assert(st.state == State::Disarm && !st.braking);
  // ブレーキ開始で通常PIの積分も消える(ブレーキ中にARMしても走行時の積分が残らない)。
  Chassis wound(fixture(), {1, 1, 1, 100, 100000, .08});
  wound.update({1, 0, 0}, {}, 1, true);
  wound.begin_brake();
  for (auto c : wound.update({}, {}, .005f, true))
    assert(c == 0);

  Receiver rx("127.0.0.1", 1234);
  Feedback fb;
  auto spin = [&](int16_t rpm, uint64_t now) {
    for (int i = 0; i < 4; i++) {
      CanFrame f;
      f.id = 0x201 + i;
      f.size = 8;
      auto u = static_cast<uint16_t>(rpm);
      f.data[2] = u >> 8;
      f.data[3] = u & 255;
      fb.receive(f, now);
    }
  };
  Chassis body(fixture(), {1, 1, 1, 100, 10000, .08});
  body.set_brake(10, 3, 1500);
  ControlLoop loop(rx, body, fb);
  uint32_t seq = 0;
  auto deliver = [&](Action a, uint64_t now) {
    std::array<uint8_t, 20> b{};
    Packet p{seq++, a, {}};
    assert(encode(p, b));
    rx.receive("127.0.0.1", 1234, b.data(), 20, now, true);
  };
  auto current = [](const CanFrame &f, int i) {
    return static_cast<int16_t>(uint16_t(f.data[2 * i]) << 8 |
                                f.data[2 * i + 1]);
  };
  spin(1000, 0);
  deliver(Action::Disarm, 0);
  deliver(Action::Arm, 1);
  deliver(Action::Brake, 2);
  spin(1000, 3);
  auto f = loop.step(3, .005f, true, true, true);
  // 正転中は負の電流で止める。10*(0-1000)を1500で制限。
  for (int i = 0; i < 4; i++)
    assert(current(f, i) == -1500);
  // 逆転中は正の電流。
  spin(-500, 4);
  deliver(Action::Brake, 4);
  f = loop.step(5, .005f, true, true, true);
  for (int i = 0; i < 4; i++)
    assert(current(f, i) > 0);
  // 全輪が100RPM未満になったら解除してゼロ電流。続くBRAKEでは再開しない。
  spin(50, 6);
  f = loop.step(6, .005f, true, true, true);
  assert(!rx.safety.braking);
  for (auto b : f.data)
    assert(b == 0);
  spin(1000, 7);
  deliver(Action::Brake, 7);
  f = loop.step(8, .005f, true, true, true);
  assert(!rx.safety.braking);
  for (auto b : f.data)
    assert(b == 0);
  // 回り続けても1秒で解除する。
  Receiver rx2("127.0.0.1", 1234);
  ControlLoop loop2(rx2, body, fb);
  seq = 0;
  auto deliver2 = [&](Action a, uint64_t now) {
    std::array<uint8_t, 20> b{};
    Packet p{seq++, a, {}};
    assert(encode(p, b));
    rx2.receive("127.0.0.1", 1234, b.data(), 20, now, true);
  };
  deliver2(Action::Disarm, 10);
  deliver2(Action::Arm, 11);
  deliver2(Action::Brake, 12);
  uint64_t t = 12;
  for (; t < 1011; t += 5) {
    spin(1000, t);
    deliver2(Action::Brake, t);
    loop2.step(t, .005f, true, true, true);
    assert(rx2.safety.braking);
  }
  spin(1000, 1012);
  deliver2(Action::Brake, 1012);
  f = loop2.step(1012, .005f, true, true, true);
  assert(!rx2.safety.braking);
  for (auto b : f.data)
    assert(b == 0);
  // CAN異常などで不健全になったら、ブレーキをやめてFAULT・ゼロ電流。
  Receiver rx3("127.0.0.1", 1234);
  ControlLoop loop3(rx3, body, fb);
  seq = 0;
  for (Action a : {Action::Disarm, Action::Arm, Action::Brake}) {
    std::array<uint8_t, 20> b{};
    Packet p{seq++, a, {}};
    assert(encode(p, b));
    rx3.receive("127.0.0.1", 1234, b.data(), 20, 2000, true);
  }
  spin(1000, 2001);
  assert(rx3.safety.braking);
  f = loop3.step(2001, .005f, true, false, true);
  assert(!rx3.safety.braking && rx3.safety.state == State::Fault);
  for (auto b : f.data)
    assert(b == 0);
}
int main() {
  status_test();
  telemetry_test();
  vehicle_config_test();
  tuning_test();
  tuning_protocol_test();
  brake_test();
  auto wheels = fixture();
  Omni omni(wheels);
  auto fwd = omni.motor_rpm({1, 0, 0});
  float k = 60 / (2 * 3.14159265359f) * 20;
  assert(near(fwd[2], k) && near(fwd[3], k) && near(fwd[0], 0) &&
         near(fwd[1], 0));
  auto left = omni.motor_rpm({0, 1, 0});
  assert(near(left[0], k) && near(left[1], -k));
  auto yaw = omni.motor_rpm({0, 0, 1});
  assert(near(yaw[0], k) && near(yaw[1], k) && near(yaw[2], k) &&
         near(yaw[3], -k));
  for (int bad = 0; bad < 6; bad++) {
    auto w = fixture();
    if (bad == 0)
      w[0].radius_m = 0;
    if (bad == 1)
      w[0].gear_ratio = -1;
    if (bad == 2)
      w[0].motor_index = w[1].motor_index;
    if (bad == 3)
      for (auto &x : w)
        x.drive_angle_rad = 0;
    if (bad == 4)
      w[0].motor_sign = 0;
    if (bad == 5)
      w[0].x_m = std::numeric_limits<float>::quiet_NaN();
    bool threw = false;
    try {
      Omni invalid(w);
    } catch (const std::invalid_argument &) {
      threw = true;
    }
    assert(threw);
  }
  SpeedController pi;
  assert(pi.update(100, 0, .1f).currentCommand == 102);
  auto sat = pi.update(10000, 0, 1);
  assert(sat.currentCommand == 3000 && near(sat.integral, 10));
  pi.reset();
  assert(pi.update(-10000, 0, 1).currentCommand == -3000);
  assert(pi.update(0, 0, 1).integral == 0);
  assert(pi.update(NAN, 0, .1).currentCommand == 0);
  Chassis chassis(fixture(), {1, 1, 1, 100, 50, .08});
  auto currents = chassis.update({1, 0, 0}, {}, .1, true);
  assert(currents[2] > 0);
  assert(near(chassis.targets()[2], 5));
  currents = chassis.update({1, 0, 0}, {}, .1, false);
  for (auto c : currents)
    assert(c == 0);
  for (float t : chassis.targets())
    assert(t == 0);
  auto frame = current_frame({30000, -30000, 1, -1});
  assert(frame.id == 0x200 && frame.size == 8);
  assert(frame.data[0] == 0x0b && frame.data[1] == 0xb8 &&
         frame.data[2] == 0xf4 && frame.data[3] == 0x48);
  Feedback fb;
  assert(!fb.fresh(0));
  for (int i = 0; i < 4; i++) {
    CanFrame f;
    f.id = 0x201 + i;
    f.size = 8;
    f.data[2] = 0xff;
    f.data[3] = 0x9c;
    assert(fb.receive(f, 0));
    assert(fb.rpm[i] == -100);
  }
  assert(fb.fresh(100) && !fb.fresh(101));
  frame.extended = true;
  assert(!fb.receive(frame, 0));
  size_t vector_index = 0;
  for (auto bytes : golden) {
    Packet p;
    assert(decode(bytes.data(), bytes.size(), p));
    const auto &want = expected[vector_index++];
    assert(p.sequence == want.sequence && p.action == want.action &&
           p.command.vx == want.command.vx && p.command.vy == want.command.vy &&
           p.command.wz == want.command.wz);
    std::array<uint8_t, 20> out{};
    assert(encode(want, out) && bytes == out);
    assert(!decode(bytes.data(), 19, p));
    bytes[2] = 2;
    assert(!decode(bytes.data(), 20, p));
  }
  Safety safety;
  assert(!safety.accept({0, Action::Arm, {}}, 0, true));
  assert(!safety.accept({1, Action::Disarm, {}}, 1, true));
  assert(safety.accept({2, Action::Arm, {}}, 2, true));
  safety.tick(183, true);
  assert(safety.state == State::Fault);
  assert(!safety.accept({3, Action::Arm, {}}, 184, true));
  assert(!safety.accept({4, Action::Disarm, {}}, 185, true));
  assert(safety.accept({5, Action::Arm, {}}, 186, true));
  assert(!safety.accept({5, Action::Drive, {1, 0, 0}}, 187, true));
  assert(safety.state == State::Fault);
  safety.accept({6, Action::Disarm, {}}, 188, true);
  assert(safety.accept({7, Action::Arm, {}}, 189, true));
  safety.accept({8, Action::Stop, {}}, 190, true);
  assert(safety.state == State::Stop);
  assert(!safety.accept({9, Action::Arm, {}}, 191, true));
  safety.tick(192, false);
  assert(safety.state == State::Fault);
  Safety wrap;
  wrap.accept({0xffffffffU, Action::Disarm, {}}, 0, true);
  assert(wrap.accept({0, Action::Arm, {}}, 1, true));
  Receiver rx("127.0.0.1", 1234);
  assert(!rx.receive("127.0.0.2", 1234, golden[0].data(), 20, 0, true));
  rx.receive("127.0.0.1", 1234, golden[0].data(), 20, 0, true);
  assert(rx.receive("127.0.0.1", 1234, golden[1].data(), 20, 1, true));
  rx.receive("127.0.0.1", 1234, golden[2].data(), 20, 2, true);
  assert(rx.demand.vx == 1);
  rx.tick(183, true);
  assert(neutral(rx.demand));

  Receiver integrated("127.0.0.1", 1234);
  Feedback feedback;
  for (int i = 0; i < 4; i++) {
    CanFrame f;
    f.id = 0x201 + i;
    f.size = 8;
    feedback.receive(f, 0);
  }
  Chassis body(fixture(), {1, 1, 1, 100, 10000, .08});
  ControlLoop loop(integrated, body, feedback);
  auto deliver = [&](Packet p, uint64_t now) {
    std::array<uint8_t, 20> b{};
    assert(encode(p, b));
    return integrated.receive("127.0.0.1", 1234, b.data(), 20, now, true);
  };
  deliver({0, Action::Disarm, {}}, 0);
  assert(deliver({1, Action::Arm, {}}, 1));
  deliver({2, Action::Drive, {1, 0, 0}}, 2);
  auto moving = loop.step(3, .005, true, true, true);
  assert(moving.data[5] != 0);
  assert(near(body.targets()[2], 50));
  // Feedback loss must immediately bypass slew and reset integral/targets.
  auto stopped = loop.step(101, .005, true, true, true);
  for (auto b : stopped.data)
    assert(b == 0);
  for (float t : body.targets())
    assert(t == 0);
  assert(integrated.safety.state == State::Fault);
  assert(!deliver({3, Action::Arm, {}}, 102));
  loop.transport_fault();
  assert(neutral(integrated.demand));
  Chassis scaled(fixture(), {1, 1, 1, 100, 100000, .08});
  scaled.update({1, 1, 0}, {}, 1, true);
  for (float t : scaled.targets())
    assert(std::abs(t) <= 100.001f);
  Packet malformed;
  auto bad = golden[2];
  bad[8] = 0x7f;
  bad[9] = 0xc0;
  bad[10] = 0;
  bad[11] = 0;
  assert(!decode(bad.data(), 20, malformed));
  std::cout << "All host control checks passed\n";
}

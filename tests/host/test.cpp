#include "control/chassis.hpp"
#include "control/vehicle_config.hpp"
#include "device/c620.hpp"
#include "protocol/protocol.hpp"
#include "vectors.hpp"
#include <algorithm>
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
// アプリメッセージの固定バイト列。protocol/golden_vectors.json と同じ値。
void message_vectors_test() {
  size_t index = 0;
  for (auto bytes : golden) {
    Packet p;
    assert(decode_command(bytes.data(), bytes.size(), p));
    const auto &want = expected[index++];
    assert(p.sequence == want.sequence && p.action == want.action &&
           p.command.vx == want.command.vx && p.command.vy == want.command.vy &&
           p.command.wz == want.command.wz);
    std::array<uint8_t, command_size> out{};
    assert(encode_command(want, out) && bytes == out);
    assert(!decode_command(bytes.data(), command_size - 1, p));
    bytes[1] = 1; // 旧version
    assert(!decode_command(bytes.data(), command_size, p));
  }
  for (const auto &v : status_vectors) {
    std::array<uint8_t, status_size> b{};
    encode_status(v.state, v.flags, v.counter, b);
    assert(b == v.bytes);
  }
  for (const auto &v : config_vectors) {
    ConfigSet c;
    assert(decode_config_set(v.bytes.data(), v.bytes.size(), c));
    assert(c.request_id == v.set.request_id && c.count == v.set.count);
    for (size_t i = 0; i < c.count; i++)
      assert(c.entries[i].param == v.set.entries[i].param &&
             c.entries[i].value == v.set.entries[i].value);
    uint8_t out[64];
    size_t n = encode_config_set(v.set, out, sizeof(out));
    assert(n == v.bytes.size() &&
           std::equal(v.bytes.begin(), v.bytes.end(), out));
    assert(!decode_config_set(v.bytes.data(), v.bytes.size() - 1, c));
  }
  for (const auto &v : ack_vectors) {
    std::array<uint8_t, config_ack_size> b{};
    encode_config_ack(v.request_id, v.result, b);
    assert(b == v.bytes);
  }
  // 範囲検査: 1つでも不正なら全体を拒否する。
  ConfigSet c;
  c.count = 2;
  c.entries[0] = {param_id(Param::SpeedKp), 10};
  c.entries[1] = {param_id(Param::SpeedKi), 3};
  assert(validate_config(c) == ConfigResult::Applied);
  c.entries[1].value = speed_ki_max + 1;
  assert(validate_config(c) == ConfigResult::OutOfRange);
  c.entries[1].value = std::numeric_limits<float>::quiet_NaN();
  assert(validate_config(c) == ConfigResult::OutOfRange);
  c.entries[1] = {param_id(Param::SpeedKp), 1};
  assert(validate_config(c) == ConfigResult::Malformed); // 重複
  c.entries[1] = {99, 1};
  assert(validate_config(c) == ConfigResult::UnknownParam);
}
int main() {
  message_vectors_test();
  vehicle_config_test();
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
  Safety safety;
  assert(!safety.accept({0, Action::Arm, {}}, 0, true));
  assert(!safety.accept({1, Action::Disarm, {}}, 1, true));
  assert(safety.accept({2, Action::Arm, {}}, 2, true));
  safety.tick(183, true);
  assert(safety.state == State::Fault);
  assert(!safety.accept({3, Action::Arm, {}}, 184, true));
  assert(!safety.accept({4, Action::Disarm, {}}, 185, true));
  assert(safety.accept({5, Action::Arm, {}}, 186, true));
  // 新しい認証セッションは、ARMEDをFAULTにしニュートラル確認を取り消す。
  safety.new_session();
  assert(safety.state == State::Fault);
  assert(!safety.accept({6, Action::Arm, {}}, 187, true));
  safety.accept({6, Action::Disarm, {}}, 188, true);
  assert(safety.accept({7, Action::Arm, {}}, 189, true));
  safety.accept({8, Action::Stop, {}}, 190, true);
  assert(safety.state == State::Stop);
  assert(!safety.accept({9, Action::Arm, {}}, 191, true));
  safety.tick(192, false);
  assert(safety.state == State::Fault);
  Chassis scaled(fixture(), {1, 1, 1, 100, 100000, .08});
  scaled.update({1, 1, 0}, {}, 1, true);
  for (float t : scaled.targets())
    assert(std::abs(t) <= 100.001f);
  Packet malformed;
  auto bad = golden[2];
  bad[7] = 0x7f; // vx = NaN
  bad[8] = 0xc0;
  bad[9] = 0;
  bad[10] = 0;
  assert(!decode_command(bad.data(), bad.size(), malformed));
  std::cout << "All host control checks passed\n";
}

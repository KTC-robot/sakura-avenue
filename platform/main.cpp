/**
 * @file main.cpp
 * @brief 本番ファーム: Wi-Fi/UDP受信、安全状態、4輪オムニ制御、CAN送信を結合する。
 *
 * 起動時は必ずDISARM。駆動には、全C620のフィードバック・Wi-Fi・CAN・インターロックが
 * 健全な状態で、Piからのニュートラル DISARM → 明示ARM → DRIVE が必要。
 * 異常時はFAULTとなりゼロ電流を送る。復帰も同じ手順(DISARM→ARM)。
 * ARMED中にBRAKE(強制停止)を受けるとDISARMへ移り、全輪をブレーキしてから
 * ゼロ電流にする。調整値(SG)はDISARM中だけ受理し、NVSへ保存する。
 *
 * 認証・リプレイ保護は未実装(docs/network.md)。物理非常停止を必ず併用すること。
 */
#include "control/tuning.hpp"
#include "control/vehicle_config.hpp"
#include "device/twai_bus.hpp"
#include "network/control_loop.hpp"
#include "network/udp_socket.hpp"
#include "network/wifi_station.hpp"
#include "storage/tuning_store.hpp"
#include <Arduino.h>
#include <algorithm>
#include <array>
#include <cmath>
#include <optional>
#if __has_include("config.local.hpp")
#include "config.local.hpp"
#else
#include "config.example.hpp"
#endif

namespace {
using namespace sakura;
using namespace sakura::vehicle;

constexpr uint32_t kPeriodUs = 5000;         // 制御周期 5ms(200Hz)
constexpr uint32_t kFeedbackTimeoutMs = 100; // 全C620のFB期限
// 接続試行(5GHzスキャン〜IP取得)が終わる前に reconnect() で打ち切らないよう長めにとる。
constexpr uint32_t kWifiRetryMs = 15000;
constexpr uint32_t kCanRecoverMs = 500;
constexpr uint32_t kStatusMs = 1000;
constexpr uint32_t kHeartbeatMs = 1000; // ESP→Pi 状態通知の周期
constexpr uint32_t kTelemetryMs = 10;   // ESP→Pi テレメトリの周期(駆動中のみ)

TwaiBus bus;
Feedback feedback;
WifiStation wifi;
std::optional<UdpSocket> udp;
std::optional<Receiver> receiver;
std::optional<Chassis> chassis;
std::optional<ControlLoop> loop_;

bool wifiStarted = false, wifiWasUp = false, wasActive = false;
bool configOk = false;
Tuning tuning = default_tuning(); ///< 現在使っている調整値。
int stopFrames = 0;
uint32_t lastWifiTry = 0, lastRecover = 0, lastStatus = 0, lastHeartbeat = 0,
         heartbeatCount = 0;
uint32_t lastStepUs = 0;
uint64_t lastTelemetry = 0;
uint32_t telemetryCount = 0;
uint32_t maxGapMs = 0; ///< 直近の状態表示以降の、指令の最大受信間隔[ms]。
State loggedState = State::Disarm;

bool interlockOk() {
  if (kInterlockGpio < 0)
    return true; // 未配線: 駆動電源の物理遮断のみに依存
  return (digitalRead(kInterlockGpio) == HIGH) == kInterlockActiveHigh;
}

/**
 * @brief C620電流フレームの各指令を、電流上限limitへ絞る。
 */
/**
 * @brief 送信した電流フレームと目標・実測RPMをPiへ送る(自動ゲイン調整用)。
 * @note 情報用。送信失敗は無視し、制御には影響させない。
 */
void sendTelemetry(const CanFrame &frame) {
  std::array<int16_t, 4> target{}, current{};
  auto targets = chassis->targets();
  for (int i = 0; i < 4; i++) {
    float t = std::clamp(targets[i], -32767.0f, 32767.0f);
    target[i] = static_cast<int16_t>(std::lround(t));
    current[i] = static_cast<int16_t>(uint16_t(frame.data[2 * i]) << 8 |
                                      frame.data[2 * i + 1]);
  }
  std::array<uint8_t, telemetry_size> b;
  encode_telemetry(receiver->safety.state, receiver->safety.braking,
                   telemetryCount++, target, feedback.rpm, current, b);
  udp->send_to(config::peer_ip, config::peer_port, b.data(), b.size());
}

void limitCurrents(CanFrame &frame, int16_t limit) {
  for (int i = 0; i < 4; i++) {
    int16_t c = static_cast<int16_t>(uint16_t(frame.data[2 * i]) << 8 |
                                     frame.data[2 * i + 1]);
    c = std::clamp<int16_t>(c, -limit, limit);
    uint16_t u = static_cast<uint16_t>(c);
    frame.data[2 * i] = u >> 8;
    frame.data[2 * i + 1] = u & 255;
  }
}

const char *stateName(State s) {
  switch (s) {
  case State::Disarm:
    return "DISARM";
  case State::Armed:
    return "ARMED";
  case State::Stop:
    return "STOP";
  case State::Fault:
    return "FAULT";
  }
  return "?";
}

void printTuning(const char *label, const Tuning &t) {
  Serial.printf("[sakura] %s kp=%.3f ki=%.3f max_current=%.0f "
                "speed_fraction=%.3f slew=%.0f\n",
                label, t.kp, t.ki, t.max_current, t.speed_fraction,
                t.slew_rpm_s);
}

/**
 * @brief 受信した調整要求を処理し、Piへ応答する。
 * 受理できるものは適用・保存する。NVS書き込みでループが止まるので、
 * CAN送信の後に呼び、ARM/ブレーキ直後のゼロ電流フレームを送り終えるまで
 * 保留する。戻った後の制御周期は改めて数え直す。
 */
void handleTuning() {
  if (!receiver->tuning || wasActive || stopFrames > 0)
    return;
  TuningRequest request = *receiver->tuning;
  receiver->tuning.reset();
  // 受信から適用までに状態が変わっていれば拒否する。
  if (request.result == TuningResult::Applied &&
      (receiver->safety.state != State::Disarm || receiver->safety.braking))
    request.result = TuningResult::NotDisarmed;
  if (request.result == TuningResult::Applied) {
    try {
      apply_tuning(request.values, *chassis);
      tuning = request.values;
      bool saved = save_tuning(tuning);
      printTuning(saved ? "調整値を適用・保存" : "調整値を適用(保存失敗)",
                  tuning);
    } catch (const std::exception &e) {
      request.result = TuningResult::OutOfRange;
      Serial.printf("[sakura] 調整値を適用できません: %s\n", e.what());
    }
    lastStepUs = micros();
  }
  std::array<uint8_t, tuning_size> reply;
  encode_tuning_reply(request.result, tuning, reply);
  udp->send_to(config::peer_ip, config::peer_port, reply.data(), reply.size());
}
} // namespace

void setup() {
  Serial.begin(115200);
  delay(300);
  Serial.println("[sakura] boot: DISARM (駆動にはPiからのDISARM→ARMが必要)");

  try {
    chassis.emplace(wheels(), kLimits);
    // 強制停止は調整値に関係なく、既定のゲインと電流上限で行う。
    chassis->set_brake(kSpeedKp, kSpeedKi, kMaxCurrent);
    Tuning stored = tuning;
    bool loaded = load_tuning(stored);
    tuning = loaded ? stored : default_tuning();
    apply_tuning(tuning, *chassis);
    printTuning(loaded ? "保存済み調整値" : "既定の調整値", tuning);
    receiver.emplace(config::peer_ip, config::peer_port);
    loop_.emplace(*receiver, *chassis, feedback);
    configOk = true;
  } catch (const std::exception &e) {
    Serial.printf("[sakura] 設定が無効のため駆動しません: %s\n", e.what());
  }

  if (kInterlockGpio >= 0)
    pinMode(kInterlockGpio, INPUT);
  else
    Serial.println(
        "[sakura] 注意: "
        "物理インターロックGPIO未設定。駆動電源の物理遮断のみに依存");

  // CANは受信(フィードバック)のみ開始。電流は ARM 中だけ送る。
  esp_err_t r = bus.begin(kCanTxGpio, kCanRxGpio);
  Serial.printf("[sakura] TWAI TX=%d RX=%d: %s\n", kCanTxGpio, kCanRxGpio,
                esp_err_to_name(r));

  if (configOk) {
    wifiStarted = wifi.begin(config::wifi_ssid, config::wifi_password,
                             config::wifi_country, config::static_ip,
                             config::static_gateway, config::static_subnet);
    Serial.printf("[sakura] Wi-Fi 5GHz STA: %s\n",
                  wifiStarted ? "接続開始" : "設定不足のため無効");
    lastWifiTry = millis(); // 最初の接続試行を再接続で中断しない
  }
  lastStepUs = micros();
}

void loop() {
  uint64_t now = millis();

  // C620は4台合計で約4kHzのFBを送る。毎回キューを空にする。
  CanFrame f;
  while (bus.read(f))
    feedback.receive(f, now);

  bool wifiUp = wifiStarted && wifi.connected();
  if (wifiUp && !wifiWasUp) {
    udp.reset();
    udp.emplace();
    String ip = WiFi.localIP().toString();
    bool ok = udp->begin(ip.c_str(), config::listen_port);
    Serial.printf("[sakura] Wi-Fi接続 %s UDP:%u %s\n", ip.c_str(),
                  config::listen_port, ok ? "待受開始" : "bind失敗");
    if (!ok)
      udp.reset();
  } else if (!wifiUp && wifiWasUp) {
    udp.reset();
    Serial.println("[sakura] Wi-Fi切断 → FAULT");
  }
  wifiWasUp = wifiUp;
  if (wifiStarted && !wifiUp && now - lastWifiTry >= kWifiRetryMs) {
    lastWifiTry = now;
    Serial.printf("[sakura] Wi-Fi未接続(status=%d) → 再接続\n",
                  static_cast<int>(WiFi.status()));
    WiFi.reconnect();
  }

  if (!configOk) {
    delay(10);
    return;
  }

  bool canOk = bus.healthy();
  bool fresh = feedback.fresh(now, kFeedbackTimeoutMs);
  bool inter = interlockOk();
  bool healthy = wifiUp && canOk && inter && fresh;

  bool overspeed = false;
  for (int i = 0; i < 4; i++)
    overspeed |= std::fabs(static_cast<float>(feedback.rpm[i])) > kOverspeedRpm;
  if (overspeed && receiver->safety.state != State::Fault) {
    loop_->transport_fault();
    Serial.println("[sakura] 過速度 → FAULT");
  }

  uint64_t accepted = receiver->safety.last_accepted();
  if (udp && !udp->poll(*receiver, now, healthy))
    loop_->transport_fault();
  if (accepted != 0 && receiver->safety.last_accepted() != accepted)
    maxGapMs = std::max<uint32_t>(maxGapMs, now - accepted);

  // CAN異常はDISARM中のみ自動復旧を試みる。ARMには再びPiの明示操作が必要。
  if (receiver->safety.state != State::Armed && !receiver->safety.braking &&
      !canOk && now - lastRecover >= kCanRecoverMs) {
    lastRecover = now;
    bus.recover();
  }

  // micros()は約71分で折り返す。uint32_tの差分なら折り返しをまたいでも正しい。
  uint32_t nowUs = micros();
  if (nowUs - lastStepUs >= kPeriodUs) {
    float dt = (nowUs - lastStepUs) * 1e-6f;
    lastStepUs = nowUs;
    CanFrame out = loop_->step(now, dt, wifiUp, canOk, inter);
    bool braking = receiver->safety.braking;
    // ブレーキは調整値ではなく既定の電流上限で行う。
    limitCurrents(out, braking ? kMaxCurrent
                               : static_cast<int16_t>(tuning.max_current));
    bool active = receiver->safety.state == State::Armed || braking;
    if (wasActive && !active)
      stopFrames = 5;
    wasActive = active;
    // ARM中・ブレーキ中と停止直後のみ送信。DISARM中はバスにACK相手がいないと
    // bus offを招く。
    if (active || stopFrames > 0) {
      if (stopFrames > 0 && !active)
        stopFrames--;
      if (!bus.send(out)) {
        loop_->transport_fault();
        Serial.println("[sakura] CAN送信失敗 → FAULT");
      }
      if (udp && now - lastTelemetry >= kTelemetryMs) {
        lastTelemetry = now;
        sendTelemetry(out);
      }
    }
  }

  // FAULTに入った原因の切り分け用。全て正常でcmd_ageが受信期限以内なら、
  // 連番の重複・逆順か不正なパケット。
  State state = receiver->safety.state;
  if (state == State::Fault && loggedState != State::Fault)
    Serial.printf(
        "[sakura] FAULT: wifi=%d can=%d fb=%d inter=%d cmd_age=%lums\n", wifiUp,
        canOk, fresh, inter,
        accepted ? static_cast<unsigned long>(now - accepted) : 0UL);
  loggedState = state;

  // 調整要求はCAN送信の後に処理する(NVS書き込みで止まる前にゼロ電流を送る)。
  if (udp)
    handleTuning();
  else
    receiver->tuning.reset();

  // 1秒に1回、Piへ状態を通知する(情報用。失敗しても制御には影響しない)。
  if (udp && now - lastHeartbeat >= kHeartbeatMs) {
    lastHeartbeat = now;
    uint8_t flags = (wifiUp ? status_wifi : 0) | (canOk ? status_can : 0) |
                    (fresh ? status_feedback : 0) |
                    (inter ? status_interlock : 0);
    std::array<uint8_t, status_size> beat;
    encode_status(receiver->safety.state, flags, heartbeatCount++, beat);
    udp->send_to(config::peer_ip, config::peer_port, beat.data(), beat.size());
  }

  if (now - lastStatus >= kStatusMs && Serial.availableForWrite() >= 180) {
    lastStatus = now;
    Serial.printf("[sakura] %s wifi=%d can=%d fb=%d inter=%d rpm=%d,%d,%d,%d "
                  "gap_max=%lums rssi=%d\n",
                  stateName(receiver->safety.state), wifiUp, canOk, fresh,
                  inter, feedback.rpm[0], feedback.rpm[1], feedback.rpm[2],
                  feedback.rpm[3], static_cast<unsigned long>(maxGapMs),
                  wifiUp ? static_cast<int>(WiFi.RSSI()) : 0);
    maxGapMs = 0;
  }
}

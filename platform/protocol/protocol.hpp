/**
 * @file protocol.hpp
 * @brief protocol/specification.mdの20バイトUDP v1を符号化・検証する。
 */
#pragma once
#include "control/safety.hpp"
#include "control/tuning.hpp"
#include <array>
#include <cstddef>
#include <cstdint>
namespace sakura {
constexpr size_t packet_size = 20;
/// 先頭バイト(マジック)とバージョン。コマンドは"SA"、状態通知は"ST"。
constexpr uint8_t packet_magic0 = 'S', command_magic1 = 'A',
                  status_magic1 = 'T', protocol_version = 1;
/// コマンドパケットのバイト位置。
constexpr size_t offset_action = 3, offset_sequence = 4, offset_values = 8;
constexpr size_t value_count = 3, value_size = 4; ///< vx, vy, wz のfloat32。
/// 状態通知パケットのバイト位置。
constexpr size_t offset_status_state = 3, offset_status_flags = 4,
                 offset_status_reserved = 5, offset_status_counter = 6;
uint32_t read32(const uint8_t *b);
void write32(uint8_t *b, uint32_t v);
/**
 * @brief 受信bytesを検証してPacketへ変換する。
 * @return 有効ならtrue。falseの場合は出力を使用しない。
 */
bool decode(const uint8_t *b, size_t n, Packet &p);
/**
 * @brief Packetをネットワークバイト順へ符号化する。
 * @return 仕様に適合する場合true。
 */
bool encode(const Packet &p, std::array<uint8_t, packet_size> &b);
constexpr size_t status_size = 10;
constexpr uint8_t status_wifi = 1, status_can = 2, status_feedback = 4,
                  status_interlock = 8;
/**
 * @brief 受信側の状態をハートビート用の10バイトへ符号化する。
 * @param flags status_* のビット和。
 * @param counter 送信ごとに増える連番。
 */
void encode_status(State state, uint8_t flags, uint32_t counter,
                   std::array<uint8_t, status_size> &b);
/// 調整要求(Pi→ESP, "SG")と調整応答(ESP→Pi, "SP")の長さ。
constexpr size_t tuning_size = 24;
constexpr uint8_t tuning_magic1 = 'G', tuning_reply_magic1 = 'P';
/// 調整パケットのバイト位置。offset 3は要求では予約(0)、応答では結果。
constexpr size_t offset_tuning_result = 3, offset_tuning_values = 4;
/// 受信バッファの長さ。最長パケットより1バイト長くし、長すぎる入力を検出する。
constexpr size_t max_packet_size =
    (packet_size > tuning_size ? packet_size : tuning_size) + 1;
/**
 * @brief 調整応答の結果。
 */
enum class TuningResult : uint8_t {
  Applied = 0,     ///< 適用・保存した。
  NotDisarmed = 1, ///< DISARMでない(またはブレーキ中)ため拒否した。
  OutOfRange = 2,  ///< 許容範囲外のため拒否した。
};
/**
 * @brief 先頭2バイトが調整要求("SG")ならtrue。長さ・内容は検査しない。
 */
bool is_tuning(const uint8_t *b, size_t n);
/**
 * @brief 調整要求を形式だけ検証して取り出す。範囲は valid_tuning で別に検査する。
 * @return 長さ・magic・version・予約が正しければtrue。
 */
bool decode_tuning(const uint8_t *b, size_t n, Tuning &t);
/**
 * @brief 調整要求を符号化する(テスト用)。
 */
void encode_tuning(const Tuning &t, std::array<uint8_t, tuning_size> &b);
/**
 * @brief 調整応答を符号化する。
 * @param current 応答時点で使っている調整値。
 */
void encode_tuning_reply(TuningResult result, const Tuning &current,
                         std::array<uint8_t, tuning_size> &b);
/// テレメトリ(ESP→Pi, "SR")の長さ・magic。情報用で、安全判定には使わない。
constexpr size_t telemetry_size = 32;
constexpr uint8_t telemetry_magic1 = 'R';
/// offset 3 の bit7。ブレーキ中を表す(下位ビットは State)。
constexpr uint8_t telemetry_braking = 0x80;
/// テレメトリのバイト位置。各4輪ぶんの int16。
constexpr size_t offset_telemetry_counter = 4, offset_telemetry_target = 8,
                 offset_telemetry_measured = 16, offset_telemetry_current = 24;
/**
 * @brief 各輪の目標RPM・実測RPM・電流指令を32バイトへ符号化する。
 * @param braking ブレーキ中なら true(offset 3 の bit7)。
 * @param counter 送信ごとに増える連番。
 * @param target 目標RPM(slew後)。
 * @param measured 実測RPM。
 * @param current 送信した電流指令(C620生値)。
 */
void encode_telemetry(State state, bool braking, uint32_t counter,
                      const std::array<int16_t, 4> &target,
                      const std::array<int16_t, 4> &measured,
                      const std::array<int16_t, 4> &current,
                      std::array<uint8_t, telemetry_size> &b);
} // namespace sakura

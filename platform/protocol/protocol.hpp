/**
 * @file protocol.hpp
 * @brief protocol/specification.mdのv2アプリメッセージを符号化・検証する。
 *
 * メッセージはDTLS 1.2のレコード1つに1つ入れて運ぶ。機密性・完全性・
 * 送信元認証・リプレイ拒否はDTLS(security/dtls_server.hpp)が担う。
 */
#pragma once
#include "control/safety.hpp"
#include <array>
#include <cstddef>
#include <cstdint>
namespace sakura {
constexpr uint8_t protocol_version = 2;
/// メッセージ種別(先頭1バイト)。
enum class MessageType : uint8_t {
  Command = 1,
  Status = 2,
  ConfigSet = 3,
  ConfigAck = 4,
};
/// 共通ヘッダー: type(1) version(1)。
constexpr size_t header_size = 2;
/// COMMAND: header, seq u32, action u8, vx/vy/wz f32。
constexpr size_t command_size = header_size + 4 + 1 + 12;
/// STATUS: header, counter u32, state u8, flags u8。
constexpr size_t status_size = header_size + 4 + 2;
constexpr uint8_t status_wifi = 1, status_can = 2, status_feedback = 4,
                  status_interlock = 8;
/// 1回のCONFIG_SETで送れる設定値の最大個数。
constexpr size_t config_max_params = 8;
/// CONFIG_SET: header, request_id u32, n u8, n×(param_id u8, value f32)。
constexpr size_t config_set_min_size = header_size + 4 + 1;
constexpr size_t config_param_size = 5;
/// CONFIG_ACK: header, request_id u32, result u8。
constexpr size_t config_ack_size = header_size + 4 + 1;
/// 変更できる設定値。追加するときは末尾に番号を足す。
enum class Param : uint8_t { SpeedKp = 1, SpeedKi = 2 };
/// Paramのワイヤ上の番号。
constexpr uint8_t param_id(Param p) { return static_cast<uint8_t>(p); }
/// CONFIG_SETの結果。
enum class ConfigResult : uint8_t {
  Applied = 0,
  OutOfRange = 1,
  NotDisarmed = 2,
  UnknownParam = 3,
  Malformed = 4,
};
/// 設定値1つ。paramは未知の番号もそのまま持つ(Paramへキャストしない)。
struct ConfigEntry {
  uint8_t param = 0;
  float value = 0;
};
struct ConfigSet {
  uint32_t request_id = 0;
  size_t count = 0;
  std::array<ConfigEntry, config_max_params> entries{};
};
uint32_t read32(const uint8_t *b);
void write32(uint8_t *b, uint32_t v);
/**
 * @brief 先頭バイトの種別を返す。versionが違えばfalse。
 */
bool peek_type(const uint8_t *b, size_t n, MessageType &type);
/**
 * @brief COMMANDを検証してPacketへ変換する。
 * @return 長さ・操作・要求値が仕様に適合すればtrue。
 */
bool decode_command(const uint8_t *b, size_t n, Packet &p);
/**
 * @brief PacketをCOMMANDへ符号化する。
 * @return 仕様に適合する場合true。
 */
bool encode_command(const Packet &p, std::array<uint8_t, command_size> &b);
/**
 * @brief 状態をSTATUSへ符号化する。
 * @param flags status_* のビット和。
 */
void encode_status(State state, uint8_t flags, uint32_t counter,
                   std::array<uint8_t, status_size> &b);
/**
 * @brief CONFIG_SETの形式を検証して取り出す(値の範囲は検査しない)。
 * @return 長さと個数が合えばtrue。未知のparam_idもそのまま返す。
 */
bool decode_config_set(const uint8_t *b, size_t n, ConfigSet &c);
/**
 * @brief CONFIG_SETを符号化する。
 * @return 書いたバイト数。個数が上限を超えたら0。
 */
size_t encode_config_set(const ConfigSet &c, uint8_t *b, size_t capacity);
/// 設定値の許容範囲(両端を含む)。Pi側(src/sakura_avenue/protocol.py)と同じ。
constexpr float speed_kp_min = 0, speed_kp_max = 20;
constexpr float speed_ki_min = 0, speed_ki_max = 10;
/**
 * @brief 全項目を検査する。1つでも不正なら全体を拒否する。
 * @return 全て有効ならApplied。未知の番号はUnknownParam、範囲外はOutOfRange、
 *         同じ番号の重複はMalformed。
 */
ConfigResult validate_config(const ConfigSet &c);
void encode_config_ack(uint32_t request_id, ConfigResult result,
                       std::array<uint8_t, config_ack_size> &b);
} // namespace sakura

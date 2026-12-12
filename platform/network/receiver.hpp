/**
 * @file receiver.hpp
 * @brief 送信元、UDP形式、連番を検証して走行要求を安全状態へ反映する。
 */
#pragma once
#include "protocol/protocol.hpp"
#include <optional>
#include <string>
namespace sakura {
/**
 * @brief 受信した調整要求と、その判定結果。
 * resultがAppliedなら呼び出し側が適用・保存し、応答を返す。
 */
struct TuningRequest {
  TuningResult result;
  Tuning values;
};
/**
 * @brief 送信元と指令を検証する受信器。暗号学的認証は未実装。
 */
class Receiver {
  std::string peer_;
  uint16_t port_;

public:
  Safety safety;
  DriveCommand demand{};
  /// 未処理の調整要求。呼び出し側が処理後に reset() する。
  std::optional<TuningRequest> tuning;
  /**
   * @brief 許可する送信元IPとポートを設定する。
   * @throws std::invalid_argument peerが空またはportが0の場合。
   */
  Receiver(std::string peer, uint16_t port);
  /**
   * @brief 受信指令を検証し、安全状態と要求値を更新する。
   * 調整要求("SG")は安全状態・連番・受信期限を変えず、tuning に判定結果を置く。
   * DISARMかつブレーキ中でないときだけ受理する。形式不正はFAULT。
   * @param now 単調時計[ms]。
   * @param healthy 通信・CAN・インターロックを含む健全性。
   * @return 更新後がARMEDならtrue。
   */
  bool receive(const std::string &ip, uint16_t port, const uint8_t *bytes,
               size_t size, uint64_t now, bool healthy);
  /**
   * @brief 受信期限を監視し、停止時の要求値をゼロにする。
   */
  void tick(uint64_t now, bool healthy);
};
} // namespace sakura

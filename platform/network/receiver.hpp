/**
 * @file receiver.hpp
 * @brief DTLSで認証・復号した指令を認可し、安全状態と設定へ反映する。
 *
 * 単一オペレータ: 受け付けるPSK identityは1つ、セッションも1つ。
 * - 認証できない入力は捨て、安全状態にも受信期限にも影響させない。
 * - 認証済みで形式が不正なCOMMANDはFAULT。
 * - 新しいセッションが確立したら、ARMEDはFAULTにしニュートラル確認を破棄する。
 * - CONFIG_SETはDISARM中だけ受け付ける。全項目を検査してから反映する。
 */
#pragma once
#include "protocol/protocol.hpp"
#include "security/dtls_server.hpp"
#include <functional>
#include <optional>
namespace sakura {
class Receiver {
public:
  /// 設定変更の要求ごとに呼ぶ。resultがAppliedのときだけ値を反映すること。
  using ConfigHandler = std::function<void(const ConfigSet &, ConfigResult)>;

private:
  DtlsServer dtls_;
  ConfigHandler on_config_;
  std::optional<std::array<uint8_t, 4>> allowed_;
  uint32_t generation_ = 0, last_sequence_ = 0, status_counter_ = 0;
  void start_session_if_new();
  void handle(const uint8_t *msg, size_t size, uint64_t now, bool healthy);
  void handle_config(const uint8_t *msg, size_t size, uint64_t now);

public:
  Safety safety;
  DriveCommand demand{};
  /**
   * @param output DTLSのdatagramを送る関数。
   * @param allowed_address 指定した場合、このIPv4以外からのdatagramを捨てる
   *        (多層防御。認証はDTLSが担う)。
   * @throws std::invalid_argument PSKが空の場合。
   */
  Receiver(PskConfig psk, DtlsServer::Output output,
           ConfigHandler on_config = {},
           std::optional<std::array<uint8_t, 4>> allowed_address = {});
  /**
   * @brief 受信datagramを処理する。
   * @param now 単調時計[ms]。
   * @param healthy 通信・CAN・インターロックを含む健全性。
   * @return 処理後がARMEDならtrue。
   */
  bool receive(const Endpoint &from, const uint8_t *bytes, size_t size,
               uint64_t now, bool healthy);
  /**
   * @brief DTLSの再送・期限と受信期限を監視し、停止時の要求値をゼロにする。
   */
  void tick(uint64_t now, bool healthy);
  /**
   * @brief 確立済みセッションへSTATUSを送る。
   * @return 送れたらtrue。
   */
  bool send_status(uint8_t flags, uint64_t now);
  /// 認証済みセッションがあればtrue。
  bool established() const { return dtls_.established(); }
};
} // namespace sakura

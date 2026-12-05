/**
 * @file dtls_server.hpp
 * @brief 事前共有鍵(PSK)によるDTLS 1.2サーバー。UDPの入出力から独立させる。
 *
 * 暗号はmbedTLSのDTLSのみを使い、独自の暗号は持たない。許可する暗号スイートは
 * TLS-PSK-WITH-AES-128-GCM-SHA256だけ。cookie(HelloVerifyRequest)、
 * anti-replayを有効にする。認証できない入力は黙って捨て、確立済みの
 * セッションへ影響させない。
 */
#pragma once
#include <array>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>
#include <optional>
#include <string>
namespace sakura {
/// 事前共有鍵の長さ[byte]。
constexpr size_t psk_size = 32;
/// DTLSで運ぶアプリメッセージの最大長[byte]。
constexpr size_t max_message_size = 64;
/**
 * @brief 送信元(IPv4アドレスとポート)。
 */
struct Endpoint {
  std::array<uint8_t, 4> address{};
  uint16_t port = 0;
  bool operator==(const Endpoint &o) const {
    return address == o.address && port == o.port;
  }
  bool operator!=(const Endpoint &o) const { return !(*this == o); }
};
/**
 * @brief 受け付ける唯一のオペレータの識別子と鍵。
 */
struct PskConfig {
  std::string identity;
  std::array<uint8_t, psk_size> key{};
};
/**
 * @brief DTLS 1.2 PSKサーバー。確立済み1つと、ハンドシェイク中1つを持つ。
 *
 * 新しいハンドシェイクは完了してから確立済みと入れ替える。途中で止まった
 * ハンドシェイクでは、今のセッションは切れない。
 */
class DtlsServer {
public:
  /// 送るdatagram。宛先と内容。
  using Output = std::function<void(const Endpoint &, const uint8_t *, size_t)>;
  /// 確立済みセッションから届いた、認証・復号済みのアプリメッセージ。
  using Message = std::function<void(const uint8_t *, size_t)>;
  /// 確立済みセッションの無通信期限[ms]。
  static constexpr uint64_t idle_timeout_ms = 5000;
  /// ハンドシェイクの完了期限[ms]。
  static constexpr uint64_t handshake_timeout_ms = 2000;
  /// これより長引いたハンドシェイクは、新しいClientHelloに枠を譲る[ms]。
  static constexpr uint64_t handshake_preempt_ms = 500;
  /**
   * @throws std::invalid_argument identityが空、または鍵が全ゼロの場合。
   * @throws std::runtime_error mbedTLSの初期化に失敗した場合。
   */
  DtlsServer(PskConfig config, Output output);
  ~DtlsServer();
  DtlsServer(const DtlsServer &) = delete;
  DtlsServer &operator=(const DtlsServer &) = delete;
  /**
   * @brief 受信datagramを処理する。
   * @param now 単調時計[ms]。
   * @param on_message 確立済みセッションのアプリメッセージごとに呼ぶ。
   * @return このdatagramで新しいセッションが確立したらtrue。
   */
  bool input(const Endpoint &from, const uint8_t *data, size_t size,
             uint64_t now, const Message &on_message);
  /**
   * @brief ハンドシェイクの再送・期限切れと、無通信の期限切れを処理する。
   */
  void poll(uint64_t now);
  /**
   * @brief 確立済みセッションへアプリメッセージを送る。
   * @return 送れたらtrue。未確立ならfalse。
   */
  bool send(const uint8_t *data, size_t size, uint64_t now);
  /// 確立済みセッションがあればtrue。
  bool established() const;
  /// 確立済みセッションの相手。
  std::optional<Endpoint> peer() const;
  /// セッションを確立するたびに1増える。
  uint32_t generation() const;
  /// 実装詳細(mbedTLSの型をヘッダーへ出さない)。
  struct Impl;

private:
  std::unique_ptr<Impl> impl_;
};
} // namespace sakura

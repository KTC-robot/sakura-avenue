// コピーして config.local.hpp を作り実値を入れる(config.local.* はGit管理外)。
//   cp platform/config.example.hpp platform/config.local.hpp
// PSKは `uv run sakura-keygen --out operator.key` が出力する行を貼る。
// config.local.hpp が無い場合(CIなど)は本ファイルが使われ、空欄のため無線も駆動も開始しない。
#pragma once
#include <array>
#include <cstdint>
namespace sakura::config {
constexpr const char *wifi_ssid = "";
constexpr const char *wifi_password = ""; // 8〜63文字
constexpr const char *wifi_country = "JP";
// DTLS 1.2 PSK。受け付けるオペレータは1人。identityと32バイトの鍵をPiの鍵ファイルと揃える。
// 鍵が全ゼロ・identityが空なら設定無効として駆動しない。鍵はリポジトリへ入れないこと。
constexpr const char *psk_identity = "";
constexpr std::array<uint8_t, 32> psk = {};
// 任意: このIPv4以外からのdatagramを捨てる(多層防御)。空欄なら照合しない。
// 送信元ポートは照合しない(認証済みセッションから学習する)。
constexpr const char *peer_ip = "";
// ESP32のIPを固定する場合に設定する(空欄ならDHCP)。3つとも必要。
// Pi(NetworkManager共有AP)なら Pi=10.42.0.1 なので、例: 10.42.0.50 / 10.42.0.1 / 255.255.255.0
constexpr const char *static_ip = "";
constexpr const char *static_gateway = "";
constexpr const char *static_subnet = "";
// ESP32が待ち受けるUDPポート。sakura-pilot の --port と一致させる。
constexpr uint16_t listen_port = 50000;
} // namespace sakura::config

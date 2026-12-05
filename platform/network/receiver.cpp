#include "network/receiver.hpp"
#include <utility>
namespace sakura {
Receiver::Receiver(PskConfig psk, DtlsServer::Output output,
                   ConfigHandler on_config,
                   std::optional<std::array<uint8_t, 4>> allowed_address)
    : dtls_(std::move(psk), std::move(output)),
      on_config_(std::move(on_config)), allowed_(allowed_address) {}

void Receiver::start_session_if_new() {
  if (dtls_.generation() == generation_)
    return;
  generation_ = dtls_.generation();
  safety.new_session();
  demand = {};
  last_sequence_ = 0;
  status_counter_ = 0;
}

void Receiver::handle(const uint8_t *msg, size_t size, uint64_t now,
                      bool healthy) {
  start_session_if_new(); // 同じdatagramで確立したセッションのメッセージ
  MessageType type;
  if (!peek_type(msg, size, type)) {
    safety.fault(); // 認証済みで形式不正
    demand = {};
    return;
  }
  if (type == MessageType::ConfigSet) {
    handle_config(msg, size, now);
    return;
  }
  if (type != MessageType::Command)
    return; // 受信側宛てでない種別は無視(将来の拡張)
  Packet packet;
  if (!decode_command(msg, size, packet)) {
    safety.fault();
    demand = {};
    return;
  }
  // DTLSのanti-replayは窓内の順序入れ替わりを許す。古い指令は捨てる。
  if (packet.sequence <= last_sequence_)
    return;
  last_sequence_ = packet.sequence;
  bool armed = safety.accept(packet, now, healthy);
  demand =
      armed && packet.action == Action::Drive ? packet.command : DriveCommand{};
}

void Receiver::handle_config(const uint8_t *msg, size_t size, uint64_t now) {
  ConfigSet request;
  ConfigResult result = ConfigResult::Malformed;
  if (decode_config_set(msg, size, request)) {
    if (safety.state != State::Disarm)
      result = ConfigResult::NotDisarmed;
    else
      result = validate_config(request);
  }
  if (on_config_)
    on_config_(request, result);
  std::array<uint8_t, config_ack_size> ack;
  encode_config_ack(request.request_id, result, ack);
  dtls_.send(ack.data(), ack.size(), now);
}

bool Receiver::receive(const Endpoint &from, const uint8_t *bytes, size_t size,
                       uint64_t now, bool healthy) {
  if (!allowed_ || from.address == *allowed_) {
    dtls_.input(from, bytes, size, now, [&](const uint8_t *msg, size_t n) {
      handle(msg, n, now, healthy);
    });
    start_session_if_new();
  }
  return safety.state == State::Armed;
}

void Receiver::tick(uint64_t now, bool healthy) {
  dtls_.poll(now);
  safety.tick(now, healthy);
  if (safety.state != State::Armed)
    demand = {};
}

bool Receiver::send_status(uint8_t flags, uint64_t now) {
  std::array<uint8_t, status_size> beat;
  encode_status(safety.state, flags, ++status_counter_, beat);
  return dtls_.send(beat.data(), beat.size(), now);
}
} // namespace sakura

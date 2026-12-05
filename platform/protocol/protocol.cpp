#include "protocol/protocol.hpp"
#include <cmath>
#include <cstring>
#include <limits>
namespace sakura {
namespace {
constexpr size_t offset_payload = header_size;
constexpr size_t offset_action = offset_payload + 4;
constexpr size_t offset_values = offset_action + 1;
constexpr size_t value_count = 3, value_size = 4; ///< vx, vy, wz のfloat32。
static_assert(sizeof(float) == value_size &&
                  std::numeric_limits<float>::is_iec559,
              "IEEE754 binary32 required");
float read_float(const uint8_t *b) {
  uint32_t bits = read32(b);
  float v;
  std::memcpy(&v, &bits, value_size);
  return v;
}
void write_float(uint8_t *b, float v) {
  uint32_t bits;
  std::memcpy(&bits, &v, value_size);
  write32(b, bits);
}
void write_header(uint8_t *b, MessageType type) {
  b[0] = static_cast<uint8_t>(type);
  b[1] = protocol_version;
}
} // namespace
uint32_t read32(const uint8_t *b) {
  return uint32_t(b[0]) << 24 | uint32_t(b[1]) << 16 | uint32_t(b[2]) << 8 |
         b[3];
}
void write32(uint8_t *b, uint32_t v) {
  for (int i = 3; i >= 0; i--) {
    b[i] = v & 255;
    v >>= 8;
  }
}
bool peek_type(const uint8_t *b, size_t n, MessageType &type) {
  if (!b || n < header_size || b[1] != protocol_version)
    return false;
  type = static_cast<MessageType>(b[0]);
  return true;
}
bool decode_command(const uint8_t *b, size_t n, Packet &p) {
  MessageType type;
  if (n != command_size || !peek_type(b, n, type) ||
      type != MessageType::Command || b[offset_action] > action_max)
    return false;
  p.sequence = read32(b + offset_payload);
  p.action = static_cast<Action>(b[offset_action]);
  float *values[] = {&p.command.vx, &p.command.vy, &p.command.wz};
  for (size_t i = 0; i < value_count; i++)
    *values[i] = read_float(b + offset_values + value_size * i);
  return valid(p.command) && (p.action == Action::Drive || neutral(p.command));
}
bool encode_command(const Packet &p, std::array<uint8_t, command_size> &b) {
  if (!valid(p.command) || static_cast<unsigned>(p.action) > action_max ||
      (p.action != Action::Drive && !neutral(p.command)))
    return false;
  write_header(b.data(), MessageType::Command);
  write32(b.data() + offset_payload, p.sequence);
  b[offset_action] = static_cast<uint8_t>(p.action);
  float values[] = {p.command.vx, p.command.vy, p.command.wz};
  for (size_t i = 0; i < value_count; i++)
    write_float(b.data() + offset_values + value_size * i, values[i]);
  return true;
}
void encode_status(State state, uint8_t flags, uint32_t counter,
                   std::array<uint8_t, status_size> &b) {
  write_header(b.data(), MessageType::Status);
  write32(b.data() + offset_payload, counter);
  b[offset_payload + 4] = static_cast<uint8_t>(state);
  b[offset_payload + 5] = flags;
}
bool decode_config_set(const uint8_t *b, size_t n, ConfigSet &c) {
  MessageType type;
  if (n < config_set_min_size || !peek_type(b, n, type) ||
      type != MessageType::ConfigSet)
    return false;
  size_t count = b[offset_payload + 4];
  if (count == 0 || count > config_max_params ||
      n != config_set_min_size + count * config_param_size)
    return false;
  c.request_id = read32(b + offset_payload);
  c.count = count;
  for (size_t i = 0; i < count; i++) {
    const uint8_t *e = b + config_set_min_size + i * config_param_size;
    c.entries[i] = {e[0], read_float(e + 1)};
  }
  return true;
}
size_t encode_config_set(const ConfigSet &c, uint8_t *b, size_t capacity) {
  size_t n = config_set_min_size + c.count * config_param_size;
  if (c.count == 0 || c.count > config_max_params || capacity < n)
    return 0;
  write_header(b, MessageType::ConfigSet);
  write32(b + offset_payload, c.request_id);
  b[offset_payload + 4] = static_cast<uint8_t>(c.count);
  for (size_t i = 0; i < c.count; i++) {
    uint8_t *e = b + config_set_min_size + i * config_param_size;
    e[0] = c.entries[i].param;
    write_float(e + 1, c.entries[i].value);
  }
  return n;
}
ConfigResult validate_config(const ConfigSet &c) {
  if (c.count == 0 || c.count > config_max_params)
    return ConfigResult::Malformed;
  for (size_t i = 0; i < c.count; i++) {
    for (size_t j = 0; j < i; j++)
      if (c.entries[j].param == c.entries[i].param)
        return ConfigResult::Malformed;
    float v = c.entries[i].value, lo, hi;
    if (c.entries[i].param == param_id(Param::SpeedKp)) {
      lo = speed_kp_min;
      hi = speed_kp_max;
    } else if (c.entries[i].param == param_id(Param::SpeedKi)) {
      lo = speed_ki_min;
      hi = speed_ki_max;
    } else
      return ConfigResult::UnknownParam;
    if (!std::isfinite(v) || v < lo || v > hi)
      return ConfigResult::OutOfRange;
  }
  return ConfigResult::Applied;
}
void encode_config_ack(uint32_t request_id, ConfigResult result,
                       std::array<uint8_t, config_ack_size> &b) {
  write_header(b.data(), MessageType::ConfigAck);
  write32(b.data() + offset_payload, request_id);
  b[offset_payload + 4] = static_cast<uint8_t>(result);
}
} // namespace sakura

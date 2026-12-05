#include "network/udp_socket.hpp"
#include "lwip/sockets.h"
#include <cerrno>
#include <cstring>
namespace sakura {
namespace {
/// 1回のpollで処理するdatagramの上限。入力の洪水で安全tickを止めない。
constexpr int max_datagrams_per_poll = 8;
/// 受信バッファ。DTLSのハンドシェイクレコードが入る大きさ(Ethernet MTU)。
constexpr size_t datagram_capacity = 1500;
} // namespace
bool parse_ipv4(const char *text, std::array<uint8_t, 4> &address) {
  in_addr a{};
  if (!text || inet_pton(AF_INET, text, &a) != 1)
    return false;
  std::memcpy(address.data(), &a, address.size());
  return true;
}
UdpSocket::~UdpSocket() {
  if (fd_ >= 0)
    close(fd_);
}
bool UdpSocket::begin(const char *ip, uint16_t port) {
  if (fd_ >= 0 || !ip || port == 0)
    return false;
  sockaddr_in local{};
  local.sin_family = AF_INET;
  local.sin_port = htons(port);
  if (inet_pton(AF_INET, ip, &local.sin_addr) != 1 ||
      local.sin_addr.s_addr == INADDR_ANY)
    return false;
  int fd = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
  if (fd < 0)
    return false;
  if (bind(fd, reinterpret_cast<sockaddr *>(&local), sizeof(local)) != 0 ||
      fcntl(fd, F_SETFL, O_NONBLOCK) != 0) {
    close(fd);
    return false;
  }
  fd_ = fd;
  return true;
}
bool UdpSocket::send_to(const Endpoint &to, const uint8_t *data, size_t size) {
  if (fd_ < 0 || to.port == 0 || !data)
    return false;
  sockaddr_in dst{};
  dst.sin_family = AF_INET;
  dst.sin_port = htons(to.port);
  std::memcpy(&dst.sin_addr, to.address.data(), to.address.size());
  return sendto(fd_, data, size, 0, reinterpret_cast<sockaddr *>(&dst),
                sizeof(dst)) == static_cast<int>(size);
}
bool UdpSocket::poll(Receiver &receiver, uint64_t now, bool healthy) {
  receiver.tick(now, healthy && fd_ >= 0);
  if (fd_ < 0)
    return false;
  static uint8_t bytes[datagram_capacity + 1];
  for (int i = 0; i < max_datagrams_per_poll; i++) {
    sockaddr_in source{};
    socklen_t length = sizeof(source);
    int n = recvfrom(fd_, bytes, sizeof(bytes), 0,
                     reinterpret_cast<sockaddr *>(&source), &length);
    if (n < 0) {
      if (errno == EAGAIN || errno == EWOULDBLOCK)
        return true;
      receiver.safety.fault();
      receiver.demand = {};
      return false;
    }
    if (static_cast<size_t>(n) > datagram_capacity)
      continue; // 上限を超えるdatagramは切り捨てずに捨てる
    Endpoint from;
    std::memcpy(from.address.data(), &source.sin_addr, from.address.size());
    from.port = ntohs(source.sin_port);
    receiver.receive(from, bytes, static_cast<size_t>(n), now, healthy);
  }
  return true;
}
} // namespace sakura

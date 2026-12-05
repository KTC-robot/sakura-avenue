// 相互接続テスト用の受信側。localhostのUDPで、ESP32と同じReceiverを動かす。
//   dtls_peer <port> <identity> <psk hex> [seconds]
// 起動したら "ready" を出力する。100msごとにSTATUSを送る(健全性は常にtrue)。
#include "network/receiver.hpp"
#include <arpa/inet.h>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <sys/socket.h>
#include <unistd.h>
using namespace sakura;
int main(int argc, char **argv) {
  if (argc < 4 || std::strlen(argv[3]) != 2 * psk_size) {
    std::fprintf(stderr, "usage: dtls_peer port identity psk_hex [seconds]\n");
    return 2;
  }
  PskConfig psk;
  psk.identity = argv[2];
  for (size_t i = 0; i < psk_size; i++)
    psk.key[i] = static_cast<uint8_t>(
        std::stoul(std::string(argv[3] + 2 * i, 2), nullptr, 16));
  double seconds = argc > 4 ? std::strtod(argv[4], nullptr) : 10;
  int fd = socket(AF_INET, SOCK_DGRAM, 0);
  sockaddr_in local{};
  local.sin_family = AF_INET;
  local.sin_port =
      htons(static_cast<uint16_t>(std::strtoul(argv[1], nullptr, 10)));
  inet_pton(AF_INET, "127.0.0.1", &local.sin_addr);
  if (bind(fd, reinterpret_cast<sockaddr *>(&local), sizeof(local)) != 0)
    return 1;
  timeval tv{0, 2000};
  setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
  auto start = std::chrono::steady_clock::now();
  auto now = [&] {
    return static_cast<uint64_t>(
        std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::steady_clock::now() - start)
            .count());
  };
  Receiver rx(
      psk,
      [&](const Endpoint &to, const uint8_t *d, size_t n) {
        sockaddr_in dst{};
        dst.sin_family = AF_INET;
        dst.sin_port = htons(to.port);
        std::memcpy(&dst.sin_addr, to.address.data(), 4);
        sendto(fd, d, n, 0, reinterpret_cast<sockaddr *>(&dst), sizeof(dst));
      },
      [](const ConfigSet &c, ConfigResult r) {
        std::printf("config id=%u result=%u\n", c.request_id,
                    static_cast<unsigned>(r));
        std::fflush(stdout);
      });
  std::puts("ready");
  std::fflush(stdout);
  uint64_t last_status = 0;
  while (now() < seconds * 1000) {
    uint8_t b[1501];
    sockaddr_in from{};
    socklen_t len = sizeof(from);
    int n = recvfrom(fd, b, sizeof(b), 0, reinterpret_cast<sockaddr *>(&from),
                     &len);
    if (n > 0 && n <= 1500) {
      Endpoint e;
      std::memcpy(e.address.data(), &from.sin_addr, 4);
      e.port = ntohs(from.sin_port);
      rx.receive(e, b, static_cast<size_t>(n), now(), true);
    }
    rx.tick(now(), true);
    if (now() - last_status >= 100) {
      last_status = now();
      rx.send_status(0x0f, now());
    }
  }
  close(fd);
}

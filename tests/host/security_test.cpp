// DTLSセッション・認証・認可・可用性の検証。受信側(Receiver)に、同じプロセス内の
// mbedTLS DTLSクライアントをメモリ上のdatagramでつなぐ。
#include "control/chassis.hpp"
#include "device/c620.hpp"
#include "mbedtls/ctr_drbg.h"
#include "mbedtls/entropy.h"
#include "mbedtls/ssl.h"
#include "network/control_loop.hpp"
#include "network/receiver.hpp"
#include <cassert>
#include <cstring>
#include <deque>
#include <iostream>
#include <vector>
using namespace sakura;
namespace {
using Datagram = std::vector<uint8_t>;
const Endpoint pi{{10, 42, 0, 1}, 40000};
const Endpoint spoofed{{10, 42, 0, 66}, 40001};
PskConfig operator_key() {
  PskConfig c;
  c.identity = "operator";
  for (size_t i = 0; i < c.key.size(); i++)
    c.key[i] = static_cast<uint8_t>(i + 1);
  return c;
}
std::array<WheelConfig, 4> fixture() {
  return {{{0, -1, 0, .1, 2, 1, 2},
           {1, 0, 1.57079632679f, .1, 2, 1, 0},
           {0, 1, 3.14159265359f, .1, 2, -1, 3},
           {-1, 0, -1.57079632679f, .1, 2, 1, 1}}};
}

/// mbedTLSのDTLSクライアント。inboxから読み、outboxへ書く。
struct Client {
  uint64_t *now;
  std::deque<Datagram> inbox, outbox;
  mbedtls_entropy_context entropy;
  mbedtls_ctr_drbg_context drbg;
  mbedtls_ssl_config conf;
  mbedtls_ssl_context ssl;
  uint64_t timer_start = 0;
  uint32_t timer_int = 0, timer_fin = 0;
  bool failed = false;
  Client(uint64_t *clock, const PskConfig &psk) : now(clock) {
    mbedtls_entropy_init(&entropy);
    mbedtls_ctr_drbg_init(&drbg);
    mbedtls_ssl_config_init(&conf);
    mbedtls_ssl_init(&ssl);
    assert(mbedtls_ctr_drbg_seed(&drbg, mbedtls_entropy_func, &entropy, nullptr,
                                 0) == 0);
    assert(mbedtls_ssl_config_defaults(&conf, MBEDTLS_SSL_IS_CLIENT,
                                       MBEDTLS_SSL_TRANSPORT_DATAGRAM,
                                       MBEDTLS_SSL_PRESET_DEFAULT) == 0);
    mbedtls_ssl_conf_rng(&conf, mbedtls_ctr_drbg_random, &drbg);
    assert(mbedtls_ssl_conf_psk(
               &conf, psk.key.data(), psk.key.size(),
               reinterpret_cast<const unsigned char *>(psk.identity.data()),
               psk.identity.size()) == 0);
    assert(mbedtls_ssl_setup(&ssl, &conf) == 0);
    mbedtls_ssl_set_bio(&ssl, this, send_cb, recv_cb, nullptr);
    mbedtls_ssl_set_timer_cb(&ssl, this, set_timer, get_timer);
  }
  ~Client() {
    mbedtls_ssl_free(&ssl);
    mbedtls_ssl_config_free(&conf);
    mbedtls_ctr_drbg_free(&drbg);
    mbedtls_entropy_free(&entropy);
  }
  static int send_cb(void *p, const unsigned char *b, size_t n) {
    static_cast<Client *>(p)->outbox.emplace_back(b, b + n);
    return static_cast<int>(n);
  }
  static int recv_cb(void *p, unsigned char *b, size_t n) {
    auto *c = static_cast<Client *>(p);
    if (c->inbox.empty())
      return MBEDTLS_ERR_SSL_WANT_READ;
    Datagram d = std::move(c->inbox.front());
    c->inbox.pop_front();
    assert(d.size() <= n);
    std::memcpy(b, d.data(), d.size());
    return static_cast<int>(d.size());
  }
  static void set_timer(void *p, uint32_t i, uint32_t f) {
    auto *c = static_cast<Client *>(p);
    c->timer_start = *c->now;
    c->timer_int = i;
    c->timer_fin = f;
  }
  static int get_timer(void *p) {
    auto *c = static_cast<Client *>(p);
    if (c->timer_fin == 0)
      return -1;
    uint64_t e = *c->now - c->timer_start;
    return e >= c->timer_fin ? 2 : e >= c->timer_int ? 1 : 0;
  }
  bool handshake_step() {
    int r = mbedtls_ssl_handshake(&ssl);
    if (r != 0 && r != MBEDTLS_ERR_SSL_WANT_READ &&
        r != MBEDTLS_ERR_SSL_WANT_WRITE)
      failed = true;
    return r == 0;
  }
  void write(const uint8_t *b, size_t n) {
    assert(mbedtls_ssl_write(&ssl, b, n) == static_cast<int>(n));
  }
  std::vector<Datagram> read_all() {
    std::vector<Datagram> got;
    uint8_t b[256];
    for (;;) {
      int r = mbedtls_ssl_read(&ssl, b, sizeof(b));
      if (r <= 0)
        return got;
      got.emplace_back(b, b + r);
    }
  }
};

/// 受信側と、相手ごとの受け取り箱。
struct Bench {
  uint64_t now = 0;
  std::vector<std::pair<Endpoint, Datagram>> sent; ///< 受信側が送った全datagram
  std::vector<std::pair<ConfigSet, ConfigResult>> configs;
  Receiver rx;
  explicit Bench(std::optional<std::array<uint8_t, 4>> allowed = {})
      : rx(
            operator_key(),
            [this](const Endpoint &to, const uint8_t *d, size_t n) {
              sent.emplace_back(to, Datagram(d, d + n));
            },
            [this](const ConfigSet &c, ConfigResult r) {
              configs.emplace_back(c, r);
            },
            allowed) {}
  /// クライアントの送信をすべて受信側へ渡し、返信をクライアントへ戻す。
  void pump(Client &c, const Endpoint &from) {
    while (!c.outbox.empty()) {
      Datagram d = std::move(c.outbox.front());
      c.outbox.pop_front();
      rx.receive(from, d.data(), d.size(), now, true);
    }
    for (auto &[to, d] : sent)
      if (to == from)
        c.inbox.push_back(d);
    sent.clear();
  }
  bool connect(Client &c, const Endpoint &from) {
    for (int i = 0; i < 50; i++) {
      bool done = c.handshake_step();
      pump(c, from);
      if (done)
        return true;
      if (c.failed)
        return false;
      now += 1;
      rx.tick(now, true);
    }
    return false;
  }
  /// COMMANDを暗号化して送り、受信側へ渡したdatagramを返す。
  Datagram command(Client &c, const Endpoint &from, Packet p) {
    std::array<uint8_t, command_size> b{};
    assert(encode_command(p, b));
    c.write(b.data(), b.size());
    Datagram wire = c.outbox.back();
    pump(c, from);
    return wire;
  }
};

void armed_drive_test() {
  Bench bench;
  Client pi_client(&bench.now, operator_key());
  assert(!bench.rx.established());
  assert(bench.connect(pi_client, pi));
  assert(bench.rx.established());
  bench.command(pi_client, pi, {1, Action::Disarm, {}});
  Datagram arm = bench.command(pi_client, pi, {2, Action::Arm, {}});
  assert(bench.rx.safety.state == State::Armed);
  Datagram drive = bench.command(pi_client, pi, {3, Action::Drive, {1, 0, 0}});
  assert(bench.rx.demand.vx == 1);

  // 改ざんしたレコードは捨てる。FAULTにもしない。
  Datagram tampered = drive;
  tampered.back() ^= 1;
  bench.rx.receive(pi, tampered.data(), tampered.size(), bench.now, true);
  assert(bench.rx.safety.state == State::Armed);

  // 取り込んだレコードの再送(リプレイ)は効かない。
  bench.command(pi_client, pi, {4, Action::Disarm, {}});
  assert(bench.rx.safety.state == State::Disarm);
  bench.rx.receive(pi, arm.data(), arm.size(), bench.now, true);
  assert(bench.rx.safety.state == State::Disarm);
  bench.command(pi_client, pi, {5, Action::Arm, {}});
  assert(bench.rx.safety.state == State::Armed);
  bench.rx.receive(pi, drive.data(), drive.size(), bench.now, true);
  assert(neutral(bench.rx.demand));

  // セッション内で古い連番は、順序の入れ替わりとして捨てる。
  bench.command(pi_client, pi, {3, Action::Drive, {0.5f, 0, 0}});
  assert(neutral(bench.rx.demand) && bench.rx.safety.state == State::Armed);

  // STATUSは認証済みセッションで届き、連番はセッションごとに1から。
  assert(bench.rx.send_status(status_wifi, bench.now));
  bench.pump(pi_client, pi);
  auto statuses = pi_client.read_all();
  assert(statuses.size() == 1 && statuses[0].size() == status_size);
  assert(statuses[0][0] == static_cast<uint8_t>(MessageType::Status));
  assert(read32(statuses[0].data() + 2) == 1);
  assert(statuses[0][6] == static_cast<uint8_t>(State::Armed));

  // 認証済みで形式不正のCOMMANDはFAULT。
  uint8_t bad[command_size - 1] = {1, protocol_version};
  pi_client.write(bad, sizeof(bad));
  bench.pump(pi_client, pi);
  assert(bench.rx.safety.state == State::Fault);
}

void wrong_key_test() {
  Bench bench;
  PskConfig wrong = operator_key();
  wrong.key[0] ^= 0xff;
  Client attacker(&bench.now, wrong);
  assert(!bench.connect(attacker, spoofed));
  assert(!bench.rx.established() && bench.rx.safety.state == State::Disarm);
  PskConfig other = operator_key();
  other.identity = "intruder";
  Client stranger(&bench.now, other);
  assert(!bench.connect(stranger, spoofed));
  assert(!bench.rx.established() && bench.rx.safety.state == State::Disarm);
  // 失敗したハンドシェイクの後も、正しい鍵ならすぐ確立できる。
  Client pi_client(&bench.now, operator_key());
  assert(bench.connect(pi_client, pi));
}

void cookie_and_flood_test() {
  Bench bench;
  Client pi_client(&bench.now, operator_key());
  pi_client.handshake_step();
  Datagram hello = pi_client.outbox.front();
  // 送信元を偽装したClientHello: HelloVerifyRequestだけ返し、状態を持たない。
  for (int i = 0; i < 100; i++) {
    Endpoint e = spoofed;
    e.port = static_cast<uint16_t>(41000 + i);
    bench.rx.receive(e, hello.data(), hello.size(), bench.now, true);
  }
  assert(bench.sent.size() == 100);
  for (auto &[to, d] : bench.sent)
    assert(d.size() <= hello.size()); // 増幅しない
  bench.sent.clear();
  // 認証できないごみは無視する。安全状態も期限も変えない。
  Datagram junk(64, 0x17);
  for (int i = 0; i < 1000; i++)
    bench.rx.receive(spoofed, junk.data(), junk.size(), bench.now, true);
  assert(bench.sent.empty() && bench.rx.safety.state == State::Disarm);
  // 正規のクライアントは影響を受けない。
  bench.pump(pi_client, pi);
  assert(bench.connect(pi_client, pi));
}

// 盗聴したcookie付きClientHelloを、平文のalertレコードの後ろに隠して、
// 正規の送信元から送っても、確立済みセッションは切れない。
void hidden_client_hello_test() {
  Bench bench;
  Client c(&bench.now, operator_key());
  std::vector<Datagram> captured;
  bool done = false;
  for (int i = 0; i < 50 && !done; i++) {
    done = c.handshake_step();
    for (auto &d : c.outbox)
      captured.push_back(d);
    bench.pump(c, pi);
    bench.now++;
    bench.rx.tick(bench.now, true);
  }
  assert(done && bench.rx.established());
  bench.command(c, pi, {1, Action::Disarm, {}});
  bench.command(c, pi, {2, Action::Arm, {}});
  assert(bench.rx.safety.state == State::Armed);
  const Datagram &hello = captured.at(1); // cookie付きの2回目
  assert(hello[0] == 22 && hello[13] == 1);
  Datagram evil = {21, 0xfe, 0xfd, 0, 0, 0, 0, 0, 0, 0, 9, 0, 2, 1, 0};
  evil.insert(evil.end(), hello.begin(), hello.end());
  bench.rx.receive(pi, evil.data(), evil.size(), bench.now, true);
  bench.rx.receive(pi, hello.data(), hello.size(), bench.now, true);
  assert(bench.rx.established() && bench.rx.safety.state == State::Armed);
  bench.command(c, pi, {3, Action::Drive, {1, 0, 0}});
  assert(bench.rx.demand.vx == 1);
}

// 鍵を持たない相手がcookieを通してハンドシェイク枠を握り続けても、
// 正規のクライアントは再接続できる。
void slot_hogging_test() {
  Bench bench;
  PskConfig none = operator_key();
  none.key.fill(0x55); // 鍵を知らない
  for (int round = 0; round < 5; round++) {
    Client attacker(&bench.now, none);
    attacker.handshake_step();
    bench.pump(attacker, spoofed); // HelloVerifyRequest
    attacker.handshake_step();
    bench.pump(attacker, spoofed); // cookie付き → 枠を確保
    bench.now += DtlsServer::handshake_preempt_ms + 1;
    Endpoint reconnect = pi; // 送信側は張り直すたびに新しいポートを使う
    reconnect.port = static_cast<uint16_t>(41000 + round);
    Client legit(&bench.now, operator_key());
    assert(bench.connect(legit, reconnect));
    bench.now += 10;
  }
}

// slot 0の確立済みセッションが無通信で閉じても、進行中のハンドシェイクは完了する。
void idle_close_during_handshake_test() {
  Bench bench;
  Client first(&bench.now, operator_key());
  assert(bench.connect(first, pi));
  Endpoint other = pi;
  other.port = 40005;
  bench.now += DtlsServer::idle_timeout_ms - 100; // 期限切れの直前
  Client second(&bench.now, operator_key());
  second.handshake_step();
  bench.pump(second, other);
  second.handshake_step();
  bench.pump(second, other); // ハンドシェイク枠を確保
  bench.now += 200;
  bench.rx.tick(bench.now, true); // 確立済みを無通信で閉じる
  assert(!bench.rx.established());
  assert(bench.connect(second, other));
  assert(bench.rx.established());
}

// サーバーの最終フライト(CCS+Finished)が1回失われても、クライアントの再送で
// 確立できる(再送には平文のClientKeyExchangeが含まれる)。
void lost_final_flight_test() {
  Bench bench;
  Client c(&bench.now, operator_key());
  bool dropped = false, done = false;
  for (int i = 0; i < 200 && !done; i++) {
    done = c.handshake_step();
    while (!c.outbox.empty()) {
      Datagram d = std::move(c.outbox.front());
      c.outbox.pop_front();
      bool before = bench.rx.established();
      bench.rx.receive(pi, d.data(), d.size(), bench.now, true);
      if (!dropped && !before && bench.rx.established()) {
        bench.sent.clear(); // 最終フライトを失う
        dropped = true;
      }
    }
    for (auto &[to, d] : bench.sent)
      if (to == pi)
        c.inbox.push_back(d);
    bench.sent.clear();
    bench.now += 50;
    bench.rx.tick(bench.now, true);
  }
  assert(dropped && done && !c.failed);
  bench.command(c, pi, {1, Action::Disarm, {}});
  bench.command(c, pi, {2, Action::Arm, {}});
  assert(bench.rx.safety.state == State::Armed);
}

// 長引いた正規のハンドシェイクを、cookieを持たない偽装ClientHelloでは奪えない。
void spoofed_preempt_test() {
  Bench bench;
  Client legit(&bench.now, operator_key());
  legit.handshake_step();
  bench.pump(legit, pi); // HelloVerifyRequest
  legit.handshake_step();
  for (auto &d : legit.outbox) // cookie付きClientHello。返信は失われる
    bench.rx.receive(pi, d.data(), d.size(), bench.now, true);
  legit.outbox.clear();
  bench.sent.clear();
  bench.now += DtlsServer::handshake_preempt_ms + 100;
  Client spoof(&bench.now, operator_key());
  spoof.handshake_step(); // cookie無しのClientHello
  for (int i = 0; i < 20; i++) {
    Endpoint e = spoofed;
    e.port = static_cast<uint16_t>(42000 + i);
    bench.rx.receive(e, spoof.outbox.front().data(),
                     spoof.outbox.front().size(), bench.now, true);
  }
  bench.sent.clear();
  assert(bench.connect(legit, pi)); // 再送で続きから完了する
}

void new_session_test() {
  Bench bench;
  Client first(&bench.now, operator_key());
  assert(bench.connect(first, pi));
  bench.command(first, pi, {1, Action::Disarm, {}});
  bench.command(first, pi, {2, Action::Arm, {}});
  assert(bench.rx.safety.state == State::Armed);
  // 途中で止まったハンドシェイクでは、今のセッションは切れない。
  Client stalled(&bench.now, operator_key());
  stalled.handshake_step();
  bench.pump(stalled, spoofed);
  bench.command(first, pi, {3, Action::Drive, {0.5f, 0, 0}});
  assert(bench.rx.demand.vx == 0.5f);
  bench.now += DtlsServer::handshake_timeout_ms + 1;
  bench.rx.tick(bench.now, true);
  // 新しいセッションの確立: ARMEDはFAULT。新セッション内でDISARM→ARMが必要。
  bench.now += 1;
  Endpoint restarted = pi;
  restarted.port = 40002;
  Client second(&bench.now, operator_key());
  assert(bench.connect(second, restarted));
  assert(bench.rx.safety.state == State::Fault && neutral(bench.rx.demand));
  bench.command(second, restarted, {1, Action::Arm, {}});
  assert(bench.rx.safety.state == State::Fault);
  bench.command(second, restarted, {2, Action::Disarm, {}});
  bench.command(second, restarted, {3, Action::Arm, {}});
  assert(bench.rx.safety.state == State::Armed);
  // 古いセッションは閉じられ、その指令は効かない。
  bench.command(first, pi, {4, Action::Stop, {}});
  assert(bench.rx.safety.state == State::Armed);
  // 無通信の期限切れでセッションを閉じる。
  bench.now += DtlsServer::idle_timeout_ms + 1;
  bench.rx.tick(bench.now, true);
  assert(!bench.rx.established() && bench.rx.safety.state == State::Fault);
}

void config_test() {
  Bench bench;
  Client pi_client(&bench.now, operator_key());
  assert(bench.connect(pi_client, pi));
  auto request = [&](uint32_t id, std::initializer_list<ConfigEntry> entries) {
    ConfigSet c;
    c.request_id = id;
    for (auto e : entries)
      c.entries[c.count++] = e;
    uint8_t b[64];
    size_t n = encode_config_set(c, b, sizeof(b));
    pi_client.write(b, n);
    bench.pump(pi_client, pi);
    auto acks = pi_client.read_all();
    assert(acks.size() == 1 && acks[0].size() == config_ack_size);
    assert(read32(acks[0].data() + 2) == id);
    return static_cast<ConfigResult>(acks[0][6]);
  };
  bench.command(pi_client, pi, {1, Action::Disarm, {}});
  assert(request(1, {{param_id(Param::SpeedKp), 12},
                     {param_id(Param::SpeedKi), 2}}) == ConfigResult::Applied);
  assert(bench.configs.back().second == ConfigResult::Applied);
  assert(request(2, {{param_id(Param::SpeedKp), 5},
                     {param_id(Param::SpeedKi), 99}}) ==
         ConfigResult::OutOfRange);
  bench.command(pi_client, pi, {2, Action::Arm, {}});
  assert(bench.rx.safety.state == State::Armed);
  assert(request(3, {{param_id(Param::SpeedKp), 5}}) ==
         ConfigResult::NotDisarmed);
  assert(bench.configs.size() == 3 &&
         bench.configs.back().second == ConfigResult::NotDisarmed);
  // 設定変更の要求ではFAULTにならない。
  assert(bench.rx.safety.state == State::Armed);
}

void allowed_address_test() {
  Bench bench(std::array<uint8_t, 4>{10, 42, 0, 1});
  Client other(&bench.now, operator_key());
  assert(!bench.connect(other, spoofed)); // 応答しない
  Client pi_client(&bench.now, operator_key());
  assert(bench.connect(pi_client, pi));
}

/// 受信からPI・電流指令までの結合。
void control_loop_test() {
  Bench bench;
  Client pi_client(&bench.now, operator_key());
  assert(bench.connect(pi_client, pi));
  Feedback feedback;
  for (int i = 0; i < 4; i++) {
    CanFrame f;
    f.id = 0x201 + i;
    f.size = 8;
    feedback.receive(f, bench.now);
  }
  Chassis body(fixture(), {1, 1, 1, 100, 10000, .08});
  ControlLoop loop(bench.rx, body, feedback);
  bench.command(pi_client, pi, {1, Action::Disarm, {}});
  bench.command(pi_client, pi, {2, Action::Arm, {}});
  bench.command(pi_client, pi, {3, Action::Drive, {1, 0, 0}});
  auto moving = loop.step(bench.now + 1, .005, true, true, true);
  assert(moving.data[5] != 0);
  assert(std::abs(body.targets()[2] - 50) < 0.02f);
  // フィードバック喪失は即時にゼロ電流・リセット。
  auto stopped = loop.step(bench.now + 101, .005, true, true, true);
  for (auto b : stopped.data)
    assert(b == 0);
  assert(bench.rx.safety.state == State::Fault);
  loop.transport_fault();
  assert(neutral(bench.rx.demand));
}
} // namespace

int main() {
  armed_drive_test();
  wrong_key_test();
  cookie_and_flood_test();
  hidden_client_hello_test();
  slot_hogging_test();
  idle_close_during_handshake_test();
  lost_final_flight_test();
  spoofed_preempt_test();
  new_session_test();
  config_test();
  allowed_address_test();
  control_loop_test();
  std::cout << "All security checks passed\n";
}

#include "security/dtls_server.hpp"
#include "mbedtls/ctr_drbg.h"
#include "mbedtls/entropy.h"
#include "mbedtls/platform_util.h"
#include "mbedtls/ssl.h"
#include "mbedtls/ssl_cookie.h"
#if defined(MBEDTLS_PSA_CRYPTO_C)
#include "psa/crypto.h"
#endif
#include <cstring>
#include <stdexcept>
#include <utility>
namespace sakura {
namespace {
/// 許可する暗号スイート(PSK + AES-128-GCM)。
const int ciphersuites[] = {MBEDTLS_TLS_PSK_WITH_AES_128_GCM_SHA256, 0};
/// ハンドシェイク再送の初期値と上限[ms]。
constexpr uint32_t retransmit_min_ms = 200, retransmit_max_ms = 1600;
/// DTLSレコードヘッダー: type(1) version(2) epoch(2) seq(6) length(2)。
constexpr size_t record_header = 13;
constexpr uint8_t content_handshake = 22, handshake_client_hello = 1;
constexpr const char *drbg_label = "sakura dtls";

/// cookieの有効期限[s]。盗聴したClientHelloを再利用できる時間を短くする。
constexpr unsigned long cookie_timeout_s = 5;

/// 先頭が平文(epoch 0)のClientHelloのdatagramならtrue。
bool client_hello(const uint8_t *data, size_t size) {
  return size > record_header && data[0] == content_handshake && data[3] == 0 &&
         data[4] == 0 && data[record_header] == handshake_client_hello;
}

/**
 * @brief 平文(epoch 0)のClientHelloレコードを1つも含まず、長さが整合すればtrue。
 *
 * 確立済みセッションへは平文のClientHelloを渡さない。mbedTLSは同じ送信元からの
 * cookie付きClientHelloを再接続とみなし、確立済みセッションを内部でresetする
 * (MBEDTLS_SSL_DTLS_CLIENT_PORT_REUSE)。そのため盗聴したClientHelloを他の
 * レコードの後ろに隠して送られると、セッションを切られる。それ以外の平文
 * レコード(最終フライトの再送に含まれるClientKeyExchangeなど)は通す。
 */
bool no_client_hello_record(const uint8_t *data, size_t size) {
  size_t offset = 0;
  while (offset < size) {
    if (size - offset < record_header)
      return false;
    const uint8_t *r = data + offset;
    size_t length = size_t(r[11]) << 8 | r[12];
    if (length > size - offset - record_header)
      return false;
    if (r[0] == content_handshake && r[3] == 0 && r[4] == 0 && length > 0 &&
        r[record_header] == handshake_client_hello)
      return false;
    offset += record_header + length;
  }
  return size > 0;
}

/// DTLSハンドシェイクヘッダー: type(1) length(3) message_seq(2) offset(3) frag(3)。
constexpr size_t handshake_header = 12;
/// ClientHello本文のcookie長の位置: version(2) random(32) の後のsession_idの後。
constexpr size_t hello_random_end = 2 + 32;

uint32_t read24(const uint8_t *b) {
  return uint32_t(b[0]) << 16 | uint32_t(b[1]) << 8 | b[2];
}

/**
 * @brief 先頭レコードのClientHelloから、断片化されていないcookieを取り出す。
 * @return cookieが見つかればtrue(長さ0も含む)。
 */
bool hello_cookie(const uint8_t *data, size_t size, const uint8_t *&cookie,
                  size_t &cookie_size) {
  if (!client_hello(data, size))
    return false;
  size_t record = size_t(data[11]) << 8 | data[12];
  if (record > size - record_header || record < handshake_header)
    return false;
  const uint8_t *h = data + record_header;
  uint32_t length = read24(h + 1), frag_offset = read24(h + 6),
           frag_length = read24(h + 9);
  if (frag_offset != 0 || frag_length != length ||
      length > record - handshake_header)
    return false;
  const uint8_t *body = h + handshake_header;
  size_t at = hello_random_end;
  if (length < at + 1)
    return false;
  at += 1 + body[at]; // session_id
  if (length < at + 1)
    return false;
  cookie_size = body[at];
  if (length < at + 1 + cookie_size)
    return false;
  cookie = body + at + 1;
  return true;
}
} // namespace

/// mbedTLSのSSLコンテキスト1つ分と、その入出力・タイマーの状態。
struct Slot {
  DtlsServer::Impl *owner = nullptr;
  mbedtls_ssl_context ssl{};
  Endpoint peer{};
  bool bound = false; ///< ハンドシェイク中、または確立済み。
  const uint8_t *in = nullptr;
  size_t in_size = 0;
  uint64_t timer_start = 0, started = 0, last_rx = 0;
  uint32_t timer_int = 0, timer_fin = 0;
};

struct DtlsServer::Impl {
  PskConfig config;
  Output output;
  uint64_t now = 0;
  uint32_t generation = 0;
  mbedtls_entropy_context entropy{};
  mbedtls_ctr_drbg_context drbg{};
  mbedtls_ssl_config conf{};
  mbedtls_ssl_cookie_ctx cookie{};
  /// 0,1: 確立済みとハンドシェイク用。2: HelloVerifyRequestを返すだけのprobe。
  std::array<Slot, 3> slots{};
  int active = -1; ///< 確立済みのslot。無ければ-1。
  int hs = 0;      ///< ハンドシェイク用のslot。activeとは常に別。

  ~Impl() {
    for (Slot &s : slots)
      mbedtls_ssl_free(&s.ssl);
    mbedtls_ssl_cookie_free(&cookie);
    mbedtls_ssl_config_free(&conf);
    mbedtls_ctr_drbg_free(&drbg);
    mbedtls_entropy_free(&entropy);
    mbedtls_platform_zeroize(config.key.data(), config.key.size());
  }
  Slot &handshake() { return slots[hs]; }
  Slot &probe() { return slots[2]; }
  /// ハンドシェイク枠が使用中のとき、cookieを持たない(または古い)ClientHelloへ
  /// HelloVerifyRequestだけを返す。状態は残さない(cookieはステートレス)。
  void verify_only(const Endpoint &from, const uint8_t *data, size_t size) {
    Slot &p = probe();
    reset(p);
    p.peer = from;
    std::array<uint8_t, 6> id = transport_id(from);
    if (mbedtls_ssl_set_client_transport_id(&p.ssl, id.data(), id.size()) ==
        0) {
      p.in = data;
      p.in_size = size;
      (void)mbedtls_ssl_handshake(&p.ssl); // HELLO_VERIFY_REQUIREDのはず
    }
    reset(p);
  }
  static std::array<uint8_t, 6> transport_id(const Endpoint &e) {
    return {e.address[0],
            e.address[1],
            e.address[2],
            e.address[3],
            static_cast<uint8_t>(e.port >> 8),
            static_cast<uint8_t>(e.port)};
  }
  /// ClientHelloのcookieが、この送信元に対して発行した有効なものならtrue。
  bool valid_cookie(const Endpoint &from, const uint8_t *data, size_t size) {
    const uint8_t *c = nullptr;
    size_t n = 0;
    if (!hello_cookie(data, size, c, n) || n == 0)
      return false;
    std::array<uint8_t, 6> id = transport_id(from);
    return mbedtls_ssl_cookie_check(&cookie, c, n, id.data(), id.size()) == 0;
  }
  void reset(Slot &s) {
    // 失敗しうるのはメモリ確保だけ。その場合も次の利用前に再びresetする。
    (void)mbedtls_ssl_session_reset(&s.ssl);
    s.bound = false;
    s.in = nullptr;
    s.in_size = 0;
    s.timer_fin = 0;
  }
  void close_active() {
    if (active < 0)
      return;
    Slot &s = slots[active];
    mbedtls_ssl_close_notify(&s.ssl);
    reset(s);
    active = -1;
  }
  void read_all(Slot &s, const Message &on_message) {
    uint8_t buf[max_message_size];
    for (;;) {
      int r = mbedtls_ssl_read(&s.ssl, buf, sizeof(buf));
      if (r > 0) {
        s.last_rx = now;
        if (on_message)
          on_message(buf, static_cast<size_t>(r));
        continue;
      }
      if (r != MBEDTLS_ERR_SSL_WANT_READ && r != MBEDTLS_ERR_SSL_WANT_WRITE)
        close_active(); // 相手の終了通知・認証済み経路の異常
      return;
    }
  }
  /// ハンドシェイクを進める。完了して確立済みと入れ替えたらtrue。
  bool step_handshake(Slot &s) {
    int r = mbedtls_ssl_handshake(&s.ssl);
    if (r == 0) {
      close_active();
      active = hs;
      hs = 1 - hs; // 閉じた旧セッションのslot(未使用)を次のハンドシェイクへ
      s.last_rx = now;
      generation++;
      return true;
    }
    if (r == MBEDTLS_ERR_SSL_WANT_READ || r == MBEDTLS_ERR_SSL_WANT_WRITE) {
      if (!s.bound) {
        s.bound = true; // cookieを確認できた相手だけ状態を持つ
        s.started = now;
      }
      return false;
    }
    reset(s); // HelloVerifyRequest送信済み・鍵違い・その他の失敗
    return false;
  }
};

namespace {
int bio_send(void *p, const unsigned char *buf, size_t len) {
  auto *s = static_cast<Slot *>(p);
  s->owner->output(s->peer, buf, len);
  return static_cast<int>(len);
}
int bio_recv(void *p, unsigned char *buf, size_t len) {
  auto *s = static_cast<Slot *>(p);
  if (!s->in)
    return MBEDTLS_ERR_SSL_WANT_READ;
  if (len < s->in_size) {
    s->in = nullptr;
    return MBEDTLS_ERR_SSL_WANT_READ; // 大きすぎるdatagramは捨てる
  }
  std::memcpy(buf, s->in, s->in_size);
  int n = static_cast<int>(s->in_size);
  s->in = nullptr;
  s->in_size = 0;
  return n;
}
void timer_set(void *p, uint32_t int_ms, uint32_t fin_ms) {
  auto *s = static_cast<Slot *>(p);
  s->timer_start = s->owner->now;
  s->timer_int = int_ms;
  s->timer_fin = fin_ms;
}
int timer_get(void *p) {
  auto *s = static_cast<Slot *>(p);
  if (s->timer_fin == 0)
    return -1;
  uint64_t elapsed = s->owner->now - s->timer_start;
  if (elapsed >= s->timer_fin)
    return 2;
  return elapsed >= s->timer_int ? 1 : 0;
}
int psk_callback(void *p, mbedtls_ssl_context *ssl,
                 const unsigned char *identity, size_t size) {
  auto *impl = static_cast<DtlsServer::Impl *>(p);
  // identityはDTLS上でも平文で送られる公開値。鍵そのものはmbedTLSが扱う。
  const std::string &want = impl->config.identity;
  if (size != want.size() || std::memcmp(identity, want.data(), size) != 0)
    return MBEDTLS_ERR_SSL_UNKNOWN_IDENTITY;
  return mbedtls_ssl_set_hs_psk(ssl, impl->config.key.data(),
                                impl->config.key.size());
}
} // namespace

DtlsServer::DtlsServer(PskConfig config, Output output)
    : impl_(std::make_unique<Impl>()) {
  bool zero = true;
  for (uint8_t b : config.key)
    zero &= b == 0;
  if (config.identity.empty() || zero || !output)
    throw std::invalid_argument("PSK identity and key required");
  Impl &m = *impl_;
  m.config = std::move(config);
  m.output = std::move(output);
#if defined(MBEDTLS_PSA_CRYPTO_C)
  if (psa_crypto_init() != PSA_SUCCESS)
    throw std::runtime_error("psa_crypto_init");
#endif
  mbedtls_entropy_init(&m.entropy);
  mbedtls_ctr_drbg_init(&m.drbg);
  mbedtls_ssl_config_init(&m.conf);
  mbedtls_ssl_cookie_init(&m.cookie);
  for (Slot &s : m.slots) {
    s.owner = &m;
    mbedtls_ssl_init(&s.ssl);
  }
  bool ok =
      mbedtls_ctr_drbg_seed(&m.drbg, mbedtls_entropy_func, &m.entropy,
                            reinterpret_cast<const unsigned char *>(drbg_label),
                            std::strlen(drbg_label)) == 0 &&
      mbedtls_ssl_config_defaults(&m.conf, MBEDTLS_SSL_IS_SERVER,
                                  MBEDTLS_SSL_TRANSPORT_DATAGRAM,
                                  MBEDTLS_SSL_PRESET_DEFAULT) == 0 &&
      mbedtls_ssl_cookie_setup(&m.cookie, mbedtls_ctr_drbg_random, &m.drbg) ==
          0;
  if (ok) {
    mbedtls_ssl_cookie_set_timeout(&m.cookie, cookie_timeout_s);
    mbedtls_ssl_conf_rng(&m.conf, mbedtls_ctr_drbg_random, &m.drbg);
    mbedtls_ssl_conf_ciphersuites(&m.conf, ciphersuites);
    mbedtls_ssl_conf_min_tls_version(&m.conf, MBEDTLS_SSL_VERSION_TLS1_2);
    mbedtls_ssl_conf_max_tls_version(&m.conf, MBEDTLS_SSL_VERSION_TLS1_2);
    mbedtls_ssl_conf_psk_cb(&m.conf, psk_callback, &m);
    mbedtls_ssl_conf_dtls_cookies(&m.conf, mbedtls_ssl_cookie_write,
                                  mbedtls_ssl_cookie_check, &m.cookie);
    mbedtls_ssl_conf_dtls_anti_replay(&m.conf, MBEDTLS_SSL_ANTI_REPLAY_ENABLED);
    mbedtls_ssl_conf_handshake_timeout(&m.conf, retransmit_min_ms,
                                       retransmit_max_ms);
    for (Slot &s : m.slots) {
      ok = ok && mbedtls_ssl_setup(&s.ssl, &m.conf) == 0;
      mbedtls_ssl_set_bio(&s.ssl, &s, bio_send, bio_recv, nullptr);
      mbedtls_ssl_set_timer_cb(&s.ssl, &s, timer_set, timer_get);
    }
  }
  if (!ok)
    throw std::runtime_error("mbedTLS DTLS setup failed"); // ~Implが解放する
}

DtlsServer::~DtlsServer() = default;

bool DtlsServer::input(const Endpoint &from, const uint8_t *data, size_t size,
                       uint64_t now, const Message &on_message) {
  Impl &m = *impl_;
  m.now = now;
  if (!data || size == 0)
    return false;
  Slot &hs = m.handshake();
  Slot *target = nullptr;
  if (hs.bound && from == hs.peer)
    target = &hs;
  else if (m.active >= 0 && from == m.slots[m.active].peer &&
           no_client_hello_record(data, size))
    target = &m.slots[m.active];
  else if (client_hello(data, size) &&
           !(m.active >= 0 && from == m.slots[m.active].peer) &&
           (!hs.bound || (now - hs.started > handshake_preempt_ms &&
                          m.valid_cookie(from, data, size)))) {
    // 確立済みの相手と同じ送信元には枠を結びつけない。結びつけると、その相手の
    // 暗号化レコードがハンドシェイク枠へ流れ、盗聴したClientHelloの再送で
    // セッションを止められる。送信側は張り直すたびに新しい送信元ポートを使う。
    // 長引いているハンドシェイクは、正しいcookieを持つ新しいClientHelloに
    // 枠を譲る。正規のPSKハンドシェイクは数十msで終わるので、鍵を持たない
    // 相手が枠を握り続けて再接続を妨げることはできない。cookieを確かめるので、
    // 送信元を偽装したClientHelloでは枠を奪えない。
    m.reset(hs);
    hs.peer = from;
    std::array<uint8_t, 6> id = Impl::transport_id(from);
    if (mbedtls_ssl_set_client_transport_id(&hs.ssl, id.data(), id.size()) != 0)
      return false;
    target = &hs;
  } else if (client_hello(data, size) &&
             !(m.active >= 0 && from == m.slots[m.active].peer) &&
             !m.valid_cookie(from, data, size)) {
    // 枠は使用中。cookieを渡すだけにして、正規の相手が次のClientHelloで
    // 長引いた枠を譲り受けられるようにする。
    m.verify_only(from, data, size);
    return false;
  } else
    return false; // 知らない相手、またはcookie付きでも枠を譲る条件を満たさない
  target->in = data;
  target->in_size = size;
  if (target != &hs) {
    m.read_all(*target, on_message);
    return false;
  }
  bool established = m.step_handshake(hs);
  if (established)
    m.read_all(m.slots[m.active], on_message);
  return established;
}

void DtlsServer::poll(uint64_t now) {
  Impl &m = *impl_;
  m.now = now;
  Slot &hs = m.handshake();
  if (hs.bound) {
    if (now - hs.started > handshake_timeout_ms)
      m.reset(hs);
    else
      m.step_handshake(hs); // 再送タイマー
  }
  if (m.active >= 0 && now - m.slots[m.active].last_rx > idle_timeout_ms)
    m.close_active();
}

bool DtlsServer::send(const uint8_t *data, size_t size, uint64_t now) {
  Impl &m = *impl_;
  m.now = now;
  if (m.active < 0 || size > max_message_size)
    return false;
  return mbedtls_ssl_write(&m.slots[m.active].ssl, data, size) ==
         static_cast<int>(size);
}

bool DtlsServer::established() const { return impl_->active >= 0; }

std::optional<Endpoint> DtlsServer::peer() const {
  if (impl_->active < 0)
    return std::nullopt;
  return impl_->slots[impl_->active].peer;
}

uint32_t DtlsServer::generation() const { return impl_->generation; }
} // namespace sakura

#include "storage/tuning_store.hpp"
#include <Preferences.h>
#include <cstring>
namespace sakura {
namespace {
constexpr const char *kNamespace = "sakura";
constexpr const char *kKey = "tuning";
/// 保存形式の版。Tuningの並びや意味を変えたら上げる(旧い保存は無視される)。
constexpr uint8_t kFormat = 1;
struct Stored {
  uint8_t format;
  Tuning values;
};
bool read(Stored &s) {
  Preferences prefs;
  if (!prefs.begin(kNamespace, true))
    return false;
  bool ok = prefs.getBytesLength(kKey) == sizeof(Stored) &&
            prefs.getBytes(kKey, &s, sizeof(Stored)) == sizeof(Stored);
  prefs.end();
  return ok && s.format == kFormat;
}
} // namespace
bool load_tuning(Tuning &t) {
  Stored s{};
  if (!read(s) || !valid_tuning(s.values))
    return false;
  t = s.values;
  return true;
}
bool save_tuning(const Tuning &t) {
  Stored s{};
  s.format = kFormat;
  s.values = t;
  Stored old{};
  if (read(old) && std::memcmp(&old.values, &t, sizeof(Tuning)) == 0)
    return true;
  Preferences prefs;
  if (!prefs.begin(kNamespace, false))
    return false;
  bool ok = prefs.putBytes(kKey, &s, sizeof(Stored)) == sizeof(Stored);
  prefs.end();
  return ok;
}
} // namespace sakura

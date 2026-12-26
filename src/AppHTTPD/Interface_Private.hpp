
#ifndef APPHTTPD_INTERFACE_PRIVATE
#define APPHTTPD_INTERFACE_PRIVATE

#include <stdint.h>
#include <time.h>

#include "AppConfig/Interface.hpp"

namespace zw::esp8266::app::httpd {

struct ServingConfig {
  config::AppConfig::HttpServer httpd;
  bool dav_enabled;
  bool provisioning;
};

extern const ServingConfig& serving_config(void);

inline uint32_t etag_mtime_tag(time_t mtime) {
  const uint64_t m = static_cast<uint64_t>(mtime);
  return static_cast<uint32_t>(m ^ (m >> 32));
}

}  // namespace zw::esp8266::app::httpd

#endif  // APPHTTPD_INTERFACE_PRIVATE

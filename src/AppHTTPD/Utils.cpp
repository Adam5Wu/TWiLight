#include <stdio.h>

#include <iterator>
#include <string>

#include "esp_err.h"
#include "esp_http_server.h"
#include "esp_log.h"

#include "cJSON.h"

#include "ZWUtils.hpp"

#include "Interface.hpp"

namespace zw::esp8266::app::httpd {

inline constexpr char TAG[] = "HTTPD-UTILS";

utils::DataOrError<std::string> query_parse_param(const char* query_frag, const char* name,
                                                  size_t expect_len) {
  if (*query_frag != '?') {
    ESP_LOGD(TAG, "Not a query fragment: '%s'", query_frag);
    return ESP_ERR_NOT_FOUND;
  }

  std::string result;
  if (expect_len == 0) {
    esp_err_t status = httpd_query_key_value(query_frag + 1, name, NULL, &expect_len);
    // The key is present but has no value
    if (status == ESP_OK) return result;
    // All other status are unexpected
    if (status != ESP_ERR_HTTPD_RESULT_TRUNC) return status;
    // Exclude the null-terminator.
    --expect_len;
  }
  result.resize(expect_len);

  // Include space for null-terminator for the ESP API.
  ++expect_len;
  ESP_RETURN_ON_ERROR(httpd_query_key_value(query_frag + 1, name, &result.front(), &expect_len));
  result.resize(expect_len - 1);
  ESP_LOGD(TAG, "Query [%s] = '%s' (%zu)", name, result.c_str(), expect_len);
  return result;
}

inline constexpr char HTTP_HEADER_CONTENT_LENGTH[] = "Content-Length";

esp_err_t send_file(httpd_req_t* req, FILE* f, size_t size) {
  char size_buf[12];
  snprintf(size_buf, std::size(size_buf), "%zu", size);
  ESP_RETURN_ON_ERROR(httpd_resp_set_hdr(req, HTTP_HEADER_CONTENT_LENGTH, size_buf));

  char buf[1024];
  while (size_t read_len = fread(buf, 1, std::size(buf), f)) {
    ESP_RETURN_ON_ERROR(httpd_resp_send_chunk(req, buf, read_len));
    size -= read_len;
  }
  if (size) ESP_LOGW(TAG, "File read short by %zu bytes", size);
  return httpd_resp_send_chunk(req, NULL, 0);
}

esp_err_t send_json(httpd_req_t* req, const cJSON* json) {
  utils::AutoReleaseRes<char*> json_str(cJSON_Print(json), cJSON_free);
  if (*json_str == nullptr) {
    return httpd_resp_send_err(req, HTTPD_500_INTERNAL_SERVER_ERROR, "Failed to print JSON data");
  }

  ESP_RETURN_ON_ERROR(httpd_resp_set_type(req, HTTPD_TYPE_JSON));
  ESP_RETURN_ON_ERROR(httpd_resp_send(req, *json_str, HTTPD_RESP_USE_STRLEN));
  return ESP_OK;
}

esp_err_t receive_json(httpd_req_t* req, utils::AutoReleaseRes<cJSON*>& json) {
  if (req->content_len == 0) {
    httpd_resp_send_err(req, HTTPD_400_BAD_REQUEST, "Empty JSON payload");
    return ESP_ERR_INVALID_ARG;
  }
  std::string config_str(req->content_len, '\0');
  if (int recv_len = httpd_req_recv(req, &config_str.front(), config_str.length() + 1);
      recv_len != req->content_len) {
    ESP_LOGW(TAG, "Receive short, expect %zu, got %d", req->content_len, recv_len);
    httpd_resp_send_err(req, HTTPD_400_BAD_REQUEST, "Not all data received");
    return ESP_ERR_INVALID_SIZE;
  }
  // Skip checking "Content-Type", just try parse as JSON.
  json = utils::AutoReleaseRes<cJSON*>(cJSON_ParseWithOpts(config_str.data(), NULL, true),
                                       cJSON_Delete);
  if (*json == nullptr) {
    const char* err_ptr = cJSON_GetErrorPtr();
    if (err_ptr != nullptr && err_ptr >= config_str.data()) {
      ESP_LOGW(TAG, "Failed to parse data (around byte %td)", err_ptr - config_str.data());
    } else {
      ESP_LOGW(TAG, "Failed to parse JSON data");
    }
    httpd_resp_send_err(req, HTTPD_400_BAD_REQUEST, "Payload failed to parse as JSON");
    return ESP_ERR_INVALID_ARG;
  }
  return ESP_OK;
}

}  // namespace zw::esp8266::app::httpd
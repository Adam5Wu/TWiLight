
#ifndef APPSTORAGE_INTERFACE
#define APPSTORAGE_INTERFACE

#include <stddef.h>
#include <stdint.h>

#include <memory>
#include <type_traits>

#include "esp_err.h"
#include "esp_system.h"

#include "ZWUtils.hpp"

#include "RTCReflect.hpp"

namespace zw::esp8266::app::storage {

class RTCAlloc {
 public:
  RTCAlloc() = default;

  // Returns false if allocation was unsuccessful.
  operator bool() const { return base_; }

 protected:
  RTCAlloc(void* base) : base_(base) {}
  const void* data() const;
  esp_err_t update(const void* in, size_t size);

  void* base_ = nullptr;
};

// Simple raw access to a piece of allocated RTC memory.
class RTCRawData : public RTCAlloc {
 public:
  const void* get(void) const { return data(); }
  esp_err_t update(const void* in, size_t size);

 protected:
  friend RTCRawData rtcmem_alloc_raw(size_t, uint32_t, uint32_t);
  RTCRawData(void* base, size_t size) : RTCAlloc(base), size_(size) {}

  size_t size_;
};

// Static typed access to a piece of allocated RTC memory.
template <typename T>
class RTCData : public RTCAlloc {
 public:
  RTCData() = default;

  const T* get(void) const { return static_cast<const T*>(data()); }
  esp_err_t put(const T* in) { return update(in, sizeof(T)); }

  const T& operator*() const { return *get(); }
  const T* operator->() const { return get(); }

  RTCData& operator=(const T& in) {
    if (put(&in) != ESP_OK) ets_printf("RTCData assignment failed!");
    return *this;
  }

 protected:
  template <typename X, uint32_t N>
  friend RTCData<X> rtcmem_alloc(void);

  // Since size is statically defined, no need to track it.
  RTCData(RTCRawData&& alloc) : RTCAlloc(alloc) {}
};

// Allocate an RTC memory region of given size with compile-time name and type salts.
// Note that the allocation does NOT initialize (e.g zero-fill)
// since the entire point of putting data in RTC memory is to
// persist across reboot.
//
// Warning: the order of allocation is *VERY IMPORTANT*!
// Callers must allocate during module init() before rtcmem_alloc_complete().
//
// Allocation can fail if the space ran out. The caller should
// check using the bool() operator before use.
extern RTCRawData rtcmem_alloc_raw(size_t size, uint32_t name_salt, uint32_t type_salt);

// Allocate a (statically) typed RTC memory region.
template <typename T, uint32_t NameSalt>
RTCData<T> rtcmem_alloc(void) {
  constexpr uint32_t kTypeSalt = detail::type_salt<T>();
  return RTCData<T>(rtcmem_alloc_raw(sizeof(T), NameSalt, kTypeSalt));
}

#define ZW_RTCMEM_ALLOC(Type, NameLit)                                              \
  ([] {                                                                             \
    static_assert(sizeof("" NameLit) > 1, "RTC allocation name must not be empty"); \
    constexpr uint32_t kNameSalt =                                                  \
        ::zw::esp8266::app::storage::detail::fnv1a_32("" NameLit);                  \
    return ::zw::esp8266::app::storage::rtcmem_alloc<Type, kNameSalt>();            \
  }())

#define ZW_RTCMEM_ALLOC_RAW(Size, NameLit)                                          \
  ([] {                                                                             \
    static_assert(sizeof("" NameLit) > 1, "RTC allocation name must not be empty"); \
    constexpr uint32_t kNameSalt =                                                  \
        ::zw::esp8266::app::storage::detail::fnv1a_32("" NameLit);                  \
    return ::zw::esp8266::app::storage::rtcmem_alloc_raw((Size), kNameSalt, 0);     \
  }())

// Get an exclusive access to the data partition.
// Useful for backup and restore.
class PartitionXA {
 public:
  PartitionXA() = default;
  virtual ~PartitionXA() = default;

  PartitionXA(const PartitionXA&) = delete;
  PartitionXA& operator=(const PartitionXA&) = delete;
  PartitionXA(PartitionXA&&) = default;
  PartitionXA& operator=(PartitionXA&&) = default;

  // Number of flash sectors
  virtual size_t sectors(void) const = 0;
  // Read the content of a specific flash sector
  virtual esp_err_t read_sector(size_t sector, void* buf) const = 0;
  // Write the buffer to a specific flash sector
  virtual esp_err_t write_sector(size_t sector, const void* buf) const = 0;
};

// Acquire exclusive partition access for read or write.
// - If acquiring for read, there can be open file descriptors, this is because
//   the underlying file system (littleFS) is crash resilient, so a dump of the
//   partition will still be consistent.
// - If acquiring for write, any open file descriptor will result in failure.
utils::DataOrError<std::unique_ptr<PartitionXA>> partition_access(const char* label,
                                                                  const char* mount_point,
                                                                  bool for_write);

}  // namespace zw::esp8266::app::storage

#endif  // APPSTORAGE_INTERFACE

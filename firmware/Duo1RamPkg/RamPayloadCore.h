#ifndef DUO1_RAM_PAYLOAD_CORE_H
#define DUO1_RAM_PAYLOAD_CORE_H
#include <stddef.h>
#include <stdint.h>

#define RP_DIAGNOSTIC_LIMIT (64ULL * 1024 * 1024)
#define RP_INSTALLATION_LIMIT (96ULL * 1024 * 1024)
#define RP_RAMROOT_LIMIT (320ULL * 1024 * 1024)
#define RP_RANGE_LIMIT 128
#define RP_STOCK_KERNEL_BASE 0x80000000ULL
#define RP_STOCK_KERNEL_END 0x85700000ULL
#define RP_STOCK_PAYLOAD_LIMIT 0x517D000ULL
#define RP_RELOCATED_FDT 0x100000000ULL
#define RP_RELOCATED_PAYLOAD 0x100200000ULL
#define RP_LZMA_HEADER_SIZE 4096U
#if defined(IOSDUO_RESTORE_SERVICES) && IOSDUO_RESTORE_SERVICES
#if !defined(IOSDUO_RESTORE_LOADER) || !IOSDUO_RESTORE_LOADER || !defined(IOSDUO_RAMROOT) || !IOSDUO_RAMROOT
#error Restore services requires the Restore loader RAM-root profile
#endif
#define RP_V3_APPLE_ADT_LIMIT (64ULL * 1024 * 1024)
#else
#define RP_V3_APPLE_ADT_LIMIT (8ULL * 1024 * 1024)
#endif

typedef struct {
  uint64_t raw_size, compressed_size;
  uint32_t raw_crc, compressed_crc;
} RP_LZMA;

typedef struct { uint64_t base, size; } RP_RANGE;
typedef struct { RP_RANGE fdt, payload; } RP_HANDOFF;
typedef struct { RP_HANDOFF source, destination; } RP_RELOCATION;
typedef struct { uint64_t offset, size; uint32_t crc; } RP_FILE;
typedef struct { RP_RANGE range; int reserved; } RP_SEGMENT;
enum {
  RP_NOT_RUN, RP_FDT_POINTER, RP_FDT_MAGIC, RP_FDT_BOUNDS, RP_BOARD_OR_TREE,
  RP_INITRD_PROPERTIES, RP_INITRD_BOUNDS, RP_INITRD_OWNERSHIP,
  RP_FDT_INITRD_OVERLAP, RP_MAP_CAPACITY, RP_READY, RP_MAP_INVALID,
  RP_RELOCATION_BOUNDS, RP_RELOCATION_MEMORY, RP_RELOCATION_CRC,
  RP_RELOCATION_PENDING, RP_RELOCATION_MMU
};
typedef struct {
  uint64_t fdt_base, fdt_size, initrd_base, initrd_size;
  uint32_t locate_status, reserved;
  uint64_t dxe_status;
} RP_REPORT;

int rp_contains(RP_RANGE outer, RP_RANGE inner);
int rp_covers(RP_RANGE range, const RP_RANGE *allowed, size_t count);
int rp_locate(uint64_t fdt, const RP_RANGE *allowed, size_t count, RP_HANDOFF *out);
int rp_locate_report(uint64_t fdt, const RP_RANGE *allowed, size_t count, RP_HANDOFF *out, RP_REPORT *report);
int rp_locate_ramroot_report(uint64_t fdt, const RP_RANGE *allowed, size_t count, RP_HANDOFF *out, RP_REPORT *report);
int rp_plan_stock_relocation(uint64_t fdt, const RP_RANGE *allowed, size_t count,
                             RP_RELOCATION *plan, RP_REPORT *report);
int rp_patch_relocated_fdt(void *blob, size_t size, const RP_HANDOFF *destination);
int rp_lzma_info(const void *source, size_t size, RP_LZMA *out);
int rp_archive(const void *data, size_t size, RP_FILE out[2]);
int rp_archive_ramroot(const void *data, size_t size, RP_FILE out[3]);
int rp_archive_ramroot_trust(const void *data, size_t size, RP_FILE out[4]);
int rp_packed_seed(const void *data, size_t size, uint64_t *logical);
int rp_archive_installation_seed(const void *data, size_t size, RP_FILE out[4]);
size_t rp_split(RP_RANGE region, const RP_HANDOFF *handoff, RP_SEGMENT out[5]);
#endif

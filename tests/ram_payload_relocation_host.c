#define _GNU_SOURCE
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#undef NULL
#include "RamPayloadSec.c"
#include "fdt.h"

static ARM_MEMORY_REGION_DESCRIPTOR_EX original[MAX_ARM_MEMORY_REGION_DESCRIPTOR_COUNT];
static RP_HANDOFF published;
static RP_REPORT published_report;
static DUO1_RAM_TIMING published_timing;
static unsigned copies, invalidations, publications, corrupt_copy, crc_calls;
static UINT32 sctlr;
static UINT64 test_ticks;

ARM_MEMORY_REGION_DESCRIPTOR_EX *Duo1OriginalMemoryMap(VOID) { return original; }
INTN EFIAPI AsciiStrCmp(CONST CHAR8 *A, CONST CHAR8 *B) { return strcmp(A, B); }
INTN EFIAPI CompareMem(CONST VOID *A, CONST VOID *B, UINTN Size) { return memcmp(A, B, Size); }
UINT32 EFIAPI ArmReadSctlr(VOID) { return sctlr; }
UINT64 EFIAPI GetPerformanceCounter(VOID) { test_ticks += 1000000; return test_ticks; }
UINT64 EFIAPI GetTimeInNanoSecond(UINT64 Ticks) { return Ticks; }
VOID *EFIAPI ZeroMem(VOID *Data, UINTN Size) { return memset(Data, 0, Size); }
VOID *EFIAPI CopyMem(VOID *Destination, CONST VOID *Source, UINTN Size) {
  copies++;
  memcpy(Destination, Source, Size);
  if (copies == corrupt_copy) ((UINT8 *)Destination)[Size - 1] ^= 1;
  return Destination;
}
VOID *EFIAPI WriteBackDataCacheRange(VOID *Data, UINTN Size) { assert(Data && Size); return Data; }
VOID *EFIAPI InvalidateDataCacheRange(VOID *Data, UINTN Size) {
  assert(Data && Size); invalidations++; return Data;
}
UINT32 EFIAPI CalculateCrc32(VOID *Data, UINTN Size) {
  crc_calls++;
  static UINT32 table[256];
  static int ready;
  if (!ready) {
    for (unsigned index = 0; index < 256; index++) {
      UINT32 value = index;
      for (unsigned bit = 0; bit < 8; bit++) value = (value >> 1) ^ (0xedb88320U & (0U - (value & 1)));
      table[index] = value;
    }
    ready = 1;
  }
  UINT32 value = 0xffffffff;
  UINT8 *bytes = Data;
  for (UINTN index = 0; index < Size; index++) value = (value >> 8) ^ table[(UINT8)value ^ bytes[index]];
  return ~value;
}
VOID *EFIAPI BuildGuidDataHob(CONST EFI_GUID *Guid, VOID *Data, UINTN Size) {
  EFI_GUID payload = DUO1_RAM_PAYLOAD_GUID, report = DUO1_RAM_REPORT_GUID;
  EFI_GUID timing = DUO1_RAM_TIMING_GUID;
  if (!memcmp(Guid, &payload, sizeof(payload))) {
    assert(Size == sizeof(published));
    memcpy(&published, Data, Size); publications++;
  } else if (!memcmp(Guid, &report, sizeof(report))) {
    assert(!memcmp(Guid, &report, sizeof(report)) && Size == sizeof(published_report));
    memcpy(&published_report, Data, Size);
  } else {
    assert(!memcmp(Guid, &timing, sizeof(timing)) && Size == sizeof(published_timing));
    memcpy(&published_timing, Data, Size);
  }
  return Data;
}
static unsigned char *read_file(const char *path, size_t *size) {
  FILE *input = fopen(path, "rb"); assert(input);
  assert(!fseek(input, 0, SEEK_END)); long length = ftell(input); assert(length > 0);
  rewind(input); *size = (size_t)length;
  unsigned char *data = malloc(*size); assert(data);
  assert(fread(data, 1, *size, input) == *size && !fclose(input));
  return data;
}
static ARM_MEMORY_REGION_DESCRIPTOR_EX region(const char *name, UINT64 address, UINT64 size, EFI_MEMORY_TYPE type) {
  ARM_MEMORY_REGION_DESCRIPTOR_EX result = {0};
  strcpy(result.Name, name); result.Address = address; result.Length = size;
  result.HobOption = AddMem; result.ResourceType = SYS_MEM; result.ResourceAttribute = SYS_MEM_CAP;
  result.MemoryType = type; result.ArmAttributes = WRITE_BACK_XN;
  return result;
}
static void reset_test(UINT64 fdt) {
  mPrepared = mMapValid = mValid = mRelocationPending = FALSE;
  memset(&mReport, 0, sizeof(mReport)); memset(&mHandoff, 0, sizeof(mHandoff));
  memset(&mRelocation, 0, sizeof(mRelocation));
  memset(&mTiming, 0, sizeof(mTiming));
  memset(&published, 0, sizeof(published)); memset(&published_report, 0, sizeof(published_report));
  memset(&published_timing, 0, sizeof(published_timing));
  copies = invalidations = publications = corrupt_copy = crc_calls = 0;
  sctlr = 0;
  test_ticks = 0;
  gDuo1BootFdt = fdt;
  memset(original, 0, sizeof(original));
  original[0] = region("HLOS 1", 0x83722000, 0x1fde000, BsData);
  original[1] = region("Kernel", 0xa0000000, 0x5700000, BsData);
  original[2] = region("Display Reserved", 0x80600000, 0x2400000, Reserv);
  original[3] = region("RAM Partition", 0xc0000000, 0x80000000, Conv);
  memset((VOID *)(UINTN)RP_RELOCATED_FDT, 0xa5, 4096);
  memset((VOID *)(UINTN)RP_RELOCATED_PAYLOAD, 0xa5, 4096);
}

static void assert_no_bulk_operations(void) {
  assert(copies == 0 && invalidations == 0 && crc_calls == 0);
  for (unsigned index = 0; index < 4096; index++) {
    assert(((UINT8 *)(UINTN)RP_RELOCATED_FDT)[index] == 0xa5);
    assert(((UINT8 *)(UINTN)RP_RELOCATED_PAYLOAD)[index] == 0xa5);
  }
}

static void assert_unprepared_lookup(UINT64 fdt) {
  assert(GetPlatformMemoryMap() == original);
  assert(!mPrepared && !mMapValid && !mValid && !mRelocationPending && gDuo1BootFdt == fdt);
  assert_no_bulk_operations();
}

static ARM_MEMORY_REGION_DESCRIPTOR_EX *prepare_relocation(UINT64 fdt, UINTN size) {
  ARM_MEMORY_REGION_DESCRIPTOR_EX before[MAX_ARM_MEMORY_REGION_DESCRIPTOR_COUNT];
  memcpy(before, original, sizeof(before));
  assert_unprepared_lookup(fdt);
  Duo1RamPayloadPrepare();
  ARM_MEMORY_REGION_DESCRIPTOR_EX *map = GetPlatformMemoryMap();
  assert(map != original && mPrepared && mMapValid && !mValid && mRelocationPending);
  assert(mReport.reserved && mReport.locate_status == RP_RELOCATION_PENDING && gDuo1BootFdt == fdt);
  assert(mRelocation.destination.fdt.base == RP_RELOCATED_FDT);
  assert(mRelocation.destination.payload.base == RP_RELOCATED_PAYLOAD);
  assert(mRelocation.destination.payload.size == size);
  assert(!memcmp(before, original, sizeof(before)));
  assert_no_bulk_operations();
  Duo1RamPayloadPrepare();
  assert(GetPlatformMemoryMap() == map && mRelocationPending && gDuo1BootFdt == fdt);
  assert_no_bulk_operations();
  return map;
}

static void assert_early_rejected(UINT64 fdt) {
  ARM_MEMORY_REGION_DESCRIPTOR_EX before[MAX_ARM_MEMORY_REGION_DESCRIPTOR_COUNT];
  memcpy(before, original, sizeof(before));
  assert_unprepared_lookup(fdt);
  Duo1RamPayloadPrepare();
  assert(GetPlatformMemoryMap() == original && !mMapValid && !mValid && !mRelocationPending);
  assert(!mReport.reserved && gDuo1BootFdt == fdt);
  assert(!memcmp(before, original, sizeof(before)));
  assert_no_bulk_operations();
  sctlr = 5;
  Duo1RamPayloadPublish();
  assert(publications == 0 && !published_report.reserved);
  assert_no_bulk_operations();
}

static void assert_late_rejected(UINT64 fdt, ARM_MEMORY_REGION_DESCRIPTOR_EX *map,
                                 UINT32 status, int before_copy) {
  ARM_MEMORY_REGION_DESCRIPTOR_EX reserved[MAX_ARM_MEMORY_REGION_DESCRIPTOR_COUNT];
  memcpy(reserved, map, sizeof(reserved));
  Duo1RamPayloadPublish();
  assert(mMapValid && !mValid && !mRelocationPending && mReport.reserved);
  assert(GetPlatformMemoryMap() == map && !memcmp(reserved, map, sizeof(reserved)));
  assert(publications == 0 && published_report.reserved && gDuo1BootFdt == fdt);
  assert(published_report.locate_status != RP_READY && published_report.locate_status != RP_RELOCATION_PENDING);
  if (status) assert(published_report.locate_status == status);
  if (before_copy) {
    assert(copies == 0);
    for (unsigned index = 0; index < 4096; index++) assert(((UINT8 *)(UINTN)RP_RELOCATED_FDT)[index] == 0xa5);
  }
  unsigned previous_copies = copies, previous_crc_calls = crc_calls, previous_invalidations = invalidations;
  sctlr = 5;
  Duo1RamPayloadPublish();
  assert(copies == previous_copies && crc_calls == previous_crc_calls && invalidations == previous_invalidations);
  assert(publications == 0 && gDuo1BootFdt == fdt && GetPlatformMemoryMap() == map);
}
int main(int argc, char **argv) {
  assert(argc >= 4);
  UINTN stock_bytes = RP_STOCK_KERNEL_END - RP_STOCK_KERNEL_BASE;
  VOID *stock = mmap((VOID *)(UINTN)RP_STOCK_KERNEL_BASE, stock_bytes, PROT_READ | PROT_WRITE,
                     MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0);
  VOID *target = mmap((VOID *)(UINTN)RP_RELOCATED_FDT, 0x6000000, PROT_READ | PROT_WRITE,
                      MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0);
  assert(stock == (VOID *)(UINTN)RP_STOCK_KERNEL_BASE && target == (VOID *)(UINTN)RP_RELOCATED_FDT);
  size_t size, tree_size;
  unsigned char *payload = read_file(argv[1], &size);
  unsigned char *tree = read_file(argv[2], &tree_size);
  UINT64 payload_address = RP_STOCK_KERNEL_END - size - 4096;
  UINT64 fdt = payload_address - 0x201000;
  assert(size > 0x1fde000 && size <= RP_STOCK_PAYLOAD_LIMIT && tree_size < 0x200000);
  memcpy((VOID *)(UINTN)payload_address, payload, size);
  memcpy((VOID *)(UINTN)fdt, tree, tree_size);
#if !defined(IOSDUO_RESTORE_LOADER) || !IOSDUO_RESTORE_LOADER
  if (!memcmp(payload, "DUOLZMA1", 8)) {
    reset_test(fdt);
    ARM_MEMORY_REGION_DESCRIPTOR_EX *map = prepare_relocation(fdt, size);
    sctlr = 5;
    assert_late_rejected(fdt, map, RP_RELOCATION_CRC, 1);
    assert_no_bulk_operations();
    free(payload); free(tree);
    assert(!munmap(stock, stock_bytes) && !munmap(target, 0x6000000));
    return 0;
  }
#endif
  for (int argument = 3; argument < argc; argument++) {
    size_t malformed_size; unsigned char *malformed = read_file(argv[argument], &malformed_size);
    assert(malformed_size < 0x200000);
    memcpy((VOID *)(UINTN)fdt, malformed, malformed_size);
    reset_test(fdt);
    if (strstr(argv[argument], "/valid-")) {
      ARM_MEMORY_REGION_DESCRIPTOR_EX *result = prepare_relocation(fdt, size);
      sctlr = 5;
      Duo1RamPayloadPublish();
      if (!mValid) fprintf(stderr, "%s rejected at %u\n", argv[argument], mReport.locate_status);
      assert(GetPlatformMemoryMap() == result && mValid && gDuo1BootFdt == RP_RELOCATED_FDT);
      assert(!mRelocationPending && copies == 2 && publications == 1);
      assert(mHandoff.payload.base == RP_RELOCATED_PAYLOAD && mHandoff.payload.size == size);
      assert(!memcmp((VOID *)(UINTN)fdt, malformed, malformed_size));
    } else assert_early_rejected(fdt);
    free(malformed);
  }
  memcpy((VOID *)(UINTN)fdt, tree, tree_size);

#if defined(IOSDUO_RESTORE_LOADER) && IOSDUO_RESTORE_LOADER
  if (!memcmp(payload, "DUOLZMA1", 8)) {
    RP_LZMA info;
    assert(rp_lzma_info(payload, size, &info));
    assert(info.raw_size > size && info.compressed_size > 0x1fde000);
    const UINTN damaged[] = {0, 8, 23, 28, 32, 4096, 4097, 4101, size - 1};
    for (unsigned index = 0; index < sizeof(damaged) / sizeof(damaged[0]); index++) {
      reset_test(fdt);
      ARM_MEMORY_REGION_DESCRIPTOR_EX *map = prepare_relocation(fdt, size);
      ((UINT8 *)(UINTN)payload_address)[damaged[index]] ^= 1;
      sctlr = 5;
      assert_late_rejected(fdt, map, RP_RELOCATION_CRC, 1);
      assert(!memcmp((VOID *)(UINTN)fdt, tree, tree_size));
      ((UINT8 *)(UINTN)payload_address)[damaged[index]] ^= 1;
    }
  }
#endif

  // All M/C combinations missing either bit fail before reading or copying the archive.
  const UINT32 unavailable_mmu[] = {0, 1, 4};
  for (unsigned index = 0; index < sizeof(unavailable_mmu) / sizeof(unavailable_mmu[0]); index++) {
    reset_test(fdt);
    ARM_MEMORY_REGION_DESCRIPTOR_EX *map = prepare_relocation(fdt, size);
    sctlr = unavailable_mmu[index];
    assert_late_rejected(fdt, map, RP_RELOCATION_MMU, 1);
    assert_no_bulk_operations();
    assert(published_timing.Sctlr == unavailable_mmu[index]);
  }

  reset_test(fdt);
  ((UINT8 *)(UINTN)payload_address)[4096 + 16] ^= 1;
  ARM_MEMORY_REGION_DESCRIPTOR_EX *map = prepare_relocation(fdt, size);
  sctlr = 5;
  assert_late_rejected(fdt, map, RP_RELOCATION_CRC, 1);
  assert(crc_calls > 0);
  ((UINT8 *)(UINTN)payload_address)[4096 + 16] ^= 1;

  // Revalidate the original FDT and the fixed destination after MMU setup.
  reset_test(fdt);
  map = prepare_relocation(fdt, size);
  struct property reservation = fdt_property((VOID *)(UINTN)fdt, tree_size, "/reserved-memory/region0", "reg");
  assert(reservation.data && reservation.size == 16);
  UINT8 saved_reservation[16];
  memcpy(saved_reservation, reservation.data, sizeof(saved_reservation));
  for (unsigned byte = 0; byte < 8; byte++)
    ((UINT8 *)reservation.data)[byte] = RP_RELOCATED_FDT >> (56 - 8 * byte);
  sctlr = 5;
  assert_late_rejected(fdt, map, RP_RELOCATION_MEMORY, 1);
  assert_no_bulk_operations();
  memcpy((VOID *)reservation.data, saved_reservation, sizeof(saved_reservation));

  reset_test(fdt);
  map = prepare_relocation(fdt, size);
  mRelocation.destination.payload.base += 4096;
  sctlr = 5;
  assert_late_rejected(fdt, map, 0, 1);
  assert_no_bulk_operations();

  for (unsigned fault = 1; fault <= 2; fault++) {
    reset_test(fdt);
    map = prepare_relocation(fdt, size);
    corrupt_copy = fault;
    sctlr = 5;
    assert_late_rejected(fdt, map, RP_RELOCATION_CRC, 0);
  }

  reset_test(fdt);
  for (unsigned index = 4; index < MAX_ARM_MEMORY_REGION_DESCRIPTOR_COUNT - 1; index++)
    original[index] = region("HYP", 0xd0000000 + index * 4096, 4096, Reserv);
  assert_early_rejected(fdt); // Overlapping native reservations reject the target before writes.

  reset_test(fdt);
  for (unsigned index = 4; index < MAX_ARM_MEMORY_REGION_DESCRIPTOR_COUNT - 1; index++)
    original[index] = region("HYP", 0x200000000ULL + index * 4096, 4096, Reserv);
  assert_early_rejected(fdt);
  assert(mReport.locate_status == RP_MAP_CAPACITY);

  reset_test(fdt);
  map = prepare_relocation(fdt, size);
  UINT64 reserved_bytes = 0;
  for (unsigned index = 0; map[index].Length; index++) {
    if (map[index].MemoryType == EfiLoaderData) reserved_bytes += map[index].Length;
    RP_RANGE r = {map[index].Address, map[index].Length};
    if (r.base < RP_RELOCATED_PAYLOAD + size && RP_RELOCATED_PAYLOAD < r.base + r.size)
      assert(map[index].MemoryType == EfiLoaderData);
  }
  assert(reserved_bytes == size + ((tree_size + 4095) & ~(UINT64)4095));
  sctlr = 5;
  Duo1RamPayloadPublish();
  assert(mMapValid && mValid && !mRelocationPending && mReport.reserved);
  assert(copies == 2 && invalidations == 2 && publications == 1);
  assert(gDuo1BootFdt == RP_RELOCATED_FDT && mHandoff.fdt.base == RP_RELOCATED_FDT);
  assert(mHandoff.payload.base == RP_RELOCATED_PAYLOAD && mHandoff.payload.size == size);
  assert(!memcmp((VOID *)(UINTN)fdt, tree, tree_size));
  assert(!memcmp((VOID *)(UINTN)payload_address, payload, size));
  assert(!memcmp((VOID *)(UINTN)RP_RELOCATED_PAYLOAD, payload, size));
  assert(published.fdt.base == RP_RELOCATED_FDT);
  assert(published.payload.base == RP_RELOCATED_PAYLOAD && published.payload.size == size);
  assert(published_report.locate_status == RP_READY && published_timing.Sctlr == 5);
  unsigned completed_crc_calls = crc_calls;
  Duo1RamPayloadPublish();
  assert(crc_calls == completed_crc_calls && copies == 2 && invalidations == 2);
  assert(GetPlatformMemoryMap() == map && copies == 2);
  free(payload); free(tree); assert(!munmap(stock, stock_bytes)); assert(!munmap(target, 0x6000000));
  return 0;
}

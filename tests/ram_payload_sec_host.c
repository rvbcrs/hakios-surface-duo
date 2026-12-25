#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#undef NULL
#include "RamPayloadSec.c"
#include "fdt.h"

static ARM_MEMORY_REGION_DESCRIPTOR_EX original[MAX_ARM_MEMORY_REGION_DESCRIPTOR_COUNT];
static RP_REPORT published;
static RP_HANDOFF published_handoff;
static unsigned report_count, handoff_count, clean_count;
static UINT64 test_ticks;

ARM_MEMORY_REGION_DESCRIPTOR_EX *Duo1OriginalMemoryMap(VOID) { return original; }
INTN EFIAPI AsciiStrCmp(CONST CHAR8 *A, CONST CHAR8 *B) { return strcmp(A, B); }
INTN EFIAPI CompareMem(CONST VOID *A, CONST VOID *B, UINTN Size) { return memcmp(A, B, Size); }
UINT32 EFIAPI ArmReadSctlr(VOID) { return 5; }
UINT64 EFIAPI GetPerformanceCounter(VOID) { test_ticks += 1000000; return test_ticks; }
UINT64 EFIAPI GetTimeInNanoSecond(UINT64 Ticks) { return Ticks; }
VOID *EFIAPI ZeroMem(VOID *Data, UINTN Size) { return memset(Data, 0, Size); }
VOID *EFIAPI CopyMem(VOID *Destination, CONST VOID *Source, UINTN Size) { return memcpy(Destination, Source, Size); }
VOID *EFIAPI InvalidateDataCacheRange(VOID *Data, UINTN Size) { assert(Data && Size); return Data; }
UINT32 EFIAPI CalculateCrc32(VOID *Data, UINTN Size) {
  UINT8 *bytes = Data;
  UINT32 crc = 0xffffffff;
  for (UINTN index = 0; index < Size; index++) {
    crc ^= bytes[index];
    for (unsigned bit = 0; bit < 8; bit++) crc = (crc >> 1) ^ (0xedb88320U & (0U - (crc & 1)));
  }
  return ~crc;
}
VOID *EFIAPI WriteBackDataCacheRange(VOID *Data, UINTN Size) {
  assert(Data && Size); clean_count++; return Data;
}
VOID *EFIAPI BuildGuidDataHob(CONST EFI_GUID *Guid, VOID *Data, UINTN Size) {
  EFI_GUID ReportGuid = DUO1_RAM_REPORT_GUID, HandoffGuid = DUO1_RAM_PAYLOAD_GUID;
  EFI_GUID TimingGuid = DUO1_RAM_TIMING_GUID;
  if (!memcmp(Guid, &TimingGuid, sizeof(*Guid))) {
    assert(Size == sizeof(DUO1_RAM_TIMING)); return Data;
  }
  if (!memcmp(Guid, &ReportGuid, sizeof(*Guid))) {
    assert(Size == sizeof(published)); memcpy(&published, Data, Size); report_count++; return &published;
  }
  assert(!memcmp(Guid, &HandoffGuid, sizeof(*Guid)) && Size == sizeof(published_handoff));
  memcpy(&published_handoff, Data, Size); handoff_count++; return &published_handoff;
}
static void reset_test(void) {
  mPrepared = mMapValid = mValid = FALSE; memset(&mReport, 0, sizeof(mReport));
#if defined(IOSDUO_RAMROOT) && IOSDUO_RAMROOT
  mRelocationPending = FALSE;
  memset(&mRelocation, 0, sizeof(mRelocation));
  memset(&mTiming, 0, sizeof(mTiming));
#endif
  memset(&mHandoff, 0, sizeof(mHandoff));
  memset(original, 0, sizeof(original));
  report_count = handoff_count = clean_count = 0;
  test_ticks = 0;
}

static ARM_MEMORY_REGION_DESCRIPTOR_EX *prepared_map(void) {
  if (!mPrepared) {
    UINT64 fdt = gDuo1BootFdt;
    assert(GetPlatformMemoryMap() == original);
    assert(!mPrepared && !mMapValid && !mValid && gDuo1BootFdt == fdt);
  }
  Duo1RamPayloadPrepare();
  return GetPlatformMemoryMap();
}

static ARM_MEMORY_REGION_DESCRIPTOR_EX descriptor(const char *name, UINT64 address,
                                                   UINT64 length, EFI_MEMORY_TYPE type) {
  ARM_MEMORY_REGION_DESCRIPTOR_EX result = {0};
  assert(strlen(name) < sizeof(result.Name));
  strcpy(result.Name, name);
  result.Address = address;
  result.Length = length;
  result.HobOption = AddMem;
  result.ResourceType = SYS_MEM;
  result.ResourceAttribute = SYS_MEM_CAP;
  result.MemoryType = type;
  result.ArmAttributes = WRITE_BACK_XN;
  return result;
}

static void base_map(unsigned char *fdt) {
  reset_test();
  gDuo1BootFdt = (UINTN)fdt;
  original[0] = descriptor("Kernel", 0xA0000000, 0x5700000, BsData);
  original[1] = descriptor("RAM Partition", (UINTN)fdt & ~(UINTN)4095, 4096, Conv);
  original[2] = descriptor("DXE Heap", 0x9ab00000, 0x3500000, Conv);
}

static void set_initrd(unsigned char *tree, size_t length, UINT64 start, UINT64 end) {
  const char *names[] = {"linux,initrd-start", "linux,initrd-end"};
  UINT64 values[] = {start, end};
  for (unsigned property = 0; property < 2; property++) {
    struct property found = fdt_property(tree, length, "/chosen", names[property]);
    assert(found.data && found.size == 8);
    unsigned char *data = (unsigned char *)found.data;
    for (unsigned byte = 0; byte < 8; byte++) data[byte] = values[property] >> (56 - 8 * byte);
  }
}

static void assert_rejected(UINT32 status) {
  ARM_MEMORY_REGION_DESCRIPTOR_EX before[MAX_ARM_MEMORY_REGION_DESCRIPTOR_COUNT];
  memcpy(before, original, sizeof(before));
  assert(prepared_map() == original);
  assert(!memcmp(before, original, sizeof(before)));
  assert(!mMapValid && !mValid);
  Duo1RamPayloadPublish();
  assert(report_count == 1 && handoff_count == 0 && !published.reserved);
  assert(published.locate_status == status && published.dxe_status == EFI_NOT_READY);
  assert(prepared_map() == original);
  assert(!memcmp(before, original, sizeof(before)));
}

static int range_overlap(RP_RANGE a, RP_RANGE b) {
  return a.base < b.base + b.size && b.base < a.base + a.size;
}

static void assert_reserved_map(ARM_MEMORY_REGION_DESCRIPTOR_EX *map) {
  assert(map != original && mMapValid && mValid && mReport.reserved);
  RP_RANGE fdt_pages = {mHandoff.fdt.base & ~(UINT64)4095,
    ((mHandoff.fdt.base & 4095) + mHandoff.fdt.size + 4095) & ~(UINT64)4095};
  UINTN output = 0;
  for (UINTN input = 0; original[input].Length; input++) {
    UINT64 cursor = original[input].Address;
    UINT64 end = cursor + original[input].Length;
    while (cursor < end) {
      assert(output < MAX_ARM_MEMORY_REGION_DESCRIPTOR_COUNT);
      ARM_MEMORY_REGION_DESCRIPTOR_EX expected = original[input];
      ARM_MEMORY_REGION_DESCRIPTOR_EX *part = &map[output++];
      assert(part->Address == cursor && part->Length && part->Length <= end - cursor);
      RP_RANGE range = {part->Address, part->Length};
      expected.Address = part->Address;
      expected.Length = part->Length;
      if (range_overlap(range, fdt_pages) || range_overlap(range, mHandoff.payload)) {
        assert(rp_contains(fdt_pages, range) || rp_contains(mHandoff.payload, range));
        expected.MemoryType = EfiLoaderData;
      }
      assert(!memcmp(&expected, part, sizeof(expected)));
      cursor += part->Length;
    }
  }
  assert(map[output].Length == 0);
  Duo1RamPayloadPublish();
  assert(report_count == 1 && handoff_count == 1 && published.reserved);
  assert(published.locate_status == RP_READY);
}

static void adjacent_ranges_tests(unsigned char *backing, const unsigned char *tree, size_t length) {
  unsigned char *fdt = backing;
  memcpy(fdt, tree, length);
  base_map(fdt);
  original[3] = original[2];
  original[2] = original[1];
  original[1] = descriptor("RAM Partition", 0xA5700000, 0x17500000, Conv);
  original[4] = descriptor("Display Reserved", 0x80600000, 0x2400000, Reserv);
  original[4].ResourceType = MEM_RES;
  original[4].ArmAttributes = WRITE_THROUGH_XN;
  original[5] = descriptor("QTEE", 0x86200000, 0x1800000, Reserv);
  original[5].HobOption = NoHob;
  original[5].ArmAttributes = NS_DEVICE;
  original[6] = descriptor("UEFI FD", 0x9fc00000, 0x300000, BsData);
  set_initrd(fdt, length, 0xA0000000, 0xB05BF000);
#if defined(IOSDUO_RAMROOT) && IOSDUO_RAMROOT
  ARM_MEMORY_REGION_DESCRIPTOR_EX snapshot[MAX_ARM_MEMORY_REGION_DESCRIPTOR_COUNT];
  memcpy(snapshot, original, sizeof(snapshot));
  ARM_MEMORY_REGION_DESCRIPTOR_EX *map = prepared_map();
  assert_reserved_map(map);
  assert(!memcmp(snapshot, original, sizeof(snapshot)));
  assert(published.initrd_base == 0xA0000000 && published.initrd_size == 0x105bf000);
  assert(map[0].Address == 0xA0000000 && map[0].Length == 0x5700000 && map[0].MemoryType == EfiLoaderData);
  assert(map[1].Address == 0xA5700000 && map[1].Length == 0xB05BF000 - 0xA5700000 && map[1].MemoryType == EfiLoaderData);
  assert(map[2].Address == 0xB05BF000 && map[2].Length == 0xBCC00000 - 0xB05BF000 && map[2].MemoryType == Conv);

  // Descriptor order must not change the accepted union or any original bytes.
  base_map(fdt);
  original[3] = original[2]; original[2] = original[1];
  original[1] = original[0];
  original[0] = descriptor("RAM Partition", 0xA5700000, 0x17500000, Conv);
  assert_reserved_map(prepared_map());

  for (unsigned defect = 0; defect < 3; defect++) {
    base_map(fdt);
    original[3] = original[2]; original[2] = original[1];
    original[1] = descriptor("RAM Partition", 0xA5700000, 0x17500000, Conv);
    if (defect == 0) { original[1].Address += 4096; original[1].Length -= 4096; }
    if (defect == 1) { original[1].Address -= 4096; original[1].Length += 4096; }
    if (defect == 2) original[1] = original[0];
    assert_rejected(defect == 0 ? RP_INITRD_OWNERSHIP : RP_MAP_INVALID);
  }
#else
  // The same large payload must remain outside the diagnostic profile's limit.
  assert_rejected(RP_INITRD_BOUNDS);
#endif

  // A valid FDT header and its pages can cross an adjacent descriptor boundary.
  fdt = backing + 4096 - 16;
  memcpy(fdt, tree, length);
  base_map(fdt);
  original[3] = original[2];
  original[2] = descriptor("RAM Partition", (UINTN)backing + 4096, 4096, Conv);
  assert_reserved_map(prepared_map());

  base_map(fdt);
  original[3] = original[2];
  original[2] = descriptor("RAM Partition", (UINTN)backing + 8192, 4096, Conv);
  assert_rejected(RP_FDT_POINTER);

  base_map(fdt);
  original[3] = original[2];
  original[2] = descriptor("QTEE", (UINTN)backing + 4096, 4096, Reserv);
  assert_rejected(RP_FDT_POINTER);

  fdt = backing + 4096 - 64;
  memcpy(fdt, tree, length);
  base_map(fdt);
  original[3] = original[2];
  original[2] = descriptor("QTEE", (UINTN)backing + 4096, 4096, Reserv);
  assert_rejected(RP_FDT_BOUNDS);
}

static void invalid_maps_tests(unsigned char *fdt, const unsigned char *tree, size_t length) {
  memcpy(fdt, tree, length);
  for (unsigned region = 0; region < 2; region++) {
    for (unsigned defect = 0; defect < 8; defect++) {
      base_map(fdt);
      ARM_MEMORY_REGION_DESCRIPTOR_EX *part = &original[region];
      switch (defect) {
      case 0: part->ResourceAttribute ^= EFI_RESOURCE_ATTRIBUTE_WRITE_BACK_CACHEABLE; break;
      case 1: part->ResourceAttribute |= EFI_RESOURCE_ATTRIBUTE_READ_PROTECTED; break;
      case 2: part->ArmAttributes = NS_DEVICE; break;
      case 3: part->HobOption = NoHob; break;
      case 4: part->ResourceType = MEM_RES; break;
      case 5: part->Name[sizeof(part->Name) - 1] = 'X'; break;
      case 6: part->Address++; part->Length--; break;
      case 7: part->Length--; break;
      }
      UINT32 status = defect >= 6 ? RP_MAP_INVALID : (region ? RP_FDT_POINTER : RP_INITRD_OWNERSHIP);
      assert_rejected(status);
    }
  }

  const char *immutable[] = {"Display Reserved", "QTEE", "TZApps", "UEFI FD", "DXE Heap", "SMEM"};
  for (unsigned region = 0; region < 2; region++) {
    for (unsigned name = 0; name < sizeof(immutable) / sizeof(immutable[0]); name++) {
      base_map(fdt);
      original[3] = descriptor(immutable[name], original[region].Address, 4096, Reserv);
      assert_rejected(RP_MAP_INVALID);
    }
  }

  for (unsigned allowed = 0; allowed < 2; allowed++) {
    base_map(fdt);
    unsigned index = allowed ? 0 : 3;
    original[index] = descriptor(allowed ? "Kernel" : "HYP", MAX_UINT64 - 4095, 8192,
                                 allowed ? BsData : Reserv);
    assert_rejected(RP_MAP_INVALID);
  }

  // A malformed immutable descriptor must not be partially copied into a split map.
  base_map(fdt);
  original[3] = descriptor("HYP", 0xD0000001, 4095, Reserv);
  assert_rejected(RP_MAP_INVALID);

  base_map(fdt);
  for (unsigned index = 3; index < MAX_ARM_MEMORY_REGION_DESCRIPTOR_COUNT - 1; index++)
    original[index] = descriptor("HYP", 0xD0000000 + index * 4096, 4096, Reserv);
  assert_rejected(RP_MAP_CAPACITY);
}
int main(int argc, char **argv) {
  assert(argc == 2);
  reset_test(); gDuo1BootFdt = 8;
  assert(prepared_map() == original);
  Duo1RamPayloadPublish();
  assert(report_count == 1 && handoff_count == 0 && clean_count >= 2);
  assert(published.locate_status == RP_FDT_POINTER && published.fdt_base == 8);
  assert(!published.fdt_size && !published.initrd_base && !published.initrd_size && !published.reserved);
  assert(published.dxe_status == EFI_NOT_READY);

  reset_test(); gDuo1BootFdt = 8;
  for (unsigned i = 0; i < MAX_ARM_MEMORY_REGION_DESCRIPTOR_COUNT; i++) original[i].Length = 4096;
  assert(prepared_map() == original);
  Duo1RamPayloadPublish();
  assert(published.locate_status == RP_MAP_CAPACITY && !published.reserved && handoff_count == 0);

  reset_test();
  unsigned char *allocation = malloc(16384); assert(allocation);
  unsigned char *fdt = (VOID *)(((uintptr_t)allocation + 4095) & ~(uintptr_t)4095);
  FILE *input = fopen(argv[1], "rb"); assert(input);
  size_t length = fread(fdt, 1, 4096, input); assert(length >= 40 && !ferror(input)); assert(!fclose(input));
  unsigned char tree[4096]; memcpy(tree, fdt, length);
  gDuo1BootFdt = (UINTN)fdt;
  original[0] = (ARM_MEMORY_REGION_DESCRIPTOR_EX){.Name="Kernel", .Address=0xA0000000, .Length=0x5700000,
                .HobOption=AddMem, .ResourceType=SYS_MEM, .ResourceAttribute=SYS_MEM_CAP,
                .MemoryType=BsData, .ArmAttributes=WRITE_BACK_XN};
  original[1] = (ARM_MEMORY_REGION_DESCRIPTOR_EX){.Name="RAM Partition", .Address=(UINTN)fdt, .Length=4096,
                .HobOption=AddMem, .ResourceType=SYS_MEM, .ResourceAttribute=SYS_MEM_CAP,
                .MemoryType=Conv, .ArmAttributes=WRITE_BACK_XN};
  original[2] = (ARM_MEMORY_REGION_DESCRIPTOR_EX){.Name="DXE Heap", .Address=0x9ab00000, .Length=0x3500000,
                .HobOption=AddMem, .ResourceType=SYS_MEM, .ResourceAttribute=SYS_MEM_CAP,
                .MemoryType=Conv, .ArmAttributes=WRITE_BACK_XN};
  ARM_MEMORY_REGION_DESCRIPTOR_EX *map = prepared_map();
  assert(map != original && original[0].MemoryType == BsData && original[1].MemoryType == Conv);
  assert(map[0].Address == 0xA0000000 && map[0].Length == 0x2000000 && map[0].MemoryType == BsData);
  assert(map[1].Address == 0xA2000000 && map[1].Length == 0x2000000 && map[1].MemoryType == EfiLoaderData);
  assert(map[2].Address == 0xA4000000 && map[2].Length == 0x1700000 && map[2].MemoryType == BsData);
  assert(map[3].Address == (UINTN)fdt && map[3].MemoryType == EfiLoaderData);
  assert(map[4].Address == 0x9ab00000 && map[4].Length == 0x3500000 && map[4].MemoryType == Conv);
  assert(map[5].Length == 0);
  Duo1RamPayloadPublish();
  assert(report_count == 1 && handoff_count == 1 && clean_count >= 5);
  assert(published.locate_status == RP_READY && published.reserved == 1 && published.fdt_base == (UINTN)fdt);
  assert(published.initrd_base == 0xA2000000 && published.initrd_size == 0x2000000);
  assert(published_handoff.payload.base == published.initrd_base && published_handoff.payload.size == published.initrd_size);
  assert(published.dxe_status == EFI_NOT_READY);

  const ARM_MEMORY_REGION_DESCRIPTOR_EX kernel = original[0], backing = original[1];
  // BootLib may place either the initrd or its real FDT in HLOS 1.
  for (unsigned region = 0; region < 2; region++) {
    reset_test(); original[0] = kernel; original[1] = backing;
    strcpy(original[region].Name, "HLOS 1"); original[region].MemoryType = BsData;
    map = prepared_map();
    assert(map != original && original[region].MemoryType == BsData);
    assert(map[1].Address == 0xA2000000 && map[1].Length == 0x2000000 && map[1].MemoryType == EfiLoaderData);
    assert(map[3].Address == (UINTN)fdt && map[3].Length == 4096 && map[3].MemoryType == EfiLoaderData);
    assert(map[4].Length == 0);
    Duo1RamPayloadPublish();
    assert(report_count == 1 && handoff_count == 1);
    assert(published.locate_status == RP_READY && published.reserved == 1);
    assert(published.fdt_base == (UINTN)fdt && published.initrd_base == 0xA2000000);
  }

  const char *forbidden[] = {"DXE Heap", "UEFI FD", "TGCM", "HYP", "HLOS 2"};
  for (unsigned name = 0; name < sizeof(forbidden) / sizeof(forbidden[0]); name++) {
    for (unsigned region = 0; region < 2; region++) {
      for (unsigned conventional = 0; conventional < 2; conventional++) {
        reset_test(); original[0] = kernel; original[1] = backing;
        strcpy(original[region].Name, forbidden[name]);
        original[region].MemoryType = conventional ? Conv : BsData;
        // Valid FDT backing and SYS_MEM are insufficient for reserved firmware regions.
        assert(prepared_map() == original);
        Duo1RamPayloadPublish();
        assert(report_count == 1 && handoff_count == 0 && !published.reserved);
        assert(published.locate_status == (region ? RP_FDT_POINTER : RP_INITRD_OWNERSHIP));
        assert(published.fdt_base == (UINTN)fdt && published.dxe_status == EFI_NOT_READY);
      }
    }
  }
  adjacent_ranges_tests(fdt, tree, length);
  invalid_maps_tests(fdt, tree, length);
  free(allocation); return 0;
}

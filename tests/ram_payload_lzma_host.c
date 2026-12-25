#include <assert.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#undef NULL
#include "RamPayloadDxe.c"

EFI_GUID gEfiFileInfoGuid = EFI_FILE_INFO_ID;
EFI_GUID gEfiSimpleFileSystemProtocolGuid = EFI_SIMPLE_FILE_SYSTEM_PROTOCOL_GUID;
static struct { EFI_HOB_GUID_TYPE header; RP_HANDOFF data; } handoff;
static struct { EFI_HOB_GUID_TYPE header; RP_REPORT data; } report;
static EFI_MEMORY_DESCRIPTOR map[2];
static UINTN map_count = 1, allocated_pages;
static VOID *allocated;
static EFI_PHYSICAL_ADDRESS allocation_address;
static unsigned pools, allocations, releases, install_calls;
static unsigned crc_calls, fail_crc_call;
static int fail_pages, fail_scratch, fail_install, bad_owner, readonly_owner, fail_map_read, overlap;
static int native_capabilities;
static UINT64 invalid_output_attributes;

VOID *EFIAPI AllocatePool(UINTN size) {
  if (fail_scratch && size == RP_LZMA_SCRATCH_SIZE) return NULL;
  VOID *p = malloc(size); assert(p); pools++; return p;
}
VOID *EFIAPI AllocateZeroPool(UINTN size) { VOID *p = AllocatePool(size); if (p) memset(p, 0, size); return p; }
VOID EFIAPI FreePool(VOID *p) { assert(p && pools); pools--; free(p); }
VOID *EFIAPI CopyMem(VOID *a, CONST VOID *b, UINTN n) { return memcpy(a, b, n); }
INTN EFIAPI CompareMem(CONST VOID *a, CONST VOID *b, UINTN n) { return memcmp(a, b, n); }
VOID *EFIAPI ZeroMem(VOID *a, UINTN n) { return memset(a, 0, n); }
BOOLEAN EFIAPI CompareGuid(CONST GUID *a, CONST GUID *b) { return memcmp(a, b, sizeof(*a)) == 0; }
UINTN EFIAPI StrSize(CONST CHAR16 *s) { UINTN n = 0; while (s[n]) n++; return (n + 1) * 2; }
INTN EFIAPI StrCmp(CONST CHAR16 *a, CONST CHAR16 *b) { while (*a && *a == *b) { a++; b++; } return *a - *b; }
VOID *EFIAPI GetFirstGuidHob(CONST EFI_GUID *guid) {
  EFI_GUID expected = DUO1_RAM_REPORT_GUID;
  if (CompareGuid(guid, &expected)) return &report;
  assert(CompareGuid(guid, &mPayloadGuid)); return &handoff;
}
static EFI_STATUS EFIAPI get_map(UINTN *size, EFI_MEMORY_DESCRIPTOR *data, UINTN *key, UINTN *stride, UINT32 *version) {
  *stride = sizeof(*data); *key = 1; *version = EFI_MEMORY_DESCRIPTOR_VERSION;
  UINTN needed = map_count * sizeof(*data);
  if (*size < needed) { *size = needed; return EFI_BUFFER_TOO_SMALL; }
  if (fail_map_read == (allocated ? 2 : 1)) return EFI_DEVICE_ERROR;
  *size = needed; memcpy(data, map, needed); return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI crc32(VOID *data, UINTN size, UINT32 *out) {
  if (++crc_calls == fail_crc_call) return EFI_DEVICE_ERROR;
  UINT8 *p = data; UINT32 crc = 0xffffffff;
  for (UINTN i = 0; i < size; i++) {
    crc ^= p[i];
    for (unsigned bit = 0; bit < 8; bit++) crc = (crc >> 1) ^ (0xedb88320U & (0U - (crc & 1)));
  }
  *out = ~crc; return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI allocate_pages(EFI_ALLOCATE_TYPE type, EFI_MEMORY_TYPE memory_type, UINTN pages, EFI_PHYSICAL_ADDRESS *address) {
  assert(type == AllocateAnyPages && memory_type == EfiLoaderData && pages && !allocated);
  allocations++;
  if (fail_pages) return EFI_OUT_OF_RESOURCES;
  allocated = aligned_alloc(4096, pages * 4096); assert(allocated);
  allocated_pages = pages;
  allocation_address = *address = overlap ? handoff.data.payload.base : (UINTN)allocated;
  map[1] = (EFI_MEMORY_DESCRIPTOR){.Type = bad_owner ? EfiBootServicesData : EfiLoaderData,
    .PhysicalStart = *address, .NumberOfPages = pages,
    .Attribute = (native_capabilities ? 0x100F : 0) | (readonly_owner ? EFI_MEMORY_RO : 0) | invalid_output_attributes}; map_count = 2;
  return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI free_pages(EFI_PHYSICAL_ADDRESS address, UINTN pages) {
  assert(allocated && address == allocation_address && pages == allocated_pages);
  free(allocated); allocated = NULL; allocated_pages = 0; map_count = 1; releases++;
  return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI install(EFI_HANDLE *handle, ...) {
  install_calls++;
  va_list args; va_start(args, handle);
  assert(CompareGuid(va_arg(args, EFI_GUID *), &gEfiSimpleFileSystemProtocolGuid));
  assert(va_arg(args, VOID *) == &mFs);
  assert(CompareGuid(va_arg(args, EFI_GUID *), &mPayloadGuid)); assert(va_arg(args, VOID *) == &mFs);
#if (defined(IOSDUO_RAMROOT) && IOSDUO_RAMROOT) || (defined(IOSDUO_INSTALLATION_DATA) && IOSDUO_INSTALLATION_DATA)
  assert(CompareGuid(va_arg(args, EFI_GUID *), &mRootGuid)); assert(va_arg(args, VOID *) == &mRoot);
#endif
  assert(va_arg(args, VOID *) == NULL); va_end(args);
  if (fail_install) return EFI_DEVICE_ERROR;
  *handle = &mFs; return EFI_SUCCESS;
}
static EFI_BOOT_SERVICES services = {.GetMemoryMap = get_map, .CalculateCrc32 = crc32,
  .AllocatePages = allocate_pages, .FreePages = free_pages, .InstallMultipleProtocolInterfaces = install};
EFI_BOOT_SERVICES *gBS = &services;

static VOID *read_file(const char *name, UINTN *size) {
  FILE *f = fopen(name, "rb"); assert(f && !fseek(f, 0, SEEK_END));
  long length = ftell(f); assert(length > 0 && !(length & 4095)); rewind(f);
  VOID *data = aligned_alloc(4096, (size_t)length); assert(data);
  assert(fread(data, 1, (size_t)length, f) == (size_t)length && !fclose(f));
  *size = (UINTN)length; return data;
}
static UINT64 read64(const UINT8 *p) { UINT64 x; memcpy(&x, p, sizeof(x)); return x; }
static VOID write64(UINT8 *p, UINT64 x) { memcpy(p, &x, sizeof(x)); }

int main(int argc, char **argv) {
  assert(argc == 4);
  const char *scenario = argv[1];
  UINTN size, raw_size; UINT8 *data = read_file(argv[2], &size), *raw = read_file(argv[3], &raw_size);
  int plain = !strcmp(scenario, "plain") || !strcmp(scenario, "plain-native-capabilities");
  native_capabilities = !strcmp(scenario, "native-capabilities") || !strcmp(scenario, "plain-native-capabilities");
  if (plain) { free(data); data = raw; size = raw_size; }
  EFI_STATUS expected = EFI_SUCCESS;
  if (!strcmp(scenario, "header-padding")) { data[32] = 1; expected = EFI_COMPROMISED_DATA; }
  if (!strcmp(scenario, "tail-padding")) { data[size - 1] = 1; expected = EFI_COMPROMISED_DATA; }
  if (!strcmp(scenario, "properties")) { data[4096] = 0; expected = EFI_COMPROMISED_DATA; }
  if (!strcmp(scenario, "raw-zero")) { write64(data + 8, 0); expected = EFI_COMPROMISED_DATA; }
  if (!strcmp(scenario, "raw-overflow")) { write64(data + 8, MAX_UINT64); expected = EFI_COMPROMISED_DATA; }
  if (!strcmp(scenario, "compressed-crc")) { data[28] ^= 1; expected = EFI_CRC_ERROR; }
  if (!strcmp(scenario, "raw-crc")) { data[24] ^= 1; expected = EFI_CRC_ERROR; }
  if (!strcmp(scenario, "trailing") || !strcmp(scenario, "truncated")) {
    UINT64 compressed = read64(data + 16);
    if (!strcmp(scenario, "trailing")) { data[4096 + compressed] = 42; compressed++; }
    else { compressed--; data[4096 + compressed] = 0; }
    write64(data + 16, compressed); UINT32 crc; crc32(data + 4096, compressed, &crc); memcpy(data + 28, &crc, 4);
    expected = EFI_COMPROMISED_DATA;
  }
  if (!strcmp(scenario, "overexpansion")) { write64(data + 8, 4096); expected = EFI_COMPROMISED_DATA; }
  if (!strcmp(scenario, "allocate-failure")) { fail_pages = 1; expected = EFI_OUT_OF_RESOURCES; }
  if (!strcmp(scenario, "scratch-failure")) { fail_scratch = 1; expected = EFI_OUT_OF_RESOURCES; }
  if (!strcmp(scenario, "destination-owner")) { bad_owner = 1; expected = EFI_ACCESS_DENIED; }
  if (!strcmp(scenario, "destination-readonly")) { readonly_owner = 1; expected = EFI_ACCESS_DENIED; }
  if (!strcmp(scenario, "destination-readprotected")) { invalid_output_attributes = 0x100F | EFI_MEMORY_RP; expected = EFI_ACCESS_DENIED; }
  if (!strcmp(scenario, "destination-runtime")) { invalid_output_attributes = 0x100F | EFI_MEMORY_RUNTIME; expected = EFI_ACCESS_DENIED; }
  if (!strcmp(scenario, "destination-unknown-attribute")) { invalid_output_attributes = 0x100F | 0x4000000000000000ULL; expected = EFI_ACCESS_DENIED; }
  if (!strcmp(scenario, "destination-overlap")) { overlap = 1; expected = EFI_ACCESS_DENIED; }
  if (!strcmp(scenario, "source-map-read-failure")) { fail_map_read = 1; expected = EFI_ACCESS_DENIED; }
  if (!strcmp(scenario, "destination-map-read-failure")) { fail_map_read = 2; expected = EFI_ACCESS_DENIED; }
  if (!strcmp(scenario, "compressed-crc-service-failure")) { fail_crc_call = 1; expected = EFI_DEVICE_ERROR; }
  if (!strcmp(scenario, "decoded-crc-service-failure")) { fail_crc_call = 2; expected = EFI_DEVICE_ERROR; }
  if (!strcmp(scenario, "component-crc-service-failure")) { fail_crc_call = 3; expected = EFI_DEVICE_ERROR; }
  if (!strcmp(scenario, "install-failure")) { fail_install = 1; expected = EFI_DEVICE_ERROR; }
  if (!strcmp(scenario, "archive-crc")) expected = EFI_CRC_ERROR;
  if (!strcmp(scenario, "archive-version") || !strcmp(scenario, "archive-capacity")) expected = EFI_COMPROMISED_DATA;
  handoff.header.Header.HobLength = sizeof(handoff); report.header.Header.HobLength = sizeof(report);
  handoff.data.payload = (RP_RANGE){(UINTN)data, size};
  map[0] = (EFI_MEMORY_DESCRIPTOR){.Type = EfiLoaderData, .PhysicalStart = (UINTN)data,
    .NumberOfPages = size >> 12, .Attribute = native_capabilities ? 0x100F : 0};
  if (!strcmp(scenario, "source-owner")) {
    handoff.data.payload.base = 0x1000; expected = EFI_ACCESS_DENIED;
  }
  assert(RamPayloadEntry(NULL, NULL) == expected);
  assert(report.data.dxe_status == expected && pools == 0);
  if (fail_crc_call) assert(crc_calls == fail_crc_call);
  if (fail_map_read == 1 || fail_crc_call == 1) assert(allocations == 0);
  if (fail_map_read == 1) assert(crc_calls == 0);
  if (readonly_owner || invalid_output_attributes) assert(crc_calls == 1);
  if (EFI_ERROR(expected)) {
    assert(!allocated && releases == (allocations && !fail_pages ? 1U : 0U));
    assert(install_calls == (fail_install ? 1U : 0U));
    if (fail_install || fail_crc_call == 3 || !strcmp(scenario, "archive-crc") ||
        !strcmp(scenario, "archive-version") || !strcmp(scenario, "archive-capacity"))
      {
        assert(!mPayload);
#if (defined(IOSDUO_RAMROOT) && IOSDUO_RAMROOT) || (defined(IOSDUO_INSTALLATION_DATA) && IOSDUO_INSTALLATION_DATA)
        assert(!mRoot.Data && !mRoot.Size);
#endif
      }
  } else {
    assert(install_calls == 1 && (plain ? allocations == 0 : allocations == 1));
    assert(!memcmp(mPayload, raw, raw_size));
#if (defined(IOSDUO_RAMROOT) && IOSDUO_RAMROOT) || (defined(IOSDUO_INSTALLATION_DATA) && IOSDUO_INSTALLATION_DATA)
    assert(mRoot.Data == mPayload + mFiles[2].offset && mRoot.Size == mFiles[2].size);
#else
    assert(mFileCount == 2);
#endif
    EFI_FILE_PROTOCOL *volume, *kernel;
    assert(mFs.OpenVolume(&mFs, &volume) == EFI_SUCCESS);
    assert(volume->Open(volume, &kernel, L"kernel.macho", EFI_FILE_MODE_READ, 0) == EFI_SUCCESS);
    UINT8 buffer[8]; UINTN length = sizeof(buffer);
    assert(kernel->Read(kernel, &length, buffer) == EFI_SUCCESS && length == 8);
    assert(!memcmp(buffer, raw + mFiles[0].offset, 8));
    assert(kernel->Close(kernel) == EFI_SUCCESS && volume->Close(volume) == EFI_SUCCESS && pools == 0);
    if (allocated) free_pages((UINTN)allocated, allocated_pages);
  }
  if (!plain) free(data);
  free(raw); return 0;
}

#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdarg.h>
#undef NULL
#include "RamPayloadDxe.c"

EFI_GUID gEfiFileInfoGuid = EFI_FILE_INFO_ID;
EFI_GUID gEfiSimpleFileSystemProtocolGuid = EFI_SIMPLE_FILE_SYSTEM_PROTOCOL_GUID;
static struct { EFI_HOB_GUID_TYPE header; RP_HANDOFF data; } hob;
static struct { EFI_HOB_GUID_TYPE header; RP_REPORT data; } report_hob;
static int missing_handoff;
static EFI_MEMORY_DESCRIPTOR descriptors[3];
static UINTN descriptor_count = 1;
static unsigned map_fault;
static int installed;
static EFI_BOOT_SERVICES services;
EFI_BOOT_SERVICES *gBS = &services;

VOID *EFIAPI AllocatePool(UINTN Size) { return malloc(Size); }
VOID *EFIAPI AllocateZeroPool(UINTN Size) { return calloc(1, Size); }
VOID EFIAPI FreePool(VOID *Buffer) { free(Buffer); }
VOID *EFIAPI CopyMem(VOID *Destination, CONST VOID *Source, UINTN Length) { return memcpy(Destination, Source, Length); }
VOID *EFIAPI ZeroMem(VOID *Buffer, UINTN Length) { return memset(Buffer, 0, Length); }
BOOLEAN EFIAPI CompareGuid(CONST GUID *A, CONST GUID *B) { return memcmp(A, B, sizeof(*A)) == 0; }
UINTN EFIAPI StrSize(CONST CHAR16 *S) { UINTN n = 0; while (S[n]) n++; return (n + 1) * 2; }
INTN EFIAPI StrCmp(CONST CHAR16 *A, CONST CHAR16 *B) { while (*A && *A == *B) { A++; B++; } return *A - *B; }
VOID *EFIAPI GetFirstGuidHob(CONST EFI_GUID *Guid) {
  EFI_GUID ReportGuid = DUO1_RAM_REPORT_GUID;
  if (CompareGuid(Guid, &ReportGuid)) return &report_hob;
  assert(CompareGuid(Guid, &mPayloadGuid)); return missing_handoff ? NULL : &hob;
}
static EFI_STATUS EFIAPI memory_map(UINTN *Size, EFI_MEMORY_DESCRIPTOR *Map, UINTN *Key, UINTN *Stride, UINT32 *Version) {
  *Stride = sizeof(*Map); *Key = 1; *Version = 1;
  UINTN required = descriptor_count * sizeof(*Map);
  if (map_fault == 1) required = 1024 * 1024;
  if (map_fault == 3) *Version = 2;
  if (map_fault == 4) *Stride = 0;
  if (*Size < required) { *Size = required; return EFI_BUFFER_TOO_SMALL; }
  if (map_fault == 2) { (*Size)++; return EFI_SUCCESS; }
  *Size = required; memcpy(Map, descriptors, *Size); return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI crc32(VOID *Data, UINTN Size, UINT32 *Out) {
  UINT8 *p = Data; UINT32 value = 0xffffffff;
  for (UINTN i = 0; i < Size; i++) {
    value ^= p[i];
    for (unsigned j = 0; j < 8; j++) value = (value >> 1) ^ (0xedb88320U & (0U - (value & 1)));
  }
  *Out = ~value; return EFI_SUCCESS;
}
static EFI_STATUS EFIAPI install(EFI_HANDLE *Handle, ...) {
  va_list ap; va_start(ap, Handle);
  assert(CompareGuid(va_arg(ap, EFI_GUID *), &gEfiSimpleFileSystemProtocolGuid));
  assert(va_arg(ap, VOID *) == &mFs);
  assert(CompareGuid(va_arg(ap, EFI_GUID *), &mPayloadGuid));
  assert(va_arg(ap, VOID *) == &mFs);
#if defined(IOSDUO_RAMROOT) && IOSDUO_RAMROOT
  assert(CompareGuid(va_arg(ap, EFI_GUID *), &mRootGuid));
  assert(va_arg(ap, VOID *) == &mRoot);
#endif
  assert(va_arg(ap, VOID *) == NULL); va_end(ap);
  *Handle = &mFs; installed++; return EFI_SUCCESS;
}
int main(int argc, char **argv) {
  assert(argc == 2);
  FILE *input = fopen(argv[1], "rb"); assert(input);
  assert(!fseek(input, 0, SEEK_END)); long size = ftell(input); assert(size > 0); rewind(input);
  unsigned char *raw = malloc((size_t)size + 4096); assert(raw);
  unsigned char *data = (VOID *)(((uintptr_t)raw + 4095) & ~(uintptr_t)4095);
  assert(fread(data, 1, size, input) == (size_t)size); assert(!fclose(input));
  hob.header.Header.HobLength = sizeof(hob);
  report_hob.header.Header.HobLength = sizeof(report_hob);
  hob.data.payload = (RP_RANGE){(UINTN)data, (UINTN)size};
  services.GetMemoryMap = memory_map; services.CalculateCrc32 = crc32;
  services.InstallMultipleProtocolInterfaces = install;
  missing_handoff = 1;
  assert(RamPayloadEntry(NULL, NULL) == EFI_NOT_FOUND && report_hob.data.dxe_status == EFI_NOT_FOUND);
  missing_handoff = 0;
  // Reject unowned memory before attempting to read it.
  hob.data.payload.base = 0x1000;
  assert(RamPayloadEntry(NULL, NULL) == EFI_ACCESS_DENIED);
  assert(report_hob.data.dxe_status == EFI_ACCESS_DENIED);
  hob.data.payload.base = (UINTN)data;
  descriptors[0].PhysicalStart = (UINTN)data; descriptors[0].NumberOfPages = size / 4096;
  descriptors[0].Type = EfiConventionalMemory;
  assert(RamPayloadEntry(NULL, NULL) == EFI_ACCESS_DENIED);
  descriptors[0].Type = EfiLoaderData;
  descriptors[0].NumberOfPages--;
  assert(RamPayloadEntry(NULL, NULL) == EFI_ACCESS_DENIED);
  descriptors[0].NumberOfPages++;
  const EFI_MEMORY_DESCRIPTOR original = descriptors[0];
  // One immutable payload can span adjacent reservations in arbitrary map order.
  assert(original.NumberOfPages >= 3);
  descriptor_count = 3;
  descriptors[0] = original;
  descriptors[0].PhysicalStart += 8192; descriptors[0].NumberOfPages -= 2;
  descriptors[1] = descriptors[2] = original;
  descriptors[1].PhysicalStart += 4096; descriptors[1].NumberOfPages = 1;
  descriptors[2].NumberOfPages = 1;
  assert(ReservedByFirmware(hob.data.payload, FALSE));
  descriptors[1].Attribute = EFI_MEMORY_WB | EFI_MEMORY_XP | EFI_MEMORY_RO;
  assert(ReservedByFirmware(hob.data.payload, FALSE));
  descriptors[1].Attribute = 0x100F; // Native GetMemoryMap SYS_MEM_CAP cache capabilities.
  assert(ReservedByFirmware(hob.data.payload, FALSE));
  const UINT64 rejected_attributes[] = {EFI_MEMORY_RUNTIME, EFI_MEMORY_RP, EFI_MEMORY_RP | EFI_MEMORY_UC, 0x4000000000000000ULL};
  for (unsigned i = 0; i < sizeof(rejected_attributes) / sizeof(rejected_attributes[0]); i++) {
    descriptors[1].Attribute = rejected_attributes[i];
    assert(RamPayloadEntry(NULL, NULL) == EFI_ACCESS_DENIED);
  }
  descriptors[1].Attribute = 0;
  descriptors[1].Type = EfiConventionalMemory;
  assert(RamPayloadEntry(NULL, NULL) == EFI_ACCESS_DENIED);
  descriptors[1].Type = EfiLoaderData;
  descriptors[1].PhysicalStart++;
  assert(RamPayloadEntry(NULL, NULL) == EFI_ACCESS_DENIED);
  descriptors[1].PhysicalStart--;
  descriptors[1].NumberOfPages = (MAX_UINT64 >> EFI_PAGE_SHIFT) + 1;
  assert(RamPayloadEntry(NULL, NULL) == EFI_ACCESS_DENIED);
  descriptors[1].NumberOfPages = 1;
  descriptors[1].PhysicalStart = MAX_UINT64 & ~(UINT64)EFI_PAGE_MASK;
  assert(RamPayloadEntry(NULL, NULL) == EFI_ACCESS_DENIED);
  descriptors[1] = descriptors[2];
  assert(RamPayloadEntry(NULL, NULL) == EFI_ACCESS_DENIED); // Duplicate ownership.
  descriptors[1] = original;
  assert(RamPayloadEntry(NULL, NULL) == EFI_ACCESS_DENIED); // A container masks overlapping owners.
  descriptors[1] = descriptors[2];
  descriptor_count = 2;
  assert(RamPayloadEntry(NULL, NULL) == EFI_ACCESS_DENIED); // Missing middle page.
  descriptor_count = 1;
  descriptors[0] = original;
  for (map_fault = 1; map_fault <= 4; map_fault++)
    assert(RamPayloadEntry(NULL, NULL) == EFI_ACCESS_DENIED);
  map_fault = 0;
  assert(ReservedByFirmware(hob.data.payload, FALSE));
  data[0] ^= 1;
  assert(RamPayloadEntry(NULL, NULL) == EFI_COMPROMISED_DATA && report_hob.data.dxe_status == EFI_COMPROMISED_DATA);
  data[0] ^= 1;
  data[4096] ^= 1;
  assert(RamPayloadEntry(NULL, NULL) == EFI_CRC_ERROR);
  assert(report_hob.data.dxe_status == EFI_CRC_ERROR);
  data[4096] ^= 1;
#if defined(IOSDUO_RAMROOT) && IOSDUO_RAMROOT
  data[mFiles[2].offset + 40] ^= 1;
  assert(RamPayloadEntry(NULL, NULL) == EFI_CRC_ERROR);
  data[mFiles[2].offset + 40] ^= 1;
  if (mFileCount == 4) {
    data[mFiles[3].offset + 12] ^= 1;
    assert(RamPayloadEntry(NULL, NULL) == EFI_CRC_ERROR);
    data[mFiles[3].offset + 12] ^= 1;
  }
#endif
  assert(installed == 0);
  assert(RamPayloadEntry(NULL, NULL) == EFI_SUCCESS && installed == 1);
  assert(report_hob.data.dxe_status == EFI_SUCCESS);
  EFI_FILE_PROTOCOL *root, *kernel, *tree, *missing = NULL;
  assert(mFs.OpenVolume(&mFs, &root) == EFI_SUCCESS);
  assert(root->Open(root, &kernel, L"\\kernel.macho", EFI_FILE_MODE_READ, 0) == EFI_SUCCESS);
  assert(root->Open(root, &tree, L"kernel.macho.adt", EFI_FILE_MODE_READ, 0) == EFI_SUCCESS);
#if defined(IOSDUO_RAMROOT) && IOSDUO_RAMROOT
  EFI_FILE_PROTOCOL *ramroot;
  assert(root->Open(root, &ramroot, L"root.apfs", EFI_FILE_MODE_READ, 0) == EFI_SUCCESS);
  assert(mRoot.Data == data + mFiles[2].offset && mRoot.Size == mFiles[2].size);
  unsigned char root_header[36]; UINTN root_read = sizeof(root_header);
  assert(ramroot->Read(ramroot, &root_read, root_header) == EFI_SUCCESS && root_read == sizeof(root_header));
  assert(!memcmp(root_header + 32, "NXSB", 4));
  assert(ramroot->Write(ramroot, &root_read, root_header) == EFI_WRITE_PROTECTED);
  assert(ramroot->Close(ramroot) == EFI_SUCCESS);
#else
  assert(root->Open(root, &missing, L"root.apfs", EFI_FILE_MODE_READ, 0) == EFI_NOT_FOUND);
#endif
#if defined(IOSDUO_RAMROOT) && IOSDUO_RAMROOT
  if (mFileCount == 4) {
    EFI_FILE_PROTOCOL *cache;
    assert(root->Open(root, &cache, L"kernel.macho.trustcache", EFI_FILE_MODE_READ, 0) == EFI_SUCCESS);
    unsigned char trust_header[8]; UINTN trust_read = sizeof(trust_header);
    assert(cache->Read(cache, &trust_read, trust_header) == EFI_SUCCESS && trust_read == 8);
    assert(!memcmp(trust_header, data + mFiles[3].offset, 8));
    assert(cache->Write(cache, &trust_read, trust_header) == EFI_WRITE_PROTECTED);
    assert(cache->Close(cache) == EFI_SUCCESS);
  } else
#endif
    assert(root->Open(root, &missing, L"kernel.macho.trustcache", EFI_FILE_MODE_READ, 0) == EFI_NOT_FOUND);
  assert(root->Open(root, &missing, L"kernel.macho.adt.trustcache", EFI_FILE_MODE_READ, 0) == EFI_NOT_FOUND);
  assert(root->Open(root, &missing, L"..\\kernel.macho", EFI_FILE_MODE_READ, 0) == EFI_NOT_FOUND);
  assert(root->Open(root, &missing, L"kernel.macho", EFI_FILE_MODE_WRITE, 0) == EFI_WRITE_PROTECTED);
  UINTN info_size = 0;
  assert(kernel->GetInfo(kernel, &gEfiFileInfoGuid, &info_size, NULL) == EFI_BUFFER_TOO_SMALL);
  EFI_FILE_INFO *info = malloc(info_size); assert(info);
  assert(kernel->GetInfo(kernel, &gEfiFileInfoGuid, &info_size, info) == EFI_SUCCESS);
  assert(info->FileSize == mFiles[0].size && info->Attribute == EFI_FILE_READ_ONLY);
  unsigned char buffer[1024]; UINTN read_size = sizeof(buffer);
  assert(kernel->Read(kernel, &read_size, buffer) == EFI_SUCCESS);
  assert(read_size == mFiles[0].size && !memcmp(buffer, data + 4096, read_size));
  UINT64 position;
  assert(kernel->GetPosition(kernel, &position) == EFI_SUCCESS && position == read_size);
  read_size = 10; assert(kernel->Read(kernel, &read_size, buffer) == EFI_SUCCESS && read_size == 0);
  assert(kernel->SetPosition(kernel, 0) == EFI_SUCCESS);
  read_size = 8; assert(kernel->Read(kernel, &read_size, buffer) == EFI_SUCCESS && read_size == 8);
  assert(kernel->Write(kernel, &read_size, buffer) == EFI_WRITE_PROTECTED);
  assert(kernel->SetInfo(kernel, &gEfiFileInfoGuid, info_size, info) == EFI_WRITE_PROTECTED);
  assert(kernel->SetPosition(kernel, MAX_UINT64) == EFI_SUCCESS);
  assert(root->SetPosition(root, MAX_UINT64) == EFI_UNSUPPORTED);
  assert(tree->Delete(tree) == EFI_WARN_DELETE_FAILURE);
  assert(kernel->Close(kernel) == EFI_SUCCESS && root->Close(root) == EFI_SUCCESS);
#if defined(IOSDUO_RAMROOT) && IOSDUO_RAMROOT
  assert(!memcmp(data, mFileCount == 4 ? "DUORAM03" : "DUORAM02", 8));
#else
  assert(!memcmp(data, "DUORAM01", 8));
#endif
  free(info); free(raw); return 0;
}

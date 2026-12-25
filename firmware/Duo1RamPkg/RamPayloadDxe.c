#include <Uefi.h>
#include <Pi/PiBootMode.h>
#include <Pi/PiHob.h>
#include <Guid/FileInfo.h>
#include <Library/BaseLib.h>
#include <Library/BaseMemoryLib.h>
#include <Library/HobLib.h>
#include <Library/MemoryAllocationLib.h>
#include <Library/UefiBootServicesTableLib.h>
#include <Protocol/SimpleFileSystem.h>
#include "RamPayload.h"
#if (defined(IOSDUO_RESTORE_LOADER) && IOSDUO_RESTORE_LOADER) || (defined(IOSDUO_INSTALLATION) && IOSDUO_INSTALLATION)
#include "RamPayloadLzma.h"
#endif

typedef struct {
  EFI_FILE_PROTOCOL Protocol;
  INTN File; // -1 is the volume root; each profile exposes only its immutable files.
  UINTN Position;
} RAM_FILE;

STATIC CONST CHAR16 *mNames[DUO1_RAM_FILE_COUNT] = {L"kernel.macho", L"kernel.macho.adt"
#if defined(IOSDUO_RAMROOT) && IOSDUO_RAMROOT
  , L"root.apfs", L"kernel.macho.trustcache"
#elif defined(IOSDUO_INSTALLATION_DATA) && IOSDUO_INSTALLATION_DATA
  , L"data.dbr", L"kernel.macho.trustcache"
#endif
};
STATIC CONST UINT8 *mPayload;
STATIC RP_FILE mFiles[DUO1_RAM_FILE_COUNT];
STATIC UINTN mFileCount;
STATIC EFI_SIMPLE_FILE_SYSTEM_PROTOCOL mFs;
STATIC EFI_GUID mPayloadGuid = DUO1_RAM_PAYLOAD_GUID;
STATIC RP_REPORT *mDxeReport;
#if (defined(IOSDUO_RAMROOT) && IOSDUO_RAMROOT) || (defined(IOSDUO_INSTALLATION_DATA) && IOSDUO_INSTALLATION_DATA)
STATIC EFI_GUID mRootGuid = DUO1_RAM_ROOT_GUID;
STATIC DUO1_RAM_ROOT mRoot;
#endif

STATIC EFI_STATUS ReportStatus(EFI_STATUS Status) {
  if (mDxeReport != NULL) mDxeReport->dxe_status = Status;
  return Status;
}

STATIC EFI_STATUS EFIAPI FileClose(EFI_FILE_PROTOCOL *This) {
  FreePool(This);
  return EFI_SUCCESS;
}
STATIC EFI_STATUS EFIAPI FileDelete(EFI_FILE_PROTOCOL *This) {
  FileClose(This);
  return EFI_WARN_DELETE_FAILURE;
}
STATIC EFI_STATUS EFIAPI FileWrite(EFI_FILE_PROTOCOL *This, UINTN *Size, VOID *Buffer) {
  (VOID)This; (VOID)Size; (VOID)Buffer;
  return EFI_WRITE_PROTECTED;
}
STATIC EFI_STATUS EFIAPI FileSetInfo(EFI_FILE_PROTOCOL *This, EFI_GUID *Type, UINTN Size, VOID *Buffer) {
  (VOID)This; (VOID)Type; (VOID)Size; (VOID)Buffer;
  return EFI_WRITE_PROTECTED;
}
STATIC EFI_STATUS EFIAPI FileFlush(EFI_FILE_PROTOCOL *This) {
  (VOID)This;
  return EFI_SUCCESS;
}
STATIC EFI_STATUS EFIAPI FileRead(EFI_FILE_PROTOCOL *This, UINTN *Size, VOID *Buffer) {
  RAM_FILE *File = (RAM_FILE *)This;
  if (Size == NULL || (*Size && Buffer == NULL)) return EFI_INVALID_PARAMETER;
  if (File->File < 0) return EFI_UNSUPPORTED;
  UINTN Left = File->Position < mFiles[File->File].size ? mFiles[File->File].size - File->Position : 0;
  if (*Size > Left) *Size = Left;
  if (*Size) CopyMem(Buffer, mPayload + mFiles[File->File].offset + File->Position, *Size);
  File->Position += *Size;
  return EFI_SUCCESS;
}
STATIC EFI_STATUS EFIAPI FileGetPosition(EFI_FILE_PROTOCOL *This, UINT64 *Position) {
  if (Position == NULL) return EFI_INVALID_PARAMETER;
  *Position = ((RAM_FILE *)This)->Position;
  return EFI_SUCCESS;
}
STATIC EFI_STATUS EFIAPI FileSetPosition(EFI_FILE_PROTOCOL *This, UINT64 Position) {
  RAM_FILE *File = (RAM_FILE *)This;
  if (File->File < 0 && Position != 0) return EFI_UNSUPPORTED;
  if (Position == MAX_UINT64) Position = mFiles[File->File].size;
  File->Position = Position;
  return EFI_SUCCESS;
}
STATIC EFI_STATUS EFIAPI FileGetInfo(EFI_FILE_PROTOCOL *This, EFI_GUID *Type, UINTN *Size, VOID *Buffer) {
  RAM_FILE *File = (RAM_FILE *)This;
  if (Type == NULL || Size == NULL) return EFI_INVALID_PARAMETER;
  if (!CompareGuid(Type, &gEfiFileInfoGuid)) return EFI_UNSUPPORTED;
  CONST CHAR16 *Name = File->File < 0 ? L"" : mNames[File->File];
  UINTN Required = SIZE_OF_EFI_FILE_INFO + StrSize(Name);
  if (*Size < Required) { *Size = Required; return EFI_BUFFER_TOO_SMALL; }
  if (Buffer == NULL) return EFI_INVALID_PARAMETER;
  EFI_FILE_INFO *Info = Buffer;
  ZeroMem(Info, Required);
  Info->Size = Required;
  Info->Attribute = EFI_FILE_READ_ONLY | (File->File < 0 ? EFI_FILE_DIRECTORY : 0);
  if (File->File >= 0) Info->FileSize = Info->PhysicalSize = mFiles[File->File].size;
  CopyMem(Info->FileName, Name, StrSize(Name));
  *Size = Required;
  return EFI_SUCCESS;
}
STATIC EFI_STATUS NewFile(INTN Index, EFI_FILE_PROTOCOL **Out);
STATIC EFI_STATUS EFIAPI FileOpen(EFI_FILE_PROTOCOL *This, EFI_FILE_PROTOCOL **Out,
                                 CHAR16 *Name, UINT64 Mode, UINT64 Attributes) {
  (VOID)Attributes;
  if (Out == NULL || Name == NULL) return EFI_INVALID_PARAMETER;
  *Out = NULL;
  if (Mode != EFI_FILE_MODE_READ) return EFI_WRITE_PROTECTED;
  if (((RAM_FILE *)This)->File >= 0) return EFI_UNSUPPORTED;
  if (*Name == L'\\') Name++;
  if (!*Name) return NewFile(-1, Out);
  for (UINTN Index = 0; Index < mFileCount; Index++) if (StrCmp(Name, mNames[Index]) == 0) return NewFile(Index, Out);
  return EFI_NOT_FOUND;
}
STATIC EFI_STATUS NewFile(INTN Index, EFI_FILE_PROTOCOL **Out) {
  RAM_FILE *File = AllocateZeroPool(sizeof(*File));
  if (File == NULL) return EFI_OUT_OF_RESOURCES;
  File->File = Index;
  File->Protocol.Revision = EFI_FILE_PROTOCOL_REVISION;
  File->Protocol.Open = FileOpen;
  File->Protocol.Close = FileClose;
  File->Protocol.Delete = FileDelete;
  File->Protocol.Read = FileRead;
  File->Protocol.Write = FileWrite;
  File->Protocol.GetPosition = FileGetPosition;
  File->Protocol.SetPosition = FileSetPosition;
  File->Protocol.GetInfo = FileGetInfo;
  File->Protocol.SetInfo = FileSetInfo;
  File->Protocol.Flush = FileFlush;
  *Out = &File->Protocol;
  return EFI_SUCCESS;
}
STATIC EFI_STATUS EFIAPI OpenVolume(EFI_SIMPLE_FILE_SYSTEM_PROTOCOL *This, EFI_FILE_PROTOCOL **Out) {
  (VOID)This;
  if (Out == NULL) return EFI_INVALID_PARAMETER;
  return NewFile(-1, Out);
}

STATIC BOOLEAN ReservedByFirmware(RP_RANGE Range, BOOLEAN Writable) {
  CONST UINTN MapLimit = 1024 * 1024;
  RP_RANGE Owned[RP_RANGE_LIMIT];
  UINTN Count = 0;
  EFI_MEMORY_DESCRIPTOR *Map = NULL;
  UINTN Size = 0, Key, Stride;
  UINT32 Version;
  if (!Range.size || Range.base > MAX_UINT64 - Range.size) return FALSE;
  EFI_STATUS Status = gBS->GetMemoryMap(&Size, Map, &Key, &Stride, &Version);
  if (Status != EFI_BUFFER_TOO_SMALL || Stride < sizeof(*Map) || (Stride & 7) || Stride > MapLimit / 8 ||
      !Size || Size % Stride || Size > MapLimit - 8 * Stride || Version != EFI_MEMORY_DESCRIPTOR_VERSION)
    return FALSE;
  UINTN Capacity = Size + 8 * Stride;
  Map = AllocatePool(Capacity);
  if (Map == NULL) return FALSE;
  Size = Capacity;
  Status = gBS->GetMemoryMap(&Size, Map, &Key, &Stride, &Version);
  if (!EFI_ERROR(Status) && (Size > Capacity || Stride < sizeof(*Map) || (Stride & 7) || !Size ||
      Size % Stride || Version != EFI_MEMORY_DESCRIPTOR_VERSION)) Status = EFI_COMPROMISED_DATA;
  if (!EFI_ERROR(Status)) {
    for (UINTN Offset = 0; Offset < Size; Offset += Stride) {
      EFI_MEMORY_DESCRIPTOR *D = (VOID *)((UINT8 *)Map + Offset);
      if (!D->NumberOfPages || D->NumberOfPages > (MAX_UINT64 >> EFI_PAGE_SHIFT) ||
          (D->PhysicalStart & EFI_PAGE_MASK)) {
        Status = EFI_COMPROMISED_DATA;
        break;
      }
      RP_RANGE Region = {D->PhysicalStart, D->NumberOfPages << EFI_PAGE_SHIFT};
      if (Region.base > MAX_UINT64 - Region.size) { Status = EFI_COMPROMISED_DATA; break; }
      if (Region.base >= Range.base + Range.size || Range.base >= Region.base + Region.size) continue;
      // The pinned DXE core reports cache capabilities here, including WP.
      if (D->Type != EfiLoaderData || (Writable && (D->Attribute & EFI_MEMORY_RO)) ||
          (D->Attribute & ~(EFI_CACHE_ATTRIBUTE_MASK | EFI_MEMORY_XP | EFI_MEMORY_RO)) ||
          Count == RP_RANGE_LIMIT) {
        Status = EFI_ACCESS_DENIED;
        break;
      }
      Owned[Count++] = Region;
    }
  }
  FreePool(Map);
  // Map order is unspecified. Every payload byte must have exactly one reservation.
  return !EFI_ERROR(Status) && rp_covers(Range, Owned, Count);
}

STATIC EFI_STATUS ValidateArchive(CONST UINT8 *Payload, UINTN Size) {
#if defined(IOSDUO_INSTALLATION_DATA) && IOSDUO_INSTALLATION_DATA
  if (!rp_archive_installation_seed(Payload, Size, mFiles)) return EFI_COMPROMISED_DATA;
  mFileCount = 4;
#elif defined(IOSDUO_RAMROOT) && IOSDUO_RAMROOT
  if (rp_archive_ramroot(Payload, Size, mFiles)) mFileCount = 3;
  else if (rp_archive_ramroot_trust(Payload, Size, mFiles)) mFileCount = 4;
  else return EFI_COMPROMISED_DATA;
#else
  if (!rp_archive(Payload, Size, mFiles)) return EFI_COMPROMISED_DATA;
  mFileCount = 2;
#endif
  for (UINTN Index = 0; Index < mFileCount; Index++) {
    UINT32 Crc;
    EFI_STATUS Status = gBS->CalculateCrc32((VOID *)(Payload + mFiles[Index].offset), mFiles[Index].size, &Crc);
    if (EFI_ERROR(Status)) return Status;
    if (Crc != mFiles[Index].crc) return EFI_CRC_ERROR;
  }
  return EFI_SUCCESS;
}

#if (defined(IOSDUO_RESTORE_LOADER) && IOSDUO_RESTORE_LOADER) || (defined(IOSDUO_INSTALLATION) && IOSDUO_INSTALLATION)
STATIC EFI_STATUS DecodeRamPayload(RP_RANGE Source, EFI_PHYSICAL_ADDRESS *Output, UINTN *OutputPages) {
  RP_LZMA Info;
  CONST UINT8 *Payload = (CONST VOID *)(UINTN)Source.base;
  if (!rp_lzma_info(Payload, Source.size, &Info)) return EFI_COMPROMISED_DATA;
#if defined(IOSDUO_INSTALLATION_DATA) && IOSDUO_INSTALLATION_DATA
  if (Info.raw_size > DUO1_RAM_PAYLOAD_LIMIT) return EFI_COMPROMISED_DATA;
#endif
  UINT32 Crc;
  EFI_STATUS Status = gBS->CalculateCrc32((VOID *)(Payload + RP_LZMA_HEADER_SIZE), Info.compressed_size, &Crc);
  if (EFI_ERROR(Status)) return Status;
  if (Crc != Info.compressed_crc) return EFI_CRC_ERROR;
  UINTN Pages = (UINTN)(Info.raw_size >> EFI_PAGE_SHIFT);
  EFI_PHYSICAL_ADDRESS Address = 0;
  Status = gBS->AllocatePages(AllocateAnyPages, EfiLoaderData, Pages, &Address);
  if (EFI_ERROR(Status)) return Status;
  VOID *Scratch = NULL;
  if ((Address & EFI_PAGE_MASK) || Address > MAX_UINT64 - Info.raw_size ||
      (Address < Source.base + Source.size && Source.base < Address + Info.raw_size) ||
      !ReservedByFirmware((RP_RANGE){Address, Info.raw_size}, TRUE)) {
    Status = EFI_ACCESS_DENIED;
    goto Failed;
  }
  Scratch = AllocatePool(RP_LZMA_SCRATCH_SIZE);
  if (Scratch == NULL) { Status = EFI_OUT_OF_RESOURCES; goto Failed; }
  if (!rp_lzma_decode(Payload, Source.size, (VOID *)(UINTN)Address, Info.raw_size,
                       Scratch, RP_LZMA_SCRATCH_SIZE)) {
    Status = EFI_COMPROMISED_DATA;
    goto Failed;
  }
  Status = gBS->CalculateCrc32((VOID *)(UINTN)Address, Info.raw_size, &Crc);
  if (!EFI_ERROR(Status) && Crc != Info.raw_crc) Status = EFI_CRC_ERROR;
  if (EFI_ERROR(Status)) goto Failed;
  FreePool(Scratch);
  *Output = Address;
  *OutputPages = Pages;
  return EFI_SUCCESS;
Failed:
  if (Scratch != NULL) FreePool(Scratch);
  gBS->FreePages(Address, Pages);
  return Status;
}
#endif

EFI_STATUS EFIAPI RamPayloadEntry(EFI_HANDLE Image, EFI_SYSTEM_TABLE *System) {
  (VOID)Image; (VOID)System;
  EFI_GUID ReportGuid = DUO1_RAM_REPORT_GUID;
  EFI_HOB_GUID_TYPE *Report = GetFirstGuidHob(&ReportGuid);
  mDxeReport = Report && GET_GUID_HOB_DATA_SIZE(Report) == sizeof(RP_REPORT) ? GET_GUID_HOB_DATA(Report) : NULL;
  EFI_HOB_GUID_TYPE *Hob = GetFirstGuidHob(&mPayloadGuid);
  if (Hob == NULL || GET_GUID_HOB_DATA_SIZE(Hob) != sizeof(RP_HANDOFF)) return ReportStatus(EFI_NOT_FOUND);
  RP_HANDOFF Handoff;
  CopyMem(&Handoff, GET_GUID_HOB_DATA(Hob), sizeof(Handoff));
  RP_RANGE R = Handoff.payload;
  if ((R.base & EFI_PAGE_MASK) || (R.size & EFI_PAGE_MASK) || R.size < EFI_PAGE_SIZE ||
      R.size > DUO1_RAM_PAYLOAD_LIMIT || R.base > MAX_UINT64 - R.size || !ReservedByFirmware(R, FALSE))
    return ReportStatus(EFI_ACCESS_DENIED);
  mPayload = (CONST VOID *)(UINTN)R.base;
  EFI_STATUS Status;
#if (defined(IOSDUO_RESTORE_LOADER) && IOSDUO_RESTORE_LOADER) || (defined(IOSDUO_INSTALLATION) && IOSDUO_INSTALLATION)
  EFI_PHYSICAL_ADDRESS Decoded = 0;
  UINTN DecodedPages = 0;
  if (CompareMem(mPayload, "DUOLZMA1", 8) == 0) {
    Status = DecodeRamPayload(R, &Decoded, &DecodedPages);
    if (EFI_ERROR(Status)) return ReportStatus(Status);
    mPayload = (CONST VOID *)(UINTN)Decoded;
    R.size = DecodedPages << EFI_PAGE_SHIFT;
#if defined(IOSDUO_INSTALLATION) && IOSDUO_INSTALLATION
#if defined(IOSDUO_INSTALLATION_DATA) && IOSDUO_INSTALLATION_DATA
    if (CompareMem(mPayload, "DUORAM04", 8) != 0) {
#else
    if (CompareMem(mPayload, "DUORAM01", 8) != 0) {
#endif
#else
    if (CompareMem(mPayload, "DUORAM03", 8) != 0) {
#endif
      Status = EFI_COMPROMISED_DATA;
      goto Failed;
    }
  }
#endif
  Status = ValidateArchive(mPayload, R.size);
  if (EFI_ERROR(Status)) goto Failed;
  mFs.Revision = EFI_SIMPLE_FILE_SYSTEM_PROTOCOL_REVISION;
  mFs.OpenVolume = OpenVolume;
  EFI_HANDLE Volume = NULL;
#if (defined(IOSDUO_RAMROOT) && IOSDUO_RAMROOT) || (defined(IOSDUO_INSTALLATION_DATA) && IOSDUO_INSTALLATION_DATA)
  // The verified reserved input remains alive until DarwinBoot copies it into its own window.
  mRoot.Data = mPayload + mFiles[2].offset;
  mRoot.Size = mFiles[2].size;
  Status = gBS->InstallMultipleProtocolInterfaces(&Volume, &gEfiSimpleFileSystemProtocolGuid, &mFs,
                                                 &mPayloadGuid, &mFs, &mRootGuid, &mRoot, NULL);
#else
  Status = gBS->InstallMultipleProtocolInterfaces(&Volume, &gEfiSimpleFileSystemProtocolGuid, &mFs,
                                                 &mPayloadGuid, &mFs, NULL);
#endif
Failed:
#if (defined(IOSDUO_RESTORE_LOADER) && IOSDUO_RESTORE_LOADER) || (defined(IOSDUO_INSTALLATION) && IOSDUO_INSTALLATION)
  if (EFI_ERROR(Status) && DecodedPages) {
    gBS->FreePages(Decoded, DecodedPages);
    mPayload = NULL;
#if (defined(IOSDUO_RAMROOT) && IOSDUO_RAMROOT) || (defined(IOSDUO_INSTALLATION_DATA) && IOSDUO_INSTALLATION_DATA)
    mRoot.Data = NULL;
    mRoot.Size = 0;
#endif
  }
#endif
  return ReportStatus(Status);
}

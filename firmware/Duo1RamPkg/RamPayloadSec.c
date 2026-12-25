#include <PiPei.h>
#include <Library/ArmLib.h>
#include <Library/BaseLib.h>
#include <Library/BaseMemoryLib.h>
#include <Library/CacheMaintenanceLib.h>
#include <Library/HobLib.h>
#include <Library/PlatformMemoryMapLib.h>
#include <Library/TimerLib.h>
#include "RamPayload.h"

// Set by ArmPlatformPeiBootAction before its caller reuses x0.
UINT64 gDuo1BootFdt;
STATIC BOOLEAN mPrepared;
STATIC BOOLEAN mMapValid;
STATIC BOOLEAN mValid;
STATIC RP_HANDOFF mHandoff;
STATIC RP_REPORT mReport;
STATIC ARM_MEMORY_REGION_DESCRIPTOR_EX mReserved[MAX_ARM_MEMORY_REGION_DESCRIPTOR_COUNT];
ARM_MEMORY_REGION_DESCRIPTOR_EX *Duo1OriginalMemoryMap(VOID);

#if defined(IOSDUO_RAMROOT) && IOSDUO_RAMROOT
STATIC BOOLEAN mRelocationPending;
STATIC RP_RELOCATION mRelocation;
STATIC DUO1_RAM_TIMING mTiming;

STATIC BOOLEAN ValidRelocationPayload(CONST VOID *Payload, UINTN Size) {
#if defined(IOSDUO_RESTORE_LOADER) && IOSDUO_RESTORE_LOADER
  RP_LZMA Info;
  if (rp_lzma_info(Payload, Size, &Info))
    return CalculateCrc32((UINT8 *)(UINTN)Payload + RP_LZMA_HEADER_SIZE, Info.compressed_size) == Info.compressed_crc;
#endif
  RP_FILE Files[4];
  UINTN Number;
  if (rp_archive_ramroot(Payload, Size, Files)) Number = 3;
  else if (rp_archive_ramroot_trust(Payload, Size, Files)) Number = 4;
  else return FALSE;
  for (UINTN Index = 0; Index < Number; Index++) {
    if (CalculateCrc32((UINT8 *)(UINTN)Payload + Files[Index].offset, Files[Index].size) != Files[Index].crc)
      return FALSE;
  }
  return TRUE;
}

STATIC BOOLEAN RelocateStockRamPayload(VOID) {
  RP_RELOCATION Plan;
  RP_RANGE Owned[] = {
    {mRelocation.destination.fdt.base, ALIGN_VALUE(mRelocation.destination.fdt.size, EFI_PAGE_SIZE)},
    mRelocation.destination.payload
  };
  // MemoryPeim has already consumed these reservations. Revalidation cannot move them.
  if (!rp_plan_stock_relocation(gDuo1BootFdt, Owned, ARRAY_SIZE(Owned), &Plan, &mReport)) return FALSE;
  if (CompareMem(&Plan, &mRelocation, sizeof(Plan)) != 0) {
    mReport.locate_status = RP_RELOCATION_BOUNDS;
    return FALSE;
  }
  CONST VOID *Source = (CONST VOID *)(UINTN)Plan.source.payload.base;
  VOID *Destination = (VOID *)(UINTN)Plan.destination.payload.base;
  mReport.locate_status = RP_RELOCATION_CRC;
  if (!ValidRelocationPayload(Source, Plan.source.payload.size)) return FALSE;
  UINT32 PayloadCrc = CalculateCrc32((VOID *)(UINTN)Source, Plan.source.payload.size);
  UINT32 FdtCrc = CalculateCrc32((VOID *)(UINTN)Plan.source.fdt.base, Plan.source.fdt.size);
  CopyMem((VOID *)(UINTN)Plan.destination.fdt.base, (CONST VOID *)(UINTN)Plan.source.fdt.base, Plan.source.fdt.size);
  CopyMem(Destination, Source, Plan.source.payload.size);
  WriteBackDataCacheRange((VOID *)(UINTN)Plan.destination.fdt.base, Plan.destination.fdt.size);
  WriteBackDataCacheRange(Destination, Plan.destination.payload.size);
  InvalidateDataCacheRange((VOID *)(UINTN)Plan.destination.fdt.base, Plan.destination.fdt.size);
  InvalidateDataCacheRange(Destination, Plan.destination.payload.size);
  if (CalculateCrc32((VOID *)(UINTN)Plan.destination.fdt.base, Plan.destination.fdt.size) != FdtCrc ||
      CalculateCrc32(Destination, Plan.destination.payload.size) != PayloadCrc ||
      !ValidRelocationPayload(Destination, Plan.destination.payload.size) ||
      !rp_patch_relocated_fdt((VOID *)(UINTN)Plan.destination.fdt.base, Plan.destination.fdt.size, &Plan.destination))
    return FALSE;
  RP_HANDOFF Verified;
  if (!rp_locate_ramroot_report(Plan.destination.fdt.base, Owned, ARRAY_SIZE(Owned), &Verified, &mReport) ||
      CompareMem(&Verified, &Plan.destination, sizeof(Verified)) != 0)
    return FALSE;
  // Only data moves here. DarwinEnter later performs cache maintenance for executable kernel copies.
  WriteBackDataCacheRange((VOID *)(UINTN)Plan.destination.fdt.base, Plan.destination.fdt.size);
  mHandoff = Verified;
  return TRUE;
}
#endif

VOID Duo1RamPayloadPrepare(VOID) {
  ARM_MEMORY_REGION_DESCRIPTOR_EX *Original = Duo1OriginalMemoryMap();
  if (!mPrepared) {
#if defined(IOSDUO_RAMROOT) && IOSDUO_RAMROOT
    UINT64 Started = GetPerformanceCounter();
#endif
    RP_RANGE Allowed[MAX_ARM_MEMORY_REGION_DESCRIPTOR_COUNT];
    UINTN Count = 0, Input = 0, Output = 0;
    mPrepared = TRUE;
    mReport.fdt_base = gDuo1BootFdt;
    mReport.locate_status = RP_MAP_INVALID;
    // The firmware's allocation arenas and hardware reservations never qualify.
    for (; Input < MAX_ARM_MEMORY_REGION_DESCRIPTOR_COUNT && Original[Input].Length; Input++) {
      ARM_MEMORY_REGION_DESCRIPTOR_EX *D = &Original[Input];
      if (D->Address > MAX_UINT64 - D->Length) goto Prepared;
      if (D->Name[sizeof(D->Name) - 1] == 0 && D->HobOption == AddMem && D->ResourceType == SYS_MEM &&
          D->ResourceAttribute == (SYS_MEM_CAP) && D->ArmAttributes == WRITE_BACK_XN &&
          ((D->MemoryType == Conv && AsciiStrCmp(D->Name, "RAM Partition") == 0) ||
           (D->MemoryType == BsData && (AsciiStrCmp(D->Name, "Kernel") == 0 ||
                                       AsciiStrCmp(D->Name, "HLOS 1") == 0)))) {
        if ((D->Address | D->Length) & EFI_PAGE_MASK) goto Prepared;
        Allowed[Count++] = (RP_RANGE){D->Address, D->Length};
      }
    }
    if (Input == MAX_ARM_MEMORY_REGION_DESCRIPTOR_COUNT) {
      mReport.locate_status = RP_MAP_CAPACITY;
      goto Prepared;
    }
    // An allowed descriptor must never hide any other firmware reservation.
    for (UINTN Index = 0; Index < Count; Index++) {
      UINTN Matches = 0;
      for (UINTN Other = 0; Other < Input; Other++) {
        if (Allowed[Index].base < Original[Other].Address + Original[Other].Length &&
            Original[Other].Address < Allowed[Index].base + Allowed[Index].size) Matches++;
      }
      if (Matches != 1) goto Prepared;
    }
#if defined(IOSDUO_RAMROOT) && IOSDUO_RAMROOT
    BOOLEAN RelocationNeeded = FALSE;
    if (!rp_locate_ramroot_report(gDuo1BootFdt, Allowed, Count, &mHandoff, &mReport)) {
      if (!rp_plan_stock_relocation(gDuo1BootFdt, Allowed, Count, &mRelocation, &mReport)) goto Prepared;
      mHandoff = mRelocation.destination;
      RelocationNeeded = TRUE;
    }
#else
    if (!rp_locate_report(gDuo1BootFdt, Allowed, Count, &mHandoff, &mReport)) goto Prepared;
#endif
    for (UINTN Index = 0; Index < Input; Index++) {
      RP_SEGMENT Parts[5];
      UINTN Number = rp_split((RP_RANGE){Original[Index].Address, Original[Index].Length}, &mHandoff, Parts);
      if (!Number) {
        mReport.locate_status = RP_MAP_INVALID;
        goto Prepared;
      }
      if (Output + Number >= MAX_ARM_MEMORY_REGION_DESCRIPTOR_COUNT) {
        mReport.locate_status = RP_MAP_CAPACITY;
        goto Prepared;
      }
      for (UINTN Part = 0; Part < Number; Part++) {
        mReserved[Output] = Original[Index];
        mReserved[Output].Address = Parts[Part].range.base;
        mReserved[Output].Length = Parts[Part].range.size;
        if (Parts[Part].reserved) mReserved[Output].MemoryType = EfiLoaderData;
        Output++;
      }
    }
    ZeroMem(&mReserved[Output], sizeof(mReserved[Output]));
    mMapValid = TRUE;
    mReport.reserved = 1;
#if defined(IOSDUO_RAMROOT) && IOSDUO_RAMROOT
    mRelocationPending = RelocationNeeded;
    if (RelocationNeeded) mReport.locate_status = RP_RELOCATION_PENDING;
    else mValid = TRUE;
    WriteBackDataCacheRange(&mRelocation, sizeof(mRelocation));
    WriteBackDataCacheRange(&mRelocationPending, sizeof(mRelocationPending));
#else
    mValid = TRUE;
#endif
    // Preserve the prepared map and state across MemoryPeim's MMU/cache transition.
    WriteBackDataCacheRange(mReserved, sizeof(mReserved));
    WriteBackDataCacheRange(&mHandoff, sizeof(mHandoff));
    WriteBackDataCacheRange(&mMapValid, sizeof(mMapValid));
    WriteBackDataCacheRange(&mValid, sizeof(mValid));
Prepared:
#if defined(IOSDUO_RAMROOT) && IOSDUO_RAMROOT
    mTiming.PrepareMs = GetTimeInNanoSecond(GetPerformanceCounter() - Started) / 1000000;
    WriteBackDataCacheRange(&mTiming, sizeof(mTiming));
#endif
    mReport.dxe_status = EFI_NOT_READY;
    WriteBackDataCacheRange(&mReport, sizeof(mReport));
    WriteBackDataCacheRange(&mPrepared, sizeof(mPrepared));
  }
}

ARM_MEMORY_REGION_DESCRIPTOR_EX *GetPlatformMemoryMap(VOID) {
  // Native MDSS/watchdog initialization also reads this map, before preparation.
  return mMapValid ? mReserved : Duo1OriginalMemoryMap();
}

VOID Duo1RamPayloadPublish(VOID) {
  EFI_GUID Guid = DUO1_RAM_PAYLOAD_GUID;
  EFI_GUID ReportGuid = DUO1_RAM_REPORT_GUID;
  // Called after MemoryPeim produced allocation HOBs from this exact split map.
#if defined(IOSDUO_RAMROOT) && IOSDUO_RAMROOT
  if (mMapValid && mRelocationPending) {
    UINT64 Started = GetPerformanceCounter();
    mRelocationPending = FALSE;
    mReport.locate_status = RP_RELOCATION_MMU;
    mTiming.Sctlr = ArmReadSctlr();
    // Native MemoryPeim returns success even if ArmConfigureMmu failed.
    if ((mTiming.Sctlr & (BIT0 | BIT2)) == (BIT0 | BIT2)) {
      mValid = RelocateStockRamPayload();
      if (mValid) gDuo1BootFdt = mHandoff.fdt.base;
    }
    // A failed copy keeps the map reserved to agree with the existing allocation HOBs.
    mReport.reserved = 1;
    mReport.dxe_status = EFI_NOT_READY;
    mTiming.RelocateMs = GetTimeInNanoSecond(GetPerformanceCounter() - Started) / 1000000;
  }
  if (mMapValid && mRelocation.source.payload.size) {
    EFI_GUID TimingGuid = DUO1_RAM_TIMING_GUID;
    BuildGuidDataHob(&TimingGuid, &mTiming, sizeof(mTiming));
  }
#endif
  BuildGuidDataHob(&ReportGuid, &mReport, sizeof(mReport));
  if (mValid) BuildGuidDataHob(&Guid, &mHandoff, sizeof(mHandoff));
}

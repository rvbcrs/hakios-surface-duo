#include <Uefi.h>
#include <Protocol/Bds.h>
#include <Protocol/GraphicsOutput.h>
#include <Protocol/BlockIo.h>
#include <Library/BaseMemoryLib.h>
#include <Library/UefiBootServicesTableLib.h>
#include <Library/MemoryAllocationLib.h>
#include <Library/PrintLib.h>
#include <Library/ArmSmcLib.h>
#include "Font.h"
#ifdef IOSDUO_XNU_STAGE5
#include <Protocol/UniXNULoader.h>
#include <Library/HobLib.h>
#include "RamPayload.h"
#endif
#if defined(IOSDUO_RAMROOT) && IOSDUO_RAMROOT && !defined(IOSDUO_XNU_STAGE5)
#error RAM-root requires the XNU BDS build
#endif
#if defined(IOSDUO_FIRST_EXEC) && IOSDUO_FIRST_EXEC && (!defined(IOSDUO_RAMROOT) || !IOSDUO_RAMROOT)
#error First-exec requires the RAM-root BDS build
#endif
#if defined(IOSDUO_RESTORE_LRCPC2) && IOSDUO_RESTORE_LRCPC2 && \
    (!defined(IOSDUO_RESTORE_LOADER) || !IOSDUO_RESTORE_LOADER || !defined(IOSDUO_FIRST_EXEC) || !IOSDUO_FIRST_EXEC)
#error Restore LRCPC2 requires the audited Restore diagnostic BDS profile
#endif
#if defined(IOSDUO_INSTALLATION) && IOSDUO_INSTALLATION && \
    (!defined(IOSDUO_XNU_STAGE5) || defined(IOSDUO_RAMROOT) || defined(IOSDUO_STORAGE_READ) || defined(IOSDUO_STORAGE_INSPECT))
#error Installation handoff must be built separately from RAM diagnostics
#endif
#if defined(IOSDUO_INSTALLATION_ROOT) && IOSDUO_INSTALLATION_ROOT && !defined(IOSDUO_INSTALLATION)
#error Disk root requires the separate installation firmware
#endif
#if defined(IOSDUO_INSTALLATION_DATA) && IOSDUO_INSTALLATION_DATA && \
    (!defined(IOSDUO_INSTALLATION_ROOT) || !IOSDUO_INSTALLATION_ROOT || defined(IOSDUO_RAMROOT))
#error Packed Data requires the separate installation disk-root firmware
#endif
#if defined(IOSDUO_EPSILON_UI) && IOSDUO_EPSILON_UI
#if !defined(IOSDUO_INSTALLATION_DATA) || !IOSDUO_INSTALLATION_DATA
#error UI bring-up requires the separate installation Data firmware
#endif
#include "InstallationUiArgs.h"
#endif

STATIC VOID DrawText(EFI_GRAPHICS_OUTPUT_PROTOCOL *Gop, UINTN Row, CONST CHAR8 *Text) {
  EFI_GRAPHICS_OUTPUT_BLT_PIXEL White = {255, 255, 255, 0};
  UINTN Col, X, Y;
  if (32 + Row * 72 + 56 > Gop->Mode->Info->VerticalResolution) return;
  for (Col = 0; Text[Col] && Col < 27; Col++) {
    CHAR8 C = Text[Col];
    INTN Glyph = C >= '0' && C <= '9' ? C - '0' : C >= 'A' && C <= 'Z' ? C - 'A' + 10 : -1;
    if (Glyph < 0) continue;
    for (X = 0; X < 5; X++) for (Y = 0; Y < 7; Y++) {
      if (glyphs[Glyph][X] & (1U << Y))
        Gop->Blt(Gop, &White, EfiBltVideoFill, 0, 0, 24 + Col * 48 + X * 8, 32 + Row * 72 + Y * 8, 8, 8, 0);
    }
  }
}

#if defined(IOSDUO_INSTALLATION) && IOSDUO_INSTALLATION
STATIC EFI_GUID mStartUsbControllers = {
  0x1c0cffce, 0xfc8d, 0x4e44, {0x8c, 0x78, 0x9c, 0x9e, 0x5b, 0x53, 0x0d, 0x36}
};

STATIC VOID EFIAPI UsbStartNotify(IN EFI_EVENT Event, IN VOID *Context) {
  (VOID)Event;
  (VOID)Context;
}

// Same event group and lifetime as WOA MsPlatformDevicesLib::GetPlatformConnectList.
// Only the separate installation firmware contains the USB driver chain.
STATIC EFI_STATUS StartUsbControllers(VOID) {
  EFI_EVENT Event;
  EFI_STATUS Status = gBS->CreateEventEx(EVT_NOTIFY_SIGNAL, TPL_CALLBACK,
      UsbStartNotify, NULL, &mStartUsbControllers, &Event);
  if (EFI_ERROR(Status)) return Status;
  Status = gBS->SignalEvent(Event);
  gBS->CloseEvent(Event);
  return Status;
}
#endif

STATIC VOID EFIAPI DiagnosticBoot(IN EFI_BDS_ARCH_PROTOCOL *This) {
  EFI_HANDLE *Handles = NULL;
  UINTN Count = 0, Index, DiskCount = 0;
  EFI_GRAPHICS_OUTPUT_PROTOCOL *Gop;
#ifdef IOSDUO_XNU_STAGE5
  EFI_GRAPHICS_OUTPUT_PROTOCOL *Display = NULL;
  EFI_GUID PayloadGuid = DUO1_RAM_PAYLOAD_GUID;
  UNIXNU_LOADER_PROTOCOL *Loader;
  UNIXNU_LOADER_BOOT_REQUEST Request;
  EFI_STATUS Status = EFI_NOT_FOUND;
  CONST CHAR8 *FailedAt = "RAM VOLUME";
#endif
  EFI_GRAPHICS_OUTPUT_BLT_PIXEL Background = {24, 16, 8, 0};
  CHAR8 Line[80];
  ARM_SMC_ARGS Reset;
  (VOID)This;
#if defined(IOSDUO_INSTALLATION) && IOSDUO_INSTALLATION
  EFI_STATUS UsbStartStatus = StartUsbControllers();
#endif
  // Only the compiled allowlist can be dispatched; UFS belongs to installation firmware only.
  if (!EFI_ERROR(gBS->LocateHandleBuffer(AllHandles, NULL, NULL, &Count, &Handles))) {
    for (Index = 0; Index < Count; Index++) gBS->ConnectController(Handles[Index], NULL, NULL, TRUE);
    FreePool(Handles);
  }
  Handles = NULL;
  if (!EFI_ERROR(gBS->LocateHandleBuffer(ByProtocol, &gEfiBlockIoProtocolGuid, NULL, &DiskCount, &Handles))) FreePool(Handles);
  Handles = NULL;
  if (!EFI_ERROR(gBS->LocateHandleBuffer(ByProtocol, &gEfiGraphicsOutputProtocolGuid, NULL, &Count, &Handles))) {
    for (Index = 0; Index < Count; Index++) {
      if (EFI_ERROR(gBS->HandleProtocol(Handles[Index], &gEfiGraphicsOutputProtocolGuid, (VOID **)&Gop))) continue;
      // This BDS replaces GraphicsConsole, which normally initializes the GOP.
      if (!Gop->Mode || !Gop->Mode->MaxMode || EFI_ERROR(Gop->SetMode(Gop, 0))) continue;
      if (!Gop->Mode || !Gop->Mode->Info) continue;
      if (Gop->Mode->Info->HorizontalResolution < 1320 || Gop->Mode->Info->VerticalResolution < 600) continue;
      if (EFI_ERROR(Gop->Blt(Gop, &Background, EfiBltVideoFill, 0, 0, 0, 0, Gop->Mode->Info->HorizontalResolution, Gop->Mode->Info->VerticalResolution, 0))) continue;
#if defined(IOSDUO_INSTALLATION) && IOSDUO_INSTALLATION
      DrawText(Gop, 0, "IOSDUO INSTALLATION");
#else
      DrawText(Gop, 0, "IOSDUO UEFI DIAGNOSTICS");
#endif
      DrawText(Gop, 1, "BOOT SERVICES RUNNING");
      AsciiSPrint(Line, sizeof(Line), "DISPLAY %u X %u", Gop->Mode->Info->HorizontalResolution, Gop->Mode->Info->VerticalResolution);
      DrawText(Gop, 2, Line);
      AsciiSPrint(Line, sizeof(Line), "BLOCK DEVICES %u", (UINT32)DiskCount);
      DrawText(Gop, 3, Line);
#ifdef IOSDUO_XNU_STAGE5
      Display = Gop;
#if defined(IOSDUO_RAMROOT) && IOSDUO_RAMROOT
      DrawText(Gop, 4, "XNU APFS RAM ROOT");
#else
      DrawText(Gop, 4, "XNU KERNEL TEST");
#endif
      DrawText(Gop, 5, "LOADING FROM RAM");
#if defined(IOSDUO_INSTALLATION) && IOSDUO_INSTALLATION
      if (EFI_ERROR(UsbStartStatus)) {
        DrawText(Gop, 5, "USB START EVENT FAILED");
        Status = UsbStartStatus;
        FailedAt = "USB START EVENT";
        continue;
      }
#endif
#if defined(IOSDUO_RAMROOT) && IOSDUO_RAMROOT
      EFI_GUID TimingGuid = DUO1_RAM_TIMING_GUID;
      EFI_HOB_GUID_TYPE *TimingHob = GetFirstGuidHob(&TimingGuid);
      if (TimingHob && GET_GUID_HOB_DATA_SIZE(TimingHob) == sizeof(DUO1_RAM_TIMING)) {
        DUO1_RAM_TIMING Timing;
        CopyMem(&Timing, GET_GUID_HOB_DATA(TimingHob), sizeof(Timing));
        AsciiSPrint(Line, sizeof(Line), "RAM PREP %Lu MS", Timing.PrepareMs);
        DrawText(Gop, 18, Line);
        AsciiSPrint(Line, sizeof(Line), "RAM MOVE %Lu MS", Timing.RelocateMs);
        DrawText(Gop, 19, Line);
        AsciiSPrint(Line, sizeof(Line), "MMU %u CACHE %u", (UINT32)(Timing.Sctlr & 1),
                    (UINT32)((Timing.Sctlr >> 2) & 1));
        DrawText(Gop, 20, Line);
      }
#endif
#else
      DrawText(Gop, 4, "XNU AND IOS NOT STARTED");
      DrawText(Gop, 5, "AUTO RESET IN 15 SECONDS");
#endif
    }
    FreePool(Handles);
  }
#ifdef IOSDUO_XNU_STAGE5
  // Only our immutable RAM volume may supply files to this kernel-only test.
  Handles = NULL;
  Count = 0;
#if defined(IOSDUO_INSTALLATION) && IOSDUO_INSTALLATION
  if (Display && !EFI_ERROR(UsbStartStatus)) {
#else
  if (Display && DiskCount == 0) {
#endif
    Status = gBS->LocateHandleBuffer(ByProtocol, &PayloadGuid, NULL, &Count, &Handles);
    if (!EFI_ERROR(Status) && Count == 1) {
      FailedAt = "LOADER PROTOCOL";
      ZeroMem(&Request, sizeof(Request));
      Request.Volume = Handles[0];
      Request.KernelPath = L"\\kernel.macho";
#if defined(IOSDUO_INSTALLATION_DATA) && IOSDUO_INSTALLATION_DATA
      EFI_GUID RootGuid = DUO1_RAM_ROOT_GUID;
      DUO1_RAM_ROOT *Root = NULL;
      FailedAt = "PACKED DATA BUFFER";
      Status = gBS->HandleProtocol(Handles[0], &RootGuid, (VOID **)&Root);
      if (!EFI_ERROR(Status) && (Root == NULL || Root->Data == NULL ||
          ((UINTN)Root->Data & EFI_PAGE_MASK) || !rp_packed_seed(Root->Data, Root->Size, NULL))) Status = EFI_COMPROMISED_DATA;
      if (!EFI_ERROR(Status)) {
        Request.Ramdisk = (VOID *)Root->Data;
        Request.RamdiskSize = Root->Size;
      }
#endif
#if defined(IOSDUO_RAMROOT) && IOSDUO_RAMROOT
      EFI_GUID RootGuid = DUO1_RAM_ROOT_GUID;
      DUO1_RAM_ROOT *Root = NULL;
      FailedAt = "RAM ROOT BUFFER";
      Status = gBS->HandleProtocol(Handles[0], &RootGuid, (VOID **)&Root);
      if (!EFI_ERROR(Status) && (Root == NULL || Root->Data == NULL ||
          ((UINTN)Root->Data & EFI_PAGE_MASK) || Root->Size < EFI_PAGE_SIZE ||
          Root->Size > 256 * 1024 * 1024 || (Root->Size & EFI_PAGE_MASK))) Status = EFI_COMPROMISED_DATA;
      if (!EFI_ERROR(Status)) {
        Request.Ramdisk = (VOID *)Root->Data;
        Request.RamdiskSize = Root->Size;
      }
#if defined(IOSDUO_FIRST_EXEC) && IOSDUO_FIRST_EXEC
#if defined(IOSDUO_RESTORE_LRCPC2) && IOSDUO_RESTORE_LRCPC2
      Request.BootArgs = L"-v cpus=1 rd=md0 bingrade=0x100000c:0x0000000c:0x80000000 zeta-cssc-compat=2 zeta-js-compat=2 duo-lrcpc2=2";
#else
      Request.BootArgs = L"-v cpus=1 rd=md0 bingrade=0x100000c:0x0000000c:0x80000000 zeta-cssc-compat=2 zeta-js-compat=2";
#endif
#else
      Request.BootArgs = L"-v cpus=1 rd=md0";
#endif
#else
#if defined(IOSDUO_INSTALLATION) && IOSDUO_INSTALLATION
#if defined(IOSDUO_EPSILON_UI) && IOSDUO_EPSILON_UI
      Request.BootArgs = IOSDUO_UI_BOOT_ARGS;
#elif defined(IOSDUO_INSTALLATION_ROOT) && IOSDUO_INSTALLATION_ROOT
      Request.BootArgs = L"cpus=1 serial=3 keepsyms=1 debug=0x14e duo1-epsilon=1 duo1-ufs-root=1 offline-mobile-graphics-load=1 offline-legacy-phase=4 offline-legacy-register=1 offline-legacy-gop=1 offline-legacy-validate=1";
#else
      Request.BootArgs = L"cpus=1 serial=3 keepsyms=1 debug=0x14e duo1-epsilon=1 duo1-ufs-firmware=1 offline-mobile-graphics-load=1 offline-legacy-phase=4 offline-legacy-register=1 offline-legacy-gop=1 offline-legacy-validate=1";
#endif
#elif defined(IOSDUO_STORAGE_READ) && IOSDUO_STORAGE_READ
      Request.BootArgs = L"-v cpus=1 duo1-ufs-readonly=1";
#elif defined(IOSDUO_STORAGE_INSPECT) && IOSDUO_STORAGE_INSPECT
      Request.BootArgs = L"-v cpus=1 duo1-ufs-inspect=1";
#else
      Request.BootArgs = L"-v cpus=1 sheng-platform-stage=5";
#endif
#endif
      FreePool(Handles);
      Handles = NULL;
      if (!EFI_ERROR(Status)) Status = gBS->LocateProtocol(&gUniXNULoaderProtocolGuid, NULL, (VOID **)&Loader);
      if (!EFI_ERROR(Status) && Loader->Revision == UNIXNU_LOADER_REVISION) {
        FailedAt = "KERNEL HANDOFF";
#if defined(IOSDUO_RAMROOT) && IOSDUO_RAMROOT
#if defined(IOSDUO_FIRST_EXEC) && IOSDUO_FIRST_EXEC
#if defined(IOSDUO_RESTORE_LOADER) && IOSDUO_RESTORE_LOADER
#if defined(IOSDUO_RESTORE_SERVICES) && IOSDUO_RESTORE_SERVICES
        DrawText(Display, 6, "RESTORE SERVICES DIAGNOSTIC");
#else
        DrawText(Display, 6, "RESTORE LOADER DIAGNOSTIC");
#endif
#else
        DrawText(Display, 6, "FIRST-EXEC DIAGNOSTIC");
#endif
#else
        DrawText(Display, 6, "STARTING XNU APFS ROOT");
#endif
#else
#if defined(IOSDUO_INSTALLATION) && IOSDUO_INSTALLATION
        DrawText(Display, 6, "DUO1 INSTALLATION HANDOFF");
#elif defined(IOSDUO_STORAGE_READ) && IOSDUO_STORAGE_READ
        DrawText(Display, 6, "DUO1 UFS READ ONLY TEST");
#elif defined(IOSDUO_STORAGE_INSPECT) && IOSDUO_STORAGE_INSPECT
        DrawText(Display, 6, "DUO1 UFS REGISTER INSPECTION");
#else
        DrawText(Display, 6, "STARTING XNU STAGE 5");
#endif
#endif
        AsciiSPrint(Line, sizeof(Line), "FB %016LX", Display->Mode->FrameBufferBase);
        DrawText(Display, 16, Line);
        AsciiSPrint(Line, sizeof(Line), "ROW BYTES %u", Display->Mode->Info->PixelsPerScanLine * 4);
        DrawText(Display, 17, Line);
        gBS->Stall(3000000);
        Status = Loader->Boot(Loader, &Request);
      } else if (!EFI_ERROR(Status)) Status = EFI_UNSUPPORTED;
    } else if (!EFI_ERROR(Status)) Status = EFI_COMPROMISED_DATA;
    if (Handles) FreePool(Handles);
    AsciiSPrint(Line, sizeof(Line), "LOAD ERROR %016LX", (UINT64)Status);
    DrawText(Display, 7, Line);
    DrawText(Display, 8, FailedAt);
    EFI_GUID ReportGuid = DUO1_RAM_REPORT_GUID;
    EFI_HOB_GUID_TYPE *Hob = GetFirstGuidHob(&ReportGuid);
    if (Hob && GET_GUID_HOB_DATA_SIZE(Hob) == sizeof(RP_REPORT)) {
      RP_REPORT Report;
      CopyMem(&Report, GET_GUID_HOB_DATA(Hob), sizeof(Report));
      AsciiSPrint(Line, sizeof(Line), "RAM CHECK %u RESERVED %u", Report.locate_status, Report.reserved);
      DrawText(Display, 9, Line);
      AsciiSPrint(Line, sizeof(Line), "FDT %016LX", Report.fdt_base);
      DrawText(Display, 10, Line);
      AsciiSPrint(Line, sizeof(Line), "INITRD %016LX", Report.initrd_base);
      DrawText(Display, 11, Line);
      AsciiSPrint(Line, sizeof(Line), "INITRD SIZE %08LX", Report.initrd_size);
      DrawText(Display, 12, Line);
      AsciiSPrint(Line, sizeof(Line), "RAM DXE %016LX", Report.dxe_status);
      DrawText(Display, 13, Line);
    } else DrawText(Display, 9, "NO RAM REPORT");
    DrawText(Display, 14, "AUTO RESET IN 60 SECONDS");
  }
  gBS->Stall(60000000);
#else
  gBS->Stall(15000000);
#endif
  ZeroMem(&Reset, sizeof(Reset));
  Reset.Arg0 = 0x84000009;
  ArmCallSmc(&Reset);
  for (;;) { __asm__ volatile("wfe"); }
}

EFI_STATUS EFIAPI DiagnosticsInitialize(IN EFI_HANDLE ImageHandle, IN EFI_SYSTEM_TABLE *SystemTable) {
  STATIC EFI_BDS_ARCH_PROTOCOL Bds = {DiagnosticBoot};
  EFI_HANDLE Handle = NULL;
  (VOID)ImageHandle;
  (VOID)SystemTable;
  return gBS->InstallProtocolInterface(&Handle, &gEfiBdsArchProtocolGuid, EFI_NATIVE_INTERFACE, &Bds);
}

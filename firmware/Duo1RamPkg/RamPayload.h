#ifndef DUO1_RAM_PAYLOAD_H
#define DUO1_RAM_PAYLOAD_H
#include <Uefi.h>
#include "RamPayloadCore.h"
#if defined(IOSDUO_INSTALLATION_DATA) && IOSDUO_INSTALLATION_DATA && \
    (!defined(IOSDUO_INSTALLATION) || !IOSDUO_INSTALLATION || !defined(IOSDUO_INSTALLATION_ROOT) || !IOSDUO_INSTALLATION_ROOT || defined(IOSDUO_RAMROOT))
#error Packed Data belongs only to the separate installation disk-root profile
#endif

#if defined(IOSDUO_INSTALLATION_DATA) && IOSDUO_INSTALLATION_DATA
#define DUO1_RAM_PAYLOAD_LIMIT RP_INSTALLATION_LIMIT
#define DUO1_RAM_FILE_COUNT 4
#elif defined(IOSDUO_RAMROOT) && IOSDUO_RAMROOT
#define DUO1_RAM_PAYLOAD_LIMIT RP_RAMROOT_LIMIT
#define DUO1_RAM_FILE_COUNT 4
#else
#define DUO1_RAM_PAYLOAD_LIMIT RP_DIAGNOSTIC_LIMIT
#define DUO1_RAM_FILE_COUNT 2
#endif

#define DUO1_RAM_PAYLOAD_GUID {0x7c034a48, 0x9b47, 0x480f, {0x92, 0x80, 0x5b, 0x8d, 0xa2, 0x34, 0x2d, 0x91}}
#define DUO1_RAM_REPORT_GUID {0x7c034a49, 0x9b47, 0x480f, {0x92, 0x80, 0x5b, 0x8d, 0xa2, 0x34, 0x2d, 0x91}}
#define DUO1_RAM_ROOT_GUID {0x7c034a4a, 0x9b47, 0x480f, {0x92, 0x80, 0x5b, 0x8d, 0xa2, 0x34, 0x2d, 0x91}}
#define DUO1_RAM_TIMING_GUID {0x7c034a4b, 0x9b47, 0x480f, {0x92, 0x80, 0x5b, 0x8d, 0xa2, 0x34, 0x2d, 0x91}}
typedef struct {
  UINT64 PrepareMs;
  UINT64 RelocateMs;
  UINT64 Sctlr;
} DUO1_RAM_TIMING;
typedef struct {
  CONST VOID *Data;
  UINTN Size;
} DUO1_RAM_ROOT;
STATIC_ASSERT(sizeof(RP_REPORT) == 48, "RAM report HOB ABI");
extern UINT64 gDuo1BootFdt;
VOID Duo1RamPayloadPrepare(VOID);
VOID Duo1RamPayloadPublish(VOID);
#endif

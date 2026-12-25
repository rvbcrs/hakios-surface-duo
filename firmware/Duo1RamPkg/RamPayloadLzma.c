#if (defined(IOSDUO_RESTORE_LOADER) && IOSDUO_RESTORE_LOADER) || (defined(IOSDUO_INSTALLATION) && IOSDUO_INSTALLATION) || \
    (defined(IOSDUO_DUET_PACKED) && IOSDUO_DUET_PACKED)
#include "RamPayloadLzma.h"
// RamPayloadCore already provides the standard ptrdiff_t through <stddef.h>.
#if defined(EFIAPI) && !defined(_PTRDIFF_T_DEFINED)
#define _PTRDIFF_T_DEFINED
#endif
// Staged byte-for-byte from the pinned EDK2 SDK by prepare_uefi.py.
#include "NativeLzma/LzmaDec.c"

typedef struct { ISzAlloc functions; uint8_t *next; size_t left; } RP_LZMA_ALLOCATOR;
static void *rp_lzma_alloc(ISzAllocPtr allocator, size_t size) {
  RP_LZMA_ALLOCATOR *state = (RP_LZMA_ALLOCATOR *)allocator;
  if (size > state->left || size > SIZE_MAX - 7) return NULL;
  size = (size + 7) & ~(size_t)7;
  if (size > state->left) return NULL;
  void *result = state->next;
  state->next += size;
  state->left -= size;
  return result;
}
static void rp_lzma_free(ISzAllocPtr allocator, void *address) { (void)allocator; (void)address; }
static int rp_lzma_disjoint(const void *a, size_t an, const void *b, size_t bn) {
  uintptr_t start = (uintptr_t)a, other = (uintptr_t)b;
  return start <= UINTPTR_MAX - an && other <= UINTPTR_MAX - bn &&
         (start + an <= other || other + bn <= start);
}

int rp_lzma_decode(const void *source, size_t size, void *destination, size_t capacity,
                   void *scratch, size_t scratch_size) {
  RP_LZMA info;
  if (!rp_lzma_info(source, size, &info) || !destination || capacity != info.raw_size ||
      !scratch || scratch_size != RP_LZMA_SCRATCH_SIZE || ((uintptr_t)scratch & 7) ||
      !rp_lzma_disjoint(source, size, destination, capacity) ||
      !rp_lzma_disjoint(source, size, scratch, scratch_size) ||
      !rp_lzma_disjoint(destination, capacity, scratch, scratch_size)) return 0;
  const Byte *stream = (const Byte *)source + RP_LZMA_HEADER_SIZE;
  SizeT decoded = capacity, consumed = (SizeT)info.compressed_size - 13;
  ELzmaStatus status;
  RP_LZMA_ALLOCATOR allocator = {{rp_lzma_alloc, rp_lzma_free}, scratch, scratch_size};
  SRes result = LzmaDecode(destination, &decoded, stream + 13, &consumed, stream, 5,
                          LZMA_FINISH_END, &status, &allocator.functions);
  return result == SZ_OK && status == LZMA_STATUS_FINISHED_WITH_MARK &&
         decoded == capacity && consumed == info.compressed_size - 13;
}
#endif

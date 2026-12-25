#ifndef DUO1_RAM_PAYLOAD_LZMA_H
#define DUO1_RAM_PAYLOAD_LZMA_H
#include "RamPayloadCore.h"

#define RP_LZMA_SCRATCH_SIZE 65536U
int rp_lzma_decode(const void *source, size_t size, void *destination, size_t capacity,
                   void *scratch, size_t scratch_size);
#endif

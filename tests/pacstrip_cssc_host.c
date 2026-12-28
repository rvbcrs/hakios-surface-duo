/* Runs what pacstrip puts in the place of CSSC, on this Mac, against what the instruction is to do
 * (tests/test_pacstrip_cssc.py makes words.s: a table of words, and for each the code between two calls of the macros). */
#include <stdint.h>
#include <stdio.h>
#include <string.h>

extern const struct { uint32_t word, keep; void (*run)(void); } words[];
extern const uint64_t nwords;
struct state { uint64_t x[31], nzcv, q31[2], sp; };   /* words.s knows the offsets */
struct state before, after;

static uint64_t want(uint32_t w)
{
	int is64 = w >> 31, bits = is64 ? 64 : 32;
	uint64_t mask = is64 ? ~0ull : 0xffffffffull, n = (w >> 5 & 31) == 31 ? 0 : before.x[w >> 5 & 31] & mask, m;
	int64_t sn = is64 ? (int64_t)n : (int32_t)n, sm;
	unsigned op;

	if ((w & 0x5fe00000) == 0x5ac00000 && (w >> 10 & 0x7ff) <= 8) {
		uint64_t r = 0;

		switch (w >> 10 & 0x3f) {
		case 6: while (r < (uint64_t)bits && !(n >> r & 1)) r++; return r;
		case 7: for (; n; n >>= 1) r += n & 1; return r;
		case 8: return (sn < 0 ? 0 - n : n) & mask;
		}
	}
	if ((w & 0x7ff00000) == 0x11c00000) {
		op = w >> 18 & 3;
		m = w >> 10 & 0xff;
		sm = op & 1 ? (int64_t)m : (int8_t)m;
		m = (uint64_t)sm & mask;
	} else {
		op = w >> 10 & 3;
		m = (w >> 16 & 31) == 31 ? 0 : before.x[w >> 16 & 31] & mask;
		sm = is64 ? (int64_t)m : (int32_t)m;
	}
	switch (op) {
	case 0: return sn > sm ? n : m;
	case 1: return n > m ? n : m;
	case 2: return sn < sm ? n : m;
	default: return n < m ? n : m;
	}
}

int main(void)
{
	static const uint64_t edge[] = { 0, 1, 2, 0x7f, 0x80, 0x81, 0xff, 0x100, 0x7fffffff, 0x80000000, 0xffffffff, 0xffffff80,
		0x100000000, 0x7fffffffffffffff, 0x8000000000000000, 0xffffffffffffffff, 0xffffffffffffff80, 0xffffffffffffff81 };
	uint64_t seed = 88172645463325252ull, runs = 0, bad = 0;

	for (uint64_t i = 0; i < nwords; i++)
		for (int round = 0; round < 40; round++) {
			uint32_t w = words[i].word, d = w & 31;

			for (int r = 0; r < 31; r++) {
				seed ^= seed << 13, seed ^= seed >> 7, seed ^= seed << 17;
				before.x[r] = seed >> 60 < 9 ? edge[(seed >> 20) % 18] : seed;
			}
			before.nzcv = seed >> 7 & 0xf0000000;
			before.q31[0] = seed * 3, before.q31[1] = seed * 5;
			words[i].run();
			runs++;
			int wrong = d != 31 && after.x[d] != want(w);
			for (uint32_t r = 0; r < 31; r++)
				wrong |= r != d && r != 18 && after.x[r] != before.x[r];     /* (x18 is macOS's) */
			wrong |= words[i].keep && after.nzcv != before.nzcv;
			wrong |= memcmp(after.q31, before.q31, 16) != 0 || after.sp != before.sp;
			if (wrong && bad++ < 10)
				printf("%08x keep %u: x%u %llx, not %llx; flags %llx, were %llx\n", w, words[i].keep, d,
				    d == 31 ? 0 : after.x[d], want(w), after.nzcv, before.nzcv);
		}
	printf("%llu words, %llu runs, %llu wrong\n", nwords, runs, bad);
	return bad != 0;
}

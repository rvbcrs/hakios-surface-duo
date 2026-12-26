// The rows of the display driver's scaling (vendor/patches/hakios: drivers/iokit/fb_scale.h) against the formula they
// replace, pixel for pixel; every source row ends at a page nobody may read. "time": how long a Duo frame takes with each.
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>
#include "fb_scale.h"

static uint32_t blend(uint32_t a, uint32_t b, uint32_t w)
{
	uint32_t rb = ((a & 0xff00ff) * (256 - w) + (b & 0xff00ff) * w) >> 8 & 0xff00ff;
	uint32_t ga = ((a >> 8 & 0xff00ff) * (256 - w) + (b >> 8 & 0xff00ff) * w) & 0xff00ff00;
	return rb | ga;
}

// the driver's sample_at() and the columns drawLayer() makes of it
static int64_t sample_at(int64_t i, int64_t in, int64_t out)
{
	int64_t at = ((2 * i + 1) * in - out) * 128 / out;
	return at < 0 ? 0 : at > (in - 1) * 256 ? (in - 1) * 256 : at;
}

static void columns(uint32_t *column, uint16_t *weights, uint32_t in, uint32_t out)
{
	for (uint32_t x = 0; x < out; x++) {
		int64_t at = sample_at(x, in, out);
		column[x] = (uint32_t)(at >> 8);
		weights[x] = (uint16_t)(column[x] + 1 < in ? at & 255 : 0);
	}
}

// n pixels that end where the readable memory does
static uint32_t *row(uint32_t n)
{
	size_t page = (size_t)getpagesize(), bytes = (n * 4 + page - 1) / page * page;
	uint8_t *p = mmap(NULL, bytes + page, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
	assert(p != MAP_FAILED && mprotect(p + bytes, page, PROT_NONE) == 0);
	uint32_t *r = (uint32_t *)(p + bytes) - n;
	for (uint32_t i = 0; i < n; i++) {
		r[i] = i % 7 == 0 ? 0xffffffff : i % 11 == 0 ? 0 : arc4random();
	}
	return r;
}

static void check(uint32_t in, uint32_t out)
{
	uint32_t *a = row(in), *b = row(in), *got = row(out), *column = row(out);
	uint16_t *weights = calloc(out, 2);

	for (uint32_t w = 0; w < 256; w++) {
		uint32_t *mixed = row(in);
		fb_mix_rows(mixed, a, b, w, in);
		for (uint32_t i = 0; i < in; i++) {
			assert(mixed[i] == blend(a[i], b[i], w));
		}
	}
	columns(column, weights, in, out);
	fb_scale_row(got, a, column, weights, out, in);
	for (uint32_t x = 0; x < out; x++) {
		uint32_t c = column[x], w = weights[x];
		assert(got[x] == (w == 0 ? a[c] : blend(a[c], a[c + 1], w)));
	}
}

static double ms(void)
{
	struct timespec t;
	clock_gettime(CLOCK_MONOTONIC, &t);
	return t.tv_sec * 1e3 + t.tv_nsec / 1e6;
}

int main(int argc, char **argv)
{
	// the Duo's inner picture and cover, one to one, smaller, and rows shorter than a vector
	static const uint32_t sizes[][2] = { { 1902, 2556 }, { 932, 1238 }, { 640, 640 }, { 1000, 333 }, { 1, 9 }, { 2, 3 }, { 3, 17 }, { 5, 4 } };

	if (argc > 1 && strcmp(argv[1], "time") == 0) {
		uint32_t *a = row(1902), *b = row(1902), *mixed = row(1902), *out = row(2556), *column = row(2556);
		uint16_t *weights = calloc(2556, 2);
		columns(column, weights, 1902, 2556);
		double t0 = ms();
		for (uint32_t y = 0; y < 1800; y++) {
			for (volatile uint32_t *m = mixed; m < mixed + 1902; m++) *m = blend(a[m - mixed], b[m - mixed], 1 + y % 255);
			for (uint32_t x = 0; x < 2556; x++) ((volatile uint32_t *)out)[x] = weights[x] == 0 ? mixed[column[x]] : blend(mixed[column[x]], mixed[column[x] + 1], weights[x]);
		}
		double t1 = ms();
		for (uint32_t y = 0; y < 1800; y++) {
			fb_mix_rows(mixed, a, b, 1 + y % 255, 1902);
			fb_scale_row(out, mixed, column, weights, 2556, 1902);
			__asm__ volatile ("" : : "r" (out) : "memory");
		}
		printf("a frame, one processor of this Mac: %.2f ms before, %.2f ms now\n", t1 - t0, ms() - t1);
		return 0;
	}
	for (size_t i = 0; i < sizeof(sizes) / sizeof(sizes[0]); i++) {
		check(sizes[i][0], sizes[i][1]);
	}
	return 0;
}

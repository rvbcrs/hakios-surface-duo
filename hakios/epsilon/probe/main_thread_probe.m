/*
 * DIAGNOSTIC, not for a normal run: what a program's main thread does in the turns of its run loop that take longer than
 * half a refresh. A thread of ours looks every millisecond where the main thread is, from 3 ms into a turn on; a turn of
 * 8 ms or more is said on the console with those looks ("app: turn at US took US cpu US on core N"; "app: ADDRESS ...":
 * the program counter and the callers). Every turn and every place a scroll view is put at is said too, a hundredth of a
 * second or so later ("app: t BEGAN TOOK CORE", "app: s AT X Y", hundredths of a point): a refresh without a frame is
 * the app's fault only if the view had moved. tools/hakios_ram.py --probe-sb DYLIB --probe-target Preferences.
 */
#include <CoreFoundation/CoreFoundation.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <CoreGraphics/CGGeometry.h>
#include <mach-o/dyld.h>
#include <mach/mach.h>
#include <mach/mach_time.h>
#include <pthread.h>
#include <pthread/qos.h>
#include <objc/runtime.h>
#include <ptrauth.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#define LOOKS   48
#define DEEP    24

static mach_port_t main_thread;
static volatile uint64_t turn_began;                    /* us; 0: the main thread waits */
static uint64_t looks[LOOKS][DEEP];
static volatile unsigned count;
static uint64_t cpu_began, slide;
static int console = -1;

static struct said { uint64_t at; int32_t a, b; char kind; } said[1024];      /* written by the main thread alone */
static _Atomic unsigned said_n;
static void (*set_bounds)(id, SEL, CGRect);

static void say(char kind, uint64_t at, int32_t a, int32_t b)
{
	const unsigned n = said_n;

	said[n % 1024] = (struct said){ at, a, b, kind };
	said_n = n + 1;
}

static uint64_t now_us(void)
{
	static mach_timebase_info_data_t base;

	if (base.denom == 0) mach_timebase_info(&base);
	return mach_absolute_time() * base.numer / base.denom / 1000;
}

static void bounds(id self, SEL cmd, CGRect r)
{
	if (pthread_main_np()) say('s', now_us(), (int32_t)(r.origin.x * 100), (int32_t)(r.origin.y * 100));
	set_bounds(self, cmd, r);
}

static void *watch(void *unused)
{
	unsigned done = 0;

	(void)unused;
	pthread_set_qos_class_self_np(QOS_CLASS_USER_INTERACTIVE, 0);
	for (;;) {
		uint64_t began;

		usleep(1000);
		if (said_n - done >= 8) {
			char line[600];
			size_t at = (size_t)snprintf(line, sizeof(line), "app|");

			for (int i = 0; i < 8; i++, done++) {
				const struct said e = said[done % 1024];

				at += (size_t)snprintf(line + at, sizeof(line) - at, " %c %llu %d %d;", e.kind, e.at, e.a, e.b);
			}
			dprintf(console, "%s\n", line);
		}
		began = turn_began;
		if (began == 0 || now_us() - began < 3000 || count >= LOOKS || thread_suspend(main_thread) != KERN_SUCCESS) continue;
		arm_thread_state64_t st;
		mach_msg_type_number_t n = ARM_THREAD_STATE64_COUNT;

		if (turn_began == began && thread_get_state(main_thread, ARM_THREAD_STATE64, (thread_state_t)&st, &n) == KERN_SUCCESS) {
			uint64_t *k = looks[count], fp = __darwin_arm_thread_state64_get_fp(st);
			int d = 0;

			k[d++] = __darwin_arm_thread_state64_get_pc(st);
			k[d++] = __darwin_arm_thread_state64_get_lr(st) & 0x7fffffffffull;
			for (; d < DEEP && fp != 0 && (fp & 7) == 0; d++) {
				const uint64_t *f = (const uint64_t *)fp;

				k[d] = f[1] & 0x7fffffffffull;
				fp = f[0];
			}
			for (; d < DEEP; d++) k[d] = 0;
			count++;
		}
		thread_resume(main_thread);
	}
	return NULL;
}

static void turn(CFRunLoopObserverRef observer, CFRunLoopActivity what, void *unused)
{
	(void)observer, (void)unused;
	if (what != kCFRunLoopBeforeWaiting) {
		if (turn_began == 0) {
			count = 0;
			cpu_began = clock_gettime_nsec_np(CLOCK_THREAD_CPUTIME_ID);
			turn_began = now_us();
		}
		return;
	}
	const uint64_t began = turn_began, took = began ? now_us() - began : 0;

	size_t core = 0;
	char line[600];

	turn_began = 0;
	pthread_cpu_number_np(&core);
	if (began != 0) say('t', began, (int32_t)took, (int32_t)core);
	if (took < 8000) return;
	dprintf(console, "app: turn at %llu took %llu us cpu %llu on core %zu, %u looks, slide %#llx\n", began, took,
	    (clock_gettime_nsec_np(CLOCK_THREAD_CPUTIME_ID) - cpu_began) / 1000, core, count, slide);
	for (unsigned i = 0; i < count; i++) {
		size_t at = (size_t)snprintf(line, sizeof(line), "app:");

		for (int d = 0; d < DEEP && looks[i][d] != 0; d++) {
			at += (size_t)snprintf(line + at, sizeof(line) - at, " %llx", looks[i][d]);
		}
		dprintf(console, "%s\n", line);
	}
}

__attribute__((constructor)) static void start(void)
{
	pthread_t t;
	Dl_info me;

	console = open("/dev/console", O_WRONLY | O_NOCTTY);
	main_thread = pthread_mach_thread_np(pthread_self());
	if (dladdr(ptrauth_strip((void *)CFRunLoopGetMain, ptrauth_key_function_pointer), &me)) {
		for (uint32_t i = 0; i < _dyld_image_count(); i++) {
			if ((const void *)_dyld_get_image_header(i) == me.dli_fbase) slide = (uint64_t)_dyld_get_image_vmaddr_slide(i);
		}
	}
	/* (the last of all observers before the wait: CoreAnimation commits in one of order 2000000) */
	CFRunLoopAddObserver(CFRunLoopGetMain(), CFRunLoopObserverCreate(NULL, kCFRunLoopAfterWaiting, true, -4000000, turn, NULL),
	    kCFRunLoopCommonModes);
	CFRunLoopAddObserver(CFRunLoopGetMain(), CFRunLoopObserverCreate(NULL, kCFRunLoopBeforeWaiting, true, 4000000, turn, NULL),
	    kCFRunLoopCommonModes);
	Method m = class_getInstanceMethod(objc_getClass("UIScrollView"), sel_registerName("setBounds:"));

	if (m != NULL) set_bounds = (void (*)(id, SEL, CGRect))method_setImplementation(m, (IMP)bounds);
	pthread_create(&t, NULL, watch, NULL);
	dprintf(console, "app: the main thread of %s is watched\n", getprogname());
}

/*
 * DIAGNOSTIC, not for a normal run: what SpringBoard decides its screen type from (SpringBoardHome's
 * SBHScreenTypeForScreen, iOS 27.2): BSPlatform's deviceClass and homeButtonType, the screen's traits
 * UITraitArtworkSubtype and UITraitDisplayCornerRadius, its display configuration's bounds and pointScale,
 * and the type it came to (sbh_screenType: 31 the Duo's cover, 32 its inner screen). One console line,
 * 20 s after SpringBoard has loaded it. Built and put in the payload's /hakios by tools/hakios_ram.py --probe-sb.
 */
#import <UIKit/UIKit.h>
#include <CoreFoundation/CoreFoundation.h>
#include <CoreGraphics/CGGeometry.h>
#include <dispatch/dispatch.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <objc/message.h>
#include <objc/runtime.h>
#include <stdio.h>
#include <unistd.h>

extern CFTypeRef MGCopyAnswer(CFStringRef key);

static id send(id to, const char *sel) { return ((id (*)(id, SEL))objc_msgSend)(to, sel_registerName(sel)); }
static long sendl(id to, const char *sel) { return ((long (*)(id, SEL))objc_msgSend)(to, sel_registerName(sel)); }
static double sendd(id to, const char *sel) { return ((double (*)(id, SEL))objc_msgSend)(to, sel_registerName(sel)); }
static CGRect sendr(id to, const char *sel) { return ((CGRect (*)(id, SEL))objc_msgSend)(to, sel_registerName(sel)); }

static long mg_long(const char *key)
{
	CFStringRef name = CFStringCreateWithCString(NULL, key, kCFStringEncodingUTF8);
	CFTypeRef value = MGCopyAnswer(name);
	long result = -1;

	if (value != NULL && CFGetTypeID(value) == CFNumberGetTypeID()) {
		CFNumberGetValue(value, kCFNumberLongType, &result);
	}
	if (value != NULL) {
		CFRelease(value);
	}
	CFRelease(name);
	return result;
}

static void probe(void)
{
	char line[1024];
	id platform = send((id)objc_getClass("BSPlatform"), "sharedInstance");
	id screen = send((id)objc_getClass("UIScreen"), "mainScreen");
	id traits = send(screen, "traitCollection");
	id configuration = send(screen, "displayConfiguration");
	CGRect bounds = sendr(configuration, "bounds"), reference = sendr(screen, "_referenceBounds");
	long subtype = ((long (*)(id, SEL, id))objc_msgSend)(traits, sel_registerName("valueForNSIntegerTrait:"),
	    (id)objc_getClass("UITraitArtworkSubtype"));
	double corner = ((double (*)(id, SEL, id))objc_msgSend)(traits, sel_registerName("valueForCGFloatTrait:"),
	    (id)objc_getClass("UITraitDisplayCornerRadius"));
	long (*for_device)(void) = (long (*)(void))dlsym(RTLD_DEFAULT, "SBHScreenTypeForCurrentDevice");
	int n = snprintf(line, sizeof(line),
	    "duo-probe: deviceClass %ld homeButtonType %ld artworkSubtype %ld cornerRadius %g bounds %gx%g pointScale %g "
	    "referenceBounds %gx%g scale %g | MG ArtworkDeviceSubType %ld main-screen %ldx%ld | sbh_screenType %ld "
	    "SBHScreenTypeForCurrentDevice %ld\n",
	    sendl(platform, "deviceClass"), sendl(platform, "homeButtonType"), subtype, corner,
	    bounds.size.width, bounds.size.height, sendd(configuration, "pointScale"),
	    reference.size.width, reference.size.height, sendd(screen, "scale"),
	    mg_long("ArtworkDeviceSubType"), mg_long("main-screen-width"), mg_long("main-screen-height"),
	    sendl(screen, "sbh_screenType"), for_device ? for_device() : -1L);
	int fd = open("/dev/console", O_WRONLY | O_NOCTTY);

	write(fd >= 0 ? fd : 2, line, (size_t)(n < (int)sizeof(line) ? n : (int)sizeof(line) - 1));
	/* EXPERIMENT: Apple's picture of the unfolded iPhone Duo has the dock upright on the right. This system (the
	 * iPhone 11's 27.2) never moves the dock itself, but SpringBoardHome still has the parts: a dock edge, and a dock
	 * list that stands upright when it has more than one row (-[SBDockIconListView isVertical]). Use them. */
	id manager = send(send((id)objc_getClass("SBIconController"), "sharedInstance"), "iconManager");
	id controller = send(manager, "rootFolderController");
	SEL configuration_of = sel_registerName("layoutConfiguration");

	for (int pass = 0; pass < 2; pass++) {
		id lists[2] = { send(controller, "dockListView"), send(controller, "currentIconListView") };

		n = snprintf(line, sizeof(line), "duo-probe: %s: dock edge %ld upright %ld", pass ? "after" : "before",
		    sendl(controller, "dockEdge"), sendl(send(controller, "dockListView"), "isVertical") & 1);
		for (int i = 0; i < 2 && n < (int)sizeof(line); i++) {
			id layout = send(lists[i], "layout");
			id grid = ((bool (*)(id, SEL, SEL))objc_msgSend)(layout, sel_registerName("respondsToSelector:"),
			    configuration_of) ? send(layout, "layoutConfiguration") : NULL;

			n += snprintf(line + n, sizeof(line) - (size_t)n,
			    " | %s %s now %ldx%ld upright %ldx%ld wide %ldx%ld", i ? "page" : "dock",
			    lists[i] ? object_getClassName(lists[i]) : "none",
			    sendl(lists[i], "iconColumnsForCurrentOrientation") & 0xffff,
			    sendl(lists[i], "iconRowsForCurrentOrientation") & 0xffff,
			    sendl(grid, "numberOfPortraitColumns") & 0xffff, sendl(grid, "numberOfPortraitRows") & 0xffff,
			    sendl(grid, "numberOfLandscapeColumns") & 0xffff, sendl(grid, "numberOfLandscapeRows") & 0xffff);
		}
		if (n < (int)sizeof(line) - 1) {
			line[n++] = '\n';
		}
		write(fd >= 0 ? fd : 2, line, (size_t)(n < (int)sizeof(line) ? n : (int)sizeof(line) - 1));
		if (pass == 0) {
			void (*set)(id, SEL, long) = (void (*)(id, SEL, long))objc_msgSend;
			id view = send(controller, "rootFolderView");

			id dock = lists[0], grid = send(send(dock, "layout"), "layoutConfiguration");

			set(controller, sel_registerName("setDockEdge:"), 8);		/* UIRectEdgeRight */
			set(send(view, "dockView"), sel_registerName("setDockEdge:"), 8);	/* (its own: lays the list out) */
			/* the dock's own list in a landscape orientation, its landscape grid one column of four: upright
			 * (-[SBDockIconListView isVertical]); the pages keep theirs */
			set(grid, sel_registerName("setNumberOfLandscapeColumns:"), 1);
			set(grid, sel_registerName("setNumberOfLandscapeRows:"), 4);
			set(dock, sel_registerName("setOrientation:"), 3);
			send(dock, "setIconsNeedLayout");
			send(view, "setNeedsLayout");
			send(send(view, "dockView"), "setNeedsLayout");
			send(view, "layoutIfNeeded");
			send(dock, "layoutIconsNow");
			/* past the lock screen without a finger, for a picture of the home screen through the loader */
			id lock = send((id)objc_getClass("SBLockScreenManager"), "sharedInstanceForMainDisplay");
			long locked = sendl(lock, "isUILocked") & 1;

			send(lock, "lockScreenViewControllerRequestsUnlock");
			dprintf(fd >= 0 ? fd : 2, "duo-probe: step: locked %ld, asked to unlock: %ld\n", locked,
			    sendl(lock, "isUILocked") & 1);
		}
	}
	if (fd >= 0) {
		close(fd);
	}
}

@interface UIWindow (DuoProbe)
+ (NSArray<UIWindow *> *)allWindowsIncludingInternalWindows:(BOOL)internal onlyVisibleWindows:(BOOL)visible;
@end

/* SpringBoard's own windows, drawn by Core Animation in software at two thirds of a point a pixel, as base64 JPEG
 * lines in the console log: the layout, without the wallpaper and the glass (the render server's own capture,
 * _UICreateScreenUIImage, is black here, and the OpenDuet loader reads no memory while a system runs).
 * On the host: grep '^duo-shot ' | cut -d' ' -f3 | tr -d '\n' | base64 -d > shot.jpg */
__attribute__((unused)) static void shot(void)
{
	CGSize size = CGSizeMake(634, 446);
	int fd = open("/dev/console", O_WRONLY | O_NOCTTY);
	char line[160];
	NSArray<UIWindow *> *windows = [[UIWindow allWindowsIncludingInternalWindows:YES onlyVisibleWindows:YES]
	    sortedArrayUsingComparator:^NSComparisonResult(UIWindow *a, UIWindow *b) {
		return a.windowLevel < b.windowLevel ? NSOrderedAscending : a.windowLevel > b.windowLevel;
	}];

	UIGraphicsBeginImageContextWithOptions(size, YES, 1);
	[[UIColor colorWithWhite:0.35 alpha:1] setFill];
	UIRectFill((CGRect){ CGPointZero, size });
	CGContextScaleCTM(UIGraphicsGetCurrentContext(), 2.0 / 3, 2.0 / 3);
	for (UIWindow *window in windows) {
		dprintf(fd >= 0 ? fd : 2, "duo-shot-window %s level %g %gx%g\n", object_getClassName(window),
		    window.windowLevel, window.bounds.size.width, window.bounds.size.height);
		if (window.windowLevel < 1000) {	/* under the lock screen: the home screen whether locked or not */
			[window.layer renderInContext:UIGraphicsGetCurrentContext()];
		}
	}
	NSString *text = [UIImageJPEGRepresentation(UIGraphicsGetImageFromCurrentImageContext(), 0.5)
	    base64EncodedStringWithOptions:0];
	UIGraphicsEndImageContext();
	for (NSUInteger at = 0, row = 0; at < text.length; at += 100, row++) {
		int n = snprintf(line, sizeof(line), "duo-shot %lu %s\n", (unsigned long)row,
		    [text substringWithRange:NSMakeRange(at, MIN(100, text.length - at))].UTF8String);

		write(fd >= 0 ? fd : 2, line, (size_t)n);
		usleep(2000);		/* (the console is a slow reader) */
	}
	dprintf(fd >= 0 ? fd : 2, "duo-shot-end %lu characters\n", (unsigned long)text.length);
	if (fd >= 0) {
		close(fd);
	}
}

/* -[SBDockView layoutSubviews] places its list for a dock at the bottom, whatever its edge: on the right edge the list
 * came 297 points low (2026-12-19). Its own layout of the icons is right (one column, centred), only its place is not. */
static IMP dock_layout_original;

static void dock_layout(UIView *dock, SEL selector)
{
	((void (*)(id, SEL))dock_layout_original)(dock, selector);
	if (sendl(dock, "dockEdge") == 8) {
		UIView *list = send(dock, "dockListView");

		list.frame = dock.bounds;
	}
}

/* Where the home screen's parts are, in the window's points: the dock, its icons, the page's icons (a picture of the
 * layout that needs no capture) */
static void frames(void)
{
	id controller = send(send(send((id)objc_getClass("SBIconController"), "sharedInstance"), "iconManager"),
	    "rootFolderController");
	UIView *root = send(controller, "rootFolderView");
	UIView *lists[3] = { send(root, "dockView"), send(controller, "dockListView"), send(controller, "currentIconListView") };
	const char *names[3] = { "dock", "dock-list", "page" };
	int fd = open("/dev/console", O_WRONLY | O_NOCTTY);

	dprintf(fd >= 0 ? fd : 2, "duo-frames: root %s\n", NSStringFromCGRect([root convertRect:root.bounds toView:nil]).UTF8String);
	for (int i = 0; i < 3; i++) {
		NSMutableString *icons = [NSMutableString string];

		for (UIView *view in lists[i].subviews) {
			if ([view isKindOfClass:objc_getClass("SBIconView")]) {
				CGRect r = [view convertRect:view.bounds toView:nil];
				[icons appendFormat:@" (%.0f,%.0f)", CGRectGetMidX(r), CGRectGetMidY(r)];
			}
		}
		dprintf(fd >= 0 ? fd : 2, "duo-frames: %s %s %s icons%s\n", names[i], object_getClassName(lists[i]),
		    NSStringFromCGRect([lists[i] convertRect:lists[i].bounds toView:nil]).UTF8String, icons.UTF8String);
	}
	if (fd >= 0) {
		close(fd);
	}
}

__attribute__((constructor)) static void start(void)
{
	Method layout = class_getInstanceMethod(objc_getClass("SBDockView"), sel_registerName("layoutSubviews"));

	if (layout != NULL) {
		dock_layout_original = method_setImplementation(layout, (IMP)dock_layout);
	}
	dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 20 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{ probe(); });
	dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 40 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{ frames(); });
}

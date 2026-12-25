/*
 * DIAGNOSTIC: where the landscape orientation stops on its way to SpringBoard (Surface Duo, iPhone Duo 27.2).
 *
 * With boot-args fbrotation=90 orientation=3, iOS lays out the portrait-native 669x951 inner screen, turned by Core
 * Animation onto the landscape panels, and backboardd's library sends "landscape left" as the device's orientation.
 * SpringBoard still drew its portrait layout (2026-12-20). This library, loaded into SpringBoard through
 * tools/hakios_ram.py --probe-sb, logs at 30, 60 and 90 s:
 *   the device orientation UIKit has, SpringBoard's interface orientation, the main screen's bounds, and whether the
 *   home screen controller is in the vertical-dock style (the iPhone Duo's landscape layout);
 * and at 100 s gives SpringBoard's pose provider landscape left (-[SBFDevicePoseProvider
 * accelerometer:didChangeDeviceOrientation:]), then logs again at 110 s.
 * Lines start with "orient-probe:", on /dev/console. Nothing is written anywhere else.
 */
#import <UIKit/UIKit.h>
#import <objc/message.h>
#import <objc/runtime.h>
#include <dispatch/dispatch.h>
#include <fcntl.h>
#include <stdarg.h>
#include <unistd.h>
#include <dlfcn.h>
#ifndef HINGE_STATE
#define HINGE_STATE 1
#endif
#ifndef POSE
#define POSE 2  /* the device orientation given: 2 portrait upside down, the inner screen (display-rotation 270) then landscape */
#endif
typedef unsigned int io_object_t;
extern io_object_t IORegistryEntryFromPath(unsigned int, const char *);
extern int IORegistryEntryCreateCFProperties(io_object_t, CFMutableDictionaryRef *, CFAllocatorRef, unsigned int);
extern int IORegistryEntryGetChildIterator(io_object_t, const char *, io_object_t *);
extern io_object_t IOIteratorNext(io_object_t);
extern int IORegistryEntryGetName(io_object_t, char *);
extern int IOObjectRelease(io_object_t);

/* the loader's log hears /dev/console, not NSLog */
static void say(const char *format, ...)
{
	char line[768];
	va_list ap;
	int fd = open("/dev/console", O_WRONLY | O_NOCTTY);

	va_start(ap, format);
	vsnprintf(line, sizeof(line), format, ap);
	va_end(ap);
	dprintf(fd >= 0 ? fd : 2, "orient-probe: %s\n", line);
	if (fd >= 0) {
		close(fd);
	}
}

static id send(id to, const char *sel) { return ((id (*)(id, SEL))objc_msgSend)(to, sel_registerName(sel)); }
static long sendl(id to, const char *sel)
{
	return to && [to respondsToSelector:sel_registerName(sel)] ? ((long (*)(id, SEL))objc_msgSend)(to, sel_registerName(sel)) : -99;
}


/* where the orientation goes after the pose provider: three methods of SpringBoard's, each logged and passed on */
static IMP pose_updated_original, pipeline_update_original, interface_changed_original;
static id pipeline;     /* the embedded display's pipeline manager, as its update saw it */

/* the poses are 0x288-byte structures, passed by address; their first word is the device orientation */
static void pose_updated(id self, SEL sel, id provider, const long *from, const long *to)
{
	say("SpringBoard: pose %ld -> %ld (hinge-ish words %#lx %#lx)", from ? from[0] : -1, to ? to[0] : -1,
	    to ? (unsigned long)to[1] : 0, to ? (unsigned long)to[2] : 0);
	((void (*)(id, SEL, id, const long *, const long *))pose_updated_original)(self, sel, provider, from, to);
}

static void pipeline_update(id self, SEL sel, BOOL animated, id reason)
{
	pipeline = self;
	say("pipeline: update the device orientation (%s); arbitrated %ld, last non-flat %ld", reason ? [[reason description] UTF8String] : "no reason",
	    sendl(self, "systemArbitratedDeviceOrientation"), sendl(self, "lastNonFlatDeviceOrientation"));
	((void (*)(id, SEL, BOOL, id))pipeline_update_original)(self, sel, animated, reason);
}

static long noted_orientation;
static id noted_scene;
static void interface_changed(id self, SEL sel, long orientation, id scene, double duration, BOOL force, id message)
{
	noted_orientation = orientation;
	[noted_scene release];
	noted_scene = [scene retain];
	say("SpringBoard: the pipeline changed the interface orientation to %ld (%s)", orientation,
	    message ? [[message description] UTF8String] : "");
	((void (*)(id, SEL, long, id, double, BOOL, id))interface_changed_original)(self, sel, orientation, scene, duration, force, message);
}

/* the home screen turns with UIKit only if its controller says rotation is supported: an iPad's or a Mac's, or the
 * window scene's surface type 2, the iPhone Duo's inner screen (-[SBHomeScreenController init...]); logged, not changed */
static IMP rotation_supported_original;
static BOOL rotation_supported(id self, SEL sel)
{
	BOOL own = ((BOOL (*)(id, SEL))rotation_supported_original)(self, sel);
	static int said;
	if (!said++) {
		say("home screen controller: rotation supported %d", own);
	}
	return own;
}

static IMP mode_changed_original, set_active_original, status_bar_original;
static void status_bar_set(id self, SEL sel, long orientation, BOOL animated, id message)
{
	say("SpringBoard: status bar orientation set to %ld (%s)", orientation, message ? [[message description] UTF8String] : "");
	((void (*)(id, SEL, long, BOOL, id))status_bar_original)(self, sel, orientation, animated, message);
}
static void mode_changed(id self, SEL sel, id context, id locks)
{
	say("content mode coordinator: mode changed, %s", context ? [[[context description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "] UTF8String] : "no context");
	((void (*)(id, SEL, id, id))mode_changed_original)(self, sel, context, locks);
}
static void set_active(id self, SEL sel, id scene)
{
	say("content mode coordinator: active window scene %s %p", scene ? object_getClassName(scene) : "none", scene);
	((void (*)(id, SEL, id))set_active_original)(self, sel, scene);
}

static IMP hook(const char *cls, const char *sel, IMP with)
{
	Method m = class_getInstanceMethod(objc_getClass(cls), sel_registerName(sel));
	say("hook -[%s %s]: %s", cls, sel, m ? "ok" : "no such method");
	return m ? method_setImplementation(m, with) : NULL;
}

/*
 * A magic pose as CoreMotion's CMMagicPoseEvent gives it: what the block of SBFDevicePoseProvider that takes one into
 * the pose (SpringBoardFoundation 0x1bb424290 in 24B91020) reads of it. Orientation 3 landscape left, hinge 3 open flat,
 * tabletop 0 ambiguous (SBFStringForCMMagicPose*Type: "Ll", "OF", "Amb").
 */
@interface HakiosMagicPose : NSObject
@end
@implementation HakiosMagicPose
- (long)deviceOrientation { return POSE; }
- (long)deviceOrientation0 { return POSE; }     /* per surface: the block asks for 0 and 1 too */
- (long)deviceOrientation1 { return POSE; }
- (long)hingeState { return 3; }
- (long)tabletopPose { return 0; }
- (BOOL)progressValid { return NO; }
- (double)progressValue { return 0; }
- (long)fromHingeState { return 3; }
- (long)toHingeState { return 3; }
@end

/* CoreMotion's hinge angle as -[SBFDevicePoseProvider _handleAngle:] reads it (24B91020): 180 degrees, open flat */
@interface HakiosHingeAngle : NSObject
@end
@implementation HakiosHingeAngle
- (BOOL)sbf_isSynthetic { return NO; }
- (BOOL)isAngleValid { return YES; }
- (long)state { return HINGE_STATE; }
- (BOOL)isVelocityValid { return NO; }
- (float)angleDegrees { return 180; }
- (float)mechanicalAngleDegrees { return 180; }
- (float)velocityDegreesPerSeconds { return 0; }
- (float)progress { return 1; }
@end

#define POSE_CURRENT_POSE_AT    0x1bb424e14UL   /* -[SBFDevicePoseProvider currentPose], unslid (24B91020) */
#define POSE_MAGIC_BLOCK_AT     0x1bb424290UL   /* the block that takes a magic pose into the pose, unslid */

/* What CoreMotion's magic-pose handler does with an event: the same block, the event its one capture, given to
 * -_updateDevicePoseBoxForReason:usingBlock:. A block of ours with one object captured has the event where Apple's
 * has it (+0x20); its function is made Apple's (no pointer authentication on this system). */
static void give_magic_pose(id poses)
{
	Method current = class_getInstanceMethod(object_getClass(poses), sel_registerName("currentPose"));
	SEL update = sel_registerName("_updateDevicePoseBoxForReason:usingBlock:");
	if (current == NULL || ![poses respondsToSelector:update]) {
		say("no pose box to give a magic pose to");
		return;
	}
	uintptr_t slide = (uintptr_t)method_getImplementation(current) - POSE_CURRENT_POSE_AT;
	id event = [[HakiosMagicPose alloc] init];
	void (^block)(void) = ^{ (void)event; };
	struct { void *isa; int flags, reserved; void *invoke; void *descriptor; id captured; } *literal = (void *)block;
	if (literal->captured != event) {
		say("the block's layout is not as expected: no magic pose given");
		return;
	}
	literal->invoke = (void *)(POSE_MAGIC_BLOCK_AT + slide);
	((void (*)(id, SEL, id, id))objc_msgSend)(poses, update, @"hakios: magic pose", block);
	say("gave the pose provider a magic pose: landscape left, open flat (slide %#lx)", (unsigned long)slide);
}

/* the ivar of an object at a byte offset, by the runtime's list (names are not in the symbols) */
static Ivar ivar_at(id object, ptrdiff_t offset)
{
	unsigned count = 0;
	Ivar found = NULL, *ivars = class_copyIvarList(object_getClass(object), &count);
	for (unsigned i = 0; i < count; i++) {
		if (ivar_getOffset(ivars[i]) == offset) {
			found = ivars[i];
		}
	}
	free(ivars);
	return found;
}

/* SpringBoard took no note of the pipeline's interface orientation while the window scene was not yet the content mode
 * coordinator's primary (-_notePipelineManagerChangedInterfaceOrientation:...): given again once it is */
static void replay_interface_orientation(int tries)
{
	id app = [UIApplication sharedApplication];
	id coord = [app respondsToSelector:sel_registerName("displayContentModeCoordinator")] ? send(app, "displayContentModeCoordinator") : nil;
	id primary = coord ? send(coord, "primaryWindowScene") : nil;
	if (noted_scene == nil || primary != noted_scene) {
		if (tries > 0) {
			dispatch_after(dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC), dispatch_get_main_queue(), ^{ replay_interface_orientation(tries - 1); });
		} else {
			say("start: the noted window scene %p never became primary (%p)", noted_scene, primary);
		}
		return;
	}
	say("start: the interface orientation %ld given again for the primary window scene", noted_orientation);
	((void (*)(id, SEL, long, id, double, BOOL, id))interface_changed_original)(app,
	    sel_registerName("_notePipelineManagerChangedInterfaceOrientation:onWindowScene:duration:force:logMessage:"),
	    noted_orientation, noted_scene, 0, YES, @"hakios: the window scene became primary");
}

static IMP set_status_bar_original;

/* -[SBStatusBarWindow setStatusBar:] gives the window its rotating root view controller only when
 * -_sbStatusBarWindowShouldRotate (on a phone: the window scene's sbhScreenType is 0x20) holds at that moment */
static void set_status_bar(id self, SEL _cmd, id bar)
{
	id scene = [self respondsToSelector:sel_registerName("_sbWindowScene")] ? send(self, "_sbWindowScene") : nil;
	say("status bar window %p gets status bar %p: window scene %p, its screen type %ld, should rotate %ld", self, bar, scene,
	    sendl(scene, "sbhScreenType"), sendl(self, "_sbStatusBarWindowShouldRotate"));
	((void (*)(id, SEL, id))set_status_bar_original)(self, _cmd, bar);
	id root = [(UIWindow *)self rootViewController];
	say("status bar window %p: root view controller %s", self, root ? object_getClassName(root) : "none");
}

static IMP start_resolving_original;
static void start_resolving(id self, SEL sel, id display)
{
	((void (*)(id, SEL, id))start_resolving_original)(self, sel, display);
	Ivar ready = ivar_at(self, 0x40);
	BOOL *flag = ready ? (BOOL *)((char *)self + ivar_getOffset(ready)) : NULL;
	say("start: resolver started on a display of surface type %ld; ready %d", sendl(display, "surfaceType"), flag ? *flag : -1);
	if (flag && !*flag && sendl(display, "surfaceType") == 2) {
		Ivar pv = ivar_at(self, 0x30);
		id poses = pv ? object_getIvar(self, pv) : nil;
		say("start: the resolver's pose provider %s %p", poses ? object_getClassName(poses) : "-", poses);
		if ([poses respondsToSelector:sel_registerName("_handleAngle:")]) {
			((void (*)(id, SEL, id))objc_msgSend)(poses, sel_registerName("_handleAngle:"), [[HakiosHingeAngle alloc] init]);
			say("start: gave it a hinge angle of 180 degrees (state %d)", HINGE_STATE);
		}
		*flag = YES;
		send(self, "_updateResolvedContentModesForDisplays");
		say("start: resolver made ready for the lone inner display");
		replay_interface_orientation(10);
	}
}

static void report(const char *when)
{
	UIScreen *screen = [UIScreen mainScreen];
	CGRect b = screen.bounds, n = screen.nativeBounds;
	id app = [UIApplication sharedApplication];
	id home = nil;
	Class c = objc_getClass("SBHomeScreenController");
	/* the instance hangs off the icon controller in 27: look it up the cheap way, through SBIconController's own */
	id icons = objc_getClass("SBIconController") ? send((id)objc_getClass("SBIconController"), "sharedInstance") : nil;
	if (icons && [icons respondsToSelector:sel_registerName("homeScreenController")]) {
		home = send(icons, "homeScreenController");
	}
	say("%s: device %ld, interface %ld (active %ld), screen %.0fx%.0f native %.0fx%.0f scale %.1f, sbh_screenType %ld, "
	    "home %s vertical-dock supported %ld style %ld",
	    when, (long)[[UIDevice currentDevice] orientation], sendl(app, "interfaceOrientation"),
	    sendl(app, "activeInterfaceOrientation"), b.size.width, b.size.height, n.size.width, n.size.height,
	    screen.scale, sendl(screen, "sbh_screenType"), c == nil ? "(no class)" : home ? "found" : "not found",
	    sendl(home, "_isVerticalDockSupported"), sendl(home, "_isVerticalDockStyle"));
	say("%s: SpringBoard status bar orientation %ld, for the embedded display %ld", when, sendl(app, "statusBarOrientation"),
	    sendl(app, "statusBarOrientationForEmbeddedDisplay"));
	id coord = [app respondsToSelector:sel_registerName("displayContentModeCoordinator")] ? send(app, "displayContentModeCoordinator") : nil;
	id primary = coord ? send(coord, "primaryWindowScene") : nil;
	say("%s: content mode coordinator %p, primary window scene %s %p", when, coord, primary ? object_getClassName(primary) : "none", primary);
	for (id scene in [app connectedScenes]) {
		long mode = coord && [scene isKindOfClass:objc_getClass("SBWindowScene")] ?
		    ((long (*)(id, SEL, id))objc_msgSend)(coord, sel_registerName("displayContentModeForWindowScene:"), scene) : -99;
		say("%s: scene %s %p surface type %ld, content mode %ld", when, object_getClassName(scene), scene, sendl(scene, "surfaceType"), mode);
		id bars = [scene respondsToSelector:sel_registerName("statusBarManager")] ? send(scene, "statusBarManager") : nil;
		if (bars) {
			say("%s: scene %p embedded %ld; its status bar manager %s orientation %ld", when, scene, sendl(scene, "_isEmbeddedDisplay"),
			    object_getClassName(bars), sendl(bars, "statusBarOrientation"));
			id layout = [bars respondsToSelector:sel_registerName("layoutManager")] ? send(bars, "layoutManager") : nil;
			if (layout) {
				long top = sendl(layout, "topmostActiveLayoutLayer");
				id window = ((id (*)(id, SEL, long))objc_msgSend)(layout, sel_registerName("orientationWindowForLayoutLayer:"), top);
				say("%s: status bar layout: top layer %ld, its orientation window %s %p interface %ld; %s", when, top,
				    window ? object_getClassName(window) : "none", window, sendl(window, "interfaceOrientation"),
				    [[[layout description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "] UTF8String]);
				if (strcmp(when, "60 s") == 0) {
					send(layout, "_updateStatusBarOrientationForTopMostActiveLayer");
					say("%s: status bar orientation updated for the top layer: now %ld", when, sendl(bars, "statusBarOrientation"));
				}
			}
		}
	}
	id deferrals = [app respondsToSelector:sel_registerName("deviceOrientationUpdateDeferralManager")] ? send(app, "deviceOrientationUpdateDeferralManager") : nil;
	id setup = [app respondsToSelector:sel_registerName("setupManager")] ? send(app, "setupManager") : nil;
	say("%s: pipeline arbitrated %ld, last non-flat %ld; setup deferring %ld; deferrals %s", when,
	    sendl(pipeline, "systemArbitratedDeviceOrientation"), sendl(pipeline, "lastNonFlatDeviceOrientation"),
	    sendl(setup, "isDeferringDeviceOrientationUpdates"), deferrals ? [[deferrals description] UTF8String] : "(none)");
}

__attribute__((constructor)) static void start(void)
{
	if (strcmp(getprogname(), "SpringBoard") != 0) {
		return;
	}
	pose_updated_original = hook("SpringBoard", "poseProvider:didUpdateFromPose:toPose:", (IMP)pose_updated);
	pipeline_update_original = hook("SBTraitsEmbeddedDisplayPipelineManager", "_updateDeviceOrientationAnimated:forReason:",
	    (IMP)pipeline_update);
	interface_changed_original = hook("SpringBoard",
	    "_notePipelineManagerChangedInterfaceOrientation:onWindowScene:duration:force:logMessage:", (IMP)interface_changed);
	rotation_supported_original = hook("SBHomeScreenController", "isRotationSupported", (IMP)rotation_supported);
	mode_changed_original = hook("SBDisplayContentModeCoordinator", "_displayContentModeChangedWithContext:continuationLockProvider:", (IMP)mode_changed);
	set_active_original = hook("SBDisplayContentModeCoordinator", "setActiveWindowScene:", (IMP)set_active);
	status_bar_original = hook("SpringBoard", "_setStatusBarOrientation:animated:logMessage:", (IMP)status_bar_set);
	set_status_bar_original = hook("SBStatusBarWindow", "setStatusBar:", (IMP)set_status_bar);
	start_resolving_original = hook("SBFDisplayContentModeResolver", "_startResolvingContentModeOfDisplay:", (IMP)start_resolving);
	dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 70 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
		id app = [UIApplication sharedApplication];
		say("70 s: status bar orientation %ld", sendl(app, "statusBarOrientation"));
		id bar = [app respondsToSelector:sel_registerName("statusBarForEmbeddedDisplay")] ? send(app, "statusBarForEmbeddedDisplay") : nil;
		UIView *v = [bar isKindOfClass:[UIView class]] ? bar : nil;
		say("70 s: the embedded display's status bar %s %p orientation %ld, window %s interface %ld, frame %.0f,%.0f %.0fx%.0f", bar ? object_getClassName(bar) : "none", bar,
		    sendl(bar, "orientation"), v.window ? object_getClassName(v.window) : "-", sendl(v.window, "interfaceOrientation"),
		    v.frame.origin.x, v.frame.origin.y, v.frame.size.width, v.frame.size.height);
		/* The arbiter resolves SBTraitsParticipantRoleStatusBar to Ll (20.12), but -[UIWindow
		 * _legacySetRotatableViewOrientation:...] turns only a window for which -_windowOwnsInterfaceOrientation:
		 * its FBSScene's settings are no UI subclass, have deviceOrientationEventsEnabled, or uiSettings'
		 * interfaceOrientationMode is 100 */
		UIWindowScene *scene = v.window.windowScene;
		id fbs = [scene respondsToSelector:sel_registerName("_FBSScene")] ? send(scene, "_FBSScene") : nil;
		id settings = fbs ? send(fbs, "settings") : nil;
		id ui = [fbs respondsToSelector:sel_registerName("uiSettings")] ? send(fbs, "uiSettings") : nil;
		say("70 s: status bar scene %s %p (%s): settings %s, UI subclass %ld, device orientation events %ld; ui settings %s mode %ld",
		    object_getClassName(scene), scene, [[scene _sceneIdentifier] UTF8String], settings ? object_getClassName(settings) : "none",
		    sendl(settings, "isUISubclass"), sendl(settings, "deviceOrientationEventsEnabled"),
		    ui ? object_getClassName(ui) : "none", sendl(ui, "interfaceOrientationMode"));
		for (UIWindow *w in scene.windows) {
			/* -[UIWindow _legacySetRotatableViewOrientation:...] turns a window only through its _delegateViewController */
			id root = w.rootViewController, delegate = send(w, "_delegateViewController");
			say("70 s: window %s %p: owns its orientation %ld, interface %ld, hidden %d; root %s, delegate view controller %s",
			    object_getClassName(w), w, sendl(w, "_windowOwnsInterfaceOrientation"), sendl(w, "interfaceOrientation"), w.hidden,
			    root ? object_getClassName(root) : "none", delegate ? object_getClassName(delegate) : "none");
		}
	});
	for (int s = 30; s <= 90; s += 30) {
		dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)s * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
			char when[16];
			snprintf(when, sizeof(when), "%d s", s);
			report(when);
		});
	}
	dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 95 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
		/* the pipeline's orientation is held by SB-main's deferral "CoverSheet transition" (20.12): the lock
		 * screen's state, then the cover sheet taken away once more, without animation */
		id locks = objc_getClass("SBLockScreenManager") ? send((id)objc_getClass("SBLockScreenManager"), "sharedInstance") : nil;
		id sheet = locks && [locks respondsToSelector:sel_registerName("coverSheetPresentationManager")] ?
		    send(locks, "coverSheetPresentationManager") : nil;
		SEL present = sel_registerName("setCoverSheetPresented:animated:withCompletion:");
		say("lock screen: UI locked %ld; cover sheet presented %ld, transitioning %ld, in transition %ld", sendl(locks, "isUILocked"),
		    sendl(sheet, "isPresented"), sendl(sheet, "isTransitioning"), sendl(sheet, "isInTransition"));
		if (sheet && [sheet respondsToSelector:present]) {
			((void (*)(id, SEL, BOOL, BOOL, id))objc_msgSend)(sheet, present, NO, NO, nil);
			say("cover sheet dismissed again, not animated");
		}
	});
	dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 100 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
		/* The traits pipeline turns the screen by SBFDevicePoseProvider's pose, whose orientation comes from an
		 * accelerometer client (-accelerometer:didChangeDeviceOrientation:). SpringBoard's own
		 * -_setDeviceOrientation:animated:logMessage: moved UIDevice only (20.12). */
		id app = [UIApplication sharedApplication];
		id poses = [app respondsToSelector:sel_registerName("devicePoseProvider")] ? send(app, "devicePoseProvider") : nil;
		SEL set = sel_registerName("accelerometer:didChangeDeviceOrientation:");
		/* (-currentPose answers a 0x288-byte structure, not an object: not logged) */
#ifdef NO_POSE
		say("no pose given (built with NO_POSE)");
		return;
#endif
		if (poses && [poses respondsToSelector:sel_registerName("_handleAngle:")]) {
			((void (*)(id, SEL, id))objc_msgSend)(poses, sel_registerName("_handleAngle:"), [[HakiosHingeAngle alloc] init]);
			say("gave the pose provider a hinge angle of 180 degrees (state %d)", HINGE_STATE);
		}
		if (poses) {
			give_magic_pose(poses);
		}
		if (poses && [poses respondsToSelector:set]) {
			((void (*)(id, SEL, id, long))objc_msgSend)(poses, set, nil, POSE);
			say("told the pose provider orientation %d", POSE);
		} else {
			say("no pose provider, or it takes no accelerometer orientation");
		}
	});
	dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 110 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
		report("110 s");
	});
}

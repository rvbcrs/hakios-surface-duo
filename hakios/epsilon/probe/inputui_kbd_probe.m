/*
 * DIAGNOSTIC, not for a normal run: where InputUI (iOS 27's out-of-process keyboard) puts the keyboard. On the
 * Duo's turned inner screen the keyboard showed only its top 35 pixels along the bottom edge (21.12). Every 3 s,
 * when anything changed: the screen's sizes, each scene's interface orientation and frame (UIKit's and
 * FrontBoard's settings), each window's frame, bounds, transform and root controller, and the frames of the
 * keyboard's views in window points, for every window of the process (UIKit's internal ones too: the app hosts
 * InputUI's keyboard in them). Lines "kbd-probe: PROCESS" on the console, for 15 minutes.
 * Built and put into InputUI and Settings by tools/hakios_ram.py --probe-sb DYLIB --probe-target 'InputUI Preferences'.
 */
#import <UIKit/UIKit.h>
#include <dispatch/dispatch.h>
#include <dlfcn.h>
#include <execinfo.h>
#include <ptrauth.h>
#include <fcntl.h>
#include <objc/message.h>
#include <objc/runtime.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static id send(id to, const char *sel) { return ((id (*)(id, SEL))objc_msgSend)(to, sel_registerName(sel)); }
static long sendl(id to, const char *sel) { return ((long (*)(id, SEL))objc_msgSend)(to, sel_registerName(sel)); }
static CGRect sendr(id to, const char *sel) { return ((CGRect (*)(id, SEL))objc_msgSend)(to, sel_registerName(sel)); }
static bool answers(id to, const char *sel) { return to != nil && [to respondsToSelector:sel_registerName(sel)]; }

static NSString *rect(CGRect r) { return [NSString stringWithFormat:@"(%.1f,%.1f %.1fx%.1f)", r.origin.x, r.origin.y, r.size.width, r.size.height]; }

/* the keyboard's views: classes that say what they are, down to a few levels, in the window's points */
static void views(NSMutableString *out, UIView *view, UIWindow *window, int depth, int *lines)
{
	const char *name = object_getClassName(view);

	if (*lines >= 80 || depth > 12) {
		return;
	}
	if (strstr(name, "Keyboard") != NULL || strstr(name, "InputSet") != NULL || strstr(name, "InputView") != NULL ||
	    strstr(name, "KBKey") != NULL || strstr(name, "Host") != NULL || strstr(name, "Remote") != NULL ||
	    strstr(name, "Placeholder") != NULL) {
		[out appendFormat:@"  view %*s%s %@ in window %@%s\n", depth, "", name, rect(view.frame),
		    rect([view convertRect:view.bounds toView:window]), view.hidden ? " hidden" : ""];
		(*lines)++;
		/* who decides the keyboard's height: its own size and the layout rules on it (its own, its parent's) */
		if (strcmp(name, "_UIKBCompatInputView") == 0 || strcmp(name, "UIInputSetHostView") == 0 ||
		    strcmp(name, "UIKeyboardAutomatic") == 0 || strcmp(name, "_UIRemoteKeyboardPlaceholderView") == 0) {
			NSMutableArray *rules = [NSMutableArray arrayWithArray:view.constraints];

			if (view.superview != nil) {
				for (NSLayoutConstraint *rule in view.superview.constraints) {
					if (rule.firstItem == view || rule.secondItem == view) {
						[rules addObject:rule];
					}
				}
			}
			[out appendFormat:@"  rules %*s%s intrinsic %.1fx%.1f autoresizing %d mask %lu, %lu rules\n", depth, "", name,
			    view.intrinsicContentSize.width, view.intrinsicContentSize.height,
			    view.translatesAutoresizingMaskIntoConstraints, (unsigned long)view.autoresizingMask, (unsigned long)rules.count];
			for (NSUInteger i = 0; i < rules.count && i < 12; i++) {
				[out appendFormat:@"  rule %*s%@\n", depth, "", [rules[i] description]];
			}
		}
	}
	for (UIView *sub in view.subviews) {
		views(out, sub, window, depth + 1, lines);
	}
}

/* what UIKit says of the keyboard: UIKeyboardImpl's getters (no argument) and size getters (one: the orientation) whose
 * names speak of a hardware keyboard, minimizing, floating or size; class and active instance */
static void judgement(NSMutableString *out, Class class, id object, const char *who)
{
	unsigned int n = 0;
	Method *methods = class_copyMethodList(object == class ? object_getClass(class) : class, &n);

	for (unsigned int i = 0; i < n; i++) {
		const char *name = sel_getName(method_getName(methods[i]));
		char returns[16];
		unsigned int args = method_getNumberOfArguments(methods[i]);

		if (strstr(name, "ardware") == NULL && strstr(name, "inimiz") == NULL && strstr(name, "loating") == NULL &&
		    strstr(name, "izeFor") == NULL && strstr(name, "OnScreen") == NULL) {
			continue;
		}
		method_getReturnType(methods[i], returns, sizeof(returns));
		const char *bare = name[0] == '_' ? name + 1 : name;

		/* (getters only: a name that begins with is or has; anything else might act) */
		if (args == 2 && (strncmp(bare, "is", 2) == 0 || strncmp(bare, "has", 3) == 0) && (returns[0] == 'B' || returns[0] == 'c' || returns[0] == 'q' || returns[0] == 'Q')) {
			[out appendFormat:@"  %s %s = %ld\n", who, name, ((long (*)(id, SEL))objc_msgSend)(object, method_getName(methods[i])) &
			    (returns[0] == 'B' || returns[0] == 'c' ? 0xff : -1L)];
		} else if (args == 3 && strncmp(returns, "{CGSize", 7) == 0 && strstr(name, "rientation:") != NULL) {
			CGSize size = ((CGSize (*)(id, SEL, long))objc_msgSend)(object, method_getName(methods[i]), 4);

			[out appendFormat:@"  %s %s(4) = %.1fx%.1f\n", who, name, size.width, size.height];
		}
	}
	free(methods);
}

static NSString *picture(void)
{
	NSMutableString *out = [NSMutableString string];
	UIScreen *screen = [UIScreen mainScreen];
	int lines = 0;

	[out appendFormat:@"screen bounds %@ native %@ scale %.3f fixed %@\n", rect(screen.bounds), rect(screen.nativeBounds),
	    screen.scale, rect(screen.fixedCoordinateSpace.bounds)];
	for (UIScene *scene in [UIApplication sharedApplication].connectedScenes) {
		id fbs = answers(scene, "_FBSScene") ? send(scene, "_FBSScene") : nil;
		id settings = answers(fbs, "settings") ? send(fbs, "settings") : nil;

		[out appendFormat:@"scene %s role %@ state %ld", object_getClassName(scene), scene.session.role,
		    (long)scene.activationState];
		if ([scene isKindOfClass:[UIWindowScene class]]) {
			UIWindowScene *ws = (UIWindowScene *)scene;

			[out appendFormat:@" orientation %ld bounds %@", (long)ws.interfaceOrientation, rect(ws.coordinateSpace.bounds)];
		}
		if (answers(settings, "frame")) {
			[out appendFormat:@" fbs frame %@", rect(sendr(settings, "frame"))];
		}
		if (answers(settings, "interfaceOrientation")) {
			[out appendFormat:@" fbs orientation %ld", sendl(settings, "interfaceOrientation")];
		}
		[out appendString:@"\n"];
	}
	{
		Class impl = objc_getClass("UIKeyboardImpl");
		id active = impl != nil ? send((id)impl, "activeInstance") : nil;
		bool (*attached)(void) = (bool (*)(void))dlsym(RTLD_DEFAULT, "GSEventIsHardwareKeyboardAttached");

		[out appendFormat:@"keyboard: GSEventIsHardwareKeyboardAttached %d, active %s\n", attached != NULL ? attached() : -1,
		    active != nil ? object_getClassName(active) : "none"];
		if (impl != nil) {
			judgement(out, impl, impl, "+");
		}
		if (active != nil) {
			judgement(out, impl, active, "-");
		}
	}
	/* (+allWindowsIncludingInternalWindows:onlyVisibleWindows:, UIKit's own list: scenes' .windows leave the
	 * keyboard's windows out) */
	NSArray *all = ((id (*)(id, SEL, BOOL, BOOL))objc_msgSend)([UIWindow class],
	    sel_registerName("allWindowsIncludingInternalWindows:onlyVisibleWindows:"), YES, NO);
	for (UIWindow *window in all) {
		{
			CGAffineTransform t = window.transform;

			[out appendFormat:@" window %s in %s frame %@ bounds %@ transform (%.2f %.2f %.2f %.2f %.1f %.1f) level %.0f%s root %s\n",
			    object_getClassName(window), window.windowScene != nil ? object_getClassName(window.windowScene) : "none",
			    rect(window.frame), rect(window.bounds), t.a, t.b, t.c, t.d, t.tx, t.ty,
			    window.windowLevel, window.hidden ? " hidden" : "",
			    window.rootViewController != nil ? object_getClassName(window.rootViewController) : "none"];
			views(out, window, window, 0, &lines);
		}
	}
	return out;
}

/*
 * Who sets the keyboard to no height: -[UIKeyboard setFrame:] and -[UIKeyboardImpl setFrame:] (UIKitCore 24B91020 at
 * 0x184c5f67c and 0x184b76154, unslid): every frame given says its return addresses, unslid, for tools/re/dsc.py name.
 * The first 25 calls of each.
 */
static IMP keyboard_set_frame, impl_set_frame;
static uintptr_t slide;

static void zero_height(id view, CGRect frame, const char *what)
{
	static int said[2];
	int *count = &said[what[0] == 'I'];
	void *frames[12];
	int n;
	NSMutableString *line;
	int fd;

	if (*count >= 25) {
		return;
	}
	(*count)++;
	n = backtrace(frames, 12);
	line = [NSMutableString stringWithFormat:@"%s setFrame %@ of %s from", what, rect(frame), object_getClassName(view)];
	for (int i = 1; i < n; i++) {
		[line appendFormat:@" %lx", (unsigned long)((uintptr_t)ptrauth_strip(frames[i], ptrauth_key_return_address) - slide)];
	}
	fd = open("/dev/console", O_WRONLY | O_NOCTTY);
	dprintf(fd >= 0 ? fd : 2, "kbd-probe: %s %s\n", getprogname(), line.UTF8String);
	if (fd >= 0) {
		close(fd);
	}
}

static void keyboard_frame(id self, SEL cmd, CGRect frame)
{
	zero_height(self, frame, "Keyboard");
	((void (*)(id, SEL, CGRect))keyboard_set_frame)(self, cmd, frame);
}

static void impl_frame(id self, SEL cmd, CGRect frame)
{
	zero_height(self, frame, "Impl");
	((void (*)(id, SEL, CGRect))impl_set_frame)(self, cmd, frame);
}

/* one getter's answer, if the object has it: an object as its class and name, a number as itself */
static void show(NSMutableString *out, id object, const char *getter)
{
	SEL sel = sel_registerName(getter);
	Method method;
	char returns[16];

	if (object == nil || ![object respondsToSelector:sel]) {
		[out appendFormat:@" %s -", getter];
		return;
	}
	method = class_getInstanceMethod(object_getClass(object), sel);
	method_getReturnType(method, returns, sizeof(returns));
	if (returns[0] == '@') {
		id value = send(object, getter);
		NSString *name = [value respondsToSelector:@selector(name)] ? send(value, "name") : nil;

		[out appendFormat:@" %s %s%s%@", getter, value != nil ? object_getClassName(value) : "nil",
		    [name isKindOfClass:[NSString class]] ? " " : "", [name isKindOfClass:[NSString class]] ? name : @""];
	} else if (returns[0] == 'B' || returns[0] == 'c') {
		[out appendFormat:@" %s %d", getter, (int)(sendl(object, getter) & 0xff)];
	} else if (returns[0] == 'q' || returns[0] == 'Q' || returns[0] == 'i') {
		[out appendFormat:@" %s %ld", getter, sendl(object, getter)];
	} else {
		[out appendFormat:@" %s (type %s)", getter, returns];
	}
}

/* the keyboard's state: what UIKeyboardImpl decides on and what its layout has built */
static NSString *state(void)
{
	NSMutableString *out = [NSMutableString stringWithString:@"state:"];
	id impl = send((id)objc_getClass("UIKeyboardImpl"), "activeInstance");
	id layout = impl != nil && [impl respondsToSelector:sel_registerName("_layout")] ? send(impl, "_layout") : nil;

	for (UIView *view in ((UIView *)impl).subviews) {
		if ([view isKindOfClass:objc_getClass("UIKeyboardLayout")]) {
			layout = view;
		}
	}
	show(out, impl, "suppressUpdateLayout");
	show(out, impl, "keyboardLayoutIsInAnotherProcess");
	show(out, impl, "usesInputSystemUI");
	show(out, impl, "isKeyboardProcess");
	show(out, impl, "shouldUpdateLayoutAutomatically");
	show(out, impl, "_shouldSuppressSoftwareKeyboard");
	show(out, impl, "automaticAppearanceEnabled");
	show(out, layout, "keyboardName");
	show(out, layout, "keyplaneName");
	show(out, layout, "keyboard");
	show(out, layout, "keyplane");
	show(out, layout, "keyplaneView");
	show(out, layout, "orientation");
	return out;
}

static void say_state(const char *when)
{
	int fd = open("/dev/console", O_WRONLY | O_NOCTTY);

	dprintf(fd >= 0 ? fd : 2, "kbd-probe: %s %s %s\n", getprogname(), when, state().UTF8String);
	if (fd >= 0) {
		close(fd);
	}
}

/*
 * The test of a cure: a keyboard still without height after 15 s gets the height UIKit itself gives for its
 * orientation (+[UIKeyboard sizeForInterfaceOrientation:]), once; then the layout again.
 */
static void cure(void)
{
	static int waited, done;
	UIView *impl = send((id)objc_getClass("UIKeyboardImpl"), "activeInstance");
	UIView *keyboard = impl.superview;

	if (done || keyboard == nil || keyboard.window == nil || keyboard.frame.size.height != 0 || ++waited < 5) {
		return;
	}
	say_state("before the cure");
	done = 1;
	{
		long orientation = keyboard.window.windowScene.interfaceOrientation;
		CGSize size = ((CGSize (*)(id, SEL, long))objc_msgSend)((id)objc_getClass("UIKeyboard"),
		    sel_registerName("sizeForInterfaceOrientation:"), orientation);
		CGRect frame = keyboard.frame;
		int fd = open("/dev/console", O_WRONLY | O_NOCTTY);

		dprintf(fd >= 0 ? fd : 2, "kbd-probe: %s cure: %s %s -> height %.1f (orientation %ld)\n", getprogname(),
		    object_getClassName(keyboard), rect(frame).UTF8String, size.height, orientation);
		if (fd >= 0) {
			close(fd);
		}
		frame.size.height = size.height;
		keyboard.frame = frame;
		[keyboard invalidateIntrinsicContentSize];
		for (UIView *up = keyboard; up != nil; up = up.superview) {
			[up setNeedsLayout];
		}
		[keyboard.window layoutIfNeeded];
		say_state("after the cure");
		/* (and the layout asked again: does a keyboard with a height get its keys?) */
		((void (*)(id, SEL))objc_msgSend)(impl, sel_registerName("updateLayout"));
		[keyboard.window layoutIfNeeded];
		say_state("after updateLayout");
	}
}

static void look(int left)
{
	static NSString *last;
	NSString *now;

	cure();
	now = picture();

	if (last == nil || ![now isEqualToString:last]) {
		int fd = open("/dev/console", O_WRONLY | O_NOCTTY);

		for (NSString *line in [now componentsSeparatedByString:@"\n"]) {
			if (line.length != 0) {
				dprintf(fd >= 0 ? fd : 2, "kbd-probe: %s %s\n", getprogname(), line.UTF8String);
			}
		}
		if (fd >= 0) {
			close(fd);
		}
		[last release];
		last = [now retain];
	}
	if (left > 0) {
		dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 3 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{ look(left - 1); });
	}
}

/*
 * Where the keyboard's keys come from: UIKeyboardLayoutStar's -showKeyboardWithInputTraits:screenTraits:splitTraits:
 * (the screen it builds for), +keyboardWithName:screenTraits: (the layout's name asked and what came back) and
 * TextInputUI's -[TUIKeyboardLayoutFactory keyboardWithName:inCache:] (the layout file's answer). The first 12 of each.
 */
static IMP show_keyboard, star_keyboard, factory_keyboard;

static void console(NSString *line)
{
	int fd = open("/dev/console", O_WRONLY | O_NOCTTY);

	dprintf(fd >= 0 ? fd : 2, "kbd-probe: %s %s\n", getprogname(), line.UTF8String);
	if (fd >= 0) {
		close(fd);
	}
}

static NSString *brief(id object)
{
	NSString *text = object != nil ? [[object description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "] : @"nil";

	return text.length > 400 ? [text substringToIndex:400] : text;
}

static void shown(id self, SEL cmd, id input, id screen, id split)
{
	static int said;
	NSString *(*mode)(void) = (NSString *(*)(void))dlsym(RTLD_DEFAULT, "UIKeyboardGetCurrentInputMode");

	((void (*)(id, SEL, id, id, id))show_keyboard)(self, cmd, input, screen, split);
	if (said++ < 12) {
		console([NSString stringWithFormat:@"show: input mode %@, screen traits %@ -> keyboardName %@", mode != NULL ? mode() : @"?",
		    brief(screen), [self respondsToSelector:sel_registerName("keyboardName")] ? send(self, "keyboardName") : @"?"]);
	}
}

static id star_named(id self, SEL cmd, NSString *name, id screen)
{
	static int said;
	id tree = ((id (*)(id, SEL, NSString *, id))star_keyboard)(self, cmd, name, screen);

	if (said++ < 12) {
		console([NSString stringWithFormat:@"+keyboardWithName: %@ -> %s", name, tree != nil ? object_getClassName(tree) : "nil"]);
	}
	return tree;
}

static id factory_named(id self, SEL cmd, NSString *name, id cache)
{
	static int said;
	id tree = ((id (*)(id, SEL, NSString *, id))factory_keyboard)(self, cmd, name, cache);

	if (said++ < 12) {
		console([NSString stringWithFormat:@"factory keyboardWithName: %@ -> %s", name, tree != nil ? object_getClassName(tree) : "nil"]);
	}
	return tree;
}

static void layout_hooks(void)
{
	Class star = objc_getClass("UIKeyboardLayoutStar");
	Class factory;
	Method m;

	dlopen("/System/Library/PrivateFrameworks/TextInputUI.framework/TextInputUI", RTLD_NOW);
	factory = objc_getClass("TUIKeyboardLayoutFactory");
	if ((m = class_getInstanceMethod(star, sel_registerName("showKeyboardWithInputTraits:screenTraits:splitTraits:"))) != NULL) {
		show_keyboard = method_setImplementation(m, (IMP)shown);
	}
	if ((m = class_getClassMethod(star, sel_registerName("keyboardWithName:screenTraits:"))) != NULL) {
		star_keyboard = method_setImplementation(m, (IMP)star_named);
	}
	if ((m = class_getInstanceMethod(factory, sel_registerName("keyboardWithName:inCache:"))) != NULL) {
		factory_keyboard = method_setImplementation(m, (IMP)factory_named);
	}
	console([NSString stringWithFormat:@"layout hooks: show %d star %d factory %d", show_keyboard != NULL, star_keyboard != NULL,
	    factory_keyboard != NULL]);
}

/* where TextInputUI's layouts come from: KBLayouts_<MobileGestalt DeviceClass>.dat, its decoder, its width table */
extern CFTypeRef MGCopyAnswer(CFStringRef key);

static void layout_files(void)
{
	Class class = objc_getClass("TUIKeyboardLayoutFactory");
	id factory = class != nil ? send((id)class, "sharedKeyboardFactory") : nil;
	id file = class != nil ? send((id)class, "layoutsFileNameForDeviceClass") : nil;
	id decoder = factory != nil ? send(factory, "decoder") : nil;
	CFTypeRef device_class = MGCopyAnswer(CFSTR("DeviceClass"));
	NSString *dir = @"/System/Library/PrivateFrameworks/TextInputUI.framework/";
	NSMutableString *line = [NSMutableString stringWithFormat:@"layouts: DeviceClass %@, file %@, decoder %s type %ld",
	    device_class, file, decoder != nil ? object_getClassName(decoder) : "nil", decoder != nil ? sendl(decoder, "currentFileType") : -9];

	for (NSString *name in @[ @"KBLayouts_iPhone.dat", @"KBLayouts_Dynamic.dat", @"KBLayouts_iPad.dat" ]) {
		NSError *error = nil;
		NSData *data = [NSData dataWithContentsOfFile:[dir stringByAppendingString:name] options:8 error:&error];

		[line appendFormat:@", %@ %lu%@%@", name, (unsigned long)data.length, error != nil ? @" " : @"",
		    error != nil ? @(error.code).stringValue : @""];
	}
	if (factory != nil) {
		id (*prefix)(id, SEL, double, BOOL) = (id (*)(id, SEL, double, BOOL))objc_msgSend;

		[line appendFormat:@", prefix(951) %@ prefix(669 edge) %@", prefix(factory, sel_registerName("keyboardPrefixForWidth:andEdge:"), 951, NO),
		    prefix(factory, sel_registerName("keyboardPrefixForWidth:andEdge:"), 669, YES)];
	}
	console(line);
	if (device_class != NULL) {
		CFRelease(device_class);
	}
}

/* the test of the cause: TextInputUI's layout files read from /hakios/kb, where the flash image has none */
static IMP data_from_file;

static id data_redirected(id self, SEL cmd, NSString *path, NSUInteger options, NSError **error)
{
	NSString *dir = @"/System/Library/PrivateFrameworks/TextInputUI.framework/KBLayouts_";

	if ([path hasPrefix:dir]) {
		NSString *ours = [@"/hakios/kb/" stringByAppendingString:path.lastPathComponent];
		id data = ((id (*)(id, SEL, NSString *, NSUInteger, NSError **))data_from_file)(self, cmd, ours, options, error);

		console([NSString stringWithFormat:@"layouts: %@ from %@: %lu bytes", path.lastPathComponent, ours,
		    (unsigned long)[(NSData *)data length]]);
		if (data != nil) {
			return data;
		}       /* (no copy there, the image's own: the flash image has them since 21.12) */
	}
	return ((id (*)(id, SEL, NSString *, NSUInteger, NSError **))data_from_file)(self, cmd, path, options, error);
}

/*
 * No one at the phone: SpringBoard opens Settings 60 s after it has loaded this, and Settings puts a text field of
 * ours in its window and makes it first responder 20 s after its start: the keyboard comes up as for a password.
 */
static void autopilot(void)
{
	if (strcmp(getprogname(), "SpringBoard") == 0) {
		/* (off the main thread: SpringBoardServices asks SpringBoard itself, which answers on its main thread) */
		dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 60 * NSEC_PER_SEC), dispatch_get_global_queue(0, 0), ^{
			int (*launch)(CFStringRef, Boolean) = (int (*)(CFStringRef, Boolean))dlsym(RTLD_DEFAULT,
			    "SBSLaunchApplicationWithIdentifier");
			int fd = open("/dev/console", O_WRONLY | O_NOCTTY);

			dprintf(fd >= 0 ? fd : 2, "kbd-probe: SpringBoard opens Settings: %d\n",
			    launch != NULL ? launch(CFSTR("com.apple.Preferences"), false) : -1000);
			if (fd >= 0) {
				close(fd);
			}
		});
	} else if (strcmp(getprogname(), "Preferences") == 0) {
		dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 20 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
			UIWindow *window = nil;
			UITextField *field;
			int fd = open("/dev/console", O_WRONLY | O_NOCTTY);

			for (UIScene *scene in [UIApplication sharedApplication].connectedScenes) {
				if ([scene isKindOfClass:[UIWindowScene class]] && ((UIWindowScene *)scene).keyWindow != nil) {
					window = ((UIWindowScene *)scene).keyWindow;
				}
			}
			field = [[UITextField alloc] initWithFrame:CGRectMake(100, 100, 300, 40)];
			field.backgroundColor = [UIColor yellowColor];
			field.secureTextEntry = YES;
			[window addSubview:field];
			layout_files();
			dprintf(fd >= 0 ? fd : 2, "kbd-probe: Preferences text field in %s: first responder %d\n",
			    window != nil ? object_getClassName(window) : "no window", [field becomeFirstResponder]);
			if (fd >= 0) {
				close(fd);
			}
		});
	}
}

__attribute__((constructor)) static void start(void)
{
	Method keyboard = class_getInstanceMethod(objc_getClass("UIKeyboard"), sel_registerName("setFrame:"));
	Method impl = class_getInstanceMethod(objc_getClass("UIKeyboardImpl"), sel_registerName("setFrame:"));

	autopilot();
	if (strcmp(getprogname(), "SpringBoard") == 0) {
		return;
	}
	layout_hooks();
	data_from_file = method_setImplementation(class_getClassMethod([NSData class], @selector(dataWithContentsOfFile:options:error:)),
	    (IMP)data_redirected);
	if (keyboard != NULL && impl != NULL) {
		slide = (uintptr_t)ptrauth_strip((void *)method_getImplementation(keyboard), ptrauth_key_function_pointer) - 0x184c5f67c;
		keyboard_set_frame = method_setImplementation(keyboard, (IMP)keyboard_frame);
		impl_set_frame = method_setImplementation(impl, (IMP)impl_frame);
		/* (the slide's check: UIKeyboardImpl's must come out at 184b76154) */
		int fd = open("/dev/console", O_WRONLY | O_NOCTTY);

		dprintf(fd >= 0 ? fd : 2, "kbd-probe: %s slide %lx, -[UIKeyboardImpl setFrame:] at %lx\n", getprogname(),
		    (unsigned long)slide,
		    (unsigned long)((uintptr_t)ptrauth_strip((void *)impl_set_frame, ptrauth_key_function_pointer) - slide));
		if (fd >= 0) {
			close(fd);
		}
	}
	dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 10 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{ look(300); });
}

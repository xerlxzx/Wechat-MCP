"""Read-mostly ctypes binding to the macOS Accessibility API for the off-Space reveal path.

The binding exposes reads (role, children, labels, geometry, action names) and
exactly one action: AXPress. It has no way to set an attribute value, raise,
move or close a window, or send a key. It loads only system frameworks
(ApplicationServices, CoreFoundation, AppKit, libobjc), so it adds no package.

Elements of a window on another Space come from the private, undocumented
HIServices function _AXUIElementCreateWithRemoteToken. Apple can remove it or
change its token layout in any macOS update; private_api_available() checks
that the symbol resolves before any use.
"""
import ctypes
import struct

APPLICATION_SERVICES = "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
CORE_FOUNDATION = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
APPKIT = "/System/Library/Frameworks/AppKit.framework/AppKit"
LIBOBJC = "/usr/lib/libobjc.A.dylib"
PRIVATE_SYMBOL = "_AXUIElementCreateWithRemoteToken"
# The remote token: <pid:i32><0:i32><"coco":i32><element id:i64>, 20 bytes, little endian.
TOKEN_FORMAT = "<iiiq"
TOKEN_MAGIC = 0x636F636F
UTF8 = 0x08000100
AX_POINT, AX_SIZE = 1, 2
# Each Accessibility request gives up after this many seconds, so a stalled WeChat cannot hang the helper.
MESSAGING_TIMEOUT = 0.5
PRESS_TIMEOUT = 3.0
RUN_LOOP_SECONDS = 0.05
# The only attributes the helper reads. A read of any other name is refused.
ATTRIBUTES = frozenset({"AXRole", "AXSubrole", "AXChildren", "AXValue", "AXTitle", "AXDescription", "AXSize"})
PRESS = "AXPress"


class _CGPair(ctypes.Structure):
    _fields_ = [("a", ctypes.c_double), ("b", ctypes.c_double)]


class _Ref:
    """One owned CoreFoundation reference; released when the wrapper goes away."""
    __slots__ = ("pointer", "_release")

    def __init__(self, pointer, release):
        self.pointer, self._release = pointer, release

    def __del__(self):
        if self.pointer:
            self._release(self.pointer)
            self.pointer = None


def _bind(library, name, restype, *argtypes):
    function = getattr(library, name)
    function.restype, function.argtypes = restype, list(argtypes)
    return function


class MacAX:
    """The real Accessibility layer. Tests replace it with a fake of the same methods."""

    def __init__(self):
        void, long_ = ctypes.c_void_p, ctypes.c_long
        self._ax = ctypes.CDLL(APPLICATION_SERVICES)
        cf = ctypes.CDLL(CORE_FOUNDATION)
        self._release = _bind(cf, "CFRelease", None, void)
        self._retain = _bind(cf, "CFRetain", void, void)
        self._type_id = _bind(cf, "CFGetTypeID", ctypes.c_ulong, void)
        self._string_type = _bind(cf, "CFStringGetTypeID", ctypes.c_ulong)()
        self._array_type = _bind(cf, "CFArrayGetTypeID", ctypes.c_ulong)()
        self._boolean_type = _bind(cf, "CFBooleanGetTypeID", ctypes.c_ulong)()
        self._string_create = _bind(cf, "CFStringCreateWithCString", void, void, ctypes.c_char_p, ctypes.c_uint32)
        self._string_length = _bind(cf, "CFStringGetLength", long_, void)
        self._string_size = _bind(cf, "CFStringGetMaximumSizeForEncoding", long_, long_, ctypes.c_uint32)
        self._string_read = _bind(cf, "CFStringGetCString", ctypes.c_bool, void, ctypes.c_char_p, long_, ctypes.c_uint32)
        self._array_count = _bind(cf, "CFArrayGetCount", long_, void)
        self._array_item = _bind(cf, "CFArrayGetValueAtIndex", void, void, long_)
        self._boolean_value = _bind(cf, "CFBooleanGetValue", ctypes.c_bool, void)
        self._data_create = _bind(cf, "CFDataCreate", void, void, ctypes.c_char_p, long_)
        ax = self._ax
        self._trusted = _bind(ax, "AXIsProcessTrusted", ctypes.c_bool)
        self._element_type = _bind(ax, "AXUIElementGetTypeID", ctypes.c_ulong)()
        self._value_type = _bind(ax, "AXValueGetTypeID", ctypes.c_ulong)()
        self._value_kind = _bind(ax, "AXValueGetType", ctypes.c_uint32, void)
        self._value_read = _bind(ax, "AXValueGetValue", ctypes.c_bool, void, ctypes.c_uint32, void)
        self._copy_attribute = _bind(ax, "AXUIElementCopyAttributeValue", ctypes.c_int32, void, void,
                                     ctypes.POINTER(void))
        self._copy_actions = _bind(ax, "AXUIElementCopyActionNames", ctypes.c_int32, void, ctypes.POINTER(void))
        self._perform = _bind(ax, "AXUIElementPerformAction", ctypes.c_int32, void, void)
        self._system_wide = _Ref(_bind(ax, "AXUIElementCreateSystemWide", void)(), self._release)
        self._messaging_timeout = _bind(ax, "AXUIElementSetMessagingTimeout", ctypes.c_int32, void, ctypes.c_float)
        self._messaging_timeout(self._system_wide.pointer, MESSAGING_TIMEOUT)
        self._remote = None
        if hasattr(ax, PRIVATE_SYMBOL):
            self._remote = _bind(ax, PRIVATE_SYMBOL, void, void)
        self._names = {}
        self._runtime = None
        self._run_loop = _bind(cf, "CFRunLoopRunInMode", ctypes.c_int32, ctypes.c_void_p, ctypes.c_double, ctypes.c_bool)
        self._default_mode = ctypes.c_void_p.in_dll(cf, "kCFRunLoopDefaultMode").value

    # Capability checks.
    def private_api_available(self) -> bool:
        return self._remote is not None

    def trusted(self) -> bool:
        return bool(self._trusted())

    # Processes.
    def _objc(self):
        """objc runtime calls for NSRunningApplication and NSWorkspace, bound once."""
        if self._runtime is None:
            ctypes.CDLL(APPKIT)
            objc = ctypes.CDLL(LIBOBJC)
            send = ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value
            void = ctypes.c_void_p
            self._runtime = {
                "class": _bind(objc, "objc_getClass", void, ctypes.c_char_p),
                "selector": _bind(objc, "sel_registerName", void, ctypes.c_char_p),
                "push": _bind(objc, "objc_autoreleasePoolPush", void),
                "pop": _bind(objc, "objc_autoreleasePoolPop", None, void),
                "object": ctypes.CFUNCTYPE(void, void, void)(send),
                "object_with": ctypes.CFUNCTYPE(void, void, void, void)(send),
                "pid": ctypes.CFUNCTYPE(ctypes.c_int32, void, void)(send),
            }
        return self._runtime

    def app_pids(self, bundle_id: str) -> list:
        """Process ids of running apps with exactly this bundle id (NSRunningApplication); helpers differ."""
        rt = self._objc()
        apps_class = rt["class"](b"NSRunningApplication")
        if not apps_class:
            return []
        pool = rt["push"]()
        try:
            # A CFString is toll-free bridged with NSString, and an NSArray with CFArray.
            apps = rt["object_with"](apps_class, rt["selector"](b"runningApplicationsWithBundleIdentifier:"),
                                     self._name(bundle_id))
            if not apps:
                return []
            pid = rt["selector"](b"processIdentifier")
            return [rt["pid"](self._array_item(apps, i), pid) for i in range(self._array_count(apps))]
        finally:
            rt["pop"](pool)

    def frontmost_pid(self):
        """The process id of the frontmost app (NSWorkspace), or None when unknown.

        A short run of the run loop first lets NSWorkspace take in app switches, so a
        second read in the same process is current.
        """
        rt = self._objc()
        self._run_loop(self._default_mode, RUN_LOOP_SECONDS, True)
        pool = rt["push"]()
        try:
            workspace = rt["object"](rt["class"](b"NSWorkspace"), rt["selector"](b"sharedWorkspace"))
            app = rt["object"](workspace, rt["selector"](b"frontmostApplication")) if workspace else None
            pid = rt["pid"](app, rt["selector"](b"processIdentifier")) if app else 0
            return pid if pid > 0 else None
        finally:
            rt["pop"](pool)

    # Elements.
    def element(self, pid: int, element_id: int):
        """An element handle for one remote element id of pid; it may name nothing (reads then fail)."""
        token = struct.pack(TOKEN_FORMAT, pid, 0, TOKEN_MAGIC, element_id)
        data = self._data_create(None, token, len(token))
        if not data:
            return None
        try:
            pointer = self._remote(data)
        finally:
            self._release(data)
        return _Ref(pointer, self._release) if pointer else None

    def attribute(self, element, name: str):
        """One attribute as str, bool, list, (width, height) or an element; None when absent."""
        if name not in ATTRIBUTES:
            raise ValueError("attribute not allowed")
        value = ctypes.c_void_p()
        if self._copy_attribute(element.pointer, self._name(name), ctypes.byref(value)) != 0 or not value.value:
            return None
        return self._convert(value.value)

    def action_names(self, element) -> list:
        value = ctypes.c_void_p()
        if self._copy_actions(element.pointer, ctypes.byref(value)) != 0 or not value.value:
            return []
        names = self._convert(value.value)
        return [n for n in names if isinstance(n, str)] if isinstance(names, list) else []

    def press(self, element) -> int:
        """AXPress on one element; returns the AXError (0 is success). The only action this layer has."""
        # A press that opens a window can take longer than a read; this client-side limit applies to it only.
        self._messaging_timeout(element.pointer, PRESS_TIMEOUT)
        return int(self._perform(element.pointer, self._name(PRESS)))

    # CoreFoundation helpers.
    def _name(self, text: str):
        if text not in self._names:
            self._names[text] = self._string_create(None, text.encode("utf-8"), UTF8)
        return self._names[text]

    def _text(self, pointer) -> str | None:
        size = self._string_size(self._string_length(pointer), UTF8) + 1
        buffer = ctypes.create_string_buffer(size)
        if not self._string_read(pointer, buffer, size, UTF8):
            return None
        return buffer.value.decode("utf-8", "replace")

    def _convert(self, pointer):
        """Convert one owned reference; the caller's ownership passes to this call."""
        kind = self._type_id(pointer)
        if kind == self._element_type:
            return _Ref(pointer, self._release)
        try:
            if kind == self._string_type:
                return self._text(pointer)
            if kind == self._boolean_type:
                return bool(self._boolean_value(pointer))
            if kind == self._array_type:
                items = []
                for index in range(self._array_count(pointer)):
                    item = self._array_item(pointer, index)
                    items.append(self._convert(self._retain(item)) if item else None)
                return items
            if kind == self._value_type:
                pair = _CGPair()
                value_kind = self._value_kind(pointer)
                if value_kind in (AX_POINT, AX_SIZE) and self._value_read(pointer, value_kind, ctypes.byref(pair)):
                    return (pair.a, pair.b)
            return None
        finally:
            self._release(pointer)

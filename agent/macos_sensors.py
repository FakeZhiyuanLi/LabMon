"""Apple Silicon temperatures without root, for the LabMon facts and SSH readers.

macOS exposes its thermal sensors to any user through IOKit's HID event
system (the same interface menu-bar monitors use). This module asks it for
every temperature sensor and returns name/value pairs. It only reads, needs
no extra permissions and uses ctypes from the standard library. On Intel Macs
and older macOS versions it returns an empty list, and the hub shows no
temperature, as before.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import platform

TEMPERATURE_EVENT = 15  # kIOHIDEventTypeTemperature
SENSOR_PAGE, SENSOR_USAGE = 0xFF00, 5  # Apple vendor page, temperature sensors
UTF8 = 0x08000100
SINT32 = 3
PLAUSIBLE = (-20.0, 150.0)  # some sensors report nonsense such as -9202 when idle


def _bind():
    iokit = ctypes.CDLL(ctypes.util.find_library("IOKit"))
    cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
    p = ctypes.c_void_p
    for name, restype, argtypes in (
        ("CFDictionaryCreate", p, [p, ctypes.POINTER(p), ctypes.POINTER(p), ctypes.c_long, p, p]),
        ("CFNumberCreate", p, [p, ctypes.c_int, p]),
        ("CFStringCreateWithCString", p, [p, ctypes.c_char_p, ctypes.c_uint32]),
        ("CFArrayGetCount", ctypes.c_long, [p]),
        ("CFArrayGetValueAtIndex", p, [p, ctypes.c_long]),
        ("CFStringGetCString", ctypes.c_bool, [p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]),
        ("CFRelease", None, [p]),
    ):
        function = getattr(cf, name)
        function.restype, function.argtypes = restype, argtypes
    for name, restype, argtypes in (
        ("IOHIDEventSystemClientCreate", p, [p]),
        ("IOHIDEventSystemClientSetMatching", None, [p, p]),
        ("IOHIDEventSystemClientCopyServices", p, [p]),
        ("IOHIDServiceClientCopyProperty", p, [p, p]),
        ("IOHIDServiceClientCopyEvent", p, [p, ctypes.c_int64, ctypes.c_int32, ctypes.c_int64]),
        ("IOHIDEventGetFloatValue", ctypes.c_double, [p, ctypes.c_int32]),
    ):
        function = getattr(iokit, name)
        function.restype, function.argtypes = restype, argtypes
    return iokit, cf


def read_sensors():
    """[(name, celsius)] for every plausible temperature sensor; [] where this is not available."""
    if platform.system() != "Darwin":
        return []
    try:
        iokit, cf = _bind()
    except (OSError, AttributeError, TypeError):
        return []
    p = ctypes.c_void_p
    owned = []

    def string(text):
        ref = cf.CFStringCreateWithCString(None, text.encode(), UTF8)
        owned.append(ref)
        return ref

    def number(value):
        boxed = ctypes.c_int32(value)
        ref = cf.CFNumberCreate(None, SINT32, ctypes.byref(boxed))
        owned.append(ref)
        return ref

    readings = []
    try:
        keys = (p * 2)(string("PrimaryUsagePage"), string("PrimaryUsage"))
        values = (p * 2)(number(SENSOR_PAGE), number(SENSOR_USAGE))
        key_callbacks = p.in_dll(cf, "kCFTypeDictionaryKeyCallBacks")
        value_callbacks = p.in_dll(cf, "kCFTypeDictionaryValueCallBacks")
        matching = cf.CFDictionaryCreate(None, keys, values, 2, ctypes.addressof(key_callbacks), ctypes.addressof(value_callbacks))
        owned.append(matching)
        client = iokit.IOHIDEventSystemClientCreate(None)
        if not client:
            return []
        owned.append(client)
        iokit.IOHIDEventSystemClientSetMatching(client, matching)
        services = iokit.IOHIDEventSystemClientCopyServices(client)
        if not services:
            return []
        owned.append(services)
        product = string("Product")
        for index in range(cf.CFArrayGetCount(services)):
            service = cf.CFArrayGetValueAtIndex(services, index)
            name_ref = iokit.IOHIDServiceClientCopyProperty(service, product)
            buffer = ctypes.create_string_buffer(128)
            name = buffer.value.decode("utf-8", "replace") if name_ref and cf.CFStringGetCString(name_ref, buffer, 128, UTF8) else ""
            if name_ref:
                cf.CFRelease(name_ref)
            event = iokit.IOHIDServiceClientCopyEvent(service, TEMPERATURE_EVENT, 0, 0)
            if not event:
                continue
            value = iokit.IOHIDEventGetFloatValue(event, TEMPERATURE_EVENT << 16)
            cf.CFRelease(event)
            if PLAUSIBLE[0] < value < PLAUSIBLE[1]:
                readings.append((name, round(value, 1)))
    except (OSError, ValueError, TypeError):
        return []
    finally:
        for ref in owned:
            if ref:
                cf.CFRelease(ref)
    return readings


def cpu_temperature(readings=None):
    """(celsius, label): the hottest CPU die sensor, like the hot spot Linux reports; None if there is none."""
    readings = read_sensors() if readings is None else readings
    dies = [value for name, value in readings if "tdie" in name.lower()]
    if dies:
        return max(dies), "CPU die (hottest)"
    cpu = [value for name, value in readings if any(word in name.lower() for word in ("cpu", "soc", "tdev"))]
    if cpu:
        return max(cpu), "CPU"
    return None

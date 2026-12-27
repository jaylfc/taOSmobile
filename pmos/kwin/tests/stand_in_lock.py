"""stand_in_lock.py locked|unlocked: answers org.freedesktop.ScreenSaver.GetActive on the session bus. CI only."""
import sys

import dbus
import dbus.mainloop.glib
import dbus.service
from gi.repository import GLib

NAME = "org.freedesktop.ScreenSaver"
LOCKED = {"locked": True, "unlocked": False}[sys.argv[1]]


class Lock(dbus.service.Object):
    @dbus.service.method(NAME, out_signature="b")
    def GetActive(self):
        return LOCKED


dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
bus = dbus.SessionBus()
lock = Lock(bus, "/org/freedesktop/ScreenSaver")
name = dbus.service.BusName(NAME, bus, do_not_queue=True)
print("ready", flush=True)
GLib.MainLoop().run()

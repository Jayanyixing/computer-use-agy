"""Run an optional accessory without foreground activation at app launch."""

from AppKit import (
    NSApplication,
    NSApplicationActivationPolicyAccessory,
    NSApplicationActivationPolicyProhibited,
    NSApplicationDidFinishLaunchingNotification,
)
from Foundation import NSNotificationCenter, NSOperationQueue


def run_accessory(start):
    app = NSApplication.sharedApplication()

    def policy(value):
        if app.activationPolicy() != value and not app.setActivationPolicy_(value):
            raise RuntimeError("Could not establish a nonactivating launch policy.")

    # AppKit may try to activate during finishLaunching. An accessory can still
    # be activated at that point, so defer both the policy change and creation
    # of any window until the next turn of the main run loop.
    policy(NSApplicationActivationPolicyProhibited)
    errors = []

    def begin():
        try:
            policy(NSApplicationActivationPolicyAccessory)
            start()
        except Exception as exc:  # noqa: BLE001 - propagate outside the Cocoa callback.
            errors.append(exc)
            app.stop_(None)

    def launched(_):
        NSOperationQueue.mainQueue().addOperationWithBlock_(begin)

    center = NSNotificationCenter.defaultCenter()
    observer = center.addObserverForName_object_queue_usingBlock_(
        NSApplicationDidFinishLaunchingNotification, app, None, launched)
    try:
        app.run()
    finally:
        center.removeObserver_(observer)
    if errors:
        raise errors[0]

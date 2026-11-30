"""Set only the guarded File Transfer message pane's scroll position.

Requires existing Accessibility permission and the verified WeChat 3.8.8 UI.
Only changes scroll position. No clicks, clipboard, messages, DB or network API.
"""
from __future__ import annotations

import argparse
import ctypes as C
import json
import subprocess

from wechat_ui_capture import guard, resolve, TABLE
from wechat_ui_probe import AX


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    direction = parser.add_mutually_exclusive_group(required=True)
    direction.add_argument('--top', action='store_true', help='Show oldest currently loaded messages')
    direction.add_argument('--bottom', action='store_true', help='Restore latest messages')
    args = parser.parse_args()
    ax = AX()
    try:
        if not ax.ax.AXIsProcessTrusted():
            raise ValueError('Accessibility permission is not granted.')
        pid = int(subprocess.check_output(['pgrep', '-x', 'WeChat'], text=True).strip().splitlines()[0])
        app = ax.ax.AXUIElementCreateApplication(pid)
        ax.refs.append(app)
        window = ax.attr(app, 'AXFocusedWindow')
        guard(ax, window)
        before = len(ax.children(resolve(ax, window, TABLE)))
        scrollbar = resolve(ax, window, [12, 4, 0, 1])
        if ax.text(scrollbar, 'AXRole') != 'AXScrollBar':
            raise ValueError('Unexpected scrollbar role; stopped.')
        name = ax.cf.CFStringCreateWithCString(None, b'AXValue', 0x08000100)
        ax.refs.append(name)
        ax.ax.AXUIElementIsAttributeSettable.argtypes = [C.c_void_p, C.c_void_p, C.POINTER(C.c_bool)]
        ax.ax.AXUIElementIsAttributeSettable.restype = C.c_int
        settable = C.c_bool()
        status = ax.ax.AXUIElementIsAttributeSettable(scrollbar, name, C.byref(settable))
        if status or not settable.value:
            raise ValueError('Scrollbar value is not settable; no action taken.')
        ax.cf.CFNumberCreate.argtypes = [C.c_void_p, C.c_int, C.c_void_p]
        ax.cf.CFNumberCreate.restype = C.c_void_p
        position = C.c_double(0 if args.top else 1)
        value = ax.cf.CFNumberCreate(None, 6, C.byref(position))
        ax.refs.append(value)
        ax.ax.AXUIElementSetAttributeValue.argtypes = [C.c_void_p, C.c_void_p, C.c_void_p]
        ax.ax.AXUIElementSetAttributeValue.restype = C.c_int
        guard(ax, window)
        status = ax.ax.AXUIElementSetAttributeValue(scrollbar, name, value)
        original_status = status
        if status == -25204:
            # Some v3 builds apply the scroll but report cannot-complete.
            # Inspect the postcondition once; never repeat a UI mutation blindly.
            area = ax.geometry(resolve(ax, window, [12, 4, 0]))
            table = ax.geometry(resolve(ax, window, TABLE))
            if area and table:
                difference = table[1] - area[1] if args.top else (table[1] + table[3]) - (area[1] + area[3])
                if abs(difference) <= 2:
                    status = 0
        if status:
            raise ValueError(f'Scroll operation was rejected or unverified (AX status {status}).')
        guard(ax, window)
        print(json.dumps({'action': 'scroll-loaded-top' if args.top else 'restore-latest',
                          'ax_status': original_status,
                          'loaded_children_before': before,
                          'loaded_children_after': len(ax.children(resolve(ax, window, TABLE)))}, indent=2))
    finally:
        ax.close()


if __name__ == '__main__':
    main()

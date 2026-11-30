"""Read-only macOS AX probe; default output is structure/geometry, never text.

Use only with the user's Accessibility consent and WeChat already displaying
File Transfer Assistant. No clicks, keystrokes, clipboard, screenshots or DB IO.
A --path restricts reads to a previously identified subtree in the focused
WeChat window. Text reads skip editable inputs and require --path explicitly.
"""
from __future__ import annotations

import argparse
import ctypes as C
import json
import subprocess

P = C.c_void_p
LONG = C.c_long


class Point(C.Structure):
    _fields_ = [("x", C.c_double), ("y", C.c_double)]


class Size(C.Structure):
    _fields_ = [("width", C.c_double), ("height", C.c_double)]


class AX:
    def __init__(self):
        self.cf = C.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
        self.ax = C.CDLL('/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices')
        signatures = [
            (self.cf, 'CFStringCreateWithCString', P, [P, C.c_char_p, C.c_uint32]),
            (self.cf, 'CFStringGetCString', C.c_bool, [P, P, LONG, C.c_uint32]),
            (self.cf, 'CFStringGetLength', LONG, [P]),
            (self.cf, 'CFGetTypeID', C.c_ulong, [P]),
            (self.cf, 'CFStringGetTypeID', C.c_ulong, []),
            (self.cf, 'CFArrayGetTypeID', C.c_ulong, []),
            (self.cf, 'CFArrayGetCount', LONG, [P]),
            (self.cf, 'CFArrayGetValueAtIndex', P, [P, LONG]),
            (self.cf, 'CFRelease', None, [P]),
            (self.ax, 'AXIsProcessTrusted', C.c_bool, []),
            (self.ax, 'AXUIElementCreateApplication', P, [C.c_int]),
            (self.ax, 'AXUIElementCopyAttributeValue', C.c_int, [P, P, C.POINTER(P)]),
            (self.ax, 'AXValueGetValue', C.c_bool, [P, C.c_int, P]),
        ]
        for library, name, restype, argtypes in signatures:
            fn = getattr(library, name)
            fn.restype, fn.argtypes = restype, argtypes
        self.refs = []
        self.names = {}

    def close(self):
        for ref in reversed(self.refs):
            self.cf.CFRelease(ref)
        self.refs.clear()

    def attr(self, element, name):
        if name not in self.names:
            self.names[name] = self.cf.CFStringCreateWithCString(None, name.encode(), 0x08000100)
            self.refs.append(self.names[name])
        value = P()
        status = self.ax.AXUIElementCopyAttributeValue(element, self.names[name], C.byref(value))
        if status != 0 or not value.value:
            return None
        self.refs.append(value.value)
        return value.value

    def string(self, ref):
        if not ref or self.cf.CFGetTypeID(ref) != self.cf.CFStringGetTypeID():
            return None
        buffer = C.create_string_buffer(self.cf.CFStringGetLength(ref) * 4 + 1)
        if self.cf.CFStringGetCString(ref, buffer, len(buffer), 0x08000100):
            return buffer.value.decode('utf-8')
        return None

    def text(self, element, name):
        return self.string(self.attr(element, name))

    def children(self, element):
        array = self.attr(element, 'AXChildren')
        if not array or self.cf.CFGetTypeID(array) != self.cf.CFArrayGetTypeID():
            return []
        return [self.cf.CFArrayGetValueAtIndex(array, i) for i in range(self.cf.CFArrayGetCount(array))]

    def geometry(self, element):
        position, size = self.attr(element, 'AXPosition'), self.attr(element, 'AXSize')
        point, dimensions = Point(), Size()
        if (position and size and self.ax.AXValueGetValue(position, 1, C.byref(point))
                and self.ax.AXValueGetValue(size, 2, C.byref(dimensions))):
            return [point.x, point.y, dimensions.width, dimensions.height]
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--path', help='Slash-separated child indexes, relative to focused WeChat window')
    parser.add_argument('--header-path', help='Re-check this header is File Transfer before selected text reads')
    parser.add_argument('--depth', type=int, default=3)
    parser.add_argument('--max-nodes', type=int, default=120)
    parser.add_argument('--text', action='store_true', help='Read text only from selected non-editable subtree')
    args = parser.parse_args()
    if args.text and not args.path:
        parser.error('--text requires an explicitly selected --path')
    if not 0 <= args.depth <= 12 or not 1 <= args.max_nodes <= 500:
        parser.error('depth must be 0..12 and max-nodes 1..500')
    ax = AX()
    try:
        if not ax.ax.AXIsProcessTrusted():
            raise ValueError('Accessibility permission is not granted; no prompt was requested.')
        result = subprocess.run(['pgrep', '-x', 'WeChat'], capture_output=True, text=True)
        if result.returncode != 0:
            raise ValueError('WeChat is not running or process lookup failed.')
        pid = int(result.stdout.strip().splitlines()[0])
        app = ax.ax.AXUIElementCreateApplication(pid)
        ax.refs.append(app)
        window = ax.attr(app, 'AXFocusedWindow')
        if not window:
            raise ValueError('WeChat did not expose a focused window through Accessibility.')
        def resolve(path):
            current = window
            for index in path.split('/'):
                current = ax.children(current)[int(index)]
            return current

        if args.header_path:
            header = resolve(args.header_path)
            header_text = ax.text(header, 'AXValue') or ax.text(header, 'AXTitle')
            if header_text not in {'File Transfer', 'File Transfer Assistant', '文件传输助手'}:
                raise ValueError('The selected conversation header is no longer File Transfer; stopped.')
        element = resolve(args.path) if args.path else window
        prefix = args.path or ''
        nodes = []

        def walk(current, path, depth):
            if len(nodes) >= args.max_nodes:
                return
            role = ax.text(current, 'AXRole')
            children = ax.children(current)
            entry = {'path': path or 'root', 'role': role, 'bounds': ax.geometry(current), 'children': len(children)}
            if args.text and role not in {'AXTextField', 'AXTextArea', 'AXSearchField', 'AXComboBox'}:
                for name in ('AXTitle', 'AXDescription', 'AXValue'):
                    value = ax.text(current, name)
                    if value:
                        entry[name] = value
            nodes.append(entry)
            if depth < args.depth and not (args.text and role in {'AXTextField', 'AXTextArea', 'AXSearchField', 'AXComboBox'}):
                for i, child in enumerate(children):
                    walk(child, f'{path}/{i}'.lstrip('/'), depth + 1)
        walk(element, prefix, 0)
        print(json.dumps({'pid': pid, 'mode': 'selected-subtree-text' if args.text else 'structure-only', 'nodes': nodes}, ensure_ascii=False, indent=2))
    except (ValueError, IndexError) as exc:
        print(json.dumps({'error': str(exc)}, ensure_ascii=False))
        return 2
    finally:
        ax.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

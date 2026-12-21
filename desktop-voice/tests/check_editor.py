"""Exercise the actual GTK editor on a private, unconnected Broadway display."""
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import sys
import subprocess
import time

if __name__ == '__main__' and '--private' not in sys.argv:
    with TemporaryDirectory() as tmp:
        env = {'HOME': tmp, 'XDG_RUNTIME_DIR': tmp, 'GBOARD_VOICE_RIME': tmp,
               'BROADWAY_DISPLAY': ':77', 'GDK_BACKEND': 'broadway',
               'GSETTINGS_BACKEND': 'memory', 'GTK_IM_MODULE': 'simple', 'NO_AT_BRIDGE': '1',
               'PATH': os.defpath, 'LANG': 'C.UTF-8'}
        with subprocess.Popen(['broadwayd', '--unixsocket', tmp + '/view', ':77'], env=env) as display:
            try:
                time.sleep(.25)
                assert display.poll() is None
                subprocess.run([sys.executable, '-B', __file__, '--private'], check=True, timeout=7, env=env)
            finally:
                display.terminate()
elif __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import gi
    gi.require_version('Gtk', '3.0')
    from gi.repository import Gtk, GLib
    from worker.words import editor, entries
    root = Path(os.environ['GBOARD_VOICE_RIME'])
    passed = []

    def run():
        try:
            window, = Gtk.Window.list_toplevels()
            box, = window.get_children()
            _, grid, actions, _, status = box.get_children()
            for i, value in enumerate(['SkyKit', 'sky kid', 'skykit']):
                grid.get_child_at(1, i).set_text(value)
            actions.get_children()[0].clicked()
            assert list(entries(root)) == [('SkyKit', 'skykit', 'sky kid', '已记住')], status.get_text()
            passed.append(True)
        finally:
            Gtk.main_quit()
    GLib.timeout_add(300, run)
    editor(root)
    assert passed
    print('PASS  Isolated GTK personal terms editor')

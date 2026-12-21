"""Manage explicitly confirmed terms and separate corrections learned from edits."""
import argparse
import os
import sys

from . import adaptive
from .vocabulary import personal, readings, rime_dir, spelling, update


SOURCES = {'manual': '手动确认', 'learned': '改字学习'}


def add(root, word, code='', heard=''):
    word = word.strip()
    code = code.strip().lower() or spelling(word, readings(root))
    update(root, [(word, code, heard.strip(), 3)])


def records(root):
    """Yield display fields followed by the source key used for deletion."""
    for (word, code, alias), (score, _) in personal(root).items():
        status = '已记住' if score > 0 else '保留原文'
        yield word, code, alias if alias != word.lower() else '', status, 'manual'
    for word, code, heard, score in adaptive.entries(root):
        status = '按语境纠正' if score >= 2 else '仅作候选' if score == 1 else '已抑制'
        yield word, code, heard, status, 'learned'


def entries(root):
    for row in records(root):
        yield row[:4]


def forget(root, word, source=None):
    """A selected row belongs to exactly one store, even for identical spellings."""
    if source is None:
        matches = {row[-1] for row in records(root) if row[0] == word}
        if len(matches) > 1:
            raise ValueError('同名词条有两个来源，请指定 --source manual（手动确认）或 --source learned（改字学习）。')
        if not matches:
            return
        source = matches.pop()
    if source == 'learned':
        adaptive.forget(root, word)
    elif source == 'manual':
        update(root, forget=word)
    else:
        raise ValueError('未知词条来源')


def editor(root):
    import gi
    gi.require_version('Gtk', '3.0')
    from gi.repository import Gtk

    window = Gtk.Window(title='本地语音词库')
    window.set_default_size(720, 460)
    window.set_border_width(18)
    window.connect('destroy', Gtk.main_quit)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    window.add(box)
    left = lambda text: Gtk.Label(label=text, xalign=0)
    box.pack_start(left('语音别名仅保存在本机。键盘选中的中文词按现有设置同步。'), False, False, 0)
    grid = Gtk.Grid(column_spacing=10, row_spacing=9)
    box.pack_start(grid, False, False, 0)
    fields = []
    for i, (label, example) in enumerate([('标准写法', '例如 OpenVINO 或 星桥SDK'),
                                          ('常见误识别', '例如 open we know，可留空'),
                                          ('键盘编码', '例如 openvino，留空自动生成')]):
        entry = Gtk.Entry(hexpand=True, placeholder_text=example)
        fields.append(entry)
        grid.attach(left(label), 0, i, 1, 1)
        grid.attach(entry, 1, i, 1, 1)
    actions = Gtk.Box(spacing=10)
    box.pack_start(actions, False, False, 0)
    save = Gtk.Button(label='记住词条')
    save.get_style_context().add_class('suggested-action')
    remove = Gtk.Button(label='忘记所选来源的词', sensitive=False)
    clear = Gtk.Button(label='清空改字学习')
    reload_button = Gtk.Button(label='刷新')
    for button in (save, remove, clear, reload_button):
        actions.pack_start(button, False, False, 0)
    # The hidden key routes an action independently of its translated label.
    model = Gtk.ListStore(str, str, str, str, str, str)
    view = Gtk.TreeView(model=model)
    for i, name in enumerate(('写法', '编码', '误识别', '状态', '来源')):
        column = Gtk.TreeViewColumn(name, Gtk.CellRendererText(), text=i)
        column.set_expand(i < 3)
        view.append_column(column)
    scroller = Gtk.ScrolledWindow()
    scroller.add(view)
    box.pack_start(scroller, True, True, 0)
    status = left('')
    status.set_line_wrap(True)
    box.pack_start(status, False, False, 0)

    def refresh():
        model.clear()
        for word, code, alias, state, source in records(root):
            model.append((word, code, alias, state, SOURCES[source], source))

    def selected(selection):
        _, it = selection.get_selected()
        remove.set_sensitive(it is not None)

    def confirmed(question, note):
        dialog = Gtk.MessageDialog(transient_for=window, modal=True,
                                   buttons=Gtk.ButtonsType.OK_CANCEL, text=question)
        dialog.format_secondary_text(note)
        dialog.set_default_response(Gtk.ResponseType.CANCEL)
        try:
            return dialog.run() == Gtk.ResponseType.OK
        finally:
            dialog.destroy()

    def change(button):
        try:
            if button == save:
                word, alias, code = [entry.get_text() for entry in fields]
                add(root, word, code, alias)
                for entry in fields:
                    entry.set_text('')
                status.set_text('已保存，下次语音输入和拼音查询时生效。')
            elif button == remove:
                _, it = view.get_selection().get_selected()
                if it is None:
                    return
                word, source = model[it][0], model[it][5]
                if not confirmed(f'忘记「{word}」的全部{SOURCES[source]}记录？',
                                 '仅删除该来源的词和别名，保留其他来源的同名词条。'):
                    return
                forget(root, word, source)
                status.set_text(f'已移除「{word}」的{SOURCES[source]}记录。')
            elif button == clear:
                if not confirmed('清空全部改字学习记录？', '此操作无法撤销。手动确认的词条和别名会保留。'):
                    return
                adaptive.clear(root)
                status.set_text('已清空改字学习记录，手动确认的词条仍保留。')
            else:
                status.set_text('')
            refresh()
        except (OSError, ValueError) as error:
            status.set_text(str(error))

    view.get_selection().connect('changed', selected)
    for button in (save, remove, clear, reload_button):
        button.connect('clicked', change)
    try:
        refresh()
    except (OSError, ValueError) as error:
        status.set_text(str(error))
    window.show_all()
    Gtk.main()


def main(argv=None):
    parser = argparse.ArgumentParser(description='本地语音词库，不指定参数则打开编辑器')
    command = parser.add_subparsers(dest='action')
    remember = command.add_parser('remember')
    remember.add_argument('word')
    remember.add_argument('--code', default='')
    remember.add_argument('--heard', default='')
    remove = command.add_parser('forget', help='忘记一个词及其同来源别名')
    remove.add_argument('word')
    remove.add_argument('--source', choices=SOURCES, help='manual 为手动确认，learned 为改字学习')
    command.add_parser('list', help='列出写法、编码、误识别、状态及来源（manual 手动确认，learned 改字学习）')
    command.add_parser('clear-learned', help='清空改字学习记录，保留手动确认的词条')
    args = parser.parse_args(argv)
    root = rime_dir()
    try:
        if args.action == 'remember':
            add(root, args.word, args.code, args.heard)
        elif args.action == 'forget':
            forget(root, args.word, args.source)
        elif args.action == 'clear-learned':
            adaptive.clear(root)
        elif args.action == 'list':
            for row in records(root):
                print(*row, sep='\t')
        else:
            editor(root)
    except (ValueError, OSError) as error:
        sys.exit(str(error))


if __name__ == '__main__':
    os.umask(0o077)
    main()

"""Check dictionary management without opening a display or touching a real dictionary."""
from contextlib import redirect_stdout
from io import StringIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from worker import words
from worker.vocabulary import FILE, personal


class DictionarySources(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.enterContext(patch.dict(os.environ, {'GBOARD_VOICE_RIME': directory.name}))
        self.manual = self.root / FILE
        self.adaptive = self.enterContext(patch.object(words, 'adaptive'))
        self.edits = [('SkyKit', 'skykit', 'sky kid', 2), ('星桥', '', '兴桥', 1),
                      ('PyTorch', 'pytorch', 'pie torch', 0), ('NPU', 'npu', 'en pee you', -1)]
        self.adaptive.entries.side_effect = lambda root: iter(self.edits)
        self.adaptive.forget.side_effect = self.forget_edits
        self.adaptive.clear.side_effect = lambda root: self.edits.clear()

    def forget_edits(self, root, word):
        self.assertEqual(root, self.root)
        self.edits[:] = [entry for entry in self.edits if entry[0] != word]

    def remember(self):
        words.main(['remember', 'SkyKit', '--code', 'skykit', '--heard', 'sky kid'])
        return self.manual.read_bytes()

    def test_list_separates_sources_and_all_learning_states(self):
        self.remember()
        output = StringIO()
        with redirect_stdout(output):
            words.main(['list'])
        self.assertEqual(output.getvalue().splitlines(), [
            'SkyKit\tskykit\tsky kid\t已记住\tmanual',
            'SkyKit\tskykit\tsky kid\t按语境纠正\tlearned',
            '星桥\t\t兴桥\t仅作候选\tlearned',
            'PyTorch\tpytorch\tpie torch\t已抑制\tlearned',
            'NPU\tnpu\ten pee you\t已抑制\tlearned',
        ])
        self.adaptive.entries.assert_called_once_with(self.root)
        self.assertEqual(next(words.entries(self.root)), ('SkyKit', 'skykit', 'sky kid', '已记住'))

    def test_ambiguous_forget_requires_source(self):
        original = self.remember()
        with self.assertRaisesRegex(SystemExit, '--source'):
            words.main(['forget', 'SkyKit'])
        self.adaptive.forget.assert_not_called()
        self.assertEqual(self.manual.read_bytes(), original)
        words.main(['forget', 'SkyKit', '--source', 'learned'])
        self.adaptive.forget.assert_called_once_with(self.root, 'SkyKit')
        self.assertEqual(self.manual.read_bytes(), original)
        self.assertEqual([r[4] for r in words.records(self.root) if r[0] == 'SkyKit'], ['manual'])

    def test_manual_forget_retains_correction(self):
        self.remember()
        words.main(['forget', 'SkyKit', '--source', 'manual'])
        self.assertFalse(personal(self.root))
        self.adaptive.forget.assert_not_called()
        self.assertEqual([r[4] for r in words.records(self.root) if r[0] == 'SkyKit'], ['learned'])

    def test_unambiguous_learned_word_without_keyboard_code(self):
        words.main(['forget', '星桥'])
        self.adaptive.forget.assert_called_once_with(self.root, '星桥')
        self.assertFalse(self.manual.exists())

    def test_missing_word_does_not_create_any_dictionary(self):
        words.main(['forget', 'Unknown'])
        self.adaptive.forget.assert_not_called()
        self.assertFalse(list(self.root.iterdir()))

    def test_clear_only_learned(self):
        original = self.remember()
        words.main(['clear-learned'])
        self.adaptive.clear.assert_called_once_with(self.root)
        self.assertEqual(self.manual.read_bytes(), original)
        self.assertEqual(list(words.entries(self.root)), [('SkyKit', 'skykit', 'sky kid', '已记住')])
        words.main(['forget', 'SkyKit'])
        self.assertFalse(personal(self.root))

    def test_unreadable_learned_store_does_not_trigger_manual_forget(self):
        original = self.remember()
        self.adaptive.entries.side_effect = ValueError('读取失败')
        with self.assertRaisesRegex(SystemExit, '读取失败'):
            words.main(['forget', 'SkyKit'])
        self.adaptive.forget.assert_not_called()
        self.assertEqual(self.manual.read_bytes(), original)

    def test_editor_selection_and_clear_confirmations(self):
        # Mock the GTK namespace, including Gtk.main and the confirmation dialog.
        # No GUI toolkit is loaded and no display connection can be made.
        original = self.remember()
        gtk = MagicMock()
        buttons = {}
        gtk.Button.side_effect = lambda label, **kw: buttons.setdefault(label, MagicMock())
        model = gtk.ListStore.return_value = []
        dialog = gtk.MessageDialog.return_value
        with patch.dict('sys.modules', {'gi': MagicMock(), 'gi.repository': SimpleNamespace(Gtk=gtk)}):
            words.editor(self.root)

        def click(label):
            button = buttons[label]
            button.connect.call_args.args[1](button)

        self.assertEqual([row[4] for row in model[:2]], ['手动确认', '改字学习'])
        gtk.TreeView.return_value.get_selection.return_value.get_selected.return_value = model, 1
        dialog.run.return_value = gtk.ResponseType.CANCEL
        click('忘记所选来源的词')
        click('清空改字学习')
        self.adaptive.forget.assert_not_called()
        self.adaptive.clear.assert_not_called()
        dialog.set_default_response.assert_called_with(gtk.ResponseType.CANCEL)
        dialog.run.return_value = gtk.ResponseType.OK
        click('忘记所选来源的词')
        self.adaptive.forget.assert_called_once_with(self.root, 'SkyKit')
        click('清空改字学习')
        self.adaptive.clear.assert_called_once_with(self.root)
        self.assertEqual(self.manual.read_bytes(), original)
        self.assertEqual(len(model), 1)
        self.assertEqual(model[0][4], '手动确认')


if __name__ == '__main__':
    unittest.main()

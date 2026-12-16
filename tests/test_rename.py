"""Exercise both names with temporary installations and a simulated systemd."""
import contextlib
import hashlib
import io
from pathlib import Path
import subprocess
import tempfile
import types
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / 'genlinks.sh'
source = SCRIPT.read_text().split("<<'PYTHON'\n", 1)[1].rsplit('\nPYTHON', 1)[0]
app = types.ModuleType('genlinks')
exec(compile(source, str(SCRIPT), 'exec'), app.__dict__)


class RenameTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        base = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        for attr, name in [('CURRENT', 'genlinks'), ('LEGACY', 'genliks')]:
            stack.enter_context(patch.object(app, attr, app.Installation(name, base)))
        for path in (app.CURRENT.root, app.CURRENT.unit, app.CURRENT.lock, app.CURRENT.private_state):
            path.parent.mkdir(parents=True, exist_ok=True)
        stack.enter_context(patch.object(app, 'SYSTEMD_RUNTIME', base / 'run'))
        stack.enter_context(patch.object(app.os, 'geteuid', return_value=0))
        stack.enter_context(patch.object(app.platform, 'machine', return_value='x86_64'))
        stack.enter_context(patch.object(app, 'check_config'))
        self.ready = stack.enter_context(patch.object(app, 'ready', return_value=None))
        self.control = stack.enter_context(patch.object(app, 'control'))
        self.control.return_value = subprocess.CompletedProcess([], 0, 'systemd 257')
        self.output = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        stack.enter_context(contextlib.redirect_stderr(self.output))

    def command(self, *args):
        with patch.object(app.sys, 'argv', ['genlinks.sh', *args]):
            app.main()

    def test_fresh_install_selects_genlinks(self):
        self.assertIs(app.detect_installation(), app.CURRENT)
        self.assertEqual(app.CURRENT.unit.name, 'genlinks.service')
        self.assertIn('User=genlinks\n', app.CURRENT.service)
        self.assertIn('WorkingDirectory=/var/lib/genlinks\n', app.CURRENT.service)
        self.assertIn('ExecStart=/opt/genlinks/sing-box ', app.CURRENT.service)
        self.assertNotIn('genliks', app.CURRENT.service)

    def test_reuse_old_deployment_and_export_in_place(self):
        inst = app.LEGACY
        # The old manager compares its service file byte for byte (main, 61519ab).
        self.assertEqual(hashlib.sha256(inst.service.encode()).hexdigest(),
                         '800d17943ddff4099b1c61024fbf4be6f74e4bd71ba357a86e6d9e1d8e657dd7')
        inst.unit.write_text(inst.service)
        inst.root.mkdir()
        private = inst.root / 'private'
        settings = app.new_settings('node.example', ['hysteria2', 'ss'])
        files = app.stage(private, settings)
        before = {p: p.read_bytes() for p in [inst.unit, *private.glob('*.json')]}
        with patch.object(app, 'create_installation') as create:
            self.command('install')
            create.assert_not_called()
        self.control.assert_any_call('enable', 'genliks.service')
        self.ready.assert_called_once_with(inst, settings)
        (private / 'clients/links.txt').unlink()
        self.command('export')
        for name, data in files.items():
            self.assertEqual((private / 'clients' / name).read_text(), data)
        self.assertEqual(before, {p: p.read_bytes() for p in before})
        self.assertFalse(app.CURRENT.present())

    def test_partial_legacy_state_blocks_install(self):
        app.LEGACY.state.symlink_to(app.LEGACY.private_state)
        with patch.object(app, 'create_installation') as create, self.assertRaises(ValueError):
            self.command('install')
        create.assert_not_called()
        self.assertFalse(app.CURRENT.present())

    def test_conflict_refuses_to_choose_or_remove_either(self):
        app.CURRENT.root.mkdir()
        app.LEGACY.unit.touch()
        for action in ['install', 'cert', 'export', 'uninstall']:
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, '同时发现'):
                self.command(action)
        with patch.object(app, 'report') as report:
            self.command('check')
        report.assert_called_once()
        self.assertIn('证书检查跳过', self.output.getvalue())
        self.ready.assert_not_called()
        self.assertTrue(all(c.args == ('--version',) for c in self.control.call_args_list))
        self.assertTrue(app.CURRENT.root.exists() and app.LEGACY.unit.exists())

    def test_legacy_lock_prevents_concurrent_changes(self):
        app.LEGACY.root.mkdir()
        with app.LEGACY.lock.open('a') as lock:
            app.fcntl.flock(lock, app.fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                self.command('install')

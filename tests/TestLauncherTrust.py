import json
import os
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src import quick_launch as ql


OFFICIAL_SUBJECT = (
    'CN=上海乐元素世界科技有限公司, O=上海乐元素世界科技有限公司, '
    'L=上海, S=上海, C=CN'
)
GLOBAL_SUBJECT = (
    'CN=ELEMENTA GAMES PTE. LTD., O=ELEMENTA GAMES PTE. LTD., '
    'L=Singapore, S=Singapore, C=SG'
)


class TestLauncherTrust(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.launcher = os.path.join(self.temp.name, ql.LAUNCHER_EXE_NAME)
        with open(self.launcher, 'wb') as f:
            f.write(b'MZ placeholder')
        ql._launcher_trust_cache.clear()
        self.addCleanup(ql._launcher_trust_cache.clear)

    def trust(self, **overrides):
        values = {
            'status': 'Valid',
            'subject': OFFICIAL_SUBJECT,
            'product': 'SilverPalace Launcher',
        }
        values.update(overrides)
        return ql.LauncherTrust(**values)

    def test_accepts_valid_official_identity_and_caches_by_file_state(self):
        with patch.object(ql, '_query_launcher_trust', return_value=self.trust()) as query:
            ql.verify_launcher_exe(self.launcher)
            ql.verify_launcher_exe(self.launcher)
        query.assert_called_once_with(os.path.abspath(self.launcher))

    def test_accepts_cn_and_global_official_identities(self):
        cases = (
            (OFFICIAL_SUBJECT, 'SilverPalace Launcher'),
            (GLOBAL_SUBJECT, 'SilverPalaceGlobal Launcher'),
        )
        for subject, product in cases:
            with self.subTest(subject=subject, product=product):
                ql._launcher_trust_cache.clear()
                with patch.object(
                    ql, '_query_launcher_trust',
                    return_value=self.trust(subject=subject, product=product),
                ):
                    ql.verify_launcher_exe(self.launcher)

    def test_changed_file_is_verified_again(self):
        with patch.object(ql, '_query_launcher_trust', return_value=self.trust()) as query:
            ql.verify_launcher_exe(self.launcher)
            with open(self.launcher, 'ab') as f:
                f.write(b' update')
            ql.verify_launcher_exe(self.launcher)
        self.assertEqual(query.call_count, 2)

    def test_rejects_invalid_signature_bad_publisher_and_bad_product(self):
        cases = (
            ('NotSigned', OFFICIAL_SUBJECT, 'SilverPalace Launcher', '签名无效'),
            ('HashMismatch', OFFICIAL_SUBJECT, 'SilverPalace Launcher', '签名无效'),
            ('Valid', 'CN=Example Publisher, O=Example', 'SilverPalace Launcher', '发布者不匹配'),
            ('Valid', OFFICIAL_SUBJECT, 'Not Silver Palace', '产品信息不匹配'),
        )
        for status, subject, product, message in cases:
            with self.subTest(status=status, subject=subject, product=product):
                with patch.object(
                    ql, '_query_launcher_trust',
                    return_value=self.trust(status=status, subject=subject, product=product),
                ):
                    with self.assertRaises(ql.QuickLaunchError) as raised:
                        ql.verify_launcher_exe(self.launcher)
                self.assertIn(message, str(raised.exception))
                self.assertNotIn(self.launcher, ql._launcher_trust_cache)

    def test_missing_file_is_rejected_without_calling_signature_query(self):
        with patch.object(ql, '_query_launcher_trust') as query:
            with self.assertRaises(ql.QuickLaunchError):
                ql.verify_launcher_exe(os.path.join(self.temp.name, 'missing.exe'))
        query.assert_not_called()

    def test_discovery_rejects_untrusted_first_candidate_without_fallback(self):
        other = os.path.join(self.temp.name, 'Other')
        os.makedirs(other)
        good = os.path.join(other, ql.LAUNCHER_EXE_NAME)
        with open(good, 'wb') as f:
            f.write(b'MZ good')
        calls = []

        def query(path):
            calls.append(path)
            return self.trust(status='NotSigned') if path == os.path.abspath(self.launcher) else self.trust()

        with patch.object(ql, '_query_launcher_trust', side_effect=query), \
                patch.object(ql, '_registry_install_roots', return_value=[other]), \
                patch.object(ql, '_default_install_roots', return_value=[]), \
                patch.object(ql, 'running_launcher_exe', return_value=None), \
                patch.object(ql, 'running_game_exe', return_value=None), \
                patch.dict(os.environ, {'SILVER_PALACE_LAUNCHER_PATH': self.launcher}, clear=False):
            with self.assertRaises(ql.QuickLaunchError):
                ql.discover_launcher_exe()
        self.assertEqual(calls, [os.path.abspath(self.launcher)])

    def test_registry_default_and_running_candidates_are_verified(self):
        with patch.object(ql, '_query_launcher_trust', return_value=self.trust()) as query, \
                patch.object(ql, '_registry_install_roots', return_value=[self.temp.name]), \
                patch.object(ql, '_default_install_roots', return_value=[]), \
                patch.object(ql, 'running_launcher_exe', return_value=None), \
                patch.object(ql, 'running_game_exe', return_value=None), \
                patch.dict(os.environ, {'SILVER_PALACE_LAUNCHER_PATH': ''}, clear=False):
            self.assertEqual(ql.discover_launcher_exe(), os.path.abspath(self.launcher))
        self.assertEqual(query.call_count, 1)

        process = SimpleNamespace(info={
            'name': ql.LAUNCHER_UI_EXE_NAME, 'pid': 4242, 'exe': self.launcher,
        })
        fake_psutil = SimpleNamespace(process_iter=lambda attrs: iter([process]))
        with patch.object(ql, '_query_launcher_trust', return_value=self.trust(status='NotSigned')) as query, \
                patch.dict('sys.modules', {'psutil': fake_psutil}):
            ql._launcher_trust_cache.clear()
            with self.assertRaises(ql.QuickLaunchError):
                ql.running_launcher_exe()
        query.assert_called_once()

    def test_configured_invalid_path_does_not_discover_or_fall_back(self):
        with patch.object(ql, '_query_launcher_trust', return_value=self.trust(status='HashMismatch')), \
                patch.object(ql, '_configured_game_path', return_value=self.temp.name), \
                patch.object(ql, 'discover_launcher_exe') as discover:
            with self.assertRaises(ql.QuickLaunchError):
                ql.resolve_launcher_exe()
        discover.assert_not_called()

    def test_launch_launcher_rejects_untrusted_file_before_starting_process(self):
        with patch.object(ql, '_query_launcher_trust', return_value=self.trust(status='NotSigned')), \
                patch.object(ql.subprocess, 'Popen') as popen:
            with self.assertRaises(ql.QuickLaunchError):
                ql.launch_launcher(self.launcher)
        popen.assert_not_called()

    def test_launch_launcher_starts_verified_file(self):
        process = Mock()
        with patch.object(ql, '_query_launcher_trust', return_value=self.trust()), \
                patch.object(ql.subprocess, 'Popen', return_value=process) as popen:
            self.assertIs(ql.launch_launcher(self.launcher), process)
        popen.assert_called_once()

    def test_query_parses_windows_json_and_never_puts_path_in_script(self):
        completed = subprocess.CompletedProcess(
            args=[], returncode=0,
            stdout=json.dumps({
                'status': 'Valid', 'subject': OFFICIAL_SUBJECT,
                'product': 'SilverPalace Launcher',
            }),
            stderr='',
        )
        with patch.object(ql.os, 'name', 'nt'), \
                patch.object(ql.subprocess, 'run', return_value=completed) as run:
            trust = ql._query_launcher_trust(r'C:\Path With Spaces\Launcher.exe')
        self.assertEqual(trust.status, 'Valid')
        args = run.call_args.args[0]
        self.assertIn('-NoProfile', args)
        self.assertIn('-ExecutionPolicy', args)
        self.assertIn('Import-Module Microsoft.PowerShell.Security', ' '.join(args))
        self.assertNotIn(r'C:\Path With Spaces\Launcher.exe', ' '.join(args))
        self.assertEqual(run.call_args.kwargs['env']['OK_SPA_VERIFY_LAUNCHER'],
                         r'C:\Path With Spaces\Launcher.exe')

    def test_query_strips_inherited_powershell7_module_path(self):
        completed = subprocess.CompletedProcess(
            args=[], returncode=0,
            stdout=json.dumps({
                'status': 'Valid', 'subject': OFFICIAL_SUBJECT,
                'product': 'SilverPalace Launcher',
            }),
            stderr='',
        )
        with patch.dict(os.environ, {
            'PSModulePath': r'C:\Program Files\PowerShell\7\Modules',
            'SystemRoot': r'C:\Windows',
            'ProgramFiles': r'C:\Program Files',
        }, clear=False), patch.object(ql.os, 'name', 'nt'), \
                patch.object(ql.subprocess, 'run', return_value=completed) as run:
            ql._query_launcher_trust(self.launcher)
        env = run.call_args.kwargs['env']
        self.assertNotIn('PowerShell\\7', env['PSModulePath'])
        modules = [os.path.normcase(path) for path in env['PSModulePath'].split(os.pathsep)]
        self.assertIn(os.path.normcase(r'C:\Windows\System32\WindowsPowerShell\v1.0\Modules'), modules)
        self.assertIn(os.path.normcase(r'C:\Program Files\WindowsPowerShell\Modules'), modules)

    def test_query_failure_reports_first_error_line_and_logs_full_stderr(self):
        stderr = (
            'Get-AuthenticodeSignature : Could not load module.\n'
            'At line:1 char:1\n'
            '+ Get-AuthenticodeSignature -LiteralPath $p;\n'
            '+ ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~\n'
            '    + CategoryInfo : ResourceUnavailable: (Microsoft.PowerShell.Security) [], '
            'CommandNotFoundException\n'
            '    + FullyQualifiedErrorId : CouldNotAutoloadMatchingModule\n'
        )
        completed = subprocess.CompletedProcess(
            args=[], returncode=1, stdout='', stderr=stderr,
        )
        with patch.object(ql.os, 'name', 'nt'), \
                patch.object(ql.subprocess, 'run', return_value=completed), \
                patch.object(ql.logger, 'warning') as warning:
            with self.assertRaises(OSError) as raised:
                ql._query_launcher_trust(self.launcher)
        message = str(raised.exception)
        self.assertIn('Get-AuthenticodeSignature : Could not load module.', message)
        self.assertIn('CouldNotAutoloadMatchingModule', message)
        warning.assert_called_once()
        self.assertIn('CategoryInfo', warning.call_args.args[0])

    def test_subject_common_name_handles_escaped_characters(self):
        self.assertEqual(
            ql._subject_common_name(r'CN=Example\, Publisher, O=Example'),
            'Example, Publisher',
        )
        self.assertEqual(ql._subject_common_name('O=Example'), '')


if __name__ == '__main__':
    unittest.main()

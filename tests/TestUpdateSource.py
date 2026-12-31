import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src import update_source as us
from pyappify import package_update as real_package_update


class FakeConfig(dict):
    def __init__(self, initial):
        super().__init__(initial)
        self.writes = 0

    def __setitem__(self, key, value):
        self.writes += 1
        super().__setitem__(key, value)


class FakeUpdateError(Exception):
    pass


class FakeMirrorError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def fake_module(github=None, http=None, mirror=None, plan=None, update=None):
    module = SimpleNamespace()
    module.PackageUpdateError = FakeUpdateError
    module.MirrorChyanError = FakeMirrorError
    module.SOURCE_GITHUB = 'github'
    module.SOURCE_MIRRORCHYAN = 'mirrorchyan'
    module.SOURCE_HTTP = 'http'
    module._cdk = lambda app_dir: ''
    module.find_app_dir = lambda: '/app'
    module._github_versions = github or (lambda *args, **kwargs: {'v1': []})
    module._http_versions = http or (lambda *args, **kwargs: {'v1': []})
    module._mirrorchyan_versions = mirror or (lambda *args, **kwargs: {'v1': []})

    def get_version_list(*args, **kwargs):
        ordered = module._ordered_sources(module.find_app_dir(), [{'type': 'mirrorchyan'}, {'type': 'github'}])
        errors = []
        for source in ordered:
            try:
                if source['type'] == 'mirrorchyan':
                    return module._mirrorchyan_versions(source, {}, 'v0', '/app', 10)
                return module._github_versions(source, {}, True, 10, 10)
            except Exception as error:
                errors.append(f"{source['type']}: {error}")
        raise module.PackageUpdateError('No update source answered ({})'.format('; '.join(errors)))

    module.get_version_list = get_version_list
    module._ordered_sources = lambda app_dir, sources: list(sources)
    module._package_plan = plan or (lambda app_dir, package, version, timeout: ([('u', 's', 'full', 'github')], []))
    module.update_to_version = update or (lambda *args, **kwargs: {'updated': True})
    return module


class TestUpdateSource(unittest.TestCase):
    def setUp(self):
        self.fake = FakeConfig({us.STORAGE_KEY: us.SOURCE_AUTO})
        us._storage = self.fake
        us.clear_last_flow()
        patcher = patch('src.ui_text.tr', side_effect=lambda zh, en, zh_tw=None: en)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        us.uninstall_update_source_routing()
        us._storage = None
        us.clear_last_flow()

    def test_preference_defaults_to_auto_and_validates(self):
        self.assertEqual(us.saved_preference(), 'auto')
        self.assertEqual(us.save_preference('GitHub'), 'github')
        self.assertEqual(self.fake[us.STORAGE_KEY], 'github')
        writes = self.fake.writes
        self.assertEqual(us.save_preference('github'), 'github')
        self.assertEqual(self.fake.writes, writes)
        self.assertEqual(us.save_preference('mirrorchyan'), 'mirrorchyan')
        self.assertEqual(us.save_preference(''), 'auto')
        with self.assertRaises(ValueError):
            us.save_preference('http')
        with self.assertRaises(ValueError):
            us.validate_preference('mirrorchyan', ['github', 'mirrorchyan'], False)
        with self.assertRaises(ValueError):
            us.validate_preference('github', ['mirrorchyan'], True)
        self.assertEqual(us.validate_preference('mirrorchyan', ['github', 'mirrorchyan'], True), 'mirrorchyan')
        self.assertEqual(us.validate_preference('auto', ['github'], False), 'auto')

    def test_auto_order_is_unchanged_and_forced_source_has_no_fallback(self):
        github = {'type': 'github'}
        mirror = {'type': 'mirrorchyan'}
        http = {'type': 'http', 'url': 'https://example.test/'}
        module = fake_module()
        with patch.object(real_package_update, '_cdk', return_value=''):
            self.assertEqual(us.order_update_sources('/app', [mirror, http, github]), [github, http])
        with patch.object(real_package_update, '_cdk', return_value='saved-cdk'):
            self.assertEqual(us.order_update_sources('/app', [mirror, http, github]), [mirror, github, http])
        us.save_preference('github')
        with patch.object(real_package_update, '_cdk', return_value='saved-cdk'):
            self.assertEqual(us.order_update_sources('/app', [mirror, http, github]), [github])
        us.save_preference('mirrorchyan')
        with patch.object(real_package_update, '_cdk', return_value=''):
            self.assertEqual(us.order_update_sources('/app', [mirror, http, github]), [mirror])

    def test_forced_github_failure_does_not_fall_back_and_is_readable(self):
        module = fake_module()
        mirror = Mock(side_effect=AssertionError('mirror must not be tried'))
        module._mirrorchyan_versions = mirror
        module._github_versions = Mock(
            side_effect=FakeUpdateError('GitHub returned HTTP 503 for [secret]'))
        us.save_preference('github')
        with patch.object(us, 'install_update_source_routing', wraps=us.install_update_source_routing):
            us.install_update_source_routing(module)
            this = module
            module._ordered_sources = lambda app_dir, sources: us.order_update_sources(app_dir, sources)
            module._ordered_sources(module.find_app_dir(), [{'type': 'mirrorchyan'}, {'type': 'github'}])
            with self.assertRaises(FakeUpdateError) as caught:
                module.get_version_list(number_versions=3)
        mirror.assert_not_called()
        message = str(caught.exception)
        self.assertIn('GitHub', message)
        self.assertIn('503', message)
        self.assertIn('No fallback', message)
        self.assertNotIn('secret', message)
        # The last status shows the readable forced failure.
        status = us.status_text({'sources': ['github', 'mirrorchyan'], 'has_mirrorchyan_cdk': False})
        self.assertIn('No fallback', status)
        self.assertIn('503', status)
        self.assertNotIn('secret', status)

    def test_auto_fallback_reason_and_sanitized_error(self):
        module = fake_module()
        module._cdk = lambda app_dir: 'top-secret-cdk'
        module._mirrorchyan_versions = Mock(
            side_effect=FakeMirrorError(7002, 'bad top-secret-cdk'))
        module._github_versions = Mock(return_value={'v2': []})
        with patch.object(real_package_update, '_cdk', return_value='top-secret-cdk'):
            us.install_update_source_routing(module)
            module._ordered_sources = lambda app_dir, sources: us.order_update_sources(app_dir, sources)
            result = module.get_version_list()
        self.assertEqual(result, {'v2': []})
        self.assertIs(module._github_versions, module._github_versions)
        snapshot = us.last_snapshot()
        self.assertEqual(snapshot['preference'], 'auto')
        self.assertTrue(snapshot['attempts'][0]['error'])
        self.assertNotIn('top-secret-cdk', snapshot['attempts'][0]['error'])
        status = us.status_text({'sources': ['github', 'mirrorchyan'], 'has_mirrorchyan_cdk': True})
        self.assertIn('Effective source: GitHub', status)
        self.assertIn('Auto fallback', status)
        self.assertIn('MirrorChyan', status)
        self.assertNotIn('top-secret-cdk', status)

    def test_forced_mirrorchyan_without_cdk_is_refused_before_any_query(self):
        module = fake_module()
        github = Mock()
        mirror = Mock()
        module._github_versions = github
        module._mirrorchyan_versions = mirror
        us.save_preference('mirrorchyan')
        us.install_update_source_routing(module)
        module._ordered_sources = lambda app_dir, sources: us.order_update_sources(app_dir, sources)
        with self.assertRaises(FakeUpdateError) as caught:
            module.get_version_list()
        self.assertIn('CD-KEY', str(caught.exception))
        github.assert_not_called()
        mirror.assert_not_called()

    def test_forced_source_routes_plan_and_download_without_fallback(self):
        seen = []

        def plan(app_dir, package, version, timeout):
            ordered = module._ordered_sources(
                app_dir, [{'type': 'mirrorchyan'}, {'type': 'github'}])
            seen.append(['plan', [source['type'] for source in ordered]])
            return [('u', 's', 'full', ordered[0]['type'])], []

        def update(version, *args, **kwargs):
            module._package_plan('/app', {}, version, 5)
            ordered = module._ordered_sources(
                '/app', [{'type': 'mirrorchyan'}, {'type': 'github'}])
            seen.append(['update', [source['type'] for source in ordered]])
            return {'updated': True}

        module = fake_module(plan=plan, update=update)
        module._cdk = lambda app_dir: 'saved-cdk'
        us.save_preference('github')
        with patch.object(real_package_update, '_cdk', return_value='saved-cdk'):
            us.install_update_source_routing(module)
            module._ordered_sources = lambda app_dir, sources: us.order_update_sources(app_dir, sources)
            self.assertEqual(module._package_plan('/app', {}, 'v2', 5)[0][0][3], 'github')
            self.assertEqual(module.update_to_version('v2'), {'updated': True})
            self.assertEqual(seen, [['plan', ['github']], ['plan', ['github']], ['update', ['github']]])
            snapshot = us.last_snapshot()
            self.assertEqual(snapshot['preference'], 'github')
            self.assertEqual(snapshot['result_source'], 'github')

            seen.clear()
            us.save_preference('mirrorchyan')
            self.assertEqual(module._package_plan('/app', {}, 'v2', 5)[0][0][3], 'mirrorchyan')
            self.assertEqual(module.update_to_version('v2'), {'updated': True})
            self.assertEqual(seen, [['plan', ['mirrorchyan']], ['plan', ['mirrorchyan']], ['update', ['mirrorchyan']]])
            self.assertEqual(us.last_snapshot()['result_source'], 'mirrorchyan')

            seen.clear()
            module._cdk = lambda app_dir: ''
            with self.assertRaises(FakeUpdateError) as caught:
                module._package_plan('/app', {}, 'v2', 5)
            self.assertIn('CD-KEY', str(caught.exception))
            with self.assertRaises(FakeUpdateError) as caught:
                module.update_to_version('v2')
            self.assertIn('CD-KEY', str(caught.exception))
            self.assertEqual(seen, [])

    def test_auto_cdk_prefers_mirrorchyan_and_no_cdk_auto_uses_github(self):
        module = fake_module()
        module._cdk = lambda app_dir: 'saved-cdk'
        github = Mock(return_value={'git': []})
        mirror = Mock(return_value={'mirror': []})
        module._github_versions = github
        module._mirrorchyan_versions = mirror
        with patch.object(real_package_update, '_cdk', return_value='saved-cdk'):
            us.install_update_source_routing(module)
            module._ordered_sources = lambda app_dir, sources: us.order_update_sources(app_dir, sources)
            self.assertEqual(module.get_version_list(), {'mirror': []})
            github.assert_not_called()
            status = us.status_text({'sources': ['github', 'mirrorchyan'], 'has_mirrorchyan_cdk': True})
            self.assertIn('MirrorChyan', status)
            self.assertIn('CD-KEY', status)

            us.clear_last_flow()
            module._cdk = lambda app_dir: ''
            mirror.reset_mock()
        with patch.object(real_package_update, '_cdk', return_value=''):
            self.assertEqual(module.get_version_list(), {'git': []})
            mirror.assert_not_called()
            status = us.status_text({'sources': ['github', 'mirrorchyan'], 'has_mirrorchyan_cdk': False})
            self.assertIn('GitHub', status)
            self.assertIn('CD-KEY', status)

    def test_error_sanitizer_strips_cdk_headers_and_query(self):
        text = ('failed https://user:pass@example.test/a.zip?cdk=secret&x=1 Authorization: Bearer top-secret '
                'Cookie: session=abc top-secret')
        sanitized = us.sanitize_error_text(text, app_dir=None)
        self.assertNotIn('secret', sanitized)
        self.assertNotIn('Bearer', sanitized)
        self.assertNotIn('Cookie: session', sanitized)
        self.assertNotIn('?cdk', sanitized)
        multiline = ('failed request headers:\nAuthorization: Bearer hidden-one\n'
                     "Cookie: session=hidden-two\nheaders={'X-Api-Key': 'hidden-three'}")
        sanitized = us.sanitize_error_text(multiline, app_dir=None)
        self.assertNotIn('hidden-one', sanitized)
        self.assertNotIn('hidden-two', sanitized)
        self.assertNotIn('hidden-three', sanitized)
        self.assertNotIn('X-Api-Key', sanitized)

if __name__ == '__main__':
    unittest.main()

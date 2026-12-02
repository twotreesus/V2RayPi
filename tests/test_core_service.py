import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import ANY, Mock, call, patch

from core.core_service import CoreService
from core.mihomo_user_config import MihomoUserConfig
from core.keys import Keyword as K


class UpdateCheckTest(unittest.TestCase):
    def test_commit_subject_may_contain_pipe_characters(self):
        fetch_result = Mock(returncode=0)
        branch_result = Mock(returncode=0, stdout='main\n')
        local_result = Mock(returncode=0, stdout='100\n')
        log_result = Mock(
            returncode=0,
            stdout='200|2026-08-08|fix: preserve a|b syntax\n',
            stderr='',
        )

        with patch.object(
            CoreService, 'ensure_origin_fetches_all_branches',
        ), patch(
            'core.core_service.subprocess.run',
            side_effect=[
                fetch_result,
                branch_result,
                local_result,
                log_result,
            ],
        ):
            commits = CoreService.check_v2raypi_updates()

        self.assertEqual(
            commits,
            ['2026-08-08|fix: preserve a|b syntax'],
        )


class OriginFetchRefspecTest(unittest.TestCase):
    def test_widens_single_branch_fetch_refspec(self):
        get_result = Mock(
            returncode=0,
            stdout='+refs/heads/master:refs/remotes/origin/master\n',
            stderr='',
        )
        set_result = Mock(returncode=0, stdout='', stderr='')

        with patch(
            'core.core_service.subprocess.run',
            side_effect=[get_result, set_result],
        ) as run:
            CoreService.ensure_origin_fetches_all_branches('/tmp/repo')

        run.assert_has_calls([
            call(
                ['git', 'config', '--get-all', 'remote.origin.fetch'],
                cwd='/tmp/repo',
                stdout=ANY,
                stderr=ANY,
                universal_newlines=True,
            ),
            call(
                [
                    'git', 'config', 'remote.origin.fetch',
                    CoreService.ORIGIN_FETCH_ALL_BRANCHES,
                ],
                cwd='/tmp/repo',
                stdout=ANY,
                stderr=ANY,
                universal_newlines=True,
            ),
        ])

    def test_skips_when_all_branches_refspec_already_present(self):
        get_result = Mock(
            returncode=0,
            stdout=CoreService.ORIGIN_FETCH_ALL_BRANCHES + '\n',
            stderr='',
        )

        with patch(
            'core.core_service.subprocess.run',
            return_value=get_result,
        ) as run:
            CoreService.ensure_origin_fetches_all_branches('/tmp/repo')

        self.assertEqual(run.call_count, 1)


class AutoSwitchTest(unittest.TestCase):
    def setUp(self):
        patcher = patch('core.core_service.time.sleep')
        patcher.start()
        self.addCleanup(patcher.stop)

    def _detect(self, url):
        detect = MihomoUserConfig.AdvanceConfig.AutoDetectAndSwitch()
        detect.failed_count = 1
        detect.timeout = 0.5
        detect.detect_url = url
        detect.last_switch_time = ''
        detect.last_probe_time = ''
        detect.last_probe_ok = True
        detect.last_probe_delay_ms = 0
        detect.last_probe_epoch = 0
        return detect

    def _https_connection(self, connect=None, request=None):
        conn = Mock()
        conn.connect.side_effect = connect
        conn.request.side_effect = request
        conn.getresponse.return_value.status = 204
        conn.getresponse.return_value.read.return_value = b''
        return conn

    def test_direct_mode_skips_the_probe_cycle(self):
        current = SimpleNamespace(
            protocol='vmess', add='current.example.com', port=443, ps='current',
        )
        detect = self._detect('https://example.com/')
        detect.last_probe_time = '2026-08-17 15:55:00'
        detect.last_probe_ok = True
        detect.last_probe_delay_ms = 80
        detect.last_probe_epoch = 12
        detect.last_switch_time = 'kept'
        user_config = SimpleNamespace(
            node=current,
            proxy_mode=MihomoUserConfig.ProxyMode.Direct.value,
            advance_config=SimpleNamespace(auto_detect=detect),
            save=Mock(),
        )

        with patch.multiple(
            CoreService,
            user_config=user_config,
            node_manager=Mock(),
        ), patch('core.core_service.HTTPSConnection') as connection, patch.object(
            CoreService,
            'apply_node',
        ) as apply_node:
            CoreService.auto_detect_job()

        connection.assert_not_called()
        apply_node.assert_not_called()
        user_config.save.assert_not_called()
        self.assertEqual(detect.last_probe_time, '2026-08-17 15:55:00')
        self.assertTrue(detect.last_probe_ok)
        self.assertEqual(detect.last_probe_delay_ms, 80)
        self.assertEqual(detect.last_probe_epoch, 12)
        self.assertEqual(detect.last_switch_time, 'kept')

    def test_failed_custom_url_head_fails_over_among_favorites(self):
        current = SimpleNamespace(
            protocol='vmess', add='current.example.com', port=443, ps='current',
        )
        alternative = SimpleNamespace(
            protocol='vless', add='next.example.com', port=8443, ps='next',
            airport='Nexitally',
        )
        detect = self._detect('https://example.com/')
        detect.last_probe_time = '2026-08-17 15:55:00'
        detect.last_probe_delay_ms = 80
        user_config = SimpleNamespace(
            node=current,
            advance_config=SimpleNamespace(auto_detect=detect),
            save=Mock(),
        )
        node_manager = SimpleNamespace(
            subscribes={
                'subscription': SimpleNamespace(nodes=[current, alternative]),
            },
            manual_nodes=[current, alternative],
        )
        conn = self._https_connection(connect=RuntimeError('probe failed'))

        with patch.multiple(
            CoreService,
            user_config=user_config,
            node_manager=node_manager,
        ), patch(
            'core.core_service.HTTPSConnection',
            return_value=conn,
        ), patch(
            'core.core_service.random.choice',
            return_value=(K.manual, 1, alternative),
        ), patch.object(
            CoreService,
            'apply_node',
            return_value=True,
        ) as apply_node:
            CoreService.auto_detect_job()

        conn.request.assert_not_called()
        apply_node.assert_called_once_with(
            K.manual,
            1,
            restart_auto_detect=False,
        )
        self.assertIn('Nexitally', detect.last_switch_time)
        self.assertIn('next', detect.last_switch_time)
        self.assertRegex(detect.last_probe_time, r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$')
        self.assertFalse(detect.last_probe_ok)
        self.assertEqual(detect.last_probe_delay_ms, 0)
        user_config.save.assert_called_once_with()

    def test_manual_apply_clears_the_last_switch_record(self):
        detect = self._detect('https://example.com/')
        detect.last_switch_time = '2026-08-17 16:00:00 ---- Nexitally ---- next'
        detect.last_probe_time = '2026-08-17 15:55:00'
        detect.last_probe_delay_ms = 80
        node = SimpleNamespace(ps='chosen')
        user_config = SimpleNamespace(
            node=None,
            advance_config=SimpleNamespace(auto_detect=detect),
            save=Mock(),
        )
        node_manager = SimpleNamespace(find_node=Mock(return_value=node))

        with patch.multiple(
            CoreService,
            user_config=user_config,
            node_manager=node_manager,
        ), patch.object(CoreService, 're_apply_node', return_value=True):
            self.assertTrue(CoreService.apply_node('manual', 0))

        self.assertEqual(detect.last_switch_time, '')
        self.assertEqual(detect.last_probe_time, '')
        self.assertTrue(detect.last_probe_ok)
        self.assertEqual(detect.last_probe_delay_ms, 0)
        user_config.save.assert_called_once_with()

    def test_auto_apply_does_not_clear_the_last_switch_record(self):
        detect = self._detect('https://example.com/')
        detect.last_switch_time = 'stale'
        detect.last_probe_time = '2026-08-17 15:55:00'
        detect.last_probe_delay_ms = 80
        node = SimpleNamespace(ps='chosen')
        user_config = SimpleNamespace(
            node=None,
            advance_config=SimpleNamespace(auto_detect=detect),
            save=Mock(),
        )
        node_manager = SimpleNamespace(find_node=Mock(return_value=node))

        with patch.multiple(
            CoreService,
            user_config=user_config,
            node_manager=node_manager,
        ), patch.object(CoreService, 're_apply_node', return_value=True):
            self.assertTrue(CoreService.apply_node('manual', 0, restart_auto_detect=False))

        self.assertEqual(detect.last_switch_time, 'stale')
        self.assertEqual(detect.last_probe_time, '2026-08-17 15:55:00')
        self.assertEqual(detect.last_probe_delay_ms, 80)

    def test_failed_probe_does_not_switch_to_subscription_nodes(self):
        current = SimpleNamespace(
            protocol='vmess', add='current.example.com', port=443, ps='current',
        )
        alternative = SimpleNamespace(
            protocol='vless', add='next.example.com', port=8443, ps='next',
        )
        detect = self._detect('https://example.com/')
        user_config = SimpleNamespace(
            node=current,
            advance_config=SimpleNamespace(auto_detect=detect),
            save=Mock(),
        )
        node_manager = SimpleNamespace(
            subscribes={
                'subscription': SimpleNamespace(nodes=[current, alternative]),
            },
            manual_nodes=[],
        )
        conn = self._https_connection(connect=RuntimeError('probe failed'))

        with patch.multiple(
            CoreService,
            user_config=user_config,
            node_manager=node_manager,
        ), patch(
            'core.core_service.HTTPSConnection',
            return_value=conn,
        ), patch.object(
            CoreService,
            'apply_node',
            return_value=True,
        ) as apply_node:
            CoreService.auto_detect_job()

        apply_node.assert_not_called()
        user_config.save.assert_called_once_with()
        self.assertRegex(detect.last_probe_time, r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$')
        self.assertFalse(detect.last_probe_ok)
        self.assertEqual(detect.last_probe_delay_ms, 0)
        self.assertEqual(detect.last_switch_time, '')

    def test_failed_probe_skips_failover_if_config_changed_during_probe(self):
        current = SimpleNamespace(
            protocol='vmess', add='current.example.com', port=443, ps='current',
        )
        alternative = SimpleNamespace(
            protocol='vless', add='next.example.com', port=8443, ps='next',
        )
        detect = self._detect('https://example.com/')
        user_config = SimpleNamespace(
            node=current,
            advance_config=SimpleNamespace(auto_detect=detect),
            save=Mock(),
        )
        node_manager = SimpleNamespace(manual_nodes=[current, alternative])

        def fail_after_write(*args, **kwargs):
            from core.api_serial import api_serial
            api_serial.submit_write(lambda: None)
            raise RuntimeError('probe failed')

        conn = self._https_connection(connect=fail_after_write)

        with patch.multiple(
            CoreService,
            user_config=user_config,
            node_manager=node_manager,
        ), patch(
            'core.core_service.HTTPSConnection',
            return_value=conn,
        ), patch.object(
            CoreService,
            'apply_node',
            return_value=True,
        ) as apply_node:
            CoreService.auto_detect_job()

        apply_node.assert_not_called()
        user_config.save.assert_not_called()
        self.assertEqual(detect.last_probe_time, '')
        self.assertEqual(detect.last_switch_time, '')

    def test_default_url_uses_head_and_does_not_switch_on_success(self):
        current = SimpleNamespace(
            protocol='vmess', add='current.example.com', port=443, ps='current',
        )
        detect = self._detect(
            MihomoUserConfig.AdvanceConfig.AutoDetectAndSwitch.LATENCY_PROBE_URL,
        )
        detect.last_switch_time = '2026-08-17 16:00:00 ---- Nexitally ---- next'
        user_config = SimpleNamespace(
            node=current,
            advance_config=SimpleNamespace(auto_detect=detect),
            save=Mock(),
        )
        node_manager = SimpleNamespace(manual_nodes=[current])
        order = []
        times = iter([1.0, 1.128])
        conn = self._https_connection(
            connect=lambda: order.append('connect'),
            request=lambda method, path: order.append((method, path)),
        )

        def monotonic():
            order.append('monotonic')
            return next(times)

        with patch.multiple(
            CoreService,
            user_config=user_config,
            node_manager=node_manager,
        ), patch(
            'core.core_service.HTTPSConnection',
            return_value=conn,
        ) as connection, patch.object(
            CoreService,
            'apply_node',
            return_value=True,
        ) as apply_node, patch(
            'core.core_service.time.monotonic',
            side_effect=monotonic,
        ):
            CoreService.auto_detect_job()

        connection.assert_called_once_with('www.gstatic.com', 443, timeout=0.5)
        self.assertEqual(order, [
            'connect',
            'monotonic',
            ('HEAD', '/generate_204'),
            'monotonic',
        ])
        conn.close.assert_called_once_with()
        apply_node.assert_not_called()
        user_config.save.assert_called_once_with()
        self.assertEqual(
            detect.last_switch_time,
            '2026-08-17 16:00:00 ---- Nexitally ---- next',
        )
        self.assertRegex(detect.last_probe_time, r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$')
        self.assertGreater(detect.last_probe_epoch, 0)
        self.assertTrue(detect.last_probe_ok)
        self.assertEqual(detect.last_probe_delay_ms, 128)


class EgressLatencyProbeTest(unittest.TestCase):
    def _https_connection(self, connect=None, request=None):
        conn = Mock()
        conn.connect.side_effect = connect
        conn.request.side_effect = request
        conn.getresponse.return_value.read.return_value = b''
        return conn

    def test_times_head_after_the_tls_handshake(self):
        detect = MihomoUserConfig.AdvanceConfig.AutoDetectAndSwitch()
        detect.detect_url = 'https://www.gstatic.com/generate_204'
        detect.timeout = 0.8
        user_config = SimpleNamespace(
            advance_config=SimpleNamespace(auto_detect=detect),
        )
        resolver = Mock()
        resolver.get.return_value = {
            'ok': True,
            'ip': '203.0.113.10',
        }
        order = []
        times = iter([1.0, 1.128])
        conn = self._https_connection(
            connect=lambda: order.append('connect'),
            request=lambda method, path: order.append((method, path)),
        )

        def monotonic():
            order.append('monotonic')
            return next(times)

        with patch.multiple(
            CoreService,
            user_config=user_config,
            egress_ip_resolver=resolver,
        ), patch(
            'core.core_service.HTTPSConnection',
            return_value=conn,
        ) as connection, patch(
            'core.core_service.time.monotonic',
            side_effect=monotonic,
        ):
            info = CoreService.get_egress_ip()

        connection.assert_called_once_with('www.gstatic.com', 443, timeout=0.8)
        self.assertEqual(order, [
            'connect',
            'monotonic',
            ('HEAD', '/generate_204'),
            'monotonic',
        ])
        conn.close.assert_called_once_with()
        self.assertEqual(info['ip'], '203.0.113.10')
        self.assertEqual(info['latency_ms'], 128)

    def test_skips_probe_when_ip_lookup_fails(self):
        detect = MihomoUserConfig.AdvanceConfig.AutoDetectAndSwitch()
        user_config = SimpleNamespace(
            advance_config=SimpleNamespace(auto_detect=detect),
        )
        resolver = Mock()
        resolver.get.return_value = {
            'ok': False,
            'ip': '',
            'error': 'ipinfo_missing',
        }

        with patch.multiple(
            CoreService,
            user_config=user_config,
            egress_ip_resolver=resolver,
        ), patch(
            'core.core_service.HTTPSConnection',
        ) as connection:
            info = CoreService.get_egress_ip()

        connection.assert_not_called()
        self.assertIsNone(info['latency_ms'])

    def test_hides_latency_when_handshake_fails(self):
        detect = MihomoUserConfig.AdvanceConfig.AutoDetectAndSwitch()
        detect.detect_url = 'https://example.com/'
        detect.timeout = 0.5
        user_config = SimpleNamespace(
            advance_config=SimpleNamespace(auto_detect=detect),
        )
        resolver = Mock()
        resolver.get.return_value = {
            'ok': True,
            'ip': '203.0.113.10',
        }
        conn = self._https_connection(connect=RuntimeError('handshake failed'))

        with patch.multiple(
            CoreService,
            user_config=user_config,
            egress_ip_resolver=resolver,
        ), patch(
            'core.core_service.HTTPSConnection',
            return_value=conn,
        ):
            info = CoreService.get_egress_ip()

        conn.request.assert_not_called()
        self.assertEqual(info['ip'], '203.0.113.10')
        self.assertIsNone(info['latency_ms'])

    def test_hides_latency_when_head_fails(self):
        detect = MihomoUserConfig.AdvanceConfig.AutoDetectAndSwitch()
        detect.detect_url = 'https://example.com/'
        detect.timeout = 0.5
        user_config = SimpleNamespace(
            advance_config=SimpleNamespace(auto_detect=detect),
        )
        resolver = Mock()
        resolver.get.return_value = {
            'ok': True,
            'ip': '203.0.113.10',
        }
        conn = self._https_connection(request=RuntimeError('probe failed'))

        with patch.multiple(
            CoreService,
            user_config=user_config,
            egress_ip_resolver=resolver,
        ), patch(
            'core.core_service.HTTPSConnection',
            return_value=conn,
        ):
            info = CoreService.get_egress_ip()

        conn.connect.assert_called_once_with()
        self.assertEqual(info['ip'], '203.0.113.10')
        self.assertIsNone(info['latency_ms'])

    def test_reuses_cached_latency_without_probing_again(self):
        detect = MihomoUserConfig.AdvanceConfig.AutoDetectAndSwitch()
        detect.detect_url = 'https://www.gstatic.com/generate_204'
        user_config = SimpleNamespace(
            advance_config=SimpleNamespace(auto_detect=detect),
        )
        resolver = Mock()
        resolver.get.return_value = {
            'ok': True,
            'ip': '203.0.113.10',
            'latency_ms': 128,
        }

        with patch.multiple(
            CoreService,
            user_config=user_config,
            egress_ip_resolver=resolver,
        ), patch(
            'core.core_service.HTTPSConnection',
        ) as connection:
            info = CoreService.get_egress_ip()

        connection.assert_not_called()
        resolver.update_cache.assert_not_called()
        self.assertEqual(info['latency_ms'], 128)

    def test_force_refresh_probes_again(self):
        detect = MihomoUserConfig.AdvanceConfig.AutoDetectAndSwitch()
        detect.detect_url = 'https://www.gstatic.com/generate_204'
        detect.timeout = 0.8
        user_config = SimpleNamespace(
            advance_config=SimpleNamespace(auto_detect=detect),
        )
        resolver = Mock()
        resolver.get.return_value = {
            'ok': True,
            'ip': '203.0.113.10',
        }
        conn = self._https_connection()

        with patch.multiple(
            CoreService,
            user_config=user_config,
            egress_ip_resolver=resolver,
        ), patch(
            'core.core_service.HTTPSConnection',
            return_value=conn,
        ) as connection:
            CoreService.get_egress_ip(force=True)

        connection.assert_called_once_with('www.gstatic.com', 443, timeout=0.8)
        conn.connect.assert_called_once_with()
        conn.request.assert_called_once_with('HEAD', '/generate_204')
        resolver.update_cache.assert_called_once()


class IpinfoTokenTest(unittest.TestCase):
    def test_set_ipinfo_token_strips_saves_and_invalidates_cache(self):
        user_config = Mock()
        user_config.ipinfo_token = ''

        with patch.multiple(
            CoreService,
            user_config=user_config,
        ), patch.object(
            CoreService, 'invalidate_egress_ip',
        ) as invalidate:
            token = CoreService.set_ipinfo_token('  tok_abc  ')

        self.assertEqual(token, 'tok_abc')
        self.assertEqual(user_config.ipinfo_token, 'tok_abc')
        user_config.save.assert_called_once_with()
        invalidate.assert_called_once_with()

    def test_set_ipinfo_token_can_clear_the_saved_value(self):
        user_config = Mock()
        user_config.ipinfo_token = 'tok_abc'

        with patch.multiple(
            CoreService,
            user_config=user_config,
        ), patch.object(
            CoreService, 'invalidate_egress_ip',
        ):
            token = CoreService.set_ipinfo_token('  ')

        self.assertEqual(token, '')
        self.assertEqual(user_config.ipinfo_token, '')


class RestartMihomoTest(unittest.TestCase):
    def test_recycles_the_process_without_reapplying_the_node(self):
        mihomo = Mock()
        mihomo.restart.return_value = True

        with patch.multiple(
            CoreService,
            mihomo=mihomo,
        ), patch.object(
            CoreService, 'invalidate_egress_ip',
        ) as invalidate, patch.object(
            CoreService, 'restart_auto_detect',
        ) as restart_detect:
            self.assertTrue(CoreService.restart_mihomo())

        mihomo.restart.assert_called_once_with()
        mihomo.apply_node.assert_not_called()
        invalidate.assert_called_once_with()
        restart_detect.assert_called_once_with()

    def test_failed_restart_leaves_caches_and_probes_alone(self):
        mihomo = Mock()
        mihomo.restart.return_value = False

        with patch.multiple(
            CoreService,
            mihomo=mihomo,
        ), patch.object(
            CoreService, 'invalidate_egress_ip',
        ) as invalidate, patch.object(
            CoreService, 'restart_auto_detect',
        ) as restart_detect:
            self.assertFalse(CoreService.restart_mihomo())

        invalidate.assert_not_called()
        restart_detect.assert_not_called()


class SessionPersistTest(unittest.TestCase):
    def setUp(self):
        self.saved_sessions = CoreService._sessions
        self.saved_key = CoreService._session_key
        self.saved_config = CoreService.app_config
        self.tempdir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tempdir.name, 'sessions.json')
        self.path_patch = patch.object(
            CoreService, '_sessions_path', return_value=self.path,
        )
        self.path_patch.start()
        CoreService._sessions = {}
        CoreService._session_key = None
        CoreService.app_config = SimpleNamespace(
            password_hash='abcdefgh' + ('0' * 56),
            verify_password=lambda password: password == 'secret',
        )

    def tearDown(self):
        self.path_patch.stop()
        self.tempdir.cleanup()
        CoreService._sessions = self.saved_sessions
        CoreService._session_key = self.saved_key
        CoreService.app_config = self.saved_config

    def test_token_survives_process_reload(self):
        token = CoreService.generate_session('secret')
        self.assertTrue(token)
        self.assertTrue(os.path.exists(self.path))

        CoreService._sessions = {}
        CoreService._session_key = None
        CoreService._load_sessions()

        self.assertTrue(CoreService.verify_session(token))

    def test_password_change_invalidates_persisted_tokens(self):
        token = CoreService.generate_session('secret')
        CoreService._clear_all_sessions()

        CoreService._sessions = {}
        CoreService._session_key = None
        CoreService._load_sessions()

        self.assertFalse(CoreService.verify_session(token))

    def test_expired_sessions_are_dropped_on_load(self):
        token = CoreService.generate_session('secret')
        session_id = next(iter(CoreService._sessions))
        CoreService._sessions[session_id]['exp'] = 1
        CoreService._save_sessions()

        CoreService._sessions = {}
        CoreService._session_key = None
        CoreService._load_sessions()

        self.assertFalse(CoreService.verify_session(token))
        self.assertEqual(CoreService._sessions, {})


class AutoSubscribeTest(unittest.TestCase):
    def test_invalid_clock_time_uses_the_default_for_that_field(self):
        subscribe = MihomoUserConfig.AdvanceConfig.AutoSubscribe()
        subscribe.hour = 99
        subscribe.minute = '15'
        subscribe.normalize()

        self.assertEqual(subscribe.hour, 5)
        self.assertEqual(subscribe.minute, 15)

    def test_missing_setting_is_created_for_an_older_config(self):
        advance = MihomoUserConfig.AdvanceConfig()
        del advance.auto_subscribe
        user_config = SimpleNamespace(advance_config=advance)

        with patch.multiple(CoreService, user_config=user_config):
            CoreService._ensure_auto_subscribe()

        self.assertFalse(advance.auto_subscribe.enabled)
        self.assertEqual((advance.auto_subscribe.hour, advance.auto_subscribe.minute), (5, 0))

    def test_apply_normalizes_the_daily_update_time_and_reschedules(self):
        user_config = MihomoUserConfig()
        posted = user_config.advance_config.dump()
        posted['auto_subscribe']['enabled'] = True
        posted['auto_subscribe']['hour'] = 99
        posted['auto_subscribe']['minute'] = 5

        with patch.multiple(CoreService, user_config=user_config), patch.object(
            CoreService, 're_apply_node', return_value=True,
        ), patch.object(
            CoreService, 'restart_auto_subscribe',
        ) as restart, patch.object(user_config, 'save') as save:
            self.assertTrue(CoreService.apply_advance_config(posted))

        subscribe = user_config.advance_config.auto_subscribe
        self.assertTrue(subscribe.enabled)
        self.assertEqual((subscribe.hour, subscribe.minute), (5, 5))
        restart.assert_called_once_with()
        save.assert_called_once_with()

    def test_enabled_schedule_uses_the_configured_clock_time(self):
        from apscheduler.schedulers.base import STATE_RUNNING

        subscribe = MihomoUserConfig.AdvanceConfig.AutoSubscribe()
        subscribe.enabled = True
        subscribe.hour = 6
        subscribe.minute = 30
        user_config = SimpleNamespace(
            advance_config=SimpleNamespace(auto_subscribe=subscribe),
        )
        scheduler = Mock()
        scheduler.state = STATE_RUNNING

        with patch.multiple(CoreService, user_config=user_config, scheduler=scheduler):
            CoreService.restart_auto_subscribe()

        scheduler.add_job.assert_called_once_with(
            CoreService.auto_subscribe_job,
            trigger='cron',
            hour=6,
            minute=30,
            id=K.auto_subscribe,
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=30 * 60,
        )
        scheduler.start.assert_not_called()

    def test_disabled_schedule_is_removed(self):
        subscribe = MihomoUserConfig.AdvanceConfig.AutoSubscribe()
        user_config = SimpleNamespace(
            advance_config=SimpleNamespace(auto_subscribe=subscribe),
        )
        job = Mock()
        scheduler = Mock()
        scheduler.get_job.return_value = job

        with patch.multiple(CoreService, user_config=user_config, scheduler=scheduler):
            CoreService.restart_auto_subscribe()

        scheduler.get_job.assert_called_once_with(K.auto_subscribe)
        job.remove.assert_called_once_with()
        scheduler.add_job.assert_not_called()

    def test_job_updates_all_subscriptions(self):
        with patch.object(CoreService, 'update_all_subscribe') as update:
            CoreService.auto_subscribe_job()

        update.assert_called_once_with()

    def test_job_failure_does_not_escape_the_scheduler(self):
        with patch.object(
            CoreService, 'update_all_subscribe', side_effect=RuntimeError('down'),
        ):
            CoreService.auto_subscribe_job()


class AddSubscribeDirectTest(unittest.TestCase):
    def _service(self, host='hk.example.com', hosts=None):
        node = SimpleNamespace(add=host)
        user_config = SimpleNamespace(node=node)
        node_manager = Mock()
        node_manager.subscribe_hosts.return_value = list(hosts or [])
        node_manager.all_nodes.return_value = [node]
        mihomo = Mock()
        mihomo.apply_node.return_value = True
        return user_config, node_manager, mihomo

    def test_new_host_is_direct_before_the_fetch(self):
        user_config, node_manager, mihomo = self._service(hosts=['old.example.com'])
        order = []
        mihomo.apply_node.side_effect = lambda *_args: order.append('apply') or True
        node_manager.add_subscribe.side_effect = lambda *_args: order.append('fetch')

        with patch.multiple(
            CoreService,
            user_config=user_config,
            node_manager=node_manager,
            mihomo=mihomo,
        ), patch.object(CoreService, 're_apply_node', return_value=True) as reapply:
            CoreService.add_subscribe('https://sub.example.com/path', 'Airport')

        mihomo.apply_node.assert_called_once_with(
            user_config,
            [user_config.node],
            ['old.example.com', 'sub.example.com'],
        )
        node_manager.add_subscribe.assert_called_once_with(
            'https://sub.example.com/path', 'Airport')
        self.assertEqual(order, ['apply', 'fetch'])
        reapply.assert_called_once_with()

    def test_fetch_failure_restores_the_previous_rules(self):
        user_config, node_manager, mihomo = self._service()
        node_manager.add_subscribe.side_effect = OSError('down')

        with patch.multiple(
            CoreService,
            user_config=user_config,
            node_manager=node_manager,
            mihomo=mihomo,
        ), patch.object(CoreService, 're_apply_node', return_value=True) as reapply:
            with self.assertRaises(OSError):
                CoreService.add_subscribe('https://sub.example.com/path', '')

        reapply.assert_called_once_with(restart_auto_detect=False)

    def test_failed_preload_does_not_restore_rules_after_a_fetch_error(self):
        user_config, node_manager, mihomo = self._service()
        mihomo.apply_node.return_value = False
        node_manager.add_subscribe.side_effect = OSError('down')

        with patch.multiple(
            CoreService,
            user_config=user_config,
            node_manager=node_manager,
            mihomo=mihomo,
        ), patch.object(CoreService, 're_apply_node', return_value=True) as reapply:
            with self.assertRaises(OSError):
                CoreService.add_subscribe('https://sub.example.com/path', '')

        reapply.assert_not_called()

    def test_known_host_is_not_applied_again(self):
        user_config, node_manager, mihomo = self._service(hosts=['sub.example.com'])

        with patch.multiple(
            CoreService,
            user_config=user_config,
            node_manager=node_manager,
            mihomo=mihomo,
        ), patch.object(CoreService, 're_apply_node', return_value=True):
            CoreService.add_subscribe('https://sub.example.com/other', '')

        mihomo.apply_node.assert_not_called()
        node_manager.add_subscribe.assert_called_once()

    def test_preload_is_skipped_when_no_node_is_selected(self):
        user_config, node_manager, mihomo = self._service(host='')

        with patch.multiple(
            CoreService,
            user_config=user_config,
            node_manager=node_manager,
            mihomo=mihomo,
        ), patch.object(CoreService, 're_apply_node', return_value=True) as reapply:
            CoreService.add_subscribe('https://sub.example.com/path', '')

        mihomo.apply_node.assert_not_called()
        node_manager.add_subscribe.assert_called_once()
        reapply.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()

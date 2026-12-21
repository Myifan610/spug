# Copyright: (c) OpenSpug Organization. https://github.com/openspug/spug
# Released under the AGPL-3.0 License.
import json
import time
from threading import Barrier, Event, Thread
from unittest.mock import patch

from django.test import TestCase, override_settings

from apps.account.models import Role, User
from apps.app.models import App, Deploy, DeployExtend1, DeployExtend2
from apps.app.utils import fetch_repo, fetch_versions, remove_repo
from apps.config.models import Environment
from apps.deploy.models import DeployRequest
from apps.deploy.utils import run_batch_parallel_group, run_batch_serial
from apps.host.models import Host
from apps.repository.models import Repository


class FakeRedis:
    def __init__(self):
        self.hashes = {}

    def delete(self, key):
        self.hashes.pop(key, None)

    def hset(self, key, mapping=None, **kwargs):
        bucket = self.hashes.setdefault(key, {})
        for source in (mapping or {}, kwargs):
            for k, v in source.items():
                bucket[str(k).encode()] = str(v).encode()

    def expire(self, key, ttl):
        return True

    def hgetall(self, key):
        return dict(self.hashes.get(key, {}))


class SyncThread:
    """Drop-in replacement for threading.Thread that records calls without spawning."""

    def __init__(self, target=None, args=(), kwargs=None):
        self.target = target
        self.args = args
        self.kwargs = kwargs or {}
        self.started = False

    def start(self):
        self.started = True


@override_settings(
    CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}},
    ALLOWED_HOSTS=['testserver', '127.0.0.1'],
)
class BatchDeployTests(TestCase):
    def setUp(self):
        self.fake_redis = FakeRedis()
        self.redis_patch = patch('apps.deploy.utils.get_redis_connection', return_value=self.fake_redis)
        self.redis_patch.start()
        self.addCleanup(self.redis_patch.stop)

        self.bind_ip_patch = patch('libs.middleware.AppSetting.get_default', return_value=False)
        self.bind_ip_patch.start()
        self.addCleanup(self.bind_ip_patch.stop)

        self.super_token = 'a' * 32
        self.user_token = 'b' * 32
        self.superuser = User.objects.create(
            username='admin',
            nickname='Admin',
            password_hash='x',
            is_supper=True,
            is_active=True,
            access_token=self.super_token,
            token_expired=int(time.time()) + 3600,
            last_login='2026-01-01 00:00:00',
            last_ip='127.0.0.1',
        )
        self.normal_user = User.objects.create(
            username='dev',
            nickname='Dev',
            password_hash='x',
            is_supper=False,
            is_active=True,
            access_token=self.user_token,
            token_expired=int(time.time()) + 3600,
            last_login='2026-01-01 00:00:00',
            last_ip='127.0.0.1',
        )

        self.env1 = Environment.objects.create(name='Dev', key='dev', created_by=self.superuser)
        self.env2 = Environment.objects.create(name='Prod', key='prod', created_by=self.superuser)
        self.app1 = App.objects.create(name='App One', key='app1', created_by=self.superuser)
        self.app2 = App.objects.create(name='App Two', key='app2', created_by=self.superuser)
        self.app3 = App.objects.create(name='App Three', key='app3', created_by=self.superuser)
        self.app4 = App.objects.create(name='App Four', key='app4', created_by=self.superuser)

        self.host1 = Host.objects.create(
            name='web-1', hostname='10.0.0.1', port=22, username='root', created_by=self.superuser
        )
        self.host2 = Host.objects.create(
            name='web-2', hostname='10.0.0.2', port=22, username='root', created_by=self.superuser
        )

        # Grant normal user deploy.request permissions ONLY for app1 + env1
        self.role = Role.objects.create(
            name='dev-role',
            page_perms={'deploy': {'request': ['view', 'add', 'do']}},
            deploy_perms={'apps': [self.app1.id], 'envs': [self.env1.id]},
            group_perms=[],
        )
        self.normal_user.roles.add(self.role)
        self.normal_user.set_perms_cache()

        # ext1 standard deploy (no audit)
        self.deploy_ext1 = Deploy.objects.create(
            app=self.app1,
            env=self.env1,
            host_ids=json.dumps([self.host1.id]),
            extend='1',
            is_audit=False,
            is_parallel=True,
            rst_notify=json.dumps({'mode': '0'}),
            created_by=self.superuser,
        )
        DeployExtend1.objects.create(
            deploy=self.deploy_ext1,
            git_repo='https://example.com/app1.git',
            dst_dir='/srv/app1',
            dst_repo='/srv/repos/app1',
            versions=5,
            filter_rule=json.dumps({'type': 'exclude', 'data': ''}),
        )

        # ext1 deploy with audit enabled
        self.deploy_ext1_audit = Deploy.objects.create(
            app=self.app2,
            env=self.env2,
            host_ids=json.dumps([self.host1.id, self.host2.id]),
            extend='1',
            is_audit=True,
            is_parallel=True,
            rst_notify=json.dumps({'mode': '0'}),
            created_by=self.superuser,
        )
        DeployExtend1.objects.create(
            deploy=self.deploy_ext1_audit,
            git_repo='https://example.com/app2.git',
            dst_dir='/srv/app2',
            dst_repo='/srv/repos/app2',
            versions=5,
            filter_rule=json.dumps({'type': 'exclude', 'data': ''}),
        )

        self.repo_artifact = Repository.objects.create(
            app=self.app2,
            env=self.env2,
            deploy=self.deploy_ext1_audit,
            version='v1.2.3',
            spug_version=f'{self.deploy_ext1_audit.id}_20260101000000',
            extra=json.dumps(['tag', 'v1.2.3', None]),
            status='5',
            created_by=self.superuser,
        )

        # ext2 without upload
        self.deploy_ext2 = Deploy.objects.create(
            app=self.app3,
            env=self.env1,
            host_ids=json.dumps([self.host1.id]),
            extend='2',
            is_audit=False,
            is_parallel=True,
            rst_notify=json.dumps({'mode': '0'}),
            created_by=self.superuser,
        )
        DeployExtend2.objects.create(
            deploy=self.deploy_ext2,
            server_actions=json.dumps([{'title': 'build', 'data': 'echo ok'}]),
            host_actions=json.dumps([{'title': 'run', 'data': 'echo hi'}]),
            require_upload=False,
        )

        # ext2 requiring upload
        self.deploy_ext2_upload = Deploy.objects.create(
            app=self.app4,
            env=self.env1,
            host_ids=json.dumps([self.host2.id]),
            extend='2',
            is_audit=False,
            is_parallel=True,
            rst_notify=json.dumps({'mode': '0'}),
            created_by=self.superuser,
        )
        DeployExtend2.objects.create(
            deploy=self.deploy_ext2_upload,
            server_actions=json.dumps([]),
            host_actions=json.dumps([{'type': 'transfer', 'title': 'upload', 'src_mode': '1', 'dst': '/tmp'}]),
            require_upload=True,
        )

    def _headers(self, token=None, lang='zh'):
        return {
            'HTTP_X_TOKEN': token or self.super_token,
            'HTTP_X_REAL_IP': '127.0.0.1',
            'HTTP_X_LANGUAGE': lang,
        }

    def _post_json(self, path, payload, token=None, lang='zh'):
        return self.client.post(
            path,
            data=json.dumps(payload),
            content_type='application/json',
            **self._headers(token=token, lang=lang),
        )

    def _get(self, path, params=None, token=None, lang='zh'):
        return self.client.get(path, params or {}, **self._headers(token=token, lang=lang))

    def _make_request(self, deploy, name, status='1', host_ids=None, version='main#123456'):
        return DeployRequest.objects.create(
            deploy=deploy,
            name=name,
            type='1',
            extra=json.dumps(['branch', 'main', '1234567890']) if deploy.extend == '1' else '',
            host_ids=json.dumps(host_ids or json.loads(deploy.host_ids)),
            version=version,
            spug_version=Repository.make_spug_version(deploy.id),
            status=status,
            created_by=self.superuser,
        )

    def test_batch_create_mixed_ext1_and_ext2_with_audit_notify(self):
        threads = []

        def fake_thread(target=None, args=(), kwargs=None):
            t = SyncThread(target=target, args=args, kwargs=kwargs)
            threads.append(t)
            return t

        payload = {
            'name': 'Sprint 42 Release',
            'desc': 'batch release',
            'plan': '2026-12-30 10:00:00',
            'items': [
                {
                    'deploy_id': self.deploy_ext1.id,
                    'host_ids': [self.host1.id],
                    'extra': ['branch', 'main', 'abcdef123456'],
                },
                {
                    'deploy_id': self.deploy_ext1.id,
                    'host_ids': [self.host1.id],
                    'extra': ['tag', 'v2.0.0', None],
                },
                {
                    'deploy_id': self.deploy_ext1_audit.id,
                    'host_ids': [self.host2.id, self.host1.id],
                    'extra': ['repository', self.repo_artifact.id, None],
                },
                {
                    'deploy_id': self.deploy_ext2.id,
                    'host_ids': [self.host1.id],
                    'version': 'rel-1',
                    'extra': None,
                },
                {
                    'deploy_id': self.deploy_ext2_upload.id,
                    'host_ids': [self.host2.id],
                    'version': 'pkg-1',
                    'extra': {'path': '20261221000000', 'name': 'dist.tar.gz'},
                },
            ],
        }
        with patch('apps.deploy.views.Thread', side_effect=fake_thread):
            resp = self._post_json('/deploy/request/batch/', payload)
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertFalse(body.get('error'))
        self.assertEqual(body['data']['count'], 5)
        created = list(DeployRequest.objects.filter(id__in=body['data']['ids']).order_by('id'))
        self.assertEqual(len(created), 5)

        branch_req, tag_req, repo_req, ext2_req, ext2_up_req = created
        self.assertEqual(branch_req.status, '1')
        self.assertEqual(branch_req.version, 'main#abcdef')
        self.assertEqual(tag_req.status, '1')
        self.assertEqual(tag_req.version, 'v2.0.0')
        self.assertEqual(repo_req.status, '0')
        self.assertEqual(repo_req.repository_id, self.repo_artifact.id)
        self.assertEqual(repo_req.version, 'v1.2.3')
        self.assertEqual(ext2_req.status, '1')
        self.assertEqual(ext2_req.extra, '')
        self.assertEqual(ext2_up_req.status, '1')
        self.assertEqual(ext2_up_req.spug_version, '20261221000000')
        self.assertEqual(json.loads(ext2_up_req.extra)['name'], 'dist.tar.gz')

        # Only the audited deploy request sends an approval notification
        self.assertEqual(len(threads), 1)
        self.assertTrue(threads[0].started)
        self.assertEqual(threads[0].args[0].id, repo_req.id)
        self.assertEqual(threads[0].args[1], 'approve_req')

    def test_batch_create_validation_errors_are_atomic(self):
        cases = [
            # missing commit ID
            {
                'name': 'Bad branch',
                'items': [
                    {'deploy_id': self.deploy_ext1.id, 'host_ids': [self.host1.id], 'extra': ['branch', 'main', '']},
                    {'deploy_id': self.deploy_ext2.id, 'host_ids': [self.host1.id], 'version': 'v1'},
                ],
                'expect': '请选择要发布的分支及Commit ID',
            },
            # missing upload file for require_upload deploy
            {
                'name': 'Bad upload',
                'items': [
                    {'deploy_id': self.deploy_ext2.id, 'host_ids': [self.host1.id], 'version': 'v1'},
                    {'deploy_id': self.deploy_ext2_upload.id, 'host_ids': [self.host2.id], 'extra': None},
                ],
                'expect': '请上传要传输的数据',
            },
            # empty host list
            {
                'name': 'Bad hosts',
                'items': [
                    {'deploy_id': self.deploy_ext2.id, 'host_ids': [self.host1.id], 'version': 'v1'},
                    {'deploy_id': self.deploy_ext1.id, 'host_ids': [], 'extra': ['tag', 'v1', None]},
                ],
                'expect': '请选择要部署的主机',
            },
            # nonexistent deploy_id
            {
                'name': 'Bad deploy',
                'items': [
                    {'deploy_id': self.deploy_ext2.id, 'host_ids': [self.host1.id], 'version': 'v1'},
                    {'deploy_id': 999999, 'host_ids': [self.host1.id], 'extra': ['tag', 'v1', None]},
                ],
                'expect': '未找到该发布配置',
            },
        ]
        for case in cases:
            resp = self._post_json('/deploy/request/batch/', case)
            body = resp.json()
            self.assertIn(case['expect'], body.get('error', ''))
            self.assertEqual(DeployRequest.objects.count(), 0)

        # Verify English translation for prefixed error message
        resp_en = self._post_json('/deploy/request/batch/', cases[2], lang='en')
        self.assertIn('Please select the hosts to deploy', resp_en.json().get('error', ''))

    def test_batch_create_permission_denied(self):
        resp = self._post_json(
            '/deploy/request/batch/',
            {
                'name': 'Unauthorized',
                'items': [
                    {'deploy_id': self.deploy_ext1.id, 'host_ids': [self.host1.id], 'extra': ['tag', 'v1', None]},
                    {'deploy_id': self.deploy_ext1_audit.id, 'host_ids': [self.host1.id], 'extra': ['tag', 'v1', None]},
                ],
            },
            token=self.user_token,
        )
        self.assertEqual(resp.json().get('error'), '权限拒绝')
        self.assertEqual(DeployRequest.objects.count(), 0)

    def test_batch_do_parallel_distinct_and_same_deploy_grouping(self):
        r1 = self._make_request(self.deploy_ext1, 'r1')
        r2 = self._make_request(self.deploy_ext1, 'r2')
        r3 = self._make_request(self.deploy_ext2, 'r3')

        threads = []

        def fake_thread(target=None, args=(), kwargs=None):
            t = SyncThread(target=target, args=args, kwargs=kwargs)
            threads.append(t)
            return t

        with patch('apps.deploy.views.Thread', side_effect=fake_thread):
            resp = self._post_json('/deploy/request/batch/do/', {'ids': [r1.id, r2.id, r3.id], 'mode': 'parallel'})

        body = resp.json()
        self.assertFalse(body.get('error'))
        data = body['data']
        self.assertEqual(data['mode'], 'parallel')
        by_id = {item['id']: item for item in data['items']}
        # r1 and r3 start immediately; r2 shares deploy_ext1 with r1 so it waits
        self.assertEqual(by_id[r1.id]['batch_status'], 'doing')
        self.assertEqual(by_id[r2.id]['batch_status'], 'waiting')
        self.assertEqual(by_id[r3.id]['batch_status'], 'doing')

        r1.refresh_from_db()
        r2.refresh_from_db()
        r3.refresh_from_db()
        self.assertEqual((r1.status, r2.status, r3.status), ('2', '1', '2'))

        # Two group threads spawned: [r1, r2] and [r3]
        self.assertEqual(len(threads), 2)
        group_ids = [[x[0] for x in t.args[1]] for t in threads]
        self.assertEqual(group_ids, [[r1.id, r2.id], [r3.id]])

        # Simulate executing the [r1, r2] group sequentially
        executed = []

        def fake_dispatch(req, host_ids, with_local, language='zh'):
            executed.append(req.id)
            DeployRequest.objects.filter(pk=req.id).update(status='3')

        with patch('apps.deploy.utils.dispatch', side_effect=fake_dispatch):
            run_batch_parallel_group(data['batch_id'], threads[0].args[1], self.superuser.id, 'zh')

        self.assertEqual(executed, [r1.id, r2.id])
        r1.refresh_from_db()
        r2.refresh_from_db()
        self.assertEqual((r1.status, r2.status), ('3', '3'))

        status_resp = self._get(
            '/deploy/request/batch/status/',
            {'ids': f'{r1.id},{r2.id},{r3.id}', 'batch_id': data['batch_id']},
        )
        status_data = status_resp.json()['data']
        self.assertEqual(status_data[str(r1.id)]['batch_status'], 'success')
        self.assertEqual(status_data[str(r2.id)]['batch_status'], 'success')
        self.assertEqual(status_data[str(r3.id)]['batch_status'], 'doing')

    def test_batch_do_serial_stop_on_error_and_continue(self):
        # Case 1: stop_on_error=True
        r1 = self._make_request(self.deploy_ext1, 's1')
        r2 = self._make_request(self.deploy_ext2, 's2')
        threads = []
        with patch('apps.deploy.views.Thread', side_effect=lambda **kw: (threads.append(SyncThread(**kw)) or threads[-1])):
            resp = self._post_json(
                '/deploy/request/batch/do/',
                {'ids': [r1.id, r2.id], 'mode': 'serial', 'stop_on_error': True},
            )
        batch_id = resp.json()['data']['batch_id']
        r1.refresh_from_db()
        r2.refresh_from_db()
        self.assertEqual((r1.status, r2.status), ('2', '1'))

        executed = []

        def fail_first(req, host_ids, with_local, language='zh'):
            executed.append(req.id)
            DeployRequest.objects.filter(pk=req.id).update(status='-3')
            raise RuntimeError('boom')

        with patch('apps.deploy.utils.dispatch', side_effect=fail_first):
            run_batch_serial(batch_id, threads[0].args[1], self.superuser.id, stop_on_error=True)

        self.assertEqual(executed, [r1.id])
        r2.refresh_from_db()
        self.assertEqual(r2.status, '1')
        status_data = self._get(
            '/deploy/request/batch/status/',
            {'ids': f'{r1.id},{r2.id}', 'batch_id': batch_id},
        ).json()['data']
        self.assertEqual(status_data[str(r1.id)]['batch_status'], 'error')
        self.assertEqual(status_data[str(r2.id)]['batch_status'], 'skipped')

        # Case 2: stop_on_error=False
        r3 = self._make_request(self.deploy_ext1, 's3')
        r4 = self._make_request(self.deploy_ext2, 's4')
        threads2 = []
        with patch('apps.deploy.views.Thread', side_effect=lambda **kw: (threads2.append(SyncThread(**kw)) or threads2[-1])):
            resp2 = self._post_json(
                '/deploy/request/batch/do/',
                {'ids': [r3.id, r4.id], 'mode': 'serial', 'stop_on_error': False},
            )
        batch_id2 = resp2.json()['data']['batch_id']
        executed2 = []

        def fail_r3_pass_r4(req, host_ids, with_local, language='zh'):
            executed2.append(req.id)
            DeployRequest.objects.filter(pk=req.id).update(status='-3' if req.id == r3.id else '3')

        with patch('apps.deploy.utils.dispatch', side_effect=fail_r3_pass_r4):
            run_batch_serial(batch_id2, threads2[0].args[1], self.superuser.id, stop_on_error=False)

        self.assertEqual(executed2, [r3.id, r4.id])
        status_data2 = self._get(
            '/deploy/request/batch/status/',
            {'ids': f'{r3.id},{r4.id}', 'batch_id': batch_id2},
        ).json()['data']
        self.assertEqual(status_data2[str(r3.id)]['batch_status'], 'error')
        self.assertEqual(status_data2[str(r4.id)]['batch_status'], 'success')

    def test_batch_do_rejects_non_pending_and_unauthorized(self):
        pending = self._make_request(self.deploy_ext1, 'ok-req', status='1')
        waiting_audit = self._make_request(self.deploy_ext2, 'audit-req', status='0')

        resp = self._post_json('/deploy/request/batch/do/', {'ids': [pending.id, waiting_audit.id]})
        self.assertIn('不是待发布', resp.json().get('error', ''))
        pending.refresh_from_db()
        self.assertEqual(pending.status, '1')

        resp_en = self._post_json('/deploy/request/batch/do/', {'ids': [pending.id, waiting_audit.id]}, lang='en')
        self.assertIn('not ready to deploy', resp_en.json().get('error', ''))

        # Non-superuser lacks permission on deploy_ext2
        other_pending = self._make_request(self.deploy_ext2, 'other-req', status='1')
        resp_unauth = self._post_json(
            '/deploy/request/batch/do/',
            {'ids': [pending.id, other_pending.id]},
            token=self.user_token,
        )
        self.assertEqual(resp_unauth.json().get('error'), '未找到指定发布申请')

    def test_per_deploy_repo_lock_serializes_same_id_and_allows_parallel_different_ids(self):
        same_active = 0
        same_max_active = 0
        diff_barrier = Barrier(2)
        both_entered_diff = Event()

        class FakeGit:
            def __init__(self, git_repo, repo_dir, pkey=None):
                self.repo_dir = repo_dir

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def fetch_branches_tags(self):
                nonlocal same_active, same_max_active
                if self.repo_dir.endswith('/100'):
                    same_active += 1
                    same_max_active = max(same_max_active, same_active)
                    time.sleep(0.05)
                    same_active -= 1
                else:
                    diff_barrier.wait(timeout=2)
                    both_entered_diff.set()
                return {}, {}

        with patch('apps.app.utils.Git', FakeGit), \
                patch('apps.app.utils.AppSetting.get_default', return_value=''), \
                patch('apps.app.utils.os.makedirs'), \
                patch('apps.app.utils.shutil.rmtree'):
            t1 = Thread(target=fetch_repo, args=(100, 'https://example.com/a.git'))
            t2 = Thread(target=fetch_versions, args=(type('D', (), {'id': 100, 'extend_obj': type('E', (), {'git_repo': 'https://example.com/a.git'})()})(),))
            t1.start()
            t2.start()
            t1.join(timeout=2)
            t2.join(timeout=2)
            self.assertEqual(same_max_active, 1)

            t3 = Thread(target=fetch_repo, args=(201, 'https://example.com/b.git'))
            t4 = Thread(target=fetch_repo, args=(202, 'https://example.com/c.git'))
            t3.start()
            t4.start()
            t3.join(timeout=2)
            t4.join(timeout=2)
            self.assertTrue(both_entered_diff.is_set())

            # Smoke test remove_repo acquires same lock cleanly
            remove_repo(100)

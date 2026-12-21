# Copyright: (c) OpenSpug Organization. https://github.com/openspug/spug
# Copyright: (c) <spug.dev@gmail.com>
# Released under the AGPL-3.0 License.
from django.views.generic import View
from django.db import transaction
from django.db.models import F
from django.conf import settings
from django.http.response import HttpResponseBadRequest
from libs import json_response, JsonParser, Argument, human_datetime, auth, AttrDict
from apps.deploy.models import DeployRequest
from apps.app.models import Deploy, DeployExtend2
from apps.repository.models import Repository
from apps.deploy.utils import (
    dispatch,
    Helper,
    init_batch_state,
    get_batch_state,
    run_batch_serial,
    run_batch_parallel_group,
)
from libs.locale import get_request_language
from apps.host.models import Host
from collections import defaultdict, Counter
from threading import Thread
from datetime import datetime
import subprocess
import json
import uuid
import os


def _check_deploy_perm(user, deploy):
    if user.is_supper:
        return True
    perms = user.deploy_perms
    return deploy.app_id in perms['apps'] and deploy.env_id in perms['envs']


def _prepare_deploy_execution(req, mode='all', gray_host_ids=None):
    deploy_status = json.loads(req.deploy_status)
    if mode == 'gray':
        if not gray_host_ids:
            return None, False, None, '请选择灰度发布的主机'
        host_ids = gray_host_ids
    elif mode == 'fail':
        host_ids = [int(k) for k, v in deploy_status.items() if v != '2' and k != 'local']
    else:
        host_ids = json.loads(req.host_ids)

    with_local = False
    hosts = Host.objects.filter(id__in=host_ids)
    message = Helper.term_message('等待调度...        ')
    outputs = {x.id: {'id': x.id, 'title': x.name, 'data': message} for x in hosts}
    if req.deploy.extend == '1':
        if req.repository_id:
            if req.is_quick_deploy:
                outputs['local'] = {
                    'id': 'local',
                    'status': 'success',
                    'data': Helper.term_message('已构建完成忽略执行', 'warn')
                }
        else:
            with_local = True
            outputs['local'] = {'id': 'local', 'data': Helper.term_message('等待初始化...        ')}
    elif req.deploy.extend == '2':
        s_actions = json.loads(req.deploy.extend_obj.server_actions)
        h_actions = json.loads(req.deploy.extend_obj.host_actions)
        if s_actions:
            if deploy_status.get('local') == '2':
                outputs['local'] = {
                    'id': 'local',
                    'status': 'success',
                    'data': Helper.term_message('已完成本地动作忽略执行', 'warn')
                }
            else:
                with_local = True
                outputs['local'] = {'id': 'local', 'data': Helper.term_message('等待初始化...        ')}
        if not h_actions and 'local' in outputs:
            outputs = {'local': outputs['local']}
    else:
        raise NotImplementedError
    return host_ids, with_local, outputs, None


def _prepare_ext1_fields(deploy, extra, host_ids, label=''):
    def err(msg):
        return None, f'{label}{msg}' if label else msg

    if not isinstance(extra, list) or len(extra) == 0:
        return err('请选择发布版本')
    if not isinstance(host_ids, list) or len(host_ids) == 0:
        return err('请选择要部署的主机')
    try:
        host_ids = sorted(int(x) for x in host_ids)
    except (TypeError, ValueError):
        return err('参数错误')

    spug_version = Repository.make_spug_version(deploy.id)
    repository_id = None
    if extra[0] == 'tag':
        if len(extra) < 2 or not extra[1]:
            return err('请选择要发布的版本')
        version = extra[1]
        norm_extra = extra
    elif extra[0] == 'branch':
        if len(extra) < 3 or not extra[1] or not extra[2]:
            return err('请选择要发布的分支及Commit ID')
        version = f'{extra[1]}#{extra[2][:6]}'
        norm_extra = extra
    elif extra[0] == 'repository':
        if len(extra) < 2 or not extra[1]:
            return err('请选择要发布的版本')
        repository = Repository.objects.filter(pk=extra[1]).first()
        if not repository:
            return err('未找到指定构建记录')
        repository_id = repository.id
        version = repository.version
        spug_version = repository.spug_version
        norm_extra = ['repository'] + json.loads(repository.extra)
    else:
        return err('参数错误')

    fields = AttrDict(
        deploy_id=deploy.id,
        repository_id=repository_id,
        version=version,
        spug_version=spug_version,
        extra=json.dumps(norm_extra),
        status='0' if deploy.is_audit else '1',
        host_ids=json.dumps(host_ids),
    )
    return fields, None


def _prepare_ext2_fields(deploy, name, extra, host_ids, version='', label=''):
    def err(msg):
        return None, f'{label}{msg}' if label else msg

    if not isinstance(host_ids, list) or len(host_ids) == 0:
        return err('请选择要部署的主机')
    try:
        host_ids = [int(x) for x in host_ids]
    except (TypeError, ValueError):
        return err('参数错误')

    if DeployExtend2.objects.filter(deploy=deploy, host_actions__contains='"src_mode": "1"').exists():
        if not isinstance(extra, dict) or not extra.get('path'):
            return err('该应用的发布配置中使用了数据传输动作且设置为发布时上传，请上传要传输的数据')
        spug_version = extra['path']
        norm_extra = json.dumps(extra)
    else:
        spug_version = Repository.make_spug_version(deploy.id)
        norm_extra = ''

    fields = AttrDict(
        deploy_id=deploy.id,
        name=name.replace("'", ''),
        version=version or '',
        spug_version=spug_version,
        extra=norm_extra,
        status='0' if deploy.is_audit else '1',
        host_ids=json.dumps(host_ids),
    )
    return fields, None


class RequestView(View):
    @auth('deploy.request.view')
    def get(self, request):
        data, query, counter = [], {}, {}
        if not request.user.is_supper:
            perms = request.user.deploy_perms
            query['deploy__app_id__in'] = perms['apps']
            query['deploy__env_id__in'] = perms['envs']
        for item in DeployRequest.objects.filter(**query).annotate(
                env_id=F('deploy__env_id'),
                env_name=F('deploy__env__name'),
                app_id=F('deploy__app_id'),
                app_name=F('deploy__app__name'),
                app_host_ids=F('deploy__host_ids'),
                app_extend=F('deploy__extend'),
                rep_extra=F('repository__extra'),
                do_by_user=F('do_by__nickname'),
                approve_by_user=F('approve_by__nickname'),
                created_by_user=F('created_by__nickname')):
            tmp = item.to_dict()
            tmp['env_id'] = item.env_id
            tmp['env_name'] = item.env_name
            tmp['app_id'] = item.app_id
            tmp['app_name'] = item.app_name
            tmp['app_extend'] = item.app_extend
            tmp['host_ids'] = json.loads(item.host_ids)
            tmp['deploy_status'] = json.loads(item.deploy_status)
            tmp['extra'] = json.loads(item.extra) if item.extra else None
            tmp['rep_extra'] = json.loads(item.rep_extra) if item.rep_extra else None
            tmp['app_host_ids'] = json.loads(item.app_host_ids)
            tmp['status_alias'] = item.get_status_display()
            tmp['created_by_user'] = item.created_by_user
            tmp['approve_by_user'] = item.approve_by_user
            tmp['do_by_user'] = item.do_by_user
            if item.app_extend == '1':
                tmp['visible_rollback'] = item.deploy_id not in counter
                counter[item.deploy_id] = True
            data.append(tmp)
        return json_response(data)

    @auth('deploy.request.del')
    def delete(self, request):
        form, error = JsonParser(
            Argument('id', type=int, required=False),
            Argument('mode', filter=lambda x: x in ('count', 'expire', 'deploy'), required=False, help='参数错误'),
            Argument('value', required=False),
        ).parse(request.GET)
        if error is None:
            if form.id:
                deploy = DeployRequest.objects.get(pk=form.id)
                deploy.delete()
                return json_response()

            count = 0
            if form.mode == 'count':
                if not str(form.value).isdigit() or int(form.value) < 1:
                    return json_response(error='请输入正确的保留数量')
                counter, form.value = defaultdict(int), int(form.value)
                for item in DeployRequest.objects.all():
                    counter[item.deploy_id] += 1
                    if counter[item.deploy_id] > form.value:
                        count += 1
                        item.delete()
            elif form.mode == 'expire':
                for item in DeployRequest.objects.filter(created_at__lt=form.value):
                    count += 1
                    item.delete()
            elif form.mode == 'deploy':
                app_id, env_id = str(form.value).split(',')
                for item in DeployRequest.objects.filter(deploy__app_id=app_id, deploy__env_id=env_id):
                    count += 1
                    item.delete()
            return json_response(count)
        return json_response(error=error)


class RequestDetailView(View):
    @auth('deploy.request.view')
    def get(self, request, r_id):
        req = DeployRequest.objects.filter(pk=r_id).first()
        if not req:
            return json_response(error='未找到指定发布申请')
        response = AttrDict(status=req.status)
        hosts = Host.objects.filter(id__in=json.loads(req.host_ids))
        outputs = {x.id: {'id': x.id, 'title': x.name, 'data': ''} for x in hosts}
        outputs['local'] = {'id': 'local', 'data': ''}
        if req.deploy.extend == '2':
            s_actions = json.loads(req.deploy.extend_obj.server_actions)
            h_actions = json.loads(req.deploy.extend_obj.host_actions)
            if not s_actions:
                outputs.pop('local', None)
            if not h_actions and 'local' in outputs:
                outputs = {'local': outputs['local']}
        elif not req.is_quick_deploy:
            outputs.pop('local', None)

        response.index = Helper.fill_outputs(outputs, req.deploy_key)
        response.token = req.deploy_key
        response.outputs = outputs
        return json_response(response)

    @auth('deploy.request.do')
    def post(self, request, r_id):
        form, error = JsonParser(
            Argument('mode', filter=lambda x: x in ('fail', 'gray', 'all'), help='参数错误'),
            Argument('host_ids', type=list, required=False)
        ).parse(request.body)
        if error is None:
            query, is_fail_mode = {'pk': r_id}, form.mode == 'fail'
            if not request.user.is_supper:
                perms = request.user.deploy_perms
                query['deploy__app_id__in'] = perms['apps']
                query['deploy__env_id__in'] = perms['envs']
            req = DeployRequest.objects.filter(**query).first()
            if not req:
                return json_response(error='未找到指定发布申请')
            if req.status not in ('1', '-3', '4'):
                return json_response(error='该申请单当前状态还不能执行发布')

            host_ids, with_local, outputs, err = _prepare_deploy_execution(req, form.mode, form.host_ids)
            if err:
                return json_response(error=err)

            req.status = '2'
            req.do_at = human_datetime()
            req.do_by = request.user
            req.save()
            Thread(target=dispatch, args=(req, host_ids, with_local, get_request_language(request))).start()
            return json_response({'outputs': outputs, 'token': req.deploy_key})
        return json_response(error=error)

    @auth('deploy.request.approve')
    def patch(self, request, r_id):
        form, error = JsonParser(
            Argument('reason', required=False),
            Argument('is_pass', type=bool, help='参数错误')
        ).parse(request.body)
        if error is None:
            req = DeployRequest.objects.filter(pk=r_id).first()
            if not req:
                return json_response(error='未找到指定申请')
            if not form.is_pass and not form.reason:
                return json_response(error='请输入驳回原因')
            if req.status != '0':
                return json_response(error='该申请当前状态不允许审核')
            req.approve_at = human_datetime()
            req.approve_by = request.user
            req.status = '1' if form.is_pass else '-1'
            req.reason = form.reason
            req.save()
            Thread(target=Helper.send_deploy_notify, args=(req, 'approve_rst')).start()
        return json_response(error=error)


@auth('deploy.request.add|deploy.request.edit')
def post_request_ext1(request):
    form, error = JsonParser(
        Argument('id', type=int, required=False),
        Argument('deploy_id', type=int, help='参数错误'),
        Argument('name', help='请输入申请标题'),
        Argument('extra', type=list, help='请选择发布版本'),
        Argument('host_ids', type=list, filter=lambda x: len(x), help='请选择要部署的主机'),
        Argument('type', default='1'),
        Argument('plan', required=False),
        Argument('desc', required=False),
    ).parse(request.body)
    if error is None:
        deploy = Deploy.objects.get(pk=form.deploy_id)
        fields, err = _prepare_ext1_fields(deploy, form.extra, form.host_ids)
        if err:
            return json_response(error=err)
        form.update(fields)
        if form.id:
            req = DeployRequest.objects.get(pk=form.id)
            is_required_notify = deploy.is_audit and req.status == '-1'
            DeployRequest.objects.filter(pk=form.id).update(created_by=request.user, reason=None, **form)
        else:
            req = DeployRequest.objects.create(created_by=request.user, **form)
            is_required_notify = deploy.is_audit
        if is_required_notify:
            Thread(target=Helper.send_deploy_notify, args=(req, 'approve_req')).start()
    return json_response(error=error)


@auth('deploy.request.do')
def post_request_ext1_rollback(request):
    form, error = JsonParser(
        Argument('request_id', type=int, help='请选择要回滚的版本'),
        Argument('name', help='请输入申请标题'),
        Argument('host_ids', type=list, filter=lambda x: len(x), help='请选择要部署的主机'),
        Argument('desc', required=False),
    ).parse(request.body)
    if error is None:
        req = DeployRequest.objects.get(pk=form.pop('request_id'))
        requests = DeployRequest.objects.filter(deploy=req.deploy, status__in=('3', '-3'))
        versions = list({x.spug_version: 1 for x in requests}.keys())
        if req.spug_version not in versions[:req.deploy.extend_obj.versions + 1]:
            return json_response(
                error='选择的版本超出了发布配置中设置的版本数量，无法快速回滚，可通过新建发布申请选择构建仓库里的该版本再次发布。')

        form.status = '0' if req.deploy.is_audit else '1'
        form.host_ids = json.dumps(sorted(form.host_ids))
        new_req = DeployRequest.objects.create(
            deploy_id=req.deploy_id,
            repository_id=req.repository_id,
            type='2',
            extra=req.extra,
            version=req.version,
            spug_version=req.spug_version,
            created_by=request.user,
            **form
        )
        if req.deploy.is_audit:
            Thread(target=Helper.send_deploy_notify, args=(new_req, 'approve_req')).start()
    return json_response(error=error)


@auth('deploy.request.add|deploy.request.edit')
def post_request_ext2(request):
    form, error = JsonParser(
        Argument('id', type=int, required=False),
        Argument('deploy_id', type=int, help='缺少必要参数'),
        Argument('name', help='请输申请标题'),
        Argument('host_ids', type=list, filter=lambda x: len(x), help='请选择要部署的主机'),
        Argument('extra', type=dict, required=False),
        Argument('version', default=''),
        Argument('type', default='1'),
        Argument('plan', required=False),
        Argument('desc', required=False),
    ).parse(request.body)
    if error is None:
        deploy = Deploy.objects.filter(pk=form.deploy_id).first()
        if not deploy:
            return json_response(error='未找到该发布配置')
        extra = form.pop('extra')
        fields, err = _prepare_ext2_fields(deploy, form.name, extra, form.host_ids, form.version)
        if err:
            return json_response(error=err)
        form.update(fields)
        if form.id:
            req = DeployRequest.objects.get(pk=form.id)
            is_required_notify = deploy.is_audit and req.status == '-1'
            form.update(created_by=request.user, reason=None)
            req.update_by_dict(form)
        else:
            req = DeployRequest.objects.create(created_by=request.user, **form)
            is_required_notify = deploy.is_audit
        if is_required_notify:
            Thread(target=Helper.send_deploy_notify, args=(req, 'approve_req')).start()
    return json_response(error=error)


@auth('deploy.request.add')
def post_request_batch(request):
    form, error = JsonParser(
        Argument('name', help='请输入申请标题'),
        Argument('desc', required=False),
        Argument('plan', required=False),
        Argument('items', type=list, filter=lambda x: len(x) > 0, help='请至少选择一个应用'),
    ).parse(request.body)
    if error is not None:
        return json_response(error=error)

    deploy_ids = []
    for item in form['items']:
        if not isinstance(item, dict):
            return json_response(error='参数错误')
        try:
            deploy_ids.append(int(item.get('deploy_id')))
        except (TypeError, ValueError):
            return json_response(error='参数错误')

    deploys = {
        d.id: d
        for d in Deploy.objects.select_related('app', 'env').filter(pk__in=deploy_ids)
    }
    app_counts = Counter(deploys[d_id].app_id for d_id in deploy_ids if d_id in deploys)

    to_create = []
    for item, deploy_id in zip(form['items'], deploy_ids):
        deploy = deploys.get(deploy_id)
        if not deploy:
            return json_response(error='未找到该发布配置')
        if not _check_deploy_perm(request.user, deploy):
            return json_response(error='权限拒绝')

        label = f'【{deploy.app.name}({deploy.env.name})】' if app_counts[deploy.app_id] > 1 else f'【{deploy.app.name}】'
        item_name = (item.get('name') or form.name or '').strip()
        if not item_name:
            return json_response(error=f'{label}请输入申请标题')
        item_desc = item.get('desc') if 'desc' in item else form.desc
        item_plan = item.get('plan') if 'plan' in item else form.plan
        if item_plan == '':
            item_plan = None
        host_ids = item.get('host_ids')

        if deploy.extend == '1':
            fields, err = _prepare_ext1_fields(deploy, item.get('extra'), host_ids, label=label)
            if err:
                return json_response(error=err)
            fields.update(name=item_name, desc=item_desc, plan=item_plan, type='1')
        elif deploy.extend == '2':
            fields, err = _prepare_ext2_fields(
                deploy, item_name, item.get('extra'), host_ids, item.get('version') or '', label=label
            )
            if err:
                return json_response(error=err)
            fields.update(desc=item_desc, plan=item_plan, type='1')
        else:
            return json_response(error=f'{label}参数错误')
        to_create.append(fields)

    created = []
    with transaction.atomic():
        for fields in to_create:
            req = DeployRequest.objects.create(created_by=request.user, **fields)
            created.append(req)

    for req in created:
        if req.deploy.is_audit:
            Thread(target=Helper.send_deploy_notify, args=(req, 'approve_req')).start()

    return json_response({'count': len(created), 'ids': [r.id for r in created]})


@auth('deploy.request.do')
def post_request_batch_do(request):
    form, error = JsonParser(
        Argument('ids', type=list, filter=lambda x: len(x) > 0, help='请选择要发布的申请'),
        Argument('mode', default='parallel', filter=lambda x: x in ('parallel', 'serial'), help='参数错误'),
        Argument('stop_on_error', type=bool, default=True),
    ).parse(request.body)
    if error is not None:
        return json_response(error=error)

    seen = set()
    ids = []
    for raw_id in form.ids:
        try:
            r_id = int(raw_id)
        except (TypeError, ValueError):
            return json_response(error='参数错误')
        if r_id not in seen:
            seen.add(r_id)
            ids.append(r_id)

    now_str = human_datetime()
    plan_items = []
    response_items = []
    initial_state_map = {}
    parallel_groups = {}

    with transaction.atomic():
        query = {'pk__in': ids}
        if not request.user.is_supper:
            perms = request.user.deploy_perms
            query['deploy__app_id__in'] = perms['apps']
            query['deploy__env_id__in'] = perms['envs']
        reqs = DeployRequest.objects.select_for_update().select_related(
            'deploy', 'deploy__app', 'deploy__env'
        ).filter(**query)
        req_map = {r.id: r for r in reqs}
        for r_id in ids:
            if r_id not in req_map:
                return json_response(error='未找到指定发布申请')

        ordered_reqs = [req_map[r_id] for r_id in ids]
        for req in ordered_reqs:
            if req.status != '1':
                return json_response(error=f'发布申请【{req.name}】当前状态不是待发布，无法批量发布')

        for idx, req in enumerate(ordered_reqs):
            host_ids, with_local, outputs, err = _prepare_deploy_execution(req, 'all')
            if err:
                return json_response(error=err)

            if form.mode == 'serial':
                start_now = idx == 0
                plan_items.append((req.id, host_ids, with_local))
            else:
                group = parallel_groups.setdefault(req.deploy_id, [])
                start_now = len(group) == 0
                group.append((req.id, host_ids, with_local))

            if start_now:
                req.status = '2'
                req.do_at = now_str
                req.do_by = request.user
                req.save()
                batch_status = 'doing'
            else:
                batch_status = 'waiting'

            initial_state_map[req.id] = batch_status
            response_items.append({
                'id': req.id,
                'name': req.name,
                'app_name': req.deploy.app.name,
                'env_name': req.deploy.env.name,
                'version': req.version,
                'app_extend': req.deploy.extend,
                'token': req.deploy_key,
                'batch_status': batch_status,
                'outputs': outputs,
            })

    batch_id = uuid.uuid4().hex
    init_batch_state(batch_id, initial_state_map)
    language = get_request_language(request)
    if form.mode == 'serial':
        Thread(
            target=run_batch_serial,
            args=(batch_id, plan_items, request.user.id, form.stop_on_error, language)
        ).start()
    else:
        for group_items in parallel_groups.values():
            Thread(
                target=run_batch_parallel_group,
                args=(batch_id, group_items, request.user.id, language)
            ).start()

    return json_response({
        'batch_id': batch_id,
        'mode': form.mode,
        'items': response_items,
    })


@auth('deploy.request.view')
def get_request_batch_status(request):
    form, error = JsonParser(
        Argument('ids', help='参数错误'),
        Argument('batch_id', required=False),
    ).parse(request.GET)
    if error is not None:
        return json_response(error=error)

    try:
        id_list = [int(x) for x in str(form.ids).split(',') if x.strip()]
    except ValueError:
        return json_response(error='参数错误')
    if not id_list:
        return json_response(error='参数错误')

    query = {'pk__in': id_list}
    if not request.user.is_supper:
        perms = request.user.deploy_perms
        query['deploy__app_id__in'] = perms['apps']
        query['deploy__env_id__in'] = perms['envs']

    batch_states = get_batch_state(form.batch_id) if form.batch_id else {}
    data = {}
    for req in DeployRequest.objects.filter(**query):
        if req.status == '2':
            derived = 'doing'
        elif req.status in ('3', '4'):
            derived = 'success'
        elif req.status == '-3':
            derived = 'error'
        elif req.status == '1':
            derived = 'waiting'
        else:
            derived = 'error'
        data[str(req.id)] = {
            'status': req.status,
            'status_alias': req.get_status_display(),
            'reason': req.reason,
            'deploy_status': json.loads(req.deploy_status),
            'batch_status': batch_states.get(str(req.id)) or derived,
        }
    return json_response(data)


@auth('deploy.request.view')
def get_request_info(request):
    form, error = JsonParser(
        Argument('id', type=int, help='参数错误')
    ).parse(request.GET)
    if error is None:
        req = DeployRequest.objects.get(pk=form.id)
        response = req.to_dict(selects=('status', 'reason'))
        response['deploy_status'] = json.loads(req.deploy_status)
        response['status_alias'] = req.get_status_display()
        return json_response(response)
    return json_response(error=error)


@auth('deploy.request.add')
def do_upload(request):
    repos_dir = settings.REPOS_DIR
    file = request.FILES['file']
    deploy_id = request.POST.get('deploy_id')
    if file and deploy_id:
        dir_name = os.path.join(repos_dir, deploy_id)
        file_name = datetime.now().strftime("%Y%m%d%H%M%S")
        command = f'mkdir -p {dir_name} && cd {dir_name} && ls | sort  -rn | tail -n +11 | xargs rm -rf'
        code, outputs = subprocess.getstatusoutput(command)
        if code != 0:
            return json_response(error=outputs)
        with open(os.path.join(dir_name, file_name), 'wb') as f:
            for chunk in file.chunks():
                f.write(chunk)
        return json_response(file_name)
    else:
        return HttpResponseBadRequest()

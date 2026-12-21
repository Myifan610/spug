/**
 * Copyright (c) OpenSpug Organization. https://github.com/openspug/spug
 * Copyright (c) <spug.dev@gmail.com>
 * Released under the AGPL-3.0 License.
 */
import React, { useState, useEffect, useRef } from 'react';
import { observer } from 'mobx-react';
import { Modal, Form, Input, Select, DatePicker, Button, Upload, Tag, Space, message } from 'antd';
import {
  LoadingOutlined,
  SyncOutlined,
  OrderedListOutlined,
  BuildOutlined,
  UploadOutlined,
  CloseOutlined,
} from '@ant-design/icons';
import HostSelector from './HostSelector';
import { http, history, includes, clsNames, X_TOKEN, t } from 'libs';
import envStore from 'pages/config/environment/store';
import store from './store';
import styles from './index.module.less';
import lds from 'lodash';
import moment from 'moment';

function NoVersions() {
  return (
    <div>
      <span>{t('未找到符合条件的版本，')}</span>
      <Button
        type="link"
        style={{padding: 0}}
        onClick={() => history.push('/deploy/repository')}>
        {t('去构建新版本？')}</Button>
    </div>
  )
}

function getDefaultSelection(type, extra, versions, repositories) {
  const branches = versions.branches || {};
  const tags = versions.tags || {};
  const repos = repositories || [];
  if (type === 'branch') {
    let branch = extra && extra[1];
    let commit = null;
    if (branch && branches[branch]) {
      commit = lds.get(branches[branch], '0.id') || null;
    } else {
      branch = lds.get(Object.keys(branches), 0);
      commit = branch ? (lds.get(branches, [branch, 0, 'id']) || null) : null;
    }
    return {git_type: 'branch', extra1: branch, extra2: commit};
  }
  if (type === 'tag') {
    return {git_type: 'tag', extra1: lds.get(Object.keys(tags), 0), extra2: null};
  }
  return {git_type: 'repository', extra1: lds.get(repos, '0.id'), extra2: null};
}

function initFromHistory(deployId, versions, repositories) {
  const historyItem = store.records.find(x => x.extra && x.deploy_id === deployId);
  if (historyItem) {
    const type = historyItem.extra[0];
    return {
      extra: historyItem.extra,
      ...getDefaultSelection(type, historyItem.extra, versions, repositories),
    };
  }
  return {
    extra: [],
    ...getDefaultSelection('branch', [], versions, repositories),
  };
}

export default observer(function BatchForm() {
  const [form] = Form.useForm();
  const mountedRef = useRef(true);
  const [loading, setLoading] = useState(false);
  const [plan, setPlan] = useState();
  const [activeHostDeployId, setActiveHostDeployId] = useState(null);
  const [items, setItems] = useState(() => (
    store.batchDeploys.map(deploy => ({
      deploy_id: deploy.id,
      app_id: deploy.app_id,
      app_name: deploy.app_name,
      app_key: deploy.app_key,
      env_id: deploy.env_id,
      env_name: deploy.env_name || lds.get(envStore.idMap, `${deploy.env_id}.name`) || '',
      extend: deploy.extend,
      require_upload: deploy.require_upload,
      app_host_ids: lds.clone(deploy.host_ids || []),
      host_ids: lds.clone(deploy.host_ids || []),
      // ext1 state
      fetching: deploy.extend === '1',
      fetchError: '',
      initialized: false,
      versions: {},
      repositories: [],
      extra: [],
      git_type: 'branch',
      extra1: undefined,
      extra2: undefined,
      // ext2 state
      version: '',
      uploading: false,
      fileList: [],
    }))
  ));

  useEffect(() => {
    mountedRef.current = true;
    const ext1Items = items.filter(x => x.extend === '1');
    ext1Items.forEach(item => fetchItemVersions(item.deploy_id, item.app_id));
    return () => {
      mountedRef.current = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function updateItem(deployId, updater) {
    if (!mountedRef.current) return;
    setItems(prev => prev.map(item => {
      if (item.deploy_id !== deployId) return item;
      const patch = typeof updater === 'function' ? updater(item) : updater;
      return {...item, ...patch};
    }));
  }

  function fetchItemVersions(deployId, appId) {
    updateItem(deployId, {fetching: true, fetchError: ''});
    const p1 = http.get(`/api/app/deploy/${deployId}/versions/`, {timeout: 300000});
    const p2 = http.get('/api/repository/', {params: {app_id: appId}});
    Promise.all([p1, p2])
      .then(([res1, res2]) => {
        updateItem(deployId, item => {
          const base = {
            versions: res1 || {},
            repositories: res2 || [],
            fetching: false,
            fetchError: '',
          };
          if (!item.initialized) {
            return {
              ...base,
              initialized: true,
              ...initFromHistory(deployId, res1 || {}, res2 || []),
            };
          }
          return base;
        });
      })
      .catch(() => {
        updateItem(deployId, {fetching: false, fetchError: t('获取版本失败，请重试')});
      });
  }

  function handleRefreshAll() {
    items.filter(x => x.extend === '1' && !x.fetching).forEach(item => {
      fetchItemVersions(item.deploy_id, item.app_id);
    });
  }

  function handleSwitchType(deployId, type) {
    updateItem(deployId, item => ({
      ...getDefaultSelection(type, item.extra, item.versions, item.repositories),
    }));
  }

  function handleSwitchExtra1(deployId, value) {
    updateItem(deployId, item => {
      if (item.git_type === 'branch') {
        const branches = item.versions.branches || {};
        return {extra1: value, extra2: lds.get(branches, [value, 0, 'id']) || null};
      }
      return {extra1: value};
    });
  }

  function handleUpload(deployId, file) {
    updateItem(deployId, {uploading: true});
    const formData = new FormData();
    formData.append('file', file);
    formData.append('deploy_id', deployId);
    http.post('/api/deploy/request/upload/', formData, {timeout: 300000})
      .then(res => {
        file.path = res;
        updateItem(deployId, {fileList: [file]});
      })
      .finally(() => updateItem(deployId, {uploading: false}));
    return false;
  }

  function handleUploadChange(deployId, info) {
    if (info.fileList.length === 0) {
      updateItem(deployId, {fileList: []});
    }
  }

  function handleRemoveItem(deployId) {
    setItems(prev => prev.filter(x => x.deploy_id !== deployId));
    if (activeHostDeployId === deployId) setActiveHostDeployId(null);
  }

  function handleSubmit() {
    const formData = form.getFieldsValue();
    const title = (formData.name || '').trim();
    if (!title) {
      return message.error(t('请输入申请标题'));
    }
    if (items.some(x => x.fetching)) {
      return message.error(t('仍有应用正在加载版本，请稍后再提交'));
    }
    if (items.some(x => x.uploading)) {
      return message.error(t('仍有应用正在上传文件，请稍后再提交'));
    }

    const payloadItems = [];
    for (let item of items) {
      if (!item.host_ids || item.host_ids.length === 0) {
        return message.error(t('【{}】请至少选择一个要发布的主机', item.app_name));
      }
      if (item.extend === '1') {
        if (item.git_type === 'branch') {
          if (!item.extra1 || !item.extra2) {
            return message.error(t('【{}】请选择要发布的分支及Commit ID', item.app_name));
          }
        } else if (!item.extra1) {
          return message.error(t('【{}】请选择要发布的版本', item.app_name));
        }
        payloadItems.push({
          deploy_id: item.deploy_id,
          host_ids: item.host_ids,
          extra: [item.git_type, item.extra1, item.extra2],
        });
      } else {
        if (item.require_upload && item.fileList.length === 0) {
          return message.error(t('【{}】请上传要传输的数据', item.app_name));
        }
        payloadItems.push({
          deploy_id: item.deploy_id,
          host_ids: item.host_ids,
          version: item.version || '',
          extra: item.fileList.length > 0 ? lds.pick(item.fileList[0], ['path', 'name']) : null,
        });
      }
    }

    setLoading(true);
    const body = {
      name: title,
      desc: formData.desc,
      items: payloadItems,
    };
    if (plan) body.plan = plan.format('YYYY-MM-DD HH:mm:00');
    http.post('/api/deploy/request/batch/', body)
      .then(res => {
        message.success(t('成功创建 {} 条发布申请', res.count));
        store.batchAddVisible = false;
        store.fetchRecords();
      }, () => setLoading(false));
  }

  const hasExt1 = items.some(x => x.extend === '1');
  const activeHostItem = items.find(x => x.deploy_id === activeHostDeployId);

  return (
    <Modal
      open
      width={880}
      maskClosable={false}
      title={t('批量新建发布申请（{} 个应用）', items.length)}
      onCancel={() => store.batchAddVisible = false}
      confirmLoading={loading}
      onOk={handleSubmit}>
      <Form form={form} labelCol={{span: 4}} wrapperCol={{span: 18}}>
        <Form.Item required name="name" label={t('申请标题')}>
          <Input placeholder={t('请输入申请标题')}/>
        </Form.Item>
        <Form.Item name="desc" label={t('备注信息')}>
          <Input placeholder={t('请输入备注信息')}/>
        </Form.Item>
        <Form.Item label={t('定时发布')} tooltip={t('在到达指定时间后自动发布，会有最多1分钟的延迟。')}>
          <DatePicker
            showTime
            value={plan}
            style={{width: 200}}
            format="YYYY-MM-DD HH:mm"
            placeholder={t('请设置发布时间')}
            onChange={setPlan}/>
          {plan ? <span style={{marginLeft: 16, fontSize: 12, color: '#888'}}>{t('大约 {}', plan.fromNow())}</span> : null}
        </Form.Item>
      </Form>

      <div className={styles.batchSectionHeader}>
        <span className={styles.batchSectionTitle}>{t('已选应用配置（{} 个）', items.length)}</span>
        {hasExt1 && (
          <Button
            type="link"
            size="small"
            icon={<SyncOutlined/>}
            disabled={items.some(x => x.fetching)}
            onClick={handleRefreshAll}>
            {t('刷新全部版本')}
          </Button>
        )}
      </div>

      <div className={styles.batchCardList}>
        {items.map(item => {
          const {branches, tags} = item.versions;
          return (
            <div key={item.deploy_id} className={styles.batchAppCard}>
              <div className={styles.batchAppHeader}>
                <Space size={8}>
                  {item.extend === '1'
                    ? <OrderedListOutlined style={{color: '#2563fc'}}/>
                    : <BuildOutlined style={{color: '#2563fc'}}/>}
                  <span className={styles.batchAppName}>{item.app_name}</span>
                  {item.env_name && <Tag color="blue">{item.env_name}</Tag>}
                  <span className={styles.batchAppKey}>{item.app_key}</span>
                </Space>
                <Space size={12}>
                  <span style={{fontSize: 12, color: '#666'}}>
                    {t('已选择 {} 台（可选{}）', item.host_ids.length, item.app_host_ids.length)}
                  </span>
                  <Button
                    type="link"
                    size="small"
                    style={{padding: 0}}
                    onClick={() => setActiveHostDeployId(item.deploy_id)}>
                    {t('选择主机')}
                  </Button>
                  {items.length > 1 && (
                    <Button
                      type="text"
                      danger
                      size="small"
                      icon={<CloseOutlined/>}
                      onClick={() => handleRemoveItem(item.deploy_id)}>
                      {t('移除')}
                    </Button>
                  )}
                </Space>
              </div>

              {item.extend === '1' ? (
                <div className={styles.batchAppBody}>
                  <div className={styles.batchFormRow}>
                    <span className={styles.batchFormLabel}>{t('选择版本')}</span>
                    <Input.Group compact style={{width: 470}}>
                      <Select
                        value={item.git_type}
                        onChange={v => handleSwitchType(item.deploy_id, v)}
                        style={{width: 105}}>
                        <Select.Option value="branch">Branch</Select.Option>
                        <Select.Option value="tag">Tag</Select.Option>
                        <Select.Option value="repository">{t('构建仓库')}</Select.Option>
                      </Select>
                      <Select
                        showSearch
                        style={{width: 365}}
                        value={item.extra1}
                        loading={item.fetching}
                        placeholder={t('请稍等')}
                        onChange={v => handleSwitchExtra1(item.deploy_id, v)}
                        notFoundContent={item.git_type === 'repository' ? <NoVersions/> : undefined}
                        filterOption={(input, option) => includes(option.content, input)}>
                        {item.git_type === 'branch' ? (
                          Object.keys(branches || {}).map(b => (
                            <Select.Option key={b} value={b} content={b}>{b}</Select.Option>
                          ))
                        ) : item.git_type === 'tag' ? (
                          Object.entries(tags || {}).map(([tag, info]) => (
                            <Select.Option key={tag} value={tag} content={`${tag} ${info.author} ${info.message}`}>
                              <div style={{display: 'flex', justifyContent: 'space-between'}}>
                                <span style={{
                                  width: 210,
                                  overflow: 'hidden',
                                  textOverflow: 'ellipsis',
                                }}>{`${tag} ${info.author} ${info.message}`}</span>
                                <span style={{color: '#999', fontSize: 12}}>{info['date']}</span>
                              </div>
                            </Select.Option>
                          ))
                        ) : (
                          item.repositories.map(repo => (
                            <Select.Option key={repo.id} value={repo.id} content={repo.version}>
                              <div style={{display: 'flex', justifyContent: 'space-between'}}>
                                <span>{repo.env_name} - {repo.version}</span>
                                <span style={{color: '#999', fontSize: 12}}>{t('构建于')} {moment(repo.created_at).fromNow()}</span>
                              </div>
                            </Select.Option>
                          ))
                        )}
                      </Select>
                    </Input.Group>
                    <div style={{marginLeft: 12}}>
                      {item.fetching ? (
                        <LoadingOutlined style={{fontSize: 16, color: '#1890ff'}}/>
                      ) : (
                        <Button
                          type="link"
                          size="small"
                          icon={<SyncOutlined/>}
                          onClick={() => fetchItemVersions(item.deploy_id, item.app_id)}>
                          {item.fetchError ? t('重试') : t('刷新')}
                        </Button>
                      )}
                    </div>
                  </div>

                  {item.fetchError && (
                    <div className={styles.batchErrorText}>{item.fetchError}</div>
                  )}

                  {item.git_type === 'branch' && (
                    <div className={styles.batchFormRow} style={{marginTop: 10}}>
                      <span className={styles.batchFormLabel}>{t('Commit ID')}</span>
                      <Select
                        value={item.extra2}
                        style={{width: 470}}
                        placeholder={t('请选择')}
                        onChange={v => updateItem(item.deploy_id, {extra2: v})}>
                        {item.extra1 && branches && branches[item.extra1] ? branches[item.extra1].map(commit => (
                          <Select.Option key={commit.id} value={commit.id}>
                            <div style={{display: 'flex', justifyContent: 'space-between'}}>
                              <span style={{
                                width: 320,
                                overflow: 'hidden',
                                textOverflow: 'ellipsis',
                              }}>{commit.id.substr(0, 6)} {commit['author']} {commit['message']}</span>
                              <span style={{color: '#999', fontSize: 12}}>{commit['date']}</span>
                            </div>
                          </Select.Option>
                        )) : null}
                      </Select>
                    </div>
                  )}
                </div>
              ) : (
                <div className={styles.batchAppBody}>
                  <div className={styles.batchFormRow}>
                    <span className={styles.batchFormLabel}>SPUG_RELEASE</span>
                    <Input
                      style={{width: 470}}
                      value={item.version}
                      placeholder={t('请输入环境变量 SPUG_RELEASE 的值')}
                      onChange={e => updateItem(item.deploy_id, {version: e.target.value})}/>
                  </div>
                  {item.require_upload && (
                    <div className={styles.batchFormRow} style={{marginTop: 10, alignItems: 'flex-start'}}>
                      <span className={styles.batchFormLabel}>{t('上传数据')}</span>
                      <div
                        style={{width: 470}}
                        className={clsNames(styles.upload, item.fileList.length ? styles.uploadHide : null)}>
                        <Upload.Dragger
                          name="file"
                          fileList={item.fileList}
                          headers={{'X-Token': X_TOKEN}}
                          beforeUpload={file => handleUpload(item.deploy_id, file)}
                          data={{deploy_id: item.deploy_id}}
                          onChange={info => handleUploadChange(item.deploy_id, info)}>
                          <Button type="link" loading={item.uploading} icon={<UploadOutlined/>}>
                            {t('点击或拖动文件至此区域上传')}
                          </Button>
                        </Upload.Dragger>
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>
          );
        })}
      </div>

      {activeHostItem && (
        <HostSelector
          title={t('可选主机列表 - {}', activeHostItem.app_name)}
          host_ids={activeHostItem.host_ids}
          app_host_ids={activeHostItem.app_host_ids}
          onCancel={() => setActiveHostDeployId(null)}
          onOk={ids => updateItem(activeHostItem.deploy_id, {host_ids: ids})}/>
      )}
    </Modal>
  );
})

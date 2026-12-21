/**
 * Copyright (c) OpenSpug Organization. https://github.com/openspug/spug
 * Copyright (c) <spug.dev@gmail.com>
 * Released under the AGPL-3.0 License.
 */
import React, { useState } from 'react';
import { observer } from 'mobx-react';
import { Modal, Alert, Radio, Checkbox, Table, Button, Space, Tag, message } from 'antd';
import { ArrowUpOutlined, ArrowDownOutlined } from '@ant-design/icons';
import { http, t } from 'libs';

export default observer(function BatchDeployModal(props) {
  const [orderedRequests, setOrderedRequests] = useState(() => [...props.requests]);
  const [mode, setMode] = useState('parallel');
  const [stopOnError, setStopOnError] = useState(true);
  const [loading, setLoading] = useState(false);

  function moveItem(index, delta) {
    const target = index + delta;
    if (target < 0 || target >= orderedRequests.length) return;
    setOrderedRequests(prev => {
      const next = [...prev];
      const temp = next[index];
      next[index] = next[target];
      next[target] = temp;
      return next;
    });
  }

  function handleSubmit() {
    if (orderedRequests.length === 0) return;
    setLoading(true);
    http.post('/api/deploy/request/batch/do/', {
      ids: orderedRequests.map(x => x.id),
      mode,
      stop_on_error: stopOnError,
    })
      .then(res => {
        message.success(t('已发起 {} 个发布任务', res.items.length));
        props.onSuccess(res);
      }, () => setLoading(false));
  }

  const columns = [];
  if (mode === 'serial') {
    columns.push({
      title: t('顺序'),
      width: 110,
      render: (_, __, index) => (
        <Space size={4}>
          <span>{index + 1}</span>
          <Button
            type="text"
            size="small"
            icon={<ArrowUpOutlined/>}
            disabled={index === 0}
            onClick={() => moveItem(index, -1)}/>
          <Button
            type="text"
            size="small"
            icon={<ArrowDownOutlined/>}
            disabled={index === orderedRequests.length - 1}
            onClick={() => moveItem(index, 1)}/>
        </Space>
      ),
    });
  }
  columns.push(
    {
      title: t('应用'),
      dataIndex: 'app_name',
      width: 140,
    },
    {
      title: t('发布环境'),
      dataIndex: 'env_name',
      width: 110,
      render: v => <Tag color="blue">{v}</Tag>,
    },
    {
      title: t('申请标题'),
      dataIndex: 'name',
      ellipsis: true,
    },
    {
      title: t('版本'),
      dataIndex: 'version',
      width: 150,
      ellipsis: true,
    },
    {
      title: t('主机数'),
      width: 80,
      render: row => t('{}台', (row.host_ids || []).length),
    }
  );

  return (
    <Modal
      open
      width={780}
      maskClosable={false}
      title={t('批量发布确认（{} 项）', orderedRequests.length)}
      okText={t('开始发布')}
      cancelText={t('取消')}
      confirmLoading={loading}
      onCancel={props.onCancel}
      onOk={handleSubmit}>
      <Alert
        type="info"
        showIcon
        style={{marginBottom: 16}}
        message={t('将对选中的待发布申请执行全量发布（发布各申请单配置的所有目标主机）。')}/>

      <div style={{marginBottom: 12, display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8}}>
        <Space size={16}>
          <span style={{fontWeight: 500}}>{t('执行方式：')}</span>
          <Radio.Group value={mode} onChange={e => setMode(e.target.value)}>
            <Radio value="parallel">{t('并行发布')}</Radio>
            <Radio value="serial">{t('串行发布')}</Radio>
          </Radio.Group>
        </Space>
        {mode === 'serial' ? (
          <Checkbox checked={stopOnError} onChange={e => setStopOnError(e.target.checked)}>
            {t('遇到发布失败时停止后续项目')}
          </Checkbox>
        ) : (
          <span style={{color: '#888', fontSize: 12}}>
            {t('同一应用和环境的多个申请将按顺序执行，避免冲突。')}
          </span>
        )}
      </div>

      <Table
        rowKey="id"
        size="small"
        columns={columns}
        dataSource={orderedRequests}
        pagination={false}
        scroll={{y: 340}}/>
    </Modal>
  );
})

/**
 * Copyright (c) OpenSpug Organization. https://github.com/openspug/spug
 * Copyright (c) <spug.dev@gmail.com>
 * Released under the AGPL-3.0 License.
 */
import React, { useState, useEffect } from 'react';
import { Link } from 'react-router-dom';
import { observer } from 'mobx-react';
import { Modal, Menu, Spin, Input, Checkbox, Button, Badge } from 'antd';
import { OrderedListOutlined, BuildOutlined, SearchOutlined } from '@ant-design/icons';
import { includes, http, clsNames, t } from 'libs';
import styles from './index.module.less';
import envStore from 'pages/config/environment/store';
import lds from 'lodash';

export default observer(function AppSelector(props) {
  const [fetching, setFetching] = useState(false);
  const [env_id, setEnvId] = useState();
  const [search, setSearch] = useState('');
  const [deploys, setDeploys] = useState([]);
  const [selectedIds, setSelectedIds] = useState([]);

  useEffect(() => {
    if (!props.visible) {
      setSelectedIds([]);
      setSearch('');
      return;
    }
    setSelectedIds([]);
    setSearch('');
    setFetching(true);
    http.get('/api/app/deploy/')
      .then(res => setDeploys(res))
      .finally(() => setFetching(false))
    if (!envStore.records.length) {
      envStore.fetchRecords().then(_initEnv)
    } else if (!env_id) {
      _initEnv()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [props.visible])

  function _initEnv() {
    if (envStore.records.length) {
      setEnvId(envStore.records[0].id)
    }
  }

  function handleToggle(item) {
    if (!props.multiple) {
      props.onSelect(item);
      return;
    }
    setSelectedIds(prev => (
      prev.includes(item.id)
        ? prev.filter(id => id !== item.id)
        : [...prev, item.id]
    ));
  }

  function handleToggleAll(records, allChecked) {
    const visibleIds = records.map(x => x.id);
    if (allChecked) {
      setSelectedIds(prev => prev.filter(id => !visibleIds.includes(id)));
    } else {
      setSelectedIds(prev => {
        const next = [...prev];
        for (let id of visibleIds) {
          if (!next.includes(id)) next.push(id);
        }
        return next;
      });
    }
  }

  function handleConfirm() {
    const deployMap = lds.keyBy(deploys, 'id');
    const selected = selectedIds
      .map(id => deployMap[id])
      .filter(Boolean)
      .map(item => ({
        ...item,
        env_name: lds.get(envStore.idMap, `${item.env_id}.name`),
      }));
    props.onSelect(selected);
  }

  let records = deploys.filter(x => x.env_id === Number(env_id));
  if (search) records = records.filter(x => includes(x['app_name'], search) || includes(x['app_key'], search));
  if (props.filter) records = records.filter(x => props.filter(x));

  const countByEnv = {};
  if (props.multiple) {
    const deployMap = lds.keyBy(deploys, 'id');
    for (let id of selectedIds) {
      const item = deployMap[id];
      if (item) countByEnv[item.env_id] = (countByEnv[item.env_id] || 0) + 1;
    }
  }

  const visibleSelectedCount = props.multiple
    ? records.filter(x => selectedIds.includes(x.id)).length
    : 0;
  const allChecked = records.length > 0 && visibleSelectedCount === records.length;
  const indeterminate = visibleSelectedCount > 0 && visibleSelectedCount < records.length;

  const footer = props.multiple ? (
    <div className={styles.appSelectorFooter}>
      <div>
        {t('已选择 {} 个应用', selectedIds.length)}
        {selectedIds.length > 0 && (
          <Button type="link" size="small" onClick={() => setSelectedIds([])}>{t('清空')}</Button>
        )}
      </div>
      <div>
        <Button onClick={props.onCancel}>{t('取消')}</Button>
        <Button
          type="primary"
          disabled={selectedIds.length === 0}
          style={{marginLeft: 8}}
          onClick={handleConfirm}>{t('确定')}</Button>
      </div>
    </div>
  ) : null;

  return (
    <Modal
      open={props.visible}
      width={800}
      maskClosable={false}
      title={props.multiple ? t('选择应用（可复选）') : t('选择应用')}
      bodyStyle={{padding: 0}}
      onCancel={props.onCancel}
      footer={footer}>
      <div className={styles.appSelector}>
        <div className={styles.left}>
          <Spin spinning={envStore.isFetching}>
            <Menu
              mode="inline"
              selectedKeys={[String(env_id)]}
              style={{border: 'none'}}
              items={envStore.records.map(x => ({
                key: x.id,
                title: x.name,
                label: props.multiple && countByEnv[x.id] > 0 ? (
                  <div className={styles.envMenuItem}>
                    <span className={styles.envMenuText}>{x.name}</span>
                    <Badge count={countByEnv[x.id]} size="small" style={{backgroundColor: '#2563fc'}}/>
                  </div>
                ) : x.name,
              }))}
              onSelect={({selectedKeys}) => setEnvId(selectedKeys[0])}/>
          </Spin>
        </div>

        <div className={styles.right}>
          <Spin spinning={fetching}>
            <div className={styles.title}>
              <div className={styles.text}>{lds.get(envStore.idMap, `${env_id}.name`)}</div>
              <Input
                allowClear
                value={search}
                style={{width: 200}}
                placeholder={t('请输入快速检索应用')}
                prefix={<SearchOutlined style={{color: 'rgba(0, 0, 0, 0.25)'}}/>}
                onChange={e => setSearch(e.target.value)}/>
            </div>
            {props.multiple && records.length > 0 && (
              <div className={styles.selectAllBar}>
                <Checkbox
                  checked={allChecked}
                  indeterminate={indeterminate}
                  onChange={() => handleToggleAll(records, allChecked)}>
                  {t('全选')} ({visibleSelectedCount}/{records.length})
                </Checkbox>
              </div>
            )}
            <div style={{height: props.multiple ? 504 : 540, overflow: 'auto'}}>
              {records.map(item => {
                const isSelected = props.multiple && selectedIds.includes(item.id);
                return (
                  <div
                    key={item.id}
                    className={clsNames(styles.appItem, isSelected && styles.appItemSelected)}
                    onClick={() => handleToggle(item)}>
                    {props.multiple && (
                      <Checkbox
                        checked={isSelected}
                        style={{marginRight: 12}}
                        onClick={e => e.stopPropagation()}
                        onChange={() => handleToggle(item)}/>
                    )}
                    {item.extend === '1' ? <OrderedListOutlined/> : <BuildOutlined/>}
                    <div className={styles.body}>{item.app_name}</div>
                    <div style={{color: '#999'}}>{item.app_key}</div>
                  </div>
                );
              })}
              {records.length === 0 &&
              <div className={styles.tips}>{t('该环境下还没有可发布或构建的应用哦，快去')}<Link to="/deploy/app">{t('应用管理')}</Link>{t('创建应用发布配置吧。')}</div>}
            </div>
          </Spin>
        </div>
      </div>
    </Modal>
  )
})

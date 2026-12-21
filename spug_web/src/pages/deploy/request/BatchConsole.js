/**
 * Copyright (c) OpenSpug Organization. https://github.com/openspug/spug
 * Copyright (c) <spug.dev@gmail.com>
 * Released under the AGPL-3.0 License.
 */
import React, { useEffect, useRef, useState } from 'react';
import { observer, useLocalStore } from 'mobx-react';
import { Tooltip, Modal, Card, Tag, Space } from 'antd';
import {
  LoadingOutlined,
  CheckCircleOutlined,
  ExclamationCircleOutlined,
  CodeOutlined,
  StopOutlined,
  ShrinkOutlined,
  ClockCircleOutlined,
  CloseOutlined,
  MinusCircleOutlined,
} from '@ant-design/icons';
import { FitAddon } from 'xterm-addon-fit';
import { Terminal } from 'xterm';
import styles from './console.module.less';
import { clsNames, http, X_TOKEN, t } from 'libs';
import store from './store';
import gStore from 'gStore';
import lds from 'lodash';

function getSortedSides(outputs) {
  const list = Object.values(outputs || {}).map(x => lds.pick(x, ['id', 'title']));
  return lds.reverse(lds.sortBy(list, [x => String(x.id)]));
}

function BatchStatusIcon({ status }) {
  switch (status) {
    case 'error':
      return <ExclamationCircleOutlined style={{color: '#ff4d4f'}}/>;
    case 'success':
      return <CheckCircleOutlined style={{color: '#52c41a'}}/>;
    case 'doing':
      return <LoadingOutlined style={{color: '#1890ff'}}/>;
    case 'skipped':
      return <MinusCircleOutlined style={{color: '#bfbfbf'}}/>;
    default:
      return <ClockCircleOutlined style={{color: '#faad14'}}/>;
  }
}

function HostStatusIcon({ status }) {
  switch (status) {
    case 'error':
      return <ExclamationCircleOutlined style={{color: 'red'}}/>;
    case 'success':
      return <CheckCircleOutlined style={{color: '#52c41a'}}/>;
    case 'doing':
      return <LoadingOutlined style={{color: '#1890ff'}}/>;
    default:
      return <ClockCircleOutlined style={{color: '#faad14'}}/>;
  }
}

function BatchConsole(props) {
  const { batch } = props;
  const el = useRef();
  const termRef = useRef();
  const fitPluginRef = useRef();
  const activeReqIdRef = useRef();
  const activeKeyRef = useRef();
  const socketsRef = useRef({});
  const openedSocketsRef = useRef({});
  const drainTimersRef = useRef({});
  const batchStatusRef = useRef({});
  const fetchedFinalRef = useRef({});
  const mountedRef = useRef(true);

  const state = useLocalStore(() => {
    const outputsMap = {};
    const batchStatusMap = {};
    for (let item of batch.items) {
      outputsMap[item.id] = lds.cloneDeep(item.outputs || {});
      batchStatusMap[item.id] = item.batch_status || 'waiting';
    }
    return { outputsMap, batchStatusMap };
  });

  const firstItem = batch.items[0];
  const initialSides = firstItem ? getSortedSides(state.outputsMap[firstItem.id]) : [];
  const [activeReqId, setActiveReqId] = useState(firstItem ? firstItem.id : null);
  const [activeKey, setActiveKey] = useState(initialSides[0] ? initialSides[0].id : null);
  const [miniMode, setMiniMode] = useState(false);
  const [terminating, setTerminating] = useState(false);

  activeReqIdRef.current = activeReqId;
  activeKeyRef.current = activeKey;

  function openSocket(reqId) {
    if (!mountedRef.current || socketsRef.current[reqId]) return;
    let index = 0;
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const socket = new WebSocket(`${protocol}//${window.location.host}/api/ws/request/${reqId}/?x-token=${X_TOKEN}`);
    socketsRef.current[reqId] = socket;
    openedSocketsRef.current[reqId] = true;

    socket.onopen = () => socket.send(String(index));
    socket.onmessage = e => {
      if (e.data === 'pong') {
        if (['success', 'error', 'skipped'].includes(batchStatusRef.current[reqId])) {
          closeSocket(reqId);
          return;
        }
        socket.send(String(index));
        return;
      }
      index += 1;
      const { key, data, status } = JSON.parse(e.data);
      const reqOutputs = state.outputsMap[reqId];
      if (!reqOutputs || !reqOutputs[key]) return;
      if (!lds.isNil(data)) {
        reqOutputs[key].data += data;
        if (activeReqIdRef.current === reqId && activeKeyRef.current === key && termRef.current) {
          termRef.current.write(data);
        }
      }
      if (!lds.isNil(status)) {
        reqOutputs[key].status = status;
      }
    };
    socket.onerror = () => {
      const msg = '\r\n\x1b[31mWebsocket connection failed!\x1b[0m';
      const reqOutputs = state.outputsMap[reqId] || {};
      for (let key of Object.keys(reqOutputs)) {
        if (activeReqIdRef.current === reqId && activeKeyRef.current === key && termRef.current) {
          termRef.current.write(msg);
        }
        reqOutputs[key].data += msg;
      }
    };
  }

  function closeSocket(reqId) {
    if (drainTimersRef.current[reqId]) {
      clearTimeout(drainTimersRef.current[reqId]);
      delete drainTimersRef.current[reqId];
    }
    const socket = socketsRef.current[reqId];
    if (socket) {
      delete socketsRef.current[reqId];
      try {
        socket.close();
      } catch (e) {
        // ignore close errors
      }
    }
  }

  function scheduleCloseSocket(reqId) {
    if (!socketsRef.current[reqId] || drainTimersRef.current[reqId]) return;
    drainTimersRef.current[reqId] = setTimeout(() => closeSocket(reqId), 2500);
  }

  function backfillOutputs(reqId) {
    if (fetchedFinalRef.current[reqId]) return;
    fetchedFinalRef.current[reqId] = true;
    http.get(`/api/deploy/request/${reqId}/`)
      .then(res => {
        if (!mountedRef.current || !res || !res.outputs) return;
        state.outputsMap[reqId] = res.outputs;
        if (activeReqIdRef.current === reqId && termRef.current) {
          const curOutputs = res.outputs;
          const targetKey = curOutputs[activeKeyRef.current]
            ? activeKeyRef.current
            : (getSortedSides(curOutputs)[0]?.id || null);
          if (targetKey !== null && targetKey !== undefined) {
            setActiveKey(targetKey);
            activeKeyRef.current = targetKey;
            termRef.current.reset();
            termRef.current.write(curOutputs[targetKey]?.data || '');
          }
        }
      })
      .catch(() => {
        // keep placeholder outputs if backfill fails
      });
  }

  useEffect(() => {
    mountedRef.current = true;
    const term = new Terminal({
      disableStdin: true,
      fontSize: 14,
      lineHeight: 1.2,
      fontFamily: gStore.terminal.fontFamily,
      theme: { background: '#2b2b2b', foreground: '#A9B7C6', cursor: '#2b2b2b' },
    });
    const fitPlugin = new FitAddon();
    term.attachCustomKeyEventHandler(arg => {
      if (arg.ctrlKey && arg.code === 'KeyC' && arg.type === 'keydown') {
        document.execCommand('copy');
        return false;
      }
      return true;
    });
    term.loadAddon(fitPlugin);
    term.open(el.current);
    fitPlugin.fit();
    termRef.current = term;
    fitPluginRef.current = fitPlugin;

    if (firstItem && initialSides[0]) {
      const firstKey = initialSides[0].id;
      term.write(state.outputsMap[firstItem.id]?.[firstKey]?.data || '');
    }

    const resize = () => fitPluginRef.current && fitPluginRef.current.fit();
    window.addEventListener('resize', resize);

    for (let item of batch.items) {
      batchStatusRef.current[item.id] = item.batch_status || 'waiting';
      if (item.batch_status === 'doing') {
        openSocket(item.id);
      }
    }

    const idsParam = batch.items.map(x => x.id).join(',');
    let pollTimer = null;

    function pollStatus() {
      if (!mountedRef.current) return;
      http.get('/api/deploy/request/batch/status/', {
        params: { ids: idsParam, batch_id: batch.batch_id },
      })
        .then(res => {
          if (!mountedRef.current || !res) return;
          store.applyStatusUpdates(res);
          let hasActive = false;
          for (let item of batch.items) {
            const info = res[String(item.id)];
            if (!info) continue;
            const bStatus = info.batch_status;
            state.batchStatusMap[item.id] = bStatus;
            batchStatusRef.current[item.id] = bStatus;
            if (bStatus === 'doing') {
              hasActive = true;
              if (!socketsRef.current[item.id]) openSocket(item.id);
            } else if (bStatus === 'waiting') {
              hasActive = true;
            } else if (['success', 'error'].includes(bStatus)) {
              if (socketsRef.current[item.id]) {
                scheduleCloseSocket(item.id);
              } else if (!openedSocketsRef.current[item.id]) {
                backfillOutputs(item.id);
              }
            } else if (bStatus === 'skipped') {
              if (socketsRef.current[item.id]) closeSocket(item.id);
            }
          }
          if (!hasActive && pollTimer) {
            clearInterval(pollTimer);
            pollTimer = null;
          }
        })
        .catch(() => {
          // transient poll failure will retry on next tick
        });
    }

    pollTimer = setInterval(pollStatus, 2000);

    return () => {
      mountedRef.current = false;
      if (pollTimer) clearInterval(pollTimer);
      window.removeEventListener('resize', resize);
      for (let reqId of Object.keys(drainTimersRef.current)) {
        clearTimeout(drainTimersRef.current[reqId]);
      }
      drainTimersRef.current = {};
      for (let reqId of Object.keys(socketsRef.current)) {
        try {
          socketsRef.current[reqId].close();
        } catch (e) {
          // ignore close errors
        }
      }
      socketsRef.current = {};
      term.dispose();
      termRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!miniMode && fitPluginRef.current) {
      const timer = setTimeout(() => fitPluginRef.current && fitPluginRef.current.fit(), 100);
      return () => clearTimeout(timer);
    }
  }, [miniMode]);

  function handleSwitchKey(key, reqId = activeReqId) {
    setActiveKey(key);
    activeKeyRef.current = key;
    if (termRef.current) {
      termRef.current.reset();
      termRef.current.write(state.outputsMap[reqId]?.[key]?.data || '');
    }
  }

  function handleSwitchReq(reqId) {
    if (reqId === activeReqId) return;
    setActiveReqId(reqId);
    activeReqIdRef.current = reqId;
    const sides = getSortedSides(state.outputsMap[reqId]);
    const nextKey = sides[0] ? sides[0].id : null;
    handleSwitchKey(nextKey, reqId);
  }

  function handleTerminate() {
    if (!activeItem || !activeKey) return;
    setTerminating(true);
    http.post('/api/exec/terminate/', { token: activeItem.token, target: activeKey })
      .finally(() => setTerminating(false));
  }

  function openTerminal() {
    window.open(`/ssh?id=${activeKey}`);
  }

  const total = batch.items.length;
  let successCount = 0;
  let errorCount = 0;
  let doingCount = 0;
  let skippedCount = 0;
  for (let item of batch.items) {
    const s = state.batchStatusMap[item.id];
    if (s === 'success') successCount += 1;
    else if (s === 'error') errorCount += 1;
    else if (s === 'doing') doingCount += 1;
    else if (s === 'skipped') skippedCount += 1;
  }
  const doneCount = successCount + errorCount + skippedCount;

  const activeItem = batch.items.find(x => x.id === activeReqId) || firstItem;
  const activeOutputs = activeItem ? (state.outputsMap[activeItem.id] || {}) : {};
  const sides = getSortedSides(activeOutputs);
  const cItem = activeOutputs[activeKey] || {};
  const localTitle = activeItem && activeItem.app_extend === '2' ? t('本地动作') : t('构建');
  const currentTaskTitle = cItem.id === 'local' ? localTitle : cItem.title;

  return (
    <React.Fragment>
      {miniMode && (
        <Card
          className={styles.miniCard}
          bodyStyle={{padding: 0}}
          onClick={() => setMiniMode(false)}>
          <div className={styles.header}>
            <div className={styles.title}>{t('批量发布 ({}/{})', doneCount, total)}</div>
            <CloseOutlined onClick={e => {
              e.stopPropagation();
              store.showBatchConsole(batch, true);
            }}/>
          </div>
          <div className={styles.list}>
            {batch.items.map(item => (
              <div
                key={item.id}
                className={clsNames(styles.item, item.id === activeReqId && styles.active)}
                onClick={e => {
                  e.stopPropagation();
                  handleSwitchReq(item.id);
                  setMiniMode(false);
                }}>
                <BatchStatusIcon status={state.batchStatusMap[item.id]}/>
                <div className={styles.text}>{item.app_name} ({item.env_name})</div>
              </div>
            ))}
          </div>
        </Card>
      )}

      <Modal
        open={!miniMode}
        width="85%"
        footer={null}
        maskClosable={false}
        className={styles.container}
        bodyStyle={{padding: 0}}
        onCancel={() => store.showBatchConsole(batch, true)}
        title={[
          <Space key="1" size={8} wrap>
            <span>{t('批量发布')}</span>
            <Tag>{t('总计 {}', total)}</Tag>
            {doingCount > 0 && <Tag color="blue">{t('进行中 {}', doingCount)}</Tag>}
            {successCount > 0 && <Tag color="green">{t('成功 {}', successCount)}</Tag>}
            {errorCount > 0 && <Tag color="red">{t('失败 {}', errorCount)}</Tag>}
            {skippedCount > 0 && <Tag>{t('已跳过 {}', skippedCount)}</Tag>}
          </Space>,
          <div key="2" className={styles.miniIcon} onClick={() => setMiniMode(true)}>
            <ShrinkOutlined/>
          </div>,
        ]}>
        <div className={styles.batchOutput}>
          <div className={styles.reqSide}>
            <div className={styles.title}>{t('发布列表')}</div>
            <div className={styles.list}>
              {batch.items.map(item => (
                <div
                  key={item.id}
                  className={clsNames(styles.reqItem, item.id === activeReqId && styles.active)}
                  onClick={() => handleSwitchReq(item.id)}>
                  <BatchStatusIcon status={state.batchStatusMap[item.id]}/>
                  <div className={styles.reqMeta}>
                    <div className={styles.reqTitleRow}>
                      <span className={styles.reqAppName}>{item.app_name}</span>
                      <Tag color="blue" style={{margin: 0, fontSize: 11, lineHeight: '16px', padding: '0 4px'}}>{item.env_name}</Tag>
                    </div>
                    <div className={styles.reqName}>{item.name}</div>
                  </div>
                </div>
              ))}
            </div>
          </div>

          <div className={styles.side}>
            <div className={styles.title}>{t('任务列表')}</div>
            <div className={styles.list}>
              {sides.map(item => (
                <div
                  key={item.id}
                  className={clsNames(styles.item, item.id === activeKey && styles.active)}
                  onClick={() => handleSwitchKey(item.id)}>
                  <HostStatusIcon status={activeOutputs[item.id]?.status}/>
                  {item.id === 'local' ? (
                    <div className={styles.text} style={{color: '#0E989A'}}>{localTitle}</div>
                  ) : (
                    <div className={styles.text}>{item.title}</div>
                  )}
                </div>
              ))}
            </div>
          </div>

          <div className={styles.body}>
            <div className={styles.header}>
              <div className={styles.title}>
                {activeItem ? `${activeItem.app_name} (${activeItem.env_name})` : ''}
                {currentTaskTitle ? ` / ${currentTaskTitle}` : ''}
              </div>
              {terminating ? (
                <LoadingOutlined className={styles.icon} style={{color: '#faad14'}}/>
              ) : (
                <Tooltip title={t('终止发布')}>
                  {cItem.status === 'doing' ? (
                    <StopOutlined className={styles.icon} style={{color: '#faad14'}} onClick={handleTerminate}/>
                  ) : (
                    <StopOutlined className={styles.icon} style={{color: '#dfdfdf'}}/>
                  )}
                </Tooltip>
              )}
              {cItem.id && cItem.id !== 'local' && (
                <Tooltip title={t('打开web终端')}>
                  <CodeOutlined className={styles.icon} onClick={openTerminal}/>
                </Tooltip>
              )}
            </div>
            <div className={styles.termContainer}>
              <div ref={el} className={styles.term}/>
            </div>
          </div>
        </div>
      </Modal>
    </React.Fragment>
  );
}

export default observer(BatchConsole)

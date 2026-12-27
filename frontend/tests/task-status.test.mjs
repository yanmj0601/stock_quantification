import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

const server = await createServer({ server: { middlewareMode: true, hmr: false }, optimizeDeps: { noDiscovery: true }, appType: 'custom' });
after(() => server.close());
const { TaskStatus, taskActive } = await server.ssrLoadModule('/src/components/TaskCenter.tsx');
const render = task => renderToStaticMarkup(React.createElement(TaskStatus, { task: { kind: 'bar_sync', ...task }, onCancel() {}, onRetry() {} }));

test('未知分母只显示阶段，运行任务提供取消入口', () => {
  const html = render({ id: 'task_1', status: 'running', phase: 'loading', progress: null, progress_completed: 0, progress_total: null });
  assert.match(html, /正在运行/);
  assert.match(html, /读取行情/);
  assert.match(html, /取消任务/);
  assert.doesNotMatch(html, /0%/);
  assert.doesNotMatch(html, /重试任务/);
});

test('取消中继续轮询，确认终止后才可重试', () => {
  assert.equal(taskActive('cancelling'), true);
  assert.equal(taskActive('cancelled'), false);
  assert.match(render({ id: 'task_1', status: 'cancelling' }), /正在取消/);
  const html = render({ id: 'task_1', status: 'cancelled' });
  assert.match(html, /已取消/);
  assert.match(html, /重试任务/);
  assert.doesNotMatch(html, /取消任务/);
});

test('可计量进度和失败原因可读，重试说明当前缓存语义', () => {
  assert.match(render({ id: 'task_1', status: 'running', progress: .5, progress_completed: 5, progress_total: 10, progress_unit: 'symbols' }), /50%/);
  const html = render({ id: 'task_1', status: 'failed', error_message: '固定数据失败' });
  assert.match(html, /固定数据失败/);
  assert.match(html, /当前缓存/);
});

test('仅保留当前可重试的行情任务，已重试的旧记录不再提供重复入口', async () => {
  const { visibleTasks } = await server.ssrLoadModule('/src/components/TaskCenter.tsx');
  const tasks = [
    { id: 'new', kind: 'bar_sync', status: 'running', retry_of: 'old' },
    { id: 'old', kind: 'bar_sync', status: 'failed' },
    { id: 'some', kind: 'bar_sync', status: 'partial' },
    { id: 'timeout', kind: 'bar_sync', status: 'interrupted' },
    { id: 'ok', kind: 'bar_sync', status: 'succeeded' },
    { id: 'legacy', kind: 'backtest', status: 'failed' },
    { id: 'scan', kind: 'signal_scan', status: 'running', retry_of: 'some' },
  ];
  assert.deepEqual(visibleTasks(tasks).map(task => task.id), ['new', 'some', 'timeout']);
  assert.doesNotMatch(render(tasks[4]), /重试任务/);
  assert.doesNotMatch(render(tasks[5]), /重试任务/);
  assert.doesNotMatch(render(tasks[6]), /取消任务|重试任务/);
});

import type { Exploration, GroupSummary } from './Exploration';
import { useEffect, useState } from 'react';
import { apiGet } from '../api';

export type Track = 'timing' | 'portfolio';
export type Role = { id: string; name: string; duty: string };
export type Study = {
  id: string; track: Track; title: string; objective: string; used: number; budget: number;
  status: 'active' | 'paused' | 'cancelled' | 'no_candidate' | 'locked';
  updated_at: string; selected: string | null;
};
export type Catalog = { campaigns?: import('./Campaigns').Campaign[]; studies: Study[]; roles: Role[]; explorations?: GroupSummary[] };
export type Metrics = Record<string, number | null>;
export type EvaluationV2 = {
  total: number | null; dimensions: Metrics; metrics: Metrics; trend_sales: Metrics; margins: Metrics;
};
export type PortfolioStyle = 'growth' | 'balanced' | 'defensive';
export type PortfolioStudy = {
  group: 'A' | 'B' | 'C'; champions: Record<PortfolioStyle, number | null>;
};
type RebalanceSummary = {
  mean_annual: number; worst_annual: number; worst_drawdown: number;
  within_limit: number; double_wins: number;
};
export type Round = {
  v2?: EvaluationV2;
  node?: {
    n: number; style: PortfolioStyle; mode: string; unique: boolean; metrics: Metrics;
    evaluation: {
      scores: Record<PortfolioStyle, number>; passed: boolean; reasons: string[];
      annual_double?: number; selection_edge?: number; dimensions?: Metrics;
      improved?: boolean; challenge?: boolean; summary?: RebalanceSummary;
    };
  };
  version: string; hypothesis: string; changes: string; qualified: boolean;
  reasons: string[]; baseline: Metrics; metrics: Metrics;
  strategy?: {
    formula?: string; rebalance: number; max_positions: number; overlay?: boolean;
    allocation?: 'equal' | 'inverse_vol' | 'rank'; retain?: number;
    market?: 'standard' | 'off' | 'gradual'; defense?: 'standard' | 'off' | 'staged' | 'blended';
    exit_formula?: string | null;
    mode?: 'periodic' | 'staggered' | 'event' | 'hybrid';
    batches?: number; review?: number; trend_days?: number;
  };
};
export type StudyRecord = Study & {
  campaign?: string;
  evaluation?: 'v2';
  exploration?: Exploration;
  portfolio_study?: PortfolioStudy;
  portfolio_rebalance?: Pick<PortfolioStudy, 'champions'> & {
    controls?: Partial<Record<'A5' | 'A6', { evaluation: { summary: RebalanceSummary } }>>;
  };
  slot?: 'exit' | 'rank' | 'model'; attempts?: string[]; patience?: number; stale?: number;
  max_drawdown?: number; min_improvement?: number; hard_stop?: number;
  context: string; snapshot: string; rounds: Round[]; memory: string[];
  events: { at: string; role: string; kind: string; summary: string; version?: string }[];
};
export function roundStatus(study: StudyRecord, round: Round) {
  if ((study.portfolio_study || study.portfolio_rebalance) && round.node) {
    return round.node.evaluation.passed ? '数值通过' : '数值未通过';
  }
  return round.version === study.selected ? '已锁定' : round.qualified ? '达标' : '未达标';
}

export function roundNumber(study: StudyRecord, version: string, index: number) {
  const attempt = study.attempts?.indexOf(version) ?? -1;
  return 1 + (attempt >= 0 ? attempt : index);
}

export type Sample = {
  session: string; equity: number; drawdown: number; exposure: number;
  spy?: number; qqq?: number | null; cash?: number; close?: number | null;
};
export type Fold = { start: string; end: string; net_return: number; excess: number; hold?: number; benchmark?: number };
export const trackName = { timing: '单股择时', portfolio: '组合持仓' };
export const statusName = {
  active: '研究中', paused: '已暂停', cancelled: '已终止', no_candidate: '无合格候选', locked: '已锁定',
};
export const basePath = (id: string) => `/api/studies/${encodeURIComponent(id)}`;
export const researchLink = (id: string) => `#/research/${encodeURIComponent(id)}`;
export const roundLink = (study: Pick<Study, 'track' | 'id'>, version?: string) =>
  `#/${study.track}/${encodeURIComponent(study.id)}` + (version ? '/' + encodeURIComponent(version) : '');

const formats = new Map<number, Intl.NumberFormat>();
export function number(value?: number | null, digits = 2) {
  if (value == null || !Number.isFinite(value)) return '—';
  if (!formats.has(digits)) {
    formats.set(digits, new Intl.NumberFormat('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits }));
  }
  return formats.get(digits)!.format(value);
}
export const percent = (value?: number | null) => value != null && Number.isFinite(value) ? number(value * 100) + '%' : '—';
export const stamp = (value?: string) => value && Number.isFinite(Date.parse(value))
  ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '—';
export const shortId = (value: string) => value.length > 18 ? value.slice(0, 12) + '…' : value;

/** 只轮询课题摘要。切换课题时不复用上一课题的结果，不让迟到响应覆盖当前详情。 */
export function useResult<T>(path?: string, poll = false) {
  const [result, setResult] = useState<{ path: string; data?: T; error?: string }>();
  const [revision, setRevision] = useState(0);
  const [busy, setBusy] = useState(false);
  const refresh = () => setRevision(value => value + 1);

  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function read(url: string) {
      if (!document.hidden || !poll) {
        setBusy(true);
        try {
          const data = await apiGet<T>(url, controller.signal);
          if (!controller.signal.aborted) setResult({ path: url, data });
        } catch (e) {
          if (!controller.signal.aborted) setResult(previous => ({
            path: url, error: (e as Error).message, data: previous?.path === url ? previous.data : undefined,
          }));
        } finally {
          if (!controller.signal.aborted) setBusy(false);
        }
      }
      if (poll && !controller.signal.aborted) timer = setTimeout(() => void read(url), 15000);
    }
    void read(path);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [path, revision, poll]);
  const current = result?.path === path ? result : undefined;
  const replace = (data: T) => {
    if (path) setResult({ path, data });
    refresh();
  };
  return { replace, data: current?.data, error: current?.error, busy: !!path && (busy || !current), refresh };
}

export type DataQuality = {
  version: number; start_date: string | null; end_date: string | null; bar_count: number;
  input_symbols: number; actual_input_symbols?: number; observed_symbols: number; missing_symbols: number;
  excluded_symbols: number | null;
  latest_sessions?: Record<string, {
    expected_session: string | null; target_symbols: number; fresh_symbols: number; missing_symbols: number;
    benchmark?: string; benchmark_fresh?: boolean;
  }>;
  data_eligible_symbols?: number; data_excluded_symbols?: number;
  data_exclusion_summary?: {code: string; label: string; count: number}[];
  source_adjustment_distribution: {source: string; adjusted: boolean; bars: number}[];
  warnings: string[];
};

/** 输入观测统计不能解释为策略合格率。 */
export default function DataQualitySummary({ quality, coverage }: { quality?: DataQuality; coverage?: Record<string, number> }) {
  return <section className="data-detail" aria-label="数据质量摘要"><h3>数据质量摘要</h3>
    {quality?.latest_sessions ? Object.entries(quality.latest_sessions).map(([market, info]) =>
      <p className="inline-message" key={market}>{market} 目标交易日 {info.expected_session ?? '无法确定'}：
        {info.fresh_symbols}/{info.target_symbols} 只有当日日线，缺 {info.missing_symbols} 只
        {coverage?.[market] !== undefined ? `（${(coverage[market] * 100).toFixed(1)}%）` : ''}
        {info.benchmark ? ` · ${info.benchmark} ${info.benchmark_fresh ? '已更新' : '缺当日日线'}` : ''}。
      </p>) : coverage && <p className="inline-message">历史口径：{Object.entries(coverage).map(([market, value]) => `${market} ${(value * 100).toFixed(1)}%`).join(' · ')}。仅表示曾有缓存日线的比例，不代表策略合格率。</p>}
    {!quality ? <p className="inline-message">此历史记录未记录输入质量快照；重新运行后可查看。</p> : <>
      <p>原始范围 {quality.input_symbols} 只{quality.actual_input_symbols !== undefined ? ` · 实际策略输入 ${quality.actual_input_symbols} 只` : ''} · 有输入日K {quality.observed_symbols} 只 · 无输入日K {quality.missing_symbols} 只{quality.excluded_symbols != null ? ` · 明确排除 ${quality.excluded_symbols} 只` : ''}</p>
      {quality.data_eligible_symbols !== undefined && <><p>数据检查达标 {quality.data_eligible_symbols} 只 · 数据检查排除 {quality.data_excluded_symbols} 只（仅表示策略数据检查达标，不代表入选）。</p>
        {quality.data_exclusion_summary?.map(row => <p className="inline-message" key={row.code}>{row.label}：{row.count} 只</p>)}</>}
      <p className="inline-message">输入日期：{quality.start_date ?? '无'} 至 {quality.end_date ?? '无'} · {quality.bar_count.toLocaleString('zh-CN')} 根日K（含策略预热历史，不含基准）。</p>
      {!!quality.source_adjustment_distribution.length && <div className="table-wrap"><table className="data-table"><thead><tr><th>数据来源</th><th>复权状态</th><th>日K数量</th></tr></thead><tbody>{quality.source_adjustment_distribution.map(row => <tr key={`${row.source}-${row.adjusted}`}><td>{row.source || '未标记'}</td><td>{row.adjusted ? '已复权' : '未复权'}</td><td>{row.bars.toLocaleString('zh-CN')}</td></tr>)}</tbody></table></div>}
      {quality.warnings.map((warning, index) => <p className="inline-message" key={index}>提示：{warning}</p>)}
      <p className="inline-message">异常分类可能重叠。无输入可能包括已排除股票，不表示全库无行情；历史长度达标不代表策略入选，未记录排除原因时不推算合格率。</p>
    </>}
  </section>;
}

/**
 * AiPanel.tsx — AI 分析面板（包 #56，配合 services/ai.ts 与后端包 #53-55）。
 *
 * 功能：
 * - 供应商状态卡：Codex / Grok / Muse·兼容端点，绿灯=可用、灰灯=不可用
 *   （附模型名与不可用原因）。每张卡有「测试连接」按钮：点击才向后端
 *   POST /ai/test 发起一次真实的最小自检调用（绝不自动调用），结果
 *   （耗时 / 成功 / 失败原因）就地显示；MOCK 演示模式下按钮明示
 *   「演示模式未真连」，不会假装测过。
 * - 最新分析并排：按品种查看各家 AI 的结构化判断——趋势、表态、
 *   置信度条、风险点、建议、理由、耗时、时间。
 * - 立即分析：每个品种（XAUUSD + 主要外汇对）一个按钮，点一次让后端
 *   实时组装行情+指标+持仓上下文给 AI 判断（真实 Codex 一次可达几十秒，
 *   按钮在请求期间禁用并显示「分析中…」）。
 * - AI 门开关：关闭 / 仅建议 / 确认门。确认门模式下，策略信号与 AI
 *   判断明显矛盾时这一单会被拦下；但 AI 永远不能自己下单，下单只
 *   来自策略信号且必须过风控。本页只改门模式，不产生任何订单。
 *
 * 数据只经 src/services/ai.ts 获取。后端不可达时 services 层返回带
 * MOCK 标记的演示数据，本页顶部显示醒目 MOCK 徽章，绝不冒充真实判断。
 */

import { useCallback, useEffect, useMemo, useState } from 'react';
import { API_BASE } from '../services/api';
import {
  AI_GATE_LABELS,
  AI_PROVIDER_LABELS,
  TREND_LABELS,
  VERDICT_LABELS,
  fetchAiProviders,
  fetchLatestAnalyses,
  getAiGate,
  requestAnalysis,
  setAiGate,
  type AiAnalysis,
  type AiGateMode,
  type AiProviderStatus,
} from '../services/ai';

// ---------------------------------------------------------------------------
// 常量与小工具
// ---------------------------------------------------------------------------

/** 本页覆盖的品种：黄金 + 主要外汇对（与后端 symbols 包 #51 对齐）。 */
const SYMBOLS = ['XAUUSD', 'EURUSD', 'GBPUSD', 'USDJPY', 'AUDUSD', 'USDCAD'];

const TIMEFRAMES = ['M5', 'M15', 'H1', 'H4'];

const GATE_MODES: AiGateMode[] = ['off', 'advisory', 'confirm_gate'];

function trendKind(trend: string): 'long' | 'short' | 'flat' {
  const t = trend.toLowerCase();
  if (['long', 'bullish', 'up', 'buy'].includes(t)) return 'long';
  if (['short', 'bearish', 'down', 'sell'].includes(t)) return 'short';
  return 'flat';
}

function trendLabel(trend: string): string {
  return TREND_LABELS[trend.toLowerCase()] ?? trend;
}

function verdictLabel(verdict: string): string {
  return VERDICT_LABELS[verdict.toLowerCase()] ?? verdict;
}

function verdictKind(verdict: string): 'support' | 'oppose' | 'flat' {
  const v = verdict.toLowerCase();
  if (['support', 'agree'].includes(v)) return 'support';
  if (['oppose', 'veto', 'against'].includes(v)) return 'oppose';
  return 'flat';
}

function formatLatency(ms: number): string {
  if (!ms || ms <= 0) return '—';
  if (ms < 1000) return `${Math.round(ms)} ms`;
  return `${(ms / 1000).toFixed(1)} s`;
}

function formatTime(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleTimeString();
}

// ---------------------------------------------------------------------------
// 连接自检（POST /ai/test，后端包 #66）
// 只由用户点「测试连接」按钮触发，绝不自动调用。后端对指定供应商发
// 起一次真实的最小分析调用；未配置的供应商会如实返回失败原因。
// services/ai.ts 未提供此函数，故在本页内直调（仍只经自家后端，
// 前端不持有任何 AI 凭证）。
// ---------------------------------------------------------------------------

/** 卡片上的供应商名 → 后端 /ai/test 接受的键。兼容端点统一走 generic。 */
function providerTestKey(name: string): 'codex' | 'grok' | 'generic' {
  const n = name.toLowerCase();
  if (n === 'codex') return 'codex';
  if (n === 'grok') return 'grok';
  return 'generic';
}

interface ProviderTestResult {
  ok: boolean;
  latency_ms: number;
  /** 自检样本的表态（后端 sample_verdict，如 wait/long/short）。 */
  verdict?: string;
  /** 失败原因（后端原文）或补充说明。 */
  message: string;
}

function testVerdictLabel(verdict: string): string {
  const v = verdict.toLowerCase();
  if (v === 'wait') return '观望';
  if (v === 'long') return '偏多';
  if (v === 'short') return '偏空';
  return verdict;
}

/** 真实 Codex 自检一次可达几十秒，超时给足。 */
const AI_TEST_TIMEOUT_MS = 180000;

async function callAiTest(providerKey: string): Promise<ProviderTestResult> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), AI_TEST_TIMEOUT_MS);
  try {
    const res = await fetch(`${API_BASE}/ai/test`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ provider: providerKey }),
      signal: controller.signal,
    });
    const data = (await res.json().catch(() => null)) as {
      ok?: boolean;
      latency_ms?: number;
      sample_verdict?: string;
      reason?: string;
      error?: string;
    } | null;
    if (!data) {
      return { ok: false, latency_ms: 0, message: `后端返回异常（HTTP ${res.status}）` };
    }
    if (data.ok) {
      return {
        ok: true,
        latency_ms: typeof data.latency_ms === 'number' ? data.latency_ms : 0,
        verdict: typeof data.sample_verdict === 'string' ? data.sample_verdict : undefined,
        message: '连接成功',
      };
    }
    return {
      ok: false,
      latency_ms: typeof data.latency_ms === 'number' ? data.latency_ms : 0,
      message: data.reason || data.error || '测试失败（后端未给出原因）',
    };
  } catch (err) {
    return {
      ok: false,
      latency_ms: 0,
      message: `后端不可达：${err instanceof Error ? err.message : String(err)}`,
    };
  } finally {
    clearTimeout(timer);
  }
}

const dotStyle = (on: boolean): React.CSSProperties => ({
  display: 'inline-block',
  width: 10,
  height: 10,
  borderRadius: '50%',
  background: on ? '#2fbf71' : '#9a9a9a',
  boxShadow: on ? '0 0 6px rgba(47,191,113,0.8)' : 'none',
  flexShrink: 0,
});

const chipStyle = (bg: string): React.CSSProperties => ({
  display: 'inline-block',
  padding: '2px 8px',
  borderRadius: 999,
  fontSize: 12,
  lineHeight: 1.6,
  background: bg,
  color: '#fff',
  whiteSpace: 'nowrap',
});

// ---------------------------------------------------------------------------
// 子组件
// ---------------------------------------------------------------------------

function ProviderCard({
  provider,
  mockMode,
  testBusy,
  testResult,
  onTest,
}: {
  provider: AiProviderStatus;
  /** 当前供应商状态来自 MOCK 兜底：按钮明示未真连，绝不假装测试。 */
  mockMode: boolean;
  testBusy: boolean;
  testResult: ProviderTestResult | null;
  onTest: () => void;
}) {
  const label = AI_PROVIDER_LABELS[provider.name] ?? provider.name;
  return (
    <div className="card">
      <div className="row" style={{ alignItems: 'center', gap: 8 }}>
        <span style={dotStyle(provider.available)} aria-hidden="true" />
        <span className="card-title" style={{ margin: 0 }}>
          {label}
        </span>
        <span className={provider.available ? 'badge badge-green' : 'badge'}>
          {provider.available ? '可用' : '不可用'}
        </span>
      </div>
      <div className="muted" style={{ marginTop: 6, fontSize: 13 }}>
        模型：{provider.model || '—'}
      </div>
      {!provider.available && provider.reason && (
        <div className="muted" style={{ marginTop: 4, fontSize: 13 }}>
          {provider.reason}
        </div>
      )}
      <div style={{ marginTop: 10 }}>
        <button type="button" className="btn" disabled={testBusy} onClick={onTest}>
          {testBusy ? '测试中…' : mockMode ? '演示模式未真连' : '测试连接'}
        </button>
        {testResult && (
          <div
            style={{
              marginTop: 6,
              fontSize: 13,
              color: testResult.ok ? '#2fbf71' : '#d64545',
            }}
            role="status"
          >
            {testResult.ok
              ? `✓ 连接成功 · 耗时 ${formatLatency(testResult.latency_ms)}${
                  testResult.verdict ? ` · 自检判断：${testVerdictLabel(testResult.verdict)}` : ''
                }`
              : `✗ ${testResult.message}`}
          </div>
        )}
      </div>
    </div>
  );
}

function AnalysisCard({ analysis }: { analysis: AiAnalysis }) {
  const tKind = trendKind(analysis.trend);
  const vKind = verdictKind(analysis.verdict);
  const trendBg = tKind === 'long' ? '#2fbf71' : tKind === 'short' ? '#d64545' : '#8a8a8a';
  const verdictBg =
    vKind === 'support' ? '#2fbf71' : vKind === 'oppose' ? '#d64545' : '#8a8a8a';
  const pct = Math.round(Math.min(1, Math.max(0, analysis.confidence)) * 100);
  const providerLabel = AI_PROVIDER_LABELS[analysis.provider] ?? analysis.provider;
  return (
    <div className="card">
      <div className="row row-between" style={{ alignItems: 'center', gap: 8 }}>
        <span className="card-title" style={{ margin: 0 }}>
          {providerLabel}
          <span className="muted" style={{ fontSize: 12, marginLeft: 6 }}>
            {analysis.model}
          </span>
        </span>
        <span className="muted" style={{ fontSize: 12 }}>
          {analysis.symbol} · {analysis.timeframe}
        </span>
      </div>

      <div className="row" style={{ gap: 8, marginTop: 10, flexWrap: 'wrap' }}>
        <span style={chipStyle(trendBg)}>趋势：{trendLabel(analysis.trend)}</span>
        <span style={chipStyle(verdictBg)}>{verdictLabel(analysis.verdict)}</span>
        {analysis.mock && <span className="mock-badge">MOCK</span>}
      </div>

      <div style={{ marginTop: 12 }}>
        <div className="row row-between" style={{ fontSize: 12 }}>
          <span className="muted">置信度</span>
          <span>{pct}%</span>
        </div>
        <div
          style={{
            height: 8,
            borderRadius: 999,
            background: 'rgba(127,127,127,0.25)',
            marginTop: 4,
            overflow: 'hidden',
          }}
          role="progressbar"
          aria-valuenow={pct}
          aria-valuemin={0}
          aria-valuemax={100}
        >
          <div
            style={{
              width: `${pct}%`,
              height: '100%',
              background: trendBg,
              borderRadius: 999,
            }}
          />
        </div>
      </div>

      {analysis.risks.length > 0 && (
        <div style={{ marginTop: 10 }}>
          <div className="stat-label">风险点</div>
          <ul style={{ margin: '4px 0 0', paddingLeft: 18, fontSize: 13 }}>
            {analysis.risks.map((r, i) => (
              <li key={i}>{r}</li>
            ))}
          </ul>
        </div>
      )}

      {analysis.suggestion && (
        <div style={{ marginTop: 10 }}>
          <div className="stat-label">建议</div>
          <div style={{ marginTop: 4 }}>
            <span
              style={{
                ...chipStyle('rgba(184,134,11,0.9)'),
                whiteSpace: 'normal',
                display: 'inline-block',
              }}
            >
              {analysis.suggestion}
            </span>
          </div>
        </div>
      )}

      {analysis.reason && (
        <p className="muted" style={{ marginTop: 10, fontSize: 13 }}>
          {analysis.reason}
        </p>
      )}

      <div
        className="muted"
        style={{ marginTop: 8, fontSize: 12, display: 'flex', gap: 12, flexWrap: 'wrap' }}
      >
        <span>耗时 {formatLatency(analysis.latency_ms)}</span>
        <span>{formatTime(analysis.created_at)}</span>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// 主页面
// ---------------------------------------------------------------------------

export default function AiPanel() {
  const [providers, setProviders] = useState<AiProviderStatus[]>([]);
  const [providersMock, setProvidersMock] = useState(false);
  const [symbol, setSymbol] = useState<string>('XAUUSD');
  const [timeframe, setTimeframe] = useState<string>('M5');
  const [analyses, setAnalyses] = useState<AiAnalysis[]>([]);
  const [analysesMock, setAnalysesMock] = useState(false);
  const [gateMode, setGateModeState] = useState<AiGateMode>('off');
  const [gateMock, setGateMock] = useState(false);
  const [gateNote, setGateNote] = useState<string | null>(null);
  const [busySymbol, setBusySymbol] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [errorText, setErrorText] = useState<string | null>(null);
  const [testBusyName, setTestBusyName] = useState<string | null>(null);
  const [testResults, setTestResults] = useState<Record<string, ProviderTestResult>>({});

  const anyMock = providersMock || analysesMock || gateMock;

  const loadAnalyses = useCallback(async (sym: string) => {
    const res = await fetchLatestAnalyses(sym);
    setAnalyses(res.analyses);
    setAnalysesMock(res.source === 'MOCK');
  }, []);

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [p, g] = await Promise.all([fetchAiProviders(), getAiGate()]);
      setProviders(p.providers);
      setProvidersMock(p.source === 'MOCK');
      setGateModeState(g.mode);
      setGateMock(g.source === 'MOCK');
      setGateNote(g.note ?? null);
      await loadAnalyses(symbol);
    } finally {
      setLoading(false);
    }
    // symbol 故意不进依赖：切换品种走 onSelectSymbol 单独刷新分析列表
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loadAnalyses]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const onSelectSymbol = (sym: string) => {
    setSymbol(sym);
    void loadAnalyses(sym);
  };

  const onAnalyze = async (sym: string) => {
    setBusySymbol(sym);
    setErrorText(null);
    try {
      const res = await requestAnalysis(sym, timeframe);
      if (res.analysis) {
        setSymbol(sym);
        setAnalyses((prev) => {
          const rest = prev.filter(
            (a) => !(a.symbol === sym && a.provider === res.analysis!.provider),
          );
          return [res.analysis!, ...rest];
        });
        setAnalysesMock(res.source === 'MOCK');
      }
      if (res.error) setErrorText(res.error);
    } finally {
      setBusySymbol(null);
    }
  };

  const onTestProvider = async (p: AiProviderStatus) => {
    if (providersMock) {
      // 演示模式：明说未真连，绝不发假测试、也不假装成功
      setTestResults((prev) => ({
        ...prev,
        [p.name]: {
          ok: false,
          latency_ms: 0,
          message: '演示模式未真连：当前是 MOCK 演示状态，后端未连接，未真正发起测试。',
        },
      }));
      return;
    }
    setTestBusyName(p.name);
    try {
      const result = await callAiTest(providerTestKey(p.name));
      setTestResults((prev) => ({ ...prev, [p.name]: result }));
    } finally {
      setTestBusyName(null);
    }
  };

  const onSetGate = async (mode: AiGateMode) => {
    setGateModeState(mode);
    const state = await setAiGate(mode);
    setGateMock(state.source === 'MOCK');
    setGateNote(state.note ?? null);
    if (state.source === 'MOCK') {
      // 离线未确认：保留用户选择做预览，但明确提示未生效
      setErrorText(state.note ?? '门模式设置未得到后端确认');
    } else {
      // 以后端回执为准
      setGateModeState(state.mode);
    }
  };

  const groupedTitle = useMemo(
    () => `${symbol} · ${timeframe} 最新分析（各家并排）`,
    [symbol, timeframe],
  );

  return (
    <div className="page">
      <div className="row row-between" style={{ alignItems: 'center' }}>
        <h2 style={{ margin: 0 }}>AI 分析</h2>
        <div className="row" style={{ gap: 8, alignItems: 'center' }}>
          {anyMock && <span className="mock-badge">MOCK 演示数据</span>}
          <button type="button" className="btn" onClick={() => void loadAll()}>
            刷新
          </button>
        </div>
      </div>
      <p className="muted" style={{ fontSize: 13 }}>
        AI 只负责分析与建议：结合实时行情、指标与持仓给判断。AI 永远不能自己下单，
        订单只来自策略信号，并且必须先过风控。
      </p>

      {errorText && (
        <p className="error-text" style={{ fontSize: 13 }}>
          {errorText}
        </p>
      )}

      {/* 供应商状态 */}
      <h3>供应商状态</h3>
      {loading && providers.length === 0 ? (
        <div className="loading">加载中…</div>
      ) : (
        <div className="grid grid-3">
          {providers.map((p) => (
            <ProviderCard
              key={p.name}
              provider={p}
              mockMode={providersMock}
              testBusy={testBusyName === p.name}
              testResult={testResults[p.name] ?? null}
              onTest={() => void onTestProvider(p)}
            />
          ))}
        </div>
      )}

      {/* AI 门 */}
      <div className="card" style={{ marginTop: 16 }}>
        <div className="card-title">AI 门模式</div>
        <div className="row" style={{ gap: 8, marginTop: 8, flexWrap: 'wrap' }}>
          {GATE_MODES.map((m) => (
            <button
              key={m}
              type="button"
              className={`btn${gateMode === m ? ' btn-primary' : ''}`}
              aria-pressed={gateMode === m}
              onClick={() => void onSetGate(m)}
            >
              {AI_GATE_LABELS[m]}
            </button>
          ))}
        </div>
        <p className="muted" style={{ fontSize: 13, marginTop: 10 }}>
          关闭：AI 只在面板里展示，不参与交易。仅建议：AI 判断给你看，不拦单。
          确认门：策略想开单时先看 AI 表态——AI 明确反对且理由成立，这一单会被拦下；
          但 AI 只能拦，不能下，它永远不能自己开单，真正下单的始终是策略信号，
          而且照样要过风控（硬止损、手数上限、当日亏损熔断）。
        </p>
        {gateMock && (
          <p className="error-text" style={{ fontSize: 13 }}>
            当前门状态来自离线兜底{gateNote ? `：${gateNote}` : '，未得到后端确认。'}
          </p>
        )}
      </div>

      {/* 品种与立即分析 */}
      <div className="card" style={{ marginTop: 16 }}>
        <div className="card-title">立即分析</div>
        <div className="row" style={{ gap: 8, marginTop: 8, flexWrap: 'wrap', alignItems: 'center' }}>
          <span className="muted" style={{ fontSize: 13 }}>
            周期
          </span>
          {TIMEFRAMES.map((tf) => (
            <button
              key={tf}
              type="button"
              className={`btn${timeframe === tf ? ' btn-primary' : ''}`}
              aria-pressed={timeframe === tf}
              onClick={() => setTimeframe(tf)}
            >
              {tf}
            </button>
          ))}
        </div>
        <div className="grid grid-3" style={{ marginTop: 12 }}>
          {SYMBOLS.map((sym) => (
            <div key={sym} className="row row-between" style={{ alignItems: 'center', gap: 8 }}>
              <button
                type="button"
                className={`btn${symbol === sym ? ' btn-primary' : ''}`}
                aria-pressed={symbol === sym}
                onClick={() => onSelectSymbol(sym)}
              >
                {sym}
              </button>
              <button
                type="button"
                className="btn"
                disabled={busySymbol !== null}
                onClick={() => void onAnalyze(sym)}
              >
                {busySymbol === sym ? '分析中…' : '立即分析'}
              </button>
            </div>
          ))}
        </div>
        <p className="muted" style={{ fontSize: 12, marginTop: 8 }}>
          提示：真实 Codex 分析一次可能要几十秒，分析中请勿重复点。
        </p>
      </div>

      {/* 最新分析并排 */}
      <h3>{groupedTitle}</h3>
      {loading && analyses.length === 0 ? (
        <div className="loading">加载中…</div>
      ) : analyses.length === 0 ? (
        <div className="empty">暂无分析，点上方「立即分析」让 AI 看一次。</div>
      ) : (
        <div className="grid grid-3">
          {analyses.map((a, i) => (
            <AnalysisCard key={`${a.provider}-${a.symbol}-${a.created_at}-${i}`} analysis={a} />
          ))}
        </div>
      )}
    </div>
  );
}

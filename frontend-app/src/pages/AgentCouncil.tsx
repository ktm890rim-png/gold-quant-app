/**
 * AgentCouncil.tsx — 多智能体议会控制台（包 #71，配合 services/agents.ts
 * 与后端包 #70 的 ai/agents.py + api/agent_routes.py）。
 *
 * 功能：
 * - 智能体卡片（全 16 席，分两组）：决策议会 11 席（投票裁决）与
 *   支持组 5 席（只顾问不投票）分段展示——角色头像、职责一句话、
 *   绑定的 AI 供应商与模型、可用状态灯（绿=可用、灰=未配置/不可用，
 *   附原因）；风控官卡片另有一票否决徽章。
 * - 召开议会：选品种 + 周期后点「召开议会」，决策议会各席依次发言
 *   （真实调用多个 AI，一场可能持续数分钟），期间按钮禁用并提示讨论中。
 * - 共识度仪表：做多 / 做空 / 观望三方加权得分条；裁决大横幅
 *   （执行做多 / 执行做空 / 跳过 + 理由）；风控官一票否决时红色
 *   VETO 横幅高亮，本轮不执行。
 * - 讨论实录：每席发言一条聊天气泡——立场徽章、置信度条、发言正文、
 *   要点列表、本次耗时。页面打开时先拉最近一次议会实录展示。
 * - 支持组简报：实录下方展示支持组五席的顾问简报（结论徽章 + 正文 +
 *   标签）。支持组接口（/agents/support）未上线时：整页已是 MOCK
 *   演示模式才用演示简报并标注 MOCK；名单是真实数据时如实标注
 *   「支持组接口未接入」，绝不拿演示简报冒充真实简报。
 *
 * 铁律：议会只出裁决意见，裁决通过后执行仍须过硬风控（硬止损、
 * 手数上限、当日亏损熔断），议会绕不过风控；AI 全部不可用时议会
 * 弃权，规则策略照常运行。本页不产生任何订单。
 *
 * 数据只经 src/services/agents.ts 获取。后端不可达时 services 层
 * 返回带 MOCK 标记的演示名单与演示实录，本页顶部亮 MOCK 徽章，
 * 绝不冒充真实议会结论。
 */

import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ACTION_LABELS,
  AGENT_PROVIDER_LABELS,
  STANCE_LABELS,
  discuss,
  fetchAgents,
  fetchLastCouncil,
  fetchSupportNotes,
  mockSupportNotes,
  type AgentInfo,
  type AgentOpinion,
  type CouncilResult,
  type SupportNote,
} from '../services/agents';

// ---------------------------------------------------------------------------
// 常量与小工具
// ---------------------------------------------------------------------------

/** 本页覆盖的品种：黄金 + 主要外汇对（与 AiPanel / 后端 symbols 对齐）。 */
const SYMBOLS = ['XAUUSD', 'EURUSD', 'GBPUSD', 'USDJPY', 'AUDUSD', 'USDCAD'];

const TIMEFRAMES = ['M5', 'M15', 'H1', 'H4'];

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

const avatarStyle = (bg: string): React.CSSProperties => ({
  width: 40,
  height: 40,
  borderRadius: '50%',
  background: bg,
  color: '#fff',
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'center',
  fontSize: 18,
  fontWeight: 600,
  flexShrink: 0,
});

function stanceKind(stance: string): 'long' | 'short' | 'veto' | 'flat' {
  const s = stance.toLowerCase();
  if (s === 'long') return 'long';
  if (s === 'short') return 'short';
  if (s === 'veto') return 'veto';
  return 'flat';
}

function stanceBg(stance: string): string {
  const k = stanceKind(stance);
  if (k === 'long') return '#2fbf71';
  if (k === 'short') return '#d64545';
  if (k === 'veto') return '#a11212';
  return '#8a8a8a';
}

function stanceLabel(stance: string): string {
  return STANCE_LABELS[stance.toLowerCase()] ?? stance;
}

function providerLabel(provider: string): string {
  return AGENT_PROVIDER_LABELS[provider.toLowerCase()] ?? provider;
}

function formatLatency(ms: number): string {
  if (!ms || ms <= 0) return '—';
  if (ms < 1000) return `${Math.round(ms)} ms`;
  return `${(ms / 1000).toFixed(1)} s`;
}

function formatTime(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

function pct(score: number): number {
  return Math.round(Math.min(1, Math.max(0, score)) * 100);
}

// ---------------------------------------------------------------------------
// 子组件
// ---------------------------------------------------------------------------

function AgentCard({ agent }: { agent: AgentInfo }) {
  const initial = agent.name_cn ? agent.name_cn.charAt(0) : '?';
  return (
    <div className="card">
      <div className="row" style={{ alignItems: 'center', gap: 10 }}>
        <span style={avatarStyle(agent.available ? '#8a6d1d' : '#6f6f6f')} aria-hidden="true">
          {initial}
        </span>
        <div style={{ minWidth: 0 }}>
          <div className="row" style={{ alignItems: 'center', gap: 8 }}>
            <span className="card-title" style={{ margin: 0 }}>
              {agent.name_cn}
            </span>
            <span style={dotStyle(agent.available)} aria-hidden="true" />
            <span className={agent.available ? 'badge badge-green' : 'badge'}>
              {agent.available ? '可用' : '不可用'}
            </span>
            {agent.veto && <span style={chipStyle('#a11212')}>一票否决</span>}
          </div>
          <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
            {agent.role}
          </div>
        </div>
      </div>
      {agent.duty && (
        <p style={{ marginTop: 10, marginBottom: 0, fontSize: 13 }}>{agent.duty}</p>
      )}
      <div className="muted" style={{ marginTop: 8, fontSize: 13 }}>
        {providerLabel(agent.provider)}
        {agent.model ? ` · ${agent.model}` : ''}
      </div>
      {!agent.available && agent.reason && (
        <div className="muted" style={{ marginTop: 4, fontSize: 13 }}>
          {agent.reason}
        </div>
      )}
    </div>
  );
}

function ConsensusBar({
  label,
  score,
  color,
}: {
  label: string;
  score: number;
  color: string;
}) {
  const p = pct(score);
  return (
    <div>
      <div className="row row-between" style={{ fontSize: 12 }}>
        <span className="muted">{label}</span>
        <span>{p}%</span>
      </div>
      <div
        style={{
          height: 10,
          borderRadius: 999,
          background: 'rgba(127,127,127,0.25)',
          marginTop: 4,
          overflow: 'hidden',
        }}
        role="progressbar"
        aria-valuenow={p}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-label={label}
      >
        <div
          style={{ width: `${p}%`, height: '100%', background: color, borderRadius: 999 }}
        />
      </div>
    </div>
  );
}

function OpinionBubble({
  opinion,
  nameByRole,
}: {
  opinion: AgentOpinion;
  nameByRole: Map<string, string>;
}) {
  const displayName =
    nameByRole.get(opinion.agent) ??
    nameByRole.get(opinion.agent.toLowerCase()) ??
    opinion.agent;
  const initial = displayName ? displayName.charAt(0) : '?';
  const confPct = pct(opinion.confidence);
  const isVeto = stanceKind(opinion.stance) === 'veto';
  return (
    <div
      className="card"
      style={isVeto ? { border: '1px solid #d64545' } : undefined}
    >
      <div className="row" style={{ gap: 10, alignItems: 'flex-start' }}>
        <span style={avatarStyle(isVeto ? '#a11212' : '#8a6d1d')} aria-hidden="true">
          {initial}
        </span>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div
            className="row"
            style={{ alignItems: 'center', gap: 8, flexWrap: 'wrap' }}
          >
            <span style={{ fontWeight: 600 }}>{displayName}</span>
            {opinion.provider && (
              <span className="muted" style={{ fontSize: 12 }}>
                {providerLabel(opinion.provider)}
              </span>
            )}
            <span style={chipStyle(stanceBg(opinion.stance))}>
              {stanceLabel(opinion.stance)}
            </span>
            <span className="muted" style={{ fontSize: 12, marginLeft: 'auto' }}>
              耗时 {formatLatency(opinion.latency_ms)}
            </span>
          </div>

          <div style={{ marginTop: 8 }}>
            <div className="row row-between" style={{ fontSize: 12 }}>
              <span className="muted">置信度</span>
              <span>{confPct}%</span>
            </div>
            <div
              style={{
                height: 6,
                borderRadius: 999,
                background: 'rgba(127,127,127,0.25)',
                marginTop: 4,
                overflow: 'hidden',
              }}
              role="progressbar"
              aria-valuenow={confPct}
              aria-valuemin={0}
              aria-valuemax={100}
            >
              <div
                style={{
                  width: `${confPct}%`,
                  height: '100%',
                  background: stanceBg(opinion.stance),
                  borderRadius: 999,
                }}
              />
            </div>
          </div>

          {opinion.comment && (
            <p style={{ marginTop: 10, marginBottom: 0, fontSize: 14, lineHeight: 1.7 }}>
              {opinion.comment}
            </p>
          )}

          {opinion.key_points.length > 0 && (
            <ul style={{ margin: '8px 0 0', paddingLeft: 18, fontSize: 13 }}>
              {opinion.key_points.map((kp, i) => (
                <li key={i}>{kp}</li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </div>
  );
}

/** 支持组简报结论徽章配色：正常绿、风险提示橙、其余金。 */
function verdictBg(verdict: string): string {
  if (verdict.includes('正常') || verdict.includes('通过')) return '#2fbf71';
  if (
    verdict.includes('偏高') ||
    verdict.includes('追单') ||
    verdict.includes('异常') ||
    verdict.includes('否决')
  ) {
    return '#c77400';
  }
  return '#8a6d1d';
}

function SupportNoteCard({
  note,
  nameByRole,
}: {
  note: SupportNote;
  nameByRole: Map<string, string>;
}) {
  const displayName =
    nameByRole.get(note.agent) ??
    nameByRole.get(note.agent.toLowerCase()) ??
    note.agent;
  const initial = displayName ? displayName.charAt(0) : '?';
  return (
    <div className="card">
      <div className="row" style={{ gap: 10, alignItems: 'flex-start' }}>
        <span style={avatarStyle('#5b6abf')} aria-hidden="true">
          {initial}
        </span>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div
            className="row"
            style={{ alignItems: 'center', gap: 8, flexWrap: 'wrap' }}
          >
            <span style={{ fontWeight: 600 }}>{displayName}</span>
            <span className="muted" style={{ fontSize: 12 }}>
              {note.agent}
            </span>
            {note.verdict && (
              <span style={chipStyle(verdictBg(note.verdict))}>{note.verdict}</span>
            )}
          </div>
          {note.comment && (
            <p style={{ marginTop: 8, marginBottom: 0, fontSize: 14, lineHeight: 1.7 }}>
              {note.comment}
            </p>
          )}
          {note.flags.length > 0 && (
            <div className="row" style={{ gap: 6, marginTop: 8, flexWrap: 'wrap' }}>
              {note.flags.map((f, i) => (
                <span key={i} className="badge">
                  {f}
                </span>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// 主页面
// ---------------------------------------------------------------------------

export default function AgentCouncil() {
  const [agents, setAgents] = useState<AgentInfo[]>([]);
  const [agentsMock, setAgentsMock] = useState(false);
  const [result, setResult] = useState<CouncilResult | null>(null);
  const [resultMock, setResultMock] = useState(false);
  const [supportNotes, setSupportNotes] = useState<SupportNote[] | null>(null);
  const [supportMock, setSupportMock] = useState(false);
  const [supportDown, setSupportDown] = useState(false);
  const [symbol, setSymbol] = useState<string>('XAUUSD');
  const [timeframe, setTimeframe] = useState<string>('M5');
  const [discussing, setDiscussing] = useState(false);
  const [loading, setLoading] = useState(true);

  const anyMock = agentsMock || resultMock || supportMock;

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [a, last, sup] = await Promise.all([
        fetchAgents(),
        fetchLastCouncil(),
        fetchSupportNotes(),
      ]);
      setAgents(a.agents);
      setAgentsMock(a.source === 'MOCK');
      if (last.result) {
        setResult(last.result);
        setResultMock(last.source === 'MOCK');
      }
      if (sup.notes) {
        // 拿到真实支持组简报
        setSupportNotes(sup.notes);
        setSupportMock(false);
        setSupportDown(false);
      } else if (a.source === 'MOCK') {
        // 整页已在 MOCK 演示模式：支持组简报同样用演示数据，明确标注
        setSupportNotes(mockSupportNotes());
        setSupportMock(true);
        setSupportDown(false);
      } else {
        // 名单是真实数据但支持组接口未接入：如实标注，绝不拿演示简报冒充
        setSupportNotes(null);
        setSupportMock(false);
        setSupportDown(true);
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const onDiscuss = async () => {
    setDiscussing(true);
    try {
      const res = await discuss(symbol, timeframe);
      setResult(res.result);
      setResultMock(res.source === 'MOCK');
    } finally {
      setDiscussing(false);
    }
  };

  /** 发言里的 agent 标识（角色键）→ 中文名映射，用成员名单兜底。 */
  const nameByRole = useMemo(() => {
    const map = new Map<string, string>();
    for (const a of agents) {
      map.set(a.role, a.name_cn);
      map.set(a.role.toLowerCase(), a.name_cn);
      map.set(a.name_cn, a.name_cn);
    }
    return map;
  }, [agents]);

  /** 名单按组拆分：决策议会（投票）/ 支持组（只顾问）。 */
  const councilAgents = useMemo(
    () => agents.filter((a) => a.group !== 'support'),
    [agents],
  );
  const supportAgents = useMemo(
    () => agents.filter((a) => a.group === 'support'),
    [agents],
  );

  const decisionBg =
    result?.decision.action === 'long'
      ? 'rgba(47,191,113,0.16)'
      : result?.decision.action === 'short'
        ? 'rgba(214,69,69,0.16)'
        : 'rgba(127,127,127,0.16)';
  const decisionColor =
    result?.decision.action === 'long'
      ? '#2fbf71'
      : result?.decision.action === 'short'
        ? '#d64545'
        : '#9a9a9a';

  return (
    <div className="page">
      <div className="row row-between" style={{ alignItems: 'center' }}>
        <h2 style={{ margin: 0 }}>智能体议会</h2>
        <div className="row" style={{ gap: 8, alignItems: 'center' }}>
          {anyMock && <span className="mock-badge">MOCK 演示数据</span>}
          <button type="button" className="btn" onClick={() => void loadAll()}>
            刷新
          </button>
        </div>
      </div>
      <p className="muted" style={{ fontSize: 13 }}>
        十六个智能体各绑一家 AI、各管一摊：决策议会 11 席投票裁决（分析师、策略师、
        新闻官、宏观经济、技术结构、市场情绪、波动率、时段流动性、风控官、
        执行官、总指挥），支持组 5 席只顾问不投票（数据质检、持仓管理、
        组合相关性、复盘学习、策略挖掘）。
        议会只出裁决意见，下不下单还要过硬风控这一关。
      </p>

      {/* 决策议会名单（投票裁决） */}
      <h3>决策议会 · 投票裁决</h3>
      <p className="muted" style={{ fontSize: 13, marginTop: -6 }}>
        11 席 · 各席发言后加权投票、总指挥裁决；风控官握有一票否决。
      </p>
      {loading && agents.length === 0 ? (
        <div className="loading">加载中…</div>
      ) : (
        <div className="grid grid-3">
          {councilAgents.map((a) => (
            <AgentCard key={a.role} agent={a} />
          ))}
        </div>
      )}

      {/* 支持组名单（只顾问不投票） */}
      <h3>支持组 · 只顾问不投票</h3>
      <p className="muted" style={{ fontSize: 13, marginTop: -6 }}>
        5 席 · 不参与投票、不影响裁决，只出顾问简报供议会与持仓管理参考。
      </p>
      {loading && agents.length === 0 ? (
        <div className="loading">加载中…</div>
      ) : supportAgents.length === 0 ? (
        <div className="empty">后端尚未上报支持组名单。</div>
      ) : (
        <div className="grid grid-3">
          {supportAgents.map((a) => (
            <AgentCard key={a.role} agent={a} />
          ))}
        </div>
      )}

      {/* 召开议会 */}
      <div className="card" style={{ marginTop: 16 }}>
        <div className="card-title">召开议会</div>
        <div
          className="row"
          style={{ gap: 8, marginTop: 8, flexWrap: 'wrap', alignItems: 'center' }}
        >
          <span className="muted" style={{ fontSize: 13 }}>
            品种
          </span>
          {SYMBOLS.map((sym) => (
            <button
              key={sym}
              type="button"
              className={`btn${symbol === sym ? ' btn-primary' : ''}`}
              aria-pressed={symbol === sym}
              disabled={discussing}
              onClick={() => setSymbol(sym)}
            >
              {sym}
            </button>
          ))}
        </div>
        <div
          className="row"
          style={{ gap: 8, marginTop: 8, flexWrap: 'wrap', alignItems: 'center' }}
        >
          <span className="muted" style={{ fontSize: 13 }}>
            周期
          </span>
          {TIMEFRAMES.map((tf) => (
            <button
              key={tf}
              type="button"
              className={`btn${timeframe === tf ? ' btn-primary' : ''}`}
              aria-pressed={timeframe === tf}
              disabled={discussing}
              onClick={() => setTimeframe(tf)}
            >
              {tf}
            </button>
          ))}
          <button
            type="button"
            className="btn btn-primary"
            disabled={discussing}
            onClick={() => void onDiscuss()}
            style={{ marginLeft: 'auto' }}
          >
            {discussing ? '议会讨论中…' : '召开议会'}
          </button>
        </div>
        {discussing && (
          <p className="muted" style={{ fontSize: 13, marginTop: 10 }} role="status">
            议会讨论中，各智能体依次发言…真实议会要逐个调用 AI，一场可能持续几分钟，请勿重复点击。
          </p>
        )}
      </div>

      {/* 共识与裁决 */}
      {result && (
        <>
          <h3>
            议会裁决
            <span className="muted" style={{ fontSize: 12, marginLeft: 8 }}>
              {formatTime(result.ts)}
            </span>
            {resultMock && (
              <span className="mock-badge" style={{ marginLeft: 8 }}>
                MOCK
              </span>
            )}
          </h3>

          {result.veto && (
            <div
              role="alert"
              style={{
                background: '#a11212',
                color: '#fff',
                borderRadius: 10,
                padding: '12px 16px',
                fontWeight: 700,
                fontSize: 16,
                marginBottom: 12,
              }}
            >
              ⛔ VETO · 风控官一票否决——本轮不执行，任何席位不得绕过。
            </div>
          )}

          <div
            style={{
              background: decisionBg,
              border: `1px solid ${decisionColor}`,
              borderRadius: 10,
              padding: '14px 16px',
              marginBottom: 12,
            }}
          >
            <div style={{ fontSize: 20, fontWeight: 700, color: decisionColor }}>
              裁决：{ACTION_LABELS[result.decision.action]}
            </div>
            {result.decision.reason && (
              <p style={{ marginTop: 8, marginBottom: 0, fontSize: 14, lineHeight: 1.7 }}>
                {result.decision.reason}
              </p>
            )}
          </div>

          <div className="card">
            <div className="card-title">共识度</div>
            <div
              style={{
                display: 'flex',
                flexDirection: 'column',
                gap: 10,
                marginTop: 10,
              }}
            >
              <ConsensusBar label="做多" score={result.consensus.long_score} color="#2fbf71" />
              <ConsensusBar label="做空" score={result.consensus.short_score} color="#d64545" />
              <ConsensusBar label="观望" score={result.consensus.wait_score} color="#8a8a8a" />
            </div>
          </div>

          {/* 讨论实录 */}
          <h3>讨论实录</h3>
          {result.opinions.length === 0 ? (
            <div className="empty">暂无发言记录。</div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
              {result.opinions.map((op, i) => (
                <OpinionBubble
                  key={`${op.agent}-${i}`}
                  opinion={op}
                  nameByRole={nameByRole}
                />
              ))}
            </div>
          )}
        </>
      )}

      {!result && !loading && (
        <div className="empty" style={{ marginTop: 16 }}>
          还没有议会记录，点上方「召开议会」开第一场。
        </div>
      )}

      {/* 支持组简报（只顾问不投票，位于讨论实录下方） */}
      <h3>
        支持组简报
        {supportMock && (
          <span className="mock-badge" style={{ marginLeft: 8 }}>
            MOCK
          </span>
        )}
      </h3>
      {supportDown ? (
        <div className="empty">
          支持组接口未接入（后端 /agents/support 尚未上线），暂无真实简报。
        </div>
      ) : supportNotes && supportNotes.length > 0 ? (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          {supportNotes.map((n, i) => (
            <SupportNoteCard
              key={`${n.agent}-${i}`}
              note={n}
              nameByRole={nameByRole}
            />
          ))}
        </div>
      ) : (
        <div className="empty">暂无支持组简报。</div>
      )}

      {/* 说明 */}
      <div className="card" style={{ marginTop: 16 }}>
        <div className="card-title">议会规则</div>
        <p className="muted" style={{ fontSize: 13, marginTop: 8, marginBottom: 0 }}>
          议会只出裁决意见：裁决通过后，执行仍须过硬风控（每单硬止损、手数上限 0.03、
          当日亏损熔断），议会和任何单个智能体都绕不过风控，也不能自己下单。
          风控官有一票否决权，veto 后本轮直接作废。
          支持组五席（数据质检、持仓管理、组合相关性、复盘学习、策略挖掘）
          只出顾问简报，不参与投票、不影响裁决。
          若某席绑定的 AI 未配置或不可用，该席弃权并在实录中如实标注；
          AI 全部不可用时议会整体弃权，规则策略照常运行，不受影响。
        </p>
      </div>
    </div>
  );
}

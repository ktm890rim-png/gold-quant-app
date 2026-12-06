/**
 * App.tsx — Gold Quant 应用外壳。
 *
 * 页面组件继续通过各自的 services 获取数据；外壳只负责导航、行情带和
 * 风控模式状态，不直连业务 API。
 */

import { useEffect, useState } from 'react';
import NightDesk from './pages/NightDesk';
import AgentTeam from './pages/AgentTeam';
import AgentCrew from './pages/AgentCrew';
import IntelOffice from './pages/IntelOffice';
import DeskAnalytics from './pages/DeskAnalytics';
import ChartView from './pages/ChartView';
import ManualTrade from './pages/ManualTrade';
import Dashboard from './pages/Dashboard';
import SignalPanel from './pages/SignalPanel';
import StrategyLib from './pages/StrategyLib';
import AgentCouncil from './pages/AgentCouncil';
import AiPanel from './pages/AiPanel';
import AutoPilotPanel from './pages/AutoPilotPanel';
import Mt5LoginPanel from './pages/Mt5LoginPanel';
import BacktestLab from './pages/BacktestLab';
import SettingsRisk from './pages/SettingsRisk';
import Help from './pages/Help';
import { fetchAgents } from './services/agents';
import { fetchRiskStatus, type RiskStatus } from './services/api';
import { AuroraBackground, TickerTape } from './fx/FutureFx';
import type { TickerItem } from './fx/FutureFx';
import { connectTickStream } from './services/ws';
import CrewLayer from './components/Agent/CrewLayer';
import { AgentProvider } from './context/AgentContext';

export type TabKey =
  | 'nightdesk'
  | 'team'
  | 'crew'
  | 'office'
  | 'analytics'
  | 'chart'
  | 'manual'
  | 'dashboard'
  | 'signals'
  | 'strategy'
  | 'council'
  | 'ai'
  | 'autopilot'
  | 'mt5'
  | 'backtest'
  | 'settings'
  | 'help';

/**
 * 跑马灯静态演示报价（MOCK）：除 XAUUSD 由 WS 行情流实时刷新外，
 * 其余品种为占位演示值，与 App 其它页面的 MOCK 兜底口径一致，
 * 不冒充真实行情。后端提供多品种报价接口后替换此表即可。
 */
const MOCK_TAPE_QUOTES: TickerItem[] = [
  { symbol: 'XAUUSD', price: 2650.0, change_pct: 0 },
  { symbol: 'XAGUSD', price: 31.24, change_pct: 0.42 },
  { symbol: 'EURUSD', price: 1.0842, change_pct: -0.08 },
  { symbol: 'GBPUSD', price: 1.2718, change_pct: 0.15 },
  { symbol: 'USDJPY', price: 154.32, change_pct: 0.06 },
  { symbol: 'US30', price: 43852, change_pct: -0.21, digits: 0 },
  { symbol: 'NAS100', price: 20745, change_pct: 0.33, digits: 0 },
].map((item) => ({ ...item, source: 'MOCK' as const }));

/** 跑马灯：XAUUSD 走 services/ws 实时流，其余品种为 MOCK 演示报价。 */
function useTapeQuotes(): TickerItem[] {
  const [items, setItems] = useState<TickerItem[]>(MOCK_TAPE_QUOTES);

  useEffect(() => {
    const handle = connectTickStream({
      onStatus: (status) => {
        if (status !== 'open') setItems((prev) => prev.map((it) => it.symbol === 'XAUUSD' ? { ...it, source: 'MOCK' } : it));
      },
      onTick: (t) => {
        if (!Number.isFinite(t.bid) || !Number.isFinite(t.ask)) return;
        const mid = (t.bid + t.ask) / 2;
        setItems((prev) =>
          prev.map((it) =>
            it.symbol === 'XAUUSD' ? { ...it, price: Math.round(mid * 100) / 100, source: t.source } : it,
          ),
        );
      },
      onBar: (b) => {
        if (!Number.isFinite(b.open) || !Number.isFinite(b.close) || b.open === 0) return;
        const change = ((b.close - b.open) / b.open) * 100;
        setItems((prev) =>
          prev.map((it) =>
            it.symbol === 'XAUUSD' ? { ...it, price: b.close, change_pct: change, source: b.source } : it,
          ),
        );
      },
    });
    return () => handle.close();
  }, []);

  return items;
}

interface TabDef {
  key: TabKey;
  label: string;
  /** 简单的内联 SVG 图标路径（24x24，currentColor 描边） */
  icon: string;
}

const PRIMARY_TABS: TabDef[] = [
  { key: 'office', label: '办公室', icon: 'M3 21h18M5 21V5h14v16M9 5V3h6v2M8 9h2M14 9h2M8 13h2M14 13h2M10 21v-4h4v4' },
  { key: 'nightdesk', label: '夜盘台', icon: 'M20.5 15.2A8.5 8.5 0 0 1 8.8 3.5 8.5 8.5 0 1 0 20.5 15.2zM16 3v4M14 5h4' },
  { key: 'team', label: '智能体团队', icon: 'M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM3 20c0-3 2.7-5 6-5s6 2 6 5M16 4.5a3.5 3.5 0 0 1 0 6.6M17.5 15.4c2 .6 3.5 2.2 3.5 4.6' },
  { key: 'crew', label: '智能体工作台', icon: 'M4 5h16M4 12h10M4 19h16M17 9l3 3-3 3' },
  { key: 'analytics', label: '动态分析', icon: 'M4 19V5M4 19h17M7 15l4-5 3 3 6-7' },
  { key: 'chart', label: '图表', icon: 'M4 20V10M10 20V4M16 20v-8M22 20H2M7 7v6M13 8v5M19 5v9' },
  { key: 'manual', label: '交易台', icon: 'M4 8h16M16 4l4 4-4 4M20 16H4M8 12l-4 4 4 4' },
];

const MORE_TABS: TabDef[] = [
  { key: 'dashboard', label: '仪表盘', icon: 'M3 12l9-8 9 8M5 10v10h5v-6h4v6h5V10' },
  { key: 'signals', label: '信号', icon: 'M4 11a8 8 0 0 1 16 0M7.5 13.5a4.5 4.5 0 0 1 9 0M12 18h.01M12 21v-3' },
  { key: 'strategy', label: '策略库', icon: 'M4 5h16M4 12h16M4 19h10M18 17l2 2 4-4' },
  { key: 'council', label: '议会', icon: 'M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM3 20c0-3 2.7-5 6-5s6 2 6 5M16 4.5a3.5 3.5 0 0 1 0 6.6M17.5 15.4c2 .6 3.5 2.2 3.5 4.6' },
  { key: 'ai', label: 'AI', icon: 'M12 3a5 5 0 0 1 5 5c0 2-1 3.5-2 4.5V15a3 3 0 0 1-6 0v-2.5C8 11.5 7 10 7 8a5 5 0 0 1 5-5zM9 21h6' },
  { key: 'autopilot', label: '全自动', icon: 'M12 4a8 8 0 1 0 0 16 8 8 0 0 0 0-16zM12 12l5-2M12 12l-5-2M12 12v5M12 12h.01' },
  { key: 'mt5', label: 'MT5登录', icon: 'M5 12h14M13 6l6 6-6 6M5 5v14' },
  { key: 'backtest', label: '回测', icon: 'M3 17l5-6 4 3 6-8M18 6h3v3M4 21h16' },
  { key: 'settings', label: '设置', icon: 'M12 3l7 3v5c0 5-3.5 8-7 10-3.5-2-7-5-7-10V6l7-3zM9 12l2 2 4-4' },
  { key: 'help', label: '说明', icon: 'M9.1 9a3 3 0 0 1 5.8 1c0 2-3 3-3 5M12 18h.01M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20z' },
];

function TabIcon({ path }: { path: string }) {
  return (
    <svg
      className="tab-icon"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d={path} />
    </svg>
  );
}

function TabButton({ tab, active, onSelect }: {
  tab: TabDef;
  active: boolean;
  onSelect: (key: TabKey) => void;
}) {
  return (
    <button
      key={tab.key}
      type="button"
      className={`tab-item${active ? ' active' : ''}`}
      aria-current={active ? 'page' : undefined}
      onClick={() => onSelect(tab.key)}
    >
      <TabIcon path={tab.icon} />
      <span className="tab-label">{tab.label}</span>
    </button>
  );
}

export default function App() {
  const [tab, setTab] = useState<TabKey>('nightdesk');
  const [moreOpen, setMoreOpen] = useState(false);
  const tapeQuotes = useTapeQuotes();
  const [risk, setRisk] = useState<RiskStatus | null>(null);
  const [agentCount, setAgentCount] = useState('18 位智能体');

  useEffect(() => {
    let active = true;
    const refresh = () => { void fetchRiskStatus().then((value) => { if (active) setRisk(value); }); };
    refresh();
    const timer = setInterval(refresh, 15000);
    return () => { active = false; clearInterval(timer); };
  }, []);

  useEffect(() => {
    let active = true;
    void fetchAgents().then(({ agents, source }) => {
      if (active && source === 'api') setAgentCount(`${agents.length} 位智能体`);
    });
    return () => { active = false; };
  }, []);

  const modeKnown = risk?.source === 'api' && risk.ok;
  const live = modeKnown && risk.mode.toLowerCase() === 'live';
  const selectTab = (key: TabKey) => {
    setTab(key);
    setMoreOpen(false);
  };
  const moreTabActive = MORE_TABS.some((item) => item.key === tab);

  return (
    <AgentProvider>
      <div className={`app-shell gq-gold-theme gq-future${tab === 'nightdesk' ? ' gq-nightdesk' : ''}`} style={{ position: 'relative' }}>
      <AuroraBackground />
      <header className="app-header" style={{ position: 'relative', zIndex: 1 }}>
        <div className="app-title">
          <span className="app-logo" aria-hidden="true">Au</span>
          <div className="app-title-text">
            <span className="app-name">夜盘台</span>
            <span className="app-symbol">XAUUSD · MT5 · {agentCount}</span>
          </div>
        </div>
        {/* 安全徽章：默认模拟盘。实盘需 GOLDQUANT_LIVE=1 + App 总开关（双保险）。 */}
        <span className={`mode-badge${live ? ' live' : ''}`} title="实盘须后端 GOLDQUANT_LIVE=1 且开启总开关">
          {modeKnown ? (live ? 'LIVE · 实盘' : 'DRY_RUN · 模拟') : 'MOCK · 模式未确认'}
        </span>
      </header>

      <div style={{ position: 'relative', zIndex: 1 }}>
        <TickerTape items={tapeQuotes} />
      </div>

      <main className="app-main" style={{ position: 'relative', zIndex: 1 }}>
        {tab === 'nightdesk' && <NightDesk />}
        {tab === 'team' && <AgentTeam />}
        {tab === 'crew' && <AgentCrew />}
        {tab === 'office' && <IntelOffice />}
        {tab === 'analytics' && <DeskAnalytics />}
        {tab === 'chart' && <ChartView />}
        {tab === 'manual' && <ManualTrade />}
        {tab === 'dashboard' && <Dashboard />}
        {tab === 'signals' && <SignalPanel />}
        {tab === 'strategy' && <StrategyLib />}
        {tab === 'council' && <AgentCouncil />}
        {tab === 'ai' && <AiPanel />}
        {tab === 'autopilot' && <AutoPilotPanel />}
        {tab === 'mt5' && <Mt5LoginPanel />}
        {tab === 'backtest' && <BacktestLab />}
        {tab === 'settings' && <SettingsRisk />}
        {tab === 'help' && <Help />}
      </main>

      <nav
        className="tab-bar"
        aria-label="主导航"
        style={{ position: 'relative', zIndex: 1, display: 'flex', flexDirection: 'column', overflow: 'visible' }}
      >
        <div style={{ display: 'flex', flex: '0 0 auto', minHeight: 58, overflowX: 'auto', overscrollBehaviorX: 'contain' }}>
          {PRIMARY_TABS.map((item) => (
            <TabButton key={item.key} tab={item} active={tab === item.key} onSelect={selectTab} />
          ))}
          <button
            type="button"
            className={`tab-item${moreTabActive ? ' active' : ''}`}
            aria-expanded={moreOpen}
            aria-controls="more-tabs"
            onClick={() => setMoreOpen((open) => !open)}
          >
            <TabIcon path="M4 6h16M4 12h16M4 18h16" />
            <span className="tab-label">更多</span>
          </button>
        </div>
        {moreOpen && (
          <div
            id="more-tabs"
            role="group"
            aria-label="更多页面"
            style={{
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fit, minmax(76px, 1fr))',
              gap: 2,
              maxHeight: '35dvh',
              overflowY: 'auto',
              padding: '4px 6px',
              borderTop: '1px solid var(--border)',
            }}
          >
            {MORE_TABS.map((item) => (
              <TabButton key={item.key} tab={item} active={tab === item.key} onSelect={selectTab} />
            ))}
          </div>
        )}
      </nav>
        {(tab === 'nightdesk' || tab === 'chart') && <CrewLayer />}
      </div>
    </AgentProvider>
  );
}

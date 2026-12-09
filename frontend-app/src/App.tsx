/**
 * App.tsx — Gold Quant 应用外壳。
 *
 * 页面组件继续通过各自的 services 获取数据；外壳只负责导航、行情带和
 * 风控模式状态，不直连业务 API。
 */

import { useEffect, useState, useSyncExternalStore } from 'react';
import { startLivePaper } from './Strategy/liveRuntime';
import Dispatch from './pages/Dispatch';
import NightDesk from './pages/NightDesk';
import AgentTeam from './pages/AgentTeam';
import AgentCrew from './pages/AgentCrew';
import IntelOffice from './pages/IntelOffice';
import DeskAnalytics from './pages/DeskAnalytics';
import ChartView from './pages/ChartView';
import Dashboard from './pages/Dashboard';
import SignalPanel from './pages/SignalPanel';
import StrategyLib from './pages/StrategyLib';
import AgentCouncil from './pages/AgentCouncil';
import AiPanel from './pages/AiPanel';
import BacktestLab from './pages/BacktestLab';
import Help from './pages/Help';
import { fetchAgents } from './services/agents';
import { AuroraBackground, TickerTape } from './fx/FutureFx';
import type { TickerItem } from './fx/FutureFx';
import { getQuotes, subscribe } from './services/quotes';
import CrewLayer from './components/Agent/CrewLayer';
import { AgentProvider } from './context/AgentContext';

export type TabKey =
  | 'dispatch'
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

/** The tape contains only symbols present in the live Bitget CFD snapshot. */
function useTapeQuotes(): TickerItem[] {
  const quotes = useSyncExternalStore(subscribe, getQuotes, getQuotes);
  return quotes.filter(q => Number.isFinite(q.mid) && q.mid > 0).map(q => ({
    symbol: q.symbol,
    price: q.mid,
    change_pct: q.change_pct,
    source: 'api' as const,
    digits: q.symbol.includes('JPY')?3:/^(EURUSD|GBPUSD)/.test(q.symbol)?5:2,
    status:q.status,
  }));
}

interface TabDef {
  key: TabKey;
  label: string;
  /** 简单的内联 SVG 图标路径（24x24，currentColor 描边） */
  icon: string;
}

const PRIMARY_TABS: TabDef[] = [
  { key:'dispatch',label:'AI 调度',icon:'M4 18l5-7 4 3 7-10M4 4v16h16' },
  { key: 'office', label: '办公室', icon: 'M3 21h18M5 21V5h14v16M9 5V3h6v2M8 9h2M14 9h2M8 13h2M14 13h2M10 21v-4h4v4' },
  { key: 'nightdesk', label: '夜盘台', icon: 'M20.5 15.2A8.5 8.5 0 0 1 8.8 3.5 8.5 8.5 0 1 0 20.5 15.2zM16 3v4M14 5h4' },
  { key: 'team', label: '智能体团队', icon: 'M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM3 20c0-3 2.7-5 6-5s6 2 6 5M16 4.5a3.5 3.5 0 0 1 0 6.6M17.5 15.4c2 .6 3.5 2.2 3.5 4.6' },
  { key: 'crew', label: '智能体工作台', icon: 'M4 5h16M4 12h10M4 19h16M17 9l3 3-3 3' },
  { key: 'analytics', label: '动态分析', icon: 'M4 19V5M4 19h17M7 15l4-5 3 3 6-7' },
  { key: 'chart', label: '图表', icon: 'M4 20V10M10 20V4M16 20v-8M22 20H2M7 7v6M13 8v5M19 5v9' },
  { key: 'manual', label: '模拟盘', icon: 'M4 8h16M16 4l4 4-4 4M20 16H4M8 12l-4 4 4 4' },
];

const MORE_TABS: TabDef[] = [
  { key: 'dashboard', label: '仪表盘', icon: 'M3 12l9-8 9 8M5 10v10h5v-6h4v6h5V10' },
  { key: 'signals', label: '信号', icon: 'M4 11a8 8 0 0 1 16 0M7.5 13.5a4.5 4.5 0 0 1 9 0M12 18h.01M12 21v-3' },
  { key: 'strategy', label: '策略库', icon: 'M4 5h16M4 12h16M4 19h10M18 17l2 2 4-4' },
  { key: 'council', label: '议会', icon: 'M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM3 20c0-3 2.7-5 6-5s6 2 6 5M16 4.5a3.5 3.5 0 0 1 0 6.6M17.5 15.4c2 .6 3.5 2.2 3.5 4.6' },
  { key: 'ai', label: 'AI', icon: 'M12 3a5 5 0 0 1 5 5c0 2-1 3.5-2 4.5V15a3 3 0 0 1-6 0v-2.5C8 11.5 7 10 7 8a5 5 0 0 1 5-5zM9 21h6' },
  { key: 'autopilot', label: '四模块 SIM', icon: 'M12 4a8 8 0 1 0 0 16 8 8 0 0 0 0-16zM12 12l5-2M12 12l-5-2M12 12v5M12 12h.01' },
  { key: 'mt5', label: '行情来源', icon: 'M5 12h14M13 6l6 6-6 6M5 5v14' },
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
  useEffect(startLivePaper, []);
  const [tab, setTab] = useState<TabKey>(()=>typeof window!=='undefined'&&window.location.hash==='#/dispatch'?'dispatch':'nightdesk');
  const [moreOpen, setMoreOpen] = useState(false);
  const tapeQuotes = useTapeQuotes();
  const [agentCount, setAgentCount] = useState('18 位智能体');


  useEffect(() => {
    let active = true;
    void fetchAgents().then(({ agents, source }) => {
      if (active && source === 'api') setAgentCount(`${agents.length} 位智能体`);
    });
    return () => { active = false; };
  }, []);

  const selectTab = (key: TabKey) => {
    setTab(key);
    if(key==='dispatch')window.history.replaceState(null,'','#/dispatch');
    else if(window.location.hash==='#/dispatch')window.history.replaceState(null,'',window.location.pathname+window.location.search);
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
            <span className="app-symbol">XAUUSD.s · Bitget CFD / SIM · {agentCount}</span>
          </div>
        </div>
        {/* 安全徽章：默认模拟盘。实盘需 GOLDQUANT_LIVE=1 + App 总开关（双保险）。 */}
        <span className="mode-badge" title="浏览器模拟盘，无真实交易接口">
          PAPER / SIM · 浏览器 $2000
        </span>
      </header>

      <div style={{ position: 'relative', zIndex: 1 }}>
        <TickerTape items={tapeQuotes} />
      </div>

      <main className="app-main" style={{ position: 'relative', zIndex: 1 }}>
        {tab === 'dispatch' && <Dispatch />}
        {tab === 'nightdesk' && <NightDesk />}
        {tab === 'team' && <AgentTeam />}
        {tab === 'crew' && <AgentCrew />}
        {tab === 'office' && <IntelOffice />}
        {tab === 'analytics' && <DeskAnalytics />}
        {tab === 'chart' && <ChartView />}
        {tab === 'manual' && <NightDesk />}
        {tab === 'dashboard' && <Dashboard />}
        {tab === 'signals' && <SignalPanel />}
        {tab === 'strategy' && <StrategyLib />}
        {tab === 'council' && <AgentCouncil />}
        {tab === 'ai' && <AiPanel />}
        {tab === 'autopilot' && <NightDesk />}
        {tab === 'mt5' && <p>交易商行情：未连接 (gateway offline) · 浏览器 PAPER / DRY_RUN ONLY，无 MT5 登录或真实下单接口。</p>}
        {tab === 'backtest' && <BacktestLab />}
        {tab === 'settings' && <p>浏览器模拟盘：初始 $2000；原双策略 $1000 风控域不变；调度/固定各 $500，日损各 $15；新模块 .005–.02 lot，硬 SL 必填。重置请进入夜盘台。网关离线，未提供实盘开关。</p>}
        {tab === 'help' && <Help />}
        {(tab === 'nightdesk' || tab === 'chart') && <CrewLayer />}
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
      </div>
    </AgentProvider>
  );
}

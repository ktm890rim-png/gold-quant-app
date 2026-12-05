/**
 * IndicatorStudio.tsx — 指标工作室面板（仿 TradingView「指标」菜单）
 *
 * 功能：
 * - 指标勾选列表：主图叠加（EMA/SMA/布林带/VWAP/唐奇安）+ 副图（RSI/MACD/ATR）
 * - 每个指标可改参数（数字输入）与颜色（色点 + 取色器）
 * - 搭配预设一键按钮：趋势组合 / 震荡组合 / 突破组合 / 动量组合
 * - 自定义组合：用当前勾选的指标作组合成员，选「全部满足 / 多数满足」
 *   作为组合信号判定模式（图表、自动交易、回测共用同一选择状态）
 * - 任何变更都通过 onChange 回调把完整选择状态抛给父组件（ChartView）
 */

import { useState } from 'react';

export type IndicatorId =
  | 'ema'
  | 'sma'
  | 'bollinger'
  | 'vwap'
  | 'donchian'
  | 'rsi'
  | 'macd'
  | 'atr';

export interface IndicatorConfig {
  enabled: boolean;
  params: Record<string, number>;
  color: string;
}

/** 组合信号判定模式：none 不组合 / all 全部成员同向才出信号 / majority 多数同向出信号 */
export type ComboMode = 'none' | 'all' | 'majority';

export interface IndicatorSelectionState {
  indicators: Record<IndicatorId, IndicatorConfig>;
  /** 当前激活的预设名（'trend' | 'oscillator' | 'breakout' | 'momentum' | 'custom'），无则 null */
  activePreset: string | null;
  comboMode: ComboMode;
}

interface ParamDef {
  key: string;
  label: string;
  min: number;
  max: number;
  step: number;
}

interface IndicatorDef {
  id: IndicatorId;
  name: string;
  nameEn: string;
  group: 'overlay' | 'pane';
  defaultColor: string;
  defaultParams: Record<string, number>;
  paramDefs: ParamDef[];
}

export const INDICATOR_DEFS: IndicatorDef[] = [
  {
    id: 'ema', name: '指数移动平均', nameEn: 'EMA', group: 'overlay',
    defaultColor: '#43d9ff', defaultParams: { period: 20 },
    paramDefs: [{ key: 'period', label: '周期', min: 2, max: 500, step: 1 }],
  },
  {
    id: 'sma', name: '简单移动平均', nameEn: 'SMA', group: 'overlay',
    defaultColor: '#ff6d00', defaultParams: { period: 50 },
    paramDefs: [{ key: 'period', label: '周期', min: 2, max: 500, step: 1 }],
  },
  {
    id: 'bollinger', name: '布林带', nameEn: 'Bollinger', group: 'overlay',
    defaultColor: '#009688', defaultParams: { period: 20, mult: 2 },
    paramDefs: [
      { key: 'period', label: '周期', min: 5, max: 200, step: 1 },
      { key: 'mult', label: '倍数', min: 0.5, max: 5, step: 0.1 },
    ],
  },
  {
    id: 'vwap', name: '成交量加权均价', nameEn: 'VWAP', group: 'overlay',
    defaultColor: '#7e57c2', defaultParams: {},
    paramDefs: [],
  },
  {
    id: 'donchian', name: '唐奇安通道', nameEn: 'Donchian', group: 'overlay',
    defaultColor: '#089981', defaultParams: { period: 20 },
    paramDefs: [{ key: 'period', label: '周期', min: 5, max: 200, step: 1 }],
  },
  {
    id: 'rsi', name: '相对强弱指数', nameEn: 'RSI', group: 'pane',
    defaultColor: '#7e57c2', defaultParams: { period: 14 },
    paramDefs: [{ key: 'period', label: '周期', min: 2, max: 100, step: 1 }],
  },
  {
    id: 'macd', name: 'MACD', nameEn: 'MACD', group: 'pane',
    defaultColor: '#43d9ff', defaultParams: { fast: 12, slow: 26, signal: 9 },
    paramDefs: [
      { key: 'fast', label: '快线', min: 2, max: 100, step: 1 },
      { key: 'slow', label: '慢线', min: 5, max: 200, step: 1 },
      { key: 'signal', label: '信号', min: 2, max: 100, step: 1 },
    ],
  },
  {
    id: 'atr', name: '平均真实波幅', nameEn: 'ATR', group: 'pane',
    defaultColor: '#ff6d00', defaultParams: { period: 14 },
    paramDefs: [{ key: 'period', label: '周期', min: 2, max: 100, step: 1 }],
  },
];

function defaultIndicators(): Record<IndicatorId, IndicatorConfig> {
  const out = {} as Record<IndicatorId, IndicatorConfig>;
  for (const def of INDICATOR_DEFS) {
    out[def.id] = {
      enabled: ['ema', 'rsi', 'macd'].includes(def.id),
      params: { ...def.defaultParams },
      color: def.defaultColor,
    };
  }
  return out;
}

export const DEFAULT_INDICATOR_SELECTION: IndicatorSelectionState = {
  indicators: defaultIndicators(),
  activePreset: null,
  comboMode: 'none',
};

/** 搭配预设：预设名 -> 成员指标（应用时仅开启成员，其余关闭） */
export const COMBO_PRESETS: Array<{
  key: string;
  label: string;
  members: IndicatorId[];
  mode: ComboMode;
}> = [
  { key: 'trend', label: '趋势组合', members: ['ema', 'macd', 'vwap'], mode: 'majority' },
  { key: 'oscillator', label: '震荡组合', members: ['rsi', 'bollinger'], mode: 'all' },
  { key: 'breakout', label: '突破组合', members: ['donchian', 'atr', 'bollinger'], mode: 'majority' },
  { key: 'momentum', label: '动量组合', members: ['rsi', 'macd', 'ema'], mode: 'majority' },
];

export interface IndicatorStudioProps {
  /** 受控值（可选）；不传则组件内部维护状态 */
  value?: IndicatorSelectionState;
  defaultValue?: IndicatorSelectionState;
  onChange: (state: IndicatorSelectionState) => void;
}

const styles: Record<string, React.CSSProperties> = {
  panel: {
    background: '#05060a',
    color: '#d1d4dc',
    border: '1px solid #2a2e39',
    borderRadius: 8,
    padding: 12,
    fontSize: 13,
    minWidth: 260,
    boxSizing: 'border-box',
  },
  title: { fontSize: 14, fontWeight: 600, marginBottom: 8, color: '#f0f3fa' },
  sectionTitle: { fontSize: 12, color: '#787b86', margin: '10px 0 4px' },
  row: {
    display: 'flex',
    alignItems: 'center',
    gap: 8,
    padding: '5px 0',
    borderBottom: '1px solid #262b38',
    flexWrap: 'wrap',
  },
  colorDot: {
    width: 12,
    height: 12,
    borderRadius: '50%',
    display: 'inline-block',
    flex: '0 0 auto',
  },
  colorInput: { width: 22, height: 18, padding: 0, border: 'none', background: 'transparent' },
  paramInput: {
    width: 52,
    background: '#080c14',
    color: '#d1d4dc',
    border: '1px solid #2a2e39',
    borderRadius: 4,
    padding: '2px 4px',
    fontSize: 12,
  },
  presetBtn: {
    background: '#20283a',
    color: '#d1d4dc',
    border: '1px solid #363c4e',
    borderRadius: 14,
    padding: '4px 10px',
    fontSize: 12,
    cursor: 'pointer',
    margin: '0 6px 6px 0',
  },
  presetBtnActive: {
    background: '#43d9ff',
    color: '#ffffff',
    border: '1px solid #2962ff',
  },
  chip: {
    background: '#363c4e',
    borderRadius: 10,
    padding: '2px 8px',
    fontSize: 12,
    margin: '0 4px 4px 0',
    display: 'inline-block',
  },
  hint: { fontSize: 12, color: '#787b86', marginTop: 6, lineHeight: 1.5 },
};

export default function IndicatorStudio(props: IndicatorStudioProps) {
  const [internal, setInternal] = useState<IndicatorSelectionState>(
    props.defaultValue ?? DEFAULT_INDICATOR_SELECTION,
  );
  const state = props.value ?? internal;

  function emit(next: IndicatorSelectionState) {
    if (props.value === undefined) setInternal(next);
    props.onChange(next);
  }

  function patchIndicator(id: IndicatorId, patch: Partial<IndicatorConfig>) {
    emit({
      ...state,
      activePreset: state.activePreset === 'custom' ? 'custom' : state.activePreset,
      indicators: {
        ...state.indicators,
        [id]: { ...state.indicators[id], ...patch },
      },
    });
  }

  function patchParam(id: IndicatorId, key: string, raw: string) {
    const num = Number(raw);
    const def = INDICATOR_DEFS.find(d => d.id === id)?.paramDefs.find(p => p.key === key);
    if (!def || !Number.isFinite(num)) return;
    const valid = Math.min(def.max, Math.max(def.min, def.step === 1 ? Math.round(num) : num));
    const cfg = state.indicators[id];
    patchIndicator(id, { params: { ...cfg.params, [key]: valid } });
  }

  function applyPreset(presetKey: string) {
    const preset = COMBO_PRESETS.find((p) => p.key === presetKey);
    if (!preset) return;
    const nextIndicators = {} as Record<IndicatorId, IndicatorConfig>;
    for (const def of INDICATOR_DEFS) {
      const cur = state.indicators[def.id];
      nextIndicators[def.id] = {
        ...cur,
        enabled: preset.members.includes(def.id),
      };
    }
    emit({ indicators: nextIndicators, activePreset: preset.key, comboMode: preset.mode });
  }

  function clearPreset() {
    emit({ ...state, activePreset: null, comboMode: 'none' });
  }

  function setComboMode(mode: ComboMode) {
    emit({
      ...state,
      comboMode: mode,
      activePreset: mode === 'none' ? state.activePreset : 'custom',
    });
  }

  const enabledIds = INDICATOR_DEFS.filter((d) => state.indicators[d.id].enabled).map((d) => d.id);

  function renderRow(def: IndicatorDef) {
    const cfg = state.indicators[def.id];
    return (
      <div key={def.id} style={styles.row}>
        <input
          type="checkbox"
          checked={cfg.enabled}
          onChange={(e) => patchIndicator(def.id, { enabled: e.target.checked })}
          aria-label={`启用 ${def.name}`}
        />
        <span style={{ ...styles.colorDot, background: cfg.color }} />
        <input
          type="color"
          value={cfg.color}
          style={styles.colorInput}
          onChange={(e) => patchIndicator(def.id, { color: e.target.value })}
          aria-label={`${def.name} 颜色`}
        />
        <span style={{ minWidth: 118 }}>
          {def.name} <span style={{ color: '#787b86' }}>{def.nameEn}</span>
        </span>
        {def.paramDefs.map((p) => (
          <label key={p.key} style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
            <span style={{ color: '#787b86' }}>{p.label}</span>
            <input
              type="number"
              style={styles.paramInput}
              value={cfg.params[p.key] ?? p.min}
              min={p.min}
              max={p.max}
              step={p.step}
              disabled={!cfg.enabled}
              onChange={(e) => patchParam(def.id, p.key, e.target.value)}
            />
          </label>
        ))}
      </div>
    );
  }

  return (
    <div style={styles.panel}>
      <div style={styles.title}>指标</div>

      <div>
        {COMBO_PRESETS.map((p) => (
          <button
            key={p.key}
            type="button"
            style={
              state.activePreset === p.key
                ? { ...styles.presetBtn, ...styles.presetBtnActive }
                : styles.presetBtn
            }
            onClick={() => applyPreset(p.key)}
          >
            {p.label}
          </button>
        ))}
        <button type="button" style={styles.presetBtn} onClick={clearPreset}>
          清除组合
        </button>
      </div>

      <div style={styles.sectionTitle}>主图叠加</div>
      {INDICATOR_DEFS.filter((d) => d.group === 'overlay').map(renderRow)}

      <div style={styles.sectionTitle}>副图指标</div>
      {INDICATOR_DEFS.filter((d) => d.group === 'pane').map(renderRow)}

      <div style={styles.sectionTitle}>自定义组合</div>
      <div>
        {enabledIds.length === 0 ? (
          <span style={styles.hint}>先勾选至少一个指标作为组合成员。</span>
        ) : (
          enabledIds.map((id) => {
            const def = INDICATOR_DEFS.find((d) => d.id === id);
            return (
              <span key={id} style={styles.chip}>
                {def ? def.name : id}
              </span>
            );
          })
        )}
      </div>
      <label style={{ display: 'block', marginTop: 6 }}>
        组合信号判定：
        <select
          value={state.comboMode}
          onChange={(e) => setComboMode(e.target.value as ComboMode)}
          style={{ ...styles.paramInput, width: 110, marginLeft: 6 }}
        >
          <option value="none">不组合（各自显示）</option>
          <option value="all">全部满足</option>
          <option value="majority">多数满足</option>
        </select>
      </label>
      <div style={styles.hint}>
        组合成员 = 当前勾选的指标；「全部满足」= 成员全部同向才出买卖信号，
        「多数满足」= 过半成员同向即出信号。图表标记、自动交易与回测共用此选择状态。
      </div>
    </div>
  );
}

# 备份集：ULTRA 第十一轮 — 红线 ULTRA-B / 黄线 PRO-DYN+G2（2026-11-08）

红线 = ULTRA-B（PRO-DYN + 因果G2 + T-Gate代码版 + V-Sizing代码版）。
黄线 = PRO-DYN+G2（图上橙色，手机上看着偏黄；原版G2含未来函数，仅复现备份）。

## 独立脚本（单文件、自包含，直接跑即验）
- `fixedpro-q1-ULTRA-B-standalone-20261108.py`（红线）
  运行：`python3 research/fixedpro-q1-ULTRA-B-standalone-20261108.py`
  验证通过：83 笔、58 TP/25 SL、净 +1458.27U、PF 4.760、回撤 51.29U、
  胜率 69.9%、Calmar 28.43、IS PF 4.38（66 笔）/ OOS PF 7.07（17 笔）、分月 7/7 正。
  明细：`fixedpro-q1-ULTRA-B-standalone-trades-20261108.csv`
- `fixedpro-q1-PRO-DYN-G2-standalone-20261108.py`（黄线）
  运行：`python3 research/fixedpro-q1-PRO-DYN-G2-standalone-20261108.py [--causal-g2]`
  验证通过（原版）：84 笔、60 TP/24 SL、净 +1607.48U、PF 3.947、回撤 63.93U、
  胜率 71.4%、Calmar 25.14、IS PF 3.64（66 笔）/ OOS PF 5.88（18 笔）、分月 7/7 正。
  `--causal-g2`（因果版，可复制）：92 笔、+1546.08U、PF 3.646、回撤 65.13U。
  明细：`fixedpro-q1-PRO-DYN-G2-standalone-trades-20261108.csv`（原版）、
  `fixedpro-q1-PRO-DYN-G2-causal-standalone-trades-20261108.csv`（因果版）。
  警告：原版G2含未来函数（出场后 30 根逆向筛选），仅用于复现曲线备份，不可直接实盘。

## 原始材料（与 research/ 原件 md5 一致）
- `fixedpro-q1-ULTRA-20261108.py` ULTRA 主脚本；`fixedpro-q1-ULTRA-20261108.md` 报告；
  `fixedpro-q1-ULTRA-equity-20261108.png` 权益曲线；`fixedpro-q1-ULTRA-summary-20261108.json` 汇总。
- `fixedpro-q1-ULTRA-control-pro-dyn-g2-trades-20261108.csv` 黄线原版明细；
  `fixedpro-q1-ULTRA-ultra-b-trades-20261108.csv` 红线原版明细。
- `fixedpro-q1-A-C1-opt-pro-20261108.py` PRO 脚本；`fixedpro-q1-A-C1-opt-entry-20261108.py` 进场优化；
  `fixedpro-q1-A-C1-opt-mgmt-20261108.py` 出场管理；`fixedpro-q1-A-C1-opt-pro-sl-deepdive-20261108.py` 止损解剖；
  `fixedpro-q1-三轮结论汇总-build-20261108.py`、`fixedpro-q1-ULTRA-excel-build-20261108.py` 两份 Excel 构建脚本。
- 另附：`fixedpro-q1-A-C1-opt-20261108.py`（引擎源头）、`fixedpro-q1-A-C1-standalone-20261108.py`（A-C1 独立备份先例）。

## 验证（2026-11-08）
- 两个独立脚本各跑一遍，全部 headline 数字与目标一字不差，断言全过。
- 三份独立明细 CSV 与 ULTRA 原版明细逐笔比对：0 差异（size 列除外：独立版写真实手数 0.02/0.03，
  原版写 1.0/1.5 倍数，按 2026-11-08 计价口径铁律转换）。
- 数据只用 `data/XAUUSD_M5_fresh_20261108.csv`（32,964 根）；被污染的 1y/3m/ext CSV 未用、未复制。
- 未碰 live 引擎、模拟盘 state、TV、research 以外任何东西。

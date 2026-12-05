import type { ReactNode } from 'react';

interface HelpSectionProps {
  number: string;
  title: string;
  subtitle: string;
  children: ReactNode;
  open?: boolean;
}

function HelpSection({ number, title, subtitle, children, open = false }: HelpSectionProps) {
  return (
    <details className="card" open={open} style={{ padding: 0, overflow: 'hidden' }}>
      <summary
        style={{
          cursor: 'pointer',
          padding: '14px 16px',
          color: 'var(--text-strong)',
          fontWeight: 650,
        }}
      >
        <span className="badge badge-gold" style={{ marginRight: 9 }}>{number}</span>
        {title}
        <span className="muted" style={{ display: 'block', margin: '5px 0 0 29px', fontSize: 12, fontWeight: 400 }}>
          {subtitle}
        </span>
      </summary>
      <div
        style={{
          borderTop: '1px solid var(--border)',
          padding: '14px 16px 16px',
          lineHeight: 1.75,
          fontSize: 13,
        }}
      >
        {children}
      </div>
    </details>
  );
}

function HelpNote({ children, tone = 'gold' }: { children: ReactNode; tone?: 'gold' | 'red' }) {
  const alert = tone === 'red';
  return (
    <div
      role="note"
      style={{
        marginTop: 10,
        padding: '10px 12px',
        borderRadius: 8,
        border: `1px solid var(${alert ? '--red' : '--accent'})`,
        background: `var(${alert ? '--red-soft' : '--accent-soft'})`,
        color: alert ? 'var(--text-strong)' : 'var(--text)',
      }}
    >
      {children}
    </div>
  );
}

function Question({ title, children }: { title: string; children: ReactNode }) {
  return (
    <details style={{ borderTop: '1px solid var(--border)', padding: '10px 0' }}>
      <summary style={{ cursor: 'pointer', color: 'var(--text-strong)', fontWeight: 600 }}>
        {title}
      </summary>
      <div style={{ padding: '8px 0 0', lineHeight: 1.75 }}>{children}</div>
    </details>
  );
}

export default function Help() {
  return (
    <div className="page">
      <header className="card" style={{ borderColor: 'var(--accent)' }}>
        <div className="row" style={{ alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <h1 style={{ margin: 0 }}>使用说明</h1>
          <span className="badge badge-gold">新手指南</span>
          <span className="badge badge-green">默认 PAPER / DRY_RUN</span>
        </div>
        <p className="muted" style={{ margin: '8px 0 0', lineHeight: 1.7 }}>
          先用模拟盘熟悉信号、风控和交易流程。逐项展开查看；页面出现 MOCK 或演示标记时，代表当前内容不是实时账户或真实成交。
        </p>
      </header>

      <HelpSection number="01" title="快速上手：先跑模拟盘" subtitle="不用先登录 MT5，也不要一开始启用实盘。" open>
        <ol style={{ margin: 0, paddingLeft: 20 }}>
          <li>确认顶部模式显示 <strong>PAPER / DRY_RUN</strong>。内置模拟账户用于熟悉操作，不会向经纪商发送真实订单。</li>
          <li>先看「图表」和「信号」，留意行情来源与 MOCK 标记；再到「交易台」选择手动或半自动，查看模拟账户、持仓和待确认信号。</li>
          <li>练习开仓时从小手数开始，并填写止损；观察回执和持仓变化。也可以先只查看信号，不下单。</li>
          <li>「自动驾驶」可查看每轮信号、新闻、AI 与风控结果。后端未连接时，先确认页面是否标注 MOCK，不要把演示结果当作已执行交易。</li>
        </ol>
        <HelpNote>初次使用建议保持模拟模式，熟悉数据来源、订单参数和熔断提示后再评估后续操作。</HelpNote>
      </HelpSection>

      <HelpSection number="02" title="三种交易模式" subtitle="在「交易台」切换模式；无论哪种模式，订单都必须通过风控。">
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))', gap: 10 }}>
          <article className="card" style={{ padding: 12 }}>
            <div className="row" style={{ gap: 8, alignItems: 'center' }}><strong>全自动</strong><span className="badge">AUTO</span></div>
            <p style={{ margin: '8px 0 0' }}>策略产生信号后，依次经过新闻过滤、AI 阶段（如已配置）、风控，再由执行器处理。适合已充分验证并持续监控的流程。</p>
          </article>
          <article className="card" style={{ padding: 12 }}>
            <div className="row" style={{ gap: 8, alignItems: 'center' }}><strong>半自动</strong><span className="badge">SEMI</span></div>
            <p style={{ margin: '8px 0 0' }}>信号先出现在「待确认」列表，检查方向、手数和 SL/TP 后，由你点「同意开仓」才会提交；超时信号会作废。</p>
          </article>
          <article className="card" style={{ padding: 12 }}>
            <div className="row" style={{ gap: 8, alignItems: 'center' }}><strong>手动</strong><span className="badge">MANUAL</span></div>
            <p style={{ margin: '8px 0 0' }}>关闭策略自动开仓，只由你在交易台手动买入或卖出。手动订单同样要填硬止损并接受仓位、点差和日亏限制。</p>
          </article>
        </div>
      </HelpSection>

      <HelpSection number="03" title="AI 议会怎么裁决" subtitle="议会提供分析和裁决意见，风控仍拥有最终拦截权。">
        <p style={{ marginTop: 0 }}>
          在「智能体」页召开议会。各决策席根据行情、策略、新闻和风险信息分别表态，系统汇总加权共识，由总指挥给出执行方向或观望结论；风控官可一票否决。支持组提供补充意见，不参与最终投票。
        </p>
        <ul style={{ marginBottom: 0, paddingLeft: 20 }}>
          <li>看完整讨论记录、共识度和否决原因，不要只看最终标签。</li>
          <li>议会通过不等于订单必然成交：硬止损、手数、点差、新闻窗口等检查仍会拦截不合规订单。</li>
          <li>AI 全部不可用时，议会会弃权；系统状态应如实显示不可用或 MOCK，规则与风控路径仍按配置运行。</li>
        </ul>
      </HelpSection>

      <HelpSection number="04" title="策略总管与策略猎手" subtitle="一个跟踪策略表现，一个整理公开策略线索；是否采用由你决定。">
        <h3 style={{ marginTop: 0 }}>策略总管</h3>
        <p>在「策略」页查看成绩单、近期衰减和生命周期状态，点「立即巡检」更新建议。它会跟踪交易笔数、PF、回撤等指标；纸交易触发硬规则时可自动暂停并留痕，软信号只提供建议。启用、上新和退役的最终决定权在你。</p>
        <h3>策略猎手</h3>
        <p>在猎手面板添加公开来源链接或粘贴内容，按流程提取规则规格、送去编写，再记录自家回测和优化结果，最后查看采用、观察或淘汰建议。记录结果不会替你执行回测或自动部署。</p>
        <HelpNote>只使用公开且授权允许的来源并保留出处。外部文章或策略作者宣称的收益不能替代自家数据回测；采用候选策略前先核验规格、风险和模拟盘表现。</HelpNote>
      </HelpSection>

      <HelpSection number="05" title="MT5 登录步骤" subtitle="登录请求由 Windows VPS 上运行的 MT5 网关转发。">
        <ol style={{ margin: 0, paddingLeft: 20 }}>
          <li>在 Windows VPS 安装并运行 MT5 终端，确认该 VPS 上的网关服务可访问终端和网络。</li>
          <li>打开「设置」中的 MT5 登录面板，填写经纪商提供的准确服务器名称、账号和密码，点「登录 MT5」。</li>
          <li>等状态卡确认连接，并核对账号、服务器、余额和净值；断线时先检查 VPS 上终端与网关，再刷新或重连。</li>
        </ol>
        <div className="card" style={{ marginTop: 12, padding: 12 }}>
          <strong>主密码与投资者密码</strong>
          <p style={{ margin: '6px 0 0' }}><strong>主密码（交易密码）</strong>有交易权限；<strong>投资者密码（Investor Password）</strong>只读，可查看账户和持仓，不能下单。只读登录出现权限提示时不代表连接失败。</p>
        </div>
        <p className="muted" style={{ margin: '10px 0 0' }}>密码通过登录请求发送后会从页面输入框清空；不要把密码写进聊天、截图、代码或配置示例。登录 MT5 本身不会开启实盘。</p>
      </HelpSection>

      <HelpSection number="06" title="实盘开启：三项同时满足" subtitle="以下条件缺一不可；默认始终是模拟模式。">
        <ol style={{ margin: 0, paddingLeft: 20 }}>
          <li>后端运行环境明确设置 <code>GOLDQUANT_LIVE=1</code>。</li>
          <li>应用内实盘总开关已开启。</li>
          <li>本人在实盘启动流程中再次明确确认。</li>
        </ol>
        <HelpNote tone="red">任意一项未满足，系统应留在 PAPER / DRY_RUN。请先完成模拟盘验证并确认 MT5 账号、服务器、风险限额和运行状态；不要仅凭 AI 或策略建议开启实盘。</HelpNote>
      </HelpSection>

      <HelpSection number="07" title="安全铁律" subtitle="以下限制适用于自动、半自动和手动交易。">
        <ul style={{ margin: 0, paddingLeft: 20 }}>
          <li><strong>每笔订单必须带硬止损（SL）</strong>；缺少止损的订单会被拒绝。止盈（TP）按策略或个人计划填写。</li>
          <li><strong>单笔手数绝对上限为 0.03 手</strong>，默认手数更小；风险配置也可能设定更低的限制。</li>
          <li><strong>日亏达到 3% 默认阈值会触发熔断</strong>，停止继续开仓。不要通过反复重启或修改参数绕过熔断；先检查成交、净值和风险状态。</li>
          <li>AI 的意见不能绕过止损、手数上限、点差检查或熔断。遇到异常时先暂停自动交易并检查网关与持仓。</li>
        </ul>
      </HelpSection>

      <HelpSection number="08" title="常见问题" subtitle="AI、新闻日历与行情数据的来源说明。">
        <Question title="AI 未配置怎么办？">
          <p style={{ margin: 0 }}>检查 AI 面板的供应商状态。需要 AI 时，在后端运行环境配置相应供应商凭据并重启服务；不要把密钥填入前端或分享给他人。AI 未配置时议会会弃权，AI 分析不可用；仍可查看行情、使用规则功能和模拟盘，但不要把 MOCK 回答当成真实 AI 分析。</p>
        </Question>
        <Question title="新闻表怎么填？">
          <p style={{ margin: 0 }}>新闻过滤器读取由管理员维护的 JSON 事件列表，不会自动抓取财经日历。每条事件填写名称、币种、影响级别和 UTC 发布时间：</p>
          <pre style={{ overflowX: 'auto', padding: 10, borderRadius: 8, background: 'var(--surface-muted)', border: '1px solid var(--border)', fontSize: 12 }}><code>{`[
  {"name":"NFP","currency":"USD","impact":"high","time_utc":"YYYY-MM-DDTHH:MM:SSZ"}
]`}</code></pre>
          <p style={{ margin: 0 }}>按官方一手日历逐项核对后再填；UTC 时间使用 ISO 8601 格式。默认只拦截高影响事件，禁开单窗口默认是事件前 30 分钟、后 15 分钟。模板日期仅供参考，不能代替核实后的实际日程。</p>
        </Question>
        <Question title="行情和回测数据从哪来？">
          <p style={{ margin: 0 }}>连接正常时，实时 tick/K 线由后端行情接口和 MT5 网关提供，图表历史 K 线从后端读取；回测应使用可信的历史行情数据。后端不可达时，部分页面会以 MOCK 标记演示数据，跑马灯的部分品种也可能是参考值。先看数据来源标记和时间范围，再判断数据是否可用于交易决策。</p>
        </Question>
      </HelpSection>

      <p className="muted" style={{ textAlign: 'center', fontSize: 12, padding: '2px 8px 10px' }}>
        本页用于说明应用操作与默认安全设置，不构成投资建议。
      </p>
    </div>
  );
}

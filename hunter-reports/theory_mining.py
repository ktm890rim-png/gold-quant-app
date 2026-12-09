#!/usr/bin/env python3
"""价格行为与交易理论全谱挖掘: 思路级独立重写, H1, 云门/迟滞搭配。
数据无成交量(volume 全 0): Wyckoff 量价/市场轮廓/订单流均用价格与振幅代理并降级标注。
"""
import json, math
src=open('/home/hatch/workspace/gold-quant-app/hunter-reports/strategy_mining.py').read()
exec(src.split('# ---------- 策略信号')[0])  # load/ema/sma/atr/rsi/D/run/stats + MAIN/LONG

def cloud_gate(d,sig,hyst=0.0):
    out=[]
    for i,s in enumerate(sig):
        if s>0 and d.cloud_top[i] and d.C[i]>d.cloud_top[i]+hyst*(d.atr[i] or 0): out.append(1)
        elif s<0 and d.cloud_bot[i] and d.C[i]<d.cloud_bot[i]-hyst*(d.atr[i] or 0): out.append(-1)
        else: out.append(0)
    return out

def hold(d, events, bars=24):
    """events: dict i->dir; 持仓 bars 根或反向事件。"""
    sig=[0]*d.n; cur=0; left=0
    for i in range(d.n):
        if i in events: cur=events[i]; left=bars
        sig[i]=cur if left>0 else 0
        if left>0: left-=1
    return sig

def swings(d,k=3):
    """确认滞后 k 的摆动点: 返回 (确认bar, 极值bar, price, type)"""
    out=[]
    for i in range(k,d.n-k):
        if d.H[i]==max(d.H[i-k:i+k+1]) and d.H[i]>max(d.H[i-k:i]+d.H[i+1:i+k+1]): out.append((i+k,i,d.H[i],1))
        if d.L[i]==min(d.L[i-k:i+k+1]) and d.L[i]<min(d.L[i-k:i]+d.L[i+1:i+k+1]): out.append((i+k,i,d.L[i],-1))
    return sorted(out)

def swing_series(d,k=3):
    """每根 bar 时已确认的最近摆动高/低价(无未来函数)"""
    sh=[None]*d.n; sl=[None]*d.n; ch=cl=None; ev={}
    for ci,ei,p,t in swings(d,k): ev.setdefault(ci,[]).append((p,t))
    for i in range(d.n):
        for p,t in ev.get(i,[]):
            if t>0: ch=p
            else: cl=p
        sh[i]=ch; sl[i]=cl
    return sh,sl

# ---------- 1 Wyckoff ----------
def s_wyckoff_spring(d,n=48):
    ev={}
    for i in range(n,d.n):
        rh=max(d.H[i-n:i]); rl=min(d.L[i-n:i]); rng=rh-rl
        if rng<=0: continue
        # Spring: 跌破区间下沿后收回区间内(无量确认, 降级)
        if d.L[i]<rl and d.C[i]>rl and d.C[i]<rl+0.5*rng: ev[i]=1
        elif d.H[i]>rh and d.C[i]<rh and d.C[i]>rh-0.5*rng: ev[i]=-1  # Upthrust
    return hold(d,ev,36)
def s_wyckoff_sos(d,n=48):
    sig=[0]*d.n; trend=0
    for i in range(n,d.n):
        rh=max(d.H[i-n:i]); rl=min(d.L[i-n:i])
        if d.C[i]>rh: trend=1   # SOS 强势信号突破吸筹区
        elif d.C[i]<rl: trend=-1 # SOW
        sig[i]=trend
    return sig

# ---------- 2 道氏 ----------
def s_dow_structure(d):
    sh,sl=swing_series(d,3); sig=[0]*d.n; trend=0; ph=pl=None
    for i in range(d.n):
        if sh[i] and sl[i]:
            if ph and pl:
                if sh[i]>ph and sl[i]>pl: trend=1
                elif sh[i]<ph and sl[i]<pl: trend=-1
            ph,pl=sh[i],sl[i]
        sig[i]=trend
    return sig
def s_dow_breakout(d):
    sh,sl=swing_series(d,3); sig=[0]*d.n; trend=0
    for i in range(d.n):
        if sh[i] and d.C[i]>sh[i]: trend=1
        elif sl[i] and d.C[i]<sl[i]: trend=-1
        sig[i]=trend
    return sig

# ---------- 3 艾略特(可量化部分) ----------
def s_elliott_impulse(d):
    """推动浪代理: 强动量腿后 38.2-61.8% 回撤再启动(3浪/5浪顺势), 非主观数浪。"""
    e=ema(d.C,50); ev={}
    for i in range(60,d.n):
        hh=max(d.H[i-49:i+1]); ll=min(d.L[i-49:i+1]); rng=hh-ll
        mom=d.C[i-10]-d.C[i-40]
        if mom>0 and d.C[i]>e[i] and hh-0.618*rng<=d.C[i]<=hh-0.382*rng and d.C[i]>d.C[i-1]: ev[i]=1
        elif mom<0 and d.C[i]<e[i] and ll+0.382*rng<=d.C[i]<=ll+0.618*rng and d.C[i]<d.C[i-1]: ev[i]=-1
    return hold(d,ev,36)
def s_elliott_extension_fade(d):
    """1.618 斐波扩展位衰竭反打(5浪末端代理)。"""
    ev={}
    for i in range(60,d.n):
        hh=max(d.H[i-59:i]); ll=min(d.L[i-59:i]); rng=hh-ll
        if d.C[i]>ll+1.618*rng and d.C[i]<d.O[i]: ev[i]=-1
        elif d.C[i]<hh-1.618*rng and d.C[i]>d.O[i]: ev[i]=1
    return hold(d,ev,24)

# ---------- 4 ICT/SMC ----------
def s_ict_sweep(d,n=24):
    ev={}
    for i in range(n,d.n):
        rh=max(d.H[i-n:i]); rl=min(d.L[i-n:i])
        if d.L[i]<rl and d.C[i]>rl: ev[i]=1      # 扫卖方流动性后收回
        elif d.H[i]>rh and d.C[i]<rh: ev[i]=-1   # 扫买方流动性
    return hold(d,ev,24)
def s_ict_orderblock(d):
    """订单块回踩: 强位移前最后一根反向K为OB, 回踩OB区顺势。"""
    ev={}; ob_bull=ob_bear=None
    for i in range(3,d.n):
        a=d.atr[i] or 1
        if d.C[i]-d.C[i-3]>2*a:  # 上行位移
            for j in range(i-3,i):
                if d.C[j]<d.O[j]: ob_bull=(d.L[j],d.H[j])
        if d.C[i-3]-d.C[i]>2*a:
            for j in range(i-3,i):
                if d.C[j]>d.O[j]: ob_bear=(d.L[j],d.H[j])
        if ob_bull and ob_bull[0]<=d.L[i]<=ob_bull[1] and d.C[i]>d.O[i]: ev[i]=1
        elif ob_bear and ob_bear[0]<=d.H[i]<=ob_bear[1] and d.C[i]<d.O[i]: ev[i]=-1
    return hold(d,ev,24)
def s_ict_fvg_retest(d):
    ev={}; gaps=[]
    for i in range(2,d.n):
        if d.L[i]>d.H[i-2]: gaps.append((1,d.H[i-2],d.L[i],i))
        if d.H[i]<d.L[i-2]: gaps.append((-1,d.H[i],d.L[i-2],i))
        gaps=[g for g in gaps if i-g[3]<=48]
        for dirn,lo,hi,gi in gaps:
            if dirn>0 and lo<=d.L[i]<=hi and d.C[i]>d.O[i] and i>gi: ev[i]=1
            if dirn<0 and lo<=d.H[i]<=hi and d.C[i]<d.O[i] and i>gi: ev[i]=-1
    return hold(d,ev,24)
def s_ict_mss(d):
    """市场结构转变: 扫荡后反向突破最近摆动点。"""
    sh,sl=swing_series(d,2); ev={}; swept=0; swept_i=-99
    for i in range(24,d.n):
        rh=max(d.H[i-24:i]); rl=min(d.L[i-24:i])
        if d.L[i]<rl and d.C[i]>rl: swept,swept_i=1,i
        elif d.H[i]>rh and d.C[i]<rh: swept,swept_i=-1,i
        if swept>0 and i-swept_i<=12 and sh[i] and d.C[i]>sh[i]: ev[i]=1; swept=0
        elif swept<0 and i-swept_i<=12 and sl[i] and d.C[i]<sl[i]: ev[i]=-1; swept=0
    return hold(d,ev,36)
def s_ict_killzone(d):
    """Kill Zone: 伦敦(07-10UTC)/纽约(12-15UTC) 时段内突破前4h区间。"""
    sig=[0]*d.n; trend=0
    for i in range(4,d.n):
        h=d.t[i].hour
        if h in (7,8,9,12,13,14):
            rh=max(d.H[i-4:i]); rl=min(d.L[i-4:i])
            if d.C[i]>rh: trend=1
            elif d.C[i]<rl: trend=-1
        sig[i]=trend
    return sig

# ---------- 5 蜡烛图 ----------
def body(d,i): return abs(d.C[i]-d.O[i])
def rng(d,i): return max(d.H[i]-d.L[i],1e-9)
def s_candle_engulf(d):
    ev={}
    for i in range(1,d.n):
        if d.C[i-1]<d.O[i-1] and d.C[i]>d.O[i] and d.C[i]>=d.O[i-1] and d.O[i]<=d.C[i-1]: ev[i]=1
        elif d.C[i-1]>d.O[i-1] and d.C[i]<d.O[i] and d.C[i]<=d.O[i-1] and d.O[i]>=d.C[i-1]: ev[i]=-1
    return hold(d,ev,12)
def s_candle_hammer(d):
    ev={}
    for i in range(10,d.n):
        up=d.H[i]-max(d.O[i],d.C[i]); lo=min(d.O[i],d.C[i])-d.L[i]; b=body(d,i)
        down=d.C[i]<min(d.C[i-10:i-1]) if i>10 else False
        up_tr=d.C[i]>max(d.C[i-10:i-1]) if i>10 else False
        if lo>2*b and up<0.3*rng(d,i) and down: ev[i]=1        # 锤子(低位)
        elif up>2*b and lo<0.3*rng(d,i) and up_tr: ev[i]=-1    # 上吊/流星(高位)
    return hold(d,ev,12)
def s_candle_star(d):
    ev={}
    for i in range(2,d.n):
        b0,b1,b2=body(d,i-2),body(d,i-1),body(d,i)
        if d.C[i-2]<d.O[i-2] and b1<0.4*b0 and d.C[i]>d.O[i] and d.C[i]>(d.O[i-2]+d.C[i-2])/2: ev[i]=1
        elif d.C[i-2]>d.O[i-2] and b1<0.4*b0 and d.C[i]<d.O[i] and d.C[i]<(d.O[i-2]+d.C[i-2])/2: ev[i]=-1
    return hold(d,ev,12)
def s_candle_doji(d):
    ev={}
    for i in range(10,d.n):
        if body(d,i)<0.1*rng(d,i):
            if d.C[i]<=min(d.C[i-10:i]): ev[i]=1
            elif d.C[i]>=max(d.C[i-10:i]): ev[i]=-1
    return hold(d,ev,12)
def s_candle_soldiers(d):
    ev={}
    for i in range(2,d.n):
        if all(d.C[i-j]>d.O[i-j] for j in range(3)) and d.C[i]>d.C[i-1]>d.C[i-2]: ev[i]=1
        elif all(d.C[i-j]<d.O[i-j] for j in range(3)) and d.C[i]<d.C[i-1]<d.C[i-2]: ev[i]=-1
    return hold(d,ev,12)

# ---------- 6 谐波 ----------
def pivots_seq(d,k=3):
    pts=[]
    for ci,ei,p,t in swings(d,k):
        if pts and pts[-1][2]==t:
            if (t>0 and p>pts[-1][1]) or (t<0 and p<pts[-1][1]): pts[-1]=(ci,p,t)
        else: pts.append((ci,p,t))
    return pts
def s_harmonic_abcd(d):
    pts=pivots_seq(d); ev={}
    for j in range(3,len(pts)):
        (c0,a,_),(c1,b,_),(c2,c,_),(c3,dd,t)=pts[j-3:j+1]
        ab=abs(b-a); bc=abs(c-b); cd=abs(dd-c)
        if ab<=0: continue
        if 0.382<=bc/ab<=0.886 and 1.13<=cd/max(bc,1e-9)<=1.618:
            ev[c3]=-t  # D点反转: D为高点做空/低点做多
    return hold(d,ev,36)
def s_harmonic_xabcd(d):
    """Gartley/Bat/Butterfly 合并: B在XA的0.382-0.786, D在XA的0.786-1.272 PRZ反转。"""
    pts=pivots_seq(d); ev={}
    for j in range(4,len(pts)):
        (c0,x,_),(c1,a,_),(c2,b,_),(c3,c,_),(c4,dd,t)=pts[j-4:j+1]
        xa=abs(a-x)
        if xa<=0: continue
        rb=abs(b-a)/xa; rd=abs(dd-x)/xa
        if 0.382<=rb<=0.786 and 0.786<=rd<=1.272:
            ev[c4]=-t
    return hold(d,ev,36)

# ---------- 7 市场轮廓(无量, 振幅加权近似) ----------
def profile(d,i,n=120,bins=24):
    lo=min(d.L[i-n:i]); hi=max(d.H[i-n:i])
    if hi<=lo: return None
    w=[0.0]*bins; step=(hi-lo)/bins
    for j in range(i-n,i):
        # 以K线振幅为权重代理(真实成交量缺失, 降级)
        mid=(d.H[j]+d.L[j])/2; idx=min(bins-1,int((mid-lo)/step)); w[idx]+=d.H[j]-d.L[j]
    poc=max(range(bins),key=lambda x:w[x]); total=sum(w); acc=w[poc]; a=b=poc
    while acc<0.7*total and (a>0 or b<bins-1):
        if b<bins-1 and (a==0 or w[b+1]>=w[a-1]): b+=1; acc+=w[b]
        else: a-=1; acc+=w[a]
    return lo+poc*step+step/2, lo+a*step, lo+(b+1)*step  # POC, VAL, VAH
def s_profile_breakout(d):
    sig=[0]*d.n; trend=0
    for i in range(120,d.n):
        if i%4: sig[i]=trend; continue
        p=profile(d,i)
        if p:
            poc,val,vah=p
            if d.C[i]>vah: trend=1
            elif d.C[i]<val: trend=-1
        sig[i]=trend
    return sig
def s_profile_poc_reject(d):
    ev={}
    for i in range(120,d.n,4):
        p=profile(d,i)
        if not p: continue
        poc,val,vah=p; a=d.atr[i] or 1
        if abs(d.L[i]-poc)<0.3*a and d.C[i]>poc and d.C[i]>d.O[i]: ev[i]=1
        elif abs(d.H[i]-poc)<0.3*a and d.C[i]<poc and d.C[i]<d.O[i]: ev[i]=-1
    return hold(d,ev,24)

# ---------- 8 江恩 ----------
def s_gann_angle(d,n=60):
    """1x1角度线代理: 锚点极值 + 每根1倍平均ATR斜率, 价格在角度线上方多头。"""
    sig=[0]*d.n; trend=0
    for i in range(n,d.n):
        a=d.atr[i] or 1
        seg_lo=min(range(i-n,i),key=lambda j:d.L[j]); seg_hi=max(range(i-n,i),key=lambda j:d.H[j])
        up_line=d.L[seg_lo]+(i-seg_lo)*0.25*a   # 斜率缩放至H1尺度
        dn_line=d.H[seg_hi]-(i-seg_hi)*0.25*a
        if d.C[i]>up_line and seg_lo>seg_hi: trend=1
        elif d.C[i]<dn_line and seg_hi>seg_lo: trend=-1
        sig[i]=trend
    return sig
def s_gann_time(d):
    """时间周期代理: 90/180根周期转折窗内顺动量方向(弱先验, 如实验证)。"""
    sig=[0]*d.n; trend=0
    for i in range(90,d.n):
        if i%90<5:
            trend=1 if d.C[i]>d.C[i-20] else -1
        sig[i]=trend
    return sig

# ---------- 9 订单流思想(代理) ----------
def delta_proxy(d,i):
    # K线方向×振幅作Delta代理(无tick量, 降级)
    return (1 if d.C[i]>=d.O[i] else -1)*(d.H[i]-d.L[i])
def s_orderflow_delta(d,n=20):
    sig=[0]*d.n; trend=0
    for i in range(n,d.n):
        cum=sum(delta_proxy(d,j) for j in range(i-n+1,i+1))
        if cum>0 and d.C[i]>d.C[i-n]: trend=1
        elif cum<0 and d.C[i]<d.C[i-n]: trend=-1
        sig[i]=trend
    return sig
def s_orderflow_absorption(d):
    """吸收/衰竭: 极值区大振幅小实体+长影, 反打。"""
    ev={}
    for i in range(24,d.n):
        a=d.atr[i] or 1; r=rng(d,i); b=body(d,i)
        if r>1.5*a and b<0.3*r:
            if d.L[i]<=min(d.L[i-24:i]) and (min(d.O[i],d.C[i])-d.L[i])>0.5*r: ev[i]=1
            elif d.H[i]>=max(d.H[i-24:i]) and (d.H[i]-max(d.O[i],d.C[i]))>0.5*r: ev[i]=-1
    return hold(d,ev,18)

# ---------- 10 经典形态学 ----------
def s_pattern_double(d):
    pts=pivots_seq(d); ev={}
    for j in range(2,len(pts)):
        (c0,p0,t0),(c1,p1,_),(c2,p2,t2)=pts[j-2:j+1]
        if t0!=t2: continue
        tol=0.003*p0
        if abs(p0-p2)<=tol:
            ev[c2]=-t0  # 双顶做空/双底做多(颈线确认简化为第二极值确认后)
    return hold(d,ev,36)
def s_pattern_hs(d):
    pts=pivots_seq(d); ev={}
    for j in range(4,len(pts)):
        seg=pts[j-4:j+1]; ps=[p for _,p,_ in seg]; ts=[t for *_,t in seg]
        if ts==[1,-1,1,-1,1] and ps[2]>ps[0] and ps[2]>ps[4] and abs(ps[0]-ps[4])<0.01*ps[2]:
            ev[seg[4][0]]=-1
        if ts==[-1,1,-1,1,-1] and ps[2]<ps[0] and ps[2]<ps[4] and abs(ps[0]-ps[4])<0.01*ps[2]:
            ev[seg[4][0]]=1
    return hold(d,ev,36)
def s_pattern_triangle(d,n=48):
    sig=[0]*d.n; trend=0
    for i in range(n,d.n):
        h1=max(d.H[i-n:i-n//2]); h2=max(d.H[i-n//2:i]); l1=min(d.L[i-n:i-n//2]); l2=min(d.L[i-n//2:i])
        compress=(h2-l2)<0.7*(h1-l1)
        if compress and d.C[i]>h2: trend=1
        elif compress and d.C[i]<l2: trend=-1
        sig[i]=trend
    return sig
def s_pattern_flag(d):
    ev={}
    for i in range(30,d.n):
        pole=d.C[i-10]-d.C[i-30]; a=d.atr[i] or 1
        flag_rng=max(d.H[i-10:i])-min(d.L[i-10:i])
        if pole>3*a and flag_rng<0.5*pole and d.C[i]>max(d.H[i-10:i]): ev[i]=1
        elif pole<-3*a and flag_rng<0.5*-pole and d.C[i]<min(d.L[i-10:i]): ev[i]=-1
    return hold(d,ev,36)
def s_pattern_wedge(d):
    pts=pivots_seq(d); ev={}
    for j in range(4,len(pts)):
        seg=pts[j-4:j+1]; ps=[p for _,p,_ in seg]
        highs=[ps[0],ps[2],ps[4]]; lows=[ps[1],ps[3]]
        if seg[0][2]>0 and highs[0]<highs[1]<highs[2] and lows[0]<lows[1] and (highs[2]-highs[1])<(highs[1]-highs[0]):
            ev[seg[4][0]]=-1  # 上升楔形反转
        if seg[0][2]<0 and highs[0]>highs[1] and lows[0]>lows[1]>lows[2] if len(lows)>2 else False:
            pass
        lows3=[ps[0],ps[2],ps[4]]; highs2=[ps[1],ps[3]]
        if seg[0][2]<0 and lows3[0]>lows3[1]>lows3[2] and highs2[0]>highs2[1] and (lows3[1]-lows3[2])<(lows3[0]-lows3[1]):
            ev[seg[4][0]]=1   # 下降楔形反转
    return hold(d,ev,36)
def s_pattern_cup(d,n=120):
    sig=[0]*d.n; trend=0
    for i in range(n,d.n):
        left=max(d.H[i-n:i-n//2]); right=max(d.H[i-n//2:i]); bottom=min(d.L[i-n:i])
        rim=(left+right)/2
        if abs(left-right)<0.01*rim and rim-bottom>0.02*rim and d.C[i]>rim: trend=1
        elif d.C[i]<bottom: trend=-1
        sig[i]=trend
    return sig

STRATS=[
 ('wyckoff_spring','wyckoff','Wyckoff Spring/Upthrust 区间扫损收回(无量降级)',s_wyckoff_spring),
 ('wyckoff_sos','wyckoff','Wyckoff SOS/SOW 区间突破',s_wyckoff_sos),
 ('dow_structure','dow','道氏 HH/HL 结构趋势',s_dow_structure),
 ('dow_breakout','dow','道氏摆动高低点突破确认',s_dow_breakout),
 ('elliott_impulse','elliott','艾略特推动浪回撤再启动(代理)',s_elliott_impulse),
 ('elliott_ext_fade','elliott','艾略特1.618扩展衰竭反打(代理)',s_elliott_extension_fade),
 ('ict_sweep','ict_smc','ICT 流动性扫荡反转',s_ict_sweep),
 ('ict_orderblock','ict_smc','ICT 订单块回踩',s_ict_orderblock),
 ('ict_fvg_retest','ict_smc','ICT FVG 回补入场',s_ict_fvg_retest),
 ('ict_mss','ict_smc','ICT 市场结构转变MSS',s_ict_mss),
 ('ict_killzone','ict_smc','ICT Kill Zone 时段突破',s_ict_killzone),
 ('candle_engulf','candlestick','酒田吞没形态',s_candle_engulf),
 ('candle_hammer','candlestick','锤子/上吊流星',s_candle_hammer),
 ('candle_star','candlestick','晨星/黄昏星',s_candle_star),
 ('candle_doji','candlestick','十字星极值反转',s_candle_doji),
 ('candle_soldiers','candlestick','三兵/三鸦',s_candle_soldiers),
 ('harmonic_abcd','harmonic','谐波 ABCD PRZ反转',s_harmonic_abcd),
 ('harmonic_xabcd','harmonic','谐波 Gartley/Bat/Butterfly PRZ反转',s_harmonic_xabcd),
 ('profile_breakout','market_profile','市场轮廓价值区突破(振幅加权代理)',s_profile_breakout),
 ('profile_poc','market_profile','POC 磁吸拒绝(代理)',s_profile_poc_reject),
 ('gann_angle','gann','江恩1x1角度线代理',s_gann_angle),
 ('gann_time','gann','江恩时间周期窗代理',s_gann_time),
 ('orderflow_delta','order_flow','订单流Delta代理方向',s_orderflow_delta),
 ('orderflow_absorb','order_flow','吸收/衰竭反打(代理)',s_orderflow_absorption),
 ('pattern_double','classic_pattern','双顶/双底',s_pattern_double),
 ('pattern_hs','classic_pattern','头肩顶/底',s_pattern_hs),
 ('pattern_triangle','classic_pattern','三角收敛突破',s_pattern_triangle),
 ('pattern_flag','classic_pattern','旗形延续突破',s_pattern_flag),
 ('pattern_wedge','classic_pattern','楔形反转',s_pattern_wedge),
 ('pattern_cup','classic_pattern','杯柄突破',s_pattern_cup),
]

results=[]; dm,dl=D(MAIN),D(LONG)
for sid,fam,desc,fn in STRATS:
    variants={}
    for name,transform in [('base',lambda d,s:s),('cloud',lambda d,s:cloud_gate(d,s)),
                           ('cloud+hyst0.5',lambda d,s:cloud_gate(d,s,0.5))]:
        variants[name]={
          'main':stats(run(dm,transform(dm,fn(dm))),int(dm.n*0.7)),
          'long':stats(run(dl,transform(dl,fn(dl))),int(dl.n*0.7)),
        }
    passed=[(v['long']['pf'],k) for k,v in variants.items()
            if v['long'].get('is',{}).get('pf',0)>=1.0 and v['long']['pf']>=1.1 and v['long']['trades']>=30]
    best=max(passed)[1] if passed else None
    results.append(dict(id=sid,family=fam,desc=desc,variants=variants,best=best,
                        verdict='过门' if best else '淘汰'))
    b=variants[best] if best else variants['base']
    print(f"{sid:20s} {fam:16s} best={best or 'NONE':14s} mainPF={b['main']['pf']} longPF={b['long']['pf']} longIS={b['long']['is']['pf']} longOOS={b['long']['oos']['pf']} tradesL={b['long']['trades']}")
json.dump(results,open('/tmp/theory_raw.json','w'),ensure_ascii=False,indent=1)
print('main bars',dm.n,'long bars',dl.n,'passed',sum(1 for r in results if r['best']),'/',len(results))

"""Account check-up: which rule each strategy gets, and what in the sheet would make it go wrong.

Pure functions so the screen and the tests share them. Levels: '문제' (orders or judgments
will be wrong), '확인' (worth a look), '정상'.
"""
import json
import math
import pandas as pd
from streamlit_app import rules
from streamlit_app.manual import GOLD_TICKER

ROLES=['','현금','필터','레버리지']  # the only role values the rules read


def params_of(strategies,code):
    if strategies is None or strategies.empty or code not in set(strategies.code):return {}
    try:p=json.loads(strategies.set_index('code').loc[code,'params_json'] or '{}')
    except (TypeError,ValueError):p={}
    return p if isinstance(p,dict) else {}


def describe(code,params):
    """The rule rules.evaluate applies to this strategy code, in one plain sentence."""
    p=params or {}
    if code=='GSM':
        top=int(p.get('top',1));return f'10개월 평균선 위 후보 중 12개월 수익률 {"1위" if top==1 else f"상위 {top}개"}에 80%, 현금 20% (모두 아래면 현금 100%)'
    if code=='DAA':return '카나리아가 모두 좋으면 공격 자산 상위 종목, 아니면 방어 자산으로 (DAA)'
    if code=='LAA':return '6자산 고정 비중, 나스닥·유로만 10개월 평균선 아래면 현금. 분기 말에 비중 복원'
    if code=='SSO':return 'SSO 70 / 현금 30. SPY가 52주 고점보다 -15%·-20% 내리면 단계적으로 더 삼'
    if code=='ISA':
        if p.get('mode')=='trend':return f'{p.get("signal","QQQ")}가 10개월 평균선 위면 레버리지 100%, 아래면 현금'
        return '현금 대기. QQQ가 52주 고점보다 -10/-15/-20% 내리면 단계적으로 레버리지 매수'
    if code in ('KSP','EM') and p.get('mode')=='kr_half':return f'국내 주식 {p.get("kr_share",50):g}% + S&P500. KODEX 200이 10개월 평균선 아래면 국내 몫 절반을 현금'
    if code=='KSP':return '지금은 보유만 · 2027 전략 템플릿을 적용하면 국내 주식 50% 절반 필터 + S&P500'
    if code=='EM':
        if 'max_pct' in p:return f'매년 {p.get("month",12)}월, 한 종목이 계좌의 {p["max_pct"]:g}%를 넘으면 넘는 만큼 줄임'
    return '규칙 없음 · 보유만 (월말 리밸런싱에 나오지 않음)'


def judged(code,params):
    p=params or {}
    if code=='KSP':return p.get('mode')=='kr_half'
    return code in rules.ORDER and not (code=='EM' and 'max_pct' not in p and p.get('mode')!='kr_half')


def check(holdings,strategies=None,view=None,gap_pct=5.):
    """One row per strategy: code, account, rule sentence, status, and the list of findings."""
    out=[]
    accounts=holdings.groupby('account').strategy.unique()
    for code,sub in holdings.groupby('strategy',sort=False):
        p=params_of(strategies,code);issues=[]
        total=float(sub.target_pct.sum())
        # Each finding: (level, short title with the number, one plain sentence of what to do).
        if not math.isclose(total,100,abs_tol=.01):issues.append(('문제',f'목표 합계가 {total:g}%예요','100%가 되어야 판정과 주문 수량이 맞아요'))
        odd=sorted({r for r in sub.role if r not in ROLES})
        if odd:issues.append(('확인','역할 칸에 판정에 안 쓰는 값이 있어요',', '.join(f'「{r}」' for r in odd)+' → 비우거나 현금·필터·레버리지 중에서 고르세요'))
        for r in sub.itertuples():
            t=str(r.ticker)
            if t.isdigit() and (len(t)!=6 or r.market!='KR'):issues.append(('문제',f'{r.name} 종목코드 형식이 달라요',f'국내 종목은 6자리 숫자 + 시장 KR이어야 해요(지금 {t}, {r.market})'))
            if t=='GC=F':issues.append(('문제','금 현물이 온스 기준 행이에요',f'「금 현물(g)」 행({GOLD_TICKER})으로 바꿔 주세요'))
        if strategies is not None and not strategies.empty and code not in set(strategies.code):issues.append(('확인','전략표에 이 코드가 없어요','2026 기본 규칙으로 판정해요'))
        others=[c for c in accounts.get(sub.account.iloc[0],[]) if c!=code]
        if others:issues.append(('확인','같은 계좌 이름을 쓰는 전략이 있어요',f'「{sub.account.iloc[0]}」: {", ".join(others)}'))
        if view is not None:
            v=view[view.strategy.eq(code)]
            missing=v.loc[v.value.isna(),'name'].tolist()
            if missing:issues.append(('문제','가격을 못 불러온 종목이 있어요',', '.join(missing)+' · 평가액과 판정에서 빠져요'))
            elif not v.empty and math.isclose(total,100,abs_tol=.01):
                gaps=(v.weight-v.target_pct).abs()
                if gaps.max()>gap_pct:
                    worst=v.loc[gaps.idxmax()]
                    issues.append(('확인',f'목표와 실제 차이가 {gaps.max():.0f}%p 넘어요',f'{worst["name"]} 목표 {worst.target_pct:g}% · 실제 {worst.weight:.1f}%'))
        status='문제' if any(i[0]=='문제' for i in issues) else '확인' if issues else '정상'
        out.append(dict(code=code,account=sub.account.iloc[0],rule=describe(code,p),judged=judged(code,p),status=status,issues=issues))
    order={'문제':0,'확인':1,'정상':2}
    return sorted(out,key=lambda r:order[r['status']])


def short_title(code,params):
    """A few words for the strategy card title (design 2.0); the full rule sits under it."""
    p=params or {}
    if code=='GSM':return '좋은 것 하나에 80%' if int(p.get('top',1))==1 else f'좋은 것 {int(p["top"])}개에 80%'
    if code=='DAA':return '카나리아로 공격·방어 전환'
    if code=='LAA':return '6자산 고정 + 필터 2개'
    if code=='ISA':return '추세 좋을 때만 2배' if p.get('mode')=='trend' else '떨어질 때 나눠 사기'
    if code=='SSO':return 'SSO 70 + 하락 때 더 사기'
    if code=='KSP':return '국내 반 · 미국 반' if p.get('mode')=='kr_half' else '국내 반 · 미국 반 (2027부터)'
    if code=='EM' and ('max_pct' in p or p.get('mode')=='kr_half'):return '한 종목 상한 점검'
    if code=='GOLD':return '금 현물 보유'
    if code in ('CASH','RESERVE'):return '생활 안정용 현금'
    return '보유만'

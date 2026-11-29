"""Account check-up: which rule each strategy gets, and what in the sheet would make it go wrong.

Pure functions so the screen and the tests share them. Levels: '문제' (orders or judgments
will be wrong), '확인' (worth a look), '정상'.
"""
import json
import math
import pandas as pd
from streamlit_app import rules
from streamlit_app.manual import GOLD_TICKER

ROLES=['','현금','필터','레버리지']  # 2026 role values (kept for old sheets)
# Role dropdown per kind of rule (user decision 2026-11-29): the role says why the rule buys or sells a holding.
ROLE_OPTIONS={'GSM':['후보','현금 대기'],'LAA':['고정','필터','현금'],'DAA':['공격','방어','공격·방어','현금 대기','정리'],
              'LADDER':['레버리지','현금 대기'],'KR_HALF':['국내 주식','S&P500','현금'],'HOLD':['보유','현금']}
# Every judged rule also takes 보유 (left alone) and 현금 대용 (counted as its cash) (user decision 2026-11-29).
for _k in ('GSM','LAA','DAA','LADDER','KR_HALF'):ROLE_OPTIONS[_k]+=['보유','현금 대용']
ROLE_HELP={'후보':'평균선 위 후보 중 12개월 수익률 상위에 80%','현금 대기':'남는 몫이나 대피한 돈을 두는 곳',
           '고정':'분기 말에 고정 비중으로 복원','필터':'평균선 아래면 그 몫을 현금으로','현금':'다른 종목에서 빠진 몫을 받음',
           '공격':'시장이 좋으면 점수 상위 종목에 나눠 담음','방어':'위험 신호가 켜지면 옮겨 가는 곳','공격·방어':'공격 후보이면서 방어 자산',
           '레버리지':'하락·추세에 따라 사고파는 종목','국내 주식':'계좌의 절반, 시장 약세면 그 절반을 현금으로','S&P500':'계좌의 나머지 절반',
           '보유':'규칙과 상관없이 들고 있음 · 사고팔지 않음','현금 대용':'현금 몫으로 셈 · 현금이 모자라면 팔고 새로 사지는 않음','정리':'전략 목록에서 빠져서 팔 종목'}
# Strategies whose rule reads the sheet's target column (LAA restores its fixed weights at quarter end).
# Everywhere else the column only holds what the app wrote when you confirmed a month (step 2), so nobody edits it.
TARGET_CODES={'LAA'}


def uses_target(code):return str(code) in TARGET_CODES


def role_kind(code,params):
    p=params or {}
    if code in ('GSM','LAA','DAA'):return code
    if code in ('SSO','ISA'):return 'LADDER'
    if code=='KSP' or (code=='EM' and p.get('mode')=='kr_half'):return 'KR_HALF'
    return 'HOLD'


def suggest_role(kind,ticker,name,role,params):
    """The stored role when it is one of this rule's roles, else the role the rule gives this holding today."""
    if role in ROLE_OPTIONS[kind]:return role
    p=params or {};t=str(ticker).upper();is_cash=t=='CASH' or t==str(p.get('cash','CASH')).upper()
    if kind=='GSM':return '현금 대기' if is_cash else '후보'
    if kind=='LAA':return '현금' if t=='CASH' else '필터' if role=='필터' or any(w in str(name).upper() for w in rules.LAA_FILTER_WORDS) else '고정'
    if kind=='DAA':
        d={**rules.DAA_DEFAULT,**p};offense={str(x).upper() for x in d['offense']};defense=str(d['defense']).upper()
        if is_cash:return '현금 대기'
        if t in offense:return '공격·방어' if t==defense else '공격'
        return '방어' if t==defense else '정리'  # e.g. an LAA holding left over after the 2027 template
    if kind=='LADDER':return '현금 대기' if is_cash else '레버리지'
    if kind=='KR_HALF':
        spx=str({**rules.KR_HALF_DEFAULT,**p}['spx']).upper()
        return '현금' if is_cash else 'S&P500' if t==spx else '국내 주식'
    return '현금' if t=='CASH' else '보유'


def roles_for(sub,code,params):
    """{ticker: role} for one strategy, stored roles where valid, suggestions elsewhere."""
    kind=role_kind(code,params)
    return {r.ticker:suggest_role(kind,r.ticker,r.name,r.role,params) for r in sub.itertuples()}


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


def check(holdings,strategies=None,view=None):
    """One row per strategy: code, account, rule sentence, status, and the list of findings."""
    out=[]
    accounts=holdings.groupby('account').strategy.unique()
    for code,sub in holdings.groupby('strategy',sort=False):
        p=params_of(strategies,code);issues=[]
        total=float(sub.loc[~sub.role.eq('보유'),'target_pct'].sum())  # 보유 rows sit outside the rule
        # Each finding: (level, short title with the number, one plain sentence of what to do).
        if uses_target(code) and not math.isclose(total,100,abs_tol=.01):issues.append(('문제',f'고정 비중 합계가 {total:g}%예요','분기 말 복원에 쓰는 고정 비중이라 100%가 되어야 해요'))
        kind=role_kind(code,p);opts=ROLE_OPTIONS[kind]
        unset=[r for r in sub.itertuples() if r.role not in opts]
        if unset:
            x=unset[0];old=f'「{x.role}」' if x.role else '빈칸'
            issues.append(('확인','역할을 정해 주세요',f'{len(unset)}개 종목 · 예: {x.name} {old} → {suggest_role(kind,x.ticker,x.name,x.role,p)} · 「확인 ›」에서 저장하면 돼요'))
        roles=list(sub.role)
        if kind=='LADDER' and roles.count('레버리지')>1:issues.append(('문제','레버리지 종목이 여러 개예요','살 종목을 하나로 정할 수 없어요. 하나만 레버리지로 두세요'))
        if kind=='DAA' and roles.count('방어')+roles.count('공격·방어')>1:issues.append(('문제','방어 종목이 여러 개예요','방어(또는 공격·방어)는 하나만 두세요'))
        if kind=='KR_HALF' and roles.count('S&P500')>1:issues.append(('문제','S&P500 종목이 여러 개예요','S&P500은 하나만 두세요'))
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

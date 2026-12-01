from datetime import datetime
import re
from zoneinfo import ZoneInfo
from html import escape
from pathlib import Path
import hashlib
import hmac
import pandas as pd
import streamlit as st
import importlib
import sys
import streamlit_app as _package

# Streamlit Cloud reruns this file with the new code after a push, but can keep older copies of the
# streamlit_app/*.py modules in memory (seen 2026-11-28 with checkup, 2026-11-30 with the save check).
# Reload them, dependencies first, whenever their files differ from what was loaded.
_MODULES=['data','ledger','ui','tables','performance','manual','template','sheets_sync','orders','rules','checkup','home']
def _fresh_modules():
    folder=Path(__file__).with_name('streamlit_app')
    files={n:hashlib.sha256((folder/f'{n}.py').read_bytes()).hexdigest() for n in _MODULES}
    loaded=[n for n in _MODULES if 'streamlit_app.'+n in sys.modules]
    if loaded and getattr(_package,'_files',None)!=files:
        for n in _MODULES:
            if 'streamlit_app.'+n in sys.modules:importlib.reload(sys.modules['streamlit_app.'+n])
    _package._files=files
_fresh_modules()

from streamlit_app import manual as m
from streamlit_app import rules
from streamlit_app import checkup, home, performance, ui
import plotly.graph_objects as go
from streamlit_app.orders import apply_fill, plan_orders
from streamlit_app.data import DataError, load_default_holdings, load_default_strategies, normalize_strategies, to_csv_bytes
from streamlit_app.ledger import TABLES, empty_workspace, backup_bytes, restore_backup, parse_table
from streamlit_app.sheets_sync import SAVE_CHECK, load_workspace, save_workspace
from streamlit_app.template import apply_template, load_template, mapping_table

APP_VERSION='2.6.0 · 2026-12-01'
st.set_page_config(page_title='Rebalance · 자산배분',page_icon='◈',layout='wide')
st.markdown('<style>'+Path(__file__).with_name('streamlit_app').joinpath('theme.css').read_text()+'</style>',unsafe_allow_html=True)

def settings():
    try:return {k:str(st.secrets.get(k,'')) for k in ['SHEETS_WEBAPP_URL','SHEETS_SECRET','APP_PASSWORD']}
    except FileNotFoundError:return {}
remote=settings();connected=bool(remote.get('SHEETS_WEBAPP_URL'))
if connected:
    if len(remote.get('APP_PASSWORD',''))<12:st.error('APP_PASSWORD를 12자 이상 설정하세요.');st.stop()
    version=hashlib.sha256(remote['APP_PASSWORD'].encode()).hexdigest()
    if st.session_state.get('auth')!=version:
        st.title('자산배분 작업 공간')
        with st.form('login'):
            password=st.text_input('앱 비밀번호',type='password')
            if st.form_submit_button('열기'):
                if hmac.compare_digest(password.encode(),remote['APP_PASSWORD'].encode()):st.session_state.auth=version;st.rerun()
                else:st.error('비밀번호를 확인하세요.')
        st.stop()

def ws():return {k:st.session_state[k] for k in TABLES}
def install(data):
    for k,v in data.items():st.session_state[k]=v
    st.session_state.pop('valued',None);st.session_state.dirty=True
    st.session_state.revision=st.session_state.get('revision',0)+1

def saved_note(error):
    """What happened to Sheets after an edit, as a short sentence for the notice."""
    if error:return f' Sheets 저장 실패: {error}'
    return ' Sheets에 저장했습니다.' if connected and not st.session_state.demo else ''

def apply(data,message,save=True):
    """Install an edit and save it to Sheets right away (save=False when the user should check first)."""
    install(data);error=None
    if save:
        with st.spinner('Sheets에 저장하는 중…'):error=persist()
    elif connected:message+=' 확인한 뒤 사이드바의 「Sheets에 저장」을 누르세요.'
    st.session_state['notice_error' if error else 'notice']=message+(saved_note(error) if save else '');st.rerun()

if 'holdings' not in st.session_state:
    install(empty_workspace());st.session_state.holdings=load_default_holdings();st.session_state.strategies=normalize_strategies(load_default_strategies())
    st.session_state.demo=True;st.session_state.dirty=False
if connected and not st.session_state.get('loaded'):
    try:
        data,token=load_workspace(remote['SHEETS_WEBAPP_URL'],remote['SHEETS_SECRET'])
        if any(not x.empty for x in data.values()):install(data);st.session_state.demo=False
        st.session_state.token=token;st.session_state.loaded=True;st.session_state.dirty=False
    except DataError as e:st.error(str(e));st.button('원장 다시 읽기');st.stop()

@st.cache_data(ttl=900,show_spinner=False)
def prices(t,market,day,adjusted=False):
    return m.fetch_prices(t,market,day,adjusted=True) if adjusted else m.fetch_prices(t,market,day)
def find(query,market,mode):return m.search(query,market,mode)

def refresh(day):
    v,errors=m.valuation(st.session_state.holdings,day,prices)
    st.session_state.valued={'date':str(day),'view':v,'errors':errors,'loaded_at':datetime.now(ZoneInfo('Asia/Seoul'))}

def persist():
    """Save to Sheets when connected; returns an error message or None."""
    if not connected or st.session_state.demo:return None
    try:
        st.session_state.token=save_workspace(remote['SHEETS_WEBAPP_URL'],remote['SHEETS_SECRET'],ws(),st.session_state.token);st.session_state.dirty=False
        st.session_state.last_saved=datetime.now(ZoneInfo('Asia/Seoul'))
    except DataError as e:return str(e)

def snapshot_table(view,day,memo):
    if view.value.isna().any():raise DataError('모든 종가·환율 조회를 완료하세요')
    old=st.session_state.snapshots;same=old.date.astype(str).eq(str(day))
    revisions=pd.to_numeric(old.get('revision',pd.Series(1,index=old.index)),errors='coerce').fillna(1)
    revision=int(revisions[same].max())+1 if same.any() else 1
    new=pd.DataFrame(dict(date=str(day),saved_at=pd.Timestamp.now(tz='UTC').isoformat(),strategy=view.strategy,account=view.account,ticker=view.ticker,name=view.name,category=view.category,close=view.close,shares=view.shares,value=view.value,weight_pct=view.total_weight,target_pct=view.target_pct,strategy_version='manual',memo=memo,revision=revision,fx=view.fx,price_date=view.price_date,account_weight_pct=view.weight))
    return pd.concat([old,new],ignore_index=True)

def table(frame):
    """Read-only table; every numeric column gets thousands separators."""
    numeric=[c for c in frame.columns if pd.api.types.is_numeric_dtype(frame[c]) and not pd.api.types.is_bool_dtype(frame[c])]
    st.dataframe(frame,hide_index=True,use_container_width=True,column_config={c:st.column_config.NumberColumn(format='localized') for c in numeric})
def picker(key):
    market=st.selectbox('시장',['KR','US'],format_func=lambda x:'한국 · 원화' if x=='KR' else '미국 · 달러',key=key+'market')
    mode=st.radio('검색 방식',['티커','종목명'],horizontal=True,key=key+'mode')
    query=st.text_input('티커 또는 종목명 검색',placeholder='예: 360750, TIGER, QQQ',key=key+'query')
    cachekey=(query.strip(),market,mode)
    if st.button('종목 검색',key=key+'search'):
        try:
            with st.spinner('종목을 검색합니다…'):results=find(query,market,'ticker' if mode=='티커' else 'name') if query.strip() else []
            st.session_state[key+'hits']=(cachekey,results)
            st.session_state[key+'choice']=0 if results else -1
            if not results:st.info('검색 결과가 없습니다. 아래에서 티커와 종목명을 직접 입력하세요.')
        except DataError as e:st.error(str(e));st.session_state[key+'hits']=(cachekey,[])
        except Exception:st.error('검색 서비스에 연결하지 못했습니다. 아래에서 직접 입력하세요.');st.session_state[key+'hits']=(cachekey,[])
    saved=st.session_state.get(key+'hits');results=saved[1] if saved and saved[0]==cachekey else []
    choice=st.selectbox('검색 결과',list(range(len(results)))+[-1],format_func=lambda i:'티커 직접 입력' if i==-1 else f'{results[i]["ticker"]} · {results[i]["name"]}'+(' · 정보 미확인' if results[i].get('unverified') else ''),key=key+'choice')
    if choice!=-1:
        asset=results[choice]
        if asset['market']!=market:st.info('입력한 티커는 미국 종목입니다. 미국·달러 종목으로 등록합니다.' if asset['market']=='US' else '입력한 티커는 국내 종목입니다. 한국·원화 종목으로 등록합니다.')
        if asset.get('search_warning'):st.warning(asset['search_warning'])
        if asset.get('source')=='기본 종목 목록':st.caption('기본 종목 목록에서 선택했습니다. 현재 가격과 거래 가능 여부는 종가 조회로 확인하세요.')
        return asset
    ticker=st.text_input('티커',key=key+'ticker').strip().upper()
    name=st.text_input('종목명',key=key+'name')
    return {'ticker':ticker,'name':name,'market':market}

with st.sidebar:
    st.markdown('<div class="brand">◈ <b>Rebalance</b><small>PERSONAL ALLOCATION DESK</small></div>',unsafe_allow_html=True)
    today=datetime.now(ZoneInfo('Asia/Seoul')).date()
    day=st.date_input('종가 기준일',today,max_value=today)
    if st.button('종가 조회',type='primary',use_container_width=True):
        with st.spinner('종가·환율을 조회합니다…'):refresh(day)
    if st.session_state.demo:st.caption('DEMO · 설정에서 실제 전략과 자산을 입력하세요.')
    if st.session_state.dirty:st.caption('● 저장할 변경사항 있음')
    if connected and st.button('Sheets에 저장',disabled=st.session_state.demo,use_container_width=True):
        # Report on the main page: on phones the sidebar closes and a message here goes unseen.
        with st.spinner('Sheets에 저장하는 중…'):error=persist()
        if error:st.session_state.notice_error='Sheets 저장 실패: '+error
        else:st.session_state.notice=f'Sheets에 저장했습니다 ({datetime.now(ZoneInfo("Asia/Seoul")):%H:%M}). 저장 후 다시 읽어 내용이 같은지 확인했습니다.'
        st.rerun()
    st.download_button('전체 백업 다운로드',backup_bytes(ws()),'rebalance-backup.json','application/json',use_container_width=True)

# Menu sits at the top so it is visible on phones without opening the sidebar.
page=st.radio('메뉴',['홈','월말 리밸런싱','내 자산'],horizontal=True,key='page',label_visibility='collapsed')
REDESIGNED=('홈','월말 리밸런싱','내 자산')  # pages already in design 2.0: no big title, own status lines
if page not in REDESIGNED:
    st.markdown('<div class="eyebrow">YOUR MONTHLY ALLOCATION</div>',unsafe_allow_html=True)
    st.title(page)
if page=='월말 리밸런싱':
    # The date lives in its own key so it survives steps where the date picker is not drawn.
    day=st.session_state.setdefault('rebal_date',today)
# Prices load by themselves (no button) once real holdings are in; the DEMO workspace waits for the button.
current=st.session_state.get('valued')
if (page=='월말 리밸런싱' or not st.session_state.demo) and (not current or current['date']!=str(day)):
    with st.spinner('종가·환율을 불러옵니다…'):refresh(day)
descriptions={'월말 리밸런싱':'기준일 → 할 일 확인 → 체결 입력 → 마감, 순서대로 진행하세요.','이번달':'총자산과 계좌별 자산을 한눈에 확인하세요. 상세를 누르면 종목이 펼쳐집니다.','월말 점검':'GSM → DAA → ISA → 일반계좌 1 순서로(2026 전략이면 GSM → LAA → SSO → ISA) 규칙 판정을 확인하고, 반영할 전략만 직접 적용하세요.','리밸런싱':'종가와 월간 지표를 참고해 이번 달 목표 비중을 직접 정하세요.','주문안':'매수·매도 수량을 입력하고 자산 현황에 반영하세요.','기록':'현재 평가를 기록하고 Google Sheets로 내보내세요.','설정':'전략, 계좌, 종목과 보유수량을 직접 관리하세요.'}
if page not in REDESIGNED:st.caption(descriptions[page]+f' · 기준일 {day}')
if st.session_state.get('notice'):st.success(st.session_state.pop('notice'))
if st.session_state.get('notice_error'):st.error(st.session_state.pop('notice_error'))
if connected and st.session_state.get('dirty') and not st.session_state.demo and page not in REDESIGNED:st.caption('● Sheets에 저장하지 않은 변경이 있습니다 · 사이드바(») 「Sheets에 저장」')
result=st.session_state.get('valued');view=result['view'] if result and result['date']==str(day) else None
if page in ['홈','월말 리밸런싱']:
    if view is None:st.info('예시(DEMO) 화면입니다. 사이드바(») 「종가 조회」로 가격을 불러오거나, 설정에서 실제 전략과 자산을 입력하세요.')
    else:
        for error in result['errors']:st.warning(error)

def go_rebalance():st.session_state.page='월말 리밸런싱'
def home_view(name):st.session_state.home_view=name

def go_cashflows():st.session_state.page='내 자산';st.session_state.show_cf=True

def monthly_chart(data,by,year,picked=None):
    """100% stacked bar per month (1–12), validated stacking order, 2px white gaps, total (억) above each bar.
    The picked month gets a dark outline and a bold axis label."""
    order=ui.STRATEGY_ORDER if by=='strategy' else ui.ASSET_ORDER
    keys=[k for k in order if k in set(data.key)]+[k for k in dict.fromkeys(data.key) if k not in order]
    months=[pd.Period(f'{year}-{i:02d}','M') for i in range(1,13)];labels=[str(i) for i in range(1,13)]
    totals=data.groupby('month').value.sum().reindex(months)
    edge=['#191F28' if mo==picked else '#fff' for mo in months];width=[2.5 if mo==picked else 2 for mo in months]
    fig=go.Figure()
    for k in keys:
        d=data[data.key.eq(k)].groupby('month').value.sum().reindex(months)
        name=f'{data.loc[data.key.eq(k),"account"].iloc[-1]} {k}' if by=='strategy' and k in set(data.key) else k
        color=ui.strategy_color(k) if by=='strategy' else ui.asset_color(k)
        fig.add_bar(x=labels,y=d.values,name=name,marker=dict(color=color,line=dict(color=edge,width=width)),customdata=(d/totals*100).values,
                    hovertemplate='%{x}월 · '+name+'<br>%{y:,.0f}원 · %{customdata:.1f}%<extra></extra>')
    ticks=[f'<b>{l}</b>' if mo==picked else l for l,mo in zip(labels,months)]
    fig.update_layout(barmode='stack',barnorm='percent',barcornerradius=6,height=300,bargap=.28,margin=dict(t=26,b=8,l=4,r=4),paper_bgcolor='rgba(0,0,0,0)',plot_bgcolor='rgba(0,0,0,0)',
                      font=dict(family='Pretendard, sans-serif',color='#191F28',size=12),showlegend=True,legend=dict(orientation='h',y=-.12,x=0,font=dict(size=11),traceorder='normal'),
                      yaxis=dict(visible=False,range=[0,100]),xaxis=dict(showgrid=False,tickfont=dict(color='#8B95A1'),tickmode='array',tickvals=labels,ticktext=ticks),hoverlabel=dict(font=dict(family='Pretendard')))
    for label,t,mo in zip(labels,totals.values,months):
        if pd.notna(t):fig.add_annotation(x=label,y=100,yshift=12,text=f'<b>{t/1e8:.2f}</b>' if mo==picked else f'{t/1e8:.2f}',showarrow=False,font=dict(size=10,color='#191F28'))
    return fig

if page=='홈' and view is not None and st.session_state.get('home_view')=='monthly':
    st.button('‹ 홈',on_click=home_view,args=('',),key='monthly_back')
    by=st.session_state.get('monthly_by','계좌(전략)별')
    data=home.monthly(st.session_state.snapshots,'strategy' if by.startswith('계좌') else 'category')
    if data.empty:
        with st.container(key='monthly_card'):
            st.markdown('<h2 class="ds-h2">월별 기록</h2><p class="ds-cap">아직 기록이 없어요. 월말 리밸런싱 마지막 단계에서 「이번 달 마감」을 누르면 그달 막대가 하나씩 쌓여요.</p>',unsafe_allow_html=True)
            st.radio('묶기',['계좌(전략)별','자산군별'],horizontal=True,key='monthly_by',label_visibility='collapsed')
    else:
        years=sorted({m.year for m in data.month},reverse=True);year=st.selectbox('연도',years,key='monthly_year') if len(years)>1 else years[0]
        data=data[data.month.map(lambda m:m.year)==year]
        months=sorted(data.month.unique());picked=months[-1]
        # The chart's last selection sits in session state before it is drawn, so the pick can outline its bar.
        event=st.session_state.get('monthly_plot')
        points=(event or {}).get('selection',{}).get('points',[]) if isinstance(event,dict) else getattr(getattr(event,'selection',None),'points',[]) or []
        if points:
            label=str(points[0].get('x','')).replace('월','');hit=[mo for mo in months if str(mo.month)==label]
            if hit:picked=hit[0]
        with st.container(key='monthly_card'):
            st.markdown(f'<h2 class="ds-h2">월별 기록</h2><p class="ds-cap">{year}년 · 막대 위 숫자 = 총자산(억) · 막대를 누르면 아래에 금액이 나와요</p>',unsafe_allow_html=True)
            st.radio('묶기',['계좌(전략)별','자산군별'],horizontal=True,key='monthly_by',label_visibility='collapsed')
            st.plotly_chart(monthly_chart(data,'strategy' if by.startswith('계좌') else 'category',year,picked),use_container_width=True,config={'displayModeBar':False},on_select='rerun',selection_mode='points',key='monthly_plot')
        month=data[data.month.eq(picked)].sort_values('value',ascending=False);total=month.value.sum()
        before=data[data.month.eq(months[months.index(picked)-1])].value.sum() if months.index(picked)>0 else None
        rows=''.join(f'<li><span><i style="background:{ui.strategy_color(r.key) if by.startswith("계좌") else ui.asset_color(r.key)}"></i>{escape(str(r.account))} <small class="ds-label">{escape(str(r.key)) if by.startswith("계좌") else ""}</small></span><b>{ui.won(r.value,unit=False)} <small class="ds-label">{r.value/total*100:.1f}%</small></b></li>' for r in month.itertuples())
        st.markdown(ui.card(f'<div class="ds-link"><b class="ds-h2">{picked.year}년 {picked.month}월 말</b>{ui.change(total,before,pct=False)}</div>{ui.won_big(total)}<div class="ds-assets" style="grid-template-columns:1fr"><ul>{rows}</ul></div>'),unsafe_allow_html=True)
    cf=st.session_state.cashflows;flows=performance.summary(1.,cf,day)
    with st.container(key='monthly_cf'):
        a,b=st.columns([5,1],vertical_alignment='center')
        a.markdown(f'<div class="ds-link"><span><b>입출금</b><small>{f"{len(cf)}건 · 원금 {ui.won(flows["principal"],unit=False)}" if flows else "기록하면 막대 변화에서 입금을 빼고 볼 수 있어요"} · 내 자산에서 추가</small></span></div>',unsafe_allow_html=True)
        b.button('›',on_click=go_cashflows,key='monthly_cf_go',use_container_width=True)

elif page=='홈' and view is not None:
    checks={r['code']:r for r in checkup.check(st.session_state.holdings,st.session_state.strategies,view)}
    # Status line, then at most one alert line.
    saved=st.session_state.get('last_saved')
    status='● 저장 안 된 변경이 있어요 · 사이드바(») 「Sheets에 저장」' if connected and st.session_state.get('dirty') and not st.session_state.demo else \
           (f'✓ 시트 저장됨 · 오늘 {saved:%H:%M}' if saved else ('✓ 시트 연결됨' if connected else '시트 미연결 · 전체 백업으로 보관하세요'))
    st.markdown(f'<p class="ds-status">{status}</p>',unsafe_allow_html=True)
    flagged=[r for r in checks.values() if r['status']!='정상']
    if flagged:
        first=flagged[0];more=f' 외 {len(flagged)-1}개' if len(flagged)>1 else ''
        st.markdown(f'<div class="ds-alert {"bad" if first["status"]=="문제" else "warn"}">⚠ {escape(str(first["account"]))} — {escape(first["issues"][0][1])}{more} · 내 자산에서 확인</div>',unsafe_allow_html=True)
    # Total card: 전일 / 지난 기록 대비 without 입출금, then principal and returns when 입출금 exists.
    complete=view.value.notna().all();total=view.value.sum() if complete else None
    prev=view.prev_value.sum() if 'prev_value' in view and view.prev_value.notna().all() else None
    record=m.last_record(st.session_state.snapshots,day)
    since=None if not record or total is None else record[1]+performance.net_flow(st.session_state.cashflows,record[0],day)
    rec_label=f'{pd.Timestamp(record[0]).month}월 말' if record else '지난 기록'
    perf=performance.summary(total,st.session_state.cashflows,day) if total is not None else None
    price_day=max(view.price_date.replace('',pd.NA).dropna(),default=str(day))
    stats=('<div class="ds-stats">'
           f'<div><span class="ds-label">투자 원금</span><b>{ui.won(perf["principal"],unit=False)}</b></div>'
           f'<div><span class="ds-label">총 수익률</span><b class="{"up" if (perf["return_pct"] or 0)>0 else "down"}">{"—" if perf["return_pct"] is None else f"{perf['return_pct']:+.1f}%"}</b></div>'
           f'<div><span class="ds-label">연환산</span><b class="{"up" if (perf["annual_pct"] or 0)>0 else "down"}">{"1년 뒤부터" if perf["annual_pct"] is None else f"{perf['annual_pct']:+.1f}%"}</b></div></div>') if perf else \
          '<p class="ds-cap" style="margin-top:12px">입출금을 기록하면 투자 원금 · 총 수익률 · 연환산 수익률이 나와요.</p>'
    loaded=result.get('loaded_at')
    st.markdown(ui.card(f'<span class="ds-label">총자산</span>{ui.won_big(total)}<div class="ds-chgs">{ui.change(total,prev,"전일")}{ui.change(total,since,rec_label)}</div>'
                        f'<p class="ds-cap">{"입금 제외 수익 기준 · " if record else ""}{pd.Timestamp(price_day):%m.%d} 종가{f" · {loaded:%H:%M} 불러옴" if loaded else ""}</p>{stats}'),unsafe_allow_html=True)
    # This month's to-do: judged accounts whose proposal differs from now.
    decisions=[d for d in rules.evaluate(view,day,prices,st.session_state.strategies) if d['status']!='판정 없음']
    todo=[d for d in decisions if d['changed']];blocked=[d for d in decisions if d['status']=='계산 불가']
    with st.container(key='todo_card'):
        n=len(todo);sub=' · '.join(f'{d["code"]} {home.todo_kind(d)}' for d in todo) or '판정한 계좌 모두 지금 비중 그대로'
        if blocked:sub+=f' · 계산 불가 {len(blocked)}'
        a,b=st.columns([5,1.3],vertical_alignment='center')
        a.markdown(f'<div class="ds-todo"><span class="ds-todo-n {"none" if not n else ""}">{n}</span><span><b>{"이번 달 할 일 "+str(n)+"개" if n else "이번 달 할 일 없음"}</b><small>{escape(sub)}</small></span></div>',unsafe_allow_html=True)
        b.button('시작 ›',on_click=go_rebalance,key='todo_go',use_container_width=True)
    # Accounts, asset classes.
    judged={d['code']:True for d in decisions}
    st.markdown(ui.card(f'<div class="ds-link"><h2>계좌</h2><span class="ds-label">{view.strategy.nunique()}개</span></div>{home.account_list(view,judged,checks,{d['code']:d for d in decisions})}<p class="ds-cap">줄을 누르면 목표·현재 도넛과 종목 막대가 펼쳐져요</p>'),unsafe_allow_html=True)
    if complete:st.markdown(ui.card(f'<div class="ds-link"><h2>자산군</h2><span class="ds-label">총자산 기준</span></div>{home.asset_card(view)}'),unsafe_allow_html=True)
    # Monthly record and broker check entry points.
    data=home.monthly(st.session_state.snapshots)
    with st.container(key='monthly_link'):
        months=sorted(data.month.unique()) if not data.empty else []
        first_last=f' · 첫 달 대비 <span class="ds-gray">{ui.change(data[data.month.eq(months[-1])].value.sum(),data[data.month.eq(months[0])].value.sum(),pct=False)}</span>' if len(months)>1 else ''
        a,b=st.columns([5,1],vertical_alignment='center')
        a.markdown(f'<div class="ds-link"><span><b>월별 기록</b><small>{len(months)}개월 기록{first_last if months else " · 「이번 달 마감」부터 쌓여요"}</small></span></div>',unsafe_allow_html=True)
        b.button('›',on_click=home_view,args=('monthly',),key='monthly_go',use_container_width=True)

elif page=='월말 리밸런싱' and view is not None:
    def goto(n):st.session_state.rstep=n
    def set_date(d):st.session_state.rebal_date=d
    def nav(back,label,target,key,disabled=False):
        """이전 / 다음 buttons side by side at the bottom of a step."""
        with st.container(key='nav_'+key):
            a,b=st.columns([1,2])
            if back:a.button('이전',on_click=goto,args=(back,),key='prev_'+key,use_container_width=True)
            return b.button(label,type='primary',key='next_'+key,use_container_width=True,disabled=disabled,on_click=None if target is None else goto,args=() if target is None else (target,))
    step=st.session_state.setdefault('rstep',1)
    confirmed=st.session_state.setdefault('rebal_confirmed',[]);filled=st.session_state.setdefault('rebal_filled',[])
    fractional=dict(zip(st.session_state.strategies.code,st.session_state.strategies.fractional_us)) if 'fractional_us' in st.session_state.strategies else {}
    decisions=[d for d in rules.evaluate(view,day,prices,st.session_state.strategies) if d['status']!='판정 없음']
    todo=[d for d in decisions if d['changed']];same=[d for d in decisions if d['status']=='판정' and not d['changed']];blocked=[d for d in decisions if d['status']=='계산 불가']
    name_of=dict(zip(view.strategy,view.account))
    st.markdown(ui.steps(step),unsafe_allow_html=True)
    if step==1:
        last=(pd.Timestamp(today)-pd.offsets.BDay(0)).date() if pd.Timestamp(today).dayofweek<5 else (pd.Timestamp(today)-pd.offsets.BDay(1)).date()
        month_end=(pd.Timestamp(today)+pd.offsets.BMonthEnd(0)).date()
        with st.container(key='step1_date'):
            st.markdown(f'<h2 class="ds-h1">{day.month}월 리밸런싱</h2><p class="ds-cap">이 날 종가를 월말 종가로 봅니다</p>',unsafe_allow_html=True)
            with st.container(key='step1_day'):
                a,b=st.columns([4,1],vertical_alignment='center')
                a.date_input('기준일',day,max_value=today,format='YYYY.MM.DD',key='rebal_day_input',on_change=lambda:set_date(st.session_state.rebal_day_input),label_visibility='collapsed')
                b.markdown(f'<b class="ds-weekday">({"월화수목금토일"[day.weekday()]})</b>',unsafe_allow_html=True)
            with st.container(key='step1_chips'):
                c1,c2=st.columns(2)
                c1.button('마지막 거래일',on_click=set_date,args=(min(month_end,last),),key='chip_last',use_container_width=True)
                c2.button('오늘',on_click=set_date,args=(today,),key='chip_today',use_container_width=True)
        stocks=view[view.ticker.ne('CASH')];ok=stocks.value.notna()
        gold=stocks.ticker.eq(m.GOLD_TICKER);kr=(stocks.fx.eq(1)|stocks.fx.isna())&~gold;us=~kr&~gold
        rate=view.loc[view.fx.ne(1)&view.fx.notna(),'fx']
        # Signal ETFs the rules read (SPY, QQQ …) are fetched too; name them so the count makes sense.
        signals=sorted({str(e['기준']) for d in decisions for e in d['evidence'] if isinstance(e.get('기준'),str) and e['기준'].isalpha()})
        loaded=result.get('loaded_at')
        rows=(f'<li><span>국내 ETF·주식</span><b>{int((ok&kr).sum())} / {int(kr.sum())}</b></li>'
              f'<li><span>미국 ETF{" (판정용 "+", ".join(signals[:2])+(" 등" if len(signals)>2 else "")+")" if signals else ""}</span><b>{int((ok&us).sum())+len(signals)} / {int(us.sum())+len(signals)}</b></li>'
              f'<li><span>국제 금시세·환율</span><b>{"—" if rate.empty else f"{rate.iloc[0]:,.0f}원/$"}{" · 금 ✓" if gold.any() and ok[gold].all() else ""}</b></li>'
              f'<li><span>불러온 시각</span><b>{f"{loaded:%m.%d %H:%M}" if loaded else "—"}</b></li>')
        status=ui.tag('완료','same') if ok.all() else ui.tag(f'{int((~ok).sum())}개 못 불러옴','bad')
        st.markdown(ui.card(f'<div class="ds-link"><h2>가격 불러오기</h2>{status}</div><div class="ds-assets ds-lines" style="grid-template-columns:1fr"><ul>{rows}</ul></div>'),unsafe_allow_html=True)
        for error in result['errors']:st.warning(error)
        stale_all=list({(i['종목'],i['가격 날짜']):i for d in decisions for i in d.get('stale',[])}.values())
        if stale_all:st.warning(rules.stale_message(stale_all))
        chips=' '.join(ui.chip(d['code']) for d in decisions) or '없음'
        judged_codes={d['code'] for d in decisions};rest=[c for c in dict.fromkeys(view.strategy) if c not in judged_codes]
        note=' · '.join(([f'KSP는 2027부터'] if 'KSP' in rest else [])+([f'{"·".join(c for c in rest if c!="KSP")}는 보유만'] if [c for c in rest if c!='KSP'] else []))
        st.markdown(ui.card(f'<b>이번 달 판정하는 계좌</b><div style="margin:8px 0">{chips}</div>{f"<p class=ds-cap>{escape(note)}</p>" if note else ""}'),unsafe_allow_html=True)
        with st.container(key='nav_s1'):
            st.button('판정 보기',type='primary',on_click=goto,args=(2,),key='next_s1',use_container_width=True)
    elif step==2:
        n=len(todo)
        st.markdown(f'<h2 class="ds-h1">{"이번 달 할 일 "+str(n)+"개" if n else "이번 달 할 일 없음"}</h2><p class="ds-cap">{len(decisions)}개 계좌 판정 · {len(same)}개는 그대로</p>',unsafe_allow_html=True)
        stale_all=list({(i['종목'],i['가격 날짜']):i for d in decisions for i in d.get('stale',[])}.values())
        if stale_all:st.warning(rules.stale_message(stale_all))
        picked={}
        for k,d in enumerate(todo,1):
            sub=view[view.strategy.eq(d['code'])];orders,notes=plan_orders(sub,d['targets'],bool(fractional.get(d['code'],False)))
            names=dict(zip(sub.ticker,sub.name));cats=dict(zip(sub.ticker,sub.category))
            role=checkup.roles_for(sub,d['code'],checkup.params_of(st.session_state.strategies,d['code']))  # why this holding moves
            moves=''.join(ui.bar_row(names.get(t,t),role.get(t,''),d['current'].get(t,0),w,ui.asset_color(cats.get(t,''))) for t,w in d['targets'].items() if t!='CASH' and abs(w-d['current'].get(t,0))>.5)
            lines=''.join(ui.order_line(o['side'],o['name'],o['shares'],o['amount'],f'현금 부족으로 {o["cut"]:,g}주 줄임' if o.get('cut') else '',role.get(o['ticker'],'')) for o in orders)
            cash=float(sub.loc[sub.ticker.eq('CASH'),'value'].sum())+sum(o['amount'] if o['side']=='매도' else -o['amount'] for o in orders);total=float(sub.value.sum())
            left=f'<div class="ds-link ds-left"><span>매매 후 남는 현금</span><b>{ui.won(cash,unit=False)} ({cash/total*100 if total else 0:.1f}%)</b></div>' if orders else ''
            evidence=''
            if d['evidence']:
                items=''.join('<li>'+' · '.join(f'<span class="ds-label">{escape(str(k2))}</span> {escape(f"{v:,.2f}".rstrip("0").rstrip(".") if isinstance(v,float) else str(v))}' for k2,v in e.items())+'</li>' for e in d['evidence'])
                evidence=f'<details class="ds-evid"><summary>근거 숫자</summary><ul>{items}</ul></details>'
            with st.container(key=f'judge_{d["code"]}'):
                st.markdown(f'<div class="ds-link"><span>{ui.chip(d["code"])} <b style="display:inline;font-size:17px">{escape(name_of.get(d["code"],d["code"]))}</b></span><span class="ds-label">{k}/{n}</span></div>'
                            f'{ui.headline(d["headline"])}{moves}{lines}{left}{evidence}',unsafe_allow_html=True)
                if d.get('stale'):st.warning('가격 확인 필요: '+', '.join(f'{i["종목"]} {i["가격 날짜"]}(기대 {i["기준"]})' for i in d['stale']))
                picked[d['code']]=(st.checkbox('이 계좌 진행',value=True,key='go'+d['code']),d['targets'])
        for d in blocked:st.error(f'{d["code"]} {name_of.get(d["code"],"")}: 계산 불가 · {d["headline"]}')
        if same:
            rows=''.join(f'<li><span>{ui.pale_chip(d["code"])} 그대로</span><small class="ds-label">{escape(d["headline"].split("→")[0].strip())} · 유지'
                         +(f' · 가격 확인 필요({escape(", ".join(i["종목"] for i in d["stale"]))})' if d.get('stale') else '')+'</small></li>' for d in same)
            st.markdown(ui.card(f'<div class="ds-assets ds-same" style="grid-template-columns:1fr"><ul>{rows}</ul></div>'),unsafe_allow_html=True)
        go=[c for c,(g,_) in picked.items() if g]
        if nav(1,f'체결하러 가기 ({len(go)}개 계좌)' if picked else '바로 마감',None,'s2'):
            try:
                h=st.session_state.holdings
                for code,(g,targets) in picked.items():
                    if g:h=rules.apply_targets(h,code,targets)
                if go:install({'holdings':m.validate_holdings(h)});refresh(day)
                st.session_state.rebal_confirmed=go;st.session_state.rebal_filled=[];st.session_state.rstep=3 if go else 4
                error=persist() if go else None
                if go:st.session_state['notice_error' if error else 'notice']='목표 비중을 확정했어요. 증권사 앱에서 주문한 뒤 체결을 입력하세요.'+saved_note(error)
                st.rerun()
            except DataError as e:st.error(str(e))
    elif step==3:
        remaining={};total_orders=len(filled)
        for code in confirmed:
            sub=view[view.strategy.eq(code)]
            if not sub.empty:remaining[code]=plan_orders(sub,dict(zip(sub.ticker,sub.target_pct)),bool(fractional.get(code,False)))[0];total_orders+=len(remaining[code])
        st.markdown(f'<h2 class="ds-h1">주문 {total_orders}건 중 {len(filled)}건 반영</h2><p class="ds-cap">증권사 앱에서 체결 후 숫자를 맞춰 주세요</p>',unsafe_allow_html=True)
        if not confirmed:st.info('2 할 일에서 진행할 계좌를 고르세요. 앱을 다시 열었다면 2단계에서 한 번 더 누르면 남은 주문만 나와요.')
        for code in confirmed:
            with st.container(key=f'fillcard_{code}'):
                st.markdown(f'<div>{ui.chip(code)} <b style="font-size:17px">{escape(name_of.get(code,code))}</b></div><p class="ds-cap">매도 먼저 → 그 돈으로 매수</p>',unsafe_allow_html=True)
                for f in [f for f in filled if f['code']==code]:
                    st.markdown(f'<div class="ds-order done"><span class="ds-order-icon">{"↓" if f["side"]=="매도" else "↑"}</span><b>{escape(f["name"])}<small class="ds-cap" style="display:block">{f["shares"]:g}주 × {f["price"]:,.2f} = {f["amount"]:,.0f}원</small></b>{ui.tag("반영됨","same")}</div>',unsafe_allow_html=True)
                orders=remaining.get(code,[])
                if not orders:st.markdown('<p class="ds-cap">남은 주문 없음</p>',unsafe_allow_html=True)
                for i,o in enumerate(orders):
                    key=f'{code}{i}{st.session_state.revision}';usd=o['fx']!=1  # priced in dollars (valuation decides the market from the ticker)
                    side='buy' if o['side']=='매수' else 'sell'
                    with st.container(key=f'ticket_{side}_{key}'):
                        st.markdown(f'<div class="ticket-head"><span class="ticket-side {side}">{o["side"]}</span><b>{escape(o["name"])}</b><small class="ds-label" style="margin-left:auto">{escape(o["ticker"])}</small></div>',unsafe_allow_html=True)
                        px_in=st.number_input(f'체결가 ({"달러" if usd else "원"})',min_value=0.,value=float(o['close']),step=.01 if usd else 5.,format='%.2f' if usd else '%.0f',key='px'+key)
                        if usd:st.markdown(f'<p class="ds-cap ds-won">1주 약 {px_in*o["fx"]:,.0f}원 · 환율 {o["fx"]:,.1f}원/$</p>',unsafe_allow_html=True)
                        q=st.number_input('수량 (주)',min_value=0.,value=float(o['shares']),step=1.,format='%g',key='qty'+key)
                        amount=q*px_in*o['fx']
                        st.markdown(f'<div class="ticket-amount"><span>주문금액</span><b class="{side}">{amount:,.0f}원<small class="ds-cap" style="display:block;text-align:right">약 {ui.won(o["amount"],unit=False)} · 제안 그대로{"" if q==o["shares"] else " 아님"}</small></b></div>',unsafe_allow_html=True)
                        if st.button('체결 반영',key='fill'+key,type='primary',use_container_width=True):
                            try:
                                updated,before,after=apply_fill(st.session_state.holdings,code,o['ticker'],o['side'],q,px_in*o['fx'])
                                log=m.action(updated,code,o['ticker'],q,o['side'],day,before,after,px_in,o['fx'])
                                install({'holdings':updated,'actions':pd.concat([st.session_state.actions,pd.DataFrame([log])],ignore_index=True)})
                                st.session_state.valued={'date':str(day),'view':m.revalue(view,updated),'errors':result['errors']}
                                st.session_state.rebal_filled=filled+[dict(code=code,name=o['name'],side=o['side'],shares=q,price=px_in,amount=amount)]
                                error=persist()
                                st.session_state['notice_error' if error else 'notice']=f'{o["name"]} {o["side"]} {q:,g}주 반영 · {before:,g} → {after:,g}.'+saved_note(error)
                                st.rerun()
                            except DataError as e:st.error(str(e))
        skipped=[d['code'] for d in todo if d['code'] not in confirmed]
        if skipped:st.markdown(ui.card(''.join(f'<div class="ds-link"><span>{ui.chip(c)} {escape(name_of.get(c,c))}</span><small class="ds-label">진행 안 함 · 건너뜀</small></div>' for c in skipped)),unsafe_allow_html=True)
        nav(2,'마감하러 가기',4,'s3')
    else:
        total=view.value.sum() if view.value.notna().all() else None
        record=m.last_record(st.session_state.snapshots,day);flow=performance.net_flow(st.session_state.cashflows,record[0],day) if record else 0
        prev_label=f'{pd.Timestamp(record[0]).month}월 말 대비' if record else '지난 기록 대비'
        extra=f'<p class="ds-cap">입금 {ui.won(flow,unit=False)} 제외 수익 {ui.change(total,record[1]+flow,pct=False)}</p>' if record and flow else ''
        st.markdown(ui.card(f'<span class="ds-label">{day.month}월 말 총자산</span>{ui.won_big(total)}<div>{ui.change(total,record[1] if record else None,prev_label)}</div>{extra}'),unsafe_allow_html=True)
        # Broker check: judged (and KSP) accounts; gold, cash and hold-only accounts only on request.
        judged_codes={d['code'] for d in decisions}|{'KSP'}
        codes_of=view.groupby('account',sort=False).strategy.unique()
        main=[a for a,c in codes_of.items() if set(c)&judged_codes];extra=[a for a in codes_of.index if a not in main]
        shown=main+(extra if st.session_state.get('close_all') else [])
        entered=st.session_state.setdefault('close_entered',{})
        def keep(account,key):
            if st.session_state.get(key):entered[account]=float(st.session_state[key])
        def reopen(account):entered.pop(account,None)
        checked=m.reconcile(view,{a:entered[a] for a in shown if a in entered}).set_index('계좌')
        off=int((checked.판정!='일치').sum()) if not checked.empty else 0
        head=ui.tag(f'{off}개 확인','warn') if off else ui.tag('일치','same') if len(checked)==len(shown) and shown else ui.tag(f'{len(shown)-len(checked)}개 미입력','muted')
        with st.container(key='close_check'):
            st.markdown(f'<div class="ds-link"><h2 class="ds-h2">증권사 총액 대조</h2>{head}</div><p class="ds-cap">증권사 앱의 계좌 총액을 넣어요. 0.5% 이하 차이는 「일치」 · 저장하지 않아요</p>',unsafe_allow_html=True)
            for i,account in enumerate(shown):
                sub=view[view.account.eq(account)];app_value=sub.value.sum() if sub.value.notna().all() else None
                color=ui.strategy_color(sub.strategy.iloc[0])
                with st.container(key=f'closerow_{i}'):
                    if account in entered and account in checked.index:
                        r=checked.loc[account];tag=ui.tag('일치','same') if r.판정=='일치' else ui.tag(f'{r["차이(%)"]:+.1f}%','warn')
                        x,y=st.columns([6,1],vertical_alignment='center')
                        x.markdown(f'<div class="ds-row"><i style="background:{color}"></i><span><b>{escape(account)} {tag}</b><small>앱 {ui.won(app_value,unit=False)} · 증권사 {ui.won(r["증권사 총액"],unit=False)}</small></span></div>',unsafe_allow_html=True)
                        y.button('✎',on_click=reopen,args=(account,),key=f'close_edit{i}')
                    else:
                        x,y=st.columns([3,2],vertical_alignment='center')
                        x.markdown(f'<div class="ds-row"><i style="background:{color}"></i><span><b>{escape(account)}</b><small>앱 {ui.won(app_value,unit=False)}</small></span></div>',unsafe_allow_html=True)
                        y.number_input(f'{account} 증권사 총액',min_value=0.,value=None,step=10000.,format='%.0f',placeholder='총액 입력',key=f'close_total{i}',on_change=keep,args=(account,f'close_total{i}'),label_visibility='collapsed')
            if extra and not st.session_state.get('close_all'):
                st.button(f'생략한 계좌도 대조하기 ({len(extra)}개)',on_click=lambda:st.session_state.update(close_all=True),key='close_all_btn')
        n_fill=len(filled)
        st.markdown(ui.card(f'<b>마감하면 한 번에</b><p class="ds-cap">· {day.month}월 기록 1줄 저장 (계좌·자산군별 금액)<br>· 체결 {n_fill}건 수량 반영 · 시트 저장</p>'),unsafe_allow_html=True)
        def finish():
            st.session_state.rebal_confirmed=[];st.session_state.rebal_filled=[];st.session_state.rstep=1;st.session_state.close_entered={};st.session_state.pop('close_error',None)
        if nav(3,'이번 달 마감',None,'s4'):
            try:
                install({'snapshots':snapshot_table(view,day,'')});refresh(day)
                error=persist()
                # A failed save keeps you on this step with the reason under the button and a retry.
                if error:st.session_state.close_error=error
                else:finish();st.session_state.notice=f'{day.month}월을 마감했어요. 기록을 남겼어요.'+saved_note(None)
                st.rerun()
            except DataError as e:st.error(str(e))
        if st.session_state.get('close_error'):
            st.markdown(f'<p class="ds-err">기록은 앱에 남겼지만 시트 저장에 실패했어요 · {escape(st.session_state.close_error)}</p>',unsafe_allow_html=True)
            if st.button('시트 저장 다시 시도',key='close_retry',use_container_width=True):
                error=persist()
                if error:st.session_state.close_error=error
                else:finish();st.session_state.notice=f'{day.month}월을 마감했어요. 시트에 저장했어요.'
                st.rerun()

elif page=='내 자산':
    def open_fix(code):st.session_state.fix_code=code
    def pick_account(name):st.session_state.mine_acct=name
    def flip(key):st.session_state[key]=not st.session_state.get(key,False)
    def pick_code(code,new):st.session_state['rule_pick_'+code]=new
    h=st.session_state.holdings;conf=st.session_state.strategies
    results=checkup.check(h,conf,view);flagged=[r for r in results if r['status']!='정상']
    nbad=sum(r['status']=='문제' for r in flagged);nwarn=len(flagged)-nbad
    # 1. 계좌 점검: one colored box per flagged account, title + one line, 「고치기 ›」 chip inside.
    with st.container(key='mine_check'):
        tags=(ui.tag(f'문제 {nbad}','bad') if nbad else '')+' '+(ui.tag(f'확인 {nwarn}','warn') if nwarn else '')
        st.markdown(f'<div class="ds-link"><h2 class="ds-h2">계좌 점검</h2><span>{tags if flagged else ui.tag("모두 정상","same")}</span></div>',unsafe_allow_html=True)
        for r in flagged:
            kind='bad' if r['status']=='문제' else 'warn'
            with st.container(key=f'issue_{kind}_{r["code"]}'):
                # An item is (level, title, detail); tolerate a missing detail (an older module still loaded on the server).
                lines=''.join(f'<small>{escape(str(i[2]))}</small>' for i in r['issues'][:1] if len(i)>2)+''.join(f'<small>· {escape(str(i[1]))}{" — "+escape(str(i[2])) if len(i)>2 else ""}</small>' for i in r['issues'][1:])
                st.markdown(f'<div class="ds-issue"><b>{escape(str(r["account"]))} · {escape(r["issues"][0][1])}</b>{lines}</div>',unsafe_allow_html=True)
                st.button('고치기 ›' if kind=='bad' else '확인 ›',on_click=open_fix,args=(r['code'],),key='fix_open_'+r['code'])
        unset=[r['code'] for r in flagged if any(i[1]=='역할을 정해 주세요' for i in r['issues'])]
        if unset and st.button(f'역할 제안대로 한 번에 저장 ({len(unset)}개 계좌)',key='roles_all',type='primary',use_container_width=True):
            try:
                updated=h.copy()
                for c in unset:
                    part=updated[updated.strategy.eq(c)];given=checkup.roles_for(part,c,checkup.params_of(conf,c))
                    updated.loc[part.index,'role']=part.ticker.map(given).values
                st.session_state.demo=False;apply({'holdings':m.validate_holdings(updated)},f'{len(unset)}개 계좌의 역할을 저장했어요. 바꾸려면 「확인 ›」에서 고르세요.')
            except DataError as e:st.error(str(e))
        ok=len(results)-len(flagged)
        if ok:st.markdown(f'<p class="ds-cap">{"나머지 "+str(ok)+"개 계좌" if flagged else str(ok)+"개 계좌 모두"} · 문제 없음</p>',unsafe_allow_html=True)
    # 고치기: one row per holding (name · role · target %), live total, then strategy-code chips.
    code=st.session_state.get('fix_code')
    if code in set(h.strategy):
        r=next(x for x in results if x['code']==code);sub=h[h.strategy.eq(code)]
        fp=checkup.params_of(conf,code);options=checkup.ROLE_OPTIONS[checkup.role_kind(code,fp)]
        suggested=checkup.roles_for(sub,code,fp);odd_roles={i for i in sub.role if i not in options};fixed=checkup.uses_target(code)
        with st.container(key='fix_card'):
            st.markdown(f'<div class="ds-link"><span><b class="ds-h2">{escape(str(r["account"]))}</b> {ui.chip(code)}</span>{ui.tag(r["status"]+(" "+str(len(r["issues"])) if r["issues"] else ""),{"문제":"bad","확인":"warn"}.get(r["status"],"same"))}</div>',unsafe_allow_html=True)
            banner=st.empty()
            st.markdown('<p class="ds-cap ds-roles">'+' · '.join(f'<b>{escape(o)}</b> {escape(checkup.ROLE_HELP[o])}' for o in options)+(' · 빨간 칸은 예전 값이라 제안한 역할을 넣어 뒀어요' if odd_roles else '')+'</p>'
                        f'<div class="ds-fix-head{"" if fixed else " two"}"><span>종목</span><span>역할</span>{"<span>고정%</span>" if fixed else ""}</div>',unsafe_allow_html=True)
            roles={};targets={}
            for x in sub.itertuples():
                bad=' bad' if x.role in odd_roles else ''
                with st.container(key=f'fixrow{"_bad" if bad else ""}_{code}_{x.ticker}'):
                    cols=st.columns([5,3,2] if fixed else [5,4],vertical_alignment='center');a,b=cols[:2];c=cols[-1]
                    a.markdown(f'<b class="ds-fix-name">{escape(x.name)}</b>',unsafe_allow_html=True)
                    # Plain labels (AppTest cannot pick options through format_func); '일반' stores an empty role.
                    # Only this rule's roles; an old or empty value starts on the role the rule gives it today.
                    roles[x.Index]=b.selectbox('역할',options,index=options.index(suggested[x.ticker]),key=f'role_{code}_{x.ticker}',label_visibility='collapsed')
                    if fixed:targets[x.Index]=c.number_input('목표%',min_value=0.,max_value=100.,value=float(x.target_pct),step=1.,format='%g',key=f'tgt_{code}_{x.ticker}',label_visibility='collapsed')
            total=sum(targets.values()) if fixed else 100.
            if fixed and abs(total-100)>.01:banner.markdown(f'<div class="ds-alert bad">목표 합계 {total:g}% → {abs(100-total):g}% {"모자라요" if total<100 else "넘쳐요"}</div>',unsafe_allow_html=True)
            if fixed:st.markdown(f'<div class="ds-link" style="margin-top:6px"><span class="ds-label">고정 비중 합계</span><b class="ds-w {"same" if abs(total-100)<=.01 else "over"}">{total:g}% / 100%</b></div>'
                        f'<div class="ds-bar"><span style="width:{min(total,100):.1f}%;background:{"#12A16B" if abs(total-100)<=.01 else "#E42939"}"></span><i style="left:100%"></i></div>',unsafe_allow_html=True)
            with st.container(key='nav_fix'):
                a,b=st.columns([1,2])
                if a.button('취소',key='fix_cancel',use_container_width=True):st.session_state.fix_code=None;st.rerun()
                if b.button('고쳐서 저장',type='primary',key='fix_save',use_container_width=True):
                    try:
                        updated=h.copy()
                        for idx in sub.index:
                            updated.loc[idx,'role']=roles[idx]
                            if fixed:updated.loc[idx,'target_pct']=targets[idx]
                        st.session_state.demo=False;st.session_state.fix_code=None
                        apply({'holdings':m.validate_holdings(updated)},f'{r["account"]} 계좌를 고쳤어요.')
                    except DataError as e:st.error(str(e))
        if not r['judged']:
            # Only codes that can be picked now; moving to the 2027 rules (e.g. LAA → DAA) goes through the January template.
            free=[c for c in rules.ORDER if c not in set(h.strategy)]
            with st.container(key='fix_codes'):
                st.markdown(f'<b>전략 코드</b><p class="ds-cap">계좌 이름은 그대로 두고 코드만 바꿔요. 지금 {escape(code)} · {escape(checkup.describe(code,checkup.params_of(conf,code)))}</p>',unsafe_allow_html=True)
                cols=st.columns(len(free)+1)
                for col,c in zip(cols,free+['직접 입력']):col.button(c,on_click=pick_code,args=(code,c),key=f'chip_{code}_{c}',use_container_width=True)
                new=st.session_state.get('rule_pick_'+code)
                if new=='직접 입력':new=st.text_input('새 코드(영문, 예: SAMSUNG)',key='rule_text'+code).strip().upper() or None
                if new:
                    st.markdown(f'<p class="ds-cap">{escape(new)} · {escape(checkup.describe(new,checkup.params_of(conf,new)))}</p>',unsafe_allow_html=True)
                    if st.button(f'{code} → {new}로 바꾸기',key='rename'+code,type='primary'):
                        desc=conf.loc[conf.code.eq(code),'description'];st.session_state.fix_code=None;st.session_state.pop('rule_pick_'+code,None)
                        try:apply(m.change_strategy(ws(),code,new,str(r['account']),str(desc.iloc[0]) if not desc.empty else ''),f'{code}를 {new}로 바꿨어요. 계좌 이름과 과거 기록은 그대로예요.')
                        except DataError as e:st.error(str(e))
    # 2. 전략: judged accounts first, the rest folded; the 2027 change in green at the end.
    try:nxt={s.get('replaces'):s['code'] for s in load_template()['strategies'] if s.get('replaces')}
    except (OSError,ValueError,KeyError):nxt={}
    def strategy_row(r):
        p=checkup.params_of(conf,r['code']);later=f'2027 → {nxt[r["code"]]}' if r['code'] in nxt else ('2027부터 판정' if r['code']=='KSP' and not r['judged'] else '')
        return (f'<div class="ds-strat"><span class="ds-strat-badge" style="background:{ui.strategy_color(r["code"])}">{escape(r["code"])}</span>'
                f'<span><b>{escape(checkup.short_title(r["code"],p))}</b><small>{escape(r["rule"])}{" · <em class=ds-next>"+escape(later)+"</em>" if later else ""}</small></span></div>')
    main=[r for r in results if r['judged'] or r['code']=='KSP'];others=[r for r in results if r not in main]
    fold=f'<details class="ds-fold"><summary>{"·".join(r["code"] for r in others)} 보기</summary>{"".join(strategy_row(r) for r in others)}</details>' if others else ''
    st.markdown(ui.card(f'<div class="ds-link"><h2>전략</h2><span class="ds-label">계좌 {len(main)} · 보유만 {len(others)}</span></div>{"".join(strategy_row(r) for r in main)}{fold}'),unsafe_allow_html=True)
    # 3. Account card: quantities per holding (live expected weight), cash amount, search + save side by side.
    accounts=list(dict.fromkeys(h.account))
    if accounts:
        if st.session_state.get('mine_acct') not in accounts:st.session_state.mine_acct=accounts[0]
        with st.container(key='mine_acct_card'):
            acct=st.selectbox('계좌',accounts,key='mine_acct',label_visibility='collapsed')
            sub=h[h.account.eq(acct)];code=sub.strategy.iloc[0]
            value=view.loc[view.account.eq(acct),'value'].sum() if view is not None and view.loc[view.account.eq(acct),'value'].notna().all() else None
            st.markdown(f'<div class="ds-link"><span><b class="ds-h2">{escape(acct)}</b></span><b>{ui.won(value,unit=False)}</b></div>',unsafe_allow_html=True)
            with st.container(key='mine_code_row'):
                a,b=st.columns([1,3],vertical_alignment='center')
                a.markdown(ui.chip(code),unsafe_allow_html=True)
                b.button('전략 바꾸기 ›',on_click=open_fix,args=(code,),key='mine_change_rule')
            # One row per holding (name, code · class · target, − box +). No form, so every change
            # redraws at once with the account weight the new quantities would give.
            frac=bool(dict(zip(conf.code,conf.fractional_us)).get(code,False)) if 'fractional_us' in conf else False
            new_shares={};slots=[]
            for r in sub.itertuples():
                cash=r.ticker=='CASH';gold=r.ticker==m.GOLD_TICKER
                with st.container(key=f'qrow_{code}_{r.ticker}'):
                    left,right=st.columns([1,1],vertical_alignment='center')
                    step=10000. if cash else .1 if gold else .0001 if frac and r.market=='US' else 1.
                    new_shares[r.ticker]=right.number_input(f'{r.name} 수량',min_value=0.,value=float(r.shares),step=step,format='%.0f' if cash else '%g',key=f'q_{code}_{r.ticker}',label_visibility='collapsed')
                    slots.append((left.empty(),r,cash,gold))
            sv=view[view.account.eq(acct)] if view is not None else None
            exp=home.expected_weights(sv,new_shares) if sv is not None and len(sv)==len(sub) else None
            now=dict(zip(sv.ticker,sv.weight)) if sv is not None else {}
            fixed_acct=checkup.uses_target(code)
            dirty=[t for t in new_shares if abs(new_shares[t]-float(sub.set_index("ticker").shares[t]))>1e-9]
            for slot,r,cash,gold in slots:
                changed=r.ticker in dirty
                sub_line=('현금' if cash else f'{escape(r.ticker)} · {escape(r.category)}'+(' · g' if gold else ''))+(f' · 고정 {r.target_pct:g}%' if fixed_acct else '')
                if exp:
                    weight=ui.weight_text(exp[0][r.ticker],r.target_pct if fixed_acct else None).replace(f' / {r.target_pct:g}%','')
                    # Once any quantity changes, every row's share is an estimate (the account total moves).
                    est=f'<small class="ds-q-est">{"예상" if dirty else "지금"} {weight}'+(f' <span class="ds-label">(지금 {now.get(r.ticker,0):.1f}%)</span>' if dirty else '')+'</small>'
                else:est='<small class="ds-q-est ds-label">가격을 불러오면 비중이 나와요</small>'
                name='현금 (예수금)' if cash else r.name
                slot.markdown(f'<div class="ds-q"><b>{escape(name)}{" "+ui.tag("변경","brand") if changed else ""}</b><small>{sub_line}</small>{est}</div>',unsafe_allow_html=True)
            if exp and dirty:
                st.markdown(f'<p class="ds-cap">바꾼 수량으로 계산한 예상 평가액 <b style="color:var(--text)">{ui.won(exp[1],unit=False)}</b> · 지금 가격 기준</p>',unsafe_allow_html=True)
            with st.container(key='nav_mine'):
                a,b=st.columns(2)
                a.button('+ 종목 검색·추가',on_click=flip,args=('mine_search',),key='mine_search_btn',use_container_width=True)
                if b.button('저장' if not dirty else f'저장 ({len(dirty)}개 바뀜)',type='primary',use_container_width=True,key='mine_save',disabled=not dirty):
                    try:
                        updated=h.copy()
                        for r in sub.itertuples():updated.loc[r.Index,'shares']=new_shares[r.ticker]
                        st.session_state.demo=False;apply({'holdings':m.validate_holdings(updated)},f'{acct} 수량을 저장했어요.')
                    except DataError as e:st.error(str(e))
            if st.session_state.get('mine_search'):
                asset=picker('mine'+code)
                with st.form('mine_add'+code):
                    shares=st.number_input('보유수량',min_value=0.,step=1.,format='%g');target=st.number_input('목표비중 (%)',min_value=0.,max_value=100.,step=1.)
                    if st.form_submit_button('이 계좌에 추가'):
                        try:st.session_state.mine_search=False;apply({'holdings':m.add_asset(h,code,asset,shares,target)},'종목을 추가했어요.')
                        except DataError as e:st.error(str(e))
    # 4. 금 현물 and 입출금 rows: dot, title, gray line, small link on the right.
    gold=h[h.ticker.eq(m.GOLD_TICKER)];cf=st.session_state.cashflows;principal=performance.summary(1.,cf,day)
    with st.container(key='mine_rows'):
        if not gold.empty:
            g=float(gold.shares.sum());per=view.loc[view.ticker.eq(m.GOLD_TICKER)] if view is not None else pd.DataFrame()
            per_g=float(per.close.iloc[0]*per.fx.iloc[0]) if not per.empty and pd.notna(per.close.iloc[0]) else None
            with st.container(key='row_gold'):
                a,b=st.columns([4,1],vertical_alignment='center')
                a.markdown(f'<div class="ds-row"><i style="background:{ui.asset_color("금")}"></i><span><b>금 현물</b><small>{g:,g}g × 국제시세{" · 1g 약 "+ui.won(per_g,unit=False) if per_g else ""}</small></span></div>',unsafe_allow_html=True)
                b.button('수정 ›',on_click=pick_account,args=(str(gold.account.iloc[0]),),key='mine_gold')
        with st.container(key='row_cf'):
            a,b=st.columns([4,1],vertical_alignment='center')
            a.markdown(f'<div class="ds-row"><i style="background:{ui.asset_color("현금")}"></i><span><b>입출금 기록</b><small>날짜·계좌·금액·메모{" · 원금 "+ui.won(principal["principal"],unit=False) if principal else ""}</small></span></div>',unsafe_allow_html=True)
            b.button('추가 ›',on_click=flip,args=('show_cf',),key='mine_cf')
        if st.session_state.get('show_cf'):
            with st.form('cashflow_add'):
                d=st.date_input('날짜',day,key='cf_date');acct=st.selectbox('계좌',accounts,key='cf_acct')
                kind=st.radio('구분',['입금','출금'],horizontal=True,key='cf_kind');amount=st.number_input('금액(원)',min_value=0.,step=100000.,format='%.0f',key='cf_amount')
                memo=st.text_input('메모',key='cf_memo')
                if st.form_submit_button('입출금 추가',type='primary',use_container_width=True):
                    try:apply({'cashflows':performance.add_cashflow(cf,h,d,acct,amount if kind=='입금' else -amount,memo)},f'{acct} {kind} {ui.won(amount)}을 기록했어요.')
                    except DataError as e:st.error(str(e))
            if not cf.empty:
                recent=cf.tail(10).iloc[::-1]
                rows=''.join(f'<li><span>{escape(str(r.date))} · {escape(str(getattr(r,"account","") or r.strategy))}<small class="ds-label"> {escape(str(r.memo or ""))}</small></span><b class="ds-num">{ui.won(pd.to_numeric(r.amount),unit=False)}</b></li>' for r in recent.itertuples())
                st.markdown(f'<div class="ds-assets" style="grid-template-columns:1fr"><ul>{rows}</ul></div>',unsafe_allow_html=True)
                drop=st.selectbox('지울 기록',['선택 안 함']+[f'{i} · {r.date} · {ui.won(pd.to_numeric(r.amount))}' for i,r in recent.iterrows()],key='cf_drop')
                if drop!='선택 안 함' and st.button('이 기록 지우기',key='cf_drop_go'):
                    apply({'cashflows':cf.drop(index=int(drop.split(' · ')[0])).reset_index(drop=True)},'입출금 기록을 지웠어요.')
    # 5. 고급 설정: one folded row (a button, since the tabs below hold expanders that cannot sit in an expander).
    opened=st.session_state.get('show_advanced',False)
    st.button(f'고급 설정 · 2027 템플릿 · 백업·복원 {"⌃" if opened else "⌄"}',on_click=flip,args=('show_advanced',),key='adv_toggle',use_container_width=True)
    if opened:
        tabs=st.tabs(['전략 관리','종목·수량·비중','2027 전략 템플릿','원장·백업'])
        with tabs[0]:
            with st.expander('새 전략 추가',expanded=st.session_state.holdings.empty):
                with st.form('new_strategy'):
                    name=st.text_input('전략명');account=st.text_input('계좌명');description=st.text_input('설명')
                    if st.form_submit_button('전략 추가'):
                        try:
                            data=m.add_strategy(ws(),name,account,description);st.session_state.demo=False;apply(data,'전략을 추가했습니다.')
                        except DataError as e:st.error(str(e))
            codes=sorted(set(st.session_state.strategies.code)|set(st.session_state.holdings.strategy))
            if codes:
                code=st.selectbox('관리할 전략',codes,key='manage_strategy')
                h=st.session_state.holdings;conf=st.session_state.strategies;row=conf[conf.code.eq(code)]
                account=row.account.iloc[0] if not row.empty else h.loc[h.strategy.eq(code),'account'].iloc[0]
                description=row.description.iloc[0] if not row.empty else ''
                with st.form('change'+code+str(st.session_state.revision)):
                    name=st.text_input('전략명 변경',code);account_new=st.text_input('계좌명 변경',account);desc=st.text_input('설명 변경',description)
                    if st.form_submit_button('변경 적용'):
                        try:apply(m.change_strategy(ws(),code,name,account_new,desc),'전략 정보를 변경했습니다. 과거 기록은 보존됩니다.')
                        except DataError as e:st.error(str(e))
                confirm=st.checkbox('이 전략을 현재 목록에서 삭제합니다. 과거 기록은 보존됩니다.',key='delete_confirm'+code)
                if st.button('전략 삭제',disabled=not confirm,key='delete_strategy'+code):
                    try:apply(m.delete_strategy(ws(),code),'전략을 삭제했습니다.')
                    except DataError as e:st.error(str(e))
        with tabs[1]:
            h=st.session_state.holdings;codes=h.strategy.drop_duplicates().tolist()
            if not codes:st.info('전략 관리에서 전략을 먼저 추가하세요.')
            else:
                code=st.selectbox('전략',codes,key='asset_strategy');sub=h[h.strategy.eq(code)].copy()
                st.caption('보유수량은 최종 잔고입니다. CASH 수량은 원화 현금 잔액입니다. 후보 종목은 수량 0으로 등록하세요. 역할: LAA 필터 종목은 「필터」, SSO·ISA 매수 종목은 「레버리지」(비워 두면 종목명으로 찾습니다). DAA·ISA·일반계좌 1의 현금 몫은 템플릿의 단기채권(153130) 행에 둡니다.')
                labels={'ticker':'티커','name':'종목명','market':'시장','category':'자산 분류','role':'역할','shares':'보유수량','target_pct':'목표비중 (%)'}
                shown=sub[list(labels)].rename(columns=labels)
                with st.form('edit_assets'+code+str(st.session_state.revision)):
                    edited=st.data_editor(shown,hide_index=True,use_container_width=True,disabled=['티커','시장'],column_config={'자산 분류':st.column_config.SelectboxColumn(options=list(dict.fromkeys(m.CATEGORIES+sub.category.tolist()))),'보유수량':st.column_config.NumberColumn(min_value=0.,format='localized'),'목표비중 (%)':st.column_config.NumberColumn(min_value=0.,max_value=100.,format='%.2f')})
                    st.caption('목표비중은 리밸런싱 2단계에서 확정하면 앱이 써 넣어요. 손으로 정하는 건 LAA 고정 비중(분기 말 복원 기준)뿐이에요.')
                    if st.form_submit_button('보유수량·목표비중 적용'):
                        try:
                            updated=h.copy();updated.loc[sub.index,['name','category','role','shares','target_pct']]=edited[['종목명','자산 분류','역할','보유수량','목표비중 (%)']].to_numpy()
                            st.session_state.demo=False;apply({'holdings':m.validate_holdings(updated)},'수량과 목표비중을 적용했습니다.')
                        except DataError as e:st.error(str(e))
                if checkup.uses_target(code) and abs(sub.target_pct.sum()-100)>.01:st.warning('LAA 고정 비중 합계가 100%가 아닙니다. 분기 말 복원 전에 조정하세요.')
                if m.GOLD_TICKER not in set(sub.ticker) and st.button('금 현물(g) 항목 추가',key='add_gold'+code,help='국제 금시세(달러/온스) × 원/달러 ÷ 31.1035로 1g 가격을 추정합니다. 추가한 뒤 보유수량에 g 수를 입력하세요.'):
                    try:apply({'holdings':m.add_asset(h,code,m.GOLD_ASSET)},'금 현물 항목을 추가했습니다. 보유수량에 g 수를 입력하세요.')
                    except DataError as e:st.error(str(e))
                with st.expander('종목 검색·추가',expanded=False):
                    asset=picker('settings'+code)
                    with st.form('asset_add'+code):
                        shares=st.number_input('추가할 보유수량',min_value=0.,step=1.,format='%.4f');target=st.number_input('추가할 목표비중 (%)',min_value=0.,max_value=100.,step=1.)
                        if st.form_submit_button('전략에 종목 추가'):
                            try:apply({'holdings':m.add_asset(h,code,asset,shares,target)},'종목을 추가했습니다.')
                            except DataError as e:st.error(str(e))
                options=sub.loc[sub.ticker.ne('CASH'),'ticker'].tolist()
                if options:
                    ticker=st.selectbox('삭제할 종목',options,key='delete_asset_select'+code)
                    if st.button('종목 삭제',key='delete_asset'+code):
                        try:apply({'holdings':m.delete_asset(h,code,ticker)},'종목을 삭제했습니다.')
                        except DataError as e:st.error(str(e))
        with tabs[2]:
            try:template=load_template()
            except (OSError,ValueError,DataError) as e:template=None;st.error(f'템플릿을 읽지 못했습니다: {e}')
            if template:
                st.caption(f'{template["name"]} · 시작일 {template["effective_date"]} · 계좌별 전략 매핑입니다. 보유 수량은 바꾸지 않고, 전략 규칙·종목 목록·고정 목표 비중만 맞춥니다.')
                table(mapping_table(template))
                if st.button('적용하면 바뀌는 내용 미리 보기'):
                    try:st.session_state.template_preview=apply_template(st.session_state.holdings,st.session_state.strategies,st.session_state.strategy_versions,template)
                    except DataError as e:st.error(str(e))
                preview=st.session_state.get('template_preview')
                if preview:
                    table(preview[3])
                    st.caption('금 현물(GC=F) 수량은 g ÷ 31.1035(트로이온스)로 입력하세요. 새 종목은 수량 0으로 들어가니 실제 수량을 「종목·수량·비중」에서 입력하세요.')
                    ok=st.checkbox('위 내용을 확인했습니다. 이전 전략 설정은 전략 이력에 보관됩니다.',key='template_confirm')
                    if st.button('2027 템플릿 적용',disabled=not ok,type='primary'):
                        h,conf,versions,_=st.session_state.pop('template_preview')
                        st.session_state.demo=False
                        apply({'holdings':h,'strategies':conf,'strategy_versions':versions},'2027 전략 템플릿을 적용했습니다.')
        with tabs[3]:
            st.caption('기존 Apps Script 연결과 Sheets 저장·충돌 확인 방식은 유지됩니다.')
            if connected and st.button('최신 원장 미리보기'):
                try:st.session_state.preview=load_workspace(remote['SHEETS_WEBAPP_URL'],remote['SHEETS_SECRET'])
                except DataError as e:st.error(str(e))
            if st.session_state.get('preview'):
                data,token=st.session_state.preview;table(data['holdings'])
                if st.button('미리 본 원장 적용'):
                    st.session_state.token=token;st.session_state.demo=False;data=st.session_state.pop('preview')[0];apply(data,'원장을 적용했습니다.',save=False)
            file=st.file_uploader('보유내역 CSV·TSV',type=['csv','tsv'])
            if file and st.button('보유내역 가져오기'):
                try:st.session_state.demo=False;apply({'holdings':m.validate_holdings(parse_table(file.getvalue()))},'보유내역을 가져왔습니다.',save=False)
                except DataError as e:st.error(str(e))
            backup=st.file_uploader('전체 백업 JSON',type=['json'])
            if backup and st.button('백업 복원'):
                try:st.session_state.demo=False;apply(restore_backup(backup.getvalue()),'백업을 복원했습니다.',save=False)
                except DataError as e:st.error(str(e))
            st.markdown('<b>시트 내보내기</b>',unsafe_allow_html=True)
            selected=st.selectbox('내보낼 시트',TABLES,key='export_table');table(st.session_state[selected])
            st.download_button('CSV 다운로드',to_csv_bytes(st.session_state[selected]),selected+'.csv','text/csv')

st.caption(f'앱 버전 {APP_VERSION} · {SAVE_CHECK}')

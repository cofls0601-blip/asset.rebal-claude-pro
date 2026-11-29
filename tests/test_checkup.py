import unittest
import pandas as pd
from streamlit_app.checkup import check, describe
from streamlit_app.data import normalize_holdings, normalize_strategies


def holdings(rows):
    cols=['strategy','account','ticker','name','market','category','role','target_pct','shares']
    return normalize_holdings(pd.DataFrame([dict(zip(cols,r)) for r in rows]))


class CheckupTests(unittest.TestCase):
    def test_target_sum_roles_and_gold(self):
        h=holdings([('SSO','일반계좌 2','SSO','SSO','US','선진국 주식','-10% 트리거',30,1),('SSO','일반계좌 2','QQQ','QQQ','US','선진국 주식','',100,1),
                    ('SSO','일반계좌 2','CASH','현금','KR','현금','현금',0,0),('GOLD','금 현물','GC=F','금','US','금','',100,1)])
        out={r['code']:r for r in check(h)}
        self.assertEqual(out['SSO']['status'],'확인')  # SSO's target column is written by the app, so its sum is not checked
        texts=' '.join(' '.join(i[1:]) for i in out['SSO']['issues'])
        self.assertNotIn('130%',texts);self.assertIn('「-10% 트리거」',texts)
        laa=holdings([('LAA','과세','379780','S&P500','KR','선진국 주식','',60,1),('LAA','과세','CASH','현금','KR','현금','현금',30,0)])
        self.assertIn('고정 비중 합계가 90%',check(laa)[0]['issues'][0][1])  # LAA restores these at quarter end
        self.assertIn('GOLD_G',' '.join(' '.join(i[1:]) for i in out['GOLD']['issues']))
        self.assertEqual([r['code'] for r in check(h)],['GOLD','SSO'])  # 문제 before 확인

    def test_digit_ticker_marked_us(self):
        h=holdings([('HANA','일반계좌 1','5930','삼성전자','US','신흥국 주식','보유',100,1)])
        self.assertIn('6자리',check(h)[0]['issues'][0][2])

    def test_clean_account_and_rule_sentence(self):
        h=holdings([('ISA','ISA','225040','S&P 2배','KR','선진국 주식','레버리지',100,1),('ISA','ISA','CASH','현금','KR','현금','현금 대기',0,0)])
        s=normalize_strategies(pd.DataFrame([dict(code='ISA',rule='isa_trend',params_json='{"mode":"trend","signal":"SPY"}',account='ISA')]))
        r=check(h,s)[0]
        self.assertEqual((r['status'],r['judged']),('정상',True));self.assertIn('SPY가 10개월 평균선 위면',r['rule'])
        self.assertIn('보유만',describe('HANA',{}))

    def test_price_missing_and_large_gap_use_the_view(self):
        h=holdings([('GSM','연금','133690','나스닥100','KR','선진국 주식','후보',80,1),('GSM','연금','CASH','현금','KR','현금','현금 대기',20,0)])
        v=h.assign(value=[100.,0.],weight=[100.,0.])
        self.assertEqual(check(h,view=v)[0]['issues'],[])  # a gap to the sheet target is no longer a finding; the monthly judgment covers it
        v2=h.assign(value=[float('nan'),0.],weight=[float('nan'),float('nan')])
        self.assertIn('가격을 못 불러온',check(h,view=v2)[0]['issues'][0][1])

    def test_shared_account_name(self):
        h=holdings([('HANA','일반계좌 1','CASH','현금','KR','현금','현금',100,0),('EM','일반계좌 1','CASH','현금','KR','현금','현금',100,0)])
        self.assertTrue(all(any('같은 계좌 이름' in i[1] for i in r['issues']) for r in check(h)))



class RoleTests(unittest.TestCase):
    def test_suggested_roles_per_strategy(self):
        from streamlit_app.checkup import roles_for,role_kind
        laa=holdings([('LAA','과세','368590','RISE 미국나스닥100','KR','선진국 주식','',25,1),('LAA','과세','308620','국채','KR','선진국 채권','',75,1),('LAA','과세','CASH','현금','KR','현금','현금',0,0)])
        self.assertEqual(roles_for(laa,'LAA',{}),{'368590':'필터','308620':'고정','CASH':'현금'})
        daa=holdings([('DAA','과세','133690','나스닥','KR','선진국 주식','',0,1),('DAA','과세','308620','국채','KR','선진국 채권','',0,1),('DAA','과세','153130','단기채','KR','현금','현금',0,1)])
        self.assertEqual(roles_for(daa,'DAA',{'offense':['133690','308620'],'defense':'308620','cash':'153130'}),{'133690':'공격','308620':'공격·방어','153130':'현금 대기'})
        sso=holdings([('SSO','일반2','SSO','SSO','US','선진국 주식','-10% 트리거',70,1),('SSO','일반2','CASH','현금','KR','현금','',30,0)])
        self.assertEqual(roles_for(sso,'SSO',{}),{'SSO':'레버리지','CASH':'현금 대기'})
        self.assertEqual(role_kind('GOLD',{}),'HOLD')
        left=holdings([('DAA','과세','245350','유로스탁스','KR','선진국 주식','필터',0,1)])  # LAA leftover after the 2027 template
        self.assertEqual(roles_for(left,'DAA',{'offense':['133690'],'defense':'308620'}),{'245350':'정리'})

    def test_unset_and_conflicting_roles(self):
        h=holdings([('SSO','일반2','SSO','SSO','US','선진국 주식','레버리지',70,1),('SSO','일반2','UPRO','UPRO','US','선진국 주식','레버리지',0,1),('SSO','일반2','CASH','현금','KR','현금','',30,0)])
        out=check(h)[0];titles=[i[1] for i in out['issues']]
        self.assertEqual(out['status'],'문제');self.assertIn('레버리지 종목이 여러 개예요',titles);self.assertIn('역할을 정해 주세요',titles)

    def test_roles_choose_daa_and_gsm_members(self):
        from datetime import date
        from streamlit_app import rules
        import numpy as np
        idx=pd.bdate_range(end='2026-11-30',periods=400)
        def fetch(t,m,day):return pd.Series(np.linspace(100,200 if t!='308620' else 120,400),index=idx)
        v=pd.DataFrame([dict(strategy='GSM',ticker=t,name=t,role=r,close=c,sma10=s,return12=q,weight=w,target_pct=0.,value=1.) for t,r,c,s,q,w in
                        [('A','후보',10,9,5.,50.),('B','',10,9,50.,0.),('CASH','현금 대기',1,None,None,50.)]])
        d=rules.check_gsm(v,date(2026,11,30),fetch,{})
        self.assertEqual(d['targets']['A'],80.);self.assertEqual(d['targets']['B'],0.)  # B is not a 후보, so its higher return is ignored


class KspTests(unittest.TestCase):
    def test_ksp_waits_for_the_2027_template(self):
        from datetime import date
        from streamlit_app import rules
        v=pd.DataFrame([dict(strategy='KSP',ticker='CASH',name='현금',role='현금',close=1.,sma10=None,return12=None,weight=100.,target_pct=100.,value=1.),
                        dict(strategy='EM',ticker='005930',name='삼성전자',role='',close=1.,sma10=None,return12=None,weight=100.,target_pct=100.,value=1.)])
        out={d['code']:d for d in rules.evaluate(v,date(2026,11,30),None)}
        self.assertEqual(out['KSP']['status'],'판정 없음');self.assertIn('2027',out['KSP']['headline'])
        self.assertEqual(out['EM']['status'],'판정 없음')
        self.assertFalse(check(holdings([('KSP','하나','CASH','현금','KR','현금','현금',100,0)]))[0]['judged'])
        self.assertIn('국내 주식 50%',describe('KSP',{'mode':'kr_half','kr_share':50}))


if __name__=='__main__':unittest.main()


class SideRoleTests(unittest.TestCase):
    """보유 is left alone; 현금 대용 counts as cash, real cash is used first, substitutes are never bought."""
    def run_sso(self,rows):
        from datetime import date
        import numpy as np
        from streamlit_app import rules
        idx=pd.bdate_range(end='2026-11-30',periods=300)
        def fetch(t,m,day):return pd.Series(np.linspace(100,200,300),index=idx)  # SPY at its high → base 70/30
        v=pd.DataFrame([dict(strategy='SSO',ticker=t,name=t,role=r,weight=w,value=w*1e6,target_pct=0.,close=1.,fx=1.,sma10=None,return12=None) for t,r,w in rows])
        return {d['code']:d for d in rules.evaluate(v,date(2026,11,30),fetch)}['SSO']

    def test_hold_is_untouched_and_substitute_sold_after_cash(self):
        d=self.run_sso([('SSO','레버리지',30.),('VOO','보유',40.),('CASH','현금 대기',10.),('SHV','현금 대용',20.)])
        t=d['targets']
        self.assertAlmostEqual(t['VOO'],40.);self.assertAlmostEqual(t['SSO'],42.)  # 70% of the 60% outside VOO
        self.assertAlmostEqual(t['CASH'],0.);self.assertAlmostEqual(t['SHV'],18.)  # cash share 18: real cash goes first
        self.assertIn('VOO는 그대로',d['headline']);self.assertIn('SHV 일부 매도',d['headline'])

    def test_growing_cash_stays_as_real_cash(self):
        t=self.run_sso([('SSO','레버리지',80.),('CASH','현금 대기',0.),('SHV','현금 대용',20.)])['targets']
        self.assertAlmostEqual(t['SSO'],70.);self.assertAlmostEqual(t['SHV'],20.);self.assertAlmostEqual(t['CASH'],10.)

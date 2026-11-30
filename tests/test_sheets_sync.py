import copy
import json
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest.mock import Mock
import requests
import pandas as pd
from streamlit_app.sheets_sync import load_workspace, save_workspace, SheetsError
from streamlit_app.ledger import backup_bytes, empty_workspace, parse_table
from streamlit_app.data import normalize_holdings
from test_manual import ws as make_workspace

def run(): return None
def ws(_): return make_workspace()

URL='https://script.google.com/macros/s/test_deployment/exec'
SECRET='test-only-'+'x'*32


class Transport:
    def __init__(self, workspace):
        self.payload=json.loads(backup_bytes(workspace));self.token='base';self.last=None;self.calls=[];self.lose_response=False
    def post(self,url,**kwargs):
        self.calls.append((url,kwargs));body=kwargs['json']
        if body['action']=='save':
            if self.last==body['request_id']:
                result={'ok':True,'token':self.token,'request_id':self.last}
            elif body['expected_token']!=self.token:
                result={'ok':False,'error':'conflict'}
            else:
                self.payload=copy.deepcopy(body['workspace']);self.token='saved';self.last=body['request_id']
                if self.lose_response:self.lose_response=False;raise requests.Timeout('fake timeout')
                result={'ok':True,'token':self.token,'request_id':self.last}
        else:result={'ok':True,'workspace':copy.deepcopy(self.payload),'token':self.token}
        response=Mock();response.json.return_value=result;return response


class SheetsTests(unittest.TestCase):
    def test_leading_zero_and_parentheses_survive_sync(self):
        r=run();workspace=ws(r)
        workspace['holdings'].loc[0,['ticker','name']]=['069500','TIGER 200(합성)']
        transport=Transport(empty_workspace())
        token=save_workspace(URL,SECRET,workspace,'base',transport=transport)
        restored,_=load_workspace(URL,SECRET,transport=transport)
        self.assertEqual(token,'saved');self.assertEqual(restored['holdings'].ticker.iloc[0],'069500')
        self.assertEqual(restored['holdings'].name.iloc[0],'TIGER 200(합성)')
        self.assertTrue(all('secret' not in url and 'params' not in args for url,args in transport.calls))

    def test_lost_ack_retry_uses_same_id(self):
        workspace=ws(run());transport=Transport(empty_workspace());transport.lose_response=True
        with self.assertRaises(SheetsError):save_workspace(URL,SECRET,workspace,'base',transport=transport)
        self.assertEqual(save_workspace(URL,SECRET,workspace,'base',transport=transport),'saved')
        ids=[a['json']['request_id'] for _,a in transport.calls if a['json']['action']=='save']
        self.assertEqual(ids[0],ids[1])

    def test_conflict_does_not_overwrite_remote(self):
        transport=Transport(empty_workspace());transport.token='newer'
        with self.assertRaisesRegex(SheetsError,'시트가 바뀌었습니다'):save_workspace(URL,SECRET,ws(run()),'base',transport=transport)
        self.assertIsNone(transport.last)

    def test_csv_leading_zero_and_literal_search(self):
        frame=ws(run())['holdings'];frame.loc[0,['ticker','name']]=['069500','TIGER 200(합성)']
        restored=normalize_holdings(parse_table(frame.to_csv(index=False)))
        self.assertEqual(restored.ticker.iloc[0],'069500')
        self.assertTrue(restored.name.str.contains('(합성)',regex=False).iloc[0])

    def test_backend_transaction_contract(self):
        if not shutil.which('node'):self.skipTest('Node.js is required for Apps Script mock contract tests')
        path=Path(__file__).with_name('test_apps_script.js')
        result=subprocess.run(['node',str(path)],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)

if __name__=='__main__':unittest.main()



class PlainTextSheetTests(unittest.TestCase):
    """Mimic the real sheet: cells are formatted as plain text, so numbers and booleans come back as text,
    and the Apps Script rolls the save back when the read-back differs from what was sent."""
    def sheet(self,v):
        if isinstance(v,bool):return 'TRUE' if v else 'FALSE'
        if isinstance(v,float):return str(int(v)) if v.is_integer() else repr(v)
        if isinstance(v,int):return str(v)
        if isinstance(v,dict):return {k:self.sheet(x) for k,x in v.items()}
        if isinstance(v,list):return [self.sheet(x) for x in v]
        return v

    def test_save_survives_a_plain_text_sheet(self):
        w=make_workspace();w['holdings']['shares']=w['holdings']['shares'].astype(float)
        w['holdings'].loc[w['holdings'].ticker.eq('CASH'),'shares']=12345678.123456789
        w['snapshots']=pd.DataFrame([dict(date='2026-11-25',strategy='GSM',value=1234.5,revision=1)]).reindex(columns=w['snapshots'].columns)
        t=Transport(empty_workspace());original=t.post
        def post(url,**kwargs):
            body=kwargs['json']
            if body['action']=='save' and self.sheet(body['workspace']['tables'])!=body['workspace']['tables']:
                return Mock(raise_for_status=lambda:None,json=lambda:{'ok':False,'error':'save_failed_retry'})
            return original(url,**kwargs)
        self.assertEqual(save_workspace(URL,SECRET,w,'base',transport=Mock(post=post)),'saved')
        restored,_=load_workspace(URL,SECRET,transport=t)
        self.assertEqual(restored['holdings'].ticker.iloc[0],w['holdings'].ticker.iloc[0])
        self.assertAlmostEqual(float(restored['holdings'].loc[restored['holdings'].ticker.eq('CASH'),'shares'].iloc[0]),12345678.1235,places=3)
        self.assertTrue(bool(restored['strategies'].active.iloc[0]))


class LongDecimalTests(unittest.TestCase):
    def test_long_decimal_weights_do_not_fail_the_read_back_check(self):
        """2026-11-30: a month-end close wrote the sheet, but the app's own check compared unrounded weights
        (5.123456789012) with the encoded ones (5.123456789) and reported a failure; the stale version then
        made the next save a 'conflict'."""
        w=make_workspace()
        w['snapshots']=pd.DataFrame([dict(date='2026-11-28',strategy='SSO',value=21459123.4567,weight_pct=8.765432109876,account_weight_pct=5.123456789012,revision=1)]).reindex(columns=w['snapshots'].columns)
        t=Transport(empty_workspace())
        self.assertEqual(save_workspace(URL,SECRET,w,'base',transport=t),'saved')
        self.assertEqual(save_workspace(URL,SECRET,w,'saved',transport=t),'saved')  # the next save is not a conflict
        restored,_=load_workspace(URL,SECRET,transport=t)
        self.assertAlmostEqual(float(restored['snapshots'].account_weight_pct.iloc[0]),5.123456789012,places=11)


class ErrorDetailTests(unittest.TestCase):
    def test_script_detail_becomes_a_readable_location(self):
        reply={'ok':False,'error':'save_failed_retry','detail':{'stage':'verify','table':'Holdings','row':5,'column':'shares','sent':'number','sheet':'text'}}
        t=Mock(post=lambda url,**k:Mock(raise_for_status=lambda:None,json=lambda:reply))
        with self.assertRaisesRegex(SheetsError,'Holdings 탭 5번째 줄 「shares」 칸.*보낸 값 숫자, 시트 값 글자'):save_workspace(URL,SECRET,make_workspace(),'base',transport=t)
        reply['detail']={'stage':'write','message':'Data validation violated'}
        with self.assertRaisesRegex(SheetsError,'시트에 쓰는 중 오류: Data validation violated'):save_workspace(URL,SECRET,make_workspace(),'base',transport=t)
        reply.pop('detail')
        with self.assertRaisesRegex(SheetsError,'^저장 완료를 확인하지 못했습니다. 같은 작업을 재시도하세요$'):save_workspace(URL,SECRET,make_workspace(),'base',transport=t)


class SheetLayoutTests(unittest.TestCase):
    def test_korean_headers_round_trip(self):
        w=make_workspace();w['actions']=pd.DataFrame([dict(date='2026-11-28',account='하나',side='매수',name='KODEX 200',actual_shares=3,
                                                          actual_price=40000,actual_amount=120000,strategy='KSP',ticker='069500',extra_note='x')])
        t=Transport(empty_workspace());save_workspace(URL,SECRET,w,'base',transport=t)
        cols=t.payload['columns']
        self.assertEqual(cols['holdings'][:5],['계좌','코드','종목명','종목코드','수량'])
        self.assertEqual(cols['snapshots'][:6],['날짜','계좌','종목명','수량','평가액','전체 비중(%)'])
        self.assertEqual(cols['cashflows'][:4],['날짜','계좌','금액','메모'])
        self.assertNotIn('계획 수량',cols['actions'])          # empty optional column left out
        self.assertEqual(cols['actions'][-1],'extra_note')     # unknown filled column kept at the end
        self.assertEqual(t.payload['tables']['holdings'][0]['종목코드'],w['holdings'].ticker.iloc[0])
        restored,_=load_workspace(URL,SECRET,transport=t)
        self.assertEqual(list(restored['holdings'].columns[:3]),['strategy','account','ticker'])
        self.assertEqual(restored['actions'].actual_price.astype(float).tolist(),[40000.])

    def test_english_headers_still_load(self):
        t=Transport(make_workspace())  # an older sheet written before the Korean layout
        restored,_=load_workspace(URL,SECRET,transport=t)
        self.assertFalse(restored['holdings'].empty)

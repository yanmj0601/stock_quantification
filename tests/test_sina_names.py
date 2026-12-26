"""新浪中文名称解析、补齐和降级行为。"""
import pytest
from evoquant.domain import Market
from evoquant.services.instruments import InstrumentMaster, InstrumentRecord
from evoquant.storage import PostgreSQLStore


def record(symbol='AAPL', name_zh='Apple'):
    return InstrumentRecord(symbol, Market.US, 'Apple Inc.', name_zh, 'NASDAQ', 'USD', '', 'SP500', True, 1)


def test_refresh_names_preserves_english_and_existing_chinese(monkeypatch):
    from evoquant.providers.sina_names import SinaNameProvider
    monkeypatch.setattr(SinaNameProvider, 'fetch_names', lambda self, symbols: {'AAPL': '苹果', 'MSFT': '微软'})
    store=PostgreSQLStore(); master=InstrumentMaster(store)
    master.upsert_many([record(), record('MSFT', '自定义微软')])
    master.refresh_chinese_names(Market.US, ['AAPL','MSFT'])
    rows={r.symbol:r for r in master.list_by_market(Market.US)}
    assert rows['AAPL'].name_zh=='苹果' and rows['AAPL'].name=='Apple Inc.'
    assert rows['MSFT'].name_zh=='自定义微软'
    master.replace_universe(Market.US,[record()])
    assert master.list_by_market(Market.US)[0].name_zh=='苹果'


def test_name_failure_does_not_fail_index_refresh(monkeypatch):
    from evoquant.providers.sina_names import SinaNameProvider
    def fail(*args): raise TimeoutError('offline')
    monkeypatch.setattr(SinaNameProvider,'fetch_names',fail)
    store=PostgreSQLStore(); master=InstrumentMaster(store)
    master.replace_universe(Market.US,[record()])
    assert master.list_by_market(Market.US)[0].name_zh=='Apple'


def test_sina_parser_accepts_english_and_code_names():
    from evoquant.providers.sina_names import parse_names
    result=parse_names('var hq_str_gb_aapl="苹果,1,2";\nvar hq_str_gb_brk$b="伯克希尔B,1";\n'
                       'var hq_str_gb_msft="Microsoft,1";var hq_str_gb_fake="恶意名称,1";',
                       ['AAPL','BRK-B','MSFT'])
    assert result=={'AAPL':'苹果','BRK-B':'伯克希尔B','MSFT':'Microsoft'}


def test_manual_add_automatically_fills_chinese(monkeypatch):
    from evoquant.providers.sina_names import SinaNameProvider
    from evoquant.services.manual_instruments import ManualInstrumentService
    from test_manual_instruments import ManualProvider
    monkeypatch.setattr(SinaNameProvider,'fetch_names',lambda self,symbols:{'AAPL':'苹果'})
    store=PostgreSQLStore()
    ManualInstrumentService(store).add(Market.US,'AAPL',ManualProvider())
    assert InstrumentMaster(store).list_by_market(Market.US)[0].name_zh=='苹果'


def test_daily_job_fills_names(monkeypatch):
    from evoquant.providers.sina_names import SinaNameProvider
    from evoquant.services.bar_sync import BarSyncJobService
    from test_manual_instruments import ManualProvider
    monkeypatch.setattr(SinaNameProvider,'fetch_names',lambda self,symbols:{'AAPL':'苹果'})
    store=PostgreSQLStore(); master=InstrumentMaster(store); master.upsert_many([record()])
    jobs=BarSyncJobService(store)
    job=jobs.create_job(Market.US,mode='incremental')
    assert jobs.run_job(job.id,ManualProvider()).status=='success'
    assert master.list_by_market(Market.US)[0].name_zh=='苹果'


# 保存真实方法用于传输层测试；fixture 默认禁用公网名称查询。
from evoquant.providers.sina_names import SinaNameProvider
_fetch_names = SinaNameProvider.fetch_names


def test_sina_batches_timeout_and_keeps_partial_results(monkeypatch):
    import requests
    calls=[]
    class Response:
        text='var hq_str_gb_aapl="苹果,1";'
        def raise_for_status(self): pass
    class Session:
        def __enter__(self): return self
        def __exit__(self,*args): pass
        def get(self,url,**kwargs):
            calls.append((url,kwargs))
            if len(calls)>1: raise requests.Timeout()
            return Response()
    monkeypatch.setattr(requests,'Session',Session)
    symbols=['AAPL'] + ['X'+str(i) for i in range(100)]
    assert _fetch_names(SinaNameProvider(),symbols)=={'AAPL':'苹果'}
    assert len(calls)==2
    assert len(calls[0][0].split('list=')[1].split(','))==50
    assert calls[0][1]['timeout']==(5,8)
    assert calls[0][1]['headers']['Referer']=='https://finance.sina.com.cn/'


def test_cn_refresh_does_not_query_sina(monkeypatch):
    def fail(*args): raise AssertionError('A股不应请求新浪美股名称')
    monkeypatch.setattr(SinaNameProvider,'fetch_names',fail)
    InstrumentMaster(PostgreSQLStore()).refresh_chinese_names(Market.CN,['000001'])


def test_refresh_stores_english_and_code_names_and_preserves_them_on_index_refresh(monkeypatch):
    monkeypatch.setattr(SinaNameProvider,'fetch_names',lambda self,symbols:{'ADBE':'Adobe','AAMI':'AAMI','EMPTY':''})
    store=PostgreSQLStore(); master=InstrumentMaster(store)
    master.upsert_many([record('ADBE','Adobe Inc.'), record('AAMI','Acadian'), record('EMPTY','Old')])
    master.refresh_chinese_names(Market.US,['ADBE','AAMI','EMPTY'])
    rows={r.symbol:r for r in master.list_by_market(Market.US)}
    assert rows['ADBE'].name_zh=='Adobe'
    assert rows['AAMI'].name_zh=='AAMI'
    assert rows['EMPTY'].name_zh=='Old'
    monkeypatch.setattr(SinaNameProvider,'fetch_names',lambda self,symbols:{})
    master.replace_universe(Market.US,[record('ADBE','Adobe Inc.')])
    assert master.list_by_market(Market.US)[0].name_zh=='Adobe'


def test_manual_english_name_is_preserved(monkeypatch):
    from evoquant.services.manual_instruments import ManualInstrumentService
    from test_manual_instruments import ManualProvider
    monkeypatch.setattr(SinaNameProvider,'fetch_names',lambda self,symbols:{'ADBE':'Adobe'})
    store=PostgreSQLStore()
    ManualInstrumentService(store).add(Market.US,'ADBE',ManualProvider(),name='My Adobe')
    assert InstrumentMaster(store).list_by_market(Market.US)[0].name_zh=='My Adobe'

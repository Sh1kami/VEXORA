"""Full local API+reviewed OCR+Telegram transport integration, offline only."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from vexora.app import create_app
from vexora.config import Config
from vexora.telegram_local import LocalTelegramService
from vexora.screen_monitor import Window

# Deliberately synthetic token/user. Never use a live bot in these tests.
TOKEN = "1234567:fixture_for_offline_test_only"
USER = 123456789


class MemoryStore:
    available = True

    def __init__(self): self.value = None
    def load(self): return copy.deepcopy(self.value)
    def save(self, value): self.value = copy.deepcopy(value)
    def delete(self): self.value = None


class FakeTransport:
    def __init__(self): self.sent = []; self.updates = []; self.calls = []; self.update_id=0

    def call(self, token, method, payload):
        assert token == TOKEN
        self.calls.append(method)
        if method == 'getMe': return {'id':1234567,'is_bot':True,'username':'VexoraOfflineFixtureBot'}
        if method == 'getWebhookInfo': return {'url':''}
        if method == 'getUpdates': return copy.deepcopy(self.updates)
        if method == 'sendMessage':
            self.sent.append(copy.deepcopy(payload))
            return {'message_id':len(self.sent),'chat':{'id':payload['chat_id'],'type':'private'}}
        raise AssertionError(method)

    def receive(self, command, *, chat_type='private', sender=USER, chat=USER):
        self.update_id+=1
        self.updates = [{'update_id':self.update_id,'message':{'date':int(time.time()),'text':command,
                         'from':{'id':sender,'is_bot':False},'chat':{'id':chat,'type':chat_type}}}]


class MockPixels:
    def foreground(self,title): return Window(1,0,0,800,600)
    def capture(self,window,rect,title): return b"header" if rect["y"]==0 else b"rows"


class MockOCR:
    price=4000
    def __init__(self,event): pass
    def read(self,mode,data):
        text="Marketplace" if mode==b"H" else f"Тестовая куртка ${self.price}"
        return [{"text":text,"confidence":95,"min_word_confidence":94}]
    def close(self): pass


def stamp(minutes=0):
    return (datetime.now(timezone.utc)-timedelta(minutes=minutes)).isoformat()


class TelegramAPI(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'local.sqlite3'
        self.store=MemoryStore();self.transport=FakeTransport()
        self.service=LocalTelegramService(self.path.parent/'secured',storage=self.store,transport=self.transport)
        self.app=create_app(Config(self.path,start_monitor=False),telegram_service=self.service,
                            screen_provider_factory=MockPixels,screen_ocr_factory=MockOCR)
        self.c=self.enterContext(TestClient(self.app,base_url='http://localhost',client=('127.0.0.1',40001)))

    def api(self,path,method='GET',data=None,status=200):
        response=self.c.request(method,'/api'+path,**({'json':data} if data is not None else {}))
        self.assertEqual(response.status_code,status,response.text)
        self.assertNotIn(TOKEN,response.text)
        return response.json()

    def pair(self,enable=False):
        result=self.api('/telegram/probe','POST',{'token':TOKEN})
        self.transport.receive(result['command'])
        state=self.api('/telegram/pair','POST',{})
        self.assertTrue(state['configured']);self.assertFalse(state['enabled'])
        if enable:state=self.api('/telegram','PATCH',{'enabled':True})
        return state

    def import_(self,kind,records):return self.api('/import','POST',{'kind':kind,'records':records})

    def catalog(self,item_id,name):
        self.import_('catalog',[{'server':'Phoenix','item_id':item_id,'name':name,'category':'Fixture'}])

    def watch(self,item_id,target=50000):
        self.api('/watchlist/'+item_id,'PUT',{'target_price':target})

    def preview(self,text):return self.api('/ocr/preview','POST',{'server':'Phoenix','text':text})

    def payload(self,preview,minutes=0,confirmed=True):
        return {'server':'Phoenix','capture_hash':preview['capture_hash'],'preview_proof':preview['preview_proof'],
                'mode':preview['mode'],'observed_at':stamp(minutes),'confirmed':confirmed,
                'rows':[{'name':r['name'],'price':r['price'],'quantity':r['quantity']} for r in preview['candidates']]}

    def test_pairing_explicit_test_and_disconnection(self):
        initial=self.api('/telegram');self.assertTrue(initial['available']);self.assertFalse(initial['configured']);self.assertFalse(initial['screen_alerts'])
        self.assertFalse(self.api('/status')['telegram']['configured'])
        self.api('/telegram/test','POST',{},status=400)
        result=self.api('/telegram/probe','POST',{'token':TOKEN})
        self.assertTrue(result['pairing_pending']);self.assertIsNone(self.store.value)
        self.assertFalse(self.transport.sent)
        self.transport.receive(result['command'],chat_type='group')
        self.assertFalse(self.api('/telegram/pair','POST',{})['configured'])
        self.transport.receive(result['command'],chat=USER+1)
        self.assertFalse(self.api('/telegram/pair','POST',{})['configured'])
        self.transport.receive(result['command'])
        state=self.api('/telegram/pair','POST',{})
        self.assertTrue(state['configured']);self.assertFalse(state['enabled']);self.assertNotIn('chat_id',state);self.assertNotIn('code',state)
        self.assertTrue(self.api('/status')['telegram']['configured'])
        self.assertFalse(self.transport.sent)
        self.api('/telegram/test','POST',{})
        self.assertEqual(len(self.transport.sent),1);self.assertEqual(self.transport.sent[0]['chat_id'],USER)
        self.assertTrue(self.api('/telegram','PATCH',{'enabled':True})['enabled'])
        ticket=self.service.delivery_ticket();self.assertIsNotNone(ticket)
        self.assertTrue(self.api('/telegram','PATCH',{'screen_alerts':True})['screen_alerts'])
        self.assertIsNot(ticket,self.service.delivery_ticket())
        self.assertFalse(self.api('/telegram','PATCH',{'enabled':False})['enabled'])
        self.assertIsNone(self.service.delivery_ticket())
        state=self.api('/telegram','DELETE')
        self.assertFalse(state['configured']);self.assertFalse(state['screen_alerts']);self.assertIsNone(self.store.value)
        export=self.c.get('/api/export');self.assertNotIn(TOKEN,export.text)
        backup=self.c.get('/api/backup');self.assertNotIn(TOKEN.encode(),backup.content)
        self.assertNotIn(TOKEN.encode(),self.path.read_bytes())

    def test_screen_monitor_separate_opt_in_and_private_delivery(self):
        self.pair(enable=True)
        self.catalog('coat','Тестовая куртка');self.watch('coat')
        self.api('/settings','PATCH',{'fee_bps':100})
        self.import_('sales',[{'server':'Phoenix','item_id':'coat','sale_id':f's{i}',
                              'price':100000,'sold_at':stamp(i+1)} for i in range(20)])
        start={"server":"Phoenix","title":"Majestic RP","marker":"Marketplace","interval":3,
               "header":{"x":0,"y":0,"width":400,"height":50},"rows":{"x":0,"y":100,"width":700,"height":400},"confirmed":True}
        def wait_event(expected_price):
            deadline=time.monotonic()+12
            while time.monotonic()<deadline:
                rows=self.api('/notifications')
                if any(r.get('source')=='manual:screen-monitor' and r.get('price')==expected_price for r in rows):
                    return
                time.sleep(.1)
            self.fail("Mock screen observation did not become an event")
        MockOCR.price=4000
        self.api('/screen-monitor/start','POST',start)
        wait_event(4000)
        self.api('/screen-monitor/stop','POST')
        self.assertFalse(self.transport.sent)
        self.api('/telegram','PATCH',{'screen_alerts':True})
        MockOCR.price=3900
        self.api('/screen-monitor/start','POST',start)
        wait_event(3900)
        deadline=time.monotonic()+5
        while not self.transport.sent and time.monotonic()<deadline:time.sleep(.1)
        self.api('/screen-monitor/stop','POST')
        self.assertEqual(len(self.transport.sent),1)
        msg=self.transport.sent[0]['text'];self.assertIn('не проверено вручную',msg);self.assertIn('Тестовая куртка',msg);self.assertIn('Доступность объявлений не подтверждена',msg)
        self.assertFalse(self.api('/status')['sources']['live'])
        self.assertFalse(self.api('/telegram','PATCH',{'screen_alerts':False})['screen_alerts'])

    def test_secure_validation_and_local_only(self):
        secret='do_not_echo_credential_'*20
        malformed=self.c.post('/api/telegram/probe',json={'token':secret})
        self.assertEqual(malformed.status_code,422);self.assertNotIn(secret,malformed.text);self.assertNotIn('input',malformed.json())
        invalid=self.c.post('/api/telegram/probe',content=b'{"token":"'+secret.encode(),headers={'Content-Type':'application/json'})
        self.assertEqual(invalid.status_code,422);self.assertNotIn(secret,invalid.text)
        self.assertEqual(self.c.post('/api/telegram/probe',data={'token':TOKEN}).status_code,415)
        self.assertEqual(self.c.post('/api/telegram/probe',json={'token':TOKEN},headers={'Origin':'https://evil.invalid'}).status_code,403)
        self.assertEqual(self.transport.calls,[])
        with patch.dict("os.environ",{"VEXORA_TELEGRAM_TOKEN":TOKEN,"VEXORA_TELEGRAM_CONFIGURED":"0"}):
            cfg_from_env=Config.from_env()
            self.assertTrue(cfg_from_env.telegram_configured)
            self.assertNotIn(TOKEN,repr(cfg_from_env))
        cfg=Config(self.path.with_name('remote.sqlite3'),api_token='x'*48,allowed_hosts=('localhost','remote.invalid'),start_monitor=False)
        with TestClient(create_app(cfg,telegram_service=self.service),base_url='http://remote.invalid',client=('192.0.2.2',1)) as remote:
            self.assertEqual(remote.get('/api/telegram',headers={'Authorization':'Bearer '+'x'*48}).status_code,403)
        for demo,external in [(True,False),(False,True)]:
            cfg=Config(self.path.with_name(f'other-{demo}.sqlite3'),demo=demo,telegram_configured=external,start_monitor=False)
            with TestClient(create_app(cfg,telegram_service=self.service),base_url='http://localhost',client=('127.0.0.1',1)) as gated:
                state=gated.get('/api/telegram').json();self.assertFalse(state['available']);self.assertEqual(state['external'],external)
                self.assertEqual(gated.post('/api/telegram/probe',json={'token':TOKEN}).status_code,403)
        self.assertEqual(self.transport.calls,[])

    def test_only_new_reviewed_fresh_favorites_are_delivered(self):
        self.pair(enable=True)
        self.catalog('jacket','Редкая куртка');self.watch('jacket')
        self.catalog('other','Обычная шапка')
        preview=self.preview('Редкая куртка — $12 000\nОбычная шапка — $900\nПродавец: PRIVATE-NOT-SENT')
        self.assertFalse(self.transport.sent)
        self.api('/ocr/commit','POST',self.payload(preview,confirmed=False),status=422)
        self.assertFalse(self.transport.sent)
        data=self.payload(preview)
        result=self.api('/ocr/commit','POST',data)
        self.assertEqual(result['accepted'],2);self.assertEqual(result['telegram_alerts_queued'],1)
        self.assertEqual(len(self.transport.sent),1)
        msg=self.transport.sent[0]['text'];self.assertIn('Редкая куртка',msg);self.assertIn('Phoenix',msg);self.assertIn('UTC',msg)
        self.assertIn('Доступность объявлений не подтверждена',msg);self.assertNotIn('Обычная шапка',msg);self.assertNotIn('PRIVATE-NOT-SENT',msg)
        self.assertEqual(self.api('/ocr/commit','POST',data)['telegram_alerts_queued'],0)
        stale=self.preview('Редкая куртка — $11 000')
        self.assertEqual(self.api('/ocr/commit','POST',self.payload(stale,minutes=90))['telegram_alerts_queued'],0)
        self.import_('listings',[{'server':'Phoenix','item_id':'jacket','id':'manual-csv','price':1234,'observed_at':stamp()}])
        self.assertEqual(len(self.transport.sent),1)
        for source in ('screen-monitor','manual:screen-monitor','manual:ocr-text','manual:screenshot-ocr'):
            self.api('/import','POST',{'kind':'listings','records':[{'server':'Phoenix','item_id':'jacket','id':'fake','price':99,'observed_at':stamp(),'source':source}]},status=422)
        self.api('/telegram','PATCH',{'enabled':False})
        disabled=self.preview('Редкая куртка — $10 000')
        self.assertEqual(self.api('/ocr/commit','POST',self.payload(disabled))['telegram_alerts_queued'],0)
        self.api('/telegram','PATCH',{'enabled':True})
        self.assertEqual(len(self.transport.sent),1)
        self.assertFalse(self.api('/status')['sources']['live'])
        self.assertEqual(self.c.get('/api/analytics/jacket').json()['stats']['sales_count'],0)


if __name__=='__main__':unittest.main()

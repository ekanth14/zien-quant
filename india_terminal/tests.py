"""Offline acceptance and regression tests for the India replacement."""
import asyncio
from datetime import datetime, timedelta
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from . import actions, data, decision, exchange, indicator_catalog, lab, models, moneyflow, paperbots, scanner, service, validation
from .consolidation import consolidate
from .portfolio_replay import run as replay_portfolio
from .research_execution import affordable_buy, market_fill, volume_reference
from .fleet import Event,Fleet
from .ledger import Ledger
from .market import IST,CONFIG,adjusted_bars,annual_tax,charges_inr,session


def clock(day="2026-11-20",at="10:15"):
    return datetime.fromisoformat(day+"T"+at).replace(tzinfo=IST)


def history(count=560):
    rng = np.random.default_rng(24)
    prices = 220*np.exp(np.cumsum(rng.normal(.001,.012,count)))
    stamp = clock("2026-11-20","15:00").timestamp()
    return [dict(t=stamp-900*(count-i),o=p*.999,h=p*1.012,l=p*.99,c=float(p),v=900000+i*20,
                 closed=True,source="offline test fixture") for i,p in enumerate(prices)]


class IndiaTests(unittest.TestCase):
    def test_calendar(self):
        for day,at,result in (("2026-11-20","09:10","Pre-open"),("2026-11-20","09:15","Open"),
                ("2026-11-21","11:00","Closed"),("2026-11-24","11:00","Holiday"),
                ("2026-02-01","10:00","Open"),("2026-11-08","14:10","Pre-open"),("2026-11-08","14:25","Open"),("2099-01-04","10:00","Calendar unavailable")):
            self.assertEqual(session(clock(day,at))["status"],result)
        self.assertEqual(session(clock(at="15:20"),cas=False)["status"],"Open")
        self.assertEqual(session(clock(at="15:20"),cas=True)["status"],"Closed")
        self.assertEqual([session(clock("2026-12-07",at))["status"] for at in ("15:15","15:29","15:30")],["Open","Open","Closed"])
        self.assertFalse(session(clock(at="14:45"))["mis_entry"])
        self.assertTrue(session(clock(at="15:00"))["square_off"])

    def test_published_fyers_calculator(self):
        # Captured from FYERS Brokerage Calculator on 21 Nov 2026, NSE, Standard.
        # Its displayed Total Charges excludes the separately disclosed DP debit.
        for buy,sell,qty,delivery,intraday in ((100,105,10,9.53,1.09),(199,203,50,69.54,10.70),
                (1000,1500,100,321.55,97.05),(250,248,250,185.73,66.11),(1200,1190,1000,2706.60,470.10)):
            for product,expected in (("CNC",delivery),("MIS",intraday)):
                cost = charges_inr(product,"BUY",buy,qty)["total"]+charges_inr(product,"SELL",sell,qty,dp_due=False)["total"]
                self.assertAlmostEqual(cost,expected,delta=.010001)
        sell = charges_inr("CNC","SELL",100,10)
        self.assertAlmostEqual(sell["total"]-charges_inr("CNC","SELL",100,10,dp_due=False)["total"],14.75)
        self.assertEqual(charges_inr("MIS","BUY",100,1)["stt"],0)

    def test_tax_financial_year(self):
        trade = {"product":"CNC","opened":"2024-02-29","closed":"2025-03-01","net":150000}
        self.assertEqual(annual_tax([trade])[2024]["estimate"],3125)
        self.assertEqual(annual_tax([{**trade,"closed":"2025-02-28"}])[2024]["estimate"],30000)
        self.assertEqual(annual_tax([{**trade,"product":"MIS"}])[2024]["business"],150000)

    def test_corporate_actions_as_of(self):
        b=history(2)[0]
        b.update(t=clock("2026-10-01").timestamp(),c=100,v=100)
        actions=[{"kind":"split","date":"2026-10-05","ratio":2}]
        self.assertEqual(adjusted_bars([b],actions,"2026-10-03")[0]["c"],100)
        later=adjusted_bars([b],actions,"2026-10-07")[0]
        self.assertEqual((later["c"],later["v"],b["c"]),(50,200,100))

    def test_all_strategies_causal(self):
        bars=history()
        for interval, count in (("15m",47),("1d",57)):   # + India (2 gap, 6 daily) + research (1, 4) + popular (5 intraday, 10 daily)
            all_rules,missing=lab.signals(bars,interval)
            self.assertEqual(missing,[])
            self.assertEqual(len(all_rules),count)
            for cut in (331,480):
                part,_=lab.signals(bars[:cut],interval)
                for key,(_,pos) in part.items():
                    self.assertEqual(list(all_rules[key][1][:cut]),list(pos),key)

    def test_execution_uses_prior_volume_and_affordable_whole_shares(self):
        bars=[{"v":10000} for _ in range(20)]+[{"v":0}]
        self.assertEqual(volume_reference(bars,20),10000)
        bars[-1]["v"] = 100000
        self.assertEqual(volume_reference(bars,20),10000)
        qty,buy,fee=affordable_buy(10000,100,10000,"CNC")
        self.assertEqual(qty,99)
        self.assertLessEqual(qty*buy+fee,10000)
        self.assertLess(market_fill(100,qty,10000,"SELL",2),market_fill(100,qty,10000,"SELL"))
        self.assertEqual(affordable_buy(10000,100,20,"CNC"),(0,0.,0.))

    def test_consolidation_respects_session_and_requires_every_source_bar(self):
        start=clock(at="09:15")
        bars=[dict(t=(start+timedelta(minutes=i)).timestamp(),o=100+i,h=102+i,l=99+i,c=101+i,v=10,source="test")
              for i in range(-1,31)]
        completed=consolidate(bars,1,15,clock(at="09:37"))
        self.assertEqual(len(completed),1)
        self.assertEqual((completed[0]["o"],completed[0]["c"],completed[0]["v"]),(100,115,150))
        self.assertEqual(consolidate(bars[:7]+bars[8:],1,15,clock(at="09:37")),[])
        special=clock("2026-11-08","14:20")
        mo=[{**b,"t":special.timestamp()+i*60} for i,b in enumerate(bars[:15])]
        self.assertEqual(consolidate(mo,1,15,special+timedelta(minutes=15))[0]["t"],special.timestamp())

    def test_portfolio_delays_fills_and_preserves_prefix_under_future_data(self):
        days=[clock("2025-01-01","09:15")+timedelta(days=i) for i in range(500)]
        days=[d for d in days if d.weekday()<5]
        series={}
        for symbol in ("AAA","BBB"):
            series[symbol]=[dict(t=d.timestamp(),o=100+i,h=102+i,l=99+i,c=101+i,v=10_000_000,source="fixture")
                            for i,d in enumerate(days)]
        start = days[160].date()
        end = days[250].date()
        sectors={"AAA":"Technology","BBB":"Financials"}
        r=replay_portfolio(series,sectors,"momentum",start,end,1000000)
        extended=replay_portfolio(series,sectors,"momentum",start,days[300].date(),1000000)
        self.assertEqual(r["curve"],extended["curve"][:len(r["curve"])])
        self.assertEqual(r["fills"][0]["day"],days[162].date().isoformat())
        self.assertEqual(r["fills"][0]["side"],"BUY")
        self.assertTrue(all(p["cash"]>=0 for p in r["curve"]))
        self.assertGreater(r["fees"],0)
        self.assertGreater(r["slippage"],0)

    def test_partial_opening_and_missing_previous_session(self):
        def bar(day, minute, close=102):
            dt=clock(day,"09:15")+timedelta(minutes=minute)
            return {"t":dt.timestamp(),"h":close+1,"c":close}
        day,following = "2026-11-19","2026-11-20"
        bars=[bar(day,5),bar(day,10),bar(day,15,110)]
        self.assertEqual(lab.intraday_signals(bars,"5m",15)[-1],0)
        self.assertEqual(lab.intraday_signals([bar(day,0),*bars],"5m",15)[-1],1)
        full=[bar(day,i) for i in range(0,375,15)]
        next_open=bar(following,0,110)
        self.assertEqual(lab.intraday_signals(full+[next_open],"15m")[-1],1)
        self.assertEqual(lab.intraday_signals(full[1:]+[next_open],"15m")[-1],0)
        self.assertEqual(lab.intraday_signals(full+[bar("2026-11-23",0,110)],"15m")[-1],0)

    def test_indicator_catalog_causal(self):
        bars=lab.features(history())
        self.assertTrue(indicator_catalog.available())
        self.assertEqual(indicator_catalog.audit_lookahead(bars,[325,461]),{})

    def test_overfitting_and_purge(self):
        rng=np.random.default_rng(42)
        noise=[validation.probability_of_backtest_overfitting(rng.normal(0,.01,(600,20)))["pbo"] for _ in range(8)]
        self.assertTrue(.35<=np.mean(noise)<=.65)
        sample=rng.normal(0,.01,(600,20));sample[:,3]+=.004
        self.assertLess(validation.probability_of_backtest_overfitting(sample)["pbo"],.1)
        ends=np.minimum(np.arange(120)+4,119)
        for train,test in validation.cpcv_splits(120,6,2,ends,2):
            self.assertFalse(any(any(i<=j<=ends[i] for j in test) for i in train))
            self.assertFalse(set(train)&{j+1 for j in test})

    def test_unverified_lab_never_promotes(self):
        result=lab.run(history(),"1d","CNC",trials=10)
        self.assertEqual(result["timing"]["required"],20*(len(result["rows"])+len(result["missing"]))+1)
        self.assertEqual(result["timing"]["minimum_p"],.1)
        self.assertTrue(all("Insufficient timing shifts" in r["reasons"] for r in result["rows"]))
        self.assertFalse(result["promoted"])
        self.assertTrue(all("Unverified corporate-action coverage" in r["reasons"] for r in result["rows"]))

    def test_flow_shrinks_only_and_overlay_never_buys(self):
        bars=history()
        self.assertTrue(0<=scanner.flow(bars)["multiplier"]<=1)
        self.assertEqual(decision.overlay(bars,"HOLD")["action"],"HOLD")
        self.assertEqual(decision.overlay(bars,"SELL")["action"],"SELL")

    def test_exchange_schema(self):
        csv="SYMBOL,SERIES,DATE1,CLOSE_PRICE,PREV_CLOSE,TURNOVER_LACS,DELIV_PER\nACME,EQ,20-Nov-2026,110,100,2345.2,35"
        self.assertAlmostEqual(exchange.parse_bhav(csv,clock().date())["ACME"]["change"],.1)
        with self.assertRaises(ValueError):
            exchange.parse_bhav(csv,clock("2026-11-19").date())
        fields=[""]*19
        for i,x in ((1,"ACME"),(3,"A"),(4,"EQ"),(5,"100"),(6,"100"),(9,"100"),(18,"0")):
            fields[i]=x
        self.assertTrue(exchange.parse_surveillance(",".join(fields))["ACME"]["surveillance"])

    def test_missing_flags_preserve_closes_and_unknown_surveillance(self):
        close="SYMBOL,SERIES,DATE1,CLOSE_PRICE,PREV_CLOSE,TURNOVER_LACS,DELIV_PER\nACME,EQ,20-Nov-2026,110,100,2345,35"
        def fetch(url):
            if "REG_IND" in url:
                raise FileNotFoundError()
            return close
        with tempfile.TemporaryDirectory() as tmp,patch.object(service,"STATE",Path(tmp)):
            self.assertEqual(exchange.refresh(clock().date(),fetch=fetch),1)
            saved=service.read("exchange.json",{})
            self.assertFalse(saved["surveillance_available"])
            self.assertNotIn("surveillance",saved["symbols"]["ACME"])

    def test_action_import(self):
        record={"symbol":"ACME","source":"https://www.nseindia.com/","verified_from":"2026-01-01",
                "verified_to":"2026-11-20","events":[{"date":"2026-05-21","kind":"split","ratio":2}]}
        self.assertEqual(actions.validate("ACME",record)["events"],record["events"])
        with self.assertRaises(ValueError):
            actions.validate("ACME",{**record,"events":2*record["events"]})

    def test_model_discovery_excludes_decision_only_models(self):
        def reply(port,route,body=None):
            if route=="/api/tags":
                return {"models":[{"name":"chat"},{"name":"decision"}]}
            return {"capabilities":["completion" if body["model"]=="chat" else "decision"]}
        with patch.object(models,"local_json",side_effect=reply):
            self.assertEqual(models.chat_models(),["chat"])

    def test_empty_risk_off_shortlist(self):
        base=dict(symbol="ACME",reasons=[],tier="POTENTIAL",momentum=.3,week=.1,log_turnover=20,atr_pct=.02)
        out=scanner.rank([base],{"nifty":100,"sma50":105,"vix":22,"breadth":1})
        self.assertTrue(out["risk_off"]);self.assertFalse(out["picks"]);self.assertIn("risk_off",base["reasons"])

    def test_debate_failure_and_meta_abstention(self):
        with patch.object(models,"local_json",side_effect=OSError):
            reply=models.assess({"symbol":"ACME"})
            self.assertEqual(reply["verdict"],"REJECT")
            self.assertIsNone(reply["meta"]["mean_p"])
            self.assertFalse(reply["meta_veto"])

    def test_classifier_shadow_and_enforcement(self):
        with patch.object(models,"meta",return_value={"mean_p":.24}), patch.object(models,"debate",return_value={"verdict":"REJECT"}):
            for setting in ("0","1"):
                with patch.dict("os.environ",{"META_ENFORCE":setting}):
                    decision=models.assess({})
                    self.assertEqual(decision["verdict"],"REJECT")
                    self.assertEqual(decision["meta_veto"],setting=="1")


class PaperTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/"journal.db"
        self.book=Ledger(self.path)
        self.now=clock()
        self.book.control("start",self.now)
        self.intent={"symbol":"ACME","product":"MIS","entry":100,"stop":99,"target":102,
                     "tier":"SHORT_TERM","bar_time":123,"expires":clock(at="15:00").isoformat()}
        self.market={"fresh":True,"exclusions":[],"halted":False,"lower":90,"upper":110,
                     "sector":"Energy","adv":1e9,"multiplier":.5}
        self.debate={"verdict":"APPROVE","conviction":7,"meta":{}}

    def entry(self,**updates):
        return self.book.entry({**self.intent,**updates},self.debate,self.market,self.now)

    def test_fill_reconcile_and_duplicate(self):
        self.assertEqual(self.entry(),"APPROVED")
        self.assertEqual(self.entry(),"DUPLICATE")
        t=clock(at="10:16")
        self.book.quote("ACME",dict(t=t.timestamp(),o=97,l=96,h=98,c=97),t,lower=90,upper=110)
        report=self.book.report()
        self.assertFalse(report["positions"]);self.assertEqual(len(report["fills"]),2)
        self.assertEqual(report["trades"][0]["exit"],97)
        self.assertAlmostEqual(report["net"],report["realised"])
        self.assertAlmostEqual(report["net"],-3*report["trades"][0]["qty"]-report["charges"])

    def test_persistent_halt_and_mode(self):
        self.assertEqual(self.entry(),"APPROVED")
        self.book.control("halt",self.now)
        book=Ledger(self.path)
        self.assertTrue(book.controls()["halted"])
        with self.assertRaises(ValueError):book.control("start",self.now)
        book.control("release",self.now)
        with self.assertRaises(ValueError):book.control("start",self.now,mode="OBSERVE")
        with self.assertRaises(ValueError):book.control("start",self.now,mode="LIVE")

    def test_releasing_without_a_halt_changes_nothing(self):
        def journal():
            with self.book.tx() as db:
                return [r[0] for r in db.execute("SELECT kind FROM events WHERE kind IN ('START','STOP','HALT','RELEASE') ORDER BY id")]
        self.book.control("release",self.now)
        self.assertTrue(self.book.controls()["running"])                 # the running bots go on
        self.assertEqual((self.entry(),journal()),("APPROVED",["START"]))
        self.book.control("stop",self.now)
        with self.book.tx() as db:
            generation=db.execute("SELECT max(id) FROM events WHERE kind='STOP'").fetchone()[0]
        self.book.control("release",self.now)
        self.book.control("start",self.now,expected_generation=generation)          # nor does it break off a start
        self.book.control("halt",self.now)
        self.book.control("release",self.now)
        self.assertEqual([self.book.controls()[k] for k in ("halted","running","reason")],[0,0,""])       # after a halt, a start is yours
        self.assertEqual(journal(),["START","STOP","START","HALT","RELEASE"])

    def test_deterministic_vetoes(self):
        cases=[({"fresh":False},"MARKET_CONTROLS"),({"halted":True},"MARKET_CONTROLS"),({"lower":99.5},"BAND_OR_BRACKET"),
               ({"sector":None},"SECTOR_CAP"),({"multiplier":0},"MARGIN")]
        for i,(change,reason) in enumerate(cases):
            result=self.book.entry({**self.intent,"bar_time":i},self.debate,{**self.market,**change},self.now)
            self.assertIn(reason,result)
        for i,(change,reason) in enumerate([({"meta_veto":True},"META_LABEL_SKIP"),({"conviction":5},"DEBATE")],10):
            result=self.book.entry({**self.intent,"bar_time":i},{**self.debate,**change},self.market,self.now)
            self.assertIn(reason,result)
        self.assertFalse(self.book.report()["fills"])

    def test_mis_square_off(self):
        self.entry()
        t=clock(at="15:00")
        self.book.quote("ACME",dict(t=t.timestamp(),o=100,l=100,h=100,c=100),t,lower=90,upper=110)
        self.assertEqual(self.book.report()["trades"][0]["reason"],"square_off")

    def test_circuit_lock_marks_loss_and_persists_breaker(self):
        self.assertEqual(self.entry(),"APPROVED")
        t=clock(at="10:16")
        self.book.quote("ACME",dict(t=t.timestamp(),o=50,l=50,h=50,c=50),t,lower=50,upper=110)
        self.assertTrue(Ledger(self.path).controls()["halted"])
        self.assertEqual(len(self.book.report()["positions"]),1)
        self.assertEqual(len(self.book.report()["fills"]),1)

    @patch.dict(CONFIG["risk"],open_cap=4,sector_cap=2)
    def test_portfolio_limits(self):
        for symbol in ("A","B","C","D"):
            sector = "First" if symbol in ("A","B") else "Second"
            quote={**self.market,"sector":sector,"max_correlation":0}
            self.assertEqual(self.book.entry({**self.intent,"symbol":symbol},self.debate,quote,self.now),"APPROVED")
        vetoes=self.book.entry({**self.intent,"symbol":"A","bar_time":124},self.debate,
                               {**self.market,"sector":"First","max_correlation":.9},self.now)
        for reason in ("ALREADY_LONG","OPEN_CAP","SECTOR_CAP","CORRELATION"):
            self.assertIn(reason,vetoes)

    def test_session_stop_distance_and_cost_limits(self):
        for i,(intent,now,reason) in enumerate([
            (self.intent,clock(at="14:46"),"SESSION"),
            ({**self.intent,"stop":99.8},self.now,"STOP_FLOOR"),
            ({**self.intent,"target":100.01},self.now,"TARGET_BELOW_COSTS")]):
            self.assertIn(reason,self.book.entry({**intent,"bar_time":i},self.debate,self.market,now))
        self.book.control("stop",self.now)
        self.assertIn("INACTIVE",self.entry())

    @patch.dict(CONFIG["risk"],daily_cap=8)
    def test_daily_count_and_recent_loss_gates(self):
        with self.book.tx() as db:
            for i in range(CONFIG["risk"]["daily_cap"]):
                self.book.fill(db,self.now,"ACME","BUY","MIS",100,1,{"total":0})
            for i in range(5):
                trade = dict(symbol="ACME",reason="stop",net=-1,opened=self.now.isoformat(),closed=self.now.isoformat())
                db.execute("INSERT INTO closed(data) VALUES(?)",(json.dumps(trade),))
        rejected=self.entry()
        for reason in ("DAILY_CAP","STOP_GUARD","LOSS_COOLDOWN","LOW_PROFIT"):
            self.assertIn(reason,rejected)

    def test_wallet_halt_and_calendar(self):
        key=paperbots.create(self.book,"NIFTYBEES","SIP",12000,.02,self.now,False)
        paperbots.advance(self.book,key,100,self.now.timestamp(),self.now)
        paperbots.advance(self.book,key,100,self.now.timestamp(),self.now)
        self.assertEqual(paperbots.snapshot(self.book)[0]["fills"],1)
        self.book.control("halt",self.now)
        nxt=clock("2026-11-27")
        paperbots.advance(self.book,key,101,nxt.timestamp(),nxt)
        self.assertEqual(paperbots.snapshot(self.book)[0]["fills"],1)

    def test_a_small_price_move_during_the_debate_does_not_stop_a_trade(self):
        for later,bought in ((100.,True),(100.08,True),(99.92,True),(100.2,False),(99.8,False)):
            with self.subTest(price_after_the_debate=later):
                report = self.replay([100.,later])
                self.assertEqual(bool(report["positions"]),bought,report["vetoes"])
                if not bought:
                    self.assertEqual(report["vetoes"],{"MARKET_CONTROLS":1})
                    continue
                p = report["positions"][0]
                self.assertEqual(p["entry"],later)         # bought at the new price, not the one that was debated
                plan = self.replay([later,later])["positions"][0]
                for k in ("stop","target"):                # and with the bracket that belongs to it
                    self.assertAlmostEqual(p[k],plan[k],places=6)

    def test_a_missing_sector_comes_from_the_nse_lists(self):
        lists = {"ACME":"PSU Bank","OTHER":"Others"}
        for own,listed,expected in (("General","ACME","Financials"),(None,"ACME","Financials"),("Energy","ACME","Energy"),
                                    ("General","OTHER",None),("General","UNLISTED",None)):
            with self.subTest(own=own,listed=listed),patch.object(moneyflow,"sector_map",return_value=lists):
                self.assertEqual(moneyflow.risk_sector(listed,own),expected)
        for name in set(moneyflow.INDUSTRY.values())|{"Bank","PSU Bank","Defence","Insurance","Cap mkts","New-age"}:
            self.assertEqual(name in moneyflow.RISK_SECTOR,name!="Others",name)
        with patch.object(moneyflow,"sector_map",return_value=lists):
            self.assertEqual(self.replay([100.,100.],sector="General")["positions"][0]["sector"],"Financials")
        with patch.object(moneyflow,"sector_map",return_value={}):
            self.assertEqual(self.replay([100.,100.],sector="General")["vetoes"],{"SECTOR_CAP":1})

    def replay(self,asks,sector="Energy"):
        """One poll of a new paper fleet; `asks` are the best selling prices before and after the debate."""
        bars = history(80)
        for i,b in enumerate(bars):
            px = 90+i*.1
            b.update(c=px,h=px+.15,l=px-.2,o=px-.1,t=self.now.timestamp()-(80-i)*900)
        asks,ticker,now = list(asks),"NSE:ACME-EQ",self.now
        class Replay:
            def quotes(inner,tickers): return {ticker:{"price":100.,"stamp":now.timestamp()}}
            def depth(inner,symbol):
                ask = asks.pop(0) if len(asks)>1 else asks[0]
                return dict(ask=ask,bid=ask-.01,lower=90,upper=110,spread=.0001,depth=2e6,imbalance=.3)
            def history(inner,*args): return bars
            def halted(inner): return False
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            book = Ledger(Path(folder)/"ledger.db")
            book.control("start",now,mode="PAPER")
            f = Fleet(book,Replay(),judge=lambda _:self.debate,clock=lambda:now)
            f.selected = [{"symbol":"ACME","sector":sector,"log_turnover":math.log(1e9),"tier":"SHORT_TERM","reasons":[]}]
            snap = {"session_date":now.date().isoformat(),"market_halt":False,
                    "symbols":{"ACME":{"surveillance":False,"circuit_locked":False}}}
            with patch.object(service,"read",side_effect=lambda name,default:snap if name=="controls.json" else default):
                asyncio.run(f.bus.send(Event("Poll","",{})))
            return book.report()

    def test_fleet_replay(self):
        bars=history(80)
        for i,b in enumerate(bars):
            px=90+i*.1
            b.update(c=px,h=px+.15,l=px-.2,o=px-.1,t=self.now.timestamp()-(80-i)*900)
        depth=dict(ask=100.,bid=99.99,lower=90,upper=110,spread=.0001,depth=2e6,imbalance=.3)
        ticker="NSE:ACME-EQ"
        class Replay:
            def quotes(inner,tickers):return {ticker:{"price":100.,"stamp":self.now.timestamp()}}
            def depth(inner,symbol):return depth
            def history(inner,*args):return bars
            def halted(inner):return False
        f=Fleet(self.book,Replay(),judge=lambda _:self.debate,clock=lambda:self.now)
        f.selected=[{"symbol":"ACME","sector":"Energy","log_turnover":math.log(1e9),"tier":"SHORT_TERM","reasons":[]}]
        snap={"session_date":self.now.date().isoformat(),"market_halt":False,"symbols":{"ACME":{"surveillance":False,"circuit_locked":False}}}
        with patch.object(service,"read",side_effect=lambda name,default:snap if name=="controls.json" else default):
            asyncio.run(f.bus.send(Event("Poll","",{})))
        result=self.book.report()
        self.assertTrue(result["positions"],result["vetoes"])
        self.assertGreaterEqual(len(f.bus.health),10)
        for name in ("Signal","TradeIntent","DebateResult","RiskDecision","OrderRequest","Fill","DecisionAudit"):
            self.assertIn(name,result["funnel"])


if __name__=="__main__":
    unittest.main()

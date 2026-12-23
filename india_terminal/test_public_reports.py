import io
import unittest
import zipfile
from datetime import date
from unittest.mock import patch
from urllib.error import HTTPError

from . import exchange, market, service


class Reports(unittest.TestCase):
    def test_calendar_rejects_empty_truncated_and_wrong_year(self):
        rows = [{"tradingDate":f"{day}-2026"} for day in
                ("26-Jan","15-Feb","03-Mar","03-Apr","01-May","26-Jun","15-Aug","02-Oct","10-Nov","25-Dec")]
        self.assertIn("2026-01-26",market.holiday_dates({"CM":rows},2026))
        for payload,year in [({},2027),({"CM":rows[:5]},2026),({"CM":rows},2027)]:
            with self.assertRaises(ValueError):
                market.holiday_dates(payload,year)

    def test_final_cash_zip_fallback_and_date_check(self):
        day = date(2026,12,14)
        url = exchange.BASE+"products/content/sec_bhavdata_full_14122026.csv"
        data = ("TradDt,Sgmt,Src,SctySrs,TckrSymb,PrvsClsgPric,OpnPric,HghPric,LwPric,ClsPric,TtlTradgVol,TtlTrfVal\n"
                "2026-12-14,CM,NSE,EQ,ACME,99,100,104,98,102,5000,502300\n")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf,"w") as z:
            z.writestr(exchange.udiff_url(day).split("/")[-1][:-4],data)
        with patch.object(exchange,"_bytes",side_effect=[HTTPError(url,404,"",None,None),buf.getvalue()]):
            row = exchange.parse_bhav(exchange.download(url),day)["ACME"]
        self.assertAlmostEqual(row["turnover"],502300)
        self.assertIsNone(row["delivery_pct"])
        self.assertIn("UDiFF",row["source"])
        with self.assertRaises(ValueError):
            exchange.udiff(buf.getvalue(),date(2026,12,11))

    def test_recent_public_bars_cannot_disappear_from_verification(self):
        bars = [{"source":"FYERS","t":1797219900}]*400 + [{"source":"NSE bhavcopy","t":1797306300}]
        with patch.object(service,"records",return_value=bars),patch.object(service,"read",return_value={}):
            series,issue = service.research_history("ACME","1d")
        self.assertEqual(len(series),401)
        self.assertIn("broker",issue)

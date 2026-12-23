/*
 * ZILLERS India -> QuantConnect LEAN cross-check (Apache-2.0 LEAN engine, run locally in WSL).
 *
 * Reads a job file (path in ZILLERS_LEAN_JOB) produced by india_terminal/lean_bridge.py: one NSE stock, the
 * ZILLERS Lab's entry signals for one strategy, and each trade's bracket (stop %, target %, session limit).
 * LEAN then executes those entries with ITS OWN engine: daily NSE bars, market-on-open entries, stop-market and
 * limit bracket orders, a time exit, Zerodha's Indian fee model and LEAN's portfolio accounting. The closed
 * trades are written to the job's output file so ZILLERS can compare them with its own Lab results.
 * Paper research only: no brokerage connection exists in this algorithm.
 */
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using Newtonsoft.Json;
using QuantConnect;
using QuantConnect.Algorithm;
using QuantConnect.Brokerages;
using QuantConnect.Data;
using QuantConnect.Orders;
using QuantConnect.Orders.Fees;
using QuantConnect.Securities;

namespace Zillers
{
    /// <summary>NSE delivery (CNC) charges from config/india.json, the same schedule as india_terminal.market.charges_inr:
    /// brokerage (capped), STT both sides, exchange, SEBI and IPFT fees, stamp duty on buys, DP charge on sells, GST.</summary>
    public class ZillersFeeModel : FeeModel
    {
        public class Rates
        {
            public decimal brokerage { get; set; }
            public decimal brokerage_cap { get; set; }
            public decimal stt_buy { get; set; }
            public decimal stt_sell { get; set; }
            public decimal stamp { get; set; }
            public decimal exchange { get; set; }
            public decimal sebi { get; set; }
            public decimal ipft { get; set; }
            public decimal dp { get; set; }
            public decimal gst { get; set; }
        }

        private readonly Rates _r;
        public ZillersFeeModel(Rates rates) { _r = rates; }

        public override OrderFee GetOrderFee(OrderFeeParameters parameters)
        {
            var signed = parameters.Order.GetValue(parameters.Security);
            var sell = signed < 0;
            var value = Math.Abs(signed);
            var brokerage = Math.Min(_r.brokerage_cap, value * _r.brokerage);
            var stt = value * (sell ? _r.stt_sell : _r.stt_buy);
            var exchange = value * _r.exchange;
            var sebi = value * _r.sebi;
            var ipft = value * _r.ipft;
            var stamp = sell ? 0m : value * _r.stamp;
            var dp = sell ? _r.dp : 0m;
            var gst = (brokerage + exchange + sebi + ipft + dp) * _r.gst;
            var total = Math.Round(brokerage + stt + exchange + sebi + ipft + stamp + dp + gst, 2, MidpointRounding.AwayFromZero);
            return new OrderFee(new CashAmount(total, Currencies.INR));
        }
    }

    public class ZillersSignalAlgorithm : QCAlgorithm
    {
        private class Job
        {
            public string symbol { get; set; }
            public string start { get; set; }
            public string end { get; set; }
            public decimal notional { get; set; }
            public int max_sessions { get; set; }
            public string output { get; set; }
            public ZillersFeeModel.Rates fees { get; set; }
            public List<Entry> trades { get; set; }
        }

        private readonly ZerodhaFeeModel _zerodha = new ZerodhaFeeModel();   // LEAN's built-in schedule, reported alongside
        private decimal _entryZerodha;

        private class Entry
        {
            public string signal { get; set; }
            public decimal stop { get; set; }
            public decimal target { get; set; }
        }

        private Job _job;
        private Symbol _symbol;
        private Dictionary<DateTime, Entry> _entries;
        private readonly List<Dictionary<string, object>> _closed = new List<Dictionary<string, object>>();

        // State of the one open trade (the Lab never overlaps trades).
        private Entry _active;
        private OrderTicket _entry, _stop, _take, _timeExit;
        private decimal _qty, _entryPrice, _entryFee;
        private DateTime _entryTime;
        private string _signal;
        private int _sessions;

        private static DateTime Day(string yyyymmdd) => DateTime.ParseExact(yyyymmdd, "yyyyMMdd", CultureInfo.InvariantCulture);

        public override void Initialize()
        {
            _job = JsonConvert.DeserializeObject<Job>(File.ReadAllText(Environment.GetEnvironmentVariable("ZILLERS_LEAN_JOB")));
            SetTimeZone("Asia/Kolkata");
            SetAccountCurrency("INR");
            SetStartDate(Day(_job.start));
            SetEndDate(Day(_job.end));
            SetCash(10000000);                                         // trades are sized by notional, never overlap
            // Default order routing (Zerodha's model refuses market-on-open orders). Fees: the NSE delivery (CNC) schedule
            // ZILLERS uses, so remaining differences come from fills and timing; LEAN's own Zerodha model (intraday
            // rates) is computed for every fill too and reported next to it.
            SetBrokerageModel(BrokerageName.Default, AccountType.Cash);
            var equity = AddEquity(_job.symbol, Resolution.Daily, Market.India, fillForward: false, dataNormalizationMode: DataNormalizationMode.Raw);
            equity.SetFeeModel(_job.fees != null ? new ZillersFeeModel(_job.fees) : _zerodha);
            _symbol = equity.Symbol;
            DefaultOrderProperties = new IndiaOrderProperties(Exchange.NSE, IndiaOrderProperties.IndiaProductType.CNC);
            SetBenchmark(_symbol);
            _entries = new Dictionary<DateTime, Entry>();
            foreach (var t in _job.trades)
            {
                _entries[Day(t.signal)] = t;
            }
        }

        public override void OnData(Slice slice)
        {
            if (!slice.Bars.TryGetValue(_symbol, out var bar))
            {
                return;
            }
            var session = bar.Time.Date;                                  // the NSE session this daily bar covers
            if (_active != null)
            {
                if (_entry.Status != OrderStatus.Filled || _timeExit != null)
                {
                    return;
                }
                _sessions++;
                if (_sessions == 1)
                {
                    // Brackets start from the session after the entry day, like the ZILLERS Lab (CNC).
                    _stop = StopMarketOrder(_symbol, -_qty, Math.Round(_entryPrice * (1 - _active.stop), 2), tag: "stop");
                    _take = LimitOrder(_symbol, -_qty, Math.Round(_entryPrice * (1 + _active.target), 2), tag: "target");
                }
                if (_sessions >= _job.max_sessions - 1)
                {
                    // Session limit: leave at the next open (the Lab exits at the open of session `max_sessions`).
                    _stop?.Cancel(); _take?.Cancel();
                    _timeExit = MarketOnOpenOrder(_symbol, -_qty, tag: "time");
                }
                return;
            }
            if (_entries.TryGetValue(session, out var entry))
            {
                var qty = Math.Floor(_job.notional / bar.Close);
                if (qty < 1)
                {
                    return;
                }
                _active = entry;
                _qty = qty;
                _signal = entry.signal;
                _sessions = 0;
                _entry = MarketOnOpenOrder(_symbol, qty, tag: "entry");
            }
        }

        public override void OnOrderEvent(OrderEvent e)
        {
            if (_active != null && _entry != null && e.OrderId == _entry.OrderId &&
                (e.Status == OrderStatus.Invalid || e.Status == OrderStatus.Canceled))
            {
                Debug($"Entry for signal {_signal} not executed: {e.Message}");
                _active = null;                                         // never block later signals
                _entry = null;
                return;
            }
            if (e.Status != OrderStatus.Filled || _active == null)
            {
                return;
            }
            var fee = e.OrderFee.Value.Amount;
            var zerodha = _zerodha.GetOrderFee(new OrderFeeParameters(Securities[_symbol], Transactions.GetOrderById(e.OrderId), e.FillPrice)).Value.Amount;
            if (_entry != null && e.OrderId == _entry.OrderId)
            {
                _entryPrice = e.FillPrice;
                _entryFee = fee;
                _entryZerodha = zerodha;
                _entryTime = e.UtcTime;
                return;
            }
            var reason = _stop != null && e.OrderId == _stop.OrderId ? "stop"
                : _take != null && e.OrderId == _take.OrderId ? "target" : "time";
            if (reason == "stop") _take?.Cancel();
            if (reason == "target") _stop?.Cancel();
            var fees = _entryFee + fee;
            var paid = _entryPrice * _qty + _entryFee;
            _closed.Add(new Dictionary<string, object>
            {
                ["signal"] = _signal,
                ["entry_date"] = _entryTime.ToString("yyyyMMdd"),
                ["exit_date"] = e.UtcTime.ToString("yyyyMMdd"),
                ["qty"] = _qty,
                ["entry"] = _entryPrice,
                ["exit"] = e.FillPrice,
                ["fees"] = fees,
                ["lean_zerodha_fees"] = _entryZerodha + zerodha,
                ["reason"] = reason,
                ["net"] = paid > 0 ? ((e.FillPrice - _entryPrice) * _qty - fees) / paid : 0m,
            });
            _active = null;
            _entry = _stop = _take = _timeExit = null;
        }

        public override void OnEndOfAlgorithm()
        {
            var output = new Dictionary<string, object>
            {
                ["symbol"] = _job.symbol,
                ["trades"] = _closed,
                ["open_trade"] = _active?.signal,
                ["final_equity"] = Portfolio.TotalPortfolioValue,
                ["fees"] = Portfolio.TotalFees,
            };
            File.WriteAllText(_job.output, JsonConvert.SerializeObject(output, Formatting.Indented));
        }
    }
}

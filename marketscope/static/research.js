// Research workstation: stock research (decision, analytics, strategies, trade plan),
// daily screener and portfolio risk. Read-only research on real candles; no orders.
const safe=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fin=n=>typeof n==='number'&&Number.isFinite(n);
const pct=(n,d=1)=>fin(n)?`${n>=0?'+':''}${(n*100).toFixed(d)}%`:'—';
const pctAbs=(n,d=1)=>fin(n)?`${(n*100).toFixed(d)}%`:'—';
const num=(n,d=2)=>fin(n)?n.toLocaleString('en-IN',{minimumFractionDigits:d,maximumFractionDigits:d}):'—';
const inr=n=>fin(n)?`₹${n.toLocaleString('en-IN',{maximumFractionDigits:0})}`:'—';
const tone=n=>!fin(n)?'':n>=0?'up':'down';
const date=t=>fin(t)?new Date(t*1000).toLocaleDateString('en-IN',{day:'2-digit',month:'short',year:'2-digit',timeZone:'Asia/Kolkata'}):'—';
const month=t=>fin(t)?new Date(t*1000).toLocaleDateString('en-IN',{month:'short',year:'numeric',timeZone:'Asia/Kolkata'}):'—';
const pval=p=>fin(p)?(p<0.001?'<0.001':p.toFixed(3)):'—';
const INTERVALS=[['1h','1 hour'],['1d','Daily'],['1wk','Weekly']];
const TABS=[['decision','Decision'],['analytics','Analytics'],['strategies','Strategies'],['plan','Trade plan']];
function stored(k,f){try{return JSON.parse(localStorage.getItem(k))??f}catch{return f}}
function store(k,v){try{localStorage.setItem(k,JSON.stringify(v))}catch{}}
const ctx={symbol:stored('zien-desk-symbol','RELIANCE'),interval:stored('zien-desk-interval','1d'),tab:stored('zien-research-tab','decision'),
 plan:stored('zien-plan',{capital:300000,risk_pct:0.5,atr_mult:2,reward_mult:2,open_positions:0,daily_loss_pct:0})};
const setSymbol=s=>{ctx.symbol=s;store('zien-desk-symbol',s)};

// ---------------------------------------------------------------- charts
function lineChart(series,{height=240,markers=[],times=[],yFormat=v=>num(v),label='Chart',zero=false}={}){
 const W=900,H=height,P={l:8,r:64,t:12,b:22};
 const all=series.flatMap(s=>s.values.filter(fin));if(zero)all.push(0);
 if(all.length<2)return `<div class="desk-empty">Not enough data to draw.</div>`;
 let lo=Math.min(...all),hi=Math.max(...all);if(hi===lo){hi+=1;lo-=1}const pad=(hi-lo)*.06;lo-=pad;hi+=pad;
 const n=Math.max(...series.map(s=>s.values.length));
 const x=i=>P.l+(i/(Math.max(1,n-1)))*(W-P.l-P.r),y=v=>P.t+(1-(v-lo)/(hi-lo))*(H-P.t-P.b);
 const grid=[0,.25,.5,.75,1].map(f=>{const v=lo+(hi-lo)*(1-f),yy=P.t+f*(H-P.t-P.b);return `<line x1="${P.l}" x2="${W-P.r}" y1="${yy}" y2="${yy}" class="grid"/><text x="${W-P.r+6}" y="${yy+4}" class="axis">${safe(yFormat(v))}</text>`}).join('');
 const paths=series.map(s=>{let d='',pen=false,first=null,last=null;s.values.forEach((v,i)=>{if(!fin(v)){pen=false;return}if(first===null)first=i;last=i;d+=`${pen?'L':'M'}${x(i).toFixed(1)},${y(v).toFixed(1)}`;pen=true});const area=s.fill&&first!==null?`<path d="${d}L${x(last).toFixed(1)},${y(Math.max(lo,0)).toFixed(1)}L${x(first).toFixed(1)},${y(Math.max(lo,0)).toFixed(1)}Z" fill="${s.color}" opacity=".15"/>`:'';return `${area}<path d="${d}" fill="none" stroke="${s.color}" stroke-width="${s.width||1.6}" ${s.dash?`stroke-dasharray="${s.dash}"`:''} vector-effect="non-scaling-stroke"/>`}).join('');
 const ticks=times.length>1?[0,.5,1].map(f=>{const i=Math.round(f*(times.length-1));return `<text x="${x(i)}" y="${H-4}" class="axis" text-anchor="${f===0?'start':f===1?'end':'middle'}">${safe(date(times[i]))}</text>`}).join(''):'';
 const marks=markers.map(m=>{const xx=x(m.i),yy=y(m.v);return m.side==='BUY'?`<path d="M${xx},${yy+4} l-5,9 h10z" class="mk-buy"><title>Buy fill ${num(m.v)}</title></path>`:`<path d="M${xx},${yy-4} l-5,-9 h10z" class="mk-sell"><title>Sell fill ${num(m.v)}</title></path>`}).join('');
 return `<svg class="desk-chart" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="${safe(label)}">${grid}${paths}${marks}${ticks}</svg>`;
}
function histogram(h,{label='Distribution'}={}){
 const W=900,H=200,P={l:8,r:8,t:10,b:22},n=h.counts.length,max=Math.max(...h.counts,...h.normal)||1,bw=(W-P.l-P.r)/n;
 const y=v=>P.t+(1-v/max)*(H-P.t-P.b);
 const bars=h.counts.map((c,i)=>{const mid=h.lo+(i+.5)*h.width;return `<rect x="${P.l+i*bw+1}" y="${y(c)}" width="${Math.max(1,bw-2)}" height="${H-P.b-y(c)}" class="${mid<0?'bar-neg':'bar-pos'}"><title>${pct(mid,2)}: ${c} bars</title></rect>`}).join('');
 const curve=h.normal.map((v,i)=>`${i?'L':'M'}${(P.l+(i+.5)*bw).toFixed(1)},${y(v).toFixed(1)}`).join('');
 const zx=P.l+(-h.lo/h.width)*bw;
 return `<svg class="desk-chart" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="${safe(label)}">${bars}<path d="${curve}" fill="none" stroke="var(--amber)" stroke-width="1.6" vector-effect="non-scaling-stroke"/>${zx>P.l&&zx<W-P.r?`<line x1="${zx}" x2="${zx}" y1="${P.t}" y2="${H-P.b}" class="grid"/>`:''}<text x="${P.l}" y="${H-4}" class="axis">${pct(h.lo)}</text><text x="${W-P.r}" y="${H-4}" class="axis" text-anchor="end">${pct(h.lo+h.width*n)}</text></svg>`;
}
function barList(items,{fmt=v=>pct(v,2),scale}={}){
 const m=scale??Math.max(...items.map(i=>Math.abs(i.value)).filter(fin),1e-9);
 return `<ul class="bar-list">${items.map(i=>`<li><span>${safe(i.label)}</span><span class="bar-track"><i class="${i.value>=0?'pos':'neg'}" style="width:${Math.min(100,Math.abs(i.value)/m*100)}%"></i></span><b class="${tone(i.value)}">${fmt(i.value)}</b>${i.note?`<small>${safe(i.note)}</small>`:''}</li>`).join('')}</ul>`;
}
function heatmap(symbols,m){
 const k=symbols.length,cell=26,lab=92,W=lab+k*cell,H=lab+k*cell;
 const cells=m.map((row,i)=>row.map((v,j)=>`<rect x="${lab+j*cell}" y="${lab+i*cell}" width="${cell-1}" height="${cell-1}" style="fill:${v>=0?'var(--buy-blue)':'var(--red)'};fill-opacity:${i===j?.08:Math.min(1,Math.abs(v)).toFixed(2)}"><title>${safe(symbols[i])} / ${safe(symbols[j])}: ${num(v)}</title></rect>`).join('')).join('');
 const rows=symbols.map((s,i)=>`<text x="${lab-6}" y="${lab+i*cell+cell/2+4}" text-anchor="end" class="axis">${safe(s)}</text><text transform="translate(${lab+i*cell+cell/2+4},${lab-6}) rotate(-60)" class="axis">${safe(s)}</text>`).join('');
 return `<div class="table-scroll"><svg class="heatmap" viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img" aria-label="Correlation heatmap">${rows}${cells}</svg></div>`;
}
const legend=items=>`<div class="desk-legend">${items.map(([c,l,d])=>`<span><i style="background:${c}${d?';opacity:.6':''}"></i>${safe(l)}</span>`).join('')}</div>`;
const kpi=(label,value,cls,sub)=>`<div class="panel kpi"><span>${safe(label)}</span><b class="${cls||''}">${value}</b><small>${safe(sub??'')}</small></div>`;
const panel=(title,body,{sub='',wide=false,extra=''}={})=>`<section class="panel ${wide?'span-2':''}"><header class="desk-head"><div><h3>${safe(title)}</h3>${sub?`<p>${sub}</p>`:''}</div>${extra}</header>${body}</section>`;
const dl=rows=>`<dl class="stat-list">${rows.filter(Boolean).map(([k,v,cls,hint])=>`<div${hint?` title="${safe(hint)}"`:''}><dt>${safe(k)}</dt><dd class="${cls||''}">${v}</dd></div>`).join('')}</dl>`;
const errorBox=(e,what)=>`<section class="panel desk-error"><h3>${e.status===422?'Not enough history':'Could not load'} ${safe(what)}</h3><p>${safe(e.message)}</p><p class="muted">No result is shown rather than an estimate.</p></section>`;
const engineBadge=e=>e?`<span class="engine-badge ${e==='native'?'on':''}" title="${e==='native'?'Permutation tests, Monte Carlo, Hurst and GARCH run in the C++ kernels':'C++ kernels unavailable; using the Python fallback'}">${e==='native'?'C++ kernels':'Python engine'}</span>`:'';

// ---------------------------------------------------------------- stock research
export function mountResearch(root,api,{catalogue=[],tab,onOpenChart}={}){
 if(tab)ctx.tab=tab;
 if(!TABS.some(([k])=>k===ctx.tab))ctx.tab='decision';
 root.innerHTML=`<div class="desk research">
  <form class="desk-toolbar research-bar" id="deskForm" autocomplete="off">
   <label class="desk-field"><span>Stock</span><input id="deskSymbol" list="deskList" value="${safe(ctx.symbol)}" maxlength="20" spellcheck="false" aria-label="NSE symbol"><datalist id="deskList">${catalogue.map(s=>`<option value="${safe(s.symbol)}">${safe(s.name||'')}</option>`).join('')}</datalist></label>
   <div class="segmented" role="group" aria-label="Bar interval">${INTERVALS.map(([k,l])=>`<button type="button" data-interval="${k}" class="${ctx.interval===k?'active':''}">${l}</button>`).join('')}</div>
   <button class="button primary" type="submit">Analyse</button>
   ${onOpenChart?'<button class="button" type="button" id="openChart">Price history ↗</button>':''}
   <span class="desk-status" id="deskStatus" role="status" aria-live="polite"></span>
  </form>
  <nav class="research-tabs" role="tablist" aria-label="Research sections">${TABS.map(([k,l])=>`<button role="tab" data-tab="${k}" aria-selected="${ctx.tab===k}" class="${ctx.tab===k?'active':''}">${l}</button>`).join('')}</nav>
  <div id="deskBody" role="tabpanel"></div></div>`;
 const body=root.querySelector('#deskBody'),status=root.querySelector('#deskStatus');
 let seq=0;
 const views={decision:loadDecision,analytics:loadAnalytics,strategies:loadStrategies,plan:loadPlan};
 function load(){const my=++seq;views[ctx.tab](api,body,status,()=>my===seq&&root.isConnected)}
 root.querySelector('#deskForm').onsubmit=e=>{e.preventDefault();const v=root.querySelector('#deskSymbol').value.trim().toUpperCase();if(!/^[A-Z0-9][A-Z0-9&-]{0,19}$/.test(v)){status.textContent='Enter a valid NSE symbol, e.g. RELIANCE.';return}setSymbol(v);load()};
 root.querySelectorAll('[data-interval]').forEach(b=>b.onclick=()=>{ctx.interval=b.dataset.interval;store('zien-desk-interval',ctx.interval);root.querySelectorAll('[data-interval]').forEach(x=>x.classList.toggle('active',x===b));load()});
 root.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>{ctx.tab=b.dataset.tab;store('zien-research-tab',ctx.tab);root.querySelectorAll('[data-tab]').forEach(x=>{x.classList.toggle('active',x===b);x.setAttribute('aria-selected',String(x===b))});load()});
 root.querySelector('#openChart')?.addEventListener('click',()=>onOpenChart(ctx.symbol));
 load();
}

async function fetchInto(api,url,body,status,alive,msg,render){
 status.textContent=`Loading ${ctx.symbol}…`;body.innerHTML=`<div class="desk-loading">${safe(msg)}</div>`;
 try{const d=await api(url);if(!alive())return;status.textContent='';body.innerHTML=render(d);return d}
 catch(e){if(!alive())return;status.textContent='';body.innerHTML=errorBox(e,ctx.symbol)}
}
const q=()=>`symbol=${encodeURIComponent(ctx.symbol)}&interval=${ctx.interval}`;

function loadDecision(api,body,status,alive){return fetchInto(api,`/api/desk?${q()}`,body,status,alive,'Computing models, paper book and permutation tests…',renderDesk)}

function renderDesk(d){
 const dec=d.decision,ind=d.indicators,risk=d.risk,book=d.book,sb=d.scoreboard;
 const actionCls={BUY:'buy',SELL:'sell',HOLD:'hold'}[dec.action];
 const headline=dec.action==='BUY'?'Buy at next open':dec.action==='SELL'?'Sell at next open':dec.stance==='LONG'?'Hold the position':'Stay in cash';
 const bars=d.bars.slice(-180),idx=new Map(bars.map((b,i)=>[b.t,i]));
 const markers=d.markers.filter(m=>idx.has(m.t)).map(m=>({i:idx.get(m.t),v:m.px,side:m.side}));
 const eq=book.equity,anySig=sb.rows.some(r=>r.significant);
 return `
 <section class="desk-hero">
  <div class="panel decision-card ${actionCls}">
   <div class="decision-top"><div><span class="eyebrow">${safe(d.symbol)} · ${safe(d.name)}</span><div class="decision-action">${dec.action}</div><p>${headline}</p></div><div class="decision-price"><b>₹${num(d.price)}</b><small>Close ${safe(date(d.as_of))}</small></div></div>
   <div class="gauge" aria-label="Bull score ${num(dec.bull_pct,0)} of 100"><div class="gauge-track"><i style="left:${Math.max(0,Math.min(100,dec.bull_pct))}%"></i><span style="left:${50+50*dec.sell_at/dec.max_score}%"></span><span style="left:${50+50*dec.buy_at/dec.max_score}%"></span></div><div class="gauge-labels"><span>Bearish</span><b>Score ${num(dec.score,1)} / ±${num(dec.max_score,1)}</b><span>Bullish</span></div></div>
   <ul class="votes">${dec.models.map(m=>`<li><span>${safe(m.name)} <small>×${m.weight}</small></span><span class="vote v${m.vote}" title="${safe(m.rule)}">${m.vote>0?'▲ Bull':m.vote<0?'▼ Bear':'• Neutral'}</span></li>`).join('')}</ul>
   <p class="decision-note">Position: <b>${dec.stance}</b>. BUY when score ≥ ${dec.buy_at} while flat; SELL when ≤ ${dec.sell_at} while long. Decided on the last closed bar${d.forming_bar?'; the forming bar is ignored':''}.</p>
  </div>
  <div class="panel desk-chart-card"><header class="desk-head"><h3>Price, SMA10/30 and desk fills</h3>${legend([['var(--text)','Close'],['var(--buy-blue)','SMA10'],['var(--amber)','SMA30']])}</header>
   ${lineChart([{values:bars.map(b=>b.c),color:'var(--text)',width:1.4},{values:bars.map(b=>b.sma10),color:'var(--buy-blue)',width:1.2},{values:bars.map(b=>b.sma30),color:'var(--amber)',width:1.2}],{markers,times:bars.map(b=>b.t),label:`${d.symbol} price chart`})}
  </div>
 </section>
 <section class="desk-kpis">
  ${kpi('Desk paper return',pct(book.desk_return),tone(book.desk_return),`vs buy & hold ${pct(book.bh_return)}`)}
  ${kpi('Trades',book.trade_count,'',`Win rate ${pctAbs(book.win_rate,0)}`)}
  ${kpi('Max drawdown',pct(risk.desk_max_dd),'down',`Buy & hold ${pct(risk.bh_max_dd)}`)}
  ${kpi('Sharpe (annualised)',num(risk.desk_sharpe),tone(risk.desk_sharpe),`Buy & hold ${num(risk.bh_sharpe)}`)}
  ${kpi('Volatility',pctAbs(risk.ann_vol,0),'',`ATR14 ₹${num(risk.atr14)}`)}
  ${kpi('1-bar VaR 95%',pct(risk.var95_1bar),'down',`Worst bar ${pct(risk.worst_bar)}`)}
 </section>
 <section class="desk-grid">
  <div class="panel"><header class="desk-head"><h3>Paper book vs buy & hold</h3>${legend([['var(--buy-blue)','Desk'],['var(--muted)','Buy & hold']])}</header>
   ${lineChart([{values:eq.map(e=>e.bh),color:'var(--muted)',width:1.2,dash:'4 3'},{values:eq.map(e=>e.desk),color:'var(--buy-blue)',width:1.8}],{height:200,times:eq.map(e=>e.t),yFormat:v=>`${((v-1)*100).toFixed(0)}%`,label:'Equity curves'})}
   <p class="desk-foot">Fills at next bar open, ${pctAbs(book.fee_per_side,2)} fee per side. Simulation only.</p>
   <details class="desk-details"><summary>Recent trades (${Math.min(book.trades.length,25)})</summary><div class="table-scroll"><table class="desk-table"><thead><tr><th>Entry</th><th class="r">Entry ₹</th><th>Exit</th><th class="r">Exit ₹</th><th class="r">Net</th></tr></thead><tbody>${book.trades.map(t=>`<tr><td>${date(t.entry_t)}</td><td class="r">${num(t.entry_px)}</td><td>${t.open?'<span class="tag tag-hold">Open</span>':date(t.exit_t)}</td><td class="r">${num(t.exit_px)}</td><td class="r ${tone(t.net)}">${pct(t.net)}</td></tr>`).join('')||'<tr><td colspan="5" class="muted">No trades in this history.</td></tr>'}</tbody></table></div></details>
  </div>
  <div class="panel"><header class="desk-head"><div><h3>Model scoreboard</h3><p>Each vote over the last ${sb.bars_scored} bars (since ${date(sb.from)}) scored against the next ${sb.horizon_bars} bars. Significant only if p &lt; ${sb.bonferroni_threshold.toFixed(3)} (Bonferroni, ${sb.rows.length} tests, ${sb.trials} shuffles).</p></div></header>
   <div class="table-scroll"><table class="desk-table"><thead><tr><th>Model</th><th class="r">Votes</th><th class="r">Hit rate</th><th class="r">Edge / vote</th><th class="r">p-value</th><th></th></tr></thead><tbody>${sb.rows.map(r=>`<tr class="${r.key==='pm'?'is-total':''}"><td title="${safe(r.rule)}">${safe(r.name)}</td><td class="r">${r.votes}</td><td class="r">${pctAbs(r.hit_rate,1)}</td><td class="r ${tone(r.mean_edge)}">${pct(r.mean_edge,2)}</td><td class="r">${pval(r.p_value)}</td><td>${r.significant?'<span class="tag tag-buy">Edge</span>':'<span class="muted">Luck?</span>'}</td></tr>`).join('')}</tbody></table></div>
   <p class="desk-callout ${anySig?'ok':''}">${anySig?'At least one rule beats random timing on this history. Check the out-of-sample split in Strategies before trusting it.':'No rule beats random timing on this history after correction. Treat the decision as a disciplined default, not a forecast.'}</p>
  </div>
 </section>
 <details class="panel desk-details desk-indicators"><summary>Indicator readings</summary>${dl([['SMA 10 / 30',`${num(ind.sma10)} / ${num(ind.sma30)}`],['SMA 50 / 200',`${num(ind.sma50)} / ${num(ind.sma200)}`],['RSI 14',num(ind.rsi14,1)],['MACD histogram',num(ind.macd_hist)],['Bollinger %b',num(ind.bollinger_pctb)],['20-bar return',pct(ind.ret20)],['Volume vs 20-bar avg',`${num(ind.volume_ratio)}×`],['Drawdown from peak',pct(ind.drawdown)],['ATR % of price',pctAbs(ind.atr_pct,2)]])}</details>`;
}

// ---------------------------------------------------------------- analytics
function loadAnalytics(api,body,status,alive){return fetchInto(api,`/api/analytics?${q()}`,body,status,alive,'Estimating volatility, GARCH, tail risk, beta and Monte Carlo paths…',renderAnalytics)}

function renderAnalytics(a){
 const ds=a.distribution,v=a.volatility,g=a.garch,r=a.risk,m=a.market,ch=a.character,mc=a.monte_carlo,se=a.seasonality;
 const est=['close_to_close','parkinson','garman_klass','rogers_satchell','yang_zhang'],estName={close_to_close:'Close-to-close',parkinson:'Parkinson (high-low)',garman_klass:'Garman-Klass (OHLC)',rogers_satchell:'Rogers-Satchell (drift-free)',yang_zhang:'Yang-Zhang (with gaps)'};
 const mOK=m.status==='OK';
 const volRead=v.regime==='COMPRESSION'?`Short-term volatility is ${pctAbs(1-v.compression_ratio,0)} below its longer average: a squeeze, which often precedes a larger move (direction unknown).`:v.regime==='EXPANSION'?'Short-term volatility is well above normal: widen stops or size down.':'Volatility is in its normal range.';
 const memRead={TRENDING:'Returns have tended to persist; trend-following rules have a better structural fit.',MEAN_REVERTING:'Returns have tended to reverse; mean-reversion rules have a better structural fit.',RANDOM_WALK:'Returns look close to a random walk; neither trend nor reversion has a structural advantage.'}[ch.memory]||'';
 return `
 <div class="regime-row"><span class="eyebrow">REGIME</span>${a.regime.map(x=>`<span class="chip">${safe(x)}</span>`).join('')}${engineBadge(a.engine)}<span class="muted tiny">${a.bars} bars · ${month(a.from)} – ${date(a.as_of)}</span></div>
 <section class="desk-kpis">
  ${kpi('Annual return (CAGR)',pct(r.cagr),tone(r.cagr),`Sharpe ${num(r.sharpe)} · Sortino ${num(r.sortino)}`)}
  ${kpi('Volatility (Yang-Zhang 20)',pctAbs(v.w20.yang_zhang,0),'',`EWMA ${pctAbs(v.ewma,0)} · GARCH next ${pctAbs(g.forecast_1,0)}`)}
  ${kpi('Max drawdown',pct(r.max_drawdown),'down',`Now ${pct(r.current_drawdown)} from peak`)}
  ${kpi('Beta vs NIFTY 50',mOK?num(m.beta):'—','',mOK?`Correlation ${num(m.correlation)}`:'Benchmark unavailable')}
  ${kpi('VaR / CVaR 95%',`${pct(r.var95_hist)}`,'down',`Expected shortfall ${pct(r.cvar95_hist)}`)}
  ${kpi('1-year Monte Carlo',pct(mc.return['50']),tone(mc.return['50']),`P(loss) ${pctAbs(mc.p_loss,0)} · 5–95%: ${pct(mc.return['5'],0)} to ${pct(mc.return['95'],0)}`)}
 </section>
 <section class="analytics-grid">
  ${panel('Volatility',`<div class="table-scroll"><table class="desk-table"><thead><tr><th>Estimator</th><th class="r">20 bars</th><th class="r">${v.long_window} bars</th></tr></thead><tbody>${est.map(k=>`<tr><td>${estName[k]}</td><td class="r">${pctAbs(v.w20[k],1)}</td><td class="r">${pctAbs(v.w_long[k],1)}</td></tr>`).join('')}<tr><td>EWMA (λ 0.94, RiskMetrics)</td><td class="r" colspan="2">${pctAbs(v.ewma,1)}</td></tr></tbody></table></div>
   ${lineChart([{values:v.rolling20,color:'var(--purple)',fill:true}],{height:150,times:v.rolling_t,yFormat:x=>pctAbs(x,0),label:'Rolling 20-bar volatility',zero:true})}
   <p class="desk-callout ${v.regime==='COMPRESSION'?'ok':''}">${volRead} Compression ratio ${num(v.compression_ratio)} (GK 20 / ${v.long_window}).</p>`,{sub:'Annualised. Range-based estimators use highs and lows, so they are more efficient than close-to-close.'})}
  ${panel('GARCH(1,1) volatility forecast',g.status==='OK'?dl([['Next bar',pctAbs(g.forecast_1,1)],['Average, next 5 bars',pctAbs(g.forecast_5,1)],['Average, next 21 bars',pctAbs(g.forecast_21,1)],['Long-run level',pctAbs(g.long_run_vol,1)],['Persistence α+β',num(g.persistence,3),'','How long volatility shocks last'],['Shock half-life',g.half_life_bars?`${num(g.half_life_bars,0)} bars`:'—'],['α (reaction) / β (memory)',`${num(g.alpha,3)} / ${num(g.beta,3)}`]])+`<p class="desk-foot">σ²ₜ = ω + α·ε²ₜ₋₁ + β·σ²ₜ₋₁, fitted by maximum likelihood on ${g.bars_used} bars with variance targeting. Forecast above the long-run level means volatility is expected to fall back.</p>`:'<p class="desk-foot">The GARCH fit did not converge on this history.</p>')}
  ${panel('Return distribution',histogram(ds.histogram,{label:'Histogram of bar returns'})+legend([['var(--buy-blue)','Up bars'],['var(--red)','Down bars'],['var(--amber)','Normal curve with same mean and σ']])+dl([['Skew',num(ds.skew),'','< 0: crashes larger than rallies'],['Excess kurtosis',num(ds.excess_kurtosis),'','> 0: fatter tails than normal'],['Jarque-Bera p',pval(ds.jb_p_value),'','< 0.05: returns are not normal'],['Up bars',pctAbs(ds.pct_up,1)],['Best / worst bar',`${pct(ds.best)} / ${pct(ds.worst)}`]]),{sub:'Fat tails mean normal-distribution risk numbers understate losses.'})}
  ${panel('Tail risk & drawdowns',`<div class="table-scroll"><table class="desk-table"><thead><tr><th>1-bar loss at</th><th class="r">Historical</th><th class="r">Normal</th><th class="r">Cornish-Fisher</th><th class="r">CVaR</th></tr></thead><tbody>${[95,99].map(c=>`<tr><td>${c}%</td><td class="r down">${pct(r[`var${c}_hist`],2)}</td><td class="r">${pct(r[`var${c}_normal`],2)}</td><td class="r">${pct(r[`var${c}_cornish_fisher`],2)}</td><td class="r down">${pct(r[`cvar${c}_hist`],2)}</td></tr>`).join('')}</tbody></table></div>
   ${lineChart([{values:r.underwater,color:'var(--red)',fill:true}],{height:140,times:a.underwater_t,yFormat:x=>pct(x,0),label:'Drawdown from running peak',zero:true})}
   ${dl([['Ulcer index',pctAbs(r.ulcer_index,1),'','Depth and duration of drawdowns'],['Longest drawdown',`${r.longest_drawdown_bars} bars`],['Calmar',num(r.calmar)],['Omega (0%)',num(r.omega)],['Tail ratio (95/5)',num(r.tail_ratio)]])}`,{sub:'Cornish-Fisher adjusts the normal VaR for skew and kurtosis.'})}
  ${panel('Market relation (CAPM vs NIFTY 50)',mOK?dl([['Beta',num(m.beta),'','1.2 = moves 1.2% per 1% index move'],['Alpha (annual)',pct(m.alpha_ann),tone(m.alpha_ann)],['Correlation / R²',`${num(m.correlation)} / ${num(m.r_squared)}`],['Tracking error',pctAbs(m.tracking_error,1)],['Information ratio',num(m.information_ratio)],['Up / down capture',`${pctAbs(m.up_capture,0)} / ${pctAbs(m.down_capture,0)}`,'','Share of index up/down days captured'],['1-year relative to NIFTY',pct(m.relative_return_1y),tone(m.relative_return_1y)]])+lineChart([{values:m.rolling_beta_63,color:'var(--cyan)'}],{height:120,yFormat:x=>num(x),label:'Rolling 63-bar beta'})+'<p class="desk-foot">Rolling 63-bar beta, last 60 readings.</p>':`<p class="desk-foot">${safe(m.status==='INSUFFICIENT_OVERLAP'?'Too few overlapping NIFTY bars.':'NIFTY 50 history unavailable.')}</p>`)}
  ${panel('Statistical character',dl([['Hurst exponent',num(ch.hurst),'','0.5 random walk, > 0.55 persistent, < 0.45 mean-reverting'],['ADF t-stat (log price)',`${num(ch.adf_t)} <small>5% crit −2.86</small>`,'','Below the critical value = price is mean-reverting'],['Variance ratio VR(5)',`${num(ch.variance_ratio_5)} <small>z ${num(ch.variance_ratio_z)}</small>`,'','> 1 trending, < 1 reverting; |z| > 1.96 significant'],['Ljung-Box Q(5) p',pval(ch.ljung_box_p),'','< 0.05: returns are autocorrelated'],['ADX(14)',`${num(ch.adx,1)} <small>+DI ${num(ch.plus_di,1)} / −DI ${num(ch.minus_di,1)}</small>`],['Mean-reversion half-life',ch.mean_reversion_half_life?`${num(ch.mean_reversion_half_life,0)} bars`:'—']])+`<h4 class="mini-head">Autocorrelation, lags 1–5</h4>`+barList(ch.autocorrelation.map((x,i)=>({label:`Lag ${i+1}`,value:x})),{fmt:x=>num(x,3),scale:.2})+`<p class="desk-callout">${memRead}</p>`)}
  ${panel('Monte Carlo: next '+(a.interval==='1d'?'year':`${mc.horizon_bars} bars`),`<div class="table-scroll"><table class="desk-table"><thead><tr><th>Percentile</th>${['5','25','50','75','95'].map(p=>`<th class="r">${p}th</th>`).join('')}</tr></thead><tbody><tr><td>Return</td>${['5','25','50','75','95'].map(p=>`<td class="r ${tone(mc.return[p])}">${pct(mc.return[p],0)}</td>`).join('')}</tr><tr><td>Max drawdown</td>${['5','25','50','75','95'].map(p=>`<td class="r down">${pct(mc.max_drawdown[p],0)}</td>`).join('')}</tr></tbody></table></div>${dl([['Chance of a loss',pctAbs(mc.p_loss,0)],['Chance of a 20%+ drawdown',pctAbs(mc.p_dd_20,0)],['Paths',mc.paths.toLocaleString('en-IN')]])}<p class="desk-foot">${safe(mc.method)}. Assumes the future resembles this history; it ignores regime changes and news.</p>`)}
  ${se?panel('Seasonality',`<div class="season-grid"><div><h4 class="mini-head">Weekday</h4>${barList(se.weekday.map(x=>({label:x.label,value:x.mean,note:`${pctAbs(x.hit,0)} up · n ${x.n}`})))}</div><div><h4 class="mini-head">Month</h4>${barList(se.month.map(x=>({label:x.label,value:x.mean,note:`n ${x.n}`})),{fmt:x=>pct(x,1)})}</div></div><p class="desk-foot">${safe(se.note)}</p>`,{wide:true}):''}
 </section>`;
}

// ---------------------------------------------------------------- strategies
const COLS=[['name','Strategy'],['total_return','Return',pct],['cagr','CAGR',pct],['sharpe','Sharpe',v=>num(v)],['sortino','Sortino',v=>num(v)],['max_dd','Max DD',pct],['mc_dd_95','MC DD 95%',pct],['trades','Trades',v=>v],['win_rate','Win',v=>pctAbs(v,0)],['profit_factor','PF',v=>num(v)],['exposure','Exposure',v=>pctAbs(v,0)],['is_return','In-sample',pct],['oos_return','Out-of-sample',pct],['p_value','p-value',pval],['dsr','DSR',v=>pctAbs(v,0)]];
const PALETTE=['var(--buy-blue)','var(--amber)','var(--purple)','var(--green)','var(--red)','var(--cyan)'];
const FAMILIES=['All','Trend','Momentum','Breakout','Mean reversion'];
function loadStrategies(api,body,status,alive){
 let data=null,sort={key:'sharpe',dir:-1},shown=new Set(),family='All';
 const render=()=>{
  const d=data,bh=d.buy_hold,wf=d.walk_forward;
  const rows=[...d.strategies].filter(s=>family==='All'||s.family===family).sort((a,b)=>{const x=a[sort.key],y=b[sort.key];if(typeof x==='string')return sort.dir*x.localeCompare(y);return sort.dir*((fin(x)?x:-Infinity)-(fin(y)?y:-Infinity))});
  const picked=d.strategies.filter(s=>shown.has(s.key)),beatBH=d.strategies.filter(s=>s.beats_bh).length;
  body.innerHTML=`
  <section class="desk-kpis">
   ${kpi('Period',`${month(d.from)} – ${month(d.to)}`,'',`${d.bars} ${d.interval==='1d'?'trading days':'bars'} · ${d.strategies.length} strategies`)}
   ${kpi('Buy & hold',pct(bh.total_return),tone(bh.total_return),`Sharpe ${num(bh.sharpe)} · Max DD ${pct(bh.max_dd)}`)}
   ${kpi('Beat buy & hold',`${beatBH} / ${d.strategies.length}`,'',`after ${pctAbs(d.fee_per_side,2)} per-side fees`)}
   ${kpi('Beat random timing',`${d.significant_count} / ${d.strategies.length}`,d.significant_count?'up':'',`p < ${d.bonferroni_threshold.toFixed(4)} (Bonferroni)`)}
   ${kpi('Deflated Sharpe ≥ 95%',`${d.dsr_pass_count} / ${d.strategies.length}`,d.dsr_pass_count?'up':'',`Luck benchmark: Sharpe ${num(d.expected_max_sharpe_ann)}`)}
   ${wf.status==='OK'?kpi('Walk-forward selection',pct(wf.oos_return),tone(wf.oos_return),`Buy & hold ${pct(wf.bh_return)} over the same folds`):''}
  </section>
  <section class="panel"><header class="desk-head"><div><h3>Equity curves</h3><p>Tick rows below to compare (max 6). Dashed line is buy & hold.</p></div>${legend([['var(--muted)','Buy & hold',1],...picked.map((s,i)=>[PALETTE[i%PALETTE.length],s.name])])}</header>
   ${lineChart([{values:bh.curve,color:'var(--muted)',dash:'4 3',width:1.2},...picked.map((s,i)=>({values:s.curve,color:PALETTE[i%PALETTE.length],width:1.7}))],{height:260,times:d.curve_times,yFormat:v=>`${((v-1)*100).toFixed(0)}%`,label:'Strategy equity curves'})}
  </section>
  <section class="panel"><header class="desk-head"><div class="segmented" role="group" aria-label="Strategy family">${FAMILIES.map(f=>`<button type="button" data-family="${f}" class="${family===f?'active':''}">${f}</button>`).join('')}</div>${engineBadge(d.engine)}</header><div class="table-scroll"><table class="desk-table lab-table"><thead><tr><th aria-label="Show on chart"></th>${COLS.map(([k,l])=>`<th class="${k==='name'?'':'r'} sortable" data-sort="${k}" aria-sort="${sort.key===k?(sort.dir>0?'ascending':'descending'):'none'}">${l}${sort.key===k?(sort.dir>0?' ↑':' ↓'):''}</th>`).join('')}<th>Now</th></tr></thead><tbody>${rows.map(s=>`<tr class="${s.significant||(s.dsr||0)>=.95?'is-sig':''}"><td><input type="checkbox" data-show="${s.key}" ${shown.has(s.key)?'checked':''} aria-label="Show ${safe(s.name)} on chart"></td>${COLS.map(([k,,f])=>k==='name'?`<td><b>${safe(s.name)}</b><small>${safe(s.family)} · ${safe(s.rule)}</small></td>`:`<td class="r ${['total_return','cagr','is_return','oos_return','sharpe'].includes(k)?tone(s[k]):''}">${f(s[k])}</td>`).join('')}<td>${s.in_market_now?'<span class="tag tag-buy">Long</span>':'<span class="muted">Cash</span>'}</td></tr>`).join('')}</tbody></table></div>
   <p class="desk-foot">Each rule decides at the close and fills at the next open; nothing is fitted. In-sample = first ${pctAbs(d.is_split,0)} of bars. <b>p-value</b>: share of ${d.trials} random placements of the same exposure that did at least as well. <b>DSR</b> (Deflated Sharpe Ratio): probability the Sharpe beats the best you would expect from ${d.strategies.length} strategies with no skill. <b>MC DD 95%</b>: drawdown exceeded in only 5% of 1,000 reshuffles of the trade order.</p>
  </section>
  ${wf.status==='OK'?`<section class="panel"><header class="desk-head"><div><h3>Walk-forward: would picking the past winner have worked?</h3><p>At each fold, choose the strategy with the best Sharpe on all earlier bars, then trade it through the next fold. Efficiency = out-of-sample ÷ in-sample mean return${fin(wf.efficiency)?`: <b>${num(wf.efficiency)}</b>`:''}. Below 0.5 suggests the ranking does not persist.</p></div></header><div class="table-scroll"><table class="desk-table"><thead><tr><th>Fold</th><th>Period</th><th>Chosen from history</th><th class="r">Result in fold</th></tr></thead><tbody>${wf.folds.map(f=>`<tr><td>${f.fold}</td><td>${date(f.from)} – ${date(f.to)}</td><td>${safe(f.name)}</td><td class="r ${tone(f.oos_return)}">${pct(f.oos_return)}</td></tr>`).join('')}<tr class="is-total"><td colspan="3">Combined out-of-sample vs buy & hold ${pct(wf.bh_return)}</td><td class="r ${tone(wf.oos_return)}">${pct(wf.oos_return)}</td></tr></tbody></table></div></section>`:''}`;
  body.querySelectorAll('[data-sort]').forEach(th=>th.onclick=()=>{const k=th.dataset.sort;sort=sort.key===k?{key:k,dir:-sort.dir}:{key:k,dir:k==='name'||k==='p_value'?1:-1};render()});
  body.querySelectorAll('[data-family]').forEach(b=>b.onclick=()=>{family=b.dataset.family;render()});
  body.querySelectorAll('[data-show]').forEach(cb=>cb.onchange=()=>{if(cb.checked&&shown.size>=6){cb.checked=false;return}cb.checked?shown.add(cb.dataset.show):shown.delete(cb.dataset.show);render()});
 };
 return fetchInto(api,`/api/lab?${q()}`,body,status,alive,`Back-testing ${'25'} strategies with permutation tests, Deflated Sharpe and walk-forward…`,d=>{data=d;shown=new Set(d.strategies.slice(0,3).map(s=>s.key));return ''}).then(d=>{if(d&&alive())render()});
}

// ---------------------------------------------------------------- trade plan
const REASONS={CAPITAL_NOT_POSITIVE:'Capital must be positive.',ENTRY_NOT_POSITIVE:'No valid entry price.',STOP_NOT_BELOW_ENTRY:'Stop must be below entry (long only).',TARGET_NOT_ABOVE_ENTRY:'Target must be above entry.',STOP_TOO_TIGHT:'Stop is closer than 0.5% — normal noise would hit it.',STOP_TOO_WIDE:'Stop is more than 20% away.',REWARD_RISK_BELOW_MIN:'Reward-to-risk after fees is below 1.5.',MAX_OPEN_POSITIONS:'Already at the maximum of 5 open positions.',DAILY_LOSS_LIMIT:"Today's loss has reached the 3% circuit breaker.",QUANTITY_BELOW_ONE:'Position size rounds to zero shares.',STOP_INSIDE_HALF_ATR:'Stop sits within half an ATR — likely to be hit by routine moves.',NO_LIQUIDITY_DATA:'No turnover data, so the liquidity cap was not applied.'};
const BINDING={risk:'Risk budget',position_cap:'15% position cap',liquidity:'1% of average daily turnover',none:'—'};
function loadPlan(api,body,status,alive){
 const p=ctx.plan;
 body.innerHTML=`<section class="plan-layout"><form class="panel plan-form" id="planForm"><header class="desk-head"><div><h3>Plan inputs</h3><p>Long entry at the last close, stop a multiple of ATR(14) below it, target a multiple of that risk above it.</p></div></header>
  <div class="plan-fields">${[['capital','Capital (₹)',1000,1e10,1000],['risk_pct','Risk per trade (%)',0.05,5,0.05],['atr_mult','Stop distance (× ATR)',0.25,10,0.25],['reward_mult','Target (× risk)',0.5,10,0.25],['open_positions','Open positions now',0,100,1],['daily_loss_pct',"Today's realised loss (%)",0,100,0.1]].map(([k,l,mn,mx,st])=>`<label><span>${l}</span><input type="number" name="${k}" value="${p[k]}" min="${mn}" max="${mx}" step="${st}" required></label>`).join('')}</div>
  <div class="plan-actions"><button class="button primary" type="submit">Size the trade</button></div></form><div id="planOut"><div class="desk-loading">Sizing…</div></div></section>`;
 const out=body.querySelector('#planOut'),form=body.querySelector('#planForm');
 const run=async()=>{
  const f=Object.fromEntries(new FormData(form));const vals=Object.fromEntries(Object.entries(f).map(([k,v])=>[k,Number(v)]));
  ctx.plan=vals;store('zien-plan',vals);
  const qs=`${q()}&capital=${vals.capital}&risk_pct=${vals.risk_pct/100}&atr_mult=${vals.atr_mult}&reward_mult=${vals.reward_mult}&open_positions=${Math.round(vals.open_positions)}&daily_loss_pct=${vals.daily_loss_pct/100}`;
  status.textContent=`Sizing ${ctx.symbol}…`;out.innerHTML='<div class="desk-loading">Running the risk gate…</div>';
  try{const d=await api(`/api/plan?${qs}`);if(!alive())return;status.textContent='';out.innerHTML=renderPlan(d)}catch(e){if(!alive())return;status.textContent='';out.innerHTML=errorBox(e,ctx.symbol)}
 };
 form.onsubmit=e=>{e.preventDefault();run()};run();
}
function renderPlan(d){
 const g=d.gate,p=d.plan,k=d.kelly,sh=d.shadow,ok=g.decision==='APPROVE';
 const shadowText={agree:'OCaml gate agrees',diverge:`OCaml gate disagrees on ${(sh.fields||[]).join(', ')}`,not_built:'OCaml shadow gate not built',error:'OCaml shadow gate error'}[sh.status]||sh.status;
 return `<section class="panel plan-result ${ok?'buy':'sell'}"><header class="desk-head"><div><span class="eyebrow">${safe(d.symbol)} · desk says ${safe(d.desk_action)}</span><div class="decision-action">${ok?`${g.qty.toLocaleString('en-IN')} shares`:'Rejected'}</div><p>${ok?`${inr(g.notional)} position · ${inr(g.risk_amount)} at risk if the stop is hit`:'The plan breaks at least one risk rule.'}</p></div><span class="engine-badge ${sh.status==='agree'?'on':sh.status==='diverge'?'warn':''}" title="${safe(sh.detail||'Independent OCaml re-implementation of the gate checks the same plan')}">${safe(shadowText)}</span></header>
  <div class="plan-levels">${[['Entry (last close)',p.entry,''],['Stop',p.stop,'down'],['Target',p.target,'up']].map(([l,v,c])=>`<div><span>${l}</span><b class="${c}">₹${num(v)}</b><small>${l==='Stop'?pct(p.stop/p.entry-1):l==='Target'?pct(p.target/p.entry-1):`ATR ₹${num(p.atr)}`}</small></div>`).join('')}<div><span>Reward : risk</span><b>${num(g.rr)}</b><small>after ${pctAbs(p.fee_per_side,2)} fees each way</small></div></div>
  ${g.reasons.length?`<ul class="plan-issues reject">${g.reasons.map(r=>`<li>${safe(REASONS[r]||r)}</li>`).join('')}</ul>`:''}
  ${g.warnings.length?`<ul class="plan-issues warn">${g.warnings.map(r=>`<li>${safe(REASONS[r]||r)}</li>`).join('')}</ul>`:''}
  ${dl([['Binding limit',BINDING[g.binding]||g.binding],['Shares allowed by risk budget',g.limits.by_risk.toLocaleString('en-IN')],['Shares allowed by 15% cap',g.limits.by_position_cap.toLocaleString('en-IN')],['Shares allowed by liquidity',g.limits.by_liquidity==null?'—':g.limits.by_liquidity.toLocaleString('en-IN')],['20-day average turnover',inr(p.adv_value)]])}
 </section>
 <section class="panel"><header class="desk-head"><div><h3>Kelly sizing from the desk's own trades</h3><p>Kelly f = p − (1 − p) / b, using closed desk paper trades. Shown at half-Kelly, capped at 25%.</p></div></header>${k.status==='OK'?dl([['Trades',k.trades],['Win rate',pctAbs(k.win_rate,0)],['Payoff (avg win / avg loss)',num(k.payoff)],['Full Kelly',pct(k.full_kelly),tone(k.full_kelly)],['Half-Kelly (capped)',pctAbs(k.half_kelly_capped,1)]])+`<p class="desk-callout ${k.edge_positive?'ok':''}">${k.edge_positive?'Positive Kelly on past trades — still small samples overstate edge.':'Negative Kelly: on this history the desk rules lost money per unit risked. Do not size up.'}</p>`:`<p class="desk-foot">Needs at least ${k.min_trades} closed trades; this history has ${k.trades}. Fixed-fractional risk above is the safer default.</p>`}<p class="desk-foot">${safe(d.note)}</p></section>`;
}

// ---------------------------------------------------------------- daily screener
export function mountScreener(root,api,{universe=[],onPick}={}){
 root.innerHTML=`<div class="desk"><section class="panel desk-shortlist"><header class="desk-head"><div><h2>Today's shortlist</h2><p>Your universe ranked on closed daily bars. Eligible = uptrend, RSI 45–78, within 25% of the 90-day high, volatility ≥ 10%, turnover ≥ ₹10 cr. Click a stock to open its research.</p></div><button class="button" id="scanRefresh">Refresh</button></header><div id="scanBody" class="desk-loading">Ranking ${universe.length||'the'} stocks…</div></section></div>`;
 const box=root.querySelector('#scanBody');
 const load=async()=>{box.className='desk-loading';box.textContent='Ranking stocks on daily candles…';
  try{const s=await api(`/api/desk/scan${universe.length?`?symbols=${encodeURIComponent(universe.join(','))}`:''}`);if(!root.isConnected)return;box.className='';box.innerHTML=renderScan(s);
   box.querySelectorAll('[data-symbol]').forEach(r=>{const go=()=>{setSymbol(r.dataset.symbol);onPick?.(r.dataset.symbol)};r.onclick=go;r.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();go()}}});
  }catch(e){box.className='desk-error';box.textContent=`Shortlist unavailable: ${e.message}`}};
 root.querySelector('#scanRefresh').onclick=load;load();
}
function renderScan(s){
 const picks=s.rows.filter(r=>r.pick);
 const chips=picks.length?picks.map(r=>`<button class="pick-chip" data-symbol="${safe(r.symbol)}"><b>${safe(r.symbol)}</b><span class="${tone(r.r21)}">${pct(r.r21)} 1M</span></button>`).join(''):'<p class="muted">No stock qualifies today. Standing aside is a valid decision.</p>';
 return `<div class="pick-row"><span class="eyebrow">TOP PICKS</span>${chips}</div>
 <div class="table-scroll"><table class="desk-table"><thead><tr><th>#</th><th>Stock</th><th class="r">Price</th><th class="r">1W</th><th class="r">1M</th><th class="r">Vol</th><th class="r">RSI</th><th>Trend</th><th>Desk</th><th class="r">Score</th><th>Status</th></tr></thead><tbody>${s.rows.map((r,i)=>`<tr data-symbol="${safe(r.symbol)}" tabindex="0" class="${r.pick?'is-pick':''}"><td class="muted">${i+1}</td><td><b>${safe(r.symbol)}</b><small>${safe(r.sector||'')}</small></td><td class="r">${num(r.price)}</td><td class="r ${tone(r.r5)}">${pct(r.r5)}</td><td class="r ${tone(r.r21)}">${pct(r.r21)}</td><td class="r">${pctAbs(r.vol21,0)}</td><td class="r">${num(r.rsi14,0)}</td><td>${r.trend?'<span class="up">Up</span>':'<span class="muted">—</span>'}</td><td><span class="tag tag-${safe(r.pm_zone).toLowerCase()}">${safe(r.pm_zone)}</span></td><td class="r">${num(r.scan_score)}</td><td>${r.pick?'<span class="tag tag-buy">Pick</span>':r.eligible?'<span class="muted">Eligible</span>':`<span class="muted" title="${safe(r.reasons.join('; '))}">${safe(r.reasons[0]||'')}</span>`}</td></tr>`).join('')}</tbody></table></div><p class="desk-foot">Score = ${safe(s.formula)}. ${s.errors.length?`Unavailable: ${s.errors.map(e=>safe(e.symbol)).join(', ')}.`:''}</p>`;
}

// ---------------------------------------------------------------- portfolio risk
export function mountPortfolio(root,api,{universe=[],watchlist=[],onPick}={}){
 const baskets=[['universe',`Universe (${universe.length})`,universe],['watchlist',`Watchlist (${watchlist.length})`,watchlist]];
 let basket=stored('zien-portfolio-basket','universe');if(!baskets.some(b=>b[0]===basket))basket='universe';
 root.innerHTML=`<div class="desk"><div class="desk-toolbar"><span class="desk-field"><span>Basket</span></span><div class="segmented" role="group" aria-label="Basket">${baskets.map(([k,l])=>`<button type="button" data-basket="${k}" class="${basket===k?'active':''}">${safe(l)}</button>`).join('')}</div><span class="desk-status" id="pfStatus" role="status"></span></div><div id="pfBody"></div></div>`;
 const body=root.querySelector('#pfBody');let seq=0;
 const load=async()=>{const my=++seq,syms=baskets.find(b=>b[0]===basket)[2];
  if(syms.length<2){body.innerHTML='<section class="panel desk-error"><h3>Add at least two stocks</h3><p>Star stocks in the live scanner to build a watchlist basket.</p></section>';return}
  body.innerHTML='<div class="desk-loading">Aligning a year of daily returns and solving the weightings…</div>';
  try{const d=await api(`/api/portfolio?symbols=${encodeURIComponent(syms.join(','))}`);if(my!==seq||!root.isConnected)return;body.innerHTML=renderPortfolio(d);body.querySelectorAll('[data-symbol]').forEach(r=>r.onclick=()=>{setSymbol(r.dataset.symbol);onPick?.(r.dataset.symbol)})}
  catch(e){if(my!==seq)return;body.innerHTML=errorBox(e,'basket')}};
 root.querySelectorAll('[data-basket]').forEach(b=>b.onclick=()=>{basket=b.dataset.basket;store('zien-portfolio-basket',basket);root.querySelectorAll('[data-basket]').forEach(x=>x.classList.toggle('active',x===b));load()});
 load();
}
function renderPortfolio(d){
 const W=d.weightings,symbols=[...d.stocks].sort((a,b)=>a.symbol.localeCompare(b.symbol));
 const best=W.reduce((a,b)=>a.ann_vol<b.ann_vol?a:b);
 return `
 <section class="desk-kpis">
  ${kpi('Average pairwise correlation',num(d.avg_correlation),'',`${d.stocks.length} stocks · ${d.days} trading days`)}
  ${kpi('Market factor share',pctAbs(d.pc1_share,0),'','Variance explained by the first principal component')}
  ${kpi('Lowest-risk weighting',best.name,'',`${pctAbs(best.ann_vol,1)} annual volatility`)}
  ${kpi('Covariance shrinkage',pctAbs(d.shrinkage,0),'','Ledoit-Wolf weight on the structured target')}
 </section>
 <section class="panel"><header class="desk-head"><div><h3>Weighting schemes</h3><p>${safe(d.note)}</p></div></header><div class="table-scroll"><table class="desk-table"><thead><tr><th>Scheme</th><th class="r">Forecast vol</th><th class="r">Realised vol</th><th class="r">1y return</th><th class="r">Sharpe</th><th class="r">Max DD</th><th class="r">Diversification ratio</th><th class="r">Effective N</th><th>Largest risk</th></tr></thead><tbody>${W.map(w=>`<tr><td><b>${safe(w.name)}</b></td><td class="r">${pctAbs(w.ann_vol,1)}</td><td class="r">${pctAbs(w.realised_vol,1)}</td><td class="r ${tone(w.return)}">${pct(w.return)}</td><td class="r">${num(w.sharpe)}</td><td class="r down">${pct(w.max_dd)}</td><td class="r">${num(w.diversification_ratio)}</td><td class="r">${num(w.effective_n,1)}</td><td>${safe(w.top_risk)} <small>${pctAbs(w.top_risk_share,0)} of risk</small></td></tr>`).join('')}</tbody></table></div>
  ${lineChart(W.map((w,i)=>({values:w.curve,color:PALETTE[i],width:1.5})),{height:200,yFormat:v=>`${((v-1)*100).toFixed(0)}%`,label:'Weighting equity curves'})}${legend(W.map((w,i)=>[PALETTE[i],w.name]))}
 </section>
 <section class="desk-grid pf-grid">
  ${panel('Weights by stock',`<div class="table-scroll"><table class="desk-table"><thead><tr><th>Stock</th>${W.map(w=>`<th class="r">${safe(w.name.split(' ')[0])}</th>`).join('')}<th class="r">Beta</th><th class="r">Vol</th><th class="r">Avg corr</th></tr></thead><tbody>${symbols.map(s=>`<tr data-symbol="${safe(s.symbol)}" tabindex="0"><td><b>${safe(s.symbol)}</b><small>${safe(s.sector)}</small></td>${W.map(w=>`<td class="r"><span class="wbar" style="--w:${Math.min(100,w.weights[s.symbol]*400)}%">${pctAbs(w.weights[s.symbol],1)}</span></td>`).join('')}<td class="r">${num(s.beta)}</td><td class="r">${pctAbs(s.ann_vol,0)}</td><td class="r">${num(s.avg_corr)}</td></tr>`).join('')}</tbody></table></div>`,{sub:'Minimum variance and risk parity favour low-volatility, low-correlation names.'})}
  ${panel('Correlation map',heatmap(d.symbols,d.correlation)+`<div class="pair-lists"><div><h4 class="mini-head">Most correlated</h4>${d.most_correlated.map(p=>`<p>${safe(p.a)} · ${safe(p.b)} <b>${num(p.corr)}</b></p>`).join('')}</div><div><h4 class="mini-head">Best diversifiers</h4>${d.least_correlated.map(p=>`<p>${safe(p.a)} · ${safe(p.b)} <b>${num(p.corr)}</b></p>`).join('')}</div></div>`,{sub:'Ordered by loading on the market factor. Darker blue = moves together.'})}
 </section>`;
}

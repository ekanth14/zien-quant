'use strict';
const $ = id => document.getElementById(id);
const root = $('content'), notice = $('notice'), tools = $('tools');
const pages = {'/':'Desk','/markets':'Markets','/scanner':'Scanner','/lab':'Strategy Lab','/bots':'Paper bots','/system':'System','/pnl':'Profit & loss'};
const path = location.pathname.replace(/\/$/, '') || '/';
const query = new URLSearchParams(location.search);
const portfolioView = path==='/lab' && query.get('view')==='portfolio';
let symbol = query.get('symbol') || 'BPCL', interval = query.get('interval') || '1d', product = 'CNC';
let compact = localStorage.getItem('india.units') !== 'full', authenticated = false, busy = false, checking = false;
let nextEvent;
let lastChart, listing, updateTable, lastDesk, lastLab, lastReport;
const fmt = new Intl.NumberFormat('en-IN',{maximumFractionDigits:2});
const date = t => t ? new Date(t*1000).toLocaleString('en-IN',{timeZone:'Asia/Kolkata',day:'2-digit',month:'short',year:'numeric',hour:'2-digit',minute:'2-digit',hour12:false})+' IST' : 'Unavailable';
const num = n => n == null || !Number.isFinite(Number(n)) ? '—' : fmt.format(n);
const pct = n => n == null ? '—' : (n>0?'+':'')+num(n*100)+'%';
function money(n) {
  if (n == null) return '—';
  const a=Math.abs(n);
  return '₹'+(compact && a>=1e7?num(n/1e7)+' Cr':compact && a>=1e5?num(n/1e5)+' L':num(n));
}
const esc = s => String(s ?? '—').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const panel = (title,html) => '<section class="panel"><div class="ph"><h2>'+esc(title)+'</h2></div>'+html+'</section>';
const kv = (name,value) => '<div class="kv"><span>'+esc(name)+'</span><strong>'+esc(value)+'</strong></div>';
const cell = (s,cl='') => '<td class="'+cl+'">'+esc(s)+'</td>';
const table = (headers,rows,empty='No records available.') => rows.length?'<div class="tbl-wrap"><table><thead><tr>'+headers.map(h=>'<th>'+esc(h)+'</th>').join('')+'</tr></thead><tbody>'+rows.map(r=>'<tr>'+r+'</tr>').join('')+'</tbody></table></div>':'<p class="empty">'+esc(empty)+'</p>';
const link = s => '<td><a href="/?symbol='+encodeURIComponent(s)+'">'+esc(s)+'</a></td>';
const opts = list => list.map(s=>'<option>'+esc(s)+'</option>').join('');
const label = (s,html) => '<label>'+esc(s)+html+'</label>';
async function api(route,body) {
  const res = await fetch('/api/'+route,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const data = await res.json();
  if (!res.ok) throw Error(data.error || 'Request failed');
  return data;
}
async function status(){
  const s=await api('status'); authenticated=s.authenticated; nextEvent=s.next_event;
  $('account').textContent=authenticated?'Sign out':'Sign in';
  $('mode').textContent=s.mode; $('session').textContent='NSE · '+s.session.status;
  $('halt').textContent=s.halted?'Halt engaged':'Halt released';
  $('halt').className=s.halted?'negative':'';
  $('units').textContent=compact?'₹ L / Cr':'₹ Full';
}
function chart(bars){
  const c=$('chart'); if(!c||!bars.length)return;
  const w=c.clientWidth,h=c.clientHeight,dpr=window.devicePixelRatio||1;
  c.width=w*dpr;c.height=h*dpr;const g=c.getContext('2d');g.scale(dpr,dpr);
  const b=bars.slice(w<450?-55:-95), pad=55,x0=2, pw=w-pad;
  const keys=[['ema20','#ffc56b'],['ema50','#6aa8ff'],['ema200','#b18cff'],['vwap','#4fe3ff']];
  const vals=b.flatMap(d=>[d.l,d.h,...keys.map(([k])=>d[k])].filter(Number.isFinite));
  const low=Math.min(...vals),high=Math.max(...vals),vmax=Math.max(1,...b.map(d=>d.v)),ph=h*.72;
  const y=p=>8+(high-p)/(high-low||1)*ph,x=i=>x0+(i+.5)*pw/b.length,span=Math.max(1,pw/b.length*.65);
  g.font='10px Consolas';g.fillStyle='#a2a8b4';
  for(let j=0;j<=4;j++){let p=low+(high-low)*j/4;g.strokeStyle='#32343a';g.beginPath();g.moveTo(0,y(p));g.lineTo(pw,y(p));g.stroke();g.fillText(num(p),pw+4,y(p)+3);}
  b.forEach((d,i)=>{g.fillStyle=g.strokeStyle=d.c>=d.o?'#2ee6a6':'#ff5d7d';g.beginPath();g.moveTo(x(i),y(d.h));g.lineTo(x(i),y(d.l));g.stroke();g.fillRect(x(i)-span/2,Math.min(y(d.o),y(d.c)),span,Math.max(1,Math.abs(y(d.o)-y(d.c))));g.globalAlpha=.45;g.fillRect(x(i)-span/2,h-16-span*.1-(h*.16*d.v/vmax),span,h*.16*d.v/vmax);g.globalAlpha=1;});
  for(const [key,color] of keys){g.beginPath();g.strokeStyle=color;let started=false;b.forEach((d,i)=>{if(d[key]==null)return;if(!started){g.moveTo(x(i),y(d[key]));started=true;}else g.lineTo(x(i),y(d[key]));});g.stroke();}
  g.fillStyle='#a2a8b4';g.fillText(date(b[0].t).split(',')[0],0,h-1);g.fillText(date(b.at(-1).t).split(',')[0],Math.max(80,pw-85),h-1);
}
function toolbar(){
  tools.innerHTML='<form id="selection" class="controls">'+label('NSE symbol','<input id="symbol" required maxlength="24" size="14" value="'+esc(symbol)+'">')+label('Interval','<select id="interval">'+opts(['5m','15m','1h','1d','1wk'])+'</select>')+(path==='/lab'?label('Product','<select id="product">'+opts(['CNC','MIS'])+'</select>'):'')+'<button class="primary">'+(path==='/lab'?'Run lab':'Load')+'</button></form>';
  $('interval').value=interval;
  $('selection').onsubmit=e=>{e.preventDefault();if(busy)return;symbol=$('symbol').value.trim().toUpperCase();interval=$('interval').value;product=$('product')?.value||'CNC';load();};
  if(path==='/lab')tools.insertAdjacentHTML('beforeend','<a href="/lab?view=portfolio">Portfolio replay →</a>');
}
function drawDesk(d){
  lastDesk=d;lastChart=d.chart;
  const votes=d.votes.map(m=>'<tr>'+cell(m.name)+cell(m.vote>0?'+1':m.vote,m.vote>0?'positive':m.vote<0?'negative':'')+cell(m.weight)+' </tr>').join('');
  root.innerHTML='<div class="grid"><div class="stack">'+panel(d.symbol+' · NSE', '<div class="price">'+esc(money(d.price))+'</div><div class="'+(d.change>=0?'positive':'negative')+'">'+esc(pct(d.change))+' last bar</div><canvas class="chart" id="chart" role="img" aria-label="Closed-bar candlesticks, moving averages, VWAP and volume"></canvas><div class="legend"><span>EMA 20 · amber</span><span>50 · blue</span><span>200 · violet</span><span>VWAP · cyan</span></div><p>'+esc(d.source)+' · '+esc(date(d.as_of))+'</p>')+ panel('Fleet agents',agentTable(d.fleet))+'</div><div class="stack">'+panel('Rule-model votes','<table><thead><tr><th>Model</th><th>Vote</th><th>Weight</th></tr></thead><tbody>'+votes+'</tbody></table>'+kv('Weighted score',num(d.score))+kv('Rule bias',d.rule_bias))+
    panel('Flow and sizing',kv('Bulk-volume VPIN',num(d.flow.vpin))+kv('Volatility ratio',num(d.flow.vol_ratio))+kv('Risk multiplier',num(d.flow.multiplier)+'×')+'<p>Calculated from '+num(d.count)+' archived closed bars.</p>')+panel('Decision models',kv('Veto-only decision',d.overlay?.action??d.rule_bias)+Object.entries(d.overlay?.votes||{}).map(([k,v])=>kv(k,v)).join('')+'<p>Local debate and classifiers evaluate fleet proposals.</p><a href="/system">View system health →</a>')+'</div></div>';chart(lastChart);
}
function renderDirectory(rows,scannerPage=false){
  listing=rows;
  if(!$('search')){
    tools.innerHTML=label('Search','<input id="search" type="search" placeholder="Symbol or company">')+label('Sector','<select id="sector">'+opts(['All',...new Set(rows.map(r=>r.sector).filter(Boolean).sort())])+'</select>')+label('Sort','<select id="sort">'+opts(scannerPage?['Score','Symbol','Turnover']:['Symbol','Change','Turnover'])+'</select>')+label('Filter','<select id="filter">'+opts(scannerPage?['All rows','Eligible','Excluded']:['All EQ','F&O only','Hide surveillance','Nifty members'])+'</select>');
    for(const id of ['search','sector','sort','filter']) $(id).oninput=()=>updateTable();
  }
  function paint(){
    const term=$('search').value.toUpperCase(), sector=$('sector').value, sort=$('sort').value, filter=$('filter').value;
    const found=listing.filter(r=>(r.symbol+' '+r.name).toUpperCase().includes(term)&&(sector==='All'||r.sector===sector)&&
      (filter!=='F&O only'||r.fo===true)&&(filter!=='Hide surveillance'||r.surveillance===false)&&(filter!=='Nifty members'||r.nifty_member===true)&&
      (filter!=='Eligible'||!r.reasons.length)&&(filter!=='Excluded'||r.reasons.length));
    if(sort==='Symbol')found.sort((a,b)=>a.symbol.localeCompare(b.symbol));else {const key={Change:'change',Turnover:'turnover',Score:'score'}[sort];found.sort((a,b)=>(b[key]??-Infinity)-(a[key]??-Infinity));}
    const cols=scannerPage?['Symbol','Tier','Score','Eligibility','Delivery %','Sector strength']:['Symbol','Company','Last price','Change','Turnover','52w high','52w low','Circuit band','Sector','F&O','Surveillance','As of'];
    const lines=found.map(r=>link(r.symbol)+(scannerPage?[r.tier,num(r.score),r.reasons.join(' · ')||'Eligible',num(r.delivery_pct),pct(r.sector_strength)]:
      [r.name,money(r.price),pct(r.change),money(r.turnover),money(r.high52),money(r.low52),r.lower&&r.upper?money(r.lower)+' – '+money(r.upper):'—',r.sector,r.fo,r.surveillance,date(r.as_of)]).map(v=>cell(v)).join(''));
    $('listing').innerHTML=panel(num(found.length)+' instruments',table(cols,lines,'No matching instruments.'));}
  updateTable=paint;paint();
}
function drawLab(r){
  lastLab=r; const cols=['Strategy','Net','CAGR','Sharpe','Sortino','Drawdown','Calmar','Trades','Win','PF','Exposure','IS','OOS','OOS · 2× slippage','Slippage','Timing p','OOS trades','Net expectancy','DSR p','Gate'];
  const tested=r.rows.filter(row=>row.p!=null);
  const noTimingEdge=tested.length>0&&tested.every(row=>row.p>=.05/(r.rows.length+r.missing.length));
  const gateSummary=noTimingEdge?'<p>No strategy beat random timing after correction for '+(r.rows.length+r.missing.length)+' candidates.</p>':'';
  const lines=r.rows.map(s=>[s.name,pct(s.net),pct(s.cagr),num(s.sharpe),num(s.sortino),pct(s.drawdown),num(s.calmar),s.trades,pct(s.win_rate),num(s.profit_factor),pct(s.exposure),pct(s.in_sample),pct(s.oos),pct(s.stress_oos),money(s.slippage),s.p?.toFixed(4),s.oos_trades,pct(s.expectancy),s.dsr_p.toFixed(4),s.reasons.join(' · ')||'PASS'].map(v=>cell(v)).join(''));
  root.innerHTML='<div class="stack">'+panel(r.promoted.length+' promoted',gateSummary+kv('Candidates tested',r.rows.length)+kv('Purged splits / PBO',r.splits+' / '+pct(r.pbo))+'<p>'+esc(r.source)+' · '+esc(date(r.as_of))+' · ₹1 lakh per opportunity · '+r.product+' · after charges, before personal taxes</p>')+panel('Strategy comparison',table(cols,lines))+panel('Formulas and indicators','<p>Market fills carry volume-based slippage and a participation cap using earlier closed bars. Promotion also requires positive out-of-sample return at double the modeled slippage.</p>'+kv('Indicator catalog',r.catalog.features??r.catalog.status)+'<details><summary>Latest feature values</summary>'+table(['Feature','Value'],Object.entries(r.catalog.latest||{}).map(([k,v])=>cell(k)+cell(num(v))))+'</details>')+'</div>';
}
function replayResults(r){
  const points=r.curve.map(s=>s.nav), lo=Math.min(...points), hi=Math.max(...points);
  const coords=points.map((v,i)=>[8+i*584/Math.max(1,points.length-1),106-96*(v-lo)/(hi-lo||1)].join(',')).join(' ');
  const chart='<svg viewBox="0 0 600 112" width="100%" height="130" role="img" aria-label="Portfolio value in rupees over the replay"><polyline stroke="#2ee6a6" stroke-width="2" fill="none" points="'+coords+'"/></svg>';
  const fills=r.fills.slice().reverse().map(f=>[f.day,f.symbol,f.side,f.qty,money(f.price),money(f.fee),money(f.slippage)].map(v=>cell(v)).join(''));
  const last=r.curve.at(-1);
  $('replayResults').innerHTML='<div class="stack">'+panel(r.name,kv('Archive dates',r.start+' to '+r.end)+
    kv('Portfolio return',pct(r.net))+kv('Gross equal-weight watchlist benchmark',pct(r.benchmark))+kv('Max drawdown',pct(r.drawdown))+
    kv('Charges',money(r.fees))+kv('Modeled slippage',money(r.slippage))+kv('Fills',r.fill_count)+kv('Unfilled instructions',r.unfilled)+
    kv('Available cash',money(last.cash))+kv('Receivables',money(last.unsettled))+'<p>'+esc(r.sources.join(' · '))+'</p>')+
    panel('Portfolio value',chart)+panel('Final holdings',table(['NSE symbol','Shares'],Object.entries(r.holdings).map(([s,q])=>link(s)+cell(q))))+
    panel('Latest fills',table(['Session (IST)','Symbol','Side','Shares','Price','Charges','Slippage'],fills))+'</div>';
}
async function setupReplay(){
  const defaults=await api('portfolio-replay');
  tools.innerHTML='<a href="/lab">← Single-stock Lab</a>';
  root.innerHTML=panel('Portfolio settings','<form id="replayForm" class="controls">'+
    label('NSE watchlist','<input name="symbols" required size="38" maxlength="310" value="'+esc(defaults.symbols.join(', '))+'">')+
    label('Strategy','<select name="model">'+Object.entries(defaults.models).map(([k,v])=>'<option value="'+esc(k)+'">'+esc(v)+'</option>').join('')+'</select>')+
    label('Start','<input name="start" type="date" required value="'+esc(defaults.start)+'">')+
    label('End','<input name="end" type="date">')+label('Capital ₹','<input name="capital" type="number" min="10000" max="100000000" required value="'+esc(defaults.capital)+'">')+
    label('Slippage','<select name="stress"><option value="1">Base</option><option value="2">Double</option></select>')+
    '<button class="primary">Run replay</button></form><p>Signals use the first archived close each month. Sales use the next open and buys use the following open after modeled settlement. The watchlist is user-selected and results use archived prices.</p>')+
    '<div id="replayResults" aria-live="polite"></div>';
  const form=$('replayForm'),button=form.querySelector('button');
  form.onsubmit=async event=>{
    event?.preventDefault();
    if(button.disabled)return;
    button.disabled=true;
    $('replayResults').textContent='';
    notice.textContent='Replaying monthly NSE sessions…';
    try{
      replayResults(await api('portfolio-replay?'+new URLSearchParams(new FormData(form))));
      notice.textContent='';
    }catch(error){notice.textContent=error.message;}
    finally{button.disabled=false;}
  };
  await form.onsubmit();
}
async function act(action){
  const payload={action,mode:$('runMode')?.value||'PAPER'};
  if(action==='release'){const password=prompt('Administrator password to release the halt');if(!password)return;payload.password=password;}
  try{await api('control',payload);await status();await load();}catch(e){notice.textContent=e.message;}
}
function agentTable(fleet){
 return kv('Last heartbeat',date(fleet.stamp))+table(['Agent','State','Last event'],
   Object.entries(fleet.agents||{}).map(([name,a])=>cell(name)+cell(a.state)+cell(date(a.last))),'No fleet heartbeat recorded.');
}
function drawSystem(s){
  const a=s.startup;checking=Boolean(a.running);
  const groups=(a.checks||[]).map(c=>cell(c.group)+cell(c.name)+cell(c.status.toUpperCase(),c.status==='fail'?'negative':c.status==='ok'?'positive':'warn')+cell(num(c.latency_ms))+cell(c.detail,'checks'));
  const buttons=['check','start','stop','halt','release'].map((v,i)=>'<button data-action="'+v+'" class="'+(v==='start'?'primary':v==='halt'?'danger':'')+'">'+['Run checks','Start all','Stop fleet','Halt','Release halt'][i]+'</button>').join('');
  root.innerHTML='<div class="stack">'+panel('Startup checks','<div class="controls">'+label('Mode','<select id="runMode">'+opts(['PAPER','OBSERVE'])+'</select>')+buttons+'</div><p>'+esc(a.verdict)+'</p>'+table(['Group','Check','Status','ms','Detail'],groups,'No startup checks recorded.'))+'<div class="grid">'+panel('Fleet health',agentTable(s.fleet))+panel('Broker and exchange',kv('Broker','FYERS · human login')+kv('Live trading',s.live)+kv('MIS square-off',s.calendar.mis_flat+' IST')+'<p>For a broker session, run <code>python scripts/connect_fyers.py</code> locally. Complete 2FA in the FYERS window.</p><a href="https://login.fyers.in/" target="_blank" rel="noreferrer">Open FYERS login ↗</a><details><summary>Trading holidays</summary><p>'+esc(s.calendar.holidays.join(' · '))+'</p></details>')+'</div></div>';
  const evidence=a.checks||[], quote=evidence.find(c=>c.name==='Quote'&&c.status==='ok');
  const modelRows=evidence.filter(c=>['Models','LLMs'].includes(c.group)).map(c=>cell(c.name)+cell(c.status)+cell(c.detail,'checks'));
  root.querySelector('.stack').insertAdjacentHTML('beforeend',
    panel('Device and market data',kv('System',s.device.system+' · Python '+s.device.python)+kv('Logical processors',s.device.cpus)+
      kv('Last provider quote',date(s.last_quote))+kv('Quote check round trip',quote?num(quote.latency_ms)+' ms':'Awaiting verified session'))+
    panel('AI systems',table(['System','Status','Evidence'],modelRows,'Run system checks to inspect model responses.'))+
    panel('Account protections',kv('Capital per position',pct(s.risk.position_cap))+kv('Daily loss limit',pct(s.risk.loss_limit))+
      kv('Peak drawdown limit',pct(s.risk.drawdown_limit))+kv('Daily entry cap',s.risk.daily_cap)+kv('Live routing',s.live)));
  document.querySelectorAll('[data-action]').forEach(b=>b.onclick=()=>act(b.dataset.action));
}
function equityChart(history){
  if(!history.length)return '<p>No account marks yet.</p>';
  const values=history.map(r=>r.last),low=Math.min(...values),high=Math.max(...values);
  const points=values.map((v,i)=>[10+i*580/Math.max(1,values.length-1),88-76*(v-low)/(high-low||1)].join(',')).join(' ');
  let peak=history[0].opening,drawdown=0;
  for(const day of history){drawdown=Math.max(drawdown,1-day.low/peak);peak=Math.max(peak,day.high);}
  return '<svg viewBox="0 0 600 100" width="100%" height="110" role="img" aria-label="Paper account equity at the last recorded mark each day"><polyline fill="none" stroke="#2ee6a6" stroke-width="2" points="'+points+'"/></svg>'+kv('Prior-peak drawdown',pct(drawdown))+table(['Session','Opening NAV','Last NAV','Daily P&L'],history.slice(-30).reverse().map(d=>[d.day,money(d.opening),money(d.last),money(d.last-d.opening)].map(v=>cell(v)).join('')));
}
function drawPnl(r){
  lastReport=r;
  const now=new Date(), today=new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Kolkata',year:'numeric',month:'2-digit',day:'2-digit'}).format(now);
  const cutoff=days=>new Date(now.getTime()-days*86400000).toISOString().slice(0,10);
  const periods=[['Today',today],['7 days',cutoff(6)],['30 days',cutoff(29)],['Financial year',(Number(today.slice(0,4))-(Number(today.slice(5,7))<4?1:0))+'-04-01'],['All','']];
  const periodRows=periods.map(([name,start])=>{const trades=r.trades.filter(t=>t.closed>=start);return cell(name)+cell(trades.length)+cell(money(trades.reduce((a,t)=>a+t.net,0)));});
  const tiles=[['Net P&L',money(r.net)],['Realised',money(r.realised)],['Unrealised',money(r.net-r.realised)],['Charges paid',money(r.charges)],['Win rate',pct(r.win_rate)],['Break-even wins',pct(r.break_even)],['Tax estimate',money(Object.values(r.tax_years).reduce((a,v)=>a+v.estimate,0))]];
  const metaRows=[];for(const key of ['thx02_p','laya_p'])for(const take of [true,false]){let t=r.trades.filter(x=>x.meta[key]!=null&&(x.meta[key]>=.5)===take);metaRows.push(cell(key)+cell(take?'Take':'Skip')+cell(t.length)+cell(t.length?money(t.reduce((a,x)=>a+x.net,0)/t.length):'—'));}
  root.innerHTML='<div class="stack">'+panel('Paper account','<div class="tiles">'+tiles.map(([k,v])=>'<div><small>'+k+'</small><strong class="big">'+esc(v)+'</strong></div>').join('')+'</div><p>SQLite paper journal · marks are last observed fills or quotes. Tax estimate excludes business income, cess and surcharge.</p>')+panel('Equity and daily P&L',equityChart(r.equity))+panel('Periods',table(['Period','Closed trades','Realised net'],periodRows))+panel('Open positions',table(['Stock','Qty','Entry','Mark','Unrealised','To stop','To target','Tier'],r.positions.map(p=>link(p.symbol)+[p.qty,money(p.entry),money(p.mark),money((p.mark-p.entry)*p.qty-p.buy_fee),pct(p.stop/p.mark-1),pct(p.target/p.mark-1),p.tier].map(v=>cell(v)).join('')),'No open paper positions.'))+
    panel('Closed trades',table(['Stock','Exit reason','Tier','Charges','Net'],r.trades.slice().reverse().map(p=>link(p.symbol)+[p.reason,p.tier,money(p.charges),money(p.net)].map(v=>cell(v)).join('')),'No closed trades yet.'))+
    panel('Attribution',table(['Group','Value','Net'],Object.entries(r.by).flatMap(([g,o])=>Object.entries(o).map(([k,v])=>cell(g)+cell(k)+cell(money(v))))))+
    panel('Meta-label outcomes',table(['Model','Filter','Judged','Mean net'],metaRows))+panel('Decision funnel and vetoes',table(['Event','Count'],Object.entries({...r.funnel,...r.vetoes}).map(([k,v])=>cell(k)+cell(v))))+
    panel('Recent fills',table(['Stock','Side','Qty','Price','Total charges','Breakdown'],r.fills.slice(-100).reverse().map(f=>link(f.symbol)+[f.side,f.qty,money(f.price),money(f.charges.total),Object.entries(f.charges).filter(([k])=>k!=='total').map(([k,v])=>k+' '+money(v)).join(' · ')].map(v=>cell(v)).join(''))))+'</div>';
}
function drawBots(s){
  root.innerHTML='<div class="stack">'+panel('Create a paper bot','<form class="controls" id="botForm">'+label('NSE symbol','<input name="symbol" value="NIFTYBEES" required>')+label('Strategy','<select name="kind">'+opts(['SIP','GRID'])+'</select>')+label('Wallet ₹','<input type="number" name="budget" value="120000" min="1000" required>')+label('Grid step %','<input type="number" name="step" value="2" min=".2" max="15" step=".1" required>')+'<button>Create bot</button></form>')+panel('Paper wallets',table(['Type','Symbol','Invested','Qty','Equity','Net','Vs hold','Fills'],s.rows.map(b=>cell(b.kind)+link(b.symbol)+[money(b.invested),b.qty,money(b.equity),money(b.net),money(b.vs_hold),b.fills].map(v=>cell(v)).join('')),'No paper bots yet.'))+'</div>';
  $('botForm').onsubmit=async e=>{e.preventDefault();const b=Object.fromEntries(new FormData(e.target));b.step=Number(b.step)/100;try{await api('bots',b);await load();}catch(err){notice.textContent=err.message;}};
}
async function load(){
  if(busy)return;busy=true;notice.textContent='';
  try{
    if(path==='/')drawDesk(await api('desk?'+new URLSearchParams({symbol,interval})));
    if(path==='/markets'){root.innerHTML='<div id="listing"></div>';renderDirectory((await api('markets')).rows);}
    if(path==='/scanner'){const s=await api('scanner');root.innerHTML='<div class="stack">'+panel('Scanner autopilot',kv('Fleet',s.running?s.mode+' active':'Stopped')+kv('Last rotation',date(s.rotation.stamp))+kv('Next scheduled rotation',s.running&&s.rotation.next?date(s.rotation.next)+' while flat':'Awaiting active session')+'<a href="/system">Fleet controls →</a>')+panel('Shortlist · '+s.picks.length+' eligible picks',s.picks.map(r=>kv(r.symbol,r.tier+' · '+num(r.score))).join('')+'<p>'+esc(s.risk_off===null?'Market regime unavailable.':s.risk_off?'Risk-off · TREND only':'Normal market regime')+'</p><details><summary>Scanner method and rotation</summary><p>Rank skip-month momentum, weekly return, turnover and ATR. Rotate at 09:20 IST and every 75 minutes through 14:30 while flat. Each exclusion is shown below.</p></details>')+'<div id="listing"></div></div>';renderDirectory(s.rows,true);}
    if(portfolioView)await setupReplay();
    else if(path==='/lab'){notice.textContent='Testing strategies on closed bars…';drawLab(await api('lab?'+new URLSearchParams({symbol,interval,product})));notice.textContent='';}
    if(path==='/system')drawSystem(await api('system'));
    if(path==='/bots')drawBots(await api('bots'));
    if(path==='/pnl')drawPnl(await api('pnl'));
  }catch(e){root.innerHTML=panel('Unavailable','<p>'+esc(e.message)+'</p><button id="retry">Try again</button>');$('retry').onclick=load;notice.textContent='';}
  finally{busy=false;}
}
$('title').textContent=portfolioView?'Portfolio replay':pages[path];document.title=$('title').textContent+' · Zien India';
document.querySelector('nav a[href="'+path+'"]')?.setAttribute('aria-current','page');
if(path==='/'||(path==='/lab'&&!portfolioView))toolbar();
$('account').onclick=async()=>{if(authenticated){await api('logout',{});await status();if(['/pnl','/bots'].includes(path))await load();}else $('signin').showModal();};
$('cancel').onclick=()=>$('signin').close();
$('authform').onsubmit=async e=>{e.preventDefault();try{await api('login',{password:$('password').value});$('password').value='';$('signin').close();await status();await load();}catch(err){$('autherror').textContent=err.message;}};
$('units').onclick=()=>{compact=!compact;localStorage.setItem('india.units',compact?'compact':'full');$('units').textContent=compact?'₹ L / Cr':'₹ Full';if(lastDesk)drawDesk(lastDesk);else if(lastReport)drawPnl(lastReport);else if(updateTable)updateTable();else if(path==='/bots')load();};
function clock(){
 if(nextEvent){
   const mins=Math.ceil((nextEvent.at-Date.now()/1000)/60), hours=Math.floor(mins/60);
   $('countdown').textContent=mins>0?nextEvent.label+' in '+(hours?hours+'h ':'')+(mins%60)+'m':'';
 }
 $('clock').textContent=new Date().toLocaleTimeString('en-GB',{timeZone:'Asia/Kolkata'})+' IST';}
clock();setInterval(clock,1000);window.addEventListener('resize',()=>lastChart&&chart(lastChart));
status().catch(e=>notice.textContent=e.message);load();let ticks=0;
setInterval(()=>{ticks++;if(document.hidden||busy||$('signin').open||document.activeElement.matches('input,select'))return;
 if(ticks%15===0){status().catch(e=>notice.textContent=e.message);if(path!=='/lab')load();}
 else if(path==='/system'&&checking&&ticks%2===0)load();},1000);

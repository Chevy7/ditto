'use strict';
const $ = (s, p = document) => p.querySelector(s);
const $$ = (s, p = document) => [...p.querySelectorAll(s)];
const glyphs = {
 home:'M3 4h8v8H3z M15 4h6v5h-6z M3 16h8v4H3z M15 13h6v7h-6z',
 candles:'M3 6h4v8H3z M5 3v3m0 8v4 M10 11h4v7h-4z M12 6v5m0 7v3 M17 5h4v6h-4z M19 3v2m0 6v5',
 star:'M12 2.4l3.04 6.07 6.7 1-4.85 4.75 1.15 6.7L12 17.74 5.96 20.92l1.15-6.7-4.85-4.75 6.7-1Z',
 plan:'M8 5H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2h-3 M8 3v4m8-4v4 M3 10h18 M8.5 15.5l2 2 4-4',
 wallet:'M21 9V8c0-1.1-.9-2-2-2H5a1.5 1.5 0 0 1-.4-3L16 1.9v4 M3 4.5V18a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-1.5 M21 10h-5a3 3 0 0 0 0 6h5z M16.5 13h.1',
 keyboard:'M4 5h16a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2Z M6 9h.1m4 0h.1m4 0h.1m4 0h.1M6 12h.1m4 0h.1m4 0h.1m4 0h.1M8 15h8',
 sun:'M17 12a5 5 0 1 1-10 0 5 5 0 0 1 10 0Z M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5',
 moon:'M21 13.5A9 9 0 1 1 10.5 3 7.6 7.6 0 0 0 21 13.5Z',
 search:'M17.5 10.3a7.2 7.2 0 1 1-14.4 0 7.2 7.2 0 0 1 14.4 0ZM16 16l5 5',
 right:'m9 5 7 7-7 7',left:'m15 5-7 7 7 7',next:'M3 12h17m-7-7 7 7-7 7',down:'M12 3v17m-6-6 6 6 6-6',up:'M12 21V4m-6 6 6-6 6 6',
 close:'M6 6l12 12M6 18 18 6', check:'m4 12 5 5L20 6', plus:'M12 4v16M4 12h16',
 chip:'M5 5h14v14H5zM9 9h6v6H9zM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3',
 tower:'M12 11v10m-5 0 5-10 5 10M8 18h8M8 6a6 6 0 0 0 0 8m8-8a6 6 0 0 1 0 8M5 3a10 10 0 0 0 0 14M19 3a10 10 0 0 1 0 14M12 9.8v.2',
 metal:'m2 9 5-6h10l5 6-10 12zM2 9h20M12 3 8 9l4 12 4-12z',
 bank:'M2 8 12 3l10 5v1H2zM5 12v6m4.5-6v6m5-6v6m4.5-6v6M3 21h18',
 food:'M4 8h14v6a6 6 0 0 1-6 6h-2a6 6 0 0 1-6-6zM18 9h1a3 3 0 0 1 0 6h-1M7 3v2m4-2v2m4-2v2',
 bolt:'M13 2 4 14h7l-1 8L20 9h-8z',
 med:'M5 12l7-7a5 5 0 0 1 7 7l-7 7a5 5 0 0 1-7-7ZM8.5 8.5l7 7',
 car:'m4 10 2-5h12l2 5M3 18v2m18-2v2M4 10h16l2 3v5H2v-5zM6 14h2m8 0h2',
 wave:'M2 9c4 0 5-6 10-6s5 6 10 6M2 15c4 0 5-6 10-6s5 6 10 6M2 21c4 0 5-6 10-6s5 6 10 6',
 bars:'M3 13v5M8 7v11M13 3v15M18 11v7M23 15v3',
};
const icon = n => '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="'+glyphs[n]+'"/></svg>';
const demo = [
 ['电子','chip','#b098ff',[229,15,73],[-1.3,-.2,.4,1.1,1.9,2.7,1.1,.6,-.5,-1.4,-.8,.1,.7,-1.2,-2.3,-.3,.68,1.56,1.89,2.46],
 '中芯国际 688981 64.53 61.66,北方华创 002371 356.80 343.50,立讯精密 002475 37.62 36.60,工业富联 601138 26.16 25.58,海光信息 688041 135.76 136.38,韦尔股份 603501 109.18 110.62'],
 ['通信','tower','#73acfd',[82,8,44],[.8,.9,2.5,1.6,-.3,-1.1,.5,.9,1.5,-.6,-1.3,-1.5,-2,-.4,.6,1.1,1.6,.3,-.8,1.87],
 '中际旭创 300308 126.60 118.50,新易盛 300502 107.55 102.82,天孚通信 300394 99.50 96.37,中兴通讯 000063 36.48 35.98,中国移动 600941 105.66 105.82,中国电信 601728 6.69 6.75'],
 ['有色金属','metal','#f6b973',[73,3,56],[.3,-.2,-.8,-2.2,-1.4,-.3,1.2,2.1,.6,.9,-.5,.2,1.5,2.7,1.6,.9,-.3,-.8,.55,1.04],
 '紫金矿业 601899 19.53 18.85,洛阳钼业 603993 8.42 8.21,山东黄金 600547 32.60 31.84,中国铝业 601600 8.14 8.05,铜陵有色 000630 3.32 3.35,赣锋锂业 002460 30.40 31.27'],
 ['银行','bank','#8ececa',[21,4,17],[-.4,.9,.7,-.2,-.4,-.3,-1.2,.2,.4,.8,1.3,.94,.8,.3,-.7,-.4,.5,.19,1.14,.52],
 '招商银行 600036 42.31 41.69,工商银行 601398 7.43 7.35,建设银行 601939 8.91 8.84,农业银行 601288 6.33 6.29,兴业银行 601166 22.38 22.44,交通银行 601328 7.86 7.95'],
 ['食品饮料','food','#ff9690',[49,8,75],[1.8,1.2,-1.3,-.8,-2.1,-.7,.5,.9,.2,.4,-.7,-.9,1.4,-.6,-.4,1.8,1.4,-1.21,-.5,-.38],
 '山西汾酒 600809 177.35 174.69,青岛啤酒 600600 68.31 67.88,伊利股份 600887 27.83 27.90,贵州茅台 600519 1442.22 1450.77,五粮液 000858 129.15 131.37,泸州老窖 000568 126.70 130.35'],
 ['汽车','car','#94b7f5',[88,14,178],[.4,1.7,2.3,.2,.4,-.3,-.9,-1.6,.2,1.1,1.8,-.5,-1.2,.4,-.7,-1.2,-1.98,.41,1.37,-.92],
 '比亚迪 002594 109.65 106.55,长安汽车 000625 13.10 12.99,赛力斯 601127 128.01 128.63,长城汽车 601633 25.45 25.76,上汽集团 600104 15.08 15.50,福耀玻璃 600660 54.44 56.37'],
 ['电力设备','bolt','#f2d169',[95,13,245],[-.9,-1.4,-2.4,-1.8,.6,1.9,-.2,.8,-1.1,-1.7,-.9,.2,1.6,2.1,1.1,-.39,-1.32,-2.04,-.78,-1.64],
 '阳光电源 300274 77.89 75.42,宁德时代 300750 282.19 279.95,隆基绿能 601012 16.83 16.93,通威股份 600438 20.71 21.31,亿纬锂能 300014 47.11 48.67,晶科能源 688223 6.88 7.19'],
 ['医药生物','med','#83cfa3',[99,19,356],[2.3,1.6,.7,-.8,-1.3,-2,-.4,1.4,2.3,1.3,.7,-1.5,-1.7,-1.1,.6,.82,-.5,-1.6,-2.4,-2.13],
 '恒瑞医药 600276 47.80 46.90,迈瑞医疗 300760 221.75 221.62,云南白药 000538 54.66 55.21,药明康德 603259 66.68 68.41,爱尔眼科 300015 13.35 13.88,片仔癀 600436 201.26 210.48']
];
const sectors = demo.map(([name,symbol,hue,breadth,days,rows],id)=>({
 id,name,symbol,hue,breadth,days,today:days.at(-1),week:(days.slice(-5).reduce((v,d)=>v*(1+d/100),1)-1)*100,
 stocks:rows.split(',').map(row=>{
  const [name,code,price,previous] = row.split(' ');
  return {name,code,price:+price,previous:+previous,rate:(+price/+previous-1)*100,sector:id};
 })
}));
const all = sectors.flatMap(s=>s.stocks);
const stock = code => all.find(t=>t.code===code);
const watched = new Set(['688981','002475','300308','601899','600036','300750']);
const plans = new Set();
const state = {view:'home',sector:0,sort:'today',order:-1,period:20,code:'688981',months:3,ma:true,queue:'sector',mode:location.hash==='#matrix'?'matrix':'panorama',frame:120,layer:'market',pinned:null};
const current = () => sectors[state.sector];
const fmt = (v,n=2) => v.toLocaleString('en-US',{minimumFractionDigits:n,maximumFractionDigits:n});
const signed = v => (v>0?'+':v<0?'−':'')+fmt(Math.abs(v));
const pct = v => signed(v)+'%';
const cls = v => v>0?'pos':v<0?'neg':'gray';
const rate = v => '<b class="'+cls(v)+'">'+pct(v)+'</b>';
const medal = s => '<i class="medal" style="--hue:'+s.hue+'">'+icon(s.symbol)+'</i>';
const surface = $('#surface'), modal = $('#modal'), dialog = $('#dialog'), tip = $('#tip');
const sortRows = () => sectors.slice().sort((a,b)=>state.order*(a[state.sort]-b[state.sort]));
const tabs = (key,opts) => '<div class="segment push">'+opts.map(([value,text])=>'<button data-'+key+'="'+value+'" aria-pressed="'+(state[key]===value)+'">'+text+'</button>').join('')+'</div>';
const dates = [];
for(let i=0;dates.length<160;i++){
 const d=new Date(Date.UTC(2026,5,5-i)), date=d.toISOString().slice(5,10).replace('-','/');
 if(d.getUTCDay()%6 && !['01/01','01/02','02/16','02/17','02/18','02/19','02/20','02/23','04/06','05/01','05/04','05/05'].includes(date))dates.unshift(date);
}
function random(seed){
 return ()=>((seed=Math.imul(1664525,seed)+1013904223>>>0)/4294967296);
}
function sparkline(id,change) {
 const rng=random(id*301+32);
 const knots=[[18,20,13,17,9,12,9,6,7,3,8,5,7,5],[24,19,21,16,19,13,15,10,6,8,11,8,9,4],[6,10,7,12,15,13,16,20,17,20,21,17,22,22]][id];
 const data = Array.from({length:77},(_,i)=>{
  const j=i/76*(knots.length-1),a=Math.floor(j);
  return [1+98*i/76,knots[a]+((knots[a+1]??knots[a])-knots[a])*(j-a)+(rng()-.5)*5];
 });
 const path='M'+data.map(([x,y])=>x.toFixed(1)+' '+y.toFixed(1)).join('L');
 return '<svg aria-hidden="true" viewBox="0 0 100 30" preserveAspectRatio="none" class="'+cls(change)+'"><defs><linearGradient id="s'+id+'" x2="0%" y2="100%"><stop stop-color="currentColor" stop-opacity=".24"/><stop offset="1" stop-color="currentColor" stop-opacity="0"/></linearGradient></defs><path d="'+path+'V30H1Z" fill="url(#s'+id+')"/><path d="'+path+'" fill="none" stroke="currentColor" stroke-width="1.45" stroke-linejoin="round" vector-effect="non-scaling-stroke"/></svg>';
}
const normalize = (weights,total) => {
 const sum=weights.reduce((a,b)=>a+b);
 const counts=weights.map(v=>Math.round(v*total/sum));
 counts[weights.indexOf(Math.max(...weights))]+=total-counts.reduce((a,b)=>a+b);
 return counts;
};
const bins = [
 ...normalize([1.7,.5,.8,1,1.3,1.5,1.8,2.4,3.1,3.7,5.2,6.2,8.1,10.4,13.3,16.4,19,17.7,15.3,11.2],3190),
 160,...normalize([10.1,12.4,11.7,9.3,7.6,6.1,4.6,3.4,2.8,2.6,2,1.75,1.45,1.15,.9,.8,.65,.6,.4,2.3],1890)
];
const axis=["−10%","−5%","0","+5%","+10%"];
const binName=i=>{
 const v=(i-20)/2,sign=v>0?'+':'';
 if(!v)return '平盘';
 if(i===0||i===40)return (i?'涨幅':'跌幅')+'超过 9.5%';
 return v<0?'['+v+'%, '+(v+.5)+'%)':'('+(v-.5)+'%, '+sign+v+'%]';
};
function histogram(){
 const max=Math.max(...bins);
 return '<div class="bars">'+bins.map((n,i)=>{
 const rows=Math.max(1,Math.round(n/max*19));
 let marks='';
 for(let r=0;r<rows;r++)marks+='<span style="--a:'+(1-r/rows*.3).toFixed(2)+'"></span>';
 return '<button data-tip="'+binName(i)+' · '+n+' 家" aria-label="'+binName(i)+'，'+n+' 家" style="--color:var(--'+(i<20?'down':i===20?'zero':'up')+')">'+marks+(i%10===0?'<b>'+axis[i/10]+'</b>':'')+'</button>';
 }).join('')+'</div>';
}
function overview(){
 return '<div class="overview"><div class="statement"><h2>指数收红，<br><span class="ink">六成</span>个股下跌</h2><p>沪深 300 上涨 <b class="pos">0.56%</b>，两市成交 1.42 万亿</p>'+
 '<div class="detail"><span>上涨 <b class="pos">1,890</b></span><span>平盘 <b class="white">160</b></span><span>下跌 <b class="neg">3,190</b></span></div></div>'+
 '<div class="dist" role="group" aria-label="5,240 只股票的涨跌幅分布">'+histogram()+'</div>'+
 '<div class="indices">'+[['上证指数','3,286.77',.72],['沪深 300','3,892.16',.56],['创业板指','2,145.28',-.38]].map(([label,price,d],i)=>'<div class="idx"><span>'+label+'</span>'+sparkline(i,d)+'<b>'+price+'</b>'+rate(d)+'</div>').join('')+'</div></div>';
}
const tone = v=>Math.abs(v)<.15?'var(--lift)':'rgba(var(--'+(v>0?'positive':'negative')+'-rgb),'+(.105+.88*Math.pow(Math.min(Math.abs(v)/3,1),.77)).toFixed(2)+')';
function matrix(){
 const fields=[['today','今日'],['week','近 5 日']];
 const days=dates.slice(-state.period);
 const ticks=state.period===20?[0,5,10,15,19]:[0,3,6,9];
 return '<div class="panelhead"><h2>行业轮动</h2><span class="note">8 个关注行业</span>'+tabs('period',[[10,'10 日'],[20,'20 日']])+'</div>'+
 '<div class="matrix"><div class="sector labels"><span>行业</span><div class="dates">'+ticks.map(i=>'<span>'+days[i]+'</span>').join('')+'</div>'+
 fields.map(([key,value])=>'<button data-sort="'+key+'">'+value+(key===state.sort?icon(state.order<0?'down':'up'):'')+'</button>').join('')+'<i></i></div>'+
 sortRows().map(s=>'<button class="sector" data-sector="'+s.id+'" aria-pressed="'+(s.id===state.sector)+'" aria-label="'+s.name+' 今日 '+pct(s.today)+'，近 5 日 '+pct(s.week)+'"><span class="sname">'+medal(s)+s.name+'</span><span class="days">'+s.days.slice(-state.period).map((v,i)=>'<i style="--tone:'+tone(v)+'" data-tip="'+days[i]+'　'+s.name+'　'+pct(v)+'"></i>').join('')+'</span>'+rate(s.today)+rate(s.week)+'<i class="arrow">'+icon('right')+'</i></button>').join('')+'</div>'+
 '<div class="scale"><span>每格为一个交易日</span><span class="ramp"><span>−3%</span>'+[-3,-2.25,-1.5,-.75,0,.75,1.5,2.25,3].map(v=>'<i style="--c:'+tone(v)+'"></i>').join('')+'<span>+3%</span></span></div>';
}
function star(t){
 const marked=watched.has(t.code);
 return '<button class="star icon" data-star="'+t.code+'" aria-label="'+t.name+' 加入自选" aria-pressed="'+marked+'" title="'+(marked?'移出自选':'加入自选')+'">'+icon('star')+'</button>';
}
function ticker(t){
 const selected=state.view==='chart'&&state.code===t.code;
 return '<div class="ticker" aria-current="'+selected+'"><button class="main" data-stock="'+t.code+'" aria-label="查看 '+t.name+' '+t.code+' 的日线"><b>'+t.name+'</b><small>'+t.code+'</small></button><span>'+fmt(t.price)+'</span><span class="'+cls(t.rate)+'">'+pct(t.rate)+'</span>'+star(t)+'</div>';
}
const columns = label => '<div class="minilabel"><span>'+label+'</span><span>收盘价</span><span>涨跌幅</span><span></span></div>';
const list = (queue,label) => columns(label)+'<div class="stocks">'+queue.map(ticker).join('')+'</div>';
function focusPanel(){
 const s=current(),total=s.breadth.reduce((a,b)=>a+b);
 return '<div class="panelhead">'+medal(s)+'<h2>'+s.name+'</h2><span class="rate '+cls(s.today)+'">'+pct(s.today)+'</span><span class="push sm gray">'+total+' 只成份股</span></div>'+
 '<div class="barline"><div class="row wide">'+s.breadth.map((n,i)=>'<span class="gray">'+['上涨','平盘','下跌'][i]+' <b class="'+['pos','white','neg'][i]+'">'+n+'</b></span>').join('')+'</div><div class="proportion">'+s.breadth.map((n,i)=>'<i style="flex:'+n+';background:var(--'+['up','zero','down'][i]+')"></i>').join('')+'</div></div>'+
 list(s.stocks,'代表个股')+'<button class="go" data-stock="'+s.stocks[0].code+'">逐只看图 '+icon('next')+'</button>';
}
const footer = help => '<div class="footnote"><span>2026 年 6 月 5 日　·　盘后回放　·　模拟数据</span><span>'+help+'</span></div>';
function home(){
 return overview()+'<div class="board"><section class="panel" id="rotation">'+matrix()+'</section><section id="focus" class="panel focus" aria-live="polite">'+focusPanel()+'</section></div>'+
 footer('<kbd>↑ ↓</kbd> 切换行业　 <kbd>Enter</kbd> 看图　 <kbd>?</kbd> 快捷键');
}
function setSector(id,viaKeys=false){
 const update=id!==state.sector;
 state.sector=id;
 if(state.view!=='home')return render('home');
 if(state.mode==='panorama'){setRibbonSector(viaKeys);return}
 for(const el of $$('#rotation [data-sector]')){
  const on=+el.dataset.sector===id;
  el.setAttribute('aria-pressed',String(on));
  if(viaKeys&&on)el.focus({preventScroll:true});
 }
 if(update){
  $('#focus').innerHTML=focusPanel();
  animateContent($('#focus'));
 }
 if(!viaKeys&&innerWidth<=800)$('#focus').scrollIntoView({block:'nearest',behavior:motion()?'smooth':'instant'});
}
function motion(){return !matchMedia('(prefers-reduced-motion: reduce)').matches}
function animateContent(node){
 if(motion())node.animate([{transform:'translateY(3px)',opacity:.63},{transform:'none',opacity:1}],{duration:150,easing:'ease-out'});
}

$$('[data-icon]').forEach(el=>el.innerHTML=icon(el.dataset.icon));
function render(view=state.view){
 state.view=view;
 const wide=view==='home'&&state.mode==='panorama';
 document.body.classList.toggle('panoramic',wide);
 stopPlayer();
 tip.hidden=true;
 $('#title').textContent=wide?'市场全景':view==='home'?'行业轮动':'个股研究';
 for(const b of $$('.wideTabs button')){
  if((b.dataset.view||b.dataset.mode)===(view==='home'?state.mode:view))b.setAttribute('aria-current','page');
  else b.removeAttribute('aria-current');
 }
 surface.innerHTML=view==='home'?(wide?panorama():home()):details();
 if(wide)drawPanorama();
 if(view==='chart')paint();
}
// Each symbol has a single synthetic price history across all zoom levels.
const series = new Map();
function quotes(t){
 if(series.has(t.code))return series.get(t.code);
 const rng=random(+t.code+29);
 const trend=[-.07,-.15,-.19,-.14,-.16,-.23,-.18,-.25,-.29,-.21,-.26,-.25,-.33,-.31,-.36,-.35,-.29,-.33,-.25,-.22,-.17,-.23,-.205,-.2,-.25,-.29,-.23,-.2,-.16,-.19,-.11,-.09,-.115,-.045,-.08,-.015,.015,0,-.09,-.106,-.055,-.08,-.063,-.035,0];
 const offset = t.code==='688981'?0:rng()*18;
 const path = dates.map((d,i)=>{
  const u=i/(dates.length-1)*(trend.length-1),j=Math.floor(u);
  const drift=trend[j]+((trend[j+1]??0)-trend[j])*(u-j);
  const noise=offset ? .065*(Math.sin(i*.28+offset)-Math.sin(i*.28))+.04*Math.sin(i*.47+offset):0;
  const k=1+drift+(rng()-.5)*.042+noise*Math.min(1,(159-i)*.14);
  return i===159?t.price:i===158?t.previous:+(k*t.price).toFixed(2);
 });
 let prev=path[0];
 const rows=path.map((c,i)=>{
  const o=+(prev*(1+(rng()-.51)*.027)).toFixed(2);
  const h=+(Math.max(o,c)+rng()*.025*c).toFixed(2);
  const l=+(Math.min(o,c)-rng()*.022*c).toFixed(2);
  const avg=n=>i<n-1?null:path.slice(i-n+1,i+1).reduce((a,b)=>a+b)/n;
  const v=Math.round((30+rng()*66+Math.abs(c/prev-1)*1220)*(1+.39*Math.sin(i/4))*(.25+rng()*.68));
  const point={o,h,l,c,prev,date:dates[i],v,ma5:avg(5),ma20:avg(20)};
  prev=c;
  return point;
 });
 series.set(t.code,rows);
 return rows;
}
const queue = ()=>state.queue==='sector'?current().stocks:[...(state.queue==='plan'?plans:watched)].map(stock);
const queueLabel = ()=>state.queue==='sector'?current().name:state.queue==='plan'?'明日计划':'我的自选';
function planAction(t){
 const on=plans.has(t.code);
 return '<button class="save" aria-pressed="'+on+'" data-plan="'+t.code+'">'+icon(on?'check':'plus')+(on?'已加入明日计划':'加入明日计划')+'</button>';
}
function identity(t){
 return '<div class="security"><div class="row"><h2>'+t.name+'</h2><span class="code">'+(t.code[0]==='6'?'沪':'深')+' '+t.code+'</span>'+star(t)+'</div>'+
 '<div class="row baseline '+cls(t.rate)+'"><strong>'+fmt(t.price)+'</strong><b>'+signed(t.price-t.previous)+'</b><b>'+pct(t.rate)+'</b></div></div>';
}
function details(){
 const t=stock(state.code),q=queue(),i=q.indexOf(t);
 return '<div class="backbar"><button data-view="home" class="row">'+icon('left')+(state.mode==='panorama'?'市场全景':'收盘观察')+'</button><span class="gray">/</span><span>'+queueLabel()+'</span><span class="gray">'+(i+1)+' / '+q.length+'</span><div class="push row gray"><button class="icon" data-step="-1" aria-label="上一只">'+icon('left')+'</button><button class="icon" data-step="1" aria-label="下一只">'+icon('right')+'</button></div></div>'+
 '<div class="chartlayout"><section class="canvas"><div class="row identity">'+identity(t)+'<div class="push row controls">'+tabs('months',[[1,'1 个月'],[3,'3 个月'],[6,'6 个月']])+'<button class="avg" data-ma="toggle" aria-pressed="'+state.ma+'">'+icon('wave')+'均线</button></div></div>'+
 '<div class="ohlc" id="ohlc"></div><div class="graph" id="graph" aria-label="'+t.name+' 日线及成交量" role="img"></div></section>'+
 '<div class="column"><section class="panel focus"><div class="panelhead">'+(state.queue==='sector'?medal(current()):icon(state.queue==='plan'?'plan':'star'))+'<h2>'+queueLabel()+'</h2>'+(state.queue==='sector'?rate(current().today):'')+'<span class="push gray sm">'+(i+1)+' / '+q.length+'</span></div>'+list(q,state.queue==='sector'?'代表个股':'观察标的')+'</section>'+
 '<section class="panel evidence"><div class="panelhead"><h2>相对表现</h2><span class="gray sm push">当日涨跌幅</span></div><div id="comparison"></div>'+planAction(t)+'</section></div></div>'+
 footer('点击锁定十字线　 <kbd>Space</kbd> 下一只　 <kbd>Esc</kbd> 返回');
}
function comparison(t){
 const s=sectors[t.sector];
 const m=Math.max(Math.abs(t.rate),Math.abs(s.today),.56)*1.04;
 return [[t.name,t.rate],[s.name,s.today],['沪深 300',.56]].map(([label,d])=>'<div class="compare"><span>'+label+'</span><div><i class="'+cls(d)+'" style="width:'+Math.abs(d/m*50)+'%;'+(d>0?'left':'right')+':50%"></i></div>'+rate(d)+'</div>').join('');
}
function readCandle(o){
 const x=(label,v)=>'<span>'+label+' <b class="'+cls(v-o.prev)+'">'+fmt(v)+'</b></span>';
 $('#ohlc').innerHTML='<span>日线　'+o.date+'</span>'+x('开',o.o)+x('高',o.h)+x('低',o.l)+x('收',o.c)+(state.ma?'<span class="ma5">MA5　'+fmt(o.ma5)+'</span><span class="accent">MA20　'+fmt(o.ma20)+'</span>':'');
 $('#vol').textContent='成交量　'+fmt(o.v,0)+' 万手';
}
function paint(){
 const t=stock(state.code),target=$('#graph');
 if(!target)return;
 $('#comparison').innerHTML=comparison(t);
 const points=quotes(t).slice(-[0,21,0,63,0,0,120][state.months]);
 const w=Math.floor(target.clientWidth),h=Math.floor(target.clientHeight),px=w-66;
 const base=h-34,hp=(base-30)*.78,dx=px/(points.length+1.2),bw=dx*.63;
 const low=Math.min(...points.map(p=>Math.min(p.l,...(state.ma?[p.ma20,p.ma5]:[]))));
 const high=Math.max(...points.map(p=>Math.max(p.h,...(state.ma?[p.ma20,p.ma5]:[]))));
 const maxV=Math.max(...points.map(p=>p.v));
 const tick=(high-low)/5;
 const step=10**Math.floor(Math.log10(tick));
 const range=Math.ceil(tick/step*2)*step/2;
 const hi=Math.ceil((high+tick*.21)/range)*range,lo=Math.floor((low-tick*.21)/range)*range;
 const X=i=>(i+.68)*dx,Y=p=>13+(hi-p)/(hi-lo)*(hp-16);
 const text=(x,y,val,a='start',fill='var(--mute)')=>'<text x="'+x+'" y="'+y+'" fill="'+fill+'" text-anchor="'+a+'" dominant-baseline="central">'+val+'</text>';
 const line=(x1,y1,x2,y2,c='var(--grid)',attr='')=>'<line x1="'+x1+'" y1="'+y1+'" x2="'+x2+'" y2="'+y2+'" stroke="'+c+'" '+attr+'/>';
 const rect=(x,y,width,height,color,attr='')=>'<rect x="'+x+'" y="'+y+'" width="'+width+'" height="'+height+'" fill="'+color+'" rx=".8" '+attr+'/>';
 let svg='<svg viewBox="0 0 '+w+' '+h+'" width="100%" height="100%" fill="none" aria-hidden="true">';
 for(let v=lo;v<=hi+range*.1;v+=range){
  const y=Y(v);
  svg+=line(0,y,px,y);
  if(Math.abs(y-Y(t.price))>19)svg+=text(w-6,y,fmt(v),'end');
 }
 svg+=line(0,base,px,base)+line(0,hp+18,px,hp+18);
 const labels=Math.max(3,Math.floor(px/95));
 points.forEach((p,i)=>{
  const x=X(i),color=p.c>=p.o?'var(--up)':'var(--down)';
  const vh=p.v/maxV*(base-hp-37);
  if((points.length-1-i)%Math.ceil(points.length/labels)===0 && x>18){
   svg+=line(x,13,x,base,'var(--grid)','stroke-dasharray="3 4"')+text(x,base+21,p.date,'middle');
  }
  svg+=line(x,Y(p.h),x,Y(p.l),color,'stroke-width="1.1"')+rect(x-bw/2,Math.min(Y(p.c),Y(p.o)),bw,Math.max(1.3,Math.abs(Y(p.c)-Y(p.o))),color)+rect(x-bw/2,base-vh,bw,vh,color,'opacity=".57"');
 });
 if(state.ma)for(const [key,color] of [['ma5','warm'],['ma20','brand']]){
  svg+='<path d="M'+points.map((p,i)=>X(i)+' '+Y(p[key])).join('L')+'" stroke="var(--'+color+')" stroke-width="1.55" stroke-linecap="round" stroke-linejoin="round"/>';
 }
 const lastColor=t.rate>=0?'var(--up)':'var(--down)';
 svg+=line(0,Y(t.price),px,Y(t.price),lastColor,'stroke-dasharray="3 4" opacity=".6"')+rect(px,Y(t.price)-11,66,22,lastColor,'class="flag"')+text(px+33,Y(t.price),fmt(t.price),'middle','var(--floor)');
 svg+='<text x="2" y="'+(hp+39)+'" fill="var(--soft)" id="vol"></text>';
 svg+='<g id="cursor"></g></svg>';
 target.innerHTML=svg;
 function cross(i,y){
  const p=points[i],x=X(i);
  readCandle(p);
  const cx=Math.max(29,Math.min(x,px-15));
  const price=hi-(y-13)/(hp-16)*(hi-lo);
  const dashed='stroke-dasharray="4 4" opacity=".8"';
  $('#cursor').innerHTML=line(x,13,x,base,'var(--mute)',dashed)+rect(cx-29,base+9,58,24,'var(--soft)','class="flag"')+text(cx,base+21,p.date,'middle','var(--paper)')+
    (y>hp?'':line(0,y,px,y,'var(--mute)',dashed)+rect(px,y-11,66,22,'var(--soft)','class="flag"')+text(px+33,y,fmt(price),'middle','var(--paper)'));
 }
 const point=e=>{
  const box=target.getBoundingClientRect();
  return {index:Math.max(0,Math.min(points.length-1,Math.floor((e.clientX-box.left)/dx))),y:Math.max(13,Math.min(base,e.clientY-box.top))};
 };
 const reset=()=>{readCandle(points.at(-1));$('#cursor').innerHTML=''};
 target.onpointermove=e=>{if(state.pinned===null){const a=point(e);cross(a.index,a.y)}};
 target.onpointerleave=()=>{if(state.pinned===null)reset()};
 target.onclick=e=>{
  if(state.pinned!==null){state.pinned=null;reset()}
  else{const p=point(e);state.pinned=p.index;cross(p.index,p.y)}
 };
 if(state.pinned===null)reset();
 else cross(state.pinned,Y(points[state.pinned].c));
}

let timer=0, anchorY=0;
function notifyUser(message){
 const toast=$('#toast');
 toast.textContent=message;
 toast.classList.add('show');
 clearTimeout(timer);
 timer=setTimeout(()=>toast.classList.remove('show'),1500);
}
let popup='';
function openPopup(kind){
 stopPlayer();popup=kind;
 const title={search:'搜索',watch:'我的自选',plan:'明日计划',account:'主账户',keys:'键盘操作'}[kind];
 let html='<div class="row wide cap"><h2>'+title+'</h2><button class="icon" data-close="true" aria-label="关闭">'+icon('close')+'</button></div>';
 if(kind==='search'){
  html+='<input id="query" type="search" aria-label="行业、名称或证券代码" placeholder="行业、名称或证券代码" autocomplete="off"><div class="results"></div>';
 }else if(kind==='account'){
  html+='<div class="summary"><p class="gray">6 月 5 日损益 · 人民币</p><strong class="pos">+8,426.50</strong></div>'+
   [['电子',5010],['通信',3776.5],['其他持仓',-350],['交易费用',-10]].map(([n,v])=>'<div class="row fieldrow wide">'+n+'<b class="'+cls(v)+'">'+signed(v)+'</b></div>').join('')+
   '<p>仅展示模拟持仓的损益拆分。</p>';
 }else if(kind==='keys'){
  html+=[['搜索','⌘ K','Ctrl K'],['全景时间回放','←','→'],['切换行业或个股','↑','↓'],['进入该行业第一只个股','Enter'],['图表切换到下一只','Space'],['图表中加入或移出自选','S'],['回到上一级','Esc'],['查看快捷键','?']].map(([n,...keys])=>'<div class="row wide fieldrow">'+n+'<span>'+keys.map(k=>'<kbd>'+k+'</kbd>').join('')+'</span></div>').join('');
 }else{
  const q=[...(kind==='watch'?watched:plans)].map(stock);
  html+='<p>'+(kind==='plan'?'6 月 8 日 · 盘前复核':'点击一行开始逐只看图')+'　·　刷新后重置</p>';
  html+=q.length?'<div class="results">'+q.map(ticker).join('')+'</div>':'<div class="empty">暂无标的。'+(kind==='plan'?'从图表页加入明日计划。':'点击标的右侧的星标即可加入。')+'</div>';
 }
 dialog.setAttribute('aria-label',title);
 modal.innerHTML=html;
 if(!dialog.open)dialog.showModal();
 if(kind==='search'){
  const input=$('#query');
  const filter=()=>{
   const v=input.value.trim().toLowerCase();
   const result=sectors.filter(s=>s.name.includes(v)).map(s=>'<button class="row" data-sector="'+s.id+'">'+medal(s)+s.name+'<span>行业</span><b class="push '+cls(s.today)+'">'+pct(s.today)+'</b></button>').join('')+all.filter(t=>t.name.includes(v)||t.code.includes(v)).map(ticker).join('');
   $('.results',modal).innerHTML=result||'<p class="empty">当前样本没有找到匹配项</p>';
  };
  filter();
  input.focus();input.oninput=filter;
  input.onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing){e.preventDefault();$('.results button',modal)?.click()}};
 }
}
function openStock(code,source='sector',keepCursor=false){
 if(state.view==='home')anchorY=window.scrollY;
 state.queue=source;
 state.code=code;
 state.sector=stock(code).sector;
 if(!keepCursor)state.pinned=null;
 render('chart');
 window.scrollTo(0,0);
 if(innerWidth>970)$('.ticker[aria-current=true]')?.scrollIntoView({block:'nearest'});
 animateContent($('.identity'));
}
function advance(dir){
 if(state.view==='chart'){
  const q=queue(),index=q.indexOf(stock(state.code));
  openStock(q[(index+dir+q.length)%q.length].code,state.queue,true);
 }else{
  const q=state.mode==='panorama'?sectors:sortRows(),index=q.indexOf(current());
  setSector(q[(index+dir+q.length)%q.length].id,true);
 }
}
function mark(code,type){
 const collection=type==='watch'?watched:plans,on=collection.has(code);
 if(on)collection.delete(code);else collection.add(code);
 if(type==='watch')for(const el of $$('[data-star="'+code+'"]')){
  el.setAttribute('aria-pressed',!on);
  el.title=on?'加入自选':'移出自选';
 }
 if(dialog.open){
  if(popup==='watch')openPopup(popup);
 }else notifyUser(stock(code).name+(on?' 已移出':' 已加入')+(type==='watch'?'自选':'明日计划'));
 if($('.panorama')&&type==='watch'&&state.layer==='watch'){drawPaths();updateFrame(state.frame)}
 if(state.view==='chart'&&state.queue===type){
  if(!collection.has(state.code))state.queue='sector';
  render();
 }else if(type==='plan')$('.save').outerHTML=planAction(stock(code));
}
function showTip(el,e){
 tip.textContent=el.dataset.tip;tip.hidden=false;
 const box=el.getBoundingClientRect();
 const x=e?.clientX??(box.left+box.width/2), y=e?.clientY??box.top;
 tip.style.left=Math.min(innerWidth-tip.offsetWidth-8,Math.max(8,x-tip.offsetWidth/2))+'px';
 tip.style.top=Math.max(3,y-46)+'px';
}
document.addEventListener('pointermove',e=>{
 const el=e.target.closest('[data-tip]');
 if(el&&!dialog.open)showTip(el,e);else tip.hidden=true;
});
document.addEventListener('focusin',e=>{
 if(e.target.matches('button[data-tip]:focus-visible'))showTip(e.target);else tip.hidden=true;
});
document.addEventListener('click',e=>{
 if(e.target===dialog){dialog.close();return}
 const b=e.target.closest('button')||e.target.closest('.ticker,.entry')?.querySelector('button.main,.entryName');
 if(!b)return;
 const d=b.dataset;
 if(d.tip){showTip(b,e);return}
 tip.hidden=true;
 if(d.close){dialog.close();return}
 if(d.star){mark(d.star,'watch');return}
 if(d.plan){mark(d.plan,'plan');return}
 if(d.stock){
  const queueName=dialog.open?(['watch','plan'].includes(popup)?popup:'sector'):state.view==='chart'?state.queue:'sector';
  dialog.close();openStock(d.stock,queueName,state.view==='chart'&&b.closest('.column')!==null);return;
 }
 if(d.sector!=null){
  dialog.close();setSector(+d.sector);return;
 }
 if(d.view==='home'||d.view==='panorama'){
   if(d.view==='panorama')state.mode='panorama';
   render('home');window.scrollTo(0,d.view==='home'?anchorY:0)
 }
 else if(d.mode){state.mode=d.mode;render('home');window.scrollTo(0,0)}
 else if(d.player){togglePlay()}
 else if(d.layer){
  state.layer=d.layer;
  $$('.layers button').forEach(el=>el.setAttribute('aria-pressed',el.dataset.layer===state.layer));
  drawPaths();updateFrame(state.frame)
 }
 else if(d.view==='chart'){openStock(stock(state.code).sector===state.sector?state.code:current().stocks[0].code)}
 else if(d.view){openPopup(d.view)}
 else if(b.id==='search'||b.id==='keys')openPopup(b.id);
 else if(b.id==='theme'){
  const light=document.documentElement.classList.toggle('light');
  b.innerHTML=icon(light?'moon':'sun');if($('.panorama'))drawPanorama();
 }else if(d.sort||d.period){
  if(d.sort){
   state.order=d.sort===state.sort?-state.order:-1;
   state.sort=d.sort;
  }else state.period=+d.period;
  $('#rotation').innerHTML=matrix();
  animateContent($('.matrix'));
 }else if(d.step)advance(+d.step);
 else if(d.months||d.ma){
  if(d.months){state.months=+d.months;state.pinned=null}
  else state.ma=!state.ma;
  render();
 }
});
document.addEventListener('keydown',e=>{
 if(e.isComposing||dialog.open)return;
 if((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==='k'){e.preventDefault();openPopup('search');return}
 if(e.ctrlKey||e.metaKey||e.altKey)return;
 const active=e.target.matches('button:focus-visible');
 if($('.panorama')&&['ArrowLeft','ArrowRight'].includes(e.key)){
   e.preventDefault();stopPlayer();updateFrame(state.frame+(e.key==='ArrowLeft'?-1:1));return
 }
 if(e.key==='?')openPopup('keys');
 else if(e.key==='Escape'){
  tip.hidden=true;
  if($('.panorama')){stopPlayer();updateFrame(120)}
  if(state.view==='chart'){
   if(state.pinned!==null){state.pinned=null;paint()}
   else{render('home');window.scrollTo(0,anchorY)}
  }
 }else if(e.key==='ArrowDown'||e.key==='ArrowUp'||(state.view==='chart'&&e.code==='Space'&&!active)){
  e.preventDefault();advance(e.key==='ArrowUp'?-1:1);
 }else if(state.view==='home'&&e.key==='Enter'&&(!active||e.target.hasAttribute('data-sector'))){
  e.preventDefault();openStock(current().stocks[0].code);
 }else if(state.view==='chart'&&e.key.toLowerCase()==='s')mark(state.code,'watch');
});
let resizeFrame;
window.addEventListener('resize',()=>{
 cancelAnimationFrame(resizeFrame);
 resizeFrame=requestAnimationFrame(()=>{tip.hidden=true;if(state.view==='chart')paint();else if($('.panorama'))drawPanorama()});
});

// The open-to-close ensemble uses the exact same closing bins as the matrix.
// Only the 48 named securities are individually inspectable.
const frameClock=i=>{
 const n=(i<=60?570:660)+i*2;
 return [Math.floor(n/60),n%60].map(v=>String(v).padStart(2,'0')).join(':');
};
const interpolate=(knots,t)=>{
 const u=t*(knots.length-1),i=Math.floor(u),k=u-i;
 const a=knots[Math.max(i-1,0)],b=knots[i],c=knots[Math.min(i+1,knots.length-1)],d=knots[Math.min(i+2,knots.length-1)];
 return b+.5*k*((c-a)+k*((2*a-5*b+4*c-d)+k*(3*(b-c)+d-a)));
};
let fleet,profile,history,benchmark,crossFrame,playFrame=0;
const wiggle=(x,p)=>Math.sin(p+Math.PI*2*x);
const eased=x=>x*x*(3-2*x);
const pxPrice=(t,i)=>i===120?t.price:+(t.previous*(1+t.track[i]/100)).toFixed(2);
function makeIntraday(){
 if(fleet)return;
 const rng=random(6319),base=bins.slice();
 const index=[-.07,.14,.48,.52,.32,.35,.25,.17,.22,.4,.69,.55,.43,.62,.68,.52,.56];
 benchmark=Array.from({length:121},(_,i)=>i===120?.56:interpolate(index,i/120)+(rng()-.5)*.083);
 fleet=[];
 const path=(target,open)=>{
  const a=rng()*6.28,b=rng()*6.28,nu=rng(),tilt=rng()-.5;
  const center = target > 3.5 ? 5.8 : target>1.5 ? 2.25 : target>.05 ? .78 : target< -4 ? -5.8 : target< -2 ? -2.95 : target<0 ? -1.17:0;
  const models={
   '5.8':[0,.83,2.05,4.23,5.32,5.4,4.12,3.55,4.1,6.28,7.1,6.63,5.85,5.57,6.7,6.5,5.8],
   '2.25':[0,-.26,1.05,3.52,4.55,4.2,3.2,2.72,2.81,3.95,4.87,4.58,3.17,2.01,1.72,2,2.25],
   '0.78':[0,.55,2.07,2.91,2.62,1.41,.74,.5,1.3,2.82,3.44,2.4,.85,.37,.66,.97,.78],
   '0':[0,-1,-.73,1.77,3.19,2.11,.6,-1.4,-1.11,.77,2,1.24,-.36,-.4,.16,.3,0],
   '-1.17':[0,1.14,2.27,1.5,.46,-.67,-1.64,-2.96,-3.4,-2.35,-.65,-.77,-1.64,-2.67,-2.6,-1.55,-1.17],
   '-2.95':[0,-.57,-1.45,-1.13,.15,1.39,.34,-1.6,-4.42,-5.98,-5.28,-3.23,-1.47,-1.62,-2.72,-3.24,-2.95],
   '-5.8':[0,-1.23,-2.26,-2.08,-.89,-.7,-2.36,-5.05,-6.67,-7.4,-7.15,-6,-5,-4.52,-5.02,-5.8,-5.8]
  };
  const form=models[String(center)],arr=new Float64Array(121);
  for(let i=0;i<=120;i++){
   const x=i/120,sh=Math.sin(Math.PI*x),flow=Math.pow(sh,.72);
   const k=x+flow*(.087*tilt+.018*wiggle(x*1.3,a));
   const drift=interpolate(form,k)*(1+(.25*tilt+.14*wiggle(x*1.7,b))*flow);
   const spread=(target-center)*(.23*Math.sin(Math.PI*x)+.37*eased(x)+.63*x);
   const noise=(.21*wiggle(x*3.1,b)+.14*wiggle(x*6.6,a)+.06*wiggle(x*12,b)+.037*(rng()-.5))*flow;
   const detail=(.44*wiggle(x*1.15,b)+tilt*.41)*flow;
   const trace=drift+spread+noise+detail+open*(1-x)**2;
   arr[i]=i===120?target:Math.min(10,Math.max(-10,trace));
  }
  return arr;
 };
 all.forEach((t,i)=>{
  const bin=t.rate===0?20:t.rate>0?20+Math.ceil(t.rate*2):20+Math.floor(t.rate*2);
  base[bin]--;
  const daily=quotes(t).at(-1);
  t.track=path(t.rate,(daily.o/t.previous-1)*100);
  const noise=random(+t.code);
  for(let k=1;k<120;k++)t.track[k]+=(noise()-.5)*.4+Math.sin(k*.54+i)*.11;
  daily.h=+(t.previous*(1+Math.max(...t.track)/100)).toFixed(2);
  daily.l=+(t.previous*(1+Math.min(...t.track)/100)).toFixed(2);
  fleet.push(t.track);
 });
 base.forEach((count,j)=>{
  for(let n=0;n<count;n++){
   const total=(Math.abs(j-20)-rng())*.5*Math.sign(j-20);
   const simulatedOpen=(rng()+rng()-1)*1.05;
   rng(); // Keep the fixture's random sequence stable across rendering changes.
   fleet.push(path(total,simulatedOpen));
  }
 });
 profile=Array.from({length:121},(_,i)=>{
  let up=0,down=0;
  for(const line of fleet){
   const v=i===120?line[i]:Math.round(line[i]*100);
   if(v>0)up++;else if(v<0)down++;
  }
  return {up,down,flat:fleet.length-up-down,change:benchmark[i]};
 });
 crossFrame=profile.findIndex((p,i)=>p.down>fleet.length/2&&profile.slice(i).every(s=>s.down>fleet.length/2));
 history=sectors.map(s=>Array.from({length:121},(_,i)=>{
  const k=i/120;
  const avg=s.stocks.reduce((v,t)=>v+t.track[i],0)/s.stocks.length;
  const end=s.stocks.reduce((v,t)=>v+t.rate,0)/s.stocks.length;
  return i===120?s.today:avg+(s.today-end)*eased(k);
 }));
}
function panorama(){
 makeIntraday();
 return '<div class="panorama"><div class="ribbon"><div class="legend"><div class="row date"><span>2026 年 6 月 5 日</span><i></i>周五<span class="demo">演示</span></div>'+
 '<div class="ratio"><span id="percentage"></span><em>%</em></div><h2 id="pulseText"></h2>'+
 '<div class="pair"><span class="mark"></span>沪深 300 <b id="benchRate"></b><span class="gray" id="direction"></span></div>'+
 '<div class="countrow">'+['上涨','平盘','下跌'].map((word,i)=>'<div><span>'+word+'</span><b id="count'+i+'" class="'+['pos','white','neg'][i]+'"></b></div>').join('')+'</div></div>'+
 '<div class="landscape"><div class="row plotTitle"><div class="row"><span>个股涨跌幅</span><i>5,240 只</i></div><div class="layers row"><button data-layer="market" aria-pressed="'+(state.layer==='market')+'">全市场</button><button data-layer="watch" aria-pressed="'+(state.layer==='watch')+'">突出自选</button></div></div>'+
 '<div class="waveArea" id="waveArea"><div class="paths"><canvas id="water" aria-label="每条线是一只模拟股票相对昨收的涨跌幅，竖线所在时间与下方个股联动"></canvas><svg class="trace" viewBox="0 0 840 210" preserveAspectRatio="none"><path/><path/></svg></div><div class="plotTicks"><span>+8%</span><span>0</span><span>−8%</span></div><div id="veil"></div><div id="timeLine"><i></i><b></b></div>'+
 '<input type="range" min="0" max="120" value="'+state.frame+'" step="1" id="playhead" aria-label="回放日内行情"><button class="threshold" data-jump="'+crossFrame+'" style="left:'+(crossFrame/1.2)+'%"><span>'+frameClock(crossFrame)+'　下跌过半</span><i></i></button><div id="traceTag"></div></div>'+
 '<div class="timeControls"><button data-player="toggle" id="play" aria-label="播放全天走势"></button><div class="ticks">'+[0,15,30,45,60,75,90,105,120].map(i=>'<button data-jump="'+i+'">'+(i===60?'11:30 / 13:00':frameClock(i))+'</button>').join('')+'</div></div></div></div>'+
 '<div class="sectorDock" aria-label="行业分时">'+sectors.map(s=>'<button class="dockItem" data-sector="'+s.id+'" aria-pressed="'+(s===current())+'"><span>'+s.name+'</span><b></b></button>').join('')+
 '<button class="toMap" data-mode="matrix">'+icon('home')+'轮动矩阵</button></div>'+
 '<section id="ledger">'+ledger()+'</section></div>'+footer('拖动分时图回放　<kbd>↑ ↓</kbd> 切换行业　<kbd>Enter</kbd> 看图');
}
function ledger(){
 return '<div class="rubric strip"><span>代表个股</span><span>分时走势</span><span class="atPrice">收盘价</span><span>涨跌幅</span><span>相对行业（百分点）</span><span>自选</span></div>'+
 current().stocks.map(t=>'<div class="strip entry" data-entry="'+t.code+'"><button class="entryName" data-stock="'+t.code+'"><b>'+t.name+'</b><span>'+t.code+'</span></button><div class="tiny"><svg viewBox="0 0 240 32" preserveAspectRatio="none"><path class="dimTrack" d="'+smallPath(t.track)+'"/><path class="knownTrack"/><circle r="2.7"/></svg></div><b class="tprice"></b><b class="trate"></b><b class="edgeRate"></b>'+star(t)+'</div>').join('');
}
const miniY=v=>16-v*2.05;
function smallPath(arr,i=120){
 return 'M'+Array.from(arr.slice(0,i+1),(v,j)=>(j*2)+' '+miniY(v).toFixed(1)).join('L');
}
function setRibbonSector(keys){
 for(const b of $$('.dockItem')){
  const on=+b.dataset.sector===state.sector;
  b.setAttribute('aria-pressed',on);
  if(on&&keys)b.focus({preventScroll:true});
 }
 highlight();$('#ledger').innerHTML=ledger();updateFrame(state.frame);
 animateContent($('#ledger'));
}
function updateFrame(frame){
 if(!$('.panorama'))return;
 const i=state.frame=Math.min(120,Math.max(0,frame)),p=profile[i],down=p.down>p.up;
 $('#percentage').textContent=fmt(100*(down?p.down:p.up)/fleet.length,1);
 $('#pulseText').textContent=down?'个股下跌':'个股上涨';
 setValue($('#benchRate'),p.change);
 $('#direction').textContent=(p.change>0&&p.down>p.up)||(p.change<0&&p.up>p.down)?'指数与个股背离':'指数与个股同向';
 [p.up,p.flat,p.down].forEach((n,j)=>$('#count'+j).textContent=fmt(n,0));
 const head=$('#playhead');head.value=i;head.setAttribute('aria-valuetext',frameClock(i));
 $('#timeLine').style.left=(i/1.2)+'%';$('#timeLine i').style.top=(50-p.change*100/21)+'%';
 $('#timeLine b').textContent=frameClock(i);
 $('#timeLine').classList.toggle('present',i===120);
 $('.threshold').hidden=Math.abs(i-crossFrame)<16;
 $('#veil').style.left=i/1.2+'%';
 $$('.dockItem b').forEach((el,j)=>setValue(el,history[j][i]));
 $('.atPrice').textContent=i===120?'收盘价':frameClock(i)+' 价格';
 for(const row of $$('.entry')){
  const t=stock(row.dataset.entry),v=pxPrice(t,i),d=(v/t.previous-1)*100;
  $('.tprice',row).textContent=fmt(v);
  setValue($('.trate',row),d);
  setValue($('.edgeRate',row),d-history[t.sector][i],'');
  const piece=$('.tiny',row);
  piece.className='tiny '+cls(d);
  $('.knownTrack',piece).setAttribute('d',smallPath(t.track,i));
  $('circle',piece).setAttribute('cx',i*2);$('circle',piece).setAttribute('cy',miniY(t.track[i]));
 }
}
function setValue(el,value,unit='%'){
 const v=Math.round(value*100)/100;
 el.className=el.className.replace(/\b(pos|neg|gray)\b/g,'').trim()+' '+cls(v);
 el.textContent=signed(v)+unit;
}

const painted = new Map();
function drawPaths(){
 const canvas=$('#water'),box=canvas.getBoundingClientRect();
 const light=document.documentElement.classList.contains('light');
 const w=box.width,h=box.height,ratio=Math.max(1.5,Math.min(2,devicePixelRatio));
 const muted=state.layer==='watch';
 const key=[light,w,h,ratio,muted?Array.from(watched).join('/')+'watch':'market'].join(':');
 if(painted.has(key)){
  if(canvas!==painted.get(key))canvas.replaceWith(painted.get(key));
  return;
 }
 const fresh=document.createElement('canvas');
 fresh.id='water';
 fresh.setAttribute('aria-label',canvas.getAttribute('aria-label'));
 canvas.replaceWith(fresh);
 if(painted.size>=3)painted.delete(painted.keys().next().value);
 painted.set(key,fresh);
 fresh.width=w*ratio;fresh.height=h*ratio;
 const pen=fresh.getContext('2d');
 pen.scale(ratio,ratio);pen.lineJoin='round';
 const x=i=>i*w/120,y=v=>h*(.5-v/21);
 const line=(arr,c,width,alpha)=>{
  pen.lineWidth=width;pen.strokeStyle=c;pen.globalAlpha=alpha;
  pen.beginPath();
  for(let i=0;i<=120;i++)pen.lineTo(x(i),y(arr[i]));
  pen.stroke();
 };
 for(const v of [-8,0,8]){
  pen.setLineDash(v===0?[5,4]:[2,5]);pen.lineWidth=.7;
  pen.strokeStyle=light?'#343044':'#d0cfee';pen.globalAlpha=v===0?.34:.16;
  pen.beginPath();pen.moveTo(0,y(v));pen.lineTo(w,y(v));pen.stroke();
 }
 pen.setLineDash([]);
 const rng=random(7);
 const gradient=pen.createLinearGradient(0,0,0,h);
 const spectrum=light?['#9338a6','#d33884','#e74048','#fb7542','#ef9259','#d9cfd1','#299693','#027baa','#2251b3','#6042d0','#7147bf']:
 ['#8f51ed','#e14baa','#ff6570','#ff8654','#ffb27b','#948aac','#40dbc4','#27b8c9','#437cfc','#8056fa','#6446d7'];
 spectrum.forEach((c,i)=>gradient.addColorStop(i/10,c));
 for(let i=0;i<fleet.length;i++){
  const arr=fleet[i];
  const a=(light?.024:.024)*(muted?.22:1)*(.76+Math.pow(Math.min(2,Math.abs(arr[120])/2.3),1.3));
  line(arr,gradient,.64,a);
 }
 for(let i=0;i<fleet.length;i+=7){
  const arr=fleet[i],p=rng();
  line(arr,gradient,.95,(muted?.04:.27)*p);
  if(i%42===0)line(arr,light?'#110629':'#e2f4ff',.6,muted?.05:.28*p);
  const j=1+Math.floor(rng()*119);
  pen.fillStyle=i%3===0?'#fef6ff':gradient;
  pen.globalAlpha=(muted?.18:.93)*rng();
  pen.beginPath();pen.arc(x(j),y(arr[j]),rng()*.93+.38,0,Math.PI*2);pen.fill();
 }
 if(muted){
  for(const code of watched){
   const t=stock(code);
   line(t.track,light?'#faf9f4':'#0a0c13',3,.72);
   line(t.track,light?'#5f36ce':'#f8ce89',1.6,1);
  }
 }
 const white=light?'#14141d':'#f6f5ff';
 line(benchmark,light?'#fff':'#0e0b1b',3.7,.43);
 line(benchmark,white,1.45,.95);
}
function playIcon(){
 const b=$('#play');if(!b)return;
 b.setAttribute('aria-label',playFrame?'暂停回放':'播放全天走势');
 b.innerHTML='<svg viewBox="0 0 20 20" width="14" height="14" fill="currentColor"><path d="'+(playFrame?'M5 3h3v14H5zM12 3h3v14h-3z':'M5 3Q5 1 7 2.3L17 9Q18.5 10 17 11L7 17.7Q5 19 5 17Z')+'"/></svg>';
}
function stopPlayer(){cancelAnimationFrame(playFrame);playFrame=0;playIcon()}
function togglePlay(){
 if(playFrame){stopPlayer();return}
 if(state.frame===120)updateFrame(0);
 const start=performance.now(),origin=state.frame;
 const tick=now=>{
  const i=origin+Math.floor((now-start)/82);
  if(i!==state.frame)updateFrame(i);
  if(i>=120)stopPlayer();else playFrame=requestAnimationFrame(tick);
 };
 playFrame=requestAnimationFrame(tick);playIcon();
}
function drawPanorama(){
 drawPaths();playIcon();updateFrame(state.frame);
 const box=$('#ledger');
 box.onpointerover=e=>{const entry=e.target.closest('[data-entry]');highlight(entry?.dataset.entry)};
 box.onpointerleave=()=>highlight();
 box.onfocusin=e=>highlight(e.target.closest('[data-entry]')?.dataset.entry);
 box.onfocusout=()=>highlight();
 const slider=$('#playhead');
 slider.oninput=()=>{stopPlayer();updateFrame(+slider.value)};
 slider.onpointerdown=()=>stopPlayer();
 for(const el of $$('[data-jump]'))el.onclick=()=>{stopPlayer();updateFrame(+el.dataset.jump)};
}
function highlight(code){
 const area=$('#waveArea');
 if(!area||area.dataset.code===(code||''))return;
 area.dataset.code=code||'';
 area.classList.toggle('solo',!!code);
 if(!code)return;
 const t=stock(code);
 const path='M'+Array.from(t.track,(v,j)=>7*j+' '+(105-v*10).toFixed(2)).join('L');
 $$('.trace path').forEach(el=>el.setAttribute('d',path));
 $('#traceTag').textContent=t.name;
}
makeIntraday();
render();

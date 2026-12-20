/* Shared data feed for dashboard options: live from the bot (/show/api) or demo sample data. */
var LH=(function(){
  var COL={solana:"#ffd23f",bsc:"#ff9f1c",base:"#3ee07a",polygon:"#a06bff",ton:"#ff6fb5",surv_a:"#5bd0ff",surv_b:"#ffb547",surv_r:"#c08cff"};
  var NAME={solana:"Solana",bsc:"BNB",base:"Base",polygon:"Polygon",ton:"TON",surv_a:"Solana A",surv_b:"Solana B",surv_r:"Solana Random"};
  var IDS=["solana","bsc","base","polygon","ton"];
  var DEMO=location.protocol==="file:"||new URLSearchParams(location.search).has("demo");
  var demo=null,SY=["MOCHI","ZAPP","LUMI","YETI","NOVA","PIXL","FROGY","GIGA","KITE","BLOB","SNEK","HAMI","TURBO","PUFF","ZEST","ROCKO"],
      WHY=["pool","pool","pool","fresh","sell","sell","whale","mint","tax","contract"];
  function pick(a){return a[Math.floor(Math.random()*a.length)]}
  function scan(t){var ok=Math.random()<.1;return{chain:pick(["solana","solana","solana","bsc","bsc","base","polygon","ton"]),symbol:pick(SY)+Math.floor(Math.random()*90),name:pick(["Moon Cat","Doge Rocket","Pepe King","Turbo Frog","Space Shiba","Lucky Panda","Golden Ape","Pixel Pug"]),ok:ok,why:ok?"passed":pick(WHY),t:t}}
  function init(){var now=Date.now()/1000;demo={t0:now-30*3600,pos:[],scans:[],agents:{pool:1840,fresh:420,sell:390,mint:150,whale:210,tax:60,contract:95,passed:0},checked:{solana:2400,bsc:900,base:560,polygon:150,ton:210}};
    var t=demo.t0;for(var i=0;i<52;i++){t+=Math.random()*3600+500;var c=["solana","solana","solana","bsc","bsc","base","base","polygon","ton"][i%9],r=Math.random(),
      st=r<.55?"rugged":r<.74?"sold":"open",x=st==="sold"?3+Math.random()*2:.3+Math.random()*2;
      if(t<now)demo.pos.push({chain:c,symbol:SY[i%SY.length]+(i>15?i:""),t:t,status:st,x:x,peak:Math.max(1,x),closed:st==="open"?null:Math.min(now-30,t+Math.random()*9000+400)})}
    for(i=0;i<20;i++)demo.scans.push(scan(now-i*30))}
  function build(){var now=Date.now()/1000,ws=[],hist={},ev=[];
    IDS.forEach(function(c){var mine=demo.pos.filter(function(p){return p.chain===c}),fl=[],spent=0,back=0,hold=0,s=0,r=0,o=0;
      mine.forEach(function(p){spent+=5;fl.push([p.t,-5]);if(p.status==="sold"){var v=5*p.x*.96-.05;back+=v;s++;fl.push([p.closed,v])}else if(p.status==="rugged")r++;else{o++;hold+=5*p.x*.96}});
      fl.sort(function(a,b){return a[0]-b[0]});var cash=500,h=[[demo.t0,500,500]];fl.forEach(function(f){cash+=f[1];h.push([f[0],cash,cash])});h.push([now,cash,cash+hold]);hist[c]=h;
      ws.push({id:c,name:NAME[c],start:500,cash:500-spent+back,holding:hold,worth:500-spent+back+hold,bought:mine.length,sold:s,rugged:r,open:o,checked:demo.checked[c],rejected:0})});
    demo.pos.forEach(function(p){ev.push({t:p.t,chain:p.chain,type:"buy",symbol:p.symbol,usd:5,note:""});
      if(p.closed)ev.push({t:p.closed,chain:p.chain,type:p.status,symbol:p.symbol,usd:p.status==="sold"?5*p.x*.96-.05:0,note:p.status==="sold"?p.x.toFixed(1)+"x":"pool emptied"})});
    ev.sort(function(a,b){return b.t-a.t});demo.agents.passed=demo.pos.length;
    var tw=ws.reduce(function(a,w){return a+w.worth},0),tc=ws.reduce(function(a,w){return a+w.cash},0);
    return{now:now,started:demo.t0,chains:ws,total:{start:2500,cash:tc,worth:tw},events:ev.slice(0,120),history:hist,take_profit_x:3,
      holding:demo.pos.filter(function(p){return p.status==="open"}).map(function(p){return{chain:p.chain,symbol:p.symbol,x:p.x,peak:p.peak,since:p.t}}),
      scans:demo.scans.slice(0,40),agents:demo.agents,simulated:true}}
  function tick(){if(!demo)init();else{var now=Date.now()/1000;
      for(var i=0;i<3;i++){var s=scan(now-i);demo.scans.unshift(s);demo.checked[s.chain]++;if(!s.ok)demo.agents[s.why]++;
        if(s.ok)demo.pos.push({chain:s.chain,symbol:s.symbol,t:now,status:"open",x:1,peak:1,closed:null})}
      demo.pos.forEach(function(p){if(p.status==="open"){p.x=Math.max(.05,p.x*(.86+Math.random()*.36));p.peak=Math.max(p.peak,p.x)}});
      var open=demo.pos.filter(function(p){return p.status==="open"&&now-p.t>6});
      if(open.length&&Math.random()<.6){var p=pick(open);if(Math.random()<.5){p.status="sold";p.x=3+Math.random()*1.8}else p.status="rugged";p.closed=now}}
    return build()}
  function start(cb,status){
    function poll(){if(DEMO){cb(tick());status&&status(true,"DEMO · sample data");return}
      fetch("/show/api",{cache:"no-store"}).then(function(r){if(!r.ok)throw 0;return r.json()}).then(function(d){if(d&&d.chains&&d.chains.length){var ids=d.chains.map(function(c){return c.id});
        if(ids.join()!==IDS.join())IDS.splice.apply(IDS,[0,IDS.length].concat(ids))}cb(d);status&&status(true,"LIVE")})
        .catch(function(){status&&status(false,"reconnecting…")})}
    poll();setInterval(poll,DEMO?4500:8000)}
  function money(v){var s=Math.abs(v).toFixed(2).replace(/\B(?=(\d{3})+(?!\d))/g,",");return (v<0?"-$":"$")+s}
  return{COL:COL,NAME:NAME,IDS:IDS,start:start,money:money,DEMO:DEMO};
})();

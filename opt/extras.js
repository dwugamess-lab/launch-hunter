/* Shared extras for D2 options: brand, sound effects, today's best coin. */
var BRAND={
  name:"StarRadar",
  tagline:"spotting the next star, live",
  logo:'<svg viewBox="0 0 120 120" width="100%" height="100%"><defs><radialGradient id="srg"><stop offset="0" stop-color="#ffd23f"/><stop offset="1" stop-color="#ff6fb5"/></radialGradient></defs><circle cx="60" cy="60" r="50" fill="none" stroke="#a06bff" stroke-width="5" opacity=".55"/><circle cx="60" cy="60" r="34" fill="none" stroke="#a06bff" stroke-width="5" opacity=".75"/><circle cx="60" cy="60" r="18" fill="none" stroke="#a06bff" stroke-width="5"/><path d="M60 60 L60 10 A50 50 0 0 1 103 35 Z" fill="#a06bff" opacity=".35"/><path d="M88 18 l4 9 10 1-7.5 6.5 2.5 10-9-5.5-9 5.5 2.5-10L74 28l10-1z" fill="url(#srg)"/><circle cx="60" cy="60" r="6" fill="#fff"/></svg>'
};
var SFX=(function(){
  var ctx=null,on=false;
  function ensure(){if(!ctx){try{ctx=new (window.AudioContext||window.webkitAudioContext)()}catch(e){ctx=null}}return ctx}
  function tone(f,t0,d,type,vol){var c=ensure();if(!c)return;var o=c.createOscillator(),g=c.createGain();o.type=type||"sine";o.frequency.setValueAtTime(f,c.currentTime+t0);
    g.gain.setValueAtTime(0,c.currentTime+t0);g.gain.linearRampToValueAtTime(vol||.18,c.currentTime+t0+.01);g.gain.exponentialRampToValueAtTime(.0001,c.currentTime+t0+d);
    o.connect(g);g.connect(c.destination);o.start(c.currentTime+t0);o.stop(c.currentTime+t0+d+.05)}
  function noise(t0,d,vol){var c=ensure();if(!c)return;var n=c.sampleRate*d,b=c.createBuffer(1,n,c.sampleRate),a=b.getChannelData(0);
    for(var i=0;i<n;i++)a[i]=(Math.random()*2-1)*Math.pow(1-i/n,2);var s=c.createBufferSource(),f=c.createBiquadFilter(),g=c.createGain();
    f.type="lowpass";f.frequency.value=900;g.gain.value=vol||.35;s.buffer=b;s.connect(f);f.connect(g);g.connect(c.destination);s.start(c.currentTime+t0)}
  return{
    toggle:function(){on=!on;if(on){ensure();ctx&&ctx.resume&&ctx.resume();tone(880,0,.12,"triangle",.12)}return on},
    on:function(){return on},
    win:function(){if(!on)return;[1046,1318,1568,2093].forEach(function(f,i){tone(f,i*.07,.35,"triangle",.16)});tone(2637,.3,.6,"sine",.1)},
    rug:function(){if(!on)return;noise(0,.9,.4);tone(110,0,.8,"sawtooth",.12);tone(70,.15,.9,"sine",.15)},
    buy:function(){if(!on)return;tone(660,0,.09,"square",.06);tone(990,.07,.12,"square",.05)},
    ching:function(){if(!on)return;tone(1760,0,.5,"sine",.16);tone(2637,.04,.6,"sine",.11);tone(3520,.08,.45,"triangle",.06);
      tone(1760,.32,.35,"sine",.08);tone(2637,.36,.4,"sine",.06)},
    bonk:function(){if(!on)return;tone(180,0,.12,"sine",.05)},
    ding:function(){if(!on)return;tone(2093,0,.08,"sine",.035)},
    whoosh:function(){if(!on)return;[880,740,620,520,440,370].forEach(function(f,i){tone(f,i*.035,.09,"triangle",.05)})},
    rocket:function(){if(!on)return;[300,420,600,850,1200].forEach(function(f,i){tone(f,i*.05,.12,"sawtooth",.025)})},
    crack:function(){if(!on)return;tone(140,0,.18,"square",.05);tone(90,.1,.3,"sine",.06)}
  };
})();
function soundButton(parent){
  var b=document.createElement("button");b.className="sfxbtn";b.type="button";b.textContent="🔈 Sound off";
  b.addEventListener("click",function(){var on=SFX.toggle();b.textContent=on?"🔊 Sound on":"🔈 Sound off";b.classList.toggle("on",on)});
  parent.appendChild(b);return b;
}
/* best coin today: highest x among today's sales and coins still held */
function bestToday(d){
  var start=new Date();start.setHours(0,0,0,0);var t0=start.getTime()/1000,best=null;
  (d.events||[]).forEach(function(e){if(e.type!=="sold"||e.t<t0)return;var m=/([0-9.]+)x/.exec(e.note||"");if(!m)return;var x=+m[1];
    if(!best||x>best.x)best={symbol:e.symbol,chain:e.chain,x:x,how:"sold"}});
  (d.holding||[]).forEach(function(h){if(h.since<t0&&h.peak<1.5)return;if(!best||h.peak>best.x)best={symbol:h.symbol,chain:h.chain,x:h.peak,how:"peak"}});
  return best;
}
function applyBrand(nameEl,logoEl){if(nameEl)nameEl.textContent=BRAND.name;if(logoEl)logoEl.innerHTML=BRAND.logo;document.title=BRAND.name+" · Live (simulated)"}

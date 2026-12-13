const Y=-60,BY=-59,X0=-17,X1=-1,AZ=-10,PZ=1;
const p=__ev&&__ev.source?__ev.source:null;
const it=__ev&&__ev.itemStack?__ev.itemStack:null;
if(!p||!it)return;
if(p.name.toLowerCase()!=="alice")return;
if(it.typeId!=="minecraft:diamond")return;
const prev=world.getDynamicProperty("pong_handle");
if(typeof prev==="number"){try{system.clearRun(prev);}catch(e){}}
const d0=p.dimension;
const cl=(v,a,b)=>Math.max(a,Math.min(b,v));
const set=(d,x,z,t,y)=>{try{const b=d.getBlock({x:x,y:y===undefined?Y:y,z:z});if(b)b.setType(t);}catch(e){}};
for(const x of Array.from({length:17},(_,i)=>X0+i)){for(const z of Array.from({length:12},(_,i)=>AZ+i)){set(d0,x,z,"minecraft:air");set(d0,x,z,"minecraft:air",BY);}}
const s={bx:-9,bz:-4,vx:.65,vz:.65,ax:-9,n:0,ball:null,pp:null,pa:null,you:0,cpu:0,over:false};
const pad=(d,a,b,z,t)=>{if(a===b)return;if(a!==null){for(const k of[-1,0,1])set(d,a+k,z,"minecraft:air");}for(const k of[-1,0,1])set(d,b+k,z,t);};
const ball=(d)=>{const cx=Math.round(s.bx),cz=Math.round(s.bz);if(s.ball&&s.ball[0]===cx&&s.ball[1]===cz)return;if(s.ball)set(d,s.ball[0],s.ball[1],"minecraft:air",BY);set(d,cx,cz,"minecraft:glowstone",BY);s.ball=[cx,cz];};
const reset=(d)=>{if(s.ball)set(d,s.ball[0],s.ball[1],"minecraft:air",BY);s.ball=null;s.bx=-9;s.bz=-4;s.vx=Math.random()<.5?-.55:.55;s.vz=.65;};
const end=(d,pl,t)=>{if(s.ball)set(d,s.ball[0],s.ball[1],"minecraft:air",BY);s.ball=null;s.over=true;try{system.clearRun(h);}catch(e){}try{pl.sendMessage(t);}catch(e){}};
const step=()=>{if(s.over)return;
const pl=world.getAllPlayers().find(q=>q.name.toLowerCase()==="alice");
if(!pl)return;const d=pl.dimension;s.n++;
const px=cl(Math.round(pl.location.x),X0+1,X1-1);pad(d,s.pp,px,PZ,"minecraft:lime_concrete");s.pp=px;
if(s.n%2===0&&s.bz<-6&&Math.random()>.2){if(s.bx>s.ax+.6)s.ax+=1;else if(s.bx<s.ax-.6)s.ax-=1;s.ax=cl(s.ax,X0+1,X1-1);}
pad(d,s.pa,s.ax,AZ,"minecraft:red_concrete");s.pa=s.ax;
s.bx+=s.vx;s.bz+=s.vz;
if(s.bx<X0){s.bx=X0;s.vx=Math.abs(s.vx);}if(s.bx>X1){s.bx=X1;s.vx=-Math.abs(s.vx);}
if(s.vz>0&&s.bz>=PZ){if(Math.abs(s.bx-s.pp)<=1.5){s.bz=PZ-.3;s.vz=-Math.abs(s.vz);s.vx=cl(s.vx+(s.bx-s.pp)*.2,-.9,.9);}else{s.cpu++;if(s.cpu>=5){end(d,pl,"§c电脑赢了，再点一次钻石重开");return;}reset(d);return;}}
else if(s.vz<0&&s.bz<=AZ){if(Math.abs(s.bx-s.ax)<=1.5){s.bz=AZ+.3;s.vz=Math.abs(s.vz);s.vx=cl(s.vx+(s.bx-s.ax)*.2,-.9,.9);}else{s.you++;if(s.you>=5){end(d,pl,"§a你赢了！再点一次钻石重开");return;}reset(d);return;}}
try{pl.onScreenDisplay.setActionBar("你 "+s.you+" : "+s.cpu+" 电脑");}catch(e){}
ball(d);};
try{p.sendMessage("§e乒乓球开始（电脑已削弱）：左右走动控制绿色球拍，先到5分赢");}catch(e){}
const h=system.runInterval(step,6);
world.setDynamicProperty("pong_handle",h);

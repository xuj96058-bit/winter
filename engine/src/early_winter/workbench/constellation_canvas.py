"""Local, dependency-free CCv2 canvas for the knowledge constellation.

Only static trusted strings enter the component's HTML/CSS/JS. Memory content
travels through ``data`` and is drawn as text; it is never parsed as markup.
"""
from __future__ import annotations

import streamlit as st

from .i18n import tr


HTML = """
<section class="starview" aria-label="專案恆星、核心方法行星與案例衛星圖">
  <canvas class="sky" tabindex="0" role="img"
    aria-label="可縮放的知識星圖。左右方向鍵切換節點，Enter 選取，Esc 清除，正負鍵縮放，Home 重置。"></canvas>
  <div class="sky-top">
    <div class="sky-brand"><span class="brand-orbit">✧</span><div><strong>識海星圖</strong><span>KNOWLEDGE CONSTELLATION</span></div></div>
    <div class="sky-tools" role="toolbar" aria-label="星圖視角">
      <button type="button" data-action="zoom-out" aria-label="縮小星圖" title="縮小">−</button>
      <output class="zoom-level" aria-label="目前縮放">100%</output>
      <button type="button" data-action="zoom-in" aria-label="放大星圖" title="放大">＋</button>
      <button type="button" data-action="reset" class="wide" title="重新置中星圖">置中</button>
      <button type="button" data-action="motion" class="wide" aria-pressed="true">動態：開</button>
    </div>
  </div>
  <div class="sky-counts" aria-live="polite"></div>
  <div class="sky-tooltip" hidden><strong></strong><span></span><small></small></div>
  <div class="sky-bottom">
    <div class="sky-legend" aria-label="關係線圖例">
      <span><i style="--line:#65c9da"></i>相關</span><span><i style="--line:#75d9b5"></i>支持</span>
      <span><i style="--line:#ef91a5"></i>反駁</span><span><i style="--line:#ebc07f"></i>條件</span>
      <span><i style="--line:#baa1f1"></i>取代</span><span><i style="--line:#849abb"></i>衍生</span>
    </div>
    <span class="sky-hint">恆星＝專案 · 行星＝方法 · 衛星＝案例</span>
  </div>
  <div class="sky-live sr-only" role="status" aria-live="polite"></div>
</section>
"""

CSS = """
.starview{position:relative;height:690px;overflow:hidden;border:1px solid #22354c;border-radius:20px;
 background:#070d19;color:#d9e6f5;font-family:var(--st-font,'Segoe UI',sans-serif);isolation:isolate;
 box-shadow:0 10px 36px #07122518;box-sizing:border-box}
.sky{display:block;width:100%;height:100%;touch-action:none;outline:none;cursor:grab}
.sky:focus-visible{box-shadow:inset 0 0 0 2px #7ae2dc;border-radius:20px}
.sky-top{position:absolute;top:0;left:0;right:0;padding:22px 24px;display:flex;align-items:center;
 justify-content:space-between;gap:14px;pointer-events:none;background:linear-gradient(#080f1ce8,transparent)}
.sky-brand{display:flex;align-items:center;gap:12px;flex-shrink:0}.brand-orbit{font-size:37px;font-weight:300;
 color:#96e6e0;text-shadow:0 0 24px #72d4d388;line-height:1}.sky-brand strong{display:block;font-size:18px;
 font-weight:550;letter-spacing:3px;color:#ecf7ff}.sky-brand div>span{display:block;font-size:9px;
 letter-spacing:2.2px;color:#6d8ca6;margin-top:6px}
.sky-tools{display:flex;align-items:center;gap:5px;pointer-events:auto;flex-wrap:wrap;justify-content:flex-end}
.sky-tools button{border:1px solid #2b415b;background:#101d30dc;color:#bad0e7;font:inherit;font-size:15px;
 line-height:30px;min-width:32px;height:32px;padding:0 8px;border-radius:7px;cursor:pointer}
.sky-tools button.wide{font-size:11px;letter-spacing:.2px;padding:0 11px}.sky-tools button:hover{
 border-color:#6ca6b4;background:#19304a;color:#e9fcff}.sky-tools button:focus-visible{outline:2px solid #83dedb;
 outline-offset:2px}.zoom-level{min-width:41px;text-align:center;font-size:10px;color:#8ba3bc;font-variant-numeric:tabular-nums}
.sky-counts{position:absolute;left:25px;top:85px;color:#69859e;font-size:11px;letter-spacing:.5px;pointer-events:none}
.sky-tooltip{position:absolute;z-index:4;width:min(280px,70%);padding:14px 16px;pointer-events:none;
 background:#102038f2;border:1px solid #45627b;border-radius:10px;box-shadow:0 12px 30px #0005;
 backdrop-filter:blur(12px);box-sizing:border-box;overflow-wrap:anywhere}.sky-tooltip strong{display:block;
 font-size:13px;color:#eef9ff;font-weight:550;line-height:1.5}.sky-tooltip span{display:block;color:#a8bfd3;
 font-size:11px;line-height:1.6;margin:7px 0}.sky-tooltip small{color:#5ebbb9;font-size:10px}
.sky-bottom{position:absolute;bottom:0;left:0;right:0;display:flex;align-items:flex-end;justify-content:space-between;
 gap:14px;padding:22px 24px;pointer-events:none;background:linear-gradient(transparent,#080f1cf5)}
.sky-legend{display:flex;flex-wrap:wrap;gap:11px 16px}.sky-legend span{display:inline-flex;align-items:center;gap:5px;
 font-size:10px;color:#8ca7bf}.sky-legend i{width:15px;height:1px;display:inline-block;background:var(--line);
 box-shadow:0 0 6px var(--line)}.sky-hint{font-size:10px;letter-spacing:.1px;color:#5d7791;white-space:nowrap}
.sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}
@media(max-width:650px){.sky-top{padding:16px;align-items:flex-start}.sky-brand strong{font-size:15px;letter-spacing:2px}
 .sky-brand div>span{font-size:7px;letter-spacing:1px}.brand-orbit{font-size:28px}.sky-tools{max-width:180px;gap:4px}
 .sky-tools button{height:29px;line-height:27px;min-width:28px}.sky-tools button.wide{font-size:10px;padding:0 8px}
 .sky-counts{left:18px;top:91px;font-size:10px}.sky-bottom{padding:18px}.sky-hint{display:none}.sky-legend{gap:10px}}
@media(prefers-reduced-motion:reduce){.starview *{scroll-behavior:auto}}
"""

JS = r"""
const instances = new WeakMap();
// CCv2's DOM may unmount when conditional controls change the Streamlit layout.
// Keep only camera/motion preferences by the stable Python widget key.
const viewStates = new Map(), viewOwners = new Map();
function remember(s){if(viewOwners.get(s.viewKey)!==s)return;const saved={};for(const key of ['zoom','tx','ty','elapsed','cameraTarget','expandedMethod','layoutKey','userPaused','requestedMotion','resized','w','h'])saved[key]=s[key];viewStates.set(s.viewKey,saved)}
const lineColors={related:'#65c9da',supports:'#75d9b5',contradicts:'#ef91a5',qualifies:'#ebc07f',supersedes:'#baa1f1',derived_from:'#849abb'};
function hash(value){let h=2166136261;for(const c of String(value))h=Math.imul(h^c.charCodeAt(0),16777619);return h>>>0}
function clamp(v,a,b){return Math.min(b,Math.max(a,v))}
function screen(s,n){return{x:s.w/2+s.tx+n.x*s.zoom,y:s.h/2+s.ty+n.y*s.zoom}}
function world(s,x,y){return{x:(x-s.w/2-s.tx)/s.zoom,y:(y-s.h/2-s.ty)/s.zoom}}
function satellite(s,n){return n.hierarchy_role==='case'&&Number.isInteger(n.parent_method_id)&&s.byId.has(n.parent_method_id)}
function radius(n){return n.isStar?24:n.hierarchy_role==='method'?9+Math.min(2,Math.sqrt(n.degree||0)*.3):n.hierarchy_role==='case'?3:3.4+Math.min(3.6,Math.sqrt(n.degree||0)*.65)}
function caseExtent(n){return n.case_count>0?54+Math.floor((n.case_count-1)/10)*24:14}
function layout(s,payload){
 const projects=(payload.projects||[]).filter(p=>typeof p.id==='string').map(p=>({...p})),allowed=new Set(projects.map(p=>p.id));s.methods=payload.view==='methods'&&payload.hierarchy?.configured;
 s.nodes=(payload.nodes||[]).filter(n=>Number.isInteger(n.id)&&n.id>0&&allowed.has(n.project_id)).map(n=>({...n}));
 if(s.methods){for(const p of projects){const methods=s.nodes.filter(n=>n.project_id===p.id&&n.hierarchy_role==='method');let scale=1,extent=0;
  for(let i=0;i<methods.length;i++){const a=methods[i],ra=a.orbit_radius||170,ca=caseExtent(a);extent=Math.max(extent,ca);scale=Math.max(scale,(ca+42)/(.78*ra));
   for(let j=0;j<i;j++){const b=methods[j],rb=b.orbit_radius||170;const gap=ra===rb?2*ra*Math.abs(Math.sin(((a.orbit_angle||0)-(b.orbit_angle||0))/2)):Math.abs(ra-rb);if(gap>.001)scale=Math.max(scale,(ca+caseExtent(b)+20)/(.78*gap))}}
  for(const n of methods)n.orbit_radius*=scale;p.orbit_radius=(p.orbit_radius||170)*scale+extent;}}
 const size=Math.max(120,...projects.map(p=>p.orbit_radius||68))+70,cols=Math.max(1,Math.ceil(Math.sqrt(projects.length)));
 s.projects=projects.map((p,i)=>({...p,isStar:true,x:(i%cols-(cols-1)/2)*size*2,y:(Math.floor(i/cols)-(Math.ceil(projects.length/cols)-1)/2)*size*1.75}));
 s.projectMap=new Map(s.projects.map(p=>[p.id,p]));s.byId=new Map(s.nodes.map(n=>[n.id,n]));s.edges=(payload.edges||[]).filter(e=>s.byId.has(e.from_id)&&s.byId.has(e.to_id));}
function place(s){
 for(const n of s.nodes){if(satellite(s,n))continue;const p=s.projectMap.get(n.project_id);if(!p)continue;const a=(n.orbit_angle||0)+s.elapsed*.014/(1+(n.orbit_ring||0)*.35);n.x=p.x+Math.cos(a)*n.orbit_radius;n.y=p.y+Math.sin(a)*n.orbit_radius*.78}
 for(const n of s.nodes){if(!satellite(s,n))continue;const p=s.byId.get(n.parent_method_id),a=(n.satellite_angle||0)+s.elapsed*.038/(1+(n.satellite_radius||46)/90),r=n.satellite_radius||46;n.x=p.x+Math.cos(a)*r;n.y=p.y+Math.sin(a)*r*.86}}
function detachCamera(s){s.cameraTarget=null}
function followCamera(s){const n=s.byId.get(s.cameraTarget);if(!n){s.cameraTarget=null;return}s.tx=-n.x*s.zoom;s.ty=24-n.y*s.zoom}
function frameMethod(s,id){const n=s.byId.get(id);if(!n||n.hierarchy_role!=='method')return;place(s);const extent=Math.max(52,...s.nodes.filter(x=>x.parent_method_id===id).map(x=>(x.satellite_radius||46)+10));
 s.zoom=clamp(Math.min(2.4,(s.w-120)/(2*(extent+40)),(s.h-220)/(2*(extent+34))),.35,2.4);s.cameraTarget=id;followCamera(s)}
function syncCamera(s,payload,layoutChanged=false){const id=payload.hierarchy?.expanded_method_id,next=s.methods&&Number.isInteger(id)&&s.byId.get(id)?.hierarchy_role==='method'?id:null,previous=s.expandedMethod??null;
 s.expandedMethod=next;if(next!==previous){if(next!==null)frameMethod(s,next);else reset(s)}else if(layoutChanged){if(s.cameraTarget===next&&next!==null)frameMethod(s,next);else reset(s)}followCamera(s)}
function reset(s){detachCamera(s);let minX=Infinity,maxX=-Infinity,minY=Infinity,maxY=-Infinity;for(const p of s.projects){const r=p.orbit_radius+32;minX=Math.min(minX,p.x-r);maxX=Math.max(maxX,p.x+r);minY=Math.min(minY,p.y-r*.78-36);maxY=Math.max(maxY,p.y+r*.78+40)}
 if(!s.projects.length){minX=-100;maxX=100;minY=-80;maxY=80}s.zoom=clamp(Math.min((s.w-80)/Math.max(160,maxX-minX),(s.h-205)/Math.max(140,maxY-minY)),.12,2.4);s.tx=-(minX+maxX)*s.zoom/2;s.ty=22-(minY+maxY)*s.zoom/2;remember(s);schedule(s)}
function zoom(s,factor,x=s.w/2,y=s.h/2){detachCamera(s);const before=world(s,x,y);s.zoom=clamp(s.zoom*factor,.12,5);s.tx=x-s.w/2-before.x*s.zoom;s.ty=y-s.h/2-before.y*s.zoom;remember(s);schedule(s)}
function at(s,x,y){let best=null,dist=Infinity;for(const n of [...s.projects,...s.nodes]){const p=screen(s,n),d=Math.hypot(x-p.x,y-p.y);if(d<Math.max(n.isStar?16:7,radius(n)*Math.sqrt(s.zoom)+3)&&d<dist){best=n;dist=d}}return best}
function local(s,e){const r=s.canvas.getBoundingClientRect();return{x:e.clientX-r.left,y:e.clientY-r.top}}
function pick(s,n){remember(s);if(n?.isStar){s.project=n.id;s.selected=null;s.emit('project_id',n.id);s.live.textContent=(s.en?`Focused on ${n.name}. Links between systems remain visible.`:`已聚焦專案 ${n.name}，跨星系關係仍然顯示。`)}else if(n){s.selected=n.id;s.emit('selected_id',n.id);s.live.textContent=n.hierarchy_role==='method'?(s.en?`Selected ${n.title}, expanding its cases.`:`已選取方法 ${n.title}，正在展開案例衛星。`):(s.en?`Selected ${n.hierarchy_role==='case'?'case':'memory'} ${n.id}. Details follow the map.`:`已選取${n.hierarchy_role==='case'?'案例':'記憶'} ${n.id}，詳情在星圖下方。`)}else{s.selected=null;s.project=null;s.emit('project_id','');s.live.textContent=(s.en?'Showing all systems':'已顯示全部星系')}schedule(s)}
function tooltip(s,n,x,y){s.hover=n;if(!n){s.tip.hidden=true;return}const star=n.isStar;s.tip.querySelector('strong').textContent=star?(s.en?`Star · ${n.name}`:`恆星 · ${n.name}`):`#${n.id} · ${n.title||(s.en?'Memory':'記憶')}`;
 s.tip.querySelector('span').textContent=star?(s.methods?(s.en?`${n.method_count||0} methods · ${n.case_count||0} cases · ${n.source_ids.length} sources`:`${n.method_count||0} 個方法 · ${n.case_count||0} 個案例 · ${n.source_ids.length} 份來源`):(s.en?`${n.visible_count} / ${n.total_count} planets · ${n.source_ids.length} sources`:`${n.visible_count} / ${n.total_count} 顆行星 · ${n.source_ids.length} 份來源`)):String(n.text_preview||'').slice(0,150);
 s.tip.querySelector('small').textContent=star?(n.source_titles||[]).join(' · '):n.hierarchy_role==='method'?(s.en?`Core method · ${n.case_count||0} cases · Select to expand`:`核心方法 · ${n.case_count||0} 個案例 · 點選展開`):n.hierarchy_role==='case'?(s.en?`Case · ${(n.method_ids||[]).length>1?'Shared by multiple methods · ':''}${n.evidence_count||0} source references`:`案例 · ${(n.method_ids||[]).length>1?'多個方法共用 · ':''}${n.evidence_count||0} 條來源證據`):(n.project_names||[]).join(' · ')+((n.project_ids||[]).length>1?(s.en?' · Shared across projects':' · 跨專案共用'):'');s.tip.hidden=false;s.tip.style.left=clamp(x+18,12,Math.max(12,s.w-295))+'px';s.tip.style.top=clamp(y+18,115,Math.max(115,s.h-180))+'px'}
function focusState(s){const h=s.hover,planet=h&&!h.isStar?h.id:s.selected,project=h?.isStar?h.id:s.project,near=new Set();if(planet!==null){near.add(planet);const selected=s.byId.get(planet),parent=selected?.parent_method_id;if(parent)near.add(parent);for(const n of s.nodes)if(n.parent_method_id===planet||(parent&&n.parent_method_id===parent))near.add(n.id);for(const e of s.edges){if(e.from_id===planet)near.add(e.to_id);if(e.to_id===planet)near.add(e.from_id)}}
 else if(project){for(const n of s.nodes)if(n.project_id===project)near.add(n.id);for(const e of s.edges){const a=s.byId.get(e.from_id),b=s.byId.get(e.to_id);if(a.project_id===project||b.project_id===project){near.add(a.id);near.add(b.id)}}}return{planet,project,near,active:planet!==null||!!project}}
function starLabelBoxes(s){s.ctx.font="600 13px 'Segoe UI',sans-serif";return s.projects.map(p=>{const q=screen(s,p),r=Math.max(12,24*Math.sqrt(s.zoom)),label=p.name.length>16?p.name.slice(0,15)+'…':p.name,width=Math.max(100,s.ctx.measureText(label).width)+16;return{x:q.x-width/2,y:q.y+r+7,w:width,h:37}})}
function draw(s){const c=s.ctx,w=s.w,h=s.h;if(!w||!h)return;place(s);followCamera(s);c.clearRect(0,0,w,h);const bg=c.createRadialGradient(w*.5,h*.5,20,w*.5,h*.5,w*.8);bg.addColorStop(0,'#12253a');bg.addColorStop(.5,'#0a1728');bg.addColorStop(1,'#060b14');c.fillStyle=bg;c.fillRect(0,0,w,h);
 for(let i=0;i<100;i++){const seed=hash('sky'+i);c.globalAlpha=.08+(seed%12)/100;c.fillStyle='#aac6dd';c.beginPath();c.arc((seed%10000)/10000*w,((seed>>>12)%10000)/10000*h,.45+(seed%3)*.18,0,Math.PI*2);c.fill()}c.globalAlpha=1;
 const f=focusState(s);
 for(const p of s.projects){const q=screen(s,p),active=!f.active||p.id===f.project||s.nodes.some(n=>n.project_id===p.id&&f.near.has(n.id));const rings=new Set(s.nodes.filter(n=>n.project_id===p.id&&!satellite(s,n)).map(n=>n.orbit_radius));c.strokeStyle=p.color;c.lineWidth=.65;c.globalAlpha=active?.17:.045;
 for(const r of rings){c.beginPath();c.ellipse(q.x,q.y,r*s.zoom,r*s.zoom*.78,0,0,Math.PI*2);c.stroke()}}
 // Membership is an orbital guide, never a fabricated semantic edge.
 const satelliteRings=new Set();for(const n of s.nodes){if(!satellite(s,n))continue;const key=n.parent_method_id+':'+n.satellite_radius;if(satelliteRings.has(key))continue;satelliteRings.add(key);const p=s.byId.get(n.parent_method_id),q=screen(s,p),r=n.satellite_radius||46;c.strokeStyle=s.projectMap.get(p.project_id)?.color||'#849abb';c.globalAlpha=!f.active||f.near.has(p.id)?.24:.08;c.lineWidth=.6;c.beginPath();c.ellipse(q.x,q.y,r*s.zoom,r*s.zoom*.86,0,0,Math.PI*2);c.stroke()}
 for(const e of s.edges){if(e.cross_system&&!s.crossLinks)continue;const a=s.byId.get(e.from_id),b=s.byId.get(e.to_id),p=screen(s,a),q=screen(s,b);const active=f.planet!==null?(e.from_id===f.planet||e.to_id===f.planet):f.project?(a.project_id===f.project||b.project_id===f.project):true;
 c.strokeStyle=lineColors[e.kind]||'#849abb';c.globalAlpha=active?(f.active?.8:e.cross_system?.42:.10):.025;c.lineWidth=active&&f.active?1.45:e.cross_system?1:.6;c.setLineDash(e.status==='candidate'?[5,5]:e.status==='inferred'?[2,4]:[]);c.beginPath();c.moveTo(p.x,p.y);
 if(e.cross_system){const dx=q.x-p.x,dy=q.y-p.y;c.quadraticCurveTo((p.x+q.x)/2-dy*.09,(p.y+q.y)/2+dx*.09,q.x,q.y)}else c.lineTo(q.x,q.y);c.stroke();c.setLineDash([]);
 if(active&&f.planet!==null&&!['related','contradicts'].includes(e.kind)){const angle=Math.atan2(q.y-p.y,q.x-p.x),r=radius(b)*Math.sqrt(s.zoom)+4,x=q.x-Math.cos(angle)*r,y=q.y-Math.sin(angle)*r;c.fillStyle=c.strokeStyle;c.beginPath();c.moveTo(x,y);c.lineTo(x-6*Math.cos(angle-.45),y-6*Math.sin(angle-.45));c.lineTo(x-6*Math.cos(angle+.45),y-6*Math.sin(angle+.45));c.closePath();c.fill()}}
 c.globalAlpha=1;const occupied=starLabelBoxes(s);
 for(const n of s.nodes){const p=screen(s,n),color=s.projectMap.get(n.project_id)?.color||'#69d8df',r=Math.max(n.hierarchy_role==='method'?5.8:2,radius(n)*Math.sqrt(s.zoom)),active=!f.active||f.near.has(n.id),chosen=s.selected===n.id,hover=s.hover?.id===n.id&&!s.hover?.isStar;
 c.globalAlpha=active?.96:.18;const orb=c.createRadialGradient(p.x-r*.4,p.y-r*.4,0,p.x,p.y,r);orb.addColorStop(0,'#edfcff');orb.addColorStop(.3,color);orb.addColorStop(1,color+'88');c.fillStyle=orb;c.beginPath();c.arc(p.x,p.y,r,0,Math.PI*2);c.fill();
 if(chosen||hover||n.matched){c.strokeStyle=chosen?'#efffff':color;c.lineWidth=1;c.beginPath();c.arc(p.x,p.y,r+4,0,Math.PI*2);c.stroke()}
 if((n.project_ids||[]).length>1||(n.hierarchy_role==='case'&&(n.method_ids||[]).length>1)){c.strokeStyle='#e5d4ff';c.lineWidth=.8;c.beginPath();c.ellipse(p.x,p.y,r+3,r*.65, -.45,0,Math.PI*2);c.stroke()}
 const important=chosen||hover||n.matched;if(s.labels&&(important||(s.methods&&n.hierarchy_role==='method')||(s.zoom>1.8&&s.nodes.length<100))){const full=n.title||(s.en?`Memory ${n.id}`:`記憶 ${n.id}`),label=full.length>20?full.slice(0,19)+'…':full;c.font=`${important?'600':'400'} 11px 'Segoe UI',sans-serif`;const width=c.measureText(label).width,box={x:p.x-width/2,y:p.y-r-18,w:width,h:15};const collision=occupied.some(b=>box.x<b.x+b.w+5&&box.x+box.w>b.x-5&&box.y<b.y+b.h&&box.y+box.h>b.y);
 if(important||!collision){occupied.push(box);c.fillStyle='#07101de8';c.fillRect(box.x-4,box.y-1,width+8,15);c.fillStyle='#d9efff';c.textAlign='center';c.fillText(label,p.x,box.y+11)}}}
 for(const p of s.projects){const q=screen(s,p),r=Math.max(12,24*Math.sqrt(s.zoom)),active=!f.active||p.id===f.project||s.nodes.some(n=>n.project_id===p.id&&f.near.has(n.id));c.globalAlpha=active?1:.35;
 const glow=c.createRadialGradient(q.x,q.y,0,q.x,q.y,r*3);glow.addColorStop(0,p.color+'aa');glow.addColorStop(.3,p.color+'44');glow.addColorStop(1,p.color+'00');c.fillStyle=glow;c.beginPath();c.arc(q.x,q.y,r*3,0,Math.PI*2);c.fill();
 const sun=c.createRadialGradient(q.x-r*.25,q.y-r*.25,0,q.x,q.y,r);sun.addColorStop(0,'#fff9dd');sun.addColorStop(.4,'#fff0bd');sun.addColorStop(1,p.color);c.fillStyle=sun;c.beginPath();c.arc(q.x,q.y,r,0,Math.PI*2);c.fill();
 if(p.id===s.project){c.strokeStyle='#f6f5de';c.lineWidth=1.3;c.beginPath();c.arc(q.x,q.y,r+6,0,Math.PI*2);c.stroke()}
 const label=p.name.length>16?p.name.slice(0,15)+'…':p.name;c.font="600 13px 'Segoe UI',sans-serif";c.textAlign='center';c.fillStyle='#e8f4ff';c.shadowColor='#07101d';c.shadowBlur=6;c.fillText(label,q.x,q.y+r+22);c.shadowBlur=0;c.font="10px 'Segoe UI',sans-serif";c.fillStyle='#96abc0';c.fillText(s.methods?(s.en?`${p.method_count||0} core methods`:`${p.method_count||0} 個核心方法`):(s.en?`${p.visible_count} memory planets`:`${p.visible_count} 顆記憶行星`),q.x,q.y+r+37)}c.globalAlpha=1;s.zoomLabel.textContent=Math.round(s.zoom*100)+'%';
}
function schedule(s){if(s.frame||s.disposed)return;s.frame=requestAnimationFrame(t=>{s.frame=0;const delta=s.lastTime?Math.min(.05,(t-s.lastTime)/1000):0;s.lastTime=t;if(s.motion&&!s.hover&&!s.drag)s.elapsed+=delta;draw(s);if(s.motion&&!s.hover&&!s.drag)schedule(s)})}
function motion(s,value){s.motion=Boolean(value)&&!s.reduced.matches;s.motionButton.textContent=s.motion?(s.en?'Orbits on':'公轉：開'):(s.en?'Orbits off':'公轉：停');s.motionButton.setAttribute('aria-pressed',String(s.motion));s.lastTime=0;remember(s);schedule(s)}
function init(parent,viewKey){const canvas=parent.querySelector('.sky'),root=parent.querySelector('.starview');if(!canvas||!root)return null;const s={root,canvas,viewKey,ctx:canvas.getContext('2d'),nodes:[],edges:[],projects:[],byId:new Map(),projectMap:new Map(),selected:null,project:null,hover:null,drag:null,w:0,h:0,tx:0,ty:0,zoom:1,cameraTarget:null,expandedMethod:null,elapsed:0,lastTime:0,frame:0,disposed:false,labels:true,motion:true,crossLinks:true,
 tip:parent.querySelector('.sky-tooltip'),live:parent.querySelector('.sky-live'),zoomLabel:parent.querySelector('.zoom-level'),counts:parent.querySelector('.sky-counts'),motionButton:parent.querySelector('[data-action="motion"]'),reduced:matchMedia('(prefers-reduced-motion: reduce)')};
 Object.assign(s,viewStates.get(viewKey)||{});viewOwners.set(viewKey,s);
 s.resize=()=>{const r=canvas.getBoundingClientRect(),changed=r.width!==s.w||r.height!==s.h,dpr=Math.min(devicePixelRatio||1,2);s.w=r.width;s.h=r.height;canvas.width=Math.round(r.width*dpr);canvas.height=Math.round(r.height*dpr);s.ctx.setTransform(dpr,0,0,dpr,0,0);if(!s.resized){s.resized=true;reset(s)}else if(changed&&s.cameraTarget!==null)frameMethod(s,s.cameraTarget);schedule(s)};s.observer=new ResizeObserver(s.resize);s.observer.observe(root);
 canvas.onpointerdown=e=>{if(e.button!==0||s.drag)return;const p=local(s,e);s.drag={node:at(s,p.x,p.y),startX:p.x,startY:p.y,lastX:p.x,lastY:p.y,moved:false,pointer:e.pointerId};canvas.setPointerCapture(e.pointerId);canvas.style.cursor='grabbing';s.tip.hidden=true;canvas.focus({preventScroll:true})};
 canvas.onpointermove=e=>{const p=local(s,e);if(s.drag&&s.drag.pointer===e.pointerId){const d=s.drag;d.moved=d.moved||Math.hypot(p.x-d.startX,p.y-d.startY)>4;if(d.moved)detachCamera(s);s.tx+=p.x-d.lastX;s.ty+=p.y-d.lastY;d.lastX=p.x;d.lastY=p.y;schedule(s);return}const n=at(s,p.x,p.y);canvas.style.cursor=n?'pointer':'grab';tooltip(s,n,p.x,p.y);schedule(s)};
 canvas.onpointerup=e=>{if(!s.drag||s.drag.pointer!==e.pointerId)return;const d=s.drag;s.drag=null;if(canvas.hasPointerCapture(e.pointerId))canvas.releasePointerCapture(e.pointerId);canvas.style.cursor='grab';remember(s);if(!d.moved)pick(s,d.node);schedule(s)};
 canvas.onpointercancel=()=>{s.drag=null;schedule(s)};canvas.onpointerleave=()=>{if(!s.drag){tooltip(s,null);schedule(s)}};
 s.wheel=e=>{e.preventDefault();const p=local(s,e);zoom(s,Math.exp(-clamp(e.deltaY,-80,80)*.0035),p.x,p.y)};canvas.addEventListener('wheel',s.wheel,{passive:false});
 canvas.onkeydown=e=>{if(['+','=','-','_','Home','Escape','ArrowLeft','ArrowRight','Enter'].includes(e.key))e.preventDefault();if(e.key==='+'||e.key==='=')zoom(s,1.2);else if(e.key==='-'||e.key==='_')zoom(s,1/1.2);else if(e.key==='Home')reset(s);else if(e.key==='Escape')pick(s,null);else if(e.key==='Enter'&&s.hover)pick(s,s.hover);else if(e.key==='ArrowLeft'||e.key==='ArrowRight'){const list=[...s.projects,...s.nodes];if(!list.length)return;let i=list.findIndex(n=>n===s.hover);i=i<0?0:(i+(e.key==='ArrowRight'?1:-1)+list.length)%list.length;const n=list[i],p=screen(s,n);tooltip(s,n,p.x,p.y);s.live.textContent=n.isStar?(s.en?`Project ${n.name}. Press Enter to focus.`:`專案 ${n.name}，按 Enter 聚焦。`):(s.en?`Memory ${n.id}: ${n.title}. Press Enter to select.`:`記憶 ${n.id}：${n.title}，按 Enter 選取。`);schedule(s)}};
 for(const button of parent.querySelectorAll('[data-action]'))button.onclick=()=>{const action=button.dataset.action;if(action==='reset')reset(s);if(action==='zoom-in')zoom(s,1.25);if(action==='zoom-out')zoom(s,.8);if(action==='motion'){s.userPaused=!s.userPaused;motion(s,s.requestedMotion&&!s.userPaused)}};
 s.reducedChange=()=>motion(s,s.requestedMotion&&!s.userPaused);s.reduced.addEventListener('change',s.reducedChange);s.cleanup=()=>{if(s.disposed)return;remember(s);if(viewOwners.get(viewKey)===s)viewOwners.delete(viewKey);s.disposed=true;cancelAnimationFrame(s.frame);s.observer.disconnect();s.reduced.removeEventListener('change',s.reducedChange);canvas.removeEventListener('wheel',s.wheel);for(const key of ['onpointerdown','onpointermove','onpointerup','onpointercancel','onpointerleave','onkeydown'])canvas[key]=null;for(const b of parent.querySelectorAll('[data-action]'))b.onclick=null;s.nodes=[];s.edges=[];s.projects=[];instances.delete(parent)};return s}
function updateLanguage(s, parent, english) {
  if (s.en === english) return;
  s.en = english;
  const labels = [
    [".starview", "aria-label", "專案恆星、核心方法行星與案例衛星圖", "Project, method and case map"],
    [".sky", "aria-label", "可縮放的知識星圖。左右方向鍵切換節點，Enter 選取，Esc 清除，正負鍵縮放，Home 重置。", "Knowledge map. Use the left and right arrow keys to move, Enter to select, Esc to clear, plus and minus to zoom, and Home to reset."],
    [".sky-brand strong", "textContent", "識海星圖", "Knowledge map"],
    [".sky-tools", "aria-label", "星圖視角", "Map controls"],
    ["[data-action=zoom-out]", "aria-label", "縮小星圖", "Zoom out"],
    ["[data-action=zoom-out]", "title", "縮小", "Zoom out"],
    [".zoom-level", "aria-label", "目前縮放", "Zoom level"],
    ["[data-action=zoom-in]", "aria-label", "放大星圖", "Zoom in"],
    ["[data-action=zoom-in]", "title", "放大", "Zoom in"],
    ["[data-action=reset]", "textContent", "置中", "Center"],
    ["[data-action=reset]", "title", "重新置中星圖", "Recenter map"],
    [".sky-legend", "aria-label", "關係線圖例", "Relationship legend"],
  ];
  for (const [selector, attribute, zh, en] of labels) {
    const element = parent.querySelector(selector);
    if (attribute === 'textContent') element.textContent = english ? en : zh;
    else element.setAttribute(attribute, english ? en : zh);
  }
  const legend = english
    ? ['Related', 'Supports', 'Contradicts', 'Qualifies', 'Supersedes', 'Derived']
    : ['相關', '支持', '反駁', '條件', '取代', '衍生'];
  parent.querySelectorAll('.sky-legend span').forEach((node, index) => {
    node.lastChild.textContent = legend[index];
  });
}
export default function renderComponent(component){const{parentElement,data,setTriggerValue}=component;let s=instances.get(parentElement);if(!s){s=init(parentElement,data?.view_key||component.name||'early_winter_constellation');if(!s)return;instances.set(parentElement,s)}s.emit=setTriggerValue;const payload=data?.payload||{},oldKey=s.layoutKey;
 updateLanguage(s,parentElement,data?.language==='en');
 layout(s,payload);
 s.methods=payload.view==='methods'&&payload.hierarchy?.configured;s.selected=Number.isInteger(data?.selected_id)&&s.byId.has(data.selected_id)?data.selected_id:null;s.project=typeof data?.project_id==='string'&&s.projectMap.has(data.project_id)?data.project_id:null;s.labels=data?.labels!==false;s.crossLinks=data?.cross_links!==false;s.hover=null;s.drag=null;tooltip(s,null);s.counts.textContent=s.methods?(s.en?`${s.projects.length} projects · ${s.nodes.filter(n=>n.hierarchy_role==='method').length} core methods · ${s.nodes.filter(n=>n.hierarchy_role==='case').length} visible cases`:`${s.projects.length} 顆專案恆星 · ${s.nodes.filter(n=>n.hierarchy_role==='method').length} 個核心方法 · ${s.nodes.filter(n=>n.hierarchy_role==='case').length} 個可見案例`):(s.en?`${s.projects.length} projects · ${s.nodes.length} memories · ${s.edges.filter(e=>e.cross_system).length} cross-system links`:`${s.projects.length} 顆專案恆星 · ${s.nodes.length} 顆記憶行星 · ${s.edges.filter(e=>e.cross_system).length} 條跨星系關係`);parentElement.querySelector('.sky-hint').textContent=s.methods?(s.en?'Star = project · Planet = method · Moon = case':'恆星＝專案 · 行星＝方法 · 衛星＝案例'):(s.en?'Star = project · Planet = memory · Select to view its source':'恆星＝專案 · 行星＝記憶 · 點選查看來源');
 s.layoutKey=s.projects.map(p=>p.id+':'+p.orbit_radius).join('|');s.resize();place(s);syncCamera(s,payload,s.layoutKey!==oldKey);if(data?.animate!==s.requestedMotion){s.requestedMotion=data?.animate!==false;s.userPaused=false}motion(s,s.requestedMotion&&!s.userPaused);schedule(s);return s.cleanup;
}
"""


_CONSTELLATION = st.components.v2.component(
    "early_winter_constellation", html=HTML, css=CSS, js=JS, isolate_styles=True,
)


def render_constellation(payload, *, selected_id=None, project_id=None, labels=True, animate=True, cross_links=True,
                         key="ew_constellation_canvas"):
    """Mount the star map; ``result.selected_id`` is a one-rerun click event.

    Python callers must validate positive IDs against the current projection.
    A trigger of ``0`` clears selection; ``None`` means no new event.
    """
    return _CONSTELLATION(
        data={"language": tr("zh-Hant", "en"), "payload": payload, "selected_id": selected_id, "view_key": key,
              "project_id": project_id, "cross_links": bool(cross_links),
              "labels": bool(labels), "animate": bool(animate)},
        key=key, height=700, width="stretch", on_selected_id_change=lambda: None, on_project_id_change=lambda: None,
    )

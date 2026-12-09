// "Import ESPN league" bookmark for the Fantasy Trade Lab.
// Run on any page of an ESPN fantasy football league while signed in to ESPN.
// It reads the league (every team's roster, scoring, size) from ESPN's own
// league API with the visitor's ESPN sign-in, and shows one code to paste
// into the Fantasy page. Nothing is sent anywhere else.
// The page embeds this file, minified, as the bookmark's link.
(async()=>{
const u=new URL(location.href),lg=u.searchParams.get('leagueId');
if(!/(^|\.)espn\.com$/.test(location.hostname)||!lg){alert('Open your ESPN fantasy football league first (any league page), then tap this bookmark again.');return}
const d=new Date(),yr=u.searchParams.get('seasonId')||(d.getMonth()<7?d.getFullYear()-1:d.getFullYear());
const q='/apis/v3/games/ffl/seasons/'+yr+'/segments/0/leagues/'+lg+'?view=mTeam&view=mRoster&view=mSettings';
let j=null;
for(const h of['https://lm-api-reads.fantasy.espn.com','https://fantasy.espn.com']){try{const r=await fetch(h+q,{credentials:'include'});if(r.ok){j=await r.json();break}}catch(e){}}
if(!j||!j.teams){alert('ESPN did not return this league. Make sure you are signed in to ESPN and on your league page, then try again.');return}
const POS={1:'QB',2:'RB',3:'WR',4:'TE',5:'K',16:'DST'};
const sw=(document.cookie.match(/(?:^|; )SWID=([^;]+)/)||[])[1],swid=sw?decodeURIComponent(sw):'',tid=u.searchParams.get('teamId');
const nm=t=>t.name||((t.location||'')+' '+(t.nickname||'')).trim()||('Team '+t.id);
const it=((j.settings||{}).scoringSettings||{}).scoringItems||[],rc=it.find(i=>i.statId===53),rp=rc?rc.points:0;
const teams=j.teams.map(t=>({n:nm(t),me:(tid?String(t.id)===tid:!!swid&&(t.owners||[]).indexOf(swid)>=0)?1:0,
 p:((t.roster||{}).entries||[]).map(e=>{const p=(e.playerPoolEntry||{}).player||{};return POS[p.defaultPositionId]?[p.fullName,POS[p.defaultPositionId]]:null}).filter(Boolean)}));
const code='NMLv1'+JSON.stringify({lg:(j.settings||{}).name||'',sc:rp>=1?'ppr':rp>=0.5?'half':'std',teams});
const o=document.createElement('div');
o.setAttribute('style','position:fixed;inset:0;z-index:2147483647;background:rgba(0,0,0,.55);display:flex;align-items:center;justify-content:center;padding:16px;font:16px system-ui,sans-serif');
o.innerHTML='<div style="background:#fff;color:#1b1b1b;border-radius:14px;max-width:440px;width:100%;padding:20px;box-sizing:border-box"><b style="font-size:18px">League ready for Fantasy Trade Lab</b><p style="margin:8px 0 12px;color:#555;font-size:14px"></p><textarea readonly style="width:100%;height:70px;font:12px monospace;box-sizing:border-box"></textarea><div style="display:flex;gap:8px;justify-content:flex-end;margin-top:12px"><button data-x style="font:inherit;padding:8px 14px;border-radius:8px;border:1px solid #999;background:#fff">Close</button><button data-c style="font:inherit;padding:8px 14px;border-radius:8px;border:0;background:#0B1F3A;color:#fff">Copy code</button></div></div>';
o.querySelector('p').textContent=teams.length+' teams found'+(teams.some(t=>t.me)?' (yours is marked)':'')+'. Copy the code, go back to the Fantasy page and paste it in the import box.';
const ta=o.querySelector('textarea');ta.value=code;document.body.appendChild(o);
o.querySelector('[data-x]').onclick=()=>o.remove();
o.querySelector('[data-c]').onclick=async e=>{let ok=false;try{await navigator.clipboard.writeText(code);ok=true}catch(_){ta.focus();ta.select();try{ok=document.execCommand('copy')}catch(__){}}e.target.textContent=ok?'Copied ✓':'Select the text and copy'};
})();

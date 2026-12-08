

let me=null, room='lobby', lastId=0, timer=null, pendingFile=null, rooms=[], view='chat', feedObs=null, replyTo=null, membersCache=null;
let polling=false;        // 防止上一轮还没回来就再发一轮（会重复渲染）
let renderedIds=new Set(); // 已渲染过的消息 id，兜底去重

const api=async(path,opt={})=>{
  const r=await fetch(path,{credentials:'same-origin',...opt,
    headers:{'X-Requested-With':'fetch',...(opt.headers||{})}});
  if(r.status===401){ if(me){ location.reload(); } throw new Error('未登录') }
  if(!r.ok){let m='请求失败';try{m=(await r.json()).detail||m}catch(e){}throw new Error(m)}
  return r.headers.get('content-type')?.includes('json')?r.json():r;
};

async function boot(){
  let r;
  try{ r=await fetch('/api/me',{credentials:'same-origin'}); }catch(e){ return; }
  if(!r.ok) return;                 // 未登录：停在登录/注册页，不刷新
  me=await r.json();
  document.getElementById('auth').style.display='none';
  document.getElementById('app').style.display='flex';
  document.getElementById('uname').textContent=me.username;
  document.getElementById('navName').textContent=me.username;
  document.getElementById('urole').textContent=me.admin?'管理员':'成员';
  document.getElementById('uuid').textContent='UID '+(me.uid||'--------');
  refreshAva();
  if(me.admin){
    document.getElementById('btnAdmin').style.display='block';
    const ma=document.getElementById('menuAdmin'); if(ma) ma.style.display='block';
  }
  rooms=await api('/api/rooms');
  applyPerms();
  renderRooms();
  if(new URLSearchParams(location.search).get('v') && (!me.perms || me.perms.view_video!==false)){
    await showFeed();
  } else {
    selectRoom('lobby');
  }
}

function roomEl(r){
  const d=document.createElement('div');
  d.className='room'+(r.id===room&&view==='chat'?' on':'');
  const nm=document.createElement('span'); nm.className='rname';
  nm.textContent=(r.kind==='dm'?'💬 ':'')+(r.name||r.id);
  d.appendChild(nm);
  if(r.unread){
    const b=document.createElement('span'); b.className='badge';
    b.textContent=r.unread>99?'99+':r.unread;
    d.appendChild(b);
  }
  d.onclick=()=>selectRoom(r.id);
  return d;
}

function renderRooms(){
  const el=document.getElementById('rooms'); el.innerHTML='';
  if(!me||!me.perms||me.perms.view_video!==false){
    const f=document.createElement('div');
    f.className='room'+(view==='feed'?' on':'');
    f.textContent='🎬 视频'; f.onclick=showFeed; el.appendChild(f);
  }
  {
    const m=document.createElement('div');
    m.className='room'+(view==='media'?' on':'');
    m.textContent='🍿 片库'; m.onclick=showMedia; el.appendChild(m);
  }
  rooms.filter(r=>r.kind!=='dm').forEach(r=>el.appendChild(roomEl(r)));
  const dm=rooms.filter(r=>r.kind==='dm');
  if(dm.length){
    const t=document.createElement('div'); t.className='roomtag';
    t.textContent='私信'; el.appendChild(t);
    dm.forEach(r=>el.appendChild(roomEl(r)));
  }
  const add=document.createElement('div');
  add.className='room add'; add.textContent='＋ 新私信';
  add.onclick=function(){ openPick('dm'); };
  el.appendChild(add);
}

function selectRoom(id){
  room=id; lastId=0; renderedIds.clear(); view='chat'; cancelReply();
  document.body.classList.remove('feedmode');
  document.getElementById('feed').style.display='none';
  document.getElementById('media').classList.remove('on');
  document.getElementById('media').style.display='none';
  if(feedObs){ feedObs.disconnect(); }
  document.querySelectorAll('#feedList video').forEach(v=>v.pause());
  document.getElementById('msgs').innerHTML='';
  document.getElementById('admin').style.display='none';
  document.getElementById('pw').style.display='none';
  document.getElementById('profile').style.display='none';
  document.querySelector('.main').style.display='flex';
  const r=rooms.find(x=>x.id===id);
  document.getElementById('roomName').textContent=(r&&r.name)||id;
  renderRooms(); pollLoop(); markRead(id);
}

async function markRead(rid){
  try{ await api('/api/read',{method:'POST',body:new URLSearchParams({room:rid,last_id:lastId})}); }catch(e){}
  const r=rooms.find(x=>x.id===rid);
  if(r&&r.unread){ r.unread=0; renderRooms(); }
}

// 前台 2s 轮询，切到后台降到 15s——别让后台标签页白烧请求
var sse=null;

function pollLoop(){
  poll();
  clearInterval(timer);
  const ms = document.hidden ? 15000 : (sse && sse.readyState===1 ? 30000 : 2000);
  timer=setInterval(poll, ms);
  if(!sse) connectSSE();
}
document.addEventListener('visibilitychange',function(){ if(timer) pollLoop(); });

async function poll(){
  if(polling) return;
  polling=true;
  try{
    const list=await api(`/api/messages?room=${room}&since=${lastId}`);
    setLink('已连接');
    const box=document.getElementById('msgs');
    const atBottom=box.scrollHeight-box.scrollTop-box.clientHeight<80;
    list.forEach(m=>appendMsg(m, box));
    if(atBottom) box.scrollTop=box.scrollHeight;
    const rr=rooms.find(x=>x.id===room);
    if(list.length && rr && rr.unread){
      rr.unread=0;
      api('/api/read',{method:'POST',body:new URLSearchParams({room:room,last_id:lastId})}).catch(()=>{});
      renderRooms();
    }
  }catch(e){ setLink('连接中断'); }
  finally{ polling=false; }
}

function setLink(t){
  const el=document.getElementById('status');
  if(el) el.textContent=t;
}

function bodyHtml(m){
  let s=esc(m.body||'');
  (m.mentions||[]).forEach(function(n){
    if(!n) return;
    s=s.split('@'+esc(n)).join('<span class="at">@'+esc(n)+'</span>');
  });
  return s;
}

function ensureReplyBar(){
  if(document.getElementById('replybar')) return document.getElementById('replybar');
  const c=document.querySelector('.composer');
  if(!c) return null;
  const bar=document.createElement('div');
  bar.id='replybar'; bar.className='replybar'; bar.hidden=true;
  bar.innerHTML='<span class="rb-txt"></span><button class="rb-x" type="button" title="取消">×</button>';
  bar.querySelector('.rb-x').onclick=cancelReply;
  c.parentNode.insertBefore(bar,c);
  return bar;
}

function setReply(m){
  replyTo={id:m.id,who:m.username||'小洛',body:(m.body||'').slice(0,60)};
  const bar=ensureReplyBar(); if(!bar) return;
  bar.hidden=false;
  bar.querySelector('.rb-txt').textContent='回复 '+replyTo.who+'：'+replyTo.body;
  const box=document.getElementById('input');
  if(box) box.focus();
}

function cancelReply(){
  replyTo=null;
  const bar=document.getElementById('replybar');
  if(bar) bar.hidden=true;
}

function insertAt(name){
  const box=document.getElementById('input'); if(!box) return;
  box.value=(box.value?box.value.replace(/\s*$/,'')+' ':'')+'@'+name+' ';
  box.focus();
}

async function doPoke(uid){
  try{
    const r=await api('/api/poke',{method:'POST',body:new URLSearchParams({room:room,uid:uid})});
    if(r&&r.poke) appendPoke(r.poke);
  }catch(e){ alert(e.message||'拍不动') }
}

function appendPoke(p){
  const box=document.getElementById('msgs'); if(!box) return;
  const d=document.createElement('div');
  d.className='msg sys poke';
  d.textContent='👋 '+(p.from_name||'有人')+' 拍了拍 '+(p.to_name||'某人');
  box.appendChild(d); box.scrollTop=box.scrollHeight;
}

function ensurePick(){
  if(document.getElementById('mpick')) return document.getElementById('mpick');
  const d=document.createElement('div'); d.id='mpick'; d.className='mpick'; d.hidden=true;
  d.innerHTML='<div class="mpbox"><div class="mphead"><b></b><button class="mpx" type="button">×</button></div><div class="mplist"></div></div>';
  d.querySelector('.mpx').onclick=function(){ d.hidden=true; };
  d.addEventListener('click',function(e){ if(e.target===d) d.hidden=true; });
  document.body.appendChild(d);
  return d;
}

async function openPick(mode){
  const d=ensurePick();
  if(!membersCache){
    try{ membersCache=await api('/api/members'); }catch(e){ membersCache=[]; }
  }
  d.dataset.mode=mode;
  d.querySelector('.mphead b').textContent = mode==='dm'?'选择私信对象':'选择要 @ 的人';
  const list=d.querySelector('.mplist'); list.innerHTML='';
  (membersCache||[]).forEach(function(p){
    const row=document.createElement('div'); row.className='mprow';
    const av=document.createElement('div'); av.className='ava sm';
    if(p.avatar) av.style.backgroundImage="url('/api/avatar/"+p.uid+"')";
    else av.textContent=(p.username||'?').slice(0,1);
    const nm=document.createElement('span'); nm.textContent=p.username;
    row.appendChild(av); row.appendChild(nm);
    row.onclick=async function(){
      d.hidden=true;
      if(mode==='dm'){
        try{
          const r=await api('/api/dm/open',{method:'POST',body:new URLSearchParams({uid:p.uid})});
          rooms=await api('/api/rooms'); renderRooms(); selectRoom(r.room);
        }catch(e){ alert(e.message) }
      } else {
        insertAt(p.username);
      }
    };
    list.appendChild(row);
  });
  d.hidden=false;
}

// 追加一条消息（轮询和 SSE 共用，保证同一条只渲染一次）
function appendMsg(m, box){
  box=box||document.getElementById('msgs');
  lastId=Math.max(lastId,m.id);
  if(renderedIds.has(m.id)) return;
  renderedIds.add(m.id);
  if(renderedIds.size>2000) renderedIds.forEach(x=>{ if(x<lastId-500) renderedIds.delete(x); });
  const d=document.createElement('div');
  const mine=me&&m.user_id===me.id;
  const sys=(m.user_id===null||m.user_id===0||m.user_id===undefined);
  d.className='msg'+(sys?' sys':'')+(mine?' mine':'');
  const who=sys?'小洛':(m.username||'?');
  const avStyle=m.avatar?`style="background-image:url('/api/avatar/${m.uid}')"`:'';
  const avTxt=m.avatar?'':esc((who||'?').slice(0,1));
  const quote=(m.reply_body||m.reply_user)
    ? '<div class="quote"><b>'+esc(m.reply_user||'')+'</b>：'+esc(m.reply_body||'')+'</div>' : '';
  const acts=(!sys&&!mine)
    ? '<span class="acts"><button type="button" class="actlink" data-act="reply">回复</button>'
      +'<button type="button" class="actlink" data-act="poke">拍一拍</button>'
      +'<button type="button" class="actlink" data-act="at">@</button></span>' : '';
  d.innerHTML=`<div class="msg-head"><div class="ava sm" ${avStyle}>${avTxt}</div>
    <span class="who">${esc(who)}</span>${acts}</div>
    ${quote}
    <div class="body">${bodyHtml(m)}</div>
    ${m.file_id?`<div class="file">📎 <a href="/api/files/${m.file_id}">${esc(m.file_name||'文件')}</a> (${fmt(m.file_size)})</div>`:''}
    <div class="time">${m.created_at}</div>`;
  d.querySelectorAll('.actlink').forEach(function(b){
    b.onclick=function(){
      const act=b.dataset.act;
      if(act==='reply') setReply(m);
      else if(act==='poke') doPoke(m.uid);
      else openPick('at');
    };
  });
  if(!sys&&!mine){
    const head=d.querySelector('.msg-head');
    const av=d.querySelector('.ava');
    const pk=function(){ doPoke(m.uid); };
    if(head){ head.ondblclick=pk; head.style.cursor='pointer'; }
    if(av){ av.ondblclick=function(e){ e.stopPropagation(); pk(); }; }
  }
  box.appendChild(d);
}

// SSE：有消息服务端直接推过来；断线后 EventSource 自己重连，期间退回落轮询
function connectSSE(){
  if(!window.EventSource) return;
  try{ sse=new EventSource('/api/events'); }catch(e){ return; }
  sse.addEventListener('message', function(ev){
    let d; try{ d=JSON.parse(ev.data); }catch(e){ return; }
    if(d.room!==room) return;
    const box=document.getElementById('msgs');
    const atBottom=box.scrollHeight-box.scrollTop-box.clientHeight<200;
    appendMsg(d.msg, box);
    if(atBottom) box.scrollTop=box.scrollHeight;
  });
  sse.addEventListener('poke', function(ev){
    let d; try{ d=JSON.parse(ev.data); }catch(e){ return; }
    if(d.room!==room) return;
    appendPoke(d.msg||{});
  });
  sse.onopen=function(){
    setLink('已连接');
    if(timer){ clearInterval(timer); timer=setInterval(poll,30000); }
  };
  sse.onerror=function(){
    if(timer){ clearInterval(timer); timer=setInterval(poll,2000); }
  };
}

async function send(){
  const box=document.getElementById('input');
  const text=box.value.trim();
  if(!text&&!pendingFile) return;
  const fd=new FormData(); fd.append('room',room); fd.append('body',text);
  if(replyTo) fd.append('reply_to',replyTo.id);
  if(pendingFile) fd.append('file_id',pendingFile.id);
  try{
    await api('/api/messages',{method:'POST',body:fd});
    box.value=''; clearFile(); cancelReply(); poll();
  }catch(e){ alert(e.message) }
}

async function pickFile(inp){
  const f=inp.files[0]; if(!f) return;
  if(f.size>25*1024*1024){ alert('超过 25MB'); inp.value=''; return }
  const fd=new FormData(); fd.append('file',f);
  document.getElementById('status').textContent='上传中…';
  try{
    const r=await api('/api/upload',{method:'POST',body:fd});
    pendingFile=r;
    document.getElementById('input').value=(document.getElementById('input').value||'')+'';
    document.getElementById('input').placeholder='已选择：'+r.name+'，回车发送';
  }catch(e){ alert(e.message) } finally{ inp.value=''; }
}
function clearFile(){ pendingFile=null; document.getElementById('input').placeholder='说点什么…'; }

async function doLogin(){
  const fd=new FormData();
  fd.append('username',lu.value); fd.append('password',lp.value);
  try{ await api('/api/login',{method:'POST',body:fd}); location.reload(); }
  catch(e){ authErr.textContent=e.message }
}
async function doReg(){
  const fd=new FormData();
  fd.append('username',ru.value); fd.append('password',rp.value); fd.append('invite',ri.value);
  try{ await api('/api/register',{method:'POST',body:fd});
    authErr.style.color='#8f8'; authErr.textContent='注册成功，请登录';
    document.getElementById('tabLogin').click();
  }catch(e){ authErr.textContent=e.message }
}
async function doLogout(){ await api('/api/logout',{method:'POST'}); location.reload() }

function showPw(){
  document.querySelector('.main').style.display='none';
  document.getElementById('admin').style.display='none';
  document.getElementById('pw').style.display='block';
  document.getElementById('pwErr').textContent='';
  document.getElementById('pwOld').value='';
  document.getElementById('pwNew').value='';
  document.getElementById('pwNew2').value='';
}
function backToChat(){
  document.getElementById('pw').style.display='none';
  document.getElementById('profile').style.display='none';
  document.querySelector('.main').style.display='flex';
}

function applyPerms(){
  const p=(me&&me.perms)||{};
  const bf=document.getElementById('btnFile');
  if(bf) bf.style.display = (p.file===false) ? 'none' : 'flex';
  const bv=document.getElementById('btnVideoUp');
  if(bv) bv.style.display = (p.video===false) ? 'none' : 'inline-flex';
}

function refreshAva(){
  const el=document.getElementById('uava');
  const n=document.getElementById('navAva');
  if(me&&me.avatar){
    const bg=`url(/api/avatar/${me.uid}?t=${Date.now()})`;
    el.style.backgroundImage=bg; el.textContent='';
    if(n){ n.style.backgroundImage=bg; n.textContent=''; }
  } else {
    const ch=((me&&me.username)||'?').slice(0,1);
    el.style.backgroundImage=''; el.textContent=ch;
    if(n){ n.style.backgroundImage=''; n.textContent=ch; }
  }
}

async function showProfile(){
  document.querySelector('.main').style.display='none';
  document.getElementById('admin').style.display='none';
  document.getElementById('pw').style.display='none';
  document.getElementById('profile').style.display='block';
  const p=await api('/api/profile');
  document.getElementById('pName').value=p.username;
  document.getElementById('pGender').value=p.gender;
  document.getElementById('pTags').value=p.tags||'';
  const el=document.getElementById('pAva');
  if(p.avatar){ el.style.backgroundImage=`url(/api/avatar/${p.uid}?t=${Date.now()})`; el.textContent=''; }
  else { el.style.backgroundImage=''; el.textContent=(p.username||'?').slice(0,1); }
  document.getElementById('pErr').textContent='';
}

async function doSaveProfile(){
  const fd=new FormData();
  fd.append('username',document.getElementById('pName').value.trim());
  fd.append('gender',document.getElementById('pGender').value);
  fd.append('tags',document.getElementById('pTags').value);
  const err=document.getElementById('pErr'); err.style.color='#ff7a7a'; err.textContent='';
  try{
    const r=await api('/api/profile',{method:'POST',body:fd});
    me.username=r.username; me.gender=r.gender; me.tags=r.tags;
    document.getElementById('uname').textContent=r.username;
    refreshAva();
    err.style.color='#8f8'; err.textContent='已保存';
  }catch(e){ err.textContent=e.message }
}

async function pickAvatar(inp){
  const f=inp.files[0]; if(!f) return;
  try{
    const img=new Image(); img.src=URL.createObjectURL(f); await img.decode();
    const s=Math.min(img.width,img.height);
    const c=document.createElement('canvas'); c.width=c.height=256;
    c.getContext('2d').drawImage(img,(img.width-s)/2,(img.height-s)/2,s,s,0,0,256,256);
    const blob=await new Promise(r=>c.toBlob(r,'image/jpeg',0.9));
    const fd=new FormData(); fd.append('file',blob,'avatar.jpg');
    const r=await api('/api/avatar',{method:'POST',body:fd});
    me.avatar=r.avatar; refreshAva();
    document.getElementById('pAva').style.backgroundImage=`url(/api/avatar/${me.uid}?t=${Date.now()})`;
    document.getElementById('pAva').textContent='';
  }catch(e){ alert('上传失败：'+e.message) }
  inp.value='';
}

/* ---------------- 片库（影视聚合） ---------------- */
let mediaCat='', mediaQ='', mediaBooted=false;

async function showMedia(){
  view='media';
  document.body.classList.remove('feedmode');
  document.getElementById('feed').style.display='none';
  document.querySelector('.main').style.display='none';
  ['admin','pw','profile'].forEach(id=>{const e=document.getElementById(id); if(e) e.style.display='none';});
  document.getElementById('media').classList.add('on');
  document.getElementById('media').style.display='flex';
  clearInterval(timer);
  renderRooms();
  if(!mediaBooted){ await loadMediaCats(); mediaBooted=true; }
  await loadMedia();
}

async function loadMediaCats(){
  const cats=await api('/api/media/categories');
  const box=document.getElementById('mediaCats');
  box.innerHTML='<button class="mcat on" data-cat="">全部</button>';
  cats.forEach(c=>{
    const b=document.createElement('button');
    b.className='mcat'; b.dataset.cat=c.key; b.textContent=c.name;
    box.appendChild(b);
  });
  box.onclick=ev=>{
    const b=ev.target.closest('button.mcat'); if(!b) return;
    box.querySelectorAll('button.mcat').forEach(x=>x.classList.toggle('on',x===b));
    mediaCat=b.dataset.cat||''; loadMedia();
  };
}

async function loadMedia(){
  const grid=document.getElementById('mediaGrid');
  if(!grid) return;
  grid.innerHTML='<div class="mempty">正在加载片库…</div>';
  let url='/api/media/list?size=60&cat='+encodeURIComponent(mediaCat);
  if(mediaQ) url+='&q='+encodeURIComponent(mediaQ);
  let r=null;
  try{ r=await api(url); }catch(e){ grid.innerHTML='<div class="mempty">加载失败：'+esc(e.message)+'</div>'; return; }
  const items=(r&&r.items)||[];
  grid.innerHTML='';
  if(!items.length){ grid.innerHTML='<div class="mempty">没有找到片目</div>'; return; }
  const frag=document.createDocumentFragment();
  items.forEach(it=>frag.appendChild(mediaCard(it)));
  grid.appendChild(frag);
}

function mediaHue(it){
  let h=5381; const key=String(it.id||it.title||'');
  for(let i=0;i<key.length;i++) h=((h<<5)+h+key.charCodeAt(i))>>>0;
  return Math.round((h*137.508)%360);
}

function mediaImgFail(img){
  const raw = img.getAttribute('data-raw');
  if(raw && img.src.indexOf(raw) < 0){
    img.src = raw;                    // 代理失败，直接找源站
    return;
  }
  img.style.display = 'none';         // 都不行就露出首字占位
}

document.addEventListener('error', function(e){
  var img = e.target;
  if(img && img.tagName === 'IMG' && img.closest && img.closest('.mposter')) mediaImgFail(img);
}, true);

function mediaCard(it){
  const d=document.createElement('div');
  d.className='mcard';
  const ph=esc((it.title||'?').slice(0,1));
  const hue=mediaHue(it);
  d.innerHTML=
    '<div class="mposter" style="background:linear-gradient(155deg,hsl('+hue+' 76% 90%),hsl('+((hue+38)%360)+' 62% 80%))">'+
      (it.poster?'<img src="'+esc(it.poster)+'" alt="" loading="lazy" data-raw="'+esc(it.posterRaw||'')+'">':'')+
      '<span class="mph">'+ph+'</span>'+
      (it.tag?'<span class="mbadge">'+esc(it.tag)+'</span>':'')+
    '</div>'+
    '<div class="mtitle">'+esc(it.title)+'</div>'+
    '<div class="mmeta">'+esc([it.year,it.cat_name].filter(Boolean).join(' · '))+'</div>';
  d.onclick=()=>openMedia(it.id);
  return d;
}

async function openMedia(id){
  const sheet=document.getElementById('mediaSheet'), dlg=document.getElementById('mdlg');
  dlg.innerHTML='<div class="mempty">加载中…</div>';
  sheet.classList.add('on');
  let it=null;
  try{ it=await api('/api/media/detail/'+encodeURIComponent(id)); }catch(e){}
  if(!it){ dlg.innerHTML='<div class="mempty">片目不存在</div>'; return; }
  const lines=it.lines||[];
  const realEps=(lines[0]&&lines[0].episodes)||[];
  const eps=realEps.length?realEps.length:Math.max(1,Math.min(it.episodes||1,60));
  let chips='';
  for(let i=0;i<eps;i++){
    const nm=realEps.length?esc(realEps[i].name||('第 '+(i+1)+' 集')):('第 '+(i+1)+' 集');
    chips+='<button class="ep" data-a="playMedia" data-v="'+esc(it.id)+'|0|'+i+'">'+nm+'</button>';
  }
  let lineTabs='';
  if(lines.length>1){
    lineTabs='<div class="muted" style="font-size:13px;margin-top:12px">线路</div><div class="epwrap">'+
      lines.map((ln,i)=>'<button class="ep mline" data-a="pickLine" data-v="'+i+'">'+esc(ln.name)+(ln.from?(' · '+esc(ln.from)):'')+'</button>').join('')+
      '</div>';
  }
  dlg.innerHTML=
    '<button class="mclose" data-a="closeMedia">✕</button>'+
    '<div class="mhead">'+
      '<div class="mposter big" style="background:linear-gradient(155deg,hsl('+mediaHue(it)+' 76% 90%),hsl('+((mediaHue(it)+38)%360)+' 62% 80%))">'+
        (it.poster?'<img src="'+esc(it.poster)+'" alt="" data-raw="'+esc(it.posterRaw||'')+'">':'')+
        '<span class="mph">'+esc((it.title||'?').slice(0,1))+'</span>'+
      '</div>'+
      '<div class="minfo">'+
        '<h2>'+esc(it.title)+'</h2>'+
        '<div class="muted">'+esc([it.year,it.cat_name,(it.rating?('评分 '+it.rating):'')].filter(Boolean).join(' · '))+'</div>'+
        '<div class="mtags">'+
          (it.tag?'<span class="mtag">'+esc(it.tag)+'</span>':'')+
          (it.source?'<span class="mtag">'+esc(it.source)+'</span>':'')+
        '</div>'+
        '<button class="btn primary" id="mFollowBtn" data-mid="'+esc(it.id)+'" data-title="'+esc(it.title)+'" data-ep="'+(it.episodes||0)+'">'+
          (it.following?'✓ 已在追剧':'＋ 追剧')+'</button>'+
      '</div>'+
    '</div>'+
    '<p class="mdesc">'+esc(it.desc||'暂无简介')+'</p>'+
    '<div class="meps"><div class="muted" style="font-size:13px">选集</div>'+
      '<div class="epwrap">'+chips+'</div>'+lineTabs+'</div>';

  const fb=dlg.querySelector('#mFollowBtn');
  fb.onclick=async()=>{
    const fd=new FormData();
    fd.append('mid',fb.dataset.mid); fd.append('title',fb.dataset.title);
    fd.append('poster',''); fd.append('last_ep',fb.dataset.ep||'0');
    try{
      const j=await api('/api/media/follow',{method:'POST',body:fd});
      fb.textContent=j.following?'✓ 已在追剧':'＋ 追剧';
      mediaTip(j.following?'已加入追剧，更新了小洛会提醒你':'已取消追剧');
    }catch(e){ mediaTip('操作失败：'+e.message); }
  };

}

function closeMedia(){ document.getElementById('mediaSheet').classList.remove('on'); }

function mediaTip(msg){
  let t=document.getElementById('mediaTip');
  if(!t){ t=document.createElement('div'); t.id='mediaTip'; document.body.appendChild(t); }
  t.textContent=msg; void t.offsetWidth; t.classList.add('on');
  clearTimeout(t._h); t._h=setTimeout(()=>t.classList.remove('on'),2600);
}


/* ---------------- 片库播放器 ---------------- */
let _mhls = null;

function ensureHls(){
  if(window.Hls) return Promise.resolve(window.Hls);
  if(window._hlsP) return window._hlsP;
  window._hlsP = new Promise((ok, fail) => {
    const s = document.createElement('script');
    s.src = '/vendor/hls.min.js?v=1';
    s.onload = () => ok(window.Hls);
    s.onerror = () => fail(new Error('hls.js 加载失败'));
    document.head.appendChild(s);
  });
  return window._hlsP;
}

function mplayerEl(){
  let box = document.getElementById('mplayer');
  if(box) return box;
  box = document.createElement('div');
  box.id = 'mplayer';
  box.innerHTML =
    '<div class="mpv-wrap">' +
      '<button class="mpv-close" data-a="closePlayer">✕</button>' +
      '<video id="mpv" controls playsinline webkit-playsinline></video>' +
      '<div class="mpv-bar"><span id="mpvTitle">正在解析…</span>' +
        '<span class="mpv-eps">' +
          '<button class="mpv-btn" id="mpvSrc" data-a="toggleSrc" title="点一下切换：直连视频源 / 经服务器中转">直连</button>' +
          '<button class="mpv-btn" id="mpvPrev" data-a="playAdj" data-v="-1">上一集</button>' +
          '<button class="mpv-btn" id="mpvNext" data-a="playAdj" data-v="1">下一集</button>' +
        '</span>' +
      '</div>' +
    '</div>';
  document.body.appendChild(box);
  return box;
}

function closePlayer(){
  const box = document.getElementById('mplayer');
  const v = document.getElementById('mpv');
  if(v){ v.pause(); v.removeAttribute('src'); v.load(); }
  if(_mhls){ try{ _mhls.destroy(); }catch(e){} _mhls = null; }
  if(box) box.classList.remove('on');
}

let _mpPlay = { id:'', line:0, ep:0, total:0 };
let _mpSrc = { direct:'', proxy:'' };
let _mpMode = localStorage.getItem('mpmode') || 'direct';
let _mpWatch = null;
let _mpSwitching = false;

function mpLabel(){
  const b = document.getElementById('mpvSrc');
  if(!b) return;
  b.textContent = (_mpMode === 'direct' ? '直连' : '中转');
  b.style.background = (_mpMode === 'direct' ? 'rgba(255,255,255,.16)' : 'rgba(0,122,255,.85)');
}

function mpStopWatch(){ if(_mpWatch){ clearInterval(_mpWatch); _mpWatch = null; } }

function mpStartWatch(){
  mpStopWatch();
  const v = document.getElementById('mpv');
  const tip = document.getElementById('mpvTitle');
  let last = -1, still = 0;
  _mpWatch = setInterval(() => {
    if(!v || v.paused || v.ended || v.readyState < 2){ last = -1; still = 0; return; }
    const ahead = v.buffered.length ? (v.buffered.end(v.buffered.length-1) - v.currentTime) : 0;
    if(Math.abs(v.currentTime - last) < 0.2) still += 1; else still = 0;
    last = v.currentTime;
    if(still >= 3 && ahead < 1.5){
      if(_mpMode === 'direct' && _mpSrc.proxy && !_mpSwitching){
        _mpSwitching = true;
        tip.textContent = '直连卡住了，自动切中转…';
        mountSource('proxy').catch(()=>{});
        setTimeout(()=>{ _mpSwitching = false; }, 5000);
      }else if(_mpMode === 'proxy'){
        tip.textContent = '网络不稳，可以在详情页换条线路试试';
      }
      still = 0;
    }
  }, 2000);
}

async function mountSource(kind){
  const v = document.getElementById('mpv');
  const src = kind === 'direct' ? _mpSrc.direct : _mpSrc.proxy;
  if(!src) return false;
  if(_mhls){ try{ _mhls.destroy(); }catch(e){} _mhls = null; }
  _mpMode = kind;
  mpLabel();
  if(v.canPlayType('application/vnd.apple.mpegurl') && !window.MediaSource){
    v.src = src;
    v.play().catch(()=>{});
    mpStartWatch();
    return true;
  }
  const Hls = await ensureHls();
  _mhls = new Hls({
    maxBufferLength: 45,
    maxMaxBufferLength: 600,
    backBufferLength: 30,
    maxBufferSize: 80 * 1000 * 1000,
    fragLoadingMaxRetry: 8,
    fragLoadingRetryDelay: 400,
    manifestLoadingMaxRetry: 4,
    startFragPrefetch: true
  });
  _mhls.loadSource(src);
  _mhls.attachMedia(v);
  _mhls.on(Hls.Events.ERROR, (ev, data) => {
    if(!data || !data.fatal) return;
    const other = kind === 'direct' ? 'proxy' : '';
    if(other && _mpSrc[other] && !_mpSwitching){
      _mpSwitching = true;
      const tip = document.getElementById('mpvTitle');
      if(tip) tip.textContent = '直连失败，自动中转…';
      mountSource(other).catch(()=>{});
      setTimeout(()=>{ _mpSwitching = false; }, 5000);
    }else{
      const tip = document.getElementById('mpvTitle');
      if(tip) tip.textContent = '播放出错：' + (data.details || data.type);
    }
  });
  v.play().catch(()=>{});
  mpStartWatch();
  return true;
}

function toggleMpSrc(){
  const next = _mpMode === 'direct' ? 'proxy' : 'direct';
  if(!_mpSrc[next]) return;
  _mpSwitching = true;
  localStorage.setItem('mpmode', next);
  const tip = document.getElementById('mpvTitle');
  if(tip) tip.textContent = (next === 'direct' ? '已切直连' : '已切中转');
  mountSource(next).catch(()=>{});
  setTimeout(()=>{ _mpSwitching = false; }, 3000);
}

async function playMedia(id, line, ep){
  const box = mplayerEl();
  const v = document.getElementById('mpv');
  const tip = document.getElementById('mpvTitle');
  box.classList.add('on');
  tip.textContent = '正在解析播放地址…';
  mpStopWatch();
  if(v){ try{ v.pause(); }catch(e){} }
  let r;
  try{
    r = await api('/api/media/play/' + encodeURIComponent(id) + '?line=' + (line|0) + '&ep=' + (ep|0));
  }catch(e){
    tip.textContent = '解析失败：' + e.message;
    return;
  }
  _mpPlay = { id, line:r.line|0, ep:r.ep|0, total:r.total|0 };
  _mpSrc = { direct: r.direct || '', proxy: r.url || '' };
  tip.textContent = (r.episode ? ('第 ' + (r.ep + 1) + ' 集 · ' + r.episode) : '播放中');
  let mode = _mpMode;
  if(mode === 'direct' && !_mpSrc.direct) mode = 'proxy';
  if(mode === 'proxy' && !_mpSrc.proxy) mode = 'direct';
  try{
    await mountSource(mode);
  }catch(e){
    tip.textContent = '播放器初始化失败：' + e.message;
  }
}

function playAdj(dir){
  const next = _mpPlay.ep + dir;
  if(next < 0 || next > _mpPlay.total - 1) return;
  playMedia(_mpPlay.id, _mpPlay.line, next);
}

/* ---------------- 视频流 ---------------- */
async function showFeed(){
  view='feed';
  document.body.classList.add('feedmode');
  document.querySelector('.main').style.display='none';
  document.getElementById('profile').style.display='none';
  document.getElementById('pw').style.display='none';
  document.getElementById('admin').style.display='none';
  document.getElementById('media').classList.remove('on');
  document.getElementById('media').style.display='none';
  document.getElementById('feed').style.display='flex';
  clearInterval(timer);
  renderRooms();
  await loadFeed();
}

async function loadFeed(){
  if(LONGCATS.indexOf(feedCat)>=0){ return loadShelf(); }
  document.getElementById('shelf').classList.remove('on');
  document.getElementById('feedList').style.display='';
  const box=document.getElementById('feedList');
  const list=await api('/api/feed?limit=20'+(feedCat?('&cat='+feedCat):''));
  box.innerHTML='';
  if(!list.length){
    box.innerHTML='<div class="feed-empty">还没有视频，点右上角上传第一条</div>';
    return;
  }
  list.forEach(v=>{
    const d=document.createElement('div');
    d.className='feed-item';
    const poster=v.has_cover?` poster="/api/cover/${v.id}"`:'';
    d.dataset.vid=v.id;
    d.innerHTML=`<video src="/api/video/${v.id}"${poster} preload="metadata" playsinline loop muted></video>
      <div class="feed-meta">
        <div class="t">${esc(v.title||'无标题')}</div>
        <div class="a">${esc(v.username||'?')} · ${v.created_at.slice(0,16)}${v.duration?' · '+fmtDur(v.duration):''}</div>
      </div>
      <div class="feed-rail">
        <button class="rail-btn ${v.liked?'active':''}" data-a="likeVideo" data-v="${v.id}">${ICON.heart}<span>${fmtN(v.like_count)}</span></button>
        <button class="rail-btn" data-a="openComments" data-v="${v.id}">${ICON.chat}<span>${fmtN(v.comment_count)}</span></button>
        <button class="rail-btn ${v.favorited?'active':''}" data-a="favVideo" data-v="${v.id}">${ICON.star}<span>${fmtN(v.fav_count)}</span></button>
        <button class="rail-btn" data-a="shareVideo" data-v="${v.id}">${ICON.share}<span>${fmtN(v.shares)}</span></button>
      </div>`;
    const el=d.querySelector('video');
    el.addEventListener('click',()=>{
      el.muted=false;
      if(el.paused) el.play().catch(()=>{}); else el.pause();
    });
    el.addEventListener('dblclick',()=>{
      const hb=d.querySelector('.rail-btn');
      if(hb && !hb.classList.contains('active')) likeVideo(v.id,hb);
    });
    box.appendChild(d);
  });
  setupObserver();
  const want=new URLSearchParams(location.search).get('v');
  if(want){
    const t=document.querySelector('.feed-item[data-vid="'+want+'"]');
    if(t) setTimeout(()=>t.scrollIntoView({block:'start'}),120);
  }
}

function setupObserver(){
  if(feedObs) feedObs.disconnect();
  const vids=[...document.querySelectorAll('#feedList video')];
  feedObs=new IntersectionObserver(es=>{
    es.forEach(e=>{
      const v=e.target;
      if(e.isIntersecting) v.play().catch(()=>{});
      else v.pause();
    });
  },{threshold:0.6});
  vids.forEach(v=>feedObs.observe(v));
}

let upFile=null, feedCat='';
function uploadVideo(inp){
  const f=inp.files[0]; inp.value='';
  if(!f) return;
  if(f.size>100*1024*1024){
    alert('单个视频不能超过 100MB（当前 '+(f.size/1048576).toFixed(1)+'MB）'); return;
  }
  upFile=f;
  document.getElementById('upTitle').value='';
  document.getElementById('upFile').textContent=f.name+' · '+(f.size/1048576).toFixed(1)+' MB';
  const cat=document.getElementById('upCat');
  cat.onchange=()=>{
    document.getElementById('upLong').style.display =
      ['tv','movie','anime','other'].indexOf(cat.value)>=0 ? 'flex' : 'none';
  };
  document.getElementById('upLong').style.display =
    ['tv','movie','anime','other'].indexOf(cat.value)>=0 ? 'flex' : 'none';
  document.getElementById('upSheet').classList.add('on');
}
function closeUp(){
  document.getElementById('upSheet').classList.remove('on');
  upFile=null;
}
const UP_CHUNK=4*1024*1024;
function upKeyOf(f){ return 'up:'+f.name+':'+f.size+':'+f.lastModified; }
function upMeta(){
  const _s=document.getElementById('upSeries'), _e=document.getElementById('upEp'),
        _d=document.getElementById('upDesc');
  return {
    title:document.getElementById('upTitle').value.trim(),
    category:document.getElementById('upCat').value,
    series:_s?_s.value.trim():'',
    episode:_e?(_e.value||1):1,
    description:_d?_d.value.trim():''
  };
}
async function doUpload(){
  if(!upFile) return;
  const btn=document.getElementById('upBtn');
  const f=upFile, meta=upMeta();
  const chunks=Math.max(1,Math.ceil(f.size/UP_CHUNK));
  const key=upKeyOf(f);
  btn.disabled=true; btn.textContent='准备中…';
  try{
    let uid=null, start=0;
    const saved=localStorage.getItem(key);
    if(saved){
      try{
        const st=await api('/api/upload/status/'+encodeURIComponent(saved));
        if(st && st.received<chunks){ uid=saved; start=st.received; }
      }catch(e){ localStorage.removeItem(key); }
    }
    if(!uid){
      const init=new FormData();
      init.append('filename',f.name); init.append('size',f.size);
      init.append('chunks',chunks);
      Object.keys(meta).forEach(k=>init.append(k,meta[k]));
      const r=await api('/api/upload/init',{method:'POST',body:init});
      uid=r.uid; localStorage.setItem(key,uid);
    }
    for(let i=start;i<chunks;i++){
      const blob=f.slice(i*UP_CHUNK, Math.min(f.size,(i+1)*UP_CHUNK));
      const fd=new FormData();
      fd.append('uid',uid); fd.append('index',i); fd.append('file',blob,'part');
      let okd=false, last=null;
      for(let t=0;t<3 && !okd;t++){
        try{ await api('/api/upload/chunk',{method:'POST',body:fd}); okd=true; }
        catch(e){ last=e; await new Promise(r=>setTimeout(r,600*(t+1))); }
      }
      if(!okd) throw last || new Error('分片 '+i+' 上传失败');
      btn.textContent='上传中 '+Math.min(99,Math.round((i+1)/chunks*100))+'%'+
        (start?'（已续传 '+start+' 片）':'');
    }
    btn.textContent='收尾中…';
    const fin=new FormData(); fin.append('uid',uid);
    await api('/api/upload/finish',{method:'POST',body:fin});
    localStorage.removeItem(key);
    closeUp();
    await loadFeed();
  }catch(e){
    alert('上传中断：'+e.message+'\n已上传的分片已保留，再次点上传会从断点继续。');
  }
  btn.disabled=false; btn.textContent='开始上传';
}

const ICON={
  heart:'<svg viewBox="0 0 24 24"><path d="M12 20.6S3.8 15.1 3.8 9.5A4.6 4.6 0 0 1 12 6.3a4.6 4.6 0 0 1 8.2 3.2c0 5.6-8.2 11.1-8.2 11.1z"/></svg>',
  chat:'<svg viewBox="0 0 24 24"><path d="M21 11.8a8 8 0 0 1-8 8h-5l-4 3v-5.4a8 8 0 0 1 9-13.4 8 8 0 0 1 8 7.8z"/></svg>',
  star:'<svg viewBox="0 0 24 24"><path d="M6 3.6h12v16.8l-6-3.8-6 3.8z"/></svg>',
  share:'<svg viewBox="0 0 24 24"><path d="M12 3.5v12M7.5 8 12 3.5 16.5 8M5 14v6h14v-6"/></svg>'
};
const fmtN=n=>{n=n||0;return n>9999?(n/1000).toFixed(1)+'k':String(n)};

async function likeVideo(id,btn){
  try{
    const r=await api('/api/video/'+id+'/like',{method:'POST'});
    btn.classList.toggle('active',!!r.liked);
    btn.querySelector('span').textContent=fmtN(r.like_count);
  }catch(e){}
}
async function favVideo(id,btn){
  try{
    const r=await api('/api/video/'+id+'/favorite',{method:'POST'});
    btn.classList.toggle('active',!!r.favorited);
    btn.querySelector('span').textContent=fmtN(r.fav_count);
  }catch(e){}
}
async function shareVideo(id,btn){
  let url=location.origin+'/?v='+id, once='';
  try{
    const r=await api('/api/video/'+id+'/share',{method:'POST'});
    if(r.url){ url=r.url; once='（一次性，7 天有效）'; }
    btn.querySelector('span').textContent=fmtN(r.shares);
  }catch(e){}
  try{ await navigator.clipboard.writeText(url); }catch(e){ prompt('复制链接',url); }
  const t=document.createElement('div');
  t.textContent='链接已复制'+once;
  t.style.cssText='position:fixed;left:50%;top:50%;transform:translate(-50%,-50%);background:rgba(0,0,0,.78);color:#fff;padding:10px 18px;border-radius:999px;font-size:14px;z-index:99';
  document.body.appendChild(t); setTimeout(()=>t.remove(),1200);
}

let sheetVid=null;
async function openComments(id){
  sheetVid=id;
  document.getElementById('sheet').classList.add('on');
  await loadComments();
}
function closeSheet(){
  document.getElementById('sheet').classList.remove('on');
  sheetVid=null;
}
async function loadComments(){
  const box=document.getElementById('cmtList');
  box.innerHTML='<div class="hint" style="padding:10px 0">加载中…</div>';
  const list=await api('/api/video/'+sheetVid+'/comments');
  if(!list.length){ box.innerHTML='<div class="hint" style="padding:10px 0">还没有评论，来说第一句</div>'; return }
  box.innerHTML=list.map(c=>`<div class="cmt">
      <div class="ava sm">${(c.username||'?').slice(0,1)}</div>
      <div><div class="who">${esc(c.username||'?')}</div>
      <div class="body">${esc(c.body)}</div>
      <div class="t">${(c.created_at||'').slice(5,16)}</div></div>
    </div>`).join('');
}
async function postComment(){
  const inp=document.getElementById('cmtInput');
  const body=inp.value.trim(); if(!body) return;
  const fd=new FormData(); fd.append('body',body);
  try{
    await api('/api/video/'+sheetVid+'/comments',{method:'POST',body:fd});
    inp.value=''; await loadComments();
    const items=document.querySelectorAll('.feed-item');
    items.forEach(it=>{ if(it.dataset.vid==String(sheetVid)){ const b=it.querySelectorAll('.rail-btn')[1]; if(b) b.querySelector('span').textContent=String(parseInt(b.querySelector('span').textContent||'0')+1); } });
  }catch(e){ alert(e.message) }
}

/* ---------- 长视频 ---------- */
const LONGCATS=['tv','movie','anime','other'];
let curVid=null, lastSave=0;

async function loadShelf(){
  document.getElementById('feedList').style.display='none';
  const sh=document.getElementById('shelf');
  sh.classList.add('on');
  const list=await api('/api/shelf?cat='+feedCat);
  if(!list.length){
    sh.innerHTML='<div style="grid-column:1/-1;color:#8888aa;text-align:center;padding:60px 0;font-size:14px">这个分区还没有内容</div>';
    return;
  }
  sh.innerHTML=list.map(v=>`
    <div class="vcard" data-a="openVideo" data-v="${v.id}">
      <div class="vcover" ${v.has_cover?`style="background-image:url('/api/cover/${v.id}')"`:''}>
        ${v.duration?`<span class="vdur">${fmtDur(v.duration)}</span>`:''}
      </div>
      <div class="vbody">
        <div class="vtitle">${esc(v.series||v.title||'未命名')}</div>
        <div class="vmeta"><span>${esc(v.username||'')}</span>${v.count>1?`<span>共 ${v.count} 集</span>`:''}</div>
      </div>
    </div>`).join('');
}

async function openVideo(id){
  const d=await api('/api/video_info/'+id);
  curVid=id; lastSave=0;
  document.getElementById('dTitle').textContent=d.series||d.title||'播放';
  document.getElementById('dName').textContent=d.title||'未命名';
  document.getElementById('dMeta').textContent=[
    d.series?('《'+d.series+'》'):'', d.episodes.length>1?('第'+d.episode+'集'):'',
    d.duration?fmtDur(d.duration):''
  ].filter(Boolean).join(' · ');
  document.getElementById('dDesc').textContent=d.desc||'';
  const v=document.getElementById('dVid');
  v.src='/api/video/'+id;
  v.onloadedmetadata=()=>{
    if(d.progress>3 && v.duration && d.progress<v.duration-5) v.currentTime=d.progress;
  };
  document.getElementById('dEps').innerHTML = d.episodes.length>1
    ? d.episodes.map(e=>`<button class="${e.id===id?'on':''}" data-a="openVideo" data-v="${e.id}">第${e.episode}集</button>`).join('')
    : '';
  document.getElementById('detail').classList.add('on');
  v.play().catch(()=>{});
}

function closeDetail(){
  const v=document.getElementById('dVid');
  try{ v.pause(); v.removeAttribute('src'); v.load(); }catch(e){}
  document.getElementById('detail').classList.remove('on');
  curVid=null;
}

document.getElementById('dVid').addEventListener('timeupdate',e=>{
  const t=e.target.currentTime;
  if(!curVid || Math.abs(t-lastSave)<5) return;
  lastSave=t;
  const fd=new FormData(); fd.append('video_id',curVid); fd.append('seconds',t);
  api('/api/progress',{method:'POST',body:fd}).catch(()=>{});
});

const fmtDur=s=>{s=Math.round(s||0);return Math.floor(s/60)+':'+String(s%60).padStart(2,'0')};
async function doChangePw(){
  const o=document.getElementById('pwOld').value;
  const n=document.getElementById('pwNew').value;
  const n2=document.getElementById('pwNew2').value;
  const err=document.getElementById('pwErr');
  err.style.color='#ff7a7a'; err.textContent='';
  if(n!==n2){ err.textContent='两次输入的新密码不一致'; return; }
  const fd=new FormData(); fd.append('old',o); fd.append('new',n);
  try{
    await api('/api/password',{method:'POST',body:fd});
    err.style.color='#8f8'; err.textContent='已修改，下次用新密码登录';
  }catch(e){ err.textContent=e.message }
}

async function showAdmin(){
  document.querySelector('.main').style.display='none';
  const el=document.getElementById('admin'); el.style.display='block';
  const [users,stats,invites]=await Promise.all([
    api('/api/admin/users'),api('/api/admin/stats'),api('/api/admin/invites')]);
  adminUsers=users;
  el.innerHTML=`<h2>概览</h2>
    <table><tr><th>用户</th><th>消息</th><th>文件</th><th>占用</th><th>在线会话</th></tr>
    <tr><td>${stats.users}</td><td>${stats.messages}</td><td>${stats.files}</td>
    <td>${fmt(stats.storage)}</td><td>${stats.sessions}</td></tr></table>
    <div id="permBox"></div>
    <h2>邀请码</h2>
    <p class="hint">生成后发给朋友，一个码只能用一次。</p>
    <button class="btn primary" data-a="genInvite">生成邀请码</button>
    <div id="inviteOut"></div>
    <table>${invites.map(i=>`<tr><td><code>${i.code}</code></td>
      <td>${i.used_name?'已被 '+i.used_name+' 使用':'未使用'}</td>
      <td>${i.created_at}</td></tr>`).join('')||'<tr><td>暂无</td></tr>'}</table>
    <h2>用户</h2>
    <table><tr><th>UID</th><th>用户名</th><th>资料</th><th>角色</th><th>状态</th><th>注册时间</th><th></th></tr>
    ${users.map(u=>`<tr><td><code>${u.uid||'-'}</code></td><td>${esc(u.username)}</td>
      <td>${gt(u.gender)}${u.tags?' · '+esc(u.tags):''}</td>
      <td>${u.is_admin?'<span class="badge">管理员</span>':'成员'}</td>
      <td>${u.disabled?'<span class="badge off">已停用</span>':'正常'}</td>
      <td>${u.created_at}</td>
      <td>${u.is_admin?'':`<button class="btn ghost" data-a="editPerms" data-v="${u.id}">权限</button>
        <button class="btn ghost" data-a="purgeUser" data-v="${u.id}" data-n="${esc(u.username)}">清号</button>
        <button class="btn ghost" data-a="toggleUser" data-v="${u.id}">${u.disabled?'启用':'停用'}</button>`}</td>
    </tr>`).join('')}</table>
    <h2>小洛接口</h2>
    <p class="hint">用下面这条命令，小洛就能往这个站发消息或文件。</p>
    <pre class="code">TOKEN=$(cat &lt;项目目录&gt;/webapp/data/bot_token.txt)
curl -X POST http://127.0.0.1:8100/api/bot/send \\
  -H "X-Bot-Token: $TOKEN" -H "Content-Type: application/json" \\
  -d '{"room":"xiaoluo","text":"在吗","file_path":"&lt;文件绝对路径&gt;/file.tar.gz"}'</pre>`;
}

let adminUsers=[];
function editPerms(id){
  const u=adminUsers.find(x=>x.id===id); if(!u) return;
  const on=v=>v?'checked':'';
  const box=document.getElementById('permBox');
  box.innerHTML=`<div style="border:1px solid var(--line-soft);background:#fff;border-radius:17px;padding:18px;margin-bottom:18px">
    <h3 style="font-size:15px;margin-bottom:14px">${esc(u.username)} · UID ${u.uid||'-'}</h3>
    <div style="display:flex;gap:22px;flex-wrap:wrap;margin-bottom:14px">
      <label style="display:flex;gap:7px;align-items:center;font-size:14px"><input type="checkbox" id="pf" ${on(u.perm_file)} style="width:auto"> 可发文件</label>
      <label style="display:flex;gap:7px;align-items:center;font-size:14px"><input type="checkbox" id="pv" ${on(u.perm_video)} style="width:auto"> 可发视频</label>
      <label style="display:flex;gap:7px;align-items:center;font-size:14px"><input type="checkbox" id="pvv" ${on(u.perm_vv)} style="width:auto"> 可看视频</label>
    </div>
    <div style="display:flex;gap:14px;flex-wrap:wrap;margin-bottom:16px">
      <div style="flex:1;min-width:150px"><label class="hint">下载限速 KB/s（0=不限）</label>
        <input id="rdl" type="number" min="0" value="${u.rate_dl||0}"></div>
      <div style="flex:1;min-width:150px"><label class="hint">上传限速 KB/s（0=不限）</label>
        <input id="rul" type="number" min="0" value="${u.rate_ul||0}"></div>
    </div>
    <div class="actions">
      <button class="btn primary" data-a="savePerms" data-v="${u.id}">保存</button>
      <button class="btn" data-a="clearPerm">取消</button>
    </div>
  </div>`;
  box.scrollIntoView({behavior:'smooth',block:'nearest'});
}

async function savePerms(id){
  const fd=new FormData();
  fd.append('user_id',id);
  fd.append('perm_file',document.getElementById('pf').checked?1:0);
  fd.append('perm_video',document.getElementById('pv').checked?1:0);
  fd.append('perm_vv',document.getElementById('pvv').checked?1:0);
  fd.append('rate_dl',document.getElementById('rdl').value||0);
  fd.append('rate_ul',document.getElementById('rul').value||0);
  try{ await api('/api/admin/perms',{method:'POST',body:fd}); showAdmin(); }
  catch(e){ alert(e.message) }
}

async function purgeUser(id,name){
  if(!confirm('清除「'+name+'」的账号？\n\n他的聊天记录和评论会保留，昵称变成「已注销用户」。')) return;
  const fd=new FormData(); fd.append('user_id',id);
  try{
    const r=await api('/api/admin/purge_user',{method:'POST',body:fd});
    alert('已清除，昵称改为：'+r.username); showAdmin();
  }catch(e){ alert(e.message) }
}

async function genInvite(){
  const r=await api('/api/admin/invite',{method:'POST'});
  document.getElementById('inviteOut').innerHTML=
    `<pre class="code">${r.code}</pre>`;
}
async function toggleUser(id){
  const fd=new FormData(); fd.append('user_id',id);
  await api('/api/admin/toggle',{method:'POST',body:fd}); showAdmin();
}

function toggleMenu(e){ if(e) e.stopPropagation();
  const m=document.getElementById('navMenu');
  m.style.display = (m.style.display==='block') ? 'none' : 'block';
}
function closeMenu(){ const m=document.getElementById('navMenu'); if(m) m.style.display='none'; }
document.addEventListener('click', closeMenu);

const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmt=n=>n>1048576?(n/1048576).toFixed(1)+'MB':(n/1024).toFixed(0)+'KB';
const gt=g=>({0:'保密',1:'男',2:'女'}[g]||'保密');

document.getElementById('tabLogin').onclick=()=>{tabLogin.classList.add('on');tabReg.classList.remove('on');
  loginForm.style.display='block';regForm.style.display='none';authErr.textContent=''};
document.getElementById('tabReg').onclick=()=>{tabReg.classList.add('on');tabLogin.classList.remove('on');
  regForm.style.display='block';loginForm.style.display='none';authErr.textContent=''};
document.getElementById('input').addEventListener('input',e=>{
  e.target.style.height='auto';
  e.target.style.height=Math.min(e.target.scrollHeight,140)+'px';
});
document.getElementById('input').addEventListener('keydown',e=>{
  if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();send()}});
document.getElementById('lp').addEventListener('keydown',e=>{if(e.key==='Enter')doLogin()});
document.querySelectorAll('#feedCats .cat').forEach(b=>{
  b.onclick=()=>{
    feedCat=b.dataset.cat;
    document.querySelectorAll('#feedCats .cat').forEach(x=>x.classList.toggle('on',x===b));
    loadFeed();
  };
});

// ---------------------------------------------------------------- 全局搜索
let _srT = null, _srSeq = 0, _srData = [];
function openSearch(){
  document.getElementById('searchWrap').classList.add('on');
  const i = document.getElementById('searchInput');
  i.value = '';
  document.getElementById('searchList').innerHTML = '';
  setTimeout(()=>i.focus(), 60);
}
function closeSearch(){
  document.getElementById('searchWrap').classList.remove('on');
  document.getElementById('searchInput').blur();
}
function onSearchInput(){
  clearTimeout(_srT);
  const q = document.getElementById('searchInput').value.trim();
  const box = document.getElementById('searchList');
  if(!q){ box.innerHTML = ''; return; }
  _srT = setTimeout(()=>runSearch(q), 220);
}
async function runSearch(q){
  const seq = ++_srSeq;
  let d;
  try { d = await api('/api/search?q=' + encodeURIComponent(q)); }
  catch(e){ return; }
  if(seq !== _srSeq) return;
  _srData = d.results || [];
  renderSearch(d);
}
function renderSearch(d){
  const box = document.getElementById('searchList');
  if(!_srData.length){
    box.innerHTML = '<div class="sr-empty">没有找到「' + esc(d.q) + '」</div>';
    return;
  }
  box.innerHTML = _srData.map((x, i)=>{
    const tag = x.type === 'video' ? '视频' : (x.type === 'comment' ? '评论' : '消息');
    const who = x.type === 'video' ? (x.who || '') : (x.who || x.title || '');
    const tail = x.type === 'video'
      ? (x.series ? x.series + (x.episode ? ' 第' + x.episode + '集' : '') : (x.category || ''))
      : (x.at || '');
    const body = x.type === 'video' ? (x.title || '') : (x.text || '');
    return '<div class="sr-item" data-a="openResult" data-v="' + i + '">' +
      '<div class="sr-head"><span>' + tag + (who ? ' · ' + esc(who) : '') + '</span>' +
      '<span>' + esc(tail) + '</span></div>' +
      '<div class="sr-text">' + esc(body) + '</div></div>';
  }).join('');
}
function openResult(i){
  const x = _srData[i];
  if(!x) return;
  closeSearch();
  if(x.type === 'msg'){ selectRoom(x.room || 'lobby'); }
  else if(x.type === 'video'){ openVideo(x.id); }
  else if(x.type === 'comment'){ openVideo(x.vid); setTimeout(()=>openComments(x.vid), 700); }
}

boot();


/* 背景视差：只在有鼠标且不要求减少动效的设备上跑，手机不动 */
(function(){
  var el=document.querySelector('.aurora');
  if(!el) return;
  var fine=window.matchMedia('(hover:hover) and (pointer:fine)').matches;
  var calm=window.matchMedia('(prefers-reduced-motion:reduce)').matches;
  if(!fine||calm) return;
  var tx=0,ty=0,cx=0,cy=0,raf=0;
  function loop(){
    cx+=(tx-cx)*0.07; cy+=(ty-cy)*0.07;
    el.style.setProperty('--px',cx.toFixed(3));
    el.style.setProperty('--py',cy.toFixed(3));
    raf=(Math.abs(tx-cx)>0.002||Math.abs(ty-cy)>0.002)?requestAnimationFrame(loop):0;
  }
  function kick(){ if(!raf) raf=requestAnimationFrame(loop); }
  window.addEventListener('pointermove',function(e){
    tx=e.clientX/window.innerWidth-0.5;
    ty=e.clientY/window.innerHeight-0.5;
    kick();
  },{passive:true});
})();

/* ---------------- CSP：事件委托 ---------------- */
const ACT = {
  toggleSrc: toggleMpSrc,
  playMedia: (el) => { const [id, line, ep] = (el.dataset.v || '').split('|'); playMedia(id, +line, +ep); },
  closePlayer: () => closePlayer(),
  playAdj: (el) => playAdj(+el.dataset.v || 0),
  pickLine: (el) => {
    const i = +el.dataset.v || 0;
    const cur = document.querySelector('#mdlg [data-a="closeMedia"]');
    const id = (document.querySelector('#mFollowBtn') || {}).dataset?.mid;
    if(id) playMedia(id, i, 0);
  },
  doLogout:()=>doLogout(), backToChat:()=>backToChat(),
  toggleMenu:(el,v,e)=>toggleMenu(e),
  showPw:(el)=>showPw(), showProfile:(el)=>showProfile(), showAdmin:(el)=>showAdmin(),
  send:()=>send(), postComment:()=>postComment(), openSearch:()=>openSearch(),
  genInvite:()=>genInvite(), doUpload:()=>doUpload(), doSaveProfile:()=>doSaveProfile(),
  doReg:()=>doReg(), doLogin:()=>doLogin(), doChangePw:()=>doChangePw(),
  closeUp:()=>closeUp(), closeSheet:()=>closeSheet(), closeSearch:()=>closeSearch(),
  closeMedia:()=>closeMedia(), closeDetail:()=>closeDetail(),
  clickId:(el,v)=>document.getElementById(v).click(),
  clearPerm:()=>{ const b=document.getElementById('permBox'); if(b) b.innerHTML=''; },
  mediaEnter:(el)=>{ mediaQ=el.value.trim(); loadMedia(); },
  selectRoom:(el,v)=>selectRoom(v),
  openResult:(el,v)=>openResult(v),
  toggleUser:(el,v)=>toggleUser(Number(v)),
  savePerms:(el,v)=>savePerms(Number(v)),
  editPerms:(el,v)=>editPerms(Number(v)),
  purgeUser:(el,v)=>purgeUser(Number(v), el.dataset.n),
  openVideo:(el,v)=>openVideo(Number(v)),
  openComments:(el,v)=>openComments(Number(v)),
  likeVideo:(el,v)=>likeVideo(Number(v),el),
  favVideo:(el,v)=>favVideo(Number(v),el),
  shareVideo:(el,v)=>shareVideo(Number(v),el),
  onSearchInput:()=>onSearchInput(),
  uploadVideo:(el)=>uploadVideo(el), pickFile:(el)=>pickFile(el),
  pickAvatar:(el)=>pickAvatar(el)
};
function _act(el, e){
  if(el.dataset.self==='1' && e && e.target!==el) return;
  const fn=ACT[el.dataset.a];
  if(fn) fn(el, el.dataset.v, e);
}
document.addEventListener('click', e=>{
  const el=e.target.closest && e.target.closest('[data-a]');
  if(!el) return;
  _act(el, e);
  if(el.dataset.cm==='1') closeMenu();
});
document.addEventListener('keydown', e=>{
  const el=e.target.closest && e.target.closest('[data-k]');
  if(el && e.key===el.dataset.k) _act(el, e);
});
document.addEventListener('input', e=>{
  const el=e.target.closest && e.target.closest('[data-i]');
  if(!el) return;
  const fn=ACT[el.dataset.i];
  if(fn) fn(el, el.value, e);
});
document.addEventListener('change', e=>{
  const el=e.target.closest && e.target.closest('[data-c]');
  if(!el) return;
  const fn=ACT[el.dataset.c];
  if(fn) fn(el, el.value, e);
});

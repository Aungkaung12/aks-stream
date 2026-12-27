'use strict';
/* AKS STREAM — vanilla JS + Firebase compat v10 */
const OWNER_UID = 'kTcW3psTxAbiovhTIfdSVI7XR8Q2';
const firebaseConfig = {
  apiKey: 'AIzaSyCKmNtkGGQIUzl4COzNUFxKErtex92iepE',
  authDomain: 'aks-stream.firebaseapp.com',
  projectId: 'aks-stream',
  storageBucket: 'aks-stream.firebasestorage.app',
  messagingSenderId: '30295023246',
  appId: '1:30295023246:web:fb37cb51193a60c866f3df',
  measurementId: 'G-33L6BFT4TP'
};
firebase.initializeApp(firebaseConfig);
const auth = firebase.auth();
const db = firebase.firestore();
const FV = firebase.firestore.FieldValue;

const PLANS = [
  {id:'vip1_1m',tier:'vip1',label:'VIP1 · 1 လ',months:1,price:10000},
  {id:'vip1_2m',tier:'vip1',label:'VIP1 · 2 လ',months:2,price:12000},
  {id:'vip1_5m',tier:'vip1',label:'VIP1 · 5 လ',months:5,price:15000},
  {id:'vip1_1y',tier:'vip1',label:'VIP1 · 1 နှစ်',months:12,price:18000},
  {id:'vip1_life',tier:'vip1',label:'VIP1 · Lifetime',months:0,price:20000},
  {id:'vip2_1m',tier:'vip2',label:'VIP2 · 1 လ',months:1,price:10000},
  {id:'vip2_2m',tier:'vip2',label:'VIP2 · 2 လ',months:2,price:12000},
  {id:'vip2_5m',tier:'vip2',label:'VIP2 · 5 လ',months:5,price:15000},
  {id:'vip2_1y',tier:'vip2',label:'VIP2 · 1 နှစ်',months:12,price:18000},
  {id:'vip2_life',tier:'vip2',label:'VIP2 · Lifetime',months:0,price:20000},
  {id:'both_life',tier:'both',label:'VIP1+VIP2 · Lifetime',months:0,price:40000}
];
const LIFETIME = 4102444800000; // 2100-01-01
const DEFAULT_SETTINGS = {kpayNumber:'',kpayName:'',waveNumber:'',waveName:'',adImage:'',adLink:'',adText:'',backendUrl:'',showPurchasePopup:true,spotlightIds:[]};
const SAMPLE = [
  {id:'sample1',sample:true,title:'SAMPLE — နဂါးဘုရင် ပြန်လည်မွေးဖွား',desc:'SAMPLE data — Owner Panel မှ အစစ်ထည့်ပါ။ 3D Donghua နမူနာ။',poster:'',category:'3d',tier:'vip1',spotlight:true,freeLimit:2,views:9820,createdAt:Date.now()-864e5,episodes:[1,2,3,4,5,6].map((n,i)=>({id:'s1e'+n,title:'အပိုင်း '+n,direct1:'',tier:i<2?'free':'vip1',order:i}))},
  {id:'sample2',sample:true,title:'SAMPLE — ကောင်းကင်ဓား 2D',desc:'SAMPLE data — 2D Donghua နမူနာ။',poster:'',category:'2d',tier:'free',spotlight:true,freeLimit:10,views:7540,createdAt:Date.now()-1728e5,episodes:[1,2,3,4].map((n,i)=>({id:'s2e'+n,title:'အပိုင်း '+n,direct1:'',tier:'free',order:i}))},
  {id:'sample3',sample:true,title:'SAMPLE — AI Anime: Neon Samurai',desc:'SAMPLE data — AI Anime နမူနာ။',poster:'',category:'ai',tier:'vip2',spotlight:true,freeLimit:1,views:12300,createdAt:Date.now()-432e5,episodes:[1,2,3,4,5].map((n,i)=>({id:'s3e'+n,title:'EP '+n,direct1:'',tier:i<1?'free':'vip2',order:i}))}
];

let settings = {...DEFAULT_SETTINGS};
let allSeries = [];
let usingSample = false;
let currentUser = null;      // firebase user
let userDoc = null;          // users/{uid}
let homeMode = 'donghua';
let currentSeries = null;
let currentEpIndex = 0;
let playerSource = 'direct1';  // device-uploaded parts only
let playerRatio = 'auto';
let spotIndex = 0, spotTimer = null;
let authMode = 'login';
let checkoutPlan = null, checkoutMethod = 'kpay', receiptBase64 = '';
let myDeviceToken = localStorage.getItem('aks_device_token') || '';
let deviceLockArmed = false, deviceLockUnsub = null;
let offlineUnlocked = false;
let deferredInstall = null;
let currentView = 'home';

const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmtMMK = n => Number(n).toLocaleString('en-US') + ' Ks';
const fmtDate = ms => !ms ? '—' : (ms >= LIFETIME - 864e5 ? 'Lifetime ♾' : new Date(ms).toLocaleDateString('en-GB'));
const isOwner = () => !!currentUser && currentUser.uid === OWNER_UID;
const lsGet = (k, d) => { try { const v = JSON.parse(localStorage.getItem(k)); return v ?? d; } catch { return d; } };
const lsSet = (k, v) => localStorage.setItem(k, JSON.stringify(v));


function toast(msg, ms = 3200) {
  const t = $('toast'); t.textContent = msg; t.classList.remove('hidden');
  clearTimeout(t._h); t._h = setTimeout(() => t.classList.add('hidden'), ms);
}
function closeModal(id) { $(id).classList.add('hidden'); }
function openModal(id) { $(id).classList.remove('hidden'); }
document.querySelectorAll('.modal').forEach(m => m.addEventListener('click', e => { if (e.target === m) m.classList.add('hidden'); }));

/* ---------- Navigation ---------- */
function go(view) {
  currentView = view;
  if (view === 'owner' || view === 'player') dismissPopup();
  document.querySelectorAll('.view').forEach(v => v.classList.remove('active'));
  $('view-' + view).classList.add('active');
  document.querySelectorAll('#bottomNav button').forEach(b => b.classList.toggle('active', b.dataset.nav === view));
  window.scrollTo({top:0});
  if (view !== 'player') stopPlayerMedia();
  if (view === 'saved') renderSaved();
  if (view === 'history') renderHistory();
  if (view === 'vip') renderVip();
  if (view === 'offline') renderOffline();
  if (view === 'ai') renderAI();
  if (view === 'owner') { if (!isOwner()) { go('home'); return; } ownerTab(ownerCurrentTab); }
}
function toggleSearch() { $('searchBar').classList.toggle('hidden'); if (!$('searchBar').classList.contains('hidden')) $('searchInput').focus(); }
function setHomeMode(m) {
  homeMode = m;
  const t2 = $('togDonghua2'); if (t2) t2.classList.toggle('active', m === 'donghua');
  $('togAI').classList.toggle('active', m === 'ai');
  const sw = $('aiSwitch'); if (sw) sw.classList.toggle('on', m === 'ai');
  renderHome();
}
function toggleAiSwitch(el) {
  const on = !el.classList.contains('on');
  el.classList.toggle('on', on);
  if (on) go('ai'); else { setHomeMode('donghua'); go('home'); }
}
function toggleTheme() {
  const dark = document.body.classList.toggle('light');
  localStorage.setItem('aks_theme', dark ? 'light' : 'dark');
  toast(dark ? '🌙 Theme ပြောင်းပြီးပြီ' : '✨ Neon Theme');
}
function enterApp() { sessionStorage.setItem('aks_entered','1'); $('splash').classList.add('gone'); }
function setDlServer(n, silent) {
  localStorage.setItem('aks_dl_server', String(n));
  document.querySelectorAll('#dlServers .chip').forEach(c => c.classList.toggle('active', Number(c.dataset.server) === n));
  if (!silent) toast('🖥 Download Server ' + n + ' ရွေးပြီးပြီ');
}
function pickQuick(n) {
  pickClear();
  let added = 0;
  document.querySelectorAll('#pickerList .pick-ep').forEach(btn => {
    if (added >= n || pickerSelection.size >= 200) return;
    const [sid, epid] = btn.dataset.key.split('|');
    const s = allSeries.find(x=>x.id===sid);
    const idx = (s?.episodes||[]).findIndex(e=>e.id===epid);
    if (!s || idx < 0 || !canWatch(s, s.episodes[idx], idx)) return;
    pickerSelection.add(btn.dataset.key); btn.classList.add('on'); added++;
  });
  updatePickCount();
  toast('⬇ ' + added + ' ပိုင်း ရွေးပြီးပြီ');
}
function pickClear() {
  pickerSelection = new Set();
  document.querySelectorAll('#pickerList .pick-ep.on').forEach(b => b.classList.remove('on'));
  updatePickCount();
}
async function installApp() {
  if (!deferredInstall) { toast('Chrome Menu ⋮ → Install app ကို နှိပ်ပါ'); return; }
  deferredInstall.prompt();
  await deferredInstall.userChoice.catch(()=>{});
  deferredInstall = null;
  $('installBtn').classList.add('hidden');
  const b = $('installBanner'); if (b) b.classList.add('hidden');
}
function dismissInstall() {
  localStorage.setItem('aks_install_dismissed', '1');
  const b = $('installBanner'); if (b) b.classList.add('hidden');
}

/* ---------- VIP logic ---------- */
function hasVip(tier) {
  if (isOwner()) return true;
  if (!userDoc) return false;
  const now = Date.now();
  if (tier === 'vip1') return (userDoc.vip1Until || 0) > now;
  if (tier === 'vip2') return (userDoc.vip2Until || 0) > now;
  return true;
}
function epTierOf(series, ep, idx) {
  if (idx < (series.freeLimit || 0)) return 'free';
  return ep.tier || series.tier || 'free';
}
function canWatch(series, ep, idx) {
  const t = epTierOf(series, ep, idx);
  if (t === 'free') return true;
  return hasVip(t); // vip1 user cannot watch vip2 and vice versa; both = all
}
function tierBadge(t) {
  if (t === 'vip1') return '<span class="badge">VIP1</span>';
  if (t === 'vip2') return '<span class="badge">VIP2</span>';
  return '<span class="badge free">FREE</span>';
}

/* ---------- Data listeners ---------- */
function listenSettings() {
  db.collection('settings').doc('app').onSnapshot(snap => {
    settings = {...DEFAULT_SETTINGS, ...(snap.exists ? snap.data() : {})};
    renderAd(); renderHome(); maybePurchasePopup();
  }, err => { console.warn('settings', err); renderAd(); });
}
function listenSeries() {
  db.collection('series').onSnapshot(snap => {
    const rows = snap.docs.map(d => ({id:d.id, ...d.data()}));
    rows.forEach(s => { s.episodes = (s.episodes || []).slice().sort((a,b)=>(a.order||0)-(b.order||0)); });
    if (rows.length) { allSeries = rows; usingSample = false; }
    else { allSeries = SAMPLE; usingSample = true; }
    renderHome(); renderAI();
    if (currentSeries) { const fresh = allSeries.find(s => s.id === currentSeries.id); if (fresh) currentSeries = fresh; }
  }, err => { console.warn('series', err); allSeries = SAMPLE; usingSample = true; renderHome(); renderAI(); });
}
function renderAd() {
  const el = $('adBanner');
  if (!settings.adImage && !settings.adText) { el.classList.add('hidden'); el.innerHTML=''; return; }
  el.classList.remove('hidden');
  el.innerHTML = settings.adImage ? `<img src="${esc(settings.adImage)}" alt="ad">` : `<div class="ad-text">${esc(settings.adText)}</div>`;
  el.onclick = () => { if (settings.adLink) window.open(settings.adLink, '_blank', 'noopener'); };
}

/* ---------- Home rendering ---------- */
function posterCard(s, rank) {
  const img = s.poster ? `<img loading="lazy" src="${esc(s.poster)}" alt="">` : `<div class="poster-fallback">AKS</div>`;
  const eps = (s.episodes||[]).length;
  const rankHtml = rank ? `<span class="rank-badge">${rank <= 3 ? '👑 ' : ''}#${rank}</span>` : '';
  return `<div class="poster-card" onclick="openSeries('${esc(s.id)}')">
    <div class="poster-wrap">${img}${tierBadge(s.tier)}${rankHtml}${s.sample ? '<span class="badge sample">SAMPLE</span>' : ''}
      <span class="badge ongoing">ONGOING</span>
      <div class="ep-label">▶ အပိုင်း 1–${eps || '—'}</div></div>
    <div class="poster-info"><div class="poster-title">${esc(s.title)}</div>
    <div class="poster-meta">${esc((s.category||'').toUpperCase())} · ${eps} EP · 👁 ${(s.views||0).toLocaleString()}</div></div></div>`;
}
function filteredHome() {
  const q = ($('searchInput').value || '').trim().toLowerCase();
  let rows = allSeries.filter(s => homeMode === 'ai' ? s.category === 'ai' : (s.category === '2d' || s.category === '3d'));
  if (q) rows = allSeries.filter(s => (s.title||'').toLowerCase().includes(q));
  return rows;
}
function renderHome() {
  if (!$('homeGrid')) return;
  const rows = filteredHome();
  // Spotlight: settings.spotlightIds first, else spotlight flag, else top views
  let spots = [];
  if (Array.isArray(settings.spotlightIds) && settings.spotlightIds.length)
    spots = settings.spotlightIds.map(id => allSeries.find(s => s.id === id)).filter(Boolean);
  if (!spots.length) spots = rows.filter(s => s.spotlight);
  if (!spots.length) spots = rows.slice().sort((a,b)=>(b.views||0)-(a.views||0)).slice(0,5);
  renderSpotlight(spots.slice(0,8));
  const weekAgo = Date.now() - 7*864e5;
  const weekly = rows.filter(s => (s.createdAt || 0) >= weekAgo).sort((a,b)=>(b.createdAt||0)-(a.createdAt||0));
  $('weeklyRow').innerHTML = (weekly.length ? weekly : rows.slice(0,10)).map(s=>posterCard(s)).join('') || '<div class="empty">မရှိသေးပါ</div>';
  const top = rows.slice().sort((a,b)=>(b.views||0)-(a.views||0)).slice(0,20);
  $('topGrid').innerHTML = top.map((s,i)=>posterCard(s,i+1)).join('') || '<div class="empty">မရှိသေးပါ</div>';
  $('homeGrid').innerHTML = rows.map(s=>posterCard(s)).join('') || '<div class="empty">မရှိသေးပါ</div>';
  $('allCount').textContent = rows.length + ' ခု' + (usingSample ? ' · SAMPLE' : '');
}
function renderSpotlight(spots) {
  const el = $('spotlight');
  clearInterval(spotTimer);
  if (!spots.length) { el.innerHTML = '<div class="empty">Spotlight မရှိသေးပါ</div>'; return; }
  if (spotIndex >= spots.length) spotIndex = 0;
  const draw = () => {
    const s = spots[spotIndex];
    const eps = (s.episodes||[]).length;
    el.innerHTML = `<div class="spot-slide" onclick="openSeries('${esc(s.id)}')">
      ${s.poster ? `<img class="spot-poster" src="${esc(s.poster)}" alt="">` : '<div class="spot-fallback">AKS</div>'}
      <div class="spot-info">
        <div class="spot-pills"><span class="pill">🔥 SPOTLIGHT</span><span class="pill cyan">ONGOING</span><span class="pill ghost">အပိုင်း 1–${eps || '—'}</span></div>
        <h2>${esc(s.title)}</h2><p>${esc(s.desc||'')}</p>
        <button class="btn btn-gold btn-sm" style="margin-top:12px">▶ ယခုကြည့်မည်</button>
      </div></div>
      <div class="spot-dots">${spots.map((_,i)=>`<i class="${i===spotIndex?'on':''}"></i>`).join('')}</div>`;
  };
  draw();
  if (spots.length > 1) spotTimer = setInterval(() => { spotIndex = (spotIndex+1) % spots.length; draw(); }, 5000);
}
function renderAI() {
  const rows = allSeries.filter(s => s.category === 'ai');
  const spot = $('aiSpotlight');
  if (spot) {
    const s = rows.slice().sort((a,b)=>(b.views||0)-(a.views||0))[0];
    spot.innerHTML = s ? `<div id="spotlight" style="margin-bottom:14px"><div class="spot-slide" onclick="openSeries('${esc(s.id)}')">
      ${s.poster ? `<img class="spot-poster" src="${esc(s.poster)}" alt="">` : '<div class="spot-fallback">AI</div>'}
      <div class="spot-info"><div class="spot-pills"><span class="pill">🤖 AI SPOTLIGHT</span><span class="pill cyan">● LIVE AIRING</span></div>
      <h2>${esc(s.title)}</h2><p>${esc(s.desc||'')}</p>
      <button class="btn btn-gold btn-sm" style="margin-top:12px">▶ ယခုကြည့်မည်</button></div></div></div>` : '';
  }
  $('aiGrid').innerHTML = rows.map(s=>posterCard(s)).join('') || '<div class="empty">AI Anime မရှိသေးပါ</div>';
}

/* ---------- Floating recent-purchase popup ---------- */
let popupShownAt = 0, popupShowTimer = null, popupHideTimer = null;
function popupBlocked() {
  return currentView === 'owner' || currentView === 'player' || isOwner();
}
function maybePurchasePopup() {
  const el = $('purchasePopup');
  const userOff = localStorage.getItem('aks_popup_off') === '1';
  if (settings.showPurchasePopup === false || userOff || popupBlocked()) { el.classList.add('hidden'); return; }
  if (Date.now() - popupShownAt < 90000) return; // infrequent
  const names = ['Aung***','Thiri***','Kyaw***','May***','Zaw***','Nyein***','Htet***'];
  const plans = ['VIP1 Lifetime','VIP2 1 လ','VIP1 5 လ','VIP1+VIP2 Lifetime','VIP2 Lifetime'];
  const mins = 2 + Math.floor(Math.random()*40);
  clearTimeout(popupShowTimer);
  popupShowTimer = setTimeout(() => {
    if (settings.showPurchasePopup === false || localStorage.getItem('aks_popup_off') === '1' || popupBlocked()) return;
    popupShownAt = Date.now();
    el.innerHTML = `👑 <b>${names[Math.floor(Math.random()*names.length)]}</b> က ${plans[Math.floor(Math.random()*plans.length)]} ဝယ်ခဲ့သည် · ${mins} မိနစ်က
      <button class="pp-x" onclick="dismissPopup()">✕</button>
      <div><a href="#" onclick="event.preventDefault();localStorage.setItem('aks_popup_off','1');dismissPopup()" style="color:#9a958a;font-size:11px">ထပ်မပြပါနှင့်</a></div>`;
    el.classList.remove('hidden');
    clearTimeout(popupHideTimer);
    popupHideTimer = setTimeout(dismissPopup, 6000);
  }, 12000 + Math.random()*20000);
}
function dismissPopup() {
  clearTimeout(popupShowTimer); clearTimeout(popupHideTimer);
  const el = $('purchasePopup'); if (el) el.classList.add('hidden');
}

/* ---------- Auth: username + password only ---------- */
function sanitizeUsername(u) { return String(u||'').trim().toLowerCase().replace(/[^a-z0-9._-]/g,''); }
function openAuth() {
  $('authWho').textContent = currentUser ? ('ဝင်ထားသူ: ' + (userDoc?.username || currentUser.email)) : '';
  $('logoutBtn').classList.toggle('hidden', !currentUser);
  openModal('authModal');
}
function authTab(m) {
  authMode = m;
  $('tabLogin').classList.toggle('active', m==='login');
  $('tabRegister').classList.toggle('active', m==='register');
  $('authSubmit').textContent = m==='login' ? 'ဝင်ရန်' : 'အကောင့်ဖွင့်ရန်';
  $('authErr').textContent = '';
}
async function submitAuth() {
  const username = sanitizeUsername($('authUser').value);
  const pass = $('authPass').value;
  const err = $('authErr'); err.textContent = '';
  if (username.length < 3) { err.textContent = 'Username အနည်းဆုံး 3 လုံး (a-z 0-9 . _ -)'; return; }
  if (pass.length < 6) { err.textContent = 'Password အနည်းဆုံး 6 လုံး ဖြစ်ရမည်'; return; }
  const email = username + '@aksstream.app';
  $('authSubmit').disabled = true;
  try {
    if (authMode === 'register') {
      const nameRef = db.collection('usernames').doc(username);
      const existing = await nameRef.get();
      if (existing.exists) { err.textContent = 'ဒီ Username သုံးပြီးသားပါ။ တခြားရွေးပါ။'; return; }
      const cred = await auth.createUserWithEmailAndPassword(email, pass);
      await nameRef.set({uid: cred.user.uid, createdAt: Date.now()});
      await db.collection('users').doc(cred.user.uid).set({
        username, vip1Until: 0, vip2Until: 0, activeDeviceToken: '', createdAt: Date.now()
      }, {merge:true});
      toast('အကောင့် ဖွင့်ပြီးပါပြီ 🎉');
    } else {
      await auth.signInWithEmailAndPassword(email, pass);
      toast('ကြိုဆိုပါတယ် 👋');
    }
    closeModal('authModal');
  } catch (e) {
    err.textContent = authErrorText(e);
  } finally { $('authSubmit').disabled = false; }
}
function authErrorText(e) {
  const c = e?.code || '';
  if (c.includes('wrong-password') || c.includes('invalid-credential') || c.includes('user-not-found')) return 'Username / Password မှားနေပါတယ်';
  if (c.includes('email-already-in-use')) return 'ဒီ Username သုံးပြီးသားပါ';
  if (c.includes('weak-password')) return 'Password အနည်းဆုံး 6 လုံး';
  if (c.includes('too-many-requests')) return 'ခဏစောင့်ပြီး ပြန်ကြိုးစားပါ';
  if (c.includes('network')) return 'အင်တာနက် စစ်ပါ';
  return e?.message || 'အမှားဖြစ်သွားပါတယ်';
}
async function logout() { await auth.signOut(); closeModal('authModal'); toast('Logout ပြီးပါပြီ'); }

/* Single-device lock: fresh token per login, watch own user doc */
async function armDeviceLock(user) {
  deviceLockArmed = false;
  if (deviceLockUnsub) { deviceLockUnsub(); deviceLockUnsub = null; }
  myDeviceToken = (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random().toString(16).slice(2));
  localStorage.setItem('aks_device_token', myDeviceToken);
  const ref = db.collection('users').doc(user.uid);
  try { await ref.set({activeDeviceToken: myDeviceToken}, {merge:true}); } catch(e) { console.warn(e); }
  // Arm only after our own write settles, so we never self-trigger.
  setTimeout(() => { deviceLockArmed = true; }, 1500);
  deviceLockUnsub = ref.onSnapshot(snap => {
    const d = snap.exists ? snap.data() : null;
    userDoc = d;
    updateAuthUI(); renderVip();
    if (!deviceLockArmed || !d) return;
    if (d.activeDeviceToken && d.activeDeviceToken !== myDeviceToken) {
      deviceLockArmed = false;
      alert('ဒီအကောင့်ကို တခြားဖုန်းမှာ ဝင်လိုက်ပါပြီ။ လုံခြုံရေးအတွက် Logout လုပ်ပါမည်။');
      auth.signOut();
    }
  }, err => console.warn('user doc', err));
}
function updateAuthUI() {
  $('authBtn').textContent = currentUser ? (userDoc?.username || 'Account') : 'ဝင်ရန်';
  $('ownerBtn').classList.toggle('hidden', !isOwner());
  listenPendingOrders();
}
let _ordersUnsub = null;
function listenPendingOrders() {
  if (!isOwner() || _ordersUnsub) return;
  _ordersUnsub = db.collection('orders').where('status','==','pending')
    .onSnapshot(snap => {
      const badge = $('ordersBadge');
      if (badge) {
        badge.textContent = snap.size;
        badge.classList.toggle('hidden', snap.size === 0);
      }
      if (snap.size > 0 && currentView === 'owner' && ownerCurrentTab === 'orders') ownerOrders();
    }, err => console.warn('orders badge', err));
}
auth.onAuthStateChanged(async user => {
  currentUser = user;
  if (user) {
    // Ensure user doc exists (e.g. owner / pre-created accounts)
    const ref = db.collection('users').doc(user.uid);
    try {
      const snap = await ref.get();
      if (!snap.exists) {
        const uname = (user.email || '').split('@')[0] || 'user';
        await ref.set({username: uname, vip1Until:0, vip2Until:0, activeDeviceToken:'', createdAt:Date.now()}, {merge:true});
      }
    } catch(e) { console.warn(e); }
    await armDeviceLock(user);
  } else {
    userDoc = null; deviceLockArmed = false;
    if (deviceLockUnsub) { deviceLockUnsub(); deviceLockUnsub = null; }
  }
  updateAuthUI(); renderVip(); renderHome();
});

/* ---------- Saved & History (localStorage) ---------- */
const getSaved = () => lsGet('aks_saved', []);
function isSaved(id) { return getSaved().includes(id); }
function toggleSaved(id) {
  let s = getSaved();
  s = s.includes(id) ? s.filter(x => x !== id) : [...s, id];
  lsSet('aks_saved', s);
  toast(s.includes(id) ? '☆ Saved ထည့်ပြီးပြီ' : 'Saved မှ ဖယ်ပြီးပြီ');
  if (currentSeries?.id === id) openSeries(id, true);
  renderSaved();
}
function renderSaved() {
  const rows = getSaved().map(id => allSeries.find(s => s.id === id)).filter(Boolean);
  $('savedGrid').innerHTML = rows.map(s=>posterCard(s)).join('');
  $('savedEmpty').classList.toggle('hidden', rows.length > 0);
}
const getHistory = () => lsGet('aks_history', []);
function pushHistory(series, ep, idx, pos) {
  let h = getHistory().filter(x => !(x.seriesId === series.id && x.epId === ep.id));
  h.unshift({seriesId: series.id, epId: ep.id, epIndex: idx, title: series.title, epTitle: ep.title, poster: series.poster || '', pos: pos || 0, at: Date.now()});
  lsSet('aks_history', h.slice(0, 100));
}
function updateHistoryPos(seriesId, epId, pos) {
  const h = getHistory(); const it = h.find(x => x.seriesId === seriesId && x.epId === epId);
  if (it) { it.pos = pos; it.at = Date.now(); lsSet('aks_history', h); }
}
function renderHistory() {
  const h = getHistory();
  $('historyEmpty').classList.toggle('hidden', h.length > 0);
  $('historyList').innerHTML = h.map(x => `<div class="list-item" onclick="resumeFromHistory('${esc(x.seriesId)}',${x.epIndex||0})">
    ${x.poster ? `<img src="${esc(x.poster)}" alt="">` : '<div class="poster-fallback" style="width:52px;height:70px;border-radius:10px;font-size:14px">AKS</div>'}
    <div style="flex:1"><b>${esc(x.title)}</b><div class="muted">${esc(x.epTitle||'')} · ${new Date(x.at).toLocaleString('en-GB')}</div>
    ${x.pos ? `<div class="muted">▶ ${Math.floor(x.pos/60)}:${String(Math.floor(x.pos%60)).padStart(2,'0')} မှ ဆက်ကြည့်ရန်</div>` : ''}</div>
    <span style="color:var(--gold);font-size:22px">▶</span></div>`).join('');
}
function clearHistory() { lsSet('aks_history', []); renderHistory(); toast('History ရှင်းပြီးပြီ'); }
function resumeFromHistory(seriesId, epIndex) {
  const s = allSeries.find(x => x.id === seriesId);
  if (!s) { toast('ဒီဇာတ်ကား မရှိတော့ပါ'); return; }
  openSeries(seriesId); playEpisode(epIndex || 0);
}

/* ---------- Series detail ---------- */
function openSeries(id, keepView) {
  const s = allSeries.find(x => x.id === id);
  if (!s) return;
  currentSeries = s;
  if (!s.sample) db.collection('series').doc(id).update({views: FV.increment(1)}).catch(()=>{});
  const eps = s.episodes || [];
  $('detailWrap').innerHTML = `
    <button class="btn btn-ghost btn-sm" onclick="go('home')">← နောက်သို့</button>
    <div class="detail-hero" style="margin-top:14px">
      ${s.poster ? `<img src="${esc(s.poster)}" alt="">` : '<div class="poster-fallback">AKS</div>'}
      <div style="flex:1">
        <h1 style="margin:0 0 6px;font-size:22px">${esc(s.title)} ${s.sample ? '<span class="badge sample" style="position:static">SAMPLE</span>' : ''}</h1>
        <div class="muted">${esc((s.category||'').toUpperCase())} · ${eps.length} EP · 👁 ${(s.views||0).toLocaleString()} · Free အပိုင်း ${s.freeLimit||0} ပိုင်း</div>
        <p style="font-size:14px;line-height:1.6">${esc(s.desc||'')}</p>
        <div class="row gap" style="flex-wrap:wrap">
          <button class="btn btn-gold" onclick="playEpisode(0)">▶ အပိုင်း ၁ ကြည့်ရန်</button>
          <button class="btn btn-ghost" onclick="toggleSaved('${esc(s.id)}')">${isSaved(s.id) ? '★ Saved' : '☆ Saved'}</button>
        </div>
      </div>
    </div>
    <div class="sec-head"><h2>အပိုင်းများ</h2><span>${eps.length} EP</span></div>
    <div class="ep-grid">${eps.map((ep,i) => {
      const t = epTierOf(s, ep, i); const ok = canWatch(s, ep, i);
      return `<button class="ep-btn ${ok?'':'locked'}" onclick="playEpisode(${i})">${ok?'▶':'🔒'} ${esc(ep.title||('EP '+(i+1)))}
        <span class="ep-tier ${t==='free'?'ep-free':''}">${t==='free'?'FREE':t.toUpperCase()}</span></button>`;
    }).join('') || '<div class="empty">Episode မရှိသေးပါ</div>'}</div>`;
  if (!keepView) go('detail'); else { document.querySelectorAll('.view').forEach(v=>v.classList.remove('active')); $('view-detail').classList.add('active'); }
}

/* ---------- Player ---------- */
let offlineBlobUrl = null;
function stopPlayerMedia() {
  const v = $('playerVideo'); if (v) { try { v.pause(); } catch {} }
  const f = $('playerFrame'); if (f) f.src = 'about:blank';
  if (offlineBlobUrl) { URL.revokeObjectURL(offlineBlobUrl); offlineBlobUrl = null; }
}
function lockedScreen(series, ep, idx) {
  const t = epTierOf(series, ep, idx);
  $('playerWrap').innerHTML = `<button class="btn btn-ghost btn-sm" onclick="openSeries('${esc(series.id)}')">← ${esc(series.title)}</button>
    <div class="card gold-border center" style="margin-top:16px;padding:36px 20px">
      <div style="font-size:52px">🔒</div>
      <h2>${esc(ep.title||'')} — ${t.toUpperCase()} သီးသန့်</h2>
      <p class="muted">${currentUser ? 'ဒီအပိုင်းကြည့်ရန် ' + t.toUpperCase() + ' လိုအပ်ပါတယ်။ VIP1 နှင့် VIP2 သီးခြားစီဖြစ်ပါတယ်။' : 'အရင် Login ဝင်ပြီး VIP ဝယ်ပါ။'}</p>
      ${currentUser ? `<button class="btn btn-gold" onclick="go('vip')">👑 VIP Hub သို့ — Upgrade</button>`
                    : `<button class="btn btn-gold" onclick="openAuth()">ဝင်ရန် / အကောင့်ဖွင့်ရန်</button>`}
    </div>`;
  go('player');
}
function playEpisode(idx, source) {
  const s = currentSeries; if (!s) return;
  const eps = s.episodes || [];
  if (idx < 0 || idx >= eps.length) { toast(idx < 0 ? 'ပထမအပိုင်းပါ' : 'နောက်ဆုံးအပိုင်းပါ'); return; }
  const ep = eps[idx];
  if (!canWatch(s, ep, idx)) { currentEpIndex = idx; lockedScreen(s, ep, idx); return; }
  currentEpIndex = idx;
  playerSource = 'direct1';
  pushHistory(s, ep, idx, (getHistory().find(x=>x.seriesId===s.id&&x.epId===ep.id)?.pos) || 0);
  renderPlayer();
  go('player');
}
function renderPlayer() {
  const s = currentSeries, ep = (s.episodes || [])[currentEpIndex];
  if (!ep) return;
  const hist = getHistory().find(x => x.seriesId === s.id && x.epId === ep.id);
  const resumePos = hist?.pos || 0;
  let media = '';
  const src = ep.direct1 || ep.direct2 || '';
  if (src) {
    media = `<video id="playerVideo" src="${esc(src)}" controls playsinline preload="auto"></video>
      <div id="bufferIndicator" class="buffer-indicator hidden">⏳ Buffer လုပ်နေတယ်…</div>`;
  } else if (ep.embed) {
    media = `<div class="empty" style="padding:48px 20px;text-align:center">
           <div style="font-size:44px">📱</div>
           <p>ဒီကားကို Device ကနေ ပြန်တင်ပေးပါ</p>
         </div>`;
  } else {
    media = `<div class="empty" style="padding:60px 16px">ဒီအပိုင်းအတွက် Video မတင်ရသေးပါ${s.sample ? ' (SAMPLE)' : ''}</div>`;
  }
  $('playerWrap').innerHTML = `
    <button class="btn btn-ghost btn-sm" onclick="openSeries('${esc(s.id)}')">← ${esc(s.title)}</button>
    <h2 style="margin:12px 0 4px">${esc(ep.title||('EP '+(currentEpIndex+1)))}</h2>
    <div class="muted" style="margin-bottom:12px">${esc(s.title)} · အပိုင်း ${currentEpIndex+1}/${(s.episodes||[]).length}</div>
    <div class="player-shell" id="playerShell">
      <div class="player-media ${playerRatio==='9:16'?'ratio916':''}" id="playerMedia" ${playerRatio==='16:9'?'style="aspect-ratio:16/9"':''}>${media}</div>
      <div class="controls">
        ${['auto','16:9','9:16'].map(r=>`<button class="chip ${playerRatio===r?'active':''}" onclick="setRatio('${r}')">${r==='auto'?'Auto':r}</button>`).join('')}
        ${[1,1.25,1.5,1.75,2].map(r=>`<button class="chip" data-speed="${r}" onclick="setSpeed(${r})">${r}x</button>`).join('')}
        <button class="chip" onclick="toggleCinema()">🌙 Cinema</button>
        <button class="chip" onclick="screenLock()">🔒 Lock</button>
        <button class="chip" onclick="goFullscreen()">⛶ Fullscreen</button>
      </div>
    </div>
    <div class="row gap" style="margin-top:14px">
      <button class="btn btn-ghost flex1" onclick="playEpisode(${currentEpIndex-1})">⏮ အရင်အပိုင်း</button>
      <button class="btn btn-gold flex1" onclick="playEpisode(${currentEpIndex+1})">နောက်အပိုင်း ⏭</button>
    </div>
    <div class="sec-head"><h2>အပိုင်းများ</h2></div>
    <div class="ep-grid">${(s.episodes||[]).map((e,i)=>{
      const ok = canWatch(s,e,i);
      return `<button class="ep-btn ${i===currentEpIndex?'':''}" style="${i===currentEpIndex?'border-color:var(--gold);color:var(--gold2)':''}" onclick="playEpisode(${i})">${ok?'▶':'🔒'} ${esc(e.title||('EP '+(i+1)))}</button>`;
    }).join('')}</div>`;
  const v = $('playerVideo');
  if (v) {
    v.addEventListener('loadedmetadata', () => { if (resumePos > 5 && resumePos < v.duration - 5) { v.currentTime = resumePos; toast('▶ ဆက်ကြည့်နေသည်'); } });
    let lastSave = 0;
    v.addEventListener('timeupdate', () => {
      if (Date.now() - lastSave > 5000) { lastSave = Date.now(); updateHistoryPos(s.id, ep.id, Math.floor(v.currentTime)); }
    });
    v.addEventListener('pause', () => updateHistoryPos(s.id, ep.id, Math.floor(v.currentTime)));
    v.addEventListener('ended', () => { updateHistoryPos(s.id, ep.id, 0); playEpisode(currentEpIndex + 1); });
    // Buffering: show indicator; if stalled >8s, reload at same position
    // (host range-request hiccups often clear on a fresh connection).
    let stallTimer = null, stallRetries = 0;
    const bufEl = $('bufferIndicator');
    const clearStall = () => { if (stallTimer) { clearTimeout(stallTimer); stallTimer = null; }
      if (bufEl) bufEl.classList.add('hidden'); };
    const onStall = () => {
      if (v.paused || v.ended) return;
      if (bufEl) bufEl.classList.remove('hidden');
      if (stallTimer) return;
      stallTimer = setTimeout(() => {
        stallTimer = null;
        if (v.paused || v.ended || stallRetries >= 3) return;
        stallRetries += 1;
        const pos = v.currentTime, rate = v.playbackRate;
        toast('⏳ လိုင်း ပြန်ချိတ်နေတယ်…');
        v.addEventListener('loadedmetadata', function once() {
          v.removeEventListener('loadedmetadata', once);
          try { v.currentTime = pos; } catch {}
          v.playbackRate = rate;
          v.play().catch(()=>{});
        });
        v.load();
      }, 8000);
    };
    v.addEventListener('waiting', onStall);
    v.addEventListener('stalled', onStall);
    v.addEventListener('playing', () => { stallRetries = 0; clearStall(); });
    v.addEventListener('canplay', clearStall);
    v.addEventListener('pause', clearStall);
  }
}
function setRatio(r) { playerRatio = r; renderPlayer(); }
function setSpeed(r) {
  const v = $('playerVideo');
  document.querySelectorAll('[data-speed]').forEach(b => b.classList.toggle('active', Number(b.dataset.speed) === r));
  if (v) v.playbackRate = r; else toast('Speed သည် Video အတွက်သာ');
}
function toggleCinema() { $('playerShell')?.classList.toggle('cinema'); }
function goFullscreen() {
  const el = $('playerMedia');
  if (el?.requestFullscreen) el.requestFullscreen().catch(()=>toast('Fullscreen မရပါ'));
}
function screenLock() {
  const d = document.createElement('div');
  d.className = 'screen-lock';
  d.innerHTML = '<button class="btn btn-gold" style="font-size:17px;padding:16px 28px">🔓 Unlock — နှိပ်ပါ</button>';
  d.querySelector('button').onclick = () => d.remove();
  document.body.appendChild(d);
  toast('Screen Lock ချထားသည်');
}

/* ---------- Offline vault: IndexedDB + PIN + queue ---------- */
function idbOpen() {
  return new Promise((res, rej) => {
    const r = indexedDB.open('aks-stream-offline', 1);
    r.onupgradeneeded = () => { r.result.createObjectStore('videos', {keyPath:'key'}); };
    r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error);
  });
}
async function idbPut(rec) { const dbx = await idbOpen(); return new Promise((res,rej)=>{ const tx=dbx.transaction('videos','readwrite'); tx.objectStore('videos').put(rec); tx.oncomplete=res; tx.onerror=()=>rej(tx.error); }); }
async function idbGet(key) { const dbx = await idbOpen(); return new Promise((res,rej)=>{ const rq=dbx.transaction('videos').objectStore('videos').get(key); rq.onsuccess=()=>res(rq.result); rq.onerror=()=>rej(rq.error); }); }
async function idbAll() { const dbx = await idbOpen(); return new Promise((res,rej)=>{ const rq=dbx.transaction('videos').objectStore('videos').getAll(); rq.onsuccess=()=>res(rq.result||[]); rq.onerror=()=>rej(rq.error); }); }
async function idbDel(key) { const dbx = await idbOpen(); return new Promise((res,rej)=>{ const tx=dbx.transaction('videos','readwrite'); tx.objectStore('videos').delete(key); tx.oncomplete=res; tx.onerror=()=>rej(tx.error); }); }
async function sha256(text) {
  const buf = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
  return [...new Uint8Array(buf)].map(b=>b.toString(16).padStart(2,'0')).join('');
}
async function setOfflinePin() {
  const pin = prompt('Offline PIN အသစ် (4-8 လုံး ဂဏန်း)');
  if (!pin) return;
  if (!/^\d{4,8}$/.test(pin)) { toast('PIN သည် ဂဏန်း 4-8 လုံး ဖြစ်ရမည်'); return; }
  localStorage.setItem('aks_offline_pin', await sha256(pin));
  offlineUnlocked = true; renderOffline(); toast('PIN သတ်မှတ်ပြီးပြီ 🔐');
}
function lockOffline() { offlineUnlocked = false; renderOffline(); }
async function verifyOfflinePin() {
  const stored = localStorage.getItem('aks_offline_pin');
  if (!stored) { await setOfflinePin(); return; }
  const pin = $('pinInput').value;
  if (await sha256(pin) === stored) { offlineUnlocked = true; renderOffline(); }
  else toast('PIN မှားနေပါတယ်');
}
const getQueue = () => lsGet('aks_dl_queue', []);
const setQueue = q => lsSet('aks_dl_queue', q);
let activeDownloads = 0;
const dlProgress = {}; // key -> {pct, loaded, total}
async function renderOffline() {
  const hasPin = !!localStorage.getItem('aks_offline_pin');
  $('offlineLock').innerHTML = offlineUnlocked ? '' : `<div class="card gold-border center" style="padding:32px 20px">
      <div style="font-size:46px">🔐</div><h2>Offline Vault</h2>
      ${hasPin ? `<input id="pinInput" type="password" inputmode="numeric" placeholder="PIN ထည့်ပါ" style="text-align:center;max-width:240px;margin:10px auto;display:block">
        <button class="btn btn-gold" onclick="verifyOfflinePin()">Unlock</button>`
      : `<p class="muted">ပထမဆုံး PIN သတ်မှတ်ပါ</p><button class="btn btn-gold" onclick="setOfflinePin()">PIN သတ်မှတ်ရန်</button>`}
    </div>`;
  $('offlineBody').classList.toggle('hidden', !offlineUnlocked);
  if (!offlineUnlocked) return;
  // storage estimate + persist
  let storageHtml = 'Storage: —';
  try {
    if (navigator.storage?.persist) await navigator.storage.persist();
    if (navigator.storage?.estimate) {
      const e = await navigator.storage.estimate();
      const used = ((e.usage||0)/1048576).toFixed(1), quota = ((e.quota||0)/1073741824).toFixed(2);
      const pct = e.quota ? Math.min(100, (e.usage/e.quota)*100) : 0;
      storageHtml = `💾 သုံးထားသည် <b>${used} MB</b> / ${quota} GB<div class="progress"><i style="width:${pct}%"></i></div>`;
    }
  } catch {}
  $('storageCard').innerHTML = storageHtml;
  renderQueue();
  const items = await idbAll().catch(()=>[]);
  $('offlineCount').textContent = items.length + ' ခု';
  $('offlineList').innerHTML = items.sort((a,b)=>b.savedAt-a.savedAt).map(it => `<div class="list-item">
      ${it.poster ? `<img src="${esc(it.poster)}" alt="">` : '<div class="poster-fallback" style="width:52px;height:70px;border-radius:10px;font-size:14px">AKS</div>'}
      <div style="flex:1"><b>${esc(it.seriesTitle)}</b><div class="muted">${esc(it.epTitle)} · ${((it.size||0)/1048576).toFixed(1)} MB</div></div>
      <button class="btn btn-gold btn-sm" onclick="playOffline('${esc(it.key)}')">▶</button>
      <button class="btn btn-danger btn-sm" onclick="deleteOffline('${esc(it.key)}')">🗑</button></div>`).join('')
    || '<div class="empty">Download ထားတာ မရှိသေးပါ</div>';
}
function renderQueue() {
  const q = getQueue();
  $('queueCount').textContent = q.length ? q.length + ' ခု' : '';
  $('queueList').innerHTML = q.map(it => {
    const p = dlProgress[it.key];
    return `<div class="list-item"><div style="flex:1"><b>${esc(it.seriesTitle)}</b>
      <div class="muted">${esc(it.epTitle)} · ${it.status}${p ? ' · ' + p.pct + '%' : ''}</div>
      <div class="progress"><i style="width:${p ? p.pct : 0}%"></i></div></div>
      ${it.status==='failed'?`<button class="btn btn-gold btn-sm" onclick="retryQueue('${esc(it.key)}')">↻ Retry</button>`:''}
      <button class="btn btn-ghost btn-sm" onclick="removeFromQueue('${esc(it.key)}')">✕</button></div>`;
  }).join('') || '<div class="muted" style="padding:4px 2px">Queue ဗလာပါ</div>';
}
function retryQueue(key) { setQueue(getQueue().map(x=>x.key===key?{...x,status:'waiting'}:x)); renderQueue(); pumpQueue(); }
function removeFromQueue(key) { setQueue(getQueue().filter(x=>x.key!==key)); renderQueue(); }
let pickerSelection = new Set();
function openOfflinePicker() {
  pickerSelection = new Set();
  const withDirect = allSeries.filter(s => (s.episodes||[]).some(ep => ep.direct1 || ep.direct2));
  $('pickerList').innerHTML = withDirect.map(s => `<div class="pick-series"><h3>${esc(s.title)}</h3><div class="pick-eps">
    ${(s.episodes||[]).map((ep,i)=> (ep.direct1||ep.direct2)
      ? `<button class="pick-ep" data-key="${esc(s.id)}|${esc(ep.id)}" onclick="togglePick(this,'${esc(s.id)}',${i})">${esc(ep.title||('EP '+(i+1)))}</button>` : '').join('')}
    </div></div>`).join('') || '<div class="empty">Video ရှိသော episode မရှိသေးပါ</div>';
  updatePickCount(); openModal('pickerModal');
}
function togglePick(btn, seriesId, epIndex) {
  const s = allSeries.find(x=>x.id===seriesId); const ep = s.episodes[epIndex];
  const key = seriesId + '|' + ep.id;
  if (pickerSelection.has(key)) { pickerSelection.delete(key); btn.classList.remove('on'); }
  else {
    if (pickerSelection.size >= 200) { toast('အများဆုံး 200 ခုသာ'); return; }
    if (!canWatch(s, ep, epIndex)) { toast('🔒 VIP လိုအပ်ပါတယ်'); return; }
    pickerSelection.add(key); btn.classList.add('on');
  }
  updatePickCount();
}
function updatePickCount() { $('pickCount').textContent = 'ရွေးထား: ' + pickerSelection.size + ' / 200'; }
function confirmPicker() {
  if (!pickerSelection.size) { toast('Episode ရွေးပါ'); return; }
  const q = getQueue(); const existing = new Set(q.map(x=>x.key));
  pickerSelection.forEach(key => {
    if (existing.has(key)) return;
    const [seriesId, epId] = key.split('|');
    const s = allSeries.find(x=>x.id===seriesId); const ep = (s?.episodes||[]).find(e=>e.id===epId);
    if (!s || !ep) return;
    q.push({key, seriesId, epId, seriesTitle:s.title, epTitle:ep.title||'', poster:s.poster||'', url:ep.direct1||ep.direct2, status:'waiting'});
  });
  setQueue(q.slice(0, 200));
  closeModal('pickerModal'); renderQueue(); pumpQueue();
  toast('Download queue ထည့်ပြီးပြီ ⬇');
}
function pumpQueue() {
  while (activeDownloads < 2) {
    const q = getQueue();
    const next = q.find(x => x.status === 'waiting');
    if (!next) break;
    next.status = 'downloading'; setQueue(q); renderQueue();
    activeDownloads++;
    downloadOne(next).finally(() => { activeDownloads--; pumpQueue(); if (offlineUnlocked) renderOffline(); });
  }
}
async function downloadOne(item) {
  try {
    const res = await fetch(item.url);
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const total = Number(res.headers.get('content-length')) || 0;
    const reader = res.body.getReader(); const chunks = []; let loaded = 0;
    for (;;) {
      const {done, value} = await reader.read();
      if (done) break;
      chunks.push(value); loaded += value.length;
      dlProgress[item.key] = {loaded, total, pct: total ? Math.round(loaded/total*100) : 0};
      renderQueue();
    }
    const blob = new Blob(chunks, {type: res.headers.get('content-type') || 'video/mp4'});
    await idbPut({key:item.key, seriesId:item.seriesId, epId:item.epId, seriesTitle:item.seriesTitle, epTitle:item.epTitle, poster:item.poster, blob, size:blob.size, savedAt:Date.now()});
    setQueue(getQueue().filter(x=>x.key!==item.key));
    delete dlProgress[item.key];
    toast('✅ Download ပြီးပြီ: ' + item.epTitle);
  } catch (e) {
    const q = getQueue(); const it = q.find(x=>x.key===item.key);
    if (it) { it.status = 'failed'; setQueue(q); }
    delete dlProgress[item.key];
    toast('Download မအောင်မြင်ပါ: ' + item.epTitle);
  }
}
async function playOffline(key) {
  const it = await idbGet(key);
  if (!it?.blob) { toast('ဖိုင် မတွေ့ပါ'); return; }
  stopPlayerMedia();
  offlineBlobUrl = URL.createObjectURL(it.blob);
  $('playerWrap').innerHTML = `<button class="btn btn-ghost btn-sm" onclick="go('offline')">← Offline Vault</button>
    <h2 style="margin:12px 0">${esc(it.seriesTitle)} — ${esc(it.epTitle)}</h2>
    <div class="player-shell"><div class="player-media"><video id="playerVideo" src="${offlineBlobUrl}" controls playsinline autoplay></video></div>
    <div class="controls">${[1,1.25,1.5,1.75,2].map(r=>`<button class="chip" data-speed="${r}" onclick="setSpeed(${r})">${r}x</button>`).join('')}
    <button class="chip" onclick="goFullscreen()">⛶ Fullscreen</button></div></div>`;
  go('player');
}
async function deleteOffline(key) {
  if (!confirm('ဒီ download ကို ဖျက်မလား?')) return;
  await idbDel(key); renderOffline(); toast('ဖျက်ပြီးပြီ');
}

/* ---------- VIP Hub & Checkout ---------- */
function vipStatusHtml() {
  if (!currentUser) return `<b>👑 VIP အခြေအနေ</b><p class="muted">Login ဝင်ပြီးမှ VIP ဝယ်နိုင်ပါတယ်။</p><button class="btn btn-gold" onclick="openAuth()">ဝင်ရန်</button>`;
  const now = Date.now();
  const v1 = (userDoc?.vip1Until||0) > now, v2 = (userDoc?.vip2Until||0) > now;
  return `<b>👑 ${esc(userDoc?.username||'')} — VIP အခြေအနေ</b>
    <div class="copy-row"><span>VIP1</span><b style="color:${v1?'#5fd598':'#9a958a'}">${v1 ? 'Active · ' + fmtDate(userDoc.vip1Until) : 'မရှိသေးပါ'}</b></div>
    <div class="copy-row"><span>VIP2</span><b style="color:${v2?'#5fd598':'#9a958a'}">${v2 ? 'Active · ' + fmtDate(userDoc.vip2Until) : 'မရှိသေးပါ'}</b></div>`;
}
function renderVip() {
  if (!$('plansWrap')) return;
  $('myVipStatus').innerHTML = vipStatusHtml();
  const group = (title, plans) => `<div class="sec-head"><h2>${title}</h2></div><div class="plan-grid">
    ${plans.map(p=>`<div class="plan-card" onclick="openCheckout('${p.id}')">
      <div class="plan-name">${esc(p.label)}</div><div class="plan-price">${fmtMMK(p.price)}</div>
      <button class="btn btn-gold btn-sm" style="margin-top:10px">ဝယ်ရန်</button></div>`).join('')}</div>`;
  $('plansWrap').innerHTML =
    group('👑 VIP1', PLANS.filter(p=>p.tier==='vip1')) +
    group('👑 VIP2', PLANS.filter(p=>p.tier==='vip2')) +
    group('💎 VIP1 + VIP2', PLANS.filter(p=>p.tier==='both'));
}
function openCheckout(planId) {
  if (!currentUser) { toast('အရင် Login ဝင်ပါ'); openAuth(); return; }
  checkoutPlan = PLANS.find(p=>p.id===planId);
  receiptBase64 = ''; $('coPreview').classList.add('hidden'); $('coReceipt').value=''; $('coSender').value=''; $('coErr').textContent='';
  $('coTitle').textContent = checkoutPlan.label + ' — ' + fmtMMK(checkoutPlan.price);
  coMethod(checkoutMethod);
  openModal('checkoutModal');
}
function coMethod(m) {
  checkoutMethod = m;
  $('coKpay').classList.toggle('active', m==='kpay');
  $('coWave').classList.toggle('active', m==='wave');
  const number = m==='kpay' ? settings.kpayNumber : settings.waveNumber;
  const name = m==='kpay' ? settings.kpayName : settings.waveName;
  $('coPayInfo').innerHTML = `
    <div class="copy-row"><span>${m==='kpay'?'KPay':'Wave'} နံပါတ်</span><span><b>${esc(number||'— မသတ်မှတ်ရသေးပါ')}</b>
      ${number?`<button class="chip" onclick="copyText('${esc(number)}')">Copy</button>`:''}</span></div>
    <div class="copy-row"><span>အမည်</span><span><b>${esc(name||'—')}</b>
      ${name?`<button class="chip" onclick="copyText('${esc(name)}')">Copy</button>`:''}</span></div>
    <div class="copy-row"><span>ပမာဏ</span><b style="color:var(--gold2)">${checkoutPlan?fmtMMK(checkoutPlan.price):''}</b></div>`;
}
async function copyText(t) {
  try { await navigator.clipboard.writeText(t); toast('Copy ပြီးပြီ 📋'); }
  catch { prompt('Copy ယူပါ:', t); }
}
function compressImage(file, maxPx = 1200) {
  return new Promise((resolve, reject) => {
    const img = new Image(); const url = URL.createObjectURL(file);
    img.onload = () => {
      const scale = Math.min(1, maxPx / Math.max(img.width, img.height));
      const c = document.createElement('canvas');
      c.width = Math.round(img.width*scale); c.height = Math.round(img.height*scale);
      c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
      URL.revokeObjectURL(url);
      resolve(c.toDataURL('image/jpeg', 0.82));
    };
    img.onerror = reject; img.src = url;
  });
}
async function previewReceipt(ev) {
  const f = ev.target.files?.[0]; if (!f) return;
  try {
    receiptBase64 = await compressImage(f, 1200);
    $('coPreview').src = receiptBase64; $('coPreview').classList.remove('hidden');
  } catch { $('coErr').textContent = 'ပုံ ဖတ်မရပါ'; }
}
async function submitCheckout() {
  const senderName = $('coSender').value.trim();
  const err = $('coErr'); err.textContent = '';
  if (!senderName) { err.textContent = 'ငွေလွှဲသူ အမည် ထည့်ပါ'; return; }
  if (!receiptBase64) { err.textContent = 'Receipt ပုံ တင်ပါ'; return; }
  const payload = {uid: currentUser.uid, username: userDoc?.username || '', plan: checkoutPlan.id,
    method: checkoutMethod, senderName, receiptBase64};
  $('coSubmit').disabled = true;
  $('coSubmit').innerHTML = '⏳ ပြေစာ ရပြီ၊ စစ်နေတယ်...';
  err.textContent = '⏳ ပြေစာ ရပြီ၊ စစ်နေတယ်... (Server နိုးဖို့ ၁ မိနစ်လောက် ကြာနိုင်တယ်)';
  let orderCreated = false;
  try {
    // 1) Always create the pending order in Firestore FIRST so the
    // receipt is never lost even if the backend is asleep/slow.
    const orderRef = await db.collection('orders').add(
      {...payload, price: checkoutPlan.price, status:'pending', createdAt: Date.now()});
    orderCreated = true;
    // 2) Ask backend to auto-verify (90s timeout for Render wake-up).
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 90000);
    let data = {};
    try {
      const res = await fetch(splitBackend() + '/api/verify-order', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify({...payload, orderId: orderRef.id}),
        signal: ctrl.signal
      });
      data = await res.json().catch(()=>({}));
    } finally { clearTimeout(timer); }
    if (data.status === 'approved') {
      toast(data.message || '🎉 VIP Unlock ပြီးပါပြီ!');
      closeModal('checkoutModal'); renderVip(); return;
    }
    if (data.status === 'rejected') {
      err.textContent = data.message || '❌ Receipt မကိုက်ညီပါ။ ပြန်စစ်ပြီး ထပ်တင်ပါ။';
      return;
    }
    toast(data.message || '⏳ ပြေစာ ရပြီ — Owner စစ်ပြီးမှ VIP Unlock ဖြစ်မယ်');
    closeModal('checkoutModal');
  } catch (e) {
    if (orderCreated) {
      // Backend slow/unreachable but order is saved pending.
      toast('⏳ ပြေစာ ရပြီ — Owner စစ်ပြီးမှ VIP Unlock ဖြစ်မယ်');
      closeModal('checkoutModal');
    } else {
      err.textContent = '❌ ပြေစာ တင်မရပါ။ အင်တာနက် စစ်ပြီး ပြန်ကြိုးစားပါ။';
    }
  } finally { $('coSubmit').disabled = false; $('coSubmit').textContent = '⚡ Instant Unlock'; }
}
function planExpiry(plan, fromMs) {
  if (!plan || plan.months === 0) return LIFETIME;
  const d = new Date(Math.max(fromMs || 0, Date.now()));
  d.setMonth(d.getMonth() + plan.months);
  return d.getTime();
}

/* ---------- Owner thumbnail upload (compressed data-URL) ---------- */
function compressImageToDataUrl(file) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    const url = URL.createObjectURL(file);
    img.onload = () => {
      URL.revokeObjectURL(url);
      let width = img.width, quality = 0.8, dataUrl = '';
      for (let attempt = 0; attempt < 6; attempt++) {
        const scale = Math.min(1, 600 / width);
        const canvas = document.createElement('canvas');
        canvas.width = Math.max(1, Math.round(img.width * Math.min(1, width / img.width)));
        canvas.height = Math.max(1, Math.round(img.height * (canvas.width / img.width)));
        canvas.getContext('2d').drawImage(img, 0, 0, canvas.width, canvas.height);
        dataUrl = canvas.toDataURL('image/jpeg', quality);
        if (dataUrl.length <= 200 * 1024) break;
        width = Math.round(width * 0.8);
        quality = Math.max(0.5, quality - 0.1);
      }
      resolve(dataUrl);
    };
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error('image-read-failed')); };
    img.src = url;
  });
}
async function onPosterFile(input) {
  const file = input.files && input.files[0];
  if (!file) return;
  const preview = $('sfPosterPreview'), bar = $('sfPosterProgress'), status = $('sfPosterStatus');
  preview.src = URL.createObjectURL(file);
  preview.classList.remove('hidden');
  bar.classList.remove('hidden');
  bar.querySelector('i').style.width = '50%';
  status.textContent = '🖼 ပုံကို ချုံ့နေတယ်...';
  try {
    const dataUrl = await compressImageToDataUrl(file);
    bar.querySelector('i').style.width = '100%';
    $('sfPoster').value = dataUrl;
    preview.src = dataUrl;
    status.textContent = '✅ Thumbnail တင်ပြီးပြီ';
    toast('✅ Thumbnail တင်ပြီးပြီ');
  } catch(e) {
    status.textContent = '❌ ပုံတင်မရပါ — Poster URL ကိုယ်တိုင် ထည့်ပါ';
    toast('❌ ပုံတင်မရပါ');
  } finally {
    bar.classList.add('hidden');
    input.value = '';
  }
}

/* ---------- Owner Panel (UID-gated) ---------- */
let ownerCurrentTab = 'series';
let editingSeriesId = null;   // null = new
let editingEpisodes = [];     // working copy
function ownerTab(tab) {
  if (!isOwner()) return;
  ownerCurrentTab = tab;
  document.querySelectorAll('#ownerTabs .tab').forEach(b => b.classList.toggle('active', b.dataset.otab === tab));
  ({series:ownerSeries, splitter:ownerSplitter, settings:ownerSettings, users:ownerUsers, orders:ownerOrders, logs:ownerLogs}[tab])();
}
function epRowHtml(ep, i) {
  const hasVideo = !!(ep.direct1 || ep.direct2);
  const status = hasVideo ? '✅ Video ရှိတယ်'
    : (ep.embed ? '⚠ Link အဟောင်း — Device ကနေ ပြန်တင်ပါ' : '⚠ Video မတင်ရသေးပါ');
  return `<div class="ep-row" data-ep-row="${i}">
    <div><label>Title</label><input data-f="title" value="${esc(ep.title||'')}"></div>
    <div><label>Tier</label><select data-f="tier">
      ${['free','vip1','vip2'].map(t=>`<option value="${t}" ${ep.tier===t?'selected':''}>${t.toUpperCase()}</option>`).join('')}</select></div>
    <div><label>Video</label><div class="muted" style="padding-top:12px">${status}</div></div>
    <div style="display:flex;align-items:flex-end;gap:8px;padding-bottom:12px">
      <button class="btn btn-ghost btn-sm" onclick="moveEp(${i},-1)">↑</button>
      <button class="btn btn-ghost btn-sm" onclick="moveEp(${i},1)">↓</button>
      <button class="btn btn-danger btn-sm" onclick="deleteEp(${i})">🗑 ဖျက်</button></div>
  </div>`;
}
function collectEpisodes() {
  return [...document.querySelectorAll('[data-ep-row]')].map((row, i) => {
    const get = f => row.querySelector(`[data-f="${f}"]`).value.trim();
    const prev = editingEpisodes[i] || {};
    return {...prev, id: prev.id || ('ep' + Date.now() + '_' + i),
      title: get('title') || ('EP ' + (i+1)),
      tier: get('tier'), order: i};
  });
}
function renderEpEditor() { $('epEditor').innerHTML = editingEpisodes.map(epRowHtml).join('') || '<div class="empty">Episode မရှိသေးပါ</div>'; }
function deleteEp(i) { editingEpisodes = collectEpisodes(); editingEpisodes.splice(i,1); renderEpEditor(); }
function moveEp(i, dir) {
  editingEpisodes = collectEpisodes();
  const j = i + dir; if (j < 0 || j >= editingEpisodes.length) return;
  [editingEpisodes[i], editingEpisodes[j]] = [editingEpisodes[j], editingEpisodes[i]];
  renderEpEditor();
}
function ownerSeries() {
  const rows = allSeries.filter(s => !s.sample);
  $('ownerContent').innerHTML = `
    <button class="btn btn-gold w100" style="min-height:56px;font-size:16px;font-weight:900;margin-bottom:10px" onclick="goPhoneUpload()">📱 Video တင်ရန်</button>
    <button class="btn btn-gold w100" onclick="editSeries(null)">+ Series အသစ်</button>
    <div style="height:14px"></div>
    ${rows.map(s=>`<div class="list-item">
      ${s.poster?`<img src="${esc(s.poster)}" alt="">`:'<div class="poster-fallback" style="width:52px;height:70px;border-radius:10px;font-size:14px">AKS</div>'}
      <div style="flex:1"><b>${esc(s.title)}</b><div class="muted">${esc((s.category||'').toUpperCase())} · ${esc((s.tier||'').toUpperCase())} · ${(s.episodes||[]).length} EP · 👁 ${s.views||0}${s.spotlight?' · ✦ Spotlight':''}</div></div>
      <button class="btn btn-ghost btn-sm" onclick="editSeries('${esc(s.id)}')">✎ ပြင်</button>
      <button class="btn btn-danger btn-sm" onclick="deleteSeries('${esc(s.id)}')">🗑</button></div>`).join('')
      || '<div class="empty">Series မရှိသေးပါ (SAMPLE သာ ပြနေသည်)</div>'}
    <div id="seriesForm"></div>`;
}
function editSeries(id) {
  editingSeriesId = id;
  const s = id ? allSeries.find(x=>x.id===id) : {title:'',desc:'',poster:'',category:'3d',tier:'vip1',spotlight:false,freeLimit:2,views:0,episodes:[]};
  editingEpisodes = JSON.parse(JSON.stringify(s.episodes || []));
  $('seriesForm').innerHTML = `<div class="card gold-border" style="margin-top:16px">
    <h3 style="margin-top:0">${id ? 'Series ပြင်ရန်' : 'Series အသစ်'}</h3>
    <label>Title</label><input id="sfTitle" value="${esc(s.title)}">
    <label>Description</label><textarea id="sfDesc" rows="3">${esc(s.desc||'')}</textarea>
    <label>Poster (Thumbnail)</label>
    <img id="sfPosterPreview" src="${esc(s.poster||'')}" alt="" class="${s.poster?'':'hidden'}" style="width:110px;height:150px;object-fit:cover;border-radius:12px;border:1px solid var(--gold);display:block;margin-bottom:8px">
    <button type="button" class="btn btn-gold btn-sm" onclick="$('sfPosterFile').click()">🖼 Thumbnail ပုံတင်ရန်</button>
    <input type="file" id="sfPosterFile" accept="image/*" class="hidden" onchange="onPosterFile(this)">
    <div id="sfPosterProgress" class="progress hidden"><i style="width:0%"></i></div>
    <div id="sfPosterStatus" class="muted"></div>
    <label>Poster URL (ပုံတင်ရင် အလိုအလျောက် ဖြည့်မယ်)</label><input id="sfPoster" value="${esc(s.poster||'')}" placeholder="https://...">
    <div class="form-grid">
      <div><label>Category</label><select id="sfCategory">
        <option value="2d" ${s.category==='2d'?'selected':''}>2D Donghua</option>
        <option value="3d" ${s.category==='3d'?'selected':''}>3D Donghua</option>
        <option value="ai" ${s.category==='ai'?'selected':''}>AI Anime</option></select></div>
      <div><label>Tier</label><select id="sfTier">
        ${['free','vip1','vip2'].map(t=>`<option value="${t}" ${s.tier===t?'selected':''}>${t.toUpperCase()}</option>`).join('')}</select></div>
      <div><label>Free Limit (အပိုင်းအရေအတွက်)</label><input id="sfFreeLimit" type="number" min="0" value="${s.freeLimit||0}"></div>
      <div><label>Spotlight</label><select id="sfSpotlight">
        <option value="0" ${!s.spotlight?'selected':''}>မဟုတ်</option>
        <option value="1" ${s.spotlight?'selected':''}>ဟုတ် ✦</option></select></div>
    </div>
    <button type="button" class="btn btn-gold w100" style="min-height:52px;font-weight:900;margin-top:14px" onclick="goPhoneUpload()">📱 Video တင်ရန် (3GB ထိ)</button>
    <div class="sec-head"><h2>Episodes</h2><span class="muted">Episode အသစ်ကို 📱 Video တင်ရန် ကနေ ထည့်ပါ</span></div>
    <div id="epEditor"></div>
    <div class="row gap"><button class="btn btn-gold flex1" onclick="saveSeries()">💾 Save</button>
    <button class="btn btn-ghost" onclick="ownerTab('series')">Cancel</button></div></div>`;
  renderEpEditor();
  $('seriesForm').scrollIntoView({behavior:'smooth'});
}
async function saveSeries() {
  const title = $('sfTitle').value.trim();
  if (!title) { toast('Title ထည့်ပါ'); return; }
  const existing = editingSeriesId ? allSeries.find(x=>x.id===editingSeriesId) : null;
  const data = {
    title, desc: $('sfDesc').value.trim(), poster: $('sfPoster').value.trim(),
    category: $('sfCategory').value, tier: $('sfTier').value,
    freeLimit: Math.max(0, Number($('sfFreeLimit').value)||0),
    spotlight: $('sfSpotlight').value === '1',
    views: existing?.views || 0,
    createdAt: existing?.createdAt || Date.now(),
    episodes: collectEpisodes()
  };
  try {
    if (editingSeriesId) await db.collection('series').doc(editingSeriesId).set(data, {merge:true});
    else await db.collection('series').add(data);
    toast('💾 Save ပြီးပြီ'); ownerTab('series');
  } catch(e) { toast('Save မရပါ: ' + e.message); }
}
async function deleteSeries(id) {
  if (!confirm('ဒီ Series ကို ဖျက်မလား?')) return;
  try { await db.collection('series').doc(id).delete(); toast('ဖျက်ပြီးပြီ'); ownerTab('series'); }
  catch(e) { toast('ဖျက်မရပါ: ' + e.message); }
}

/* 📱 Device video upload (only way to add episodes):
   pick file -> duration/size -> minutes per part -> live parts preview
   -> series + tier -> adaptive chunk upload (8MB, 1-4 lanes) -> server split
   (-c copy) -> parts auto-saved as episodes to the selected series. */
let splitJobId = null, splitPollTimer = null, splitResults = [], splitLastState = null;
let splitTarget = null;      // {seriesId, tier, jobId} captured at upload start
let splitSavedJobId = null;  // guard: auto-save each job only once
let phMeta = {duration: 0};  // seconds, probed from the picked file
let phState = null;          // active parallel upload state

function splitBackend() {
  return (settings.backendUrl || 'https://aks-stream-api.onrender.com').replace(/\/+$/, '');
}
async function splitAuthHeaders() {
  const token = await currentUser.getIdToken();
  return {'Content-Type':'application/json', 'Authorization':'Bearer ' + token};
}
async function phoneAuthHeaders(json) {
  const token = await currentUser.getIdToken();
  return json ? {'Content-Type':'application/json', 'Authorization':'Bearer ' + token}
              : {'Authorization':'Bearer ' + token};
}
function fmtBytes(n) {
  if (n >= 1073741824) return (n/1073741824).toFixed(2) + 'GB';
  if (n >= 1048576) return (n/1048576).toFixed(1) + 'MB';
  if (n >= 1024) return Math.round(n/1024) + 'KB';
  return Math.round(n) + 'B';
}
function fmtDur(sec) {
  if (!sec || !isFinite(sec)) return '—';
  const m = Math.floor(sec / 60), s = Math.round(sec % 60);
  return m >= 60 ? Math.floor(m/60) + ' နာရီ ' + (m%60) + ' မိနစ်' : m + ' မိနစ် ' + s + ' စက္ကန့်';
}

function goPhoneUpload() {
  if (!isOwner()) return;
  dismissPopup();
  ownerTab('splitter');
  requestAnimationFrame(() => {
    const card = $('phoneUploadCard');
    if (card) card.scrollIntoView({behavior:'smooth', block:'start'});
  });
}

function ownerSplitter() {
  const rows = allSeries.filter(s=>!s.sample);
  $('ownerContent').innerHTML = `<div class="card gold-border" id="phoneUploadCard" style="margin-bottom:16px;border:2px solid var(--gold)">
    <h3 style="margin-top:0;font-size:20px">📱 Video တင်ရန်</h3>
    <p class="muted" style="line-height:1.7">ဖုန်းထဲက Video ကို <b>3GB ထိ</b> တိုက်ရိုက်တင်ပါ။ တင်ပြီးရင် အပိုင်းခွဲပြီး ရွေးထားတဲ့ Series ထဲ Episode အဖြစ် <b>အလိုအလျောက် ထည့်ပေးမယ်</b>။<br>
    ⚠ တင်နေတုန်း <b>App ကို ဖွင့်ထားပါ</b>၊ ဖုန်း မပိတ်ပါနဲ့။ မြန်နှုန်းက Internet upload speed အပေါ် မူတည်ပါတယ်။</p>
    <button type="button" class="btn btn-gold w100" style="min-height:60px;font-size:17px;font-weight:900" onclick="$('phFile').click()">📱 ဖုန်းထဲက Video ရွေးရန်</button>
    <input type="file" id="phFile" accept="video/*" class="hidden" onchange="onPhoneFileChange()">
    <div id="phFileInfo" class="muted" style="margin-top:8px"></div>
    <div class="form-grid">
      <div><label>တစ်ပိုင်း မိနစ်</label><input id="phMinutes" type="number" min="1" max="120" value="10" oninput="updatePhPreview()"></div>
      <div><label>Title အစ (ဇာတ်ကားနာမည်)</label><input id="phTitle" placeholder="Part 1, Part 2…"></div>
      <div><label>Series ရွေးပါ</label>
        <select id="phSeries">${rows.map(s=>`<option value="${esc(s.id)}">${esc(s.title)}</option>`).join('') || '<option value="">— Series အရင်ထည့်ပါ —</option>'}</select></div>
      <div><label>Tier</label><select id="phTier">
        ${['free','vip1','vip2'].map(t=>`<option value="${t}" ${t==='vip1'?'selected':''}>${t.toUpperCase()}</option>`).join('')}</select></div>
    </div>
    <div id="phPreview" class="muted" style="margin:6px 0 10px;line-height:1.7"></div>
    <label style="display:flex;gap:10px;align-items:flex-start;line-height:1.6;margin:0 0 12px;cursor:pointer">
      <input type="checkbox" id="phSmooth" style="width:22px;height:22px;flex:none;margin-top:2px">
      <span>ကြည့်ရချောမွေ့အောင် <b>720p လျှော့မယ်</b><br>
      <span class="muted">အဝိုင်းလည်တာ သက်သာမယ်၊ ဒါပေမယ့် အပိုင်းခွဲချိန် ပိုကြာမယ်။ မဖွင့်ရင် မူရင်း Quality အတိုင်း မြန်မြန်ခွဲမယ်။</span></span>
    </label>
    <div class="row gap">
      <button id="phBtn" class="btn btn-gold flex1" style="min-height:54px;font-weight:900" onclick="startPhoneUpload()">📤 တင်ရန် စပါ</button>
      <button id="phPauseBtn" class="btn btn-ghost hidden" onclick="togglePhonePause()">⏸ ရပ်ထား</button>
      <button id="phCancelBtn" class="btn btn-danger hidden" onclick="cancelPhoneUpload()">✕ ဖျက်</button>
    </div>
    <div id="phProgress" class="progress hidden"><i style="width:0%"></i></div>
    <div id="phStatus" class="muted" style="margin-top:8px"></div>
    <div id="spvProgress" class="progress hidden"><i style="width:0%"></i></div>
    <div id="spvStatus" class="muted" style="margin-top:8px"></div>
    <div id="spvResults" style="margin-top:12px"></div>
  </div>`;
  if (phState) {
    updatePhoneUi(phState.pct || 0, phState.text || '📤 တင်နေတယ်…', true);
    const pb = $('phPauseBtn');
    if (pb) pb.textContent = phState.paused ? '▶ ဆက်တင်' : '⏸ ရပ်ထား';
    const info = $('phFileInfo');
    if (info && phState.file) info.textContent = `🎬 ${phState.file.name} · ${fmtBytes(phState.file.size)} · ⏱ ${fmtDur(phMeta.duration)}`;
  }
  if (splitResults.length) renderSplitResults();
  if (splitJobId && splitPollTimer) updateSplitUi(splitLastState);
}

function probeDuration(file) {
  return new Promise(resolve => {
    const url = URL.createObjectURL(file);
    const v = document.createElement('video');
    let done = false;
    const finish = d => { if (!done) { done = true; URL.revokeObjectURL(url); resolve(d || 0); } };
    const timer = setTimeout(() => finish(0), 8000);
    v.preload = 'metadata';
    v.onloadedmetadata = () => {
      if (isFinite(v.duration) && v.duration > 0) { clearTimeout(timer); finish(v.duration); }
      else { // some MKV/WebM report Infinity until seeked
        v.ontimeupdate = () => { clearTimeout(timer); finish(isFinite(v.duration) ? v.duration : 0); };
        try { v.currentTime = 1e7; } catch { clearTimeout(timer); finish(0); }
      }
    };
    v.onerror = () => { clearTimeout(timer); finish(0); };
    v.src = url;
  });
}

async function onPhoneFileChange() {
  const f = $('phFile').files && $('phFile').files[0];
  const info = $('phFileInfo');
  phMeta = {duration: 0};
  if (!f) { info.textContent = ''; updatePhPreview(); return; }
  info.textContent = `🎬 ${f.name} · ${fmtBytes(f.size)} · ⏱ ကြာချိန် စစ်နေတယ်…`;
  if (!$('phTitle').value) $('phTitle').value = f.name.replace(/\.[^.]+$/, '');
  phMeta.duration = await probeDuration(f);
  info.textContent = `🎬 ${f.name} · ${fmtBytes(f.size)} · ⏱ ${fmtDur(phMeta.duration)}` +
    (f.size > 3*1024*1024*1024 ? ' — ⚠ 3GB ကျော်နေတယ်၊ တင်လို့မရပါ' : '');
  updatePhPreview();
}

function phPartsEstimate() {
  const f = $('phFile')?.files?.[0];
  const mins = Math.max(1, Math.min(120, Number($('phMinutes')?.value) || 10));
  if (!f || !phMeta.duration) return null;
  const parts = Math.max(1, Math.ceil(phMeta.duration / (mins * 60)));
  return {mins, parts, totalMin: Math.ceil(phMeta.duration / 60),
          partMB: f.size / parts / 1048576};
}
function updatePhPreview() {
  const el = $('phPreview'); if (!el) return;
  const est = phPartsEstimate();
  if (!est) { el.textContent = ''; return; }
  let html = `စုစုပေါင်း <b>${est.totalMin} မိနစ်</b> → တစ်ပိုင်း ${est.mins} မိနစ် ခွဲရင် <b>${est.parts} ပိုင်း</b> ထွက်မယ် (တစ်ပိုင်း ~${est.partMB.toFixed(0)}MB)`;
  if (est.partMB > 400) {
    const f = $('phFile').files[0];
    const bytesPerMin = f.size / (phMeta.duration / 60);
    const maxMins = Math.max(1, Math.floor(390 * 1048576 / bytesPerMin));
    html += `<br>⚠ တစ်ပိုင်း Host limit ကျော်နိုင်တယ် — တစ်ပိုင်း မိနစ်ကို <b>${maxMins} မိနစ်</b> လောက် လျှော့ရွေးပါ`;
  }
  el.innerHTML = html;
}

function updatePhoneUi(pct, text, busy) {
  if (phState) { phState.pct = pct; phState.text = text; }
  const bar = $('phProgress'), status = $('phStatus');
  if (bar) { bar.classList.remove('hidden'); bar.querySelector('i').style.width = pct + '%'; }
  if (status) status.textContent = text;
  const btn = $('phBtn'), pause = $('phPauseBtn'), cancel = $('phCancelBtn');
  if (btn) btn.disabled = !!busy;
  if (pause) pause.classList.toggle('hidden', !busy);
  if (cancel) cancel.classList.toggle('hidden', !busy);
}
function updateSplitUi(st) {
  if (!st) return;
  splitLastState = st;
  const bar = $('spvProgress'), status = $('spvStatus');
  if (bar) { bar.classList.remove('hidden'); bar.querySelector('i').style.width = (st.percent||0) + '%'; }
  if (status) status.textContent = '✂️ ' + (st.percent||0) + '% — ' + (st.message || st.stage || '');
}
function renderSplitResults() {
  const box = $('spvResults'); if (!box) return;
  const ok = splitResults.filter(r => r.url);
  const saved = splitSavedJobId && splitTarget && splitSavedJobId === splitTarget.jobId;
  box.innerHTML = splitResults.map(r => `<div class="list-item" style="margin-bottom:8px">
      <div style="flex:1"><b>${esc(r.title || ('Part ' + r.part))}</b>
      <div class="muted">${r.sizeMB ?? ''}MB${r.url ? ' · ✅ တင်ပြီးပြီ' : ''}</div>
      ${r.error ? `<div class="muted">⚠ ${esc(r.error)}</div>` : ''}</div></div>`).join('')
    + (ok.length ? `<p class="muted">${saved ? '✅ Series ထဲ Episode အဖြစ် ထည့်ပြီးပြီ — ကြည့်လို့ရပြီ' : '⏳ Series ထဲ ထည့်နေတယ်…'}</p>` : '');
}

async function startPhoneUpload() {
  if (phState && !phState.canceled) { toast('Upload လုပ်နေဆဲပါ'); return; }
  const file = $('phFile').files && $('phFile').files[0];
  if (!file) { toast('Video File အရင် ရွေးပါ'); return; }
  if (file.size > 3*1024*1024*1024) { toast('File က 3GB ကျော်နေတယ်'); return; }
  const seriesId = $('phSeries').value;
  if (!seriesId) { toast('Series အရင် ထည့်ပြီး ရွေးပါ'); ownerTab('series'); return; }
  const tier = $('phTier').value;
  const partMinutes = Math.max(1, Math.min(120, Number($('phMinutes').value) || 10));
  const title = $('phTitle').value.trim();
  const est = phPartsEstimate();
  if (est && est.partMB > 400 &&
      !confirm(`တစ်ပိုင်း ~${est.partMB.toFixed(0)}MB ဖြစ်နိုင်ပြီး Host limit ကျော်ရင် အဲဒီအပိုင်း မရနိုင်ပါ။ ဒီအတိုင်း ဆက်တင်မလား?`)) return;
  splitResults = []; splitSavedJobId = null; renderSplitResults();
  updatePhoneUi(0, '⏳ Server နဲ့ ချိတ်နေတယ်… (အိပ်နေရင် စက္ကန့် ၅၀ လောက် ကြာနိုင်တယ်)', true);
  try {
    const resp = await fetch(splitBackend() + '/api/upload-init', {
      method:'POST', headers: await phoneAuthHeaders(true),
      body: JSON.stringify({filename: file.name, size: file.size, partMinutes, title,
        durationSec: phMeta.duration || 0,
        smooth720: !!($('phSmooth') && $('phSmooth').checked)})
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.detail || ('HTTP ' + resp.status));
    const chunkSize = data.chunkSize || 8*1024*1024;
    const totalChunks = data.chunkCount || Math.ceil(file.size / chunkSize);
    const already = new Set(data.receivedChunks || []);
    phState = {
      file, uploadId: data.uploadId, chunkSize, totalChunks,
      queue: Array.from({length: totalChunks}, (_, i) => i).filter(i => !already.has(i)),
      acked: already, ackedBytes: 0, inflight: new Map(), xhrs: new Set(),
      paused: false, canceled: false, samples: [], pct: 0, text: '',
      concurrency: 2, maxConcurrency: 4, inFlight: 0, kick: null,
      adaptMark: null, prevSpeed: 0,
      seriesId, tier, title, partMinutes
    };
    already.forEach(i => { phState.ackedBytes += Math.min(chunkSize, file.size - i*chunkSize); });
    toast('📤 တင်နေပြီ — App ဖွင့်ထားပါ');
    runPhoneUpload();
  } catch(e) {
    updatePhoneUi(0, '❌ ' + e.message, false);
    toast('မရပါ: ' + e.message);
  }
}

function phSentBytes(st) {
  let sent = st.ackedBytes;
  st.inflight.forEach(loaded => { sent += loaded; });
  return Math.min(sent, st.file.size);
}
function phProgressTick(st) {
  const sent = phSentBytes(st);
  const now = Date.now();
  st.samples.push([now, sent]);
  while (st.samples.length > 2 && now - st.samples[0][0] > 4000) st.samples.shift();
  const [t0, b0] = st.samples[0];
  const speed = now > t0 ? (sent - b0) / ((now - t0) / 1000) : 0;
  const eta = speed > 0 ? Math.ceil((st.file.size - sent) / speed) : 0;
  const etaText = eta >= 3600 ? Math.floor(eta/3600) + ' နာရီ ' + Math.ceil((eta%3600)/60) + ' မိနစ်'
    : eta >= 60 ? Math.ceil(eta/60) + ' မိနစ်' : eta + ' စက္ကန့်';
  const pct = Math.floor(100 * sent / st.file.size);
  updatePhoneUi(pct,
    `📤 ${pct}% · ${fmtBytes(sent)} / ${fmtBytes(st.file.size)} · ${fmtBytes(speed)}/s · လမ်း ${st.concurrency} ခု · ကျန် ~${etaText}`,
    true);
}

function uploadChunkOnce(st, index) {
  return new Promise(async (resolve, reject) => {
    const blob = st.file.slice(index * st.chunkSize,
      Math.min(st.file.size, (index + 1) * st.chunkSize));
    let token;
    try { token = await currentUser.getIdToken(); }
    catch(e) { reject(e); return; }
    if (st.canceled) { reject(new Error('canceled')); return; }
    const xhr = new XMLHttpRequest();
    st.xhrs.add(xhr);
    xhr.open('POST', splitBackend() + '/api/upload-chunk?uploadId=' +
      encodeURIComponent(st.uploadId) + '&index=' + index);
    xhr.setRequestHeader('Authorization', 'Bearer ' + token);
    xhr.upload.onprogress = e => {
      if (e.lengthComputable) { st.inflight.set(index, e.loaded); phProgressTick(st); }
    };
    xhr.onload = () => {
      st.xhrs.delete(xhr); st.inflight.delete(index);
      let data = {};
      try { data = JSON.parse(xhr.responseText || '{}'); } catch {}
      if (xhr.status >= 200 && xhr.status < 300) resolve(data);
      else reject(new Error(data.detail || ('HTTP ' + xhr.status)));
    };
    xhr.onerror = () => { st.xhrs.delete(xhr); st.inflight.delete(index); reject(new Error('network')); };
    xhr.onabort = () => { st.xhrs.delete(xhr); st.inflight.delete(index); reject(new Error('canceled')); };
    xhr.send(blob);
  });
}

async function uploadChunkWithRetry(st, index) {
  let lastErr = null;
  for (let attempt = 0; attempt < 6; attempt++) {
    if (st.canceled) throw new Error('canceled');
    while (st.paused && !st.canceled) await new Promise(r => setTimeout(r, 400));
    try {
      const data = await uploadChunkOnce(st, index);
      if (!st.acked.has(index)) {
        st.acked.add(index);
        st.ackedBytes += Math.min(st.chunkSize, st.file.size - index * st.chunkSize);
      }
      phProgressTick(st);
      return data;
    } catch(e) {
      if (st.canceled || e.message === 'canceled') throw e;
      lastErr = e;
      // Error = link/server saturated: back off a lane and cap re-probing.
      st.concurrency = Math.max(1, st.concurrency - 1);
      st.maxConcurrency = Math.max(1, st.concurrency);
      st.prevSpeed = 0; st.adaptMark = null;
      updatePhoneUi(st.pct || 0,
        `⏳ လိုင်း ပြတ်သွားတယ် — ပြန်ကြိုးစားနေတယ် (${attempt + 1}/6)…`, true);
      await new Promise(r => setTimeout(r, Math.min(8000, 1000 * 2 ** attempt)));
    }
  }
  throw lastErr || new Error('upload failed');
}

/* Adaptive lanes: start 2, probe up to 4 only while aggregate speed
   holds/improves; if speed drops >15% after adding a lane (Render free
   throttling), drop a lane and cap there. 4 fixed 16MB lanes saturated
   the free backend and made total speed WORSE (~1MB/s vs 3.9MB/s). */
function phAdapt(st) {
  const now = Date.now(), sent = phSentBytes(st);
  if (!st.adaptMark) { st.adaptMark = {t: now, bytes: sent}; return; }
  const dt = (now - st.adaptMark.t) / 1000;
  if (dt < 4) return;
  const speed = (sent - st.adaptMark.bytes) / dt;
  st.adaptMark = {t: now, bytes: sent};
  if (st.queue.length <= st.concurrency) return;  // nearly done, don't probe
  if (st.prevSpeed && speed < st.prevSpeed * 0.85 && st.concurrency > 1) {
    st.concurrency -= 1;
    st.maxConcurrency = st.concurrency;  // don't re-probe into the throttle
    st.prevSpeed = 0;
  } else {
    if (st.concurrency < st.maxConcurrency &&
        (!st.prevSpeed || speed >= st.prevSpeed * 0.95)) st.concurrency += 1;
    st.prevSpeed = speed;
  }
  if (st.kick) st.kick();
}

async function runPhoneUpload() {
  const st = phState; if (!st) return;
  let failure = null;
  await new Promise(resolveAll => {
    const launch = () => {
      while (!st.canceled && !failure && !st.paused &&
             st.inFlight < st.concurrency && st.queue.length) {
        const index = st.queue.shift();
        st.inFlight += 1;
        uploadChunkWithRetry(st, index)
          .then(() => phAdapt(st))
          .catch(e => { if (!st.canceled) failure = e; })
          .finally(() => {
            st.inFlight -= 1;
            if (st.canceled || failure ||
                (st.queue.length === 0 && st.inFlight === 0)) resolveAll();
            else launch();
          });
      }
      if (st.canceled || failure ||
          (st.queue.length === 0 && st.inFlight === 0)) resolveAll();
    };
    st.kick = launch;  // pause/resume + adapt re-enter here
    launch();
  });
  st.kick = null;
  if (st.canceled) return;
  if (failure || st.acked.size < st.totalChunks) {
    updatePhoneUi(st.pct || 0,
      '❌ တင်မရပါ: ' + (failure ? failure.message : 'chunk မပြည့်ပါ') + ' — ပြန်တင်ပါ', false);
    phState = null;
    return;
  }
  updatePhoneUi(100, '✅ တင်ပြီးပြီ — အပိုင်းခွဲနေတယ်…', true);
  try {
    const resp = await fetch(splitBackend() + '/api/upload-finish', {
      method:'POST', headers: await phoneAuthHeaders(true),
      body: JSON.stringify({uploadId: st.uploadId})
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.detail || ('HTTP ' + resp.status));
    splitTarget = {seriesId: st.seriesId, tier: st.tier, jobId: data.jobId};
    phState = null;
    updatePhoneUi(100, '✅ တင်ပြီးပြီ', false);
    splitJobId = data.jobId;
    splitResults = []; renderSplitResults();
    updateSplitUi({busy:true, percent:0, message:'အပိုင်းခွဲနေတယ်…'});
    clearInterval(splitPollTimer);
    splitPollTimer = setInterval(pollSplitStatus, 3000);
    pollSplitStatus();
  } catch(e) {
    updatePhoneUi(100, '❌ ' + e.message, false);
    phState = null;
  }
}

async function pollSplitStatus() {
  if (!splitJobId) return;
  try {
    const resp = await fetch(splitBackend() + '/api/split-status?jobId=' + encodeURIComponent(splitJobId), {
      headers: await splitAuthHeaders()
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.detail || ('HTTP ' + resp.status));
    updateSplitUi(data);
    if (Array.isArray(data.results) && data.results.length) { splitResults = data.results; renderSplitResults(); }
    if (data.stage === 'done' || data.stage === 'error') {
      clearInterval(splitPollTimer); splitPollTimer = null;
      updateSplitUi({...data, busy:false});
      if (data.stage === 'done') await autoSaveSplitParts();
      else toast('❌ ' + (data.error || data.message || 'မရပါ'));
    }
  } catch(e) {
    const status = $('spvStatus');
    if (status) status.textContent = '⏳ Server နဲ့ ချိတ်နေတယ်… (' + e.message + ')';
  }
}

async function autoSaveSplitParts() {
  const ok = splitResults.filter(r => r.url);
  if (!ok.length) { toast('❌ ရတဲ့ အပိုင်း မရှိပါ'); return; }
  if (!splitTarget || splitSavedJobId === splitTarget.jobId) return;
  const s = allSeries.find(x => x.id === splitTarget.seriesId);
  if (!s) { toast('❌ Series မတွေ့ပါ — အပိုင်းတွေ မသိမ်းရသေးပါ'); return; }
  const base = (s.episodes || []).length;
  const newEps = ok.map((r, i) => ({
    id: 'ep' + Date.now() + '_' + r.part,
    title: r.title || ('Part ' + r.part),
    direct1: r.url, tier: splitTarget.tier, order: base + i
  }));
  try {
    await db.collection('series').doc(s.id).update({
      episodes: [...(s.episodes || []), ...newEps].map((ep, i) => ({...ep, order: i}))
    });
    splitSavedJobId = splitTarget.jobId;
    renderSplitResults();
    toast(`✅ ${newEps.length} ပိုင်း Series ထဲ ထည့်ပြီးပြီ — ကြည့်လို့ရပြီ`);
  } catch(e) {
    toast('❌ Series ထဲ ထည့်မရပါ: ' + e.message);
  }
}

function togglePhonePause() {
  if (!phState) return;
  phState.paused = !phState.paused;
  const btn = $('phPauseBtn');
  if (btn) btn.textContent = phState.paused ? '▶ ဆက်တင်' : '⏸ ရပ်ထား';
  if (phState.paused) {
    const st = $('phStatus');
    if (st) st.textContent = '⏸ ရပ်ထားတယ် — လုပ်နေဆဲ chunk တွေ ပြီးရင် ရပ်မယ်၊ ▶ ဆက်တင် နှိပ်ရင် ဆက်တင်မယ်';
  } else if (phState.kick) phState.kick();
}
async function cancelPhoneUpload() {
  if (!phState) return;
  if (!confirm('Upload ကို ဖျက်မလား? တင်ပြီးသား အပိုင်းတွေ ပျက်သွားမယ်')) return;
  const st = phState;
  st.canceled = true;
  st.xhrs.forEach(xhr => { try { xhr.abort(); } catch {} });
  if (st.kick) st.kick();
  phState = null;
  updatePhoneUi(0, 'Upload ဖျက်လိုက်ပြီ', false);
  try {
    await fetch(splitBackend() + '/api/upload-cancel', {
      method:'POST', headers: await phoneAuthHeaders(true),
      body: JSON.stringify({uploadId: st.uploadId})
    });
  } catch { /* server TTL cleanup will remove it */ }
}

/* Owner: Settings */
function ownerSettings() {
  const s = settings;
  $('ownerContent').innerHTML = `<div class="card">
    <h3 style="margin-top:0">⚙ Settings (settings/app)</h3>
    <div class="form-grid">
      <div><label>KPay နံပါတ်</label><input id="setKpayNumber" value="${esc(s.kpayNumber||'')}"></div>
      <div><label>KPay အမည်</label><input id="setKpayName" value="${esc(s.kpayName||'')}"></div>
      <div><label>Wave နံပါတ်</label><input id="setWaveNumber" value="${esc(s.waveNumber||'')}"></div>
      <div><label>Wave အမည်</label><input id="setWaveName" value="${esc(s.waveName||'')}"></div>
      <div><label>Ad Image URL</label><input id="setAdImage" value="${esc(s.adImage||'')}"></div>
      <div><label>Ad Link</label><input id="setAdLink" value="${esc(s.adLink||'')}"></div>
      <div><label>Ad Text</label><input id="setAdText" value="${esc(s.adText||'')}"></div>
      <div><label>Backend URL</label><input id="setBackendUrl" value="${esc(s.backendUrl||'')}" placeholder="https://..."></div>
      <div><label>Purchase Popup ပြမလား</label><select id="setPopup">
        <option value="1" ${s.showPurchasePopup!==false?'selected':''}>ပြမည်</option>
        <option value="0" ${s.showPurchasePopup===false?'selected':''}>မပြပါ</option></select></div>
      <div><label>Spotlight Series IDs (comma ခွဲ)</label><input id="setSpotIds" value="${esc((s.spotlightIds||[]).join(','))}"></div>
    </div>
    <button class="btn btn-gold w100" onclick="saveSettings()">💾 Save Settings</button>
  </div>`;
}
async function saveSettings() {
  const data = {
    kpayNumber: $('setKpayNumber').value.trim(), kpayName: $('setKpayName').value.trim(),
    waveNumber: $('setWaveNumber').value.trim(), waveName: $('setWaveName').value.trim(),
    adImage: $('setAdImage').value.trim(), adLink: $('setAdLink').value.trim(), adText: $('setAdText').value.trim(),
    backendUrl: $('setBackendUrl').value.trim(),
    showPurchasePopup: $('setPopup').value === '1',
    spotlightIds: $('setSpotIds').value.split(',').map(x=>x.trim()).filter(Boolean)
  };
  try { await db.collection('settings').doc('app').set(data, {merge:true}); toast('💾 Settings Save ပြီးပြီ'); }
  catch(e) { toast('Save မရပါ: ' + e.message); }
}

/* Owner: Users */
async function ownerUsers() {
  $('ownerContent').innerHTML = '<div class="empty">Loading...</div>';
  try {
    const snap = await db.collection('users').get();
    const users = snap.docs.map(d=>({uid:d.id, ...d.data()}));
    $('ownerContent').innerHTML = `<div class="table-wrap"><table>
      <tr><th>Username</th><th>VIP1</th><th>VIP2</th><th></th></tr>
      ${users.map(u=>`<tr><td><b>${esc(u.username||'')}</b><div class="muted">${esc(u.uid.slice(0,8))}…</div></td>
        <td>${fmtDate(u.vip1Until)}</td><td>${fmtDate(u.vip2Until)}</td>
        <td><button class="btn btn-ghost btn-sm" onclick="editUserVip('${esc(u.uid)}')">VIP ပြင်</button></td></tr>`).join('')
        || '<tr><td colspan="4">User မရှိသေးပါ</td></tr>'}
    </table></div><div id="userVipForm"></div>`;
    window._ownerUsers = users;
  } catch(e) { $('ownerContent').innerHTML = `<div class="empty">Users ဖတ်မရပါ: ${esc(e.message)}</div>`; }
}
function toDateInput(ms) { return ms && ms < LIFETIME - 864e5 ? new Date(ms).toISOString().slice(0,10) : ''; }
function editUserVip(uid) {
  const u = (window._ownerUsers||[]).find(x=>x.uid===uid); if (!u) return;
  $('userVipForm').innerHTML = `<div class="card gold-border" style="margin-top:14px">
    <h3 style="margin-top:0">👑 ${esc(u.username||uid)} — VIP</h3>
    <div class="form-grid">
      <div><label>VIP1 ကုန်ဆုံးရက်</label><input id="uv1" type="date" value="${toDateInput(u.vip1Until)}"></div>
      <div><label>VIP2 ကုန်ဆုံးရက်</label><input id="uv2" type="date" value="${toDateInput(u.vip2Until)}"></div>
    </div>
    <div class="row gap" style="flex-wrap:wrap">
      <button class="btn btn-gold" onclick="saveUserVip('${esc(uid)}')">💾 Save</button>
      <button class="btn btn-ghost" onclick="grantLifetime('${esc(uid)}','vip1Until')">VIP1 Lifetime</button>
      <button class="btn btn-ghost" onclick="grantLifetime('${esc(uid)}','vip2Until')">VIP2 Lifetime</button>
      <button class="btn btn-danger" onclick="revokeVip('${esc(uid)}')">VIP ဖယ်ရန်</button>
    </div></div>`;
  $('userVipForm').scrollIntoView({behavior:'smooth'});
}
async function saveUserVip(uid) {
  const v1 = $('uv1').value ? new Date($('uv1').value + 'T23:59:59').getTime() : 0;
  const v2 = $('uv2').value ? new Date($('uv2').value + 'T23:59:59').getTime() : 0;
  try { await db.collection('users').doc(uid).update({vip1Until:v1, vip2Until:v2}); toast('💾 VIP Save ပြီးပြီ'); ownerUsers(); }
  catch(e) { toast('Save မရပါ: ' + e.message); }
}
async function grantLifetime(uid, field) {
  try { await db.collection('users').doc(uid).update({[field]: LIFETIME}); toast('♾ Lifetime ပေးပြီးပြီ'); ownerUsers(); }
  catch(e) { toast('မရပါ: ' + e.message); }
}
async function revokeVip(uid) {
  if (!confirm('VIP အားလုံး ဖယ်မလား?')) return;
  try { await db.collection('users').doc(uid).update({vip1Until:0, vip2Until:0}); toast('VIP ဖယ်ပြီးပြီ'); ownerUsers(); }
  catch(e) { toast('မရပါ: ' + e.message); }
}

/* Owner: Orders */
async function ownerOrders() {
  $('ownerContent').innerHTML = '<div class="empty">Loading...</div>';
  try {
    const snap = await db.collection('orders').orderBy('createdAt','desc').limit(100).get();
    const orders = snap.docs.map(d=>({id:d.id, ...d.data()}));
    window._ownerOrders = orders;
    $('ownerContent').innerHTML = orders.map(o => {
      const plan = PLANS.find(p=>p.id===o.plan);
      return `<div class="card">
        <div class="row" style="justify-content:space-between"><b>${esc(o.username||o.uid||'')}</b>
        <span class="status-${esc(o.status||'pending')}">${esc((o.status||'pending').toUpperCase())}</span></div>
        <div class="muted">${esc(plan?.label||o.plan||'')} · ${fmtMMK(o.price||plan?.price||0)} · ${esc((o.method||'').toUpperCase())} · Sender: ${esc(o.senderName||'')} · ${o.createdAt?new Date(o.createdAt).toLocaleString('en-GB'):''}</div>
        ${o.receiptBase64 ? `<img src="${esc(o.receiptBase64)}" class="receipt-preview" alt="receipt">` : ''}
        ${o.status==='pending' ? `<div class="row gap">
          <button class="btn btn-gold flex1" onclick="approveOrder('${esc(o.id)}')">✅ Approve</button>
          <button class="btn btn-danger flex1" onclick="rejectOrder('${esc(o.id)}')">✕ Reject</button></div>` : ''}
      </div>`;
    }).join('') || '<div class="empty">Order မရှိသေးပါ</div>';
  } catch(e) { $('ownerContent').innerHTML = `<div class="empty">Orders ဖတ်မရပါ: ${esc(e.message)}</div>`; }
}
async function approveOrder(orderId) {
  const o = (window._ownerOrders||[]).find(x=>x.id===orderId); if (!o) return;
  const plan = PLANS.find(p=>p.id===o.plan);
  if (!plan) { toast('Plan မတွေ့ပါ'); return; }
  try {
    const userRef = db.collection('users').doc(o.uid);
    const snap = await userRef.get(); const u = snap.exists ? snap.data() : {};
    const update = {};
    if (plan.tier==='vip1' || plan.tier==='both') update.vip1Until = planExpiry(plan, u.vip1Until);
    if (plan.tier==='vip2' || plan.tier==='both') update.vip2Until = planExpiry(plan, u.vip2Until);
    await userRef.set(update, {merge:true});
    await db.collection('orders').doc(orderId).update({status:'approved', approvedAt:Date.now()});
    toast('✅ Approve ပြီးပြီ — VIP ဖွင့်ပေးလိုက်ပြီ'); ownerOrders();
  } catch(e) { toast('Approve မရပါ: ' + e.message); }
}
async function rejectOrder(orderId) {
  if (!confirm('ဒီ order ကို Reject မလား?')) return;
  try { await db.collection('orders').doc(orderId).update({status:'rejected', rejectedAt:Date.now()}); toast('Reject ပြီးပြီ'); ownerOrders(); }
  catch(e) { toast('မရပါ: ' + e.message); }
}

/* Owner: Payment logs (rules may block — handle gracefully) */
async function ownerLogs() {
  $('ownerContent').innerHTML = '<div class="empty">Loading...</div>';
  try {
    const snap = await db.collection('payment_logs').orderBy('createdAt','desc').limit(100).get();
    const logs = snap.docs.map(d=>({id:d.id, ...d.data()}));
    $('ownerContent').innerHTML = `<div class="table-wrap"><table>
      <tr><th>အချိန်</th><th>User</th><th>Plan</th><th>Method</th><th>Status</th><th>Message</th></tr>
      ${logs.map(l=>`<tr><td>${l.createdAt?new Date(l.createdAt).toLocaleString('en-GB'):'—'}</td>
        <td>${esc(l.username||l.uid||'')}</td><td>${esc(l.plan||'')}</td><td>${esc(l.method||'')}</td>
        <td class="status-${esc(l.status||'')}">${esc(l.status||'')}</td><td>${esc(l.message||'')}</td></tr>`).join('')
        || '<tr><td colspan="6">Log မရှိသေးပါ</td></tr>'}
    </table></div>`;
  } catch(e) {
    $('ownerContent').innerHTML = `<div class="card"><b>Payment Logs ဖတ်မရပါ</b>
      <p class="muted">Firestore rules ကြောင့် ဖြစ်နိုင်ပါတယ်။ (${esc(e.message)})</p></div>`;
  }
}

/* ---------- PWA install + boot ---------- */
window.addEventListener('beforeinstallprompt', e => {
  e.preventDefault(); deferredInstall = e; $('installBtn').classList.remove('hidden');
  const b = $('installBanner');
  if (b && localStorage.getItem('aks_install_dismissed') !== '1') b.classList.remove('hidden');
});
$('installBtn').addEventListener('click', installApp);
if (localStorage.getItem('aks_theme') === 'light') document.body.classList.add('light');
setDlServer(Number(localStorage.getItem('aks_dl_server') || 1), true);
if ('serviceWorker' in navigator) {
  window.addEventListener('load', () => navigator.serviceWorker.register('sw.js', {updateViaCache:'none'})
    .then(reg => reg.update()).catch(e=>console.warn('sw',e)));
}
listenSettings();
listenSeries();
renderVip();
// Resume unfinished downloads from persisted queue
getQueue().forEach(() => {});
if (getQueue().some(x=>x.status==='waiting'||x.status==='downloading'||x.status==='failed')) {
  setQueue(getQueue().map(x=>({...x, status: 'waiting'})));
  pumpQueue();
}
if (sessionStorage.getItem('aks_entered') === '1') $('splash').classList.add('gone');

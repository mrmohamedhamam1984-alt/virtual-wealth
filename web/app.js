/* VirtualNet — v1.0 clean frontend (bank → store → track, no login) */
const $=id=>document.getElementById(id);
const money=n=>Number(n||0).toLocaleString("en-US",{minimumFractionDigits:2,maximumFractionDigits:2})+" ج.م";
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const GOVS=["القاهرة","الجيزة","الإسكندرية","الدقهلية","البحر الأحمر","البحيرة","الفيوم","الغربية","الإسماعيلية","أسوان","أسيوط","بني سويف","بورسعيد","دمياط","الشرقية","سوهاج","قنا","كفر الشيخ","الأقصر","مطروح","الوادي الجديد","شمال سيناء","جنوب سيناء"];
const CATN={phones:"هواتف",audio:"صوتيات",wearables:"ساعات وارتدادات",accessories:"إكسسوارات",displays:"شاشات",general:"عام"};
const ORDER_AR={PENDING:"قيد الانتظار",PAID:"تم الدفع",SHIPPED:"تم الشحن",DELIVERED:"تم التوصيل",REFUNDED:"مسترد"};
const ORDER_STEPS=["PENDING","PAID","SHIPPED","DELIVERED"];

async function api(path,body=null,headers={}){
 const opt={headers};
 if(body!==null){opt.method="POST";opt.headers={"Content-Type":"application/json",...headers};opt.body=JSON.stringify(body)}
 const r=await fetch(path,opt);let d={};try{d=await r.json()}catch{}
 if(!r.ok){const e=new Error(d.error||("HTTP "+r.status));e.status=r.status;throw e}return d;
}
function toast(msg){const t=$("toast");t.textContent=msg;t.classList.add("show");clearTimeout(t._t);t._t=setTimeout(()=>t.classList.remove("show"),2600)}

/* ---------- router ---------- */
let view="home",params={};
function go(v,p={}){view=v;params=p;render();window.scrollTo(0,0)}
function render(){
 document.querySelectorAll(".navbtn").forEach(b=>b.classList.toggle("active",b.dataset.v===view));
 ({home:pageHome,bank:pageBank,store:pageStore,product:pageProduct,checkout:pageCheckout,order:pageOrder,track:pageTrack})[view]?.(params);
}

/* ---------- home ---------- */
function pageHome(){
 $("view").innerHTML=`<div class="hero">
  <h1>مرحباً بك في <em>VirtualNet</em></h1>
  <p>محاكاة مصرفية ومتجر رقمي افتراضي يعملان على جهازك فقط: بنك يصدر بطاقات مسبقة الدفع (Visa/Mastercard) برصيد بالجنيه أو الدولار، ومتجر إلكتروني تشتري منه بتلك البطاقات — كلها محلية بلا اتصال خارجي وبدون تسجيل.</p>
  <div class="steps">
   <button class="btn" onclick="go('bank')">🏦 1. إصدار بطاقة من البنك</button>
   <button class="btn ghost" onclick="go('store')">🛍️ 2. التسوق في المتجر</button>
   <button class="btn ghost" onclick="go('track')">📦 3. تتبع طلب</button>
  </div></div>
 <div class="grid">
  <div class="card" onclick="go('bank')"><div class="icon">🏦</div><h3>Virtual Bank</h3><p>إصدار بطاقات مسبقة الدفع برصيد بالجنيه أو الدولار — بدون تسجيل. استعد البطاقة برمزها السري.</p></div>
  <div class="card" onclick="go('store')"><div class="icon">🛍️</div><h3>Samsung Virtual Store</h3><p>متجر متعدد المنتجات: فئات، بحث، سلة تسوق، دفع ببطاقات مسبقة الدفع، وتتبع الطلبات.</p></div>
  <div class="card" onclick="go('track')"><div class="icon">📦</div><h3>تتبع الطلبات</h3><p>تابع طلبك برمز تتبع خاص: قيد الانتظار ← تم الدفع ← تم الشحن ← تم التوصيل.</p></div>
 </div>
 <div class="notice"><b>بيئة اختبار معزولة</b> — جميع الأرصدة والبطاقات والمنتجات افتراضية بالكامل ولا تمثل أموالاً أو وسائل دفع حقيقية.</div>`;
}

/* ---------- bank ---------- */
let bankTab="issue";
function pageBank(){
 $("view").innerHTML=`<div class="panel"><div class="store-head">
  <button class="chip ${bankTab==="issue"?"on":""}" onclick="bankTab='issue';pageBank()">＋ إصدار بطاقة</button>
  <button class="chip ${bankTab==="mycards"?"on":""}" onclick="bankTab='mycards';pageBank()">بطاقاتي</button>
 </div>
 ${bankTab==="issue"?bankIssueHtml():bankMyCardsHtml()}</div>`;
}
function bankIssueHtml(){
 return `<h3>إصدار بطاقة مسبقة الدفع</h3>
 <p class="muted" style="font-size:12.5px;margin-bottom:14px">أدخل بياناتك والرصيد المطلوب (بالجنيه أو الدولار) وسيتم إصدار بطاقة اختبارية. سيظهر CVV ورمز الاستعادة مرة واحدة فقط؛ احفظهما بأمان.</p>
 <div class="grid2">
  <label class="field"><span>الاسم بالكامل</span><input id="icName" placeholder="مثال: محمد أحمد"></label>
  <label class="field"><span>رقم الهاتف</span><input id="icPhone" placeholder="01xxxxxxxxx" dir="ltr"></label>
  <label class="field"><span>المحافظة</span><select id="icGov"><option value="">اختر…</option>${GOVS.map(g=>`<option>${g}</option>`).join("")}</select></label>
  <label class="field"><span>المدينة</span><input id="icCity" placeholder="مثال: مدينة نصر"></label>
  <label class="field"><span>العملة</span><select id="icCur"><option value="EGP">جنيه مصري (EGP)</option><option value="USD">دولار أمريكي (USD)</option></select></label>
  <label class="field"><span>الرصيد الابتدائي</span><input id="icBal" type="number" min="1" step="0.01" placeholder="0.00" dir="ltr"></label>
  <label class="field"><span>نوع البطاقة</span><select id="icBrand"><option>VISA</option><option>MASTERCARD</option></select></label>
 </div>
 <label class="field"><span>العنوان</span><input id="icAddr" placeholder="الشارع، رقم العمارة…"></label>
 <button class="btn block" onclick="issueCard()">＋ إصدار البطاقة</button>
 <div id="icResult"></div>`;
}
async function issueCard(){
 const g=k=>$(k).value.trim();
 const body={full_name:g("icName"),phone:g("icPhone"),address:g("icAddr"),governorate:g("icGov"),city:g("icCity"),balance:parseFloat(g("icBal")),currency:g("icCur"),brand:g("icBrand")};
 if(!body.full_name||!body.phone||!body.balance){toast("أكمل الاسم والهاتف والرصيد");return}
 try{
  const r=await api("/api/cards/public-issue",body);
  $("icResult").innerHTML=`<div class="issued-card ${r.brand==="MASTERCARD"?"mc":"visa"}">
   <div class="top"><span>${r.brand}</span><span>${r.currency}</span></div>
   <div class="num">${fmtPan(r.pan)}</div>
   <div class="bot" style="margin-top:10px"><span>حامل البطاقة</span><span style="font-weight:700">${esc(r.customer?.full_name||"—")}</span></div>
   <div class="bot"><span>CVV: <b>${r.cvv}</b></span><span>تنتهي: <b>${r.expiry}</b></span></div>
   <div class="bot" style="margin-top:10px"><span>الرصيد</span><span class="bal">${r.balance}</span></div>
  </div>
  <div class="copyrow">
   <code>${r.pan}</code><button class="copybtn" onclick="copyTxt('${r.pan}',this)">نسخ الرقم</button>
   <code>${r.cvv}</code><button class="copybtn" onclick="copyTxt('${r.cvv}',this)">نسخ CVV</button>
  </div>
  <div class="notice" style="margin-top:12px"><b>رمز استعادة البطاقة (يظهر مرة واحدة):</b><br><code dir="ltr">${esc(r.recovery_token)}</code>
   <button class="copybtn" onclick="copyTxt('${r.recovery_token}',this)">نسخ رمز الاستعادة</button>
   <p>لن يعرض البنك CVV مرة أخرى. احتفظ ببيانات البطاقة ورمز الاستعادة في مكان آمن.</p></div>
  <div style="margin-top:14px;display:flex;gap:8px">
   <button class="btn small" onclick="go('store')">🛍️ التسوق بالبطاقة</button>
   <button class="btn ghost small" onclick="bankTab='mycards';pageBank()">عرض بطاقاتي</button>
  </div>`;
  toast("تم إصدار البطاقة بنجاح ✅");
 }catch(e){toast(e.message)}
}
function fmtPan(p){return String(p).replace(/(.{4})/g,"$1 ").trim()}
function copyTxt(t,btn){navigator.clipboard?.writeText(t).then(()=>{btn.textContent="تم النسخ ✓";setTimeout(()=>btn.textContent="نسخ",1200)}).catch(()=>toast("تعذر النسخ"))}
function bankMyCardsHtml(){
 return `<h3>بطاقاتي</h3>
 <p class="muted" style="font-size:12.5px;margin-bottom:14px">أدخل رمز الاستعادة السري الذي ظهر عند إصدار البطاقة لعرضها وإدارة رصيدها: شحن، إلغاء، أو الدفع بها في المتجر. لا يمكن استعادة البطاقات القديمة التي لم يصدر لها رمز.</p>
 <div style="display:flex;gap:8px">
  <input class="field" id="mcRecovery" type="password" placeholder="رمز استعادة البطاقة" dir="ltr" style="flex:1;margin:0">
  <button class="btn" onclick="lookupCards()">بحث</button></div>
 <div id="mcResult" style="margin-top:16px"></div>`;
}
let _recToken="",_recCards=[];
async function lookupCards(){
 _recToken=$("mcRecovery").value.trim();
 if(_recToken.length<32){toast("أدخل رمز استعادة صحيحاً");return}
 try{
  const r=await api("/api/cards/recover",{recovery_token:_recToken});
  _recCards=r.cards||[];
  renderRecCards();
 }catch(e){toast(e.message)}
}
function renderRecCards(){
 const box=$("mcResult");
 if(!_recCards.length){box.innerHTML=`<div class="empty">رمز الاستعادة غير صالح أو لا توجد بطاقة مرتبطة به.</div>`;return}
 box.innerHTML=_recCards.map(c=>{
  const off=c.status!=="ACTIVE";
  return `<div class="mcard ${off?"off":""}">
   <span class="brand ${c.brand==="MASTERCARD"?"mastercard":"visa"}">${c.brand==="MASTERCARD"?"MC":"VISA"}</span>
   <div class="info">
    <b>${fmtPan(c.pan)}</b>
    <small>تنتهي ${c.expiry} — ${c.currency} — <span class="badge ${off?"off":"ok"}">${off?"ملغاة":"نشطة"}</span> — CVV غير قابل للاستعادة</small>
    <small>الرصيد: <b style="color:var(--acc2)">${c.balance}</b>${c.full_name?` — ${esc(c.full_name)}`:""}</small>
   </div>
   ${off?`<span class="badge off">الرصيد مجمّد — البطاقة خارج الخدمة</span>`
   :`<div class="mcard-actions">
      <div class="topuprow"><input id="tuAmount" type="number" min="1" step="0.01" placeholder="مبلغ الشحن" dir="ltr"><button class="btn small" onclick="topupRecovered()">＋ شحن</button></div>
      <button class="btn danger small" onclick="cancelRecovered()">إلغاء البطاقة</button>
     </div>`}
  </div>`}).join("")+
  `<div class="notice" style="margin-top:12px">الشحن يعمل مثل الإيداع في مكتب البنك: أدخل المبلغ فيزيد رصيد البطاقة فوراً بقيد مزدوج متوازن. الإلغاء يوقف استخدام البطاقة نهائياً ويجمّد المتبقي. البطاقة النشطة تصلح للدفع في المتجر مباشرة.</div>`;
}
async function topupRecovered(){
 const a=parseFloat($("tuAmount")?.value);
 if(!(a>0)){toast("أدخل مبلغ شحن صحيحاً");return}
 try{
  const r=await api("/api/cards/public-topup",{recovery_token:_recToken,amount:a});
  _recCards=_recCards.map(c=>({...c,balance:r.balance}));
  renderRecCards();
  toast("تم شحن البطاقة ✅ مرجع: "+r.reference);
 }catch(e){toast(e.message)}
}
async function cancelRecovered(){
 if(!confirm("إلغاء البطاقة يوقف استخدامها نهائياً ويجمّد الرصيد المتبقي. متابعة؟"))return;
 try{
  const r=await api("/api/cards/public-cancel",{recovery_token:_recToken});
  _recCards=_recCards.map(c=>({...c,status:"CANCELLED"}));
  renderRecCards();
  toast("تم إلغاء البطاقة — الرصيد المجمّد "+r.frozen_balance);
 }catch(e){toast(e.message)}
}

/* ---------- store ---------- */
let catalog=[],shopFilter="all",shopQuery="";
async function pageStore(){
 if(!catalog.length){try{catalog=await api("/api/products")}catch(e){$("view").innerHTML=`<div class="empty">تعذر تحميل المنتجات: ${esc(e.message)}</div>`;return}}
 const cats=[...new Set(catalog.map(p=>p.category))];
 let items=catalog.filter(p=>(shopFilter==="all"||p.category===shopFilter)&&(!shopQuery||(p.name+p.description).toLowerCase().includes(shopQuery)));
 $("view").innerHTML=`<div class="store-head">
  <button class="chip ${shopFilter==="all"?"on":""}" onclick="shopFilter='all';pageStore()">الكل</button>
  ${cats.map(c=>`<button class="chip ${shopFilter===c?"on":""}" onclick="shopFilter='${c}';pageStore()">${CATN[c]||c}</button>`).join("")}
  <input class="searchbox" id="shopSearch" placeholder="🔍 ابحث عن منتج…" value="${esc(shopQuery)}" oninput="shopQuery=this.value;pageStore()" style="margin-inline-start:auto">
 </div>
 ${items.length?`<div class="grid">${items.map(p=>`
  <div class="card" onclick="go('product',{id:'${p.id}'})">
   <div class="icon">${p.icon||"▣"}</div><h3>${esc(p.name)}</h3>
   <p>${esc((p.description||"").slice(0,80))}…</p>
   <div class="row"><span class="price">${money(p.price)}</span><button class="btn small" onclick="event.stopPropagation();addToCart('${p.id}')">＋ أضف</button></div>
  </div>`).join("")}</div>`:`<div class="empty">لا توجد منتجات مطابقة.</div>`}`;
}
async function pageProduct({id}){
 _pq=1;
 let p;try{p=await api("/api/products/"+id)}catch(e){$("view").innerHTML=`<div class="empty">${esc(e.message)}</div>`;return}
 const specs=Object.entries(p.specs||{}).map(([k,v])=>`<tr><td>${esc(k)}</td><td>${esc(v)}</td></tr>`).join("");
 $("view").innerHTML=`<button class="btn ghost small" onclick="go('store')">→ العودة للمتجر</button>
 <div class="prod-hero" style="margin-top:14px">
  <div class="prod-art" style="background:${p.accent||"#7c5cff"}22">${p.icon||"▣"}</div>
  <div>
   <h1 style="font-size:24px;margin-bottom:8px">${esc(p.name)}</h1>
   <p class="muted" style="margin-bottom:14px;line-height:1.8">${esc(p.description||"")}</p>
   <div class="price" style="font-size:26px;color:var(--acc);font-weight:700;margin-bottom:16px">${money(p.price)}</div>
   ${specs?`<table class="specs">${specs}</table>`:""}
   <div style="display:flex;gap:10px;margin-top:18px;align-items:center">
    <div class="qty"><button onclick="prodQty(-1)">−</button><b id="pq">1</b><button onclick="prodQty(1)">+</button></div>
    <button class="btn" onclick="addToCart('${p.id}',parseInt($('pq').textContent))">🛒 أضف للسلة</button>
    <button class="btn ghost" onclick="buyNow('${p.id}')">اشترِ الآن</button>
   </div>
   <p class="muted" style="font-size:11.5px;margin-top:12px">الضريبة 5% + توصيل 50 ج.م تُضاف عند إتمام الطلب. الدفع ببطاقة مسبقة الدفع من البنك.</p>
  </div></div>`;
}
let _pq=1;function prodQty(d){_pq=Math.max(1,_pq+d);$("pq").textContent=_pq}
function buyNow(id){const q=Math.max(1,parseInt($("pq")?.textContent||1));_pq=1;addToCart(id,q);go("checkout")}

/* ---------- cart ---------- */
function cart(){try{return JSON.parse(localStorage.getItem("vn_cart")||"{}")}catch{return{}}}
function saveCart(c){localStorage.setItem("vn_cart",JSON.stringify(c));renderCartBadge()}
function renderCartBadge(){$("cartCount").textContent=Object.values(cart()).reduce((s,q)=>s+q,0)}
function addToCart(id,q=1){const c=cart();c[id]=(c[id]||0)+q;saveCart(c);toast("تمت الإضافة للسلة ✓");renderCart()}
function setQty(id,q){const c=cart();if(q<=0)delete c[id];else c[id]=q;saveCart(c);renderCart()}
function toggleCart(open){
 const d=$("cartDrawer"),o=$("cartOverlay");
 const target=open??!d.classList.contains("open");
 d.classList.toggle("open",target);o.classList.toggle("open",target);
 document.body.classList.toggle("locked",target);
}
document.addEventListener("keydown",e=>{if(e.key==="Escape")toggleCart(false)});
function cartTotal(){return Object.entries(cart()).reduce((s,[id,q])=>{const p=catalog.find(x=>x.id===id);return s+(p?p.price*q:0)},0)}
function renderCart(){
 const c=cart();let html=`<div class="ch"><b>سلة التسوق</b><button class="btn ghost small" onclick="toggleCart(false)">✕</button></div><div class="cb">`;
 const entries=Object.entries(c).filter(([id])=>catalog.find(p=>p.id===id));
 if(!entries.length)html+=`<div class="empty">السلة فارغة — <a href="#" onclick="toggleCart(false);go('store');return false" style="color:var(--acc)">تسوق الآن</a></div>`;
 for(const [id,q] of entries){const p=catalog.find(x=>x.id===id);
  html+=`<div class="ci"><div style="flex:1"><div class="nm">${esc(p.name)}</div><div class="pr">${money(p.price)} × ${q}</div></div>
  <div class="qty"><button onclick="setQty('${id}',${q-1})">−</button><b>${q}</b><button onclick="setQty('${id}',${q+1})">+</button></div></div>`}
 html+=`</div><div class="cart-foot"><div class="cart-total"><span>الإجمالي الفرعي</span><b>${money(cartTotal())}</b></div>
  <button class="btn block" onclick="toggleCart(false);go('checkout')" ${entries.length?"":"disabled"}>إتمام الطلب</button>
  <p class="muted" style="font-size:11px;margin-top:8px;text-align:center">الضريبة 5% + توصيل 50 ج.م تُضاف عند إتمام الطلب</p></div>`;
 $("cartDrawer").innerHTML=html;
}

/* ---------- checkout ---------- */
let coStep=1,coData={shipping:null};
function pageCheckout(){
 if(coStep===3&&!window._payInFlight)coStep=1;
 const c=cart(),items=Object.entries(c).filter(([id])=>catalog.find(p=>p.id===id));
 if(!items.length){toast("السلة فارغة");return go("store")}
 const subtotal=items.reduce((s,[id,q])=>s+catalog.find(p=>p.id===id).price*q,0);
 const tax=Math.round(subtotal*0.05),ship=50,total=subtotal+tax+ship;
 window._co={items,subtotal,tax,ship,total};
 $("view").innerHTML=`<div class="panel"><h3>إتمام الطلب</h3>
 <div class="co-steps">
  <div class="co-step ${coStep===1?"on":"done"}"><span class="n">${coStep>1?"✓":"1"}</span>عنوان التوصيل</div>
  <div class="co-step ${coStep===2?"on":""}"><span class="n">2</span>الدفع</div>
  <div class="co-step ${coStep===3?"on":""}"><span class="n">3</span>التأكيد</div></div>
 <div class="grid2">
  <div>${coStep===1?coShippingHtml():coStep===2?coPaymentHtml(total):coProcessingHtml()}</div>
  <div>${orderSummaryHtml(items,subtotal,tax,ship,total)}</div>
 </div></div>`;
}
function coShippingHtml(){
 return `<div class="grid2">
  <label class="field"><span>الاسم بالكامل</span><input id="shName" placeholder="مثال: محمد أحمد"></label>
  <label class="field"><span>رقم الهاتف</span><input id="shPhone" placeholder="01xxxxxxxxx" dir="ltr"></label>
  <label class="field"><span>المحافظة</span><select id="shGov"><option value="">اختر…</option>${GOVS.map(g=>`<option>${g}</option>`).join("")}</select></label>
  <label class="field"><span>المدينة</span><input id="shCity" placeholder="مثال: مدينة نصر"></label>
 </div>
 <label class="field"><span>العنوان بالتفصيل</span><input id="shAddr" placeholder="الشارع، رقم العمارة، الشقة…"></label>
 <label class="field"><span>ملاحظات (اختياري)</span><input id="shNotes" placeholder="مثال: الاتصال عند الوصول"></label>
 <button class="btn block" onclick="coToPayment()">متابعة للدفع ←</button>`;
}
function coToPayment(){
 const g=k=>$(k).value.trim();
 const ship={full_name:g("shName"),phone:g("shPhone"),governorate:g("shGov"),city:g("shCity"),address:g("shAddr"),notes:g("shNotes")};
 for(const k of ["full_name","phone","governorate","city","address"])if(!ship[k]){toast("يرجى إكمال بيانات الشحن");return}
 coData.shipping=ship;coStep=2;pageCheckout();
}
function coPaymentHtml(total){
 return `<div class="pay-card-preview visa" id="cardPreview">
  <div class="pcp-top"><span id="pcpBrand">VIRTUAL CARD</span><span>EGP</span></div>
  <div class="pcp-num" id="pcpNum">•••• •••• •••• ••••</div>
  <div class="pcp-bot"><span id="pcpName">اسم حامل البطاقة</span><span id="pcpExp">••/••</span></div>
 </div>
 <label class="field"><span>رقم البطاقة</span><input id="payPan" placeholder="0000 0000 0000 0000" maxlength="19" dir="ltr" oninput="panInput(this);cardPreview()" autocomplete="cc-number"></label>
 <div class="grid2">
  <label class="field"><span>تاريخ الانتهاء</span><input id="payExp" placeholder="MM/YY" maxlength="5" dir="ltr" oninput="expInput(this);cardPreview()" autocomplete="cc-exp"></label>
  <label class="field"><span>CVV</span><input id="payCvv" placeholder="123" maxlength="4" dir="ltr" type="password" inputmode="numeric" oninput="this.value=this.value.replace(/[^0-9]/g,'')" autocomplete="cc-csc"></label>
 </div>
 <label class="field"><span>اسم حامل البطاقة</span><input id="payName" placeholder="كما يظهر على البطاقة" oninput="cardPreview()" autocomplete="cc-name"></label>
 <div id="payAlert"></div>
 <button class="btn block" style="margin-top:14px" id="payBtn" onclick="payCart()">تأكيد الدفع ${money(total)}</button>
 <p class="muted" style="font-size:11px;margin-top:10px;text-align:center">بطاقات VNET الافتراضية فقط — الصادرة من البنك. لا تُستخدم خارج VirtualNet.</p>
 <div class="notice" style="margin-top:12px">لا تملك بطاقة؟ <a href="#" onclick="go('bank');return false" style="color:var(--acc)">أصدر بطاقة من البنك أولاً</a> ثم عد لإتمام الطلب.</div>`;
}
function panInput(el){el.value=el.value.replace(/[^0-9]/g,"").replace(/(.{4})/g,"$1 ").trim().slice(0,19)}
function expInput(el){let v=el.value.replace(/[^0-9]/g,"");if(v.length>=3)v=v.slice(0,2)+"/"+v.slice(2,4);el.value=v.slice(0,5)}
function cardPreview(){
 const pan=($("payPan")?.value||"").replace(/\s/g,"");
 const exp=($("payExp")?.value||"").trim();
 const name=($("payName")?.value||"").trim();
 const brand=pan.startsWith("4")?"VISA":pan.startsWith("5")?"MASTERCARD":"VIRTUAL CARD";
 const set=(id,t)=>{const e=$(id);if(e)e.textContent=t};
 set("pcpBrand",brand);set("pcpNum",pan?pan.replace(/(.{4})/g,"$1 ").trim():"•••• •••• •••• ••••");
 set("pcpExp",exp||"••/••");set("pcpName",name||"اسم حامل البطاقة");
 const pv=$("cardPreview");if(pv)pv.className="pay-card-preview "+(pan.startsWith("5")?"mc":"visa");
}
function orderSummaryHtml(items,subtotal,tax,ship,total){
 return `<div class="panel"><h3>ملخص الطلب</h3>
  <table class="specs">${items.map(([id,q])=>{const p=catalog.find(x=>x.id===id);return `<tr><td>${esc(p.name)} × ${q}</td><td>${money(p.price*q)}</td></tr>`}).join("")}
  <tr><td class="muted">الضريبة (5%)</td><td>${money(tax)}</td></tr>
  <tr><td class="muted">التوصيل</td><td>${money(ship)}</td></tr>
  <tr><th>الإجمالي</th><th style="color:var(--acc)">${money(total)}</th></tr></table></div>`;
}
function coProcessingHtml(){return `<div class="processing"><span class="spin"></span><h3 style="margin-top:14px">جارٍ معالجة الدفع…</h3><p class="muted">يتم التحقق من البطاقة والرصيد…</p></div>`}
async function payCart(){
 const pan=($("payPan")?.value||"").replace(/\s/g,""),cvv=($("payCvv")?.value||"").trim(),expiry=($("payExp")?.value||"").trim();
 if(pan.length!==16){toast("أدخل رقم بطاقة صحيحاً (16 رقماً)");return}
 if(!cvv||!expiry){toast("أدخل CVV وتاريخ الانتهاء");return}
 coStep=3;window._payInFlight=true;pageCheckout();
 try{
  const items=Object.entries(cart()).map(([product_id,quantity])=>({product_id,quantity}));
  const r=await api("/api/checkout/pay",{items,shipping:coData.shipping,pan,cvv,expiry,idempotency_key:"GUEST-"+Date.now()+"-"+Math.floor(Math.random()*1e6)});
  saveCart({});renderCartBadge();
  coStep=1;coData.shipping=null;window._payInFlight=false;
  go("order",{id:r.order_id,token:r.tracking_token});
 }catch(e){coStep=2;window._payInFlight=false;pageCheckout();toast(e.message);
  const insufficient=e.status===402||/غير كاف|غير مكتملة/.test(e.message);
  if(insufficient){const a=$("payAlert");if(a)a.innerHTML=`<div class="result fail" style="padding:18px;margin-bottom:14px"><div class="big" style="font-size:32px">❌</div><h2 style="font-size:16px">عملية غير مكتملة — رصيد غير كافٍ</h2><p>${esc(e.message)}</p><div style="margin-top:12px"><button class="btn small" onclick="go('bank')">🏦 استعرض بطاقاتي وشحن الرصيد</button></div></div>`}
  else $("view").insertAdjacentHTML("afterbegin",`<div class="result fail" style="padding:18px;margin-bottom:18px"><div class="big" style="font-size:32px">⚠️</div><h2 style="font-size:16px">تم رفض العملية</h2><p>${esc(e.message)}</p></div>`)}
}

/* ---------- order ---------- */
function timelineHtml(status,events=[],migrationSnapshot=false){
 const idx=ORDER_STEPS.indexOf(status);
 const eventNames={ORDER_CREATED:"تم إنشاء الطلب",PAYMENT_CAPTURED:"تم الدفع",STATUS_CHANGED:"تحديث حالة الشحن",REFUND_COMPLETED:"تم الاسترداد",MIGRATION_SNAPSHOT:"حالة محفوظة عند تحديث النظام"};
 return `<div class="timeline">${ORDER_STEPS.map((s,i)=>`
  <div class="tl-step ${i<idx?"done":""} ${i===idx?"now":""}">${ORDER_AR[s]}</div>`).join("")}</div>
  ${migrationSnapshot?`<div class="notice">هذا سجل مرحّل يعكس حالة الطلب وقت تحديث النظام. لا تتوفر تفاصيل المراحل السابقة.</div>`:""}
  <div class="event-list">${events.map(e=>`<div class="event-row"><b>${esc(eventNames[e.event_type]||ORDER_AR[e.status]||e.status)}</b><time>${esc(new Date(e.created_at).toLocaleString())}</time></div>`).join("")}</div>`;
}
async function pageOrder({id,token}){
 try{
  const o=await api("/api/orders/tracking",null,{"X-Tracking-Token":token||""});
  const paid=["PAID","SHIPPED","DELIVERED"].includes(o.status);
  $("view").innerHTML=`<div class="result ${paid?"ok":"fail"}">
   <div class="big">${paid?"✅":"⏳"}</div>
   <h2>${paid?"تم تأكيد الطلب بنجاح":"الطلب قيد الانتظار"}</h2>
   <p>رقم الطلب: <b>#${o.id}</b> — الحالة: <b>${ORDER_AR[o.status]||o.status}</b></p>
   <p>الإجمالي: <b>${money(o.total)}</b></p>
   ${o.items?.length?`<p style="margin-top:8px">${o.items.map(i=>esc(i.name)+" × "+i.quantity).join("، ")}</p>`:""}
  </div>
  <div class="panel"><h3>تتبع الطلب</h3>${timelineHtml(o.status,o.events,o.migration_snapshot)}
   <p class="muted" style="font-size:12px">رمز التتبع يظهر مرة واحدة. احفظه لمتابعة الطلب لاحقاً:</p>
   <code dir="ltr">${esc(token||"")}</code><button class="copybtn" onclick="copyTxt('${esc(token||"")}',this)">نسخ رمز التتبع</button></div>
  <div style="display:flex;gap:10px;justify-content:center">
   <button class="btn" onclick="go('store')">مواصلة التسوق</button>
   <button class="btn ghost" onclick="go('track')">تتبع طلب آخر</button>
  </div>`;
 }catch(e){$("view").innerHTML=`<div class="empty">${esc(e.message)}</div>`}
}

/* ---------- track ---------- */
function pageTrack(){
 $("view").innerHTML=`<div class="panel" style="max-width:560px;margin:40px auto">
  <h3>تتبع الطلب</h3>
  <p class="muted" style="font-size:12.5px;margin-bottom:14px">أدخل رمز التتبع السري الذي ظهر بعد الدفع. رقم الطلب وحده لا يتيح الوصول.</p>
  <div style="display:flex;gap:8px">
   <input class="field" id="trackToken" placeholder="رمز التتبع" dir="ltr" style="flex:1;margin:0">
   <button class="btn" onclick="doTrack()">تتبع</button></div>
  <div id="trackResult" style="margin-top:16px"></div></div>`;
}
async function doTrack(){
 const token=$("trackToken").value.trim();if(token.length<32){toast("أدخل رمز تتبع صحيحاً");return}
 try{
  const o=await api("/api/orders/tracking",null,{"X-Tracking-Token":token});
  $("trackResult").innerHTML=`<div class="result ok" style="padding:22px">
   <h2 style="font-size:18px">طلب #${o.id} — ${ORDER_AR[o.status]||o.status}</h2>
   <p class="muted" style="font-size:12.5px">الإجمالي: ${money(o.total)} — ${o.items?.map(i=>esc(i.name)+" × "+i.quantity).join("، ")||""}</p>
  </div>${timelineHtml(o.status,o.events,o.migration_snapshot)}`;
 }catch(e){$("trackResult").innerHTML=`<div class="result fail" style="padding:16px"><h2 style="font-size:15px">تعذر العثور على الطلب</h2><p>${esc(e.message)}</p></div>`}
}

/* ---------- boot ---------- */
renderCartBadge();renderCart();go("home");

const message=document.getElementById("message");
const orders=document.getElementById("orders");
const escapeHtml=value=>String(value??"").replace(/[&<>"']/g,char=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[char]));
const eventLabels={ORDER_CREATED:"تم إنشاء الطلب",PAYMENT_CAPTURED:"تم الدفع",STATUS_CHANGED:"تحديث حالة الشحن",REFUND_COMPLETED:"تم الاسترداد",MIGRATION_SNAPSHOT:"حالة محفوظة عند ترحيل النظام"};

async function request(path,body){
  const response=await fetch(path,body===undefined?{}:{
    method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)
  });
  let data={};
  try{data=await response.json()}catch{}
  if(!response.ok)throw new Error(data.error||`HTTP ${response.status}`);
  return data;
}

function showMessage(text){message.textContent=text}

async function loadOrders(){
  try{
    const data=await request("/api/admin/orders");
    orders.innerHTML=data.length?data.map(order=>`<article class="panel">
      <div class="store-head"><b>طلب #${order.id}</b><span>${escapeHtml(order.status)}</span><span>${Number(order.total).toFixed(2)} ${escapeHtml(order.currency||"EGP")}</span></div>
      <p>${order.customer?`${escapeHtml(order.customer.full_name)} — ${escapeHtml(order.customer.phone)} — ${escapeHtml(order.customer.city)}`:""}</p>
      ${order.migration_snapshot?'<div class="notice">هذا سجل مرحّل يعكس حالة الطلب وقت تحديث النظام. لا تتوفر تفاصيل المراحل السابقة.</div>':""}
      <div class="event-list">${order.events.map(event=>`<div class="event-row"><b>${escapeHtml(eventLabels[event.event_type]||event.status)}</b><time>${escapeHtml(new Date(event.created_at).toLocaleString())}</time></div>`).join("")}</div>
      <label class="field"><span>تحديث الحالة</span><select data-order="${order.id}">
        <option value="SHIPPED" ${order.status==="PAID"?"":"disabled"}>تم الشحن</option>
        <option value="DELIVERED" ${order.status==="SHIPPED"?"":"disabled"}>تم التوصيل</option>
      </select></label>
      <button class="btn small" data-save="${order.id}">حفظ الحالة</button>
    </article>`).join(""):"<p>لا توجد طلبات.</p>";
    orders.querySelectorAll("[data-save]").forEach(button=>button.addEventListener("click",async()=>{
      const id=button.dataset.save;
      const status=orders.querySelector(`[data-order="${id}"]`).value;
      try{
        await request("/api/admin/orders/status",{order_id:Number(id),status});
        showMessage("تم تحديث حالة الطلب.");
        await loadOrders();
      }catch(error){showMessage(error.message)}
    }));
    showMessage("تم تحميل الطلبات.");
  }catch(error){showMessage(error.message)}
}

/* V0.7 — card production console (operator-only back office) */
const prodPanel=document.getElementById("prodPanel");
const prodMsg=document.getElementById("prodMsg");
const batches=document.getElementById("batches");
const bulkForm=document.getElementById("bulkForm");
const money2=n=>Number(n||0).toLocaleString("en-US",{minimumFractionDigits:2,maximumFractionDigits:2});

function showProduction(){prodPanel.style.display="block";loadBatches()}

async function loadBatches(){
  try{
    const data=await request("/api/admin/batches");
    batches.innerHTML=data.batches.length?`<table class="tbl">
      <tr><th>#</th><th>البطاقات</th><th>رصيد البطاقة</th><th>إجمالي التمويل</th><th>العملة</th><th>النوع</th><th>ملاحظة</th><th>المدة</th><th>التاريخ</th></tr>
      ${data.batches.map(b=>`<tr><td>${b.id}</td><td>${b.issued} / ${b.requested}</td><td>${money2(b.balance_minor/100)}</td><td>${money2(b.funded_minor/100)}</td><td>${b.currency}</td><td>${b.brand}</td><td>${escapeHtml(b.note||"—")}</td><td>${b.elapsed_seconds?Number(b.elapsed_seconds).toFixed(1)+" ث":"—"}</td><td>${escapeHtml((b.created_at||"").replace("T"," ").slice(0,19))}</td></tr>`).join("")}
    </table>`:"<p class='muted'>لا توجد دفعات إنتاج بعد.</p>";
  }catch(error){prodMsg.textContent=error.message}
}

bulkForm.addEventListener("submit",async event=>{
  event.preventDefault();
  const data=Object.fromEntries(new FormData(bulkForm));
  prodMsg.textContent="جارٍ إصدار الدفعة… انتظر حتى اكتمال العملية (الدفعات الكبيرة تستغرق وقتاً).";
  try{
    const r=await request("/api/cards/bulk-issue",{
      count:Number(data.count),balance:Number(data.balance),
      currency:data.currency,brand:data.brand,note:data.note});
    prodMsg.textContent=`تم إصدار ${r.issued} بطاقة بنجاح ✅ — ملف أسرار البطاقات: ${r.export_file||"داخل data/exports/"}`;
    await loadBatches();
  }catch(error){prodMsg.textContent="فشل إصدار الدفعة: "+error.message}
});
document.getElementById("refreshBatches").addEventListener("click",loadBatches);

document.getElementById("setupForm").addEventListener("submit",async event=>{
  event.preventDefault();
  const data=Object.fromEntries(new FormData(event.currentTarget));
  try{await request("/api/operator/setup",data);showMessage("تم إعداد حساب المشغّل.");await loadOrders();showProduction()}
  catch(error){showMessage(error.message)}
});
document.getElementById("loginForm").addEventListener("submit",async event=>{
  event.preventDefault();
  const data=Object.fromEntries(new FormData(event.currentTarget));
  try{await request("/api/operator/login",data);showMessage("تم تسجيل الدخول.");await loadOrders();showProduction()}
  catch(error){showMessage(error.message)}
});
document.getElementById("refresh").addEventListener("click",loadOrders);
document.getElementById("logout").addEventListener("click",async()=>{
  try{await request("/api/operator/logout",{});orders.replaceChildren();showMessage("تم تسجيل الخروج.")}
  catch(error){showMessage(error.message)}
});

loadOrders();

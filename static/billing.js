(() => {
  const $ = (id) => document.getElementById(id);
  let currentCurrency='NGN';
  async function api(path, options={}) {
    const response = await fetch('/api/billing'+path, {credentials:'same-origin', ...options, headers:{...(options.headers||{}), ...(options.method && options.method!=='GET' ? {'X-CSRF-Token': readCookie('procureai_csrf')} : {})}});
    const data = await response.json().catch(()=>({}));
    if (!response.ok) throw new Error(data.detail || 'Billing request failed');
    return data;
  }
  function readCookie(name){return document.cookie.split('; ').find(x=>x.startsWith(name+'='))?.split('=').slice(1).join('=')||''}
  function money(amount,currency){return new Intl.NumberFormat(undefined,{style:'currency',currency:currency||'NGN',maximumFractionDigits:2}).format((amount||0)/100)}
  function renderPlans(plans, currency, checkoutEnabled){
    $('planList').innerHTML=plans.map(plan=>{
      const price=plan.prices[currency];
      const comingSoon=plan.code==='accounting_firm';
      const available=Boolean(price) && !['enterprise','accounting_firm'].includes(plan.code);
      const label=comingSoon?'Coming soon':(checkoutEnabled&&available?(currency==='USD'?'Subscribe monthly':'Pay monthly'):'Checkout unavailable');
      return '<article class="billing-plan"><h3>'+escapeHtml(plan.name)+'</h3><strong>'+(price?escapeHtml(price.display):'Custom')+'</strong><p>'+escapeHtml(plan.description)+'</p><ul>'+plan.features.map(f=>'<li>'+escapeHtml(f)+'</li>').join('')+'</ul><button class="btn btn-ghost" data-plan-code="'+escapeHtml(plan.code)+'" '+(!checkoutEnabled||!available?'disabled':'')+'>'+label+'</button></article>';
    }).join('');
  }
  function escapeHtml(value){return String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
  async function load(){
    $('billingMessage').textContent='';
    try{
      const [plans,sub,usage,history]=await Promise.all([api('/plans'),api('/subscription'),api('/usage'),api('/history')]);
      currentCurrency=sub.subscription.currency;
      renderPlans(plans.plans, currentCurrency, plans.checkout_enabled);
      const s=sub.subscription;
      $('currentPlan').textContent=s.plan_name;
      $('subscriptionStatus').innerHTML='<span class="billing-status">'+escapeHtml(s.status)+'</span> · '+(s.status==='trialing'?'Trial ends '+new Date(s.trial_ends_at).toLocaleDateString():s.currency+' billing');
      $('cancelSubscription').hidden=!['trialing','active'].includes(s.status);
      $('usageValue').textContent=usage.invoice_limit===null?usage.invoices_processed+' processed':usage.invoices_processed+' / '+usage.invoice_limit;
      $('usageDescription').textContent=usage.remaining===null?'Custom invoice allowance':usage.remaining+' invoices remaining this month';
      $('paymentHistory').innerHTML=history.payments.length?'<table class="billing-table"><thead><tr><th>Date</th><th>Amount</th><th>Status</th><th>Reference</th></tr></thead><tbody>'+history.payments.map(p=>'<tr><td>'+escapeHtml(new Date(p.created_at).toLocaleDateString())+'</td><td>'+escapeHtml(money(p.amount_minor,p.currency))+'</td><td>'+escapeHtml(p.status)+'</td><td>'+escapeHtml(p.provider_payment_id||'Manual payment')+'</td></tr>').join('')+'</tbody></table>':'No payments recorded yet.';
    }catch(error){$('billingMessage').textContent=error.message; if(error.message.includes('Authentication')) $('billingMessage').textContent='Please sign in to manage your organisation billing.';}
  }
  $('planList').addEventListener('click',async(event)=>{
    const button=event.target.closest('[data-plan-code]');
    if(!button||button.disabled)return;
    button.disabled=true;
    button.textContent='Preparing secure checkout…';
    try{
      const result=await api('/checkout',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({plan_code:button.dataset.planCode,currency:currentCurrency,interval:'month'})});
      window.location.assign(result.checkout_url);
    }catch(error){
      $('billingMessage').textContent=error.message;
      button.disabled=false;
      button.textContent='Try checkout again';
    }
  });
  $('refreshBilling').addEventListener('click',load);
  $('cancelSubscription').addEventListener('click',async()=>{if(!confirm('Record a cancellation request for this subscription?'))return;try{await api('/cancel',{method:'POST'});await load()}catch(e){$('billingMessage').textContent=e.message}});
  load();
})();
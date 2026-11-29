(()=>{const root=document.getElementById('withings-overview');if(!root)return;
fetch('/api/v1/health/summary?period=7',{cache:'no-store'}).then(r=>{if(!r.ok)throw Error();return r.json()}).then(({data})=>{
for(const [label,key,unit] of [['Expenditure','total','kcal'],['Steps','steps',''],['Sleep','sleep_hours','h'],['Sleeping HR','sleep_hr','bpm']]){
const r=[...data.rows].reverse().find(x=>!x.partial&&x[key]!=null);
const card=document.createElement('article');card.className='metric';
const a=document.createElement('span');a.textContent=label;const b=document.createElement('strong');b.textContent=r?Number(r[key]).toLocaleString('en-AU',{maximumFractionDigits:1})+' '+unit:'Unavailable';
const c=document.createElement('small');c.textContent=r?'Withings · '+r.date:'No recent observation';card.append(a,b,c);root.append(card);
}}).catch(()=>{root.textContent='Health data unavailable; open Health for details.'})})();
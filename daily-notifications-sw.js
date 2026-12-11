'use strict';
importScripts('./daily-notifications-state.js');
const alertState=globalThis.BTCAlertState;
self.addEventListener('install',event=>event.waitUntil(self.skipWaiting()));
self.addEventListener('activate',event=>event.waitUntil((async()=>{await self.clients.claim();try{if(await alertState.read('preference')===true)await alertState.locked(()=>alertState.reconcile(self.registration));}catch{await alertState.retry(self.registration);}})()));
self.addEventListener('pushsubscriptionchange',event=>event.waitUntil((async()=>{try{await alertState.locked(()=>alertState.reconcile(self.registration,{oldSubscription:event.oldSubscription,newSubscription:event.newSubscription}));}catch{await alertState.diagnostic('background-renewal-failed');await alertState.retry(self.registration);}})()));
self.addEventListener('sync',event=>{if(event.tag===alertState.SYNC)event.waitUntil(alertState.locked(()=>alertState.reconcile(self.registration)));});
const FG_CATEGORIES=[['Excessive Fear',0,12,'#b91c1c'],['Extreme Fear',13,25,'#ef4444'],['Fear',26,46,'#f97316'],['Neutral',47,54,'#eab308'],['Greed',55,75,'#84cc16'],['Extreme Greed',76,79,'#16a34a'],['Excessive Greed',80,100,'#047857']];
function drawFgNotificationMeter(ctx,value,color){
 ctx.save();ctx.scale(192/76,192/76);ctx.translate(38,38);ctx.scale(1.2,1.2);ctx.translate(-38,-38);
 ctx.lineWidth=5;ctx.lineCap='round';
 ctx.beginPath();ctx.arc(38,37,27,Math.PI,2*Math.PI);ctx.strokeStyle='#4b4e55';ctx.stroke();
 if(value>0){ctx.beginPath();ctx.arc(38,37,27,Math.PI,Math.PI+Math.PI*value/100);ctx.strokeStyle=color;ctx.stroke();}
 ctx.textAlign='center';ctx.textBaseline='alphabetic';
 ctx.font='400 10px Arial, sans-serif';ctx.fillStyle='#a9adb4';ctx.fillText('F&G',38,29);
 ctx.font='750 29px Arial, sans-serif';ctx.fillStyle=color;ctx.fillText(String(value),38,56);
 ctx.restore();
}
async function numberIcon(value){
 const category=FG_CATEGORIES.find(([,lo,hi])=>value>=lo&&value<=hi);if(!category)throw new Error('Invalid F&G value');
 const canvas=new OffscreenCanvas(192,192);drawFgNotificationMeter(canvas.getContext('2d'),value,category[3]);
 const bytes=new Uint8Array(await (await canvas.convertToBlob({type:'image/png'})).arrayBuffer());let binary='';for(const byte of bytes)binary+=String.fromCharCode(byte);return 'data:image/png;base64,'+btoa(binary);
}
let displayQueue=Promise.resolve();
function displayPush(task){const next=displayQueue.then(task,task);displayQueue=next.catch(()=>{});return next;}
self.addEventListener('push',event=>event.waitUntil(displayPush(async()=>{
 if(!event.data)return;const p=event.data.json();
 // Do not suppress legacy subscribers; only an explicit OFF blocks display.
 try{if(await alertState.read('preference')===false)return;}catch{}
 if(typeof p.body!=='string'||!Number.isInteger(p.fg)||p.fg<0||p.fg>100||!/^\d{4}-\d{2}-\d{2}$/.test(p.date))return;
 if(p.date!==new Date().toISOString().slice(0,10))return;
 // Durable duplicate protection also covers a previously dismissed notification.
 try{if(await alertState.read('lastDisplayedDate')===p.date)return;}catch{}
 await alertState.diagnostic('push-received',{date:p.date});
 const previous=await self.registration.getNotifications({tag:'btc-fg-daily'});if(previous.some(n=>n.data?.date===p.date))return;
 let icon;try{icon=await numberIcon(p.fg);}catch{icon=new URL('./icon-192.png',self.registration.scope).href;}
 try{await self.registration.showNotification('Signal:',{body:p.body,icon,tag:'btc-fg-daily',renotify:true,requireInteraction:true,data:{date:p.date}});try{await alertState.write('lastDisplayedDate',p.date);}catch{}await alertState.diagnostic('push-displayed',{date:p.date});}catch(error){await alertState.diagnostic('push-display-failed',{date:p.date});throw error;}
})));
self.addEventListener('notificationclick',event=>{event.notification.close();event.waitUntil((async()=>{const target=new URL('./index.html',self.registration.scope).href;const windows=await self.clients.matchAll({type:'window',includeUncontrolled:true});const existing=windows.find(c=>c.url===target||c.url===self.registration.scope);if(existing)return existing.focus();return self.clients.openWindow(target);})());});

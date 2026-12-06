'use strict';
self.addEventListener('install',event=>event.waitUntil(self.skipWaiting()));
self.addEventListener('activate',event=>event.waitUntil(self.clients.claim()));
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
self.addEventListener('push',event=>event.waitUntil((async()=>{
 if(!event.data)return;const p=event.data.json();
 if(typeof p.body!=='string'||!Number.isInteger(p.fg)||p.fg<0||p.fg>100||!/^\d{4}-\d{2}-\d{2}$/.test(p.date))return;
 if(p.date!==new Date().toISOString().slice(0,10))return;
 const previous=await self.registration.getNotifications({tag:'btc-fg-daily'});if(previous.some(n=>n.data?.date===p.date))return;
 let icon;try{icon=await numberIcon(p.fg);}catch{icon=new URL('./icon-192.png',self.registration.scope).href;}
 await self.registration.showNotification('Signal:',{body:p.body,icon,tag:'btc-fg-daily',renotify:true,requireInteraction:true,data:{date:p.date}});
})()));
self.addEventListener('notificationclick',event=>{event.notification.close();event.waitUntil((async()=>{const target=new URL('./index.html',self.registration.scope).href;const windows=await self.clients.matchAll({type:'window',includeUncontrolled:true});const existing=windows.find(c=>c.url===target||c.url===self.registration.scope);if(existing)return existing.focus();return self.clients.openWindow(target);})());});

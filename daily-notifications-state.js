/* Shared durable preference and subscription reconciliation for page and service worker. */
(()=>{
'use strict';
const STORE='state', DB='btc-fg-alert-preferences-v1', SYNC='btc-fg-alert-repair';
let dbPromise, tail=Promise.resolve();
function db(){if(!dbPromise)dbPromise=new Promise((resolve,reject)=>{const req=indexedDB.open(DB,1);req.onupgradeneeded=()=>req.result.createObjectStore(STORE);req.onsuccess=()=>resolve(req.result);req.onerror=()=>reject(req.error);}).catch(e=>{dbPromise=null;throw e;});return dbPromise;}
async function read(key){const d=await db();return new Promise((resolve,reject)=>{const t=d.transaction(STORE,'readonly'),r=t.objectStore(STORE).get(key);r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error);});}
async function write(key,value){const d=await db();return new Promise((resolve,reject)=>{const t=d.transaction(STORE,'readwrite');t.objectStore(STORE).put(value,key);t.oncomplete=resolve;t.onabort=()=>reject(t.error||new Error('Notification preference storage failed'));t.onerror=()=>reject(t.error);});}
function locked(task){if(globalThis.navigator?.locks)return navigator.locks.request('btc-fg-alert-reconcile',task);const next=tail.then(task,task);tail=next.catch(()=>{});return next;}
async function fingerprint(s){if(!s?.endpoint)return null;const bytes=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(s.endpoint));return Array.from(new Uint8Array(bytes).slice(0,8),v=>v.toString(16).padStart(2,'0')).join('');}
async function diagnostic(event,extra={}){try{await write(event.startsWith('push-')?'delivery':'health',{event,at:new Date().toISOString(),...extra});}catch{}}
async function configuration(reg){const res=await fetch(new URL('daily-notifications-config.json',reg.scope),{cache:'no-store',signal:AbortSignal.timeout(15000)});if(!res.ok)throw new Error('Notification service not configured.');const config=await res.json(),u=new URL(config.server);if(u.protocol!=='https:'||u.username||u.password||u.search||u.hash)throw new Error('Invalid notification service URL.');const server=u.href.replace(/\/$/,'');const key=(await call(server,'/key')).publicKey;const raw=atob(key.replace(/-/g,'+').replace(/_/g,'/')+'='.repeat((4-key.length%4)%4)),publicKey=Uint8Array.from(raw,c=>c.charCodeAt(0));if(publicKey.length!==65)throw new Error('Invalid notification service key.');return {server,options:{userVisibleOnly:true,applicationServerKey:publicKey}};}
async function call(server,path,body){const r=await fetch(server+path,{method:body===undefined?'GET':'POST',headers:body===undefined?{}:{'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body),cache:'no-store',signal:AbortSignal.timeout(15000)});if(!r.ok)throw new Error('Notification service unavailable ('+r.status+').');return r.json();}
async function status(server,s){const result=await call(server,'/status',s);if(typeof result.enabled!=='boolean')throw new Error('Invalid subscription status.');return result.enabled;}
async function retry(reg){try{if(reg.sync)await reg.sync.register(SYNC);}catch{}}
function equal(a,b){return !!a&&!!b&&a.endpoint===b.endpoint&&a.keys?.p256dh===b.keys?.p256dh&&a.keys?.auth===b.keys?.auth;}
async function reconcile(reg,{oldSubscription=null,newSubscription=null}={}){
 let pref=await read('preference'), sub=await reg.pushManager.getSubscription(), saved=await read('subscription');
 if(!sub&&newSubscription)sub=newSubscription;
 // Explicit OFF must also stop local delivery even if the server is temporarily unreachable.
 if(pref===false){
  if(sub){await write('subscription',sub.toJSON());saved=sub.toJSON();await sub.unsubscribe();if(await reg.pushManager.getSubscription())throw new Error('Browser did not release the push subscription.');}
  if(saved){const {server}=await configuration(reg);await call(server,'/unsubscribe',saved);if(await status(server,saved))throw new Error('Could not confirm alerts disabled.');await write('subscription',null);}
  await diagnostic('disabled');return {enabled:false,healthy:false,message:''};
 }
 const {server,options}=await configuration(reg);
 if(pref===undefined){
  const legacy=oldSubscription?.toJSON()||sub?.toJSON();
  // Migrate only an existing server-confirmed ON. An absent legacy record cannot prove consent.
  pref=!!legacy&&await status(server,legacy);
  // Do not persist inferred OFF: only a manual choice can permanently set OFF.
  if(pref){await write('preference',true);await write('subscription',legacy);saved=legacy;}
  else return {enabled:false,healthy:false,message:''};
 }
 if(await reg.pushManager.permissionState(options)!=='granted'){
  await diagnostic('permission-blocked');return {enabled:true,healthy:false,message:'Daily alerts are ON. Allow notifications in Android or Chrome settings.'};
 }
 let current=sub?.toJSON(), registered=current?await status(server,current):false;
 // A previously registered endpoint that disappeared on the server may have expired.
 // Replace it rather than repeatedly registering the same dead endpoint.
 if(sub&&!registered&&equal(current,saved)){
  await diagnostic('renewing-expired',{id:await fingerprint(current)});await write('lastRenewal',{at:new Date().toISOString(),id:await fingerprint(current)});
  await sub.unsubscribe();sub=await reg.pushManager.getSubscription();current=sub?.toJSON()||null;if(sub&&equal(current,saved))throw new Error('Browser did not release the expired push subscription.');
 }
 if(!sub){sub=await reg.pushManager.subscribe(options);current=sub.toJSON();registered=false;}
 if(await read('preference')!==true)return {enabled:false,healthy:false,message:''};
 if(!registered){await call(server,'/subscribe',current);if(!await status(server,current))throw new Error('The notification server did not confirm your subscription.');}
 // Store the new valid endpoint first. Cleanup of an old endpoint must not block delivery.
 await write('subscription',current);
 const old=oldSubscription?.toJSON()||saved;
 if(old&&!equal(old,current)){try{await call(server,'/unsubscribe',old);}catch{}}
 const id=await fingerprint(current);await diagnostic('connected',{id});
 return {enabled:true,healthy:true,message:'Daily alerts enabled.',id};
}
globalThis.BTCAlertState={read,write,locked,reconcile,retry,diagnostic,fingerprint,SYNC};
})();

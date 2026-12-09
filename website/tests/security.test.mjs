import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import {readFile} from 'node:fs/promises';
import {createHmac} from 'node:crypto';
const dir=new URL('../',import.meta.url); const code=await readFile(new URL('site/_worker.js',dir),'utf8');
const {default:worker}=await import('data:text/javascript;base64,'+Buffer.from(code).toString('base64'));
const db=new DatabaseSync(':memory:'); db.exec('CREATE TABLE snapshots(guild_id TEXT PRIMARY KEY,name TEXT NOT NULL,payload TEXT NOT NULL,updated INTEGER NOT NULL); CREATE TABLE sessions(token_hash TEXT PRIMARY KEY,user_json TEXT,guild_json TEXT,expires INTEGER);');
const migrate=await readFile(new URL('migration.sql',dir),'utf8');db.exec(migrate);db.exec(migrate);
const env={SITE_ORIGIN:'https://test.pages.dev',SESSION_KEY:'ab'.repeat(32),SYNC_GUILDS:'123',SYNC_SECRET:'secret'.repeat(8),DISCORD_CLIENT_ID:'123',DISCORD_CLIENT_SECRET:'client-secret',DB:{prepare(sql){return {bind(...args){return {async first(){return db.prepare(sql).get(...args)},async all(){return {results:db.prepare(sql).all(...args)}},async run(){return db.prepare(sql).run(...args)}}}}}},ASSETS:{async fetch(){return new Response('<html>Test</html>')}}};
let membership=true, roles=['555'], revoked=0, calls=0, redirectToken=false;globalThis.fetch=async (url,opts)=>{calls++; assert.equal(opts.redirect,'manual'); const path=new URL(url).pathname; if(path.endsWith('/oauth2/token/revoke')){revoked++;return new Response('ok')};if(path.endsWith('/oauth2/token'))return redirectToken ? new Response(null,{status:302,headers:{Location:'https://example.invalid/'}}) : Response.json({access_token:'sensitive-access-token'});if(path.endsWith('/users/@me'))return Response.json({id:'999',username:'Tester'});if(path.endsWith('/users/@me/guilds'))return Response.json(membership?[{id:'123',name:'Club'}]:[]);if(path.endsWith('/member'))return Response.json({roles});throw Error('Unexpected fetch')};
const send=(path,opts={})=>worker.fetch(new Request(env.SITE_ORIGIN+path,{...opts,headers:{'CF-Connecting-IP':'192.0.2.1',...opts.headers}}),env);
const data={guild:'123',name:'Club',competitions:[{key:'main',label:'Main'}],players:[{id:'456',name:'Player',competition:'main',runs:20,balls:5,wickets:1,bowled:6,catches:1,matches:1,conceded:15,dismissals:1,trend:[20],private:'not exported'}],teams:[{id:'1',name:'Club',members:['Player']}],matches:[{id:'match',a:'A',b:'B',status:'done',start:1796838996.5}],commands:[]};
const ts=Math.floor(Date.now()/1000);function signed(d,t=ts,k=env.SYNC_SECRET,g=d.guild){const body=JSON.stringify(d);return {method:'POST',headers:{'Content-Type':'application/json','X-GM-Guild':g,'X-GM-Time':String(t),'X-GM-Signature':createHmac('sha256',k).update(g+'\n'+t+'\n'+body).digest('hex')},body}}
let count=0;const eq=(a,b)=>{assert.equal(a,b);count++};
eq((await send('/api/sync',signed(data,ts,'bad'))).status,401);
eq((await send('/api/sync',signed(data,ts-300))).status,401);
eq((await send('/api/sync',signed({...data,guild:'124'}))).status,401);
eq((await send('/api/sync',signed({...data,players:[{...data.players[0],runs:-1}]}))).status,400);
eq((await send('/api/sync',signed(data))).status,200);
eq((await send('/api/sync',signed(data))).status,409);
eq(JSON.parse(db.prepare('SELECT payload FROM snapshots').get().payload).players[0].private,undefined);
eq((await send('/api/snapshot?guild=123')).status,401);
eq((await send('/api/callback?state=x&code=x')).status,400);
const login=await send('/api/login');eq(login.status,303);const state=new URL(login.headers.get('Location')).searchParams.get('state');eq(new URL(login.headers.get('Location')).searchParams.get('scope').includes('guilds.members.read'),true);
redirectToken=true;const callsBefore=calls;eq((await send('/api/callback?state='+state+'&code=redirect-test',{headers:{Cookie:'__Host-gm_state='+state}})).status,500);eq(calls,callsBefore+1);eq(db.prepare('SELECT COUNT(*) AS n FROM secure_sessions').get().n,0);redirectToken=false;
const cb=await send('/api/callback?state='+state+'&code=valid',{headers:{Cookie:'__Host-gm_state='+state}});eq(cb.status,303);const raw=cb.headers.getSetCookie().find(x=>x.startsWith('__Host-gm_session=')).split(';')[0];const headers={Cookie:raw};
eq(db.prepare('SELECT token_cipher FROM secure_sessions').get().token_cipher.includes('sensitive-access-token'),false);
eq((await send('/api/me',{headers})).status,200);
eq((await send('/api/snapshot?guild=124',{headers})).status,403);
let r=await send('/api/snapshot?guild=123',{headers});eq(r.status,200);eq((await r.json()).players[0].id,undefined);eq(r.headers.get('Cache-Control'),'no-store');eq(r.headers.get('X-Frame-Options'),'DENY');
membership=false;eq((await send('/api/snapshot?guild=123',{headers})).status,403);membership=true;
env.WEB_READ_ROLES='{"123":["666"]}';eq((await send('/api/snapshot?guild=123',{headers})).status,403);roles.push('666');eq((await send('/api/snapshot?guild=123',{headers})).status,200);
env.WEB_PRIVACY='{"123":"masked"}';const masked=await (await send('/api/snapshot?guild=123',{headers})).json();eq(masked.players[0].name.startsWith('Player '),true);eq(masked.teams[0].members.length,0);eq(masked.players[0].trend.length,0);
// Owner-only dashboard regression cases.
eq((await send('/api/admin/overview')).status,401);
eq((await send('/admin')).status,303);
eq((await send('/admin.html',{headers})).status,404);
const changes={guild:'123',enabled:false,mask:true,extra_roles:[]};
const postPolicy=(value=changes,origin=env.SITE_ORIGIN,h=headers)=>send('/api/admin/policy',{method:'POST',headers:{...h,Origin:origin,'Content-Type':'application/json'},body:JSON.stringify(value)});
eq((await send('/api/admin/overview',{headers})).status,403);
eq((await send('/admin',{headers})).status,403);
eq((await postPolicy()).status,403);
env.WEB_ADMIN_IDS='888';eq((await postPolicy()).status,403);
env.WEB_ADMIN_IDS='999';
eq((await (await send('/api/me',{headers})).json()).admin,true);
const page=await send('/admin',{headers});eq(page.status,200);eq((await page.text()).includes('Control room'),true);eq(page.headers.get('Cache-Control'),'no-store');
const ov=await send('/api/admin/overview',{headers});eq(ov.status,200);const dashboard=await ov.json();eq(dashboard.health.database,'ok');eq(dashboard.servers[0].players,1);eq(dashboard.sessions.active,1);eq(dashboard.storage.snapshot_count,1);eq(dashboard.traffic.length>0,true);eq(dashboard.events.length>0,true);eq(JSON.stringify(dashboard).includes('sensitive-access-token'),false);eq(JSON.stringify(dashboard).includes(env.SYNC_SECRET),false);
eq((await postPolicy(changes,'https://bad.invalid')).status,403);eq((await postPolicy({...changes,guild:'124'})).status,400);eq((await postPolicy({...changes,extra_roles:['not-an-id']})).status,400);
eq((await postPolicy()).status,200);eq((await send('/api/snapshot?guild=123',{headers})).status,403);
eq((await send('/api/admin/overview',{headers})).status,200); // owner can recover paused read access
// Additional role requirements cannot override environment roles.
eq((await postPolicy({...changes,enabled:true,extra_roles:['777']})).status,200);eq((await send('/api/snapshot?guild=123',{headers})).status,403);
roles.push('777');eq((await send('/api/snapshot?guild=123',{headers})).status,200);
roles=roles.filter(x=>x!=='666');eq((await send('/api/snapshot?guild=123',{headers})).status,403);roles.push('666');
eq((await postPolicy({...changes,enabled:true,mask:false,extra_roles:[]})).status,200);
const after=await (await send('/api/snapshot?guild=123',{headers})).json();eq(after.players[0].name.startsWith('Player '),true); // base mask remains

eq((await send('/api/logout',{method:'POST',headers})).status,403);eq((await send('/api/logout',{method:'POST',headers:{...headers,Origin:env.SITE_ORIGIN}})).status,200);eq(revoked,1);eq((await send('/api/snapshot?guild=123',{headers})).status,401);
eq((await send('/.env')).status,404);eq((await send('/migration.sql')).status,404);eq((await send('/')).headers.get('Permissions-Policy').includes('camera=()'),true);
for(let i=0;i<11;i++)await send('/api/login');eq((await send('/api/login')).status,429);
eq((await send('/api/me',{method:'POST'})).status,405);env.SYNC_GUILDS='123,124';eq((await send('/api/sync',signed(data,ts+1))).status,401);env.SYNC_KEYS=JSON.stringify({'123':env.SYNC_SECRET,'124':'b'.repeat(40)});eq((await send('/api/sync',signed(data,ts+1))).status,200);
const asset=await send('/fx.js');eq(asset.status,200);eq(asset.headers.get('Content-Security-Policy').includes("script-src 'self'"),true);eq((await send('/.env')).status,404);eq((await send('/_worker.js')).status,404);
eq((await send('/logo.png')).status,200);
eq((await send('/logo.png',{method:'POST'})).status,404);
eq((await send('/private.json')).status,404);
eq((await send('/logo.png')).headers.get('X-Content-Type-Options'),'nosniff');
console.log(`${count} security assertions passed (SQLite and mocked Discord)`);

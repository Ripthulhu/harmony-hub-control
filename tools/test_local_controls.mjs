import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
const source=fs.readFileSync(new URL('../payload/www/app.js',import.meta.url),'utf8');
new vm.Script(source);
const code=source.slice(source.indexOf('async function tap('),source.indexOf('function drawer()'));
function setup({delayQueue=false,device={id:'tv',transport:'ir'},command='VolumeUp'}={}){
  let now=0, sequence=0, failRenew=false, queue, finish;
  const timers=new Map(), calls=[], handlers={}, globals={}, state={online:true,hold:null,devices:[device]};
  const button={dataset:{device:device.id,command},classList:{add(){},remove(){}},setAttribute(){},setPointerCapture(){},
    getBoundingClientRect:()=>({left:0,top:0,right:60,bottom:60}),addEventListener:(name,fn)=>handlers[name]=fn};
  const schedule=(fn,ms,repeat=false)=>{timers.set(++sequence,{fn,at:now+ms,ms,repeat});return sequence;};
  const surface={hidden:false,addEventListener:(name,fn)=>globals[name]=fn};
  const context=vm.createContext({state,Date:{now:()=>now},notice(){},root:{querySelectorAll:()=>[button]},window:surface,document:surface,
    setTimeout:(fn,ms)=>schedule(fn,ms),clearTimeout:id=>timers.delete(id),
    setInterval:(fn,ms)=>schedule(fn,ms,true),clearInterval:id=>timers.delete(id),
    api:async(path,body)=>{
      calls.push({path,...body});
      if(body.action==='keepalive'&&failRenew)throw Error('offline');
      if(body.mode==='hold'&&delayQueue)return new Promise(resolve=>queue=resolve);
      return {id:'operation-1'};
    },operation:()=>new Promise((resolve,reject)=>finish={resolve,reject})});
  vm.runInContext(code+'\nbindCommands(root);',context);
  const flush=async()=>{for(let i=0;i<12;i++)await Promise.resolve();};
  async function advance(ms){
    const end=now+ms;
    while(true){
      const due=[...timers].filter(([,t])=>t.at<=end).sort((a,b)=>a[1].at-b[1].at)[0];
      if(!due)break;
      const [id,t]=due;now=t.at;
      if(t.repeat)t.at+=t.ms;else timers.delete(id);
      t.fn();await flush();
    }
    now=end;await flush();
  }
  function event(type,props={}){handlers[type]?.({button:0,pointerId:1,key:'Enter',repeat:false,clientX:30,clientY:30,preventDefault(){},...props});}
  return {event,advance,flush,calls,state,timers,surface,
    surfaceEvent:type=>globals[type]?.(),failRenew:()=>failRenew=true,
    finish:async(error=false)=>{error?finish.reject(Error('failed')):finish.resolve({state:'completed'});await flush();},
    queued:async()=>{queue({id:'operation-1'});await flush();}};
}
let t=setup();t.event('pointerdown');await t.advance(100);t.event('pointerup');t.event('click');await t.flush();
assert.equal(t.calls.filter(c=>c.path==='commands/send').length,1);
assert.equal(t.calls[0].mode,'tap');
for(const stop of ['pointerup','keyup','pointercancel','lostpointercapture','blur','pointermove']){
  t=setup();t.event(stop==='keyup'?'keydown':'pointerdown');await t.advance(1600);
  assert.equal(t.calls[0].mode,'hold');
  t.event(stop,stop==='pointermove'?{clientX:100}:{});if(stop==='pointerup'||stop==='keyup')t.event('click');await t.flush();
  assert.equal(t.state.hold,null);
  assert.equal(t.calls.filter(c=>c.action==='cancel').length,1);
  assert.equal(t.calls.filter(c=>c.path==='commands/send').length,1,'release must not send an extra tap');
}
console.log('New remote: touch, keyboard, long-hold release, pointer cancellation and synthetic-click suppression passed');

for(const stop of ['blur','pagehide','visibilitychange']){
  t=setup();t.event('pointerdown');await t.advance(550);
  assert.equal(t.calls.filter(c=>c.action==='keepalive').length,1);
  t.surface.hidden=true;t.surfaceEvent(stop);await t.advance(1000);
  assert.equal(t.calls.filter(c=>c.action==='cancel').length,1,stop);
  assert.equal(t.timers.size,0);
}
t=setup({delayQueue:true});t.event('pointerdown');await t.advance(300);t.event('pointerup');await t.queued();
assert.equal(t.calls.filter(c=>c.action==='cancel').length,1);
assert.equal(t.calls.filter(c=>c.mode==='tap').length,0);
assert.equal(t.timers.size,0);
t=setup();t.event('pointerdown');await t.advance(300);t.failRenew();await t.advance(250);
assert.equal(t.state.hold,null);assert.equal(t.calls.filter(c=>c.action==='cancel').length,1);
assert.equal(t.timers.size,0);
for(const error of [false,true]){
  t=setup();t.event('pointerdown');await t.advance(300);await t.finish(error);t.event('pointerup');await t.flush();
  assert.equal(t.state.hold,null);assert.equal(t.timers.size,0);
  assert.equal(t.calls.filter(c=>c.mode==='tap').length,0);
}
t=setup();t.state.online=false;t.event('pointerdown');await t.advance(1000);t.event('pointerup');await t.flush();
assert.equal(t.calls.length,0);
t=setup();t.event('pointerdown');t.event('pointermove',{clientX:100});await t.advance(1000);
assert.equal(t.calls.length,0);
console.log('Hold renewal failure, queued-release race, hidden pages, completion/failure and offline controls passed');

const remoteCode=source.slice(source.indexOf('const norm ='),source.indexOf('function renderRemote()'));
const remote=vm.createContext({state:{devices:[{id:'tv',commands:[{name:'VolumeUp'}]}],config:{activities:[{id:'watch',buttons:[{slot:'volumeup',deviceId:'tv',command:'VolumeUp',label:'Volume'}]}]}},readLocal:key=>key==='harmony-activity'?'watch':'tv',escape:s=>String(s),icon:s=>s});
vm.runInContext(remoteCode,remote);
assert.match(vm.runInContext('remoteButton("volumeup",activeDevice())',remote),/data-command="VolumeUp" data-device="tv"/);
assert.equal(vm.runInContext('remoteButton("ok",activeDevice())',remote),'');
console.log('Activity remote assignments target the saved device and hide unassigned controls');
vm.runInContext("state.config.activities=[];state.devices[0].commands=[{name:'Vol_dn'},{name:'Ch_next'},{name:'Ch_prev'}]",remote);
for(const [slot,command] of [['volumedown','Vol_dn'],['channelup','Ch_next'],['channeldown','Ch_prev']]){
  assert.match(vm.runInContext(`remoteButton('${slot}',activeDevice())`,remote),new RegExp(`data-command="${command}"`));
}
console.log('Imported LG volume-down and channel command aliases resolve correctly');
vm.runInContext("state.devices[0].commands=[{name:'Power On'},{name:'Power Off'}]",remote);
assert.match(vm.runInContext('remoteButton("poweron",activeDevice())',remote),/>On<\/span>/);
assert.match(vm.runInContext('remoteButton("poweroff",activeDevice())',remote),/>Off<\/span>/);

const ui=vm.createContext({escape:value=>String(value).replaceAll('&','&amp;').replaceAll('<','&lt;'),icon:()=>'',deviceOptions:()=>'<option>TV</option>',commandOptions:()=>'<option>Power</option>'});
vm.runInContext(source.slice(source.indexOf('function deviceTypeOptions('),source.indexOf('const norm =')),ui);
assert.match(vm.runInContext('deviceTypeOptions("TV & projector")',ui),/<option selected>TV &amp; projector<\/option>/);
assert.equal((vm.runInContext('deviceTypeOptions("Television")',ui).match(/>Television</g)||[]).length,1);
vm.runInContext(source.slice(source.indexOf('function activityStep('),source.indexOf('function renderActivityEditor(')),ui);
const delay=vm.runInContext('activityStep({deviceId:"",delayMs:500},"steps",0)',ui);
assert.match(delay,/Delay \(ms\)/);assert.doesNotMatch(delay,/data-key="command"|data-key="role"/);
const action=vm.runInContext('activityStep({deviceId:"tv",delayMs:500,role:"power-on"},"steps",0)',ui);
assert.match(action,/Delay after \(ms\)/);assert.match(action,/value="power-on" selected/);

const inputs=Object.fromEntries(['learn-mode','learn-name','learn-raw','learn-code','learn-protocol','save-learned'].map(id=>[id,{value:''}]));
ui.$=id=>inputs[id];
vm.runInContext(source.slice(source.indexOf('function updateLearnSave('),source.indexOf('function renderLearn(')),ui);
function canSave(mode,name,raw='',code='',protocol='2'){
  for(const [id,value] of Object.entries({'learn-mode':mode,'learn-name':name,'learn-raw':raw,'learn-code':code,'learn-protocol':protocol}))inputs[id].value=value;
  vm.runInContext('updateLearnSave()',ui);return !inputs['save-learned'].disabled;
}
assert.equal(canSave('raw','Volume up','9000 4500 560'),true);
assert.equal(canSave('raw','Volume up','','20DF40BF'),false);
assert.equal(canSave('nec','Volume up','','20DF40BF'),true);
assert.equal(canSave('keycode','Volume up','','0020',''),false);
assert.equal(canSave('keycode','Volume up','','0020'),true);
assert.equal(canSave('nec',' ','','20DF40BF'),false);
let routed='settings';ui.state={config:{}};ui.location={hash:'#main'};ui.show=view=>{routed=view;};
inputs.navigation={addEventListener:(name,handler)=>ui.onNavigation=handler};
ui.window={addEventListener:(name,handler)=>ui.onHash=handler};
vm.runInContext(source.slice(source.indexOf("window.addEventListener('hashchange'"),source.indexOf("$('connection').addEventListener")),ui);
ui.onHash();assert.equal(routed,'settings');
ui.location.hash='#devices';ui.onHash();assert.equal(routed,'devices');
ui.onNavigation({target:{closest:()=>({dataset:{view:'devices'}})},preventDefault(){}});assert.equal(routed,'devices');
console.log('Power labels, imported device types, activity fields, manual codes and keyboard skip navigation passed');

vm.runInContext("state.devices[0].commands=['VOL+','VOL-','UP_ARROW','DN_ARROW','LEFT_ARROW','RIGHT_ARROW','ENTER','HOME_MENU','PLAY PAUSE','INPUT-','INPUT+'].map(name=>({name}))",remote);
const layout=JSON.parse(vm.runInContext('JSON.stringify(defaultLayout(activeDevice().commands))',remote));
for(const [slot,name] of [['volumeup','VOL+'],['volumedown','VOL-'],['up','UP_ARROW'],['down','DN_ARROW'],['menu','HOME_MENU'],['play','PLAY PAUSE'],['input','INPUT+']])assert.equal(layout.find(b=>b.slot===slot).command,name);
vm.runInContext('state.config.layouts={tv:[]}',remote);
assert.equal(vm.runInContext('remoteButton("volumeup",activeDevice())',remote),'','explicitly hidden controls must stay hidden');
vm.runInContext(source.slice(source.indexOf('const profileNorm='),source.indexOf('let profileIndex;')),remote);
const matches=vm.runInContext(`findProfiles([
  {type:'blob',path:'Air_Conditioners/Pioneer/Pioneer_AC.ir'},
  {type:'blob',path:'Audio_and_Video_Receivers/Pioneer/Pioneer_VSX_LX52.ir'},
  {type:'blob',path:'_Converted_/Pronto/P/Pioneer/VSX-52.ir'}
],'Pioneer',{manufacturer:'Pioneer',model:'VSX-LX52',type:'Audio'})`,remote);
assert.equal(matches[0].exact,true);assert.equal(matches.length,3);
assert.equal(vm.runInContext(`findProfiles([{type:'blob',path:'SoundBars/Bose/Bose_Solo_5.ir'}],'Bose Solo-5',{manufacturer:'Bose',model:'Solo 5',type:'Audio'}).length`,remote),1);
console.log('Profile ranking, punctuation-insensitive search, receiver aliases and hidden controls passed');

const setupCode=source.slice(source.indexOf('function renderSetupReview()'),source.indexOf('function renderDeviceTest('));
for(const failRefresh of [false,true]){
  const saveCalls=[],fields={'setup-review-back':{},'content':{querySelectorAll:()=>[]},'setup-review':{}};
  const setupState={config:{revision:7},devices:[{id:'2'}],draft:{name:'Receiver',manufacturer:'Pioneer',model:'VSX-LX52',type:'Audio',commands:[{name:'VOL+'}],layout:[],source:'candidate.ir'}};
  const context=vm.createContext({state:setupState,$:id=>fields[id],controls:[],escape:String,setupProgress:()=>'',profileTitle:String,profilePayload:()=>'',mount(){},returnToDevice(){},notice(){},TextEncoder,
    window:{scrollTo(){}},writeLocal(){},show(){},loadDevices:async()=>{},api:async(path,body)=>{saveCalls.push({path,body});if(path==='devices')return {deviceId:'2'};if(failRefresh)throw Error('offline');return {revision:8};}});
  vm.runInContext(setupCode+'\nrenderSetupReview();',context);
  const buttons=[{},{}],form={dataset:{},isConnected:true,querySelectorAll:()=>buttons};
  const event={target:form,submitter:{value:'later'},preventDefault(){}};
  const saving=fields['setup-review'].onsubmit(event);
  await fields['setup-review'].onsubmit(event);await saving;
  assert.equal(saveCalls.filter(c=>c.path==='devices').length,1);
  assert.equal(saveCalls[0].body.action,'create-profile');assert.equal(saveCalls[0].body.revision,7);
  assert.equal(setupState.draft,null,'a saved draft must never be resubmitted after a refresh failure');
  assert.ok(!saveCalls.some(c=>c.path==='commands/send'),'saving never transmits');
}
console.log('Single-save setup, double-submit suppression and refresh-failure handling passed');

const inventory=vm.createContext({state:{devices:[]},api:async path=>({
  'devices':{devices:[{id:'tv',commands:[{name:'VolumeUp'}]}]},
  'bluetooth/devices':{devices:[{id:'kb',commands:[]}]},
  'ip/devices':{devices:[{id:'amp',name:'Denon Receiver',protocol:'denon',host:'192.168.1.50',port:23,mac:'',hasKey:false,commands:[{name:'Power on',payload:'PWON'}]}]}
}[path])});
vm.runInContext(source.slice(source.indexOf('async function loadDevices()'),source.indexOf('function show(')),inventory);
await vm.runInContext('loadDevices()',inventory);
assert.deepEqual(JSON.parse(vm.runInContext('JSON.stringify(state.devices.map(d=>[d.id,d.transport]))',inventory)),[['tv','ir'],['kb','bluetooth'],['amp','ip']]);
assert.equal(vm.runInContext("state.devices.find(d=>d.id==='amp').commands[0].payload",inventory),'PWON');

vm.runInContext(source.slice(source.indexOf('const ipProtocols ='),source.indexOf('function renderDevices()')),remote);
vm.runInContext("state.devices=[{id:'amp',transport:'ip',name:'Denon Receiver',protocol:'denon',host:'192.168.1.50',commands:ipStarters.denon.map(([name])=>({name}))}];state.config={activities:[],layouts:{}}",remote);
const starterLayout=JSON.parse(vm.runInContext('JSON.stringify(defaultLayout(activeDevice().commands))',remote));
for(const [slot,name] of [['poweron','Power on'],['poweroff','Power off'],['volumeup','Volume up'],['volumedown','Volume down'],['mute','Mute']])
  assert.equal(starterLayout.find(b=>b.slot===slot)?.command,name,'denon starters must fill the '+slot+' button');
assert.equal(starterLayout.some(b=>b.slot==='input'),false,'an input choice must not claim the Input button');
assert.match(vm.runInContext('remoteButton("poweron",activeDevice())',remote),/data-command="Power on" data-device="amp"/);
vm.runInContext("state.devices[0].commands=ipStarters.roku.map(([name])=>({name}))",remote);
const rokuLayout=JSON.parse(vm.runInContext('JSON.stringify(defaultLayout(activeDevice().commands))',remote));
for(const [slot,name] of [['up','Up'],['down','Down'],['left','Left'],['right','Right'],['ok','Select'],['back','Back'],['home','Home'],['play','Play'],['rewind','Rewind'],['forward','Fast forward'],['volumeup','Volume up'],['mute','Mute'],['poweron','Power on'],['poweroff','Power off']])
  assert.equal(rokuLayout.find(b=>b.slot===slot)?.command,name,'roku starters must fill the '+slot+' button');
vm.runInContext("state.devices[0].commands=ipStarters.bravia.map(([name])=>({name}))",remote);
const braviaLayout=JSON.parse(vm.runInContext('JSON.stringify(defaultLayout(activeDevice().commands))',remote));
for(const [slot,name] of [['power','Power'],['ok','OK'],['input','Input'],['channelup','Channel up'],['channeldown','Channel down'],['pause','Pause'],['stop','Stop']])
  assert.equal(braviaLayout.find(b=>b.slot===slot)?.command,name,'bravia starters must fill the '+slot+' button');
for(const protocol of Object.keys(vm.runInContext('ipStarters',remote))){
  const names=vm.runInContext(`ipStarters['${protocol}'].map(([name])=>name)`,remote);
  assert.equal(new Set(names).size,names.length,protocol+' starters need unique names');
}
assert.deepEqual(JSON.parse(vm.runInContext('JSON.stringify(ipStarters.wol)',remote)),[['Wake','wake']]);
assert.equal(vm.runInContext(`deviceSubtitle({transport:'ip',protocol:'denon',host:'192.168.1.50'})`,remote),'Network - Denon / Marantz receiver - 192.168.1.50');
assert.equal(vm.runInContext(`deviceSubtitle({transport:'ir',name:'LG C5',manufacturer:'LG',model:'C5'})`,remote),'');
console.log('IP inventory, starter remote buttons and device list subtitle passed');

const ipFieldsContext=vm.createContext({escape:value=>String(value),icon:()=>'',owner:()=>true,
  field:(label,name,value='',type='text',extra='')=>`<input id="${name}" type="${type}" value="${String(value)}" ${extra}>`});
vm.runInContext(source.slice(source.indexOf('const ipProtocols ='),source.indexOf('function renderDevices()')),ipFieldsContext);
vm.runInContext(source.slice(source.indexOf('function ipCommandTools('),source.indexOf('function renderDeviceEditor(')),ipFieldsContext);
assert.match(vm.runInContext(`ipCommandTools({protocol:'denon'})`,ipFieldsContext),/data-action="ip-starters"/);
assert.doesNotMatch(vm.runInContext(`ipCommandTools({protocol:'tcp'})`,ipFieldsContext),/data-action="ip-starters"/);
const ipRows=vm.runInContext(`ipCommandRows({id:'amp',protocol:'denon',host:'192.168.1.50',commands:[{name:'Power on',payload:'PWON'}]})`,ipFieldsContext);
assert.match(ipRows,/data-device="amp" data-command="Power on"/);assert.match(ipRows,/>PWON</);assert.match(ipRows,/data-action="delete-ip-command" data-name="Power on"/);
ipFieldsContext.owner=()=>false;
assert.doesNotMatch(vm.runInContext(`ipCommandRows({id:'amp',protocol:'denon',host:'192.168.1.50',commands:[{name:'Power on',payload:'PWON'}]})`,ipFieldsContext),/data-action="delete-ip-command"|data-action="edit-ip-command"/);
const guestRows=vm.runInContext(`ipCommandRows({id:'amp',protocol:'denon',host:'192.168.1.50',commands:[{name:'Power on'}]})`,ipFieldsContext);
assert.match(guestRows,/>Power on</,'a payload-less command row still shows its name');
assert.ok(!guestRows.includes('profile-source'),'a payload-less command row shows no payload node');
assert.doesNotMatch(vm.runInContext(`ipCommandTools({protocol:'denon'})`,ipFieldsContext),/data-action="ip-command"/,'the control role gets no command tools');
const ipInputs=Object.fromEntries(['ip-protocol','ip-connection-choice','ip-hint','ip-connection','ip-mac-row','ip-mac','ip-key-row','ip-host','ip-port'].map(id=>[id,{}]));
ipFieldsContext.$=id=>ipInputs[id];
for(const [protocol,port] of [['denon','23'],['onkyo','60128'],['roku','8060'],['bravia','80'],['wol','9'],['http','80'],['tcp',''],['udp','']]){
  ipInputs['ip-protocol'].value=protocol;ipInputs['ip-connection-choice'].value='23';ipInputs['ip-port'].value='';
  vm.runInContext('updateIpFields()',ipFieldsContext);
  assert.equal(ipInputs['ip-port'].value,port,protocol+' needs the hub default port');
  assert.equal(ipInputs['ip-host'].required,protocol!=='wol',protocol+' host requirement');
  assert.equal(ipInputs['ip-mac'].required,protocol==='wol',protocol+' MAC requirement');
  assert.equal(ipInputs['ip-mac-row'].hidden,protocol!=='wol');assert.equal(ipInputs['ip-key-row'].hidden,protocol!=='bravia');
  assert.equal(ipInputs['ip-connection'].hidden,protocol!=='denon');
  assert.ok(ipInputs['ip-hint'].textContent.length,protocol+' needs a hint');
}
ipInputs['ip-protocol'].value='denon';ipInputs['ip-connection-choice'].value='8080';ipInputs['ip-port'].value='';
vm.runInContext('updateIpFields()',ipFieldsContext);assert.equal(ipInputs['ip-port'].value,'8080','the denon connection choice sets the port');
ipInputs['ip-port'].value='9000';vm.runInContext('updateIpFields(true)',ipFieldsContext);assert.equal(ipInputs['ip-port'].value,'9000','editing keeps the saved port');
vm.runInContext('bindIpFields()',ipFieldsContext);
assert.equal(typeof ipInputs['ip-protocol'].onchange,'function','the protocol select must be wired on the add form and the edit form');
assert.equal(typeof ipInputs['ip-connection-choice'].onchange,'function','the denon connection select must be wired');
for(const [protocol,port] of [['wol','9'],['bravia','80'],['roku','8060']]){
  ipInputs['ip-protocol'].value=protocol;ipInputs['ip-port'].value='23';ipInputs['ip-hint'].textContent='';
  ipInputs['ip-protocol'].onchange();
  assert.equal(ipInputs['ip-port'].value,port,protocol+' needs the default port after a protocol change');
  assert.equal(ipInputs['ip-mac-row'].hidden,protocol!=='wol',protocol+' needs the MAC row');
  assert.equal(ipInputs['ip-key-row'].hidden,protocol!=='bravia',protocol+' needs the key row');
  assert.ok(ipInputs['ip-hint'].textContent.length,protocol+' needs a hint after a protocol change');
}
for(const id of ['device-name','ip-host','ip-mac','ip-key'])ipInputs[id]={value:'  '};
ipInputs['device-name'].value='  Denon Receiver  ';ipInputs['ip-protocol'].value='denon';ipInputs['ip-host'].value='  192.168.1.50  ';ipInputs['ip-port'].value='23';ipInputs['ip-mac'].value='  AA:BB:CC:DD:EE:FF  ';ipInputs['ip-key'].value='';
const createBody=JSON.parse(vm.runInContext('JSON.stringify(ipDeviceBody())',ipFieldsContext));
assert.deepEqual({action:createBody.action,deviceId:createBody.deviceId,transport:createBody.transport,name:createBody.name,host:createBody.host,mac:createBody.mac},{action:'create',deviceId:'',transport:'ip',name:'Denon Receiver',host:'192.168.1.50',mac:'AA:BB:CC:DD:EE:FF'});
assert.equal(createBody.port,23,'the port is sent as a number');assert.equal(typeof createBody.port,'number');
ipInputs['ip-key'].value='';const updateBody=JSON.parse(vm.runInContext(`JSON.stringify(ipDeviceBody({id:'amp'}))`,ipFieldsContext));
assert.equal(updateBody.action,'update');assert.equal(updateBody.deviceId,'amp');
assert.equal(updateBody.key,'','a blank key is sent as blank so the hub keeps the saved key');
for(const body of [{oldName:'Power on',name:'Power',payload:'PWON'},{action:'import',commands:[{name:'Power on',payload:'PWON'}]},{action:'delete',name:'Power on'}])
  assert.deepEqual(JSON.parse(vm.runInContext(`JSON.stringify(ipCommandsBody({id:'amp'},${JSON.stringify(body)}))`,ipFieldsContext)),{transport:'ip',deviceId:'amp',...body});
assert.match(vm.runInContext(`ipFields({protocol:'bravia',host:'192.168.1.20',port:80,mac:''})`,ipFieldsContext),/id="ip-host" type="text" value="192\.168\.1\.20"/);
assert.match(vm.runInContext(`ipFields({protocol:'wol',host:'255.255.255.255',port:9,mac:'AA:BB:CC:DD:EE:FF'})`,ipFieldsContext),/id="ip-host" type="text" value=""/,'a broadcast host shows as a blank field so the hint stays true');
let ipCommandHtml='';
ipFieldsContext.state={editor:{id:'amp',protocol:'roku',host:'10.0.0.5',commands:[{name:'Home Page',payload:'keypress/Home Page'}]}};
ipFieldsContext.mount=html=>{ipCommandHtml=html;};
ipFieldsContext.$=id=>({'ip-command-name':{value:'Home Page'},'ip-command-payload':{value:'keypress'}})[id]||{};
vm.runInContext(source.slice(source.indexOf('function renderIpCommand('),source.indexOf('function renderIpStarters()')),ipFieldsContext);
vm.runInContext("renderIpCommand('Home Page')",ipFieldsContext);
assert.match(ipCommandHtml,/id="ip-command-payload"[^>]*pattern="\[\^ \]\*"/,'a Roku payload rejects spaces in the form');
assert.match(ipCommandHtml,/id="ip-command-name"[^>]*pattern='\[\^"\\\\\]\*'/,'a command name rejects quotes and backslashes in the form');
console.log('IP protocol fields, bound protocol changes, request bodies and owner-only command rows passed');

for(const press of ['short','long']){
  const ip=setup({device:{id:'amp',transport:'ip'},command:'Power on'});
  ip.event('pointerdown');if(press==='long')await ip.advance(1600);
  ip.event('pointerup');ip.event('click');await ip.flush();await ip.finish();
  const sent=ip.calls.filter(c=>c.path==='commands/send');
  assert.equal(sent.length,1,press+' press sends once');
  assert.deepEqual({transport:sent[0].transport,mode:sent[0].mode,deviceId:sent[0].deviceId,command:sent[0].command},{transport:'ip',mode:'tap',deviceId:'amp',command:'Power on'});
  assert.equal(ip.calls.some(c=>c.mode==='hold'),false,'ip controls must never start a hold');
  assert.equal(ip.state.hold,null);assert.equal(ip.timers.size,0);
}
console.log('IP device: loads from ip/devices, starter names fill remote buttons, taps send transport ip and holds never start');

// Exercise the shipped voice module without opening a network connection.
const assert=require("node:assert/strict");
const {readFileSync}=require("node:fs");
const voice=readFileSync(__dirname+"/../web/voice.js").toString("base64");
const nodes={};
const node=id=>nodes[id]??={};
global.document={documentElement:{lang:"en",dataset:{profile:"preview",spoken:"1"}},getElementById:node};
global.location={host:"offline.invalid"};
let sockets=0,stops=0,closed=0,ws,audio;
const mic={stop(){stops++}};
Object.defineProperty(global,"navigator",{value:{mediaDevices:{
  getUserMedia:async()=>({getTracks:()=>[mic],getAudioTracks:()=>[mic]})
}}});
global.WebSocket=class{
  constructor(){ws=this;sockets++}
  close(){this.onclose()}
};
const passthrough={connect(){return this}};
global.AudioWorkletNode=class{port={close(){}}};
global.AudioContext=class{
  constructor(){audio=this}
  audioWorklet={async addModule(){}};
  currentTime=0;
  outputLatency=0.1;
  state="running";
  async resume(){}
  createMediaStreamSource(){return passthrough}
  createAnalyser(){return passthrough}
  createBuffer(){return {getChannelData:()=>new Float32Array(480)}}
  createBufferSource(){return {...passthrough,start(){},stop(){}}}
  close(){closed++}
};

(async()=>{
  const {mount}=await import("data:text/javascript;base64,"+voice);
  const ended=[],log=[];
  mount("test",(...x)=>ended.push(x),(...x)=>log.push(x),()=>{});
  await node("talk").onclick();
  assert.equal(sockets,0);
  node("agree").checked=true;
  await node("talk").onclick();
  const send=msg=>ws.onmessage({data:JSON.stringify(msg)});
  const frame=value=>ws.onmessage({data:new Int16Array(480).fill(value).buffer});
  const idle=()=>send({signal:"quiet"});
  send({ready_ms:600000});
  send({event:"audio",value:"caller_end"});
  frame(0);
  assert(!log.some(([kind])=>kind==="reply_audio"));
  frame(900);
  frame(900);
  assert.equal(log.filter(([kind])=>kind==="reply_audio").length,1);
  idle(); // still audible
  assert.equal(stops,0);
  audio.currentTime=20;
  send({offer:"Fictional offer"});
  idle();
  assert.equal(stops,0);
  send({outcome:"Declined"});
  frame(0); // silent packets do not extend a call
  idle();
  idle();
  await node("talk").onclick();
  assert.equal(ended.length,1);
  assert.equal(ended[0][1],true);
  assert.match(ended[0][0],/fresh consent/);
  assert.deepEqual([sockets,stops,closed],[1,1,1]);
  console.log("Idle release, one connection, consent and response timing passed.");
})().catch(err=>{console.error(err);process.exit(1)});

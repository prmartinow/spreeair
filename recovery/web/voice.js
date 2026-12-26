const $=id=>document.getElementById(id);
const tr=(en,de)=>document.documentElement.lang==="en"?en:de;
const profile=document.documentElement.dataset.profile;
const preview=profile==="preview";
const limit=preview?60:10;
const agree=$("agree"), talk=$("talk"), stop=$("stop"), state=$("state"), meter=$("remaining");
$("profile").textContent=preview?tr("Opal preview","Opal-Vorschau"):tr("Audio test","Audiotest");
$("title").textContent=tr("Ask about your flight","Fragen zum Flug");
$("prompt").textContent=preview?
  tr("Ask for Berlin, then say “Actually, Hamburg. Will I make my 16:30 connection? And how much luggage can I bring?”",
     "Frag nach Berlin, dann sag „Doch lieber Hamburg. Schaffe ich den Anschluss um 16:30 Uhr? Und wie viel Gepäck darf ich mitnehmen?“"):
  tr("Try “How much luggage can I bring?”","Frag zum Beispiel „Wie viel Gepäck darf ich mitnehmen?“");
$("terms").textContent=tr(`Up to ${limit} seconds. Use fictional details only. No bookings. `,`Maximal ${limit} Sekunden. Nur erfundene Angaben. Keine Buchungen. `)+
  (preview?tr("Deepslate records and stores Opal preview sessions for evaluation and training.","Deepslate zeichnet Opal-Vorschaugespräche zur Auswertung und zum Training auf und speichert sie."):
  tr("Simulated Opal audio. No external provider.","Simulierte Opal-Antwort. Kein externer Dienst."));
$("accept").textContent=preview?tr("I agree to microphone use and recording for these purposes.","Ich stimme der Mikrofonnutzung und der Aufzeichnung für diese Zwecke zu."):
  tr("I agree to use the microphone for this test.","Ich stimme der Mikrofonnutzung für diesen Test zu.");
talk.textContent=preview?tr("Call Opal","Opal anrufen"):tr("Test audio","Audio testen");
stop.textContent=tr("End call","Auflegen");
const failed=tr("Voice unavailable. Close this tab to return to chat.","Sprachtest nicht verfügbar. Schließe diesen Tab, um zum Chat zurückzukehren.");
const finished=tr("Call ended. Close this tab to return to chat.","Gespräch beendet. Schließe diesen Tab, um zum Chat zurückzukehren.");
let audio, socket, stream, deadline, timer, tick, capture, ended=false, next=0;
function end(reason){
  if(ended)return;
  ended=true;
  clearTimeout(timer);
  clearInterval(tick);
  stream?.getTracks().forEach(t=>t.stop());
  capture?.port.close();
  socket?.close();
  audio?.close();
  stop.hidden=meter.hidden=$("countdown").hidden=true;
  state.textContent=reason;
}
window.addEventListener("pagehide",()=>end(finished));
stop.onclick=()=>end(finished);
agree.onchange=()=>{talk.disabled=!agree.checked};
talk.onclick=async()=>{
  if(ended||!agree.checked||agree.disabled)return;
  agree.disabled=talk.hidden=true;
  stop.hidden=false;
  state.textContent=tr("Waiting for microphone permission…","Warte auf Mikrofonfreigabe…");
  try{
    audio=new AudioContext({sampleRate:24000});
    await audio.resume();
    await audio.audioWorklet.addModule("../assets/pcm.js");
    if(ended)return;
    stream=await navigator.mediaDevices.getUserMedia({video:false,audio:{channelCount:1,echoCancellation:true}});
    if(ended){stream.getTracks().forEach(t=>t.stop());return}
    const mic=stream.getAudioTracks()[0];
    mic.enabled=false;
    mic.onended=()=>end(finished);
    state.textContent=tr("Connecting…","Verbinde…");
    capture=new AudioWorkletNode(audio,"spreeair-capture");
    const source=audio.createMediaStreamSource(stream);
    timer=setTimeout(()=>end(failed),22000);
    socket=new WebSocket("wss://"+location.host+"/spreeair/voice/audio");
    socket.binaryType="arraybuffer";
    socket.onopen=()=>{if(!ended)socket.send("consent:"+profile+":"+document.documentElement.dataset.nonce)};
    socket.onerror=()=>end(failed);
    socket.onclose=()=>end(deadline?finished:failed);
    capture.port.onmessage=e=>{
      if(ended)return;
      if(socket.readyState!==1||socket.bufferedAmount>9600||performance.now()>=deadline)return end(finished);
      socket.send(e.data);
    };
    socket.onmessage=({data})=>{
      if(ended)return;
      if(!deadline){
        let ms;
        try{ms=JSON.parse(data).ready_ms}catch{return end(failed)}
        if(!Number.isInteger(ms)||ms<1||ms>limit*1000)return end(failed);
        deadline=performance.now()+ms;
        clearTimeout(timer);
        timer=setTimeout(()=>end(finished),ms);
        meter.max=ms/1000;
        meter.hidden=$("countdown").hidden=false;
        const update=()=>{
          meter.value=Math.max(0,(deadline-performance.now())/1000);
          const seconds=Math.ceil(meter.value);
          $("countdown").textContent=tr(`${seconds} s left`,`Noch ${seconds} s`);
        };
        update();
        tick=setInterval(update,200);
        state.textContent=tr("Connected. Speak now.","Verbunden. Sprich jetzt.");
        mic.enabled=true;
        source.connect(capture).connect(audio.destination);
        return;
      }
      if(!(data instanceof ArrayBuffer)||data.byteLength!==960||performance.now()>=deadline)return end(failed);
      const samples=new Int16Array(data);
      const buffer=audio.createBuffer(1,480,24000);
      const out=buffer.getChannelData(0);
      for(let i=0;i<480;i++)out[i]=samples[i]/32768;
      const frame=audio.createBufferSource();
      frame.buffer=buffer;
      frame.connect(audio.destination);
      next=Math.max(next,audio.currentTime);
      if(next-audio.currentTime>0.5)return end(failed);
      frame.start(next);
      next+=0.02;
    };
  }catch(e){
    end(e.name==="NotAllowedError"?tr("Microphone blocked. No call started.","Mikrofon gesperrt. Kein Anruf gestartet."):failed);
  }
};

const $=id=>document.getElementById(id);
const tr=(en,de)=>document.documentElement.lang==="en"?en:de;
const profile=document.documentElement.dataset.profile;
const preview=profile==="preview";
const spoken=preview&&document.documentElement.dataset.spoken==="1";
const agree=$("agree"), talk=$("talk"), stop=$("stop"), state=$("state");
export function mount(nonce,finish,log,draw){
const controller={started:false,muted:false,stop:()=>end(finished),mute:()=>{
  if(!deadline||ended)return;
  controller.muted=!controller.muted;
  stream.getAudioTracks()[0].enabled=!controller.muted;
  $("voiceMute").setAttribute("aria-pressed",String(controller.muted));
  $("miniMute").setAttribute("aria-pressed",String(controller.muted));
  $("voiceMute").textContent=$("miniMute").textContent=controller.muted?tr("Unmute","Ton an"):tr("Mute","Stumm");
  $("hint").textContent=controller.muted?tr("Muted","Stumm"):tr("Microphone on","Mikrofon an");
  log("Microphone",controller.muted?"off":"on");
}};
let sent=0,received=0,offer="",voiced=0,clearOffer,audibleThrough=0,callerEnded=null;
const queued=new Set();
function booking(data){
  const msg=JSON.parse(data);
  if(msg.event && typeof msg.value==="string"){
    if(msg.event==="audio"){
      if(msg.value==="speech")callerEnded=null;
      if(["speech","caller_end","speaking","listening"].includes(msg.value)){
        $("status").textContent=msg.value==="speaking"?tr("Opal speaking","Opal spricht"):
          msg.value==="caller_end"?tr("Checking…","Prüfe…"):tr("Listening","Ich höre zu");
      }
      if(msg.value==="caller_end")callerEnded=performance.now();
    }
    log(msg.event,msg.value);
    return;
  }
  if(msg.signal){
    // Authenticated LiveKit away event. The stream can include continuous silence.
    // Leave active terms and queued audible speech alone.
    if(msg.signal==="quiet"){
      if(offer||audio.currentTime<audibleThrough)return;
      return end(tr(
        "Paused after 10 seconds of inactivity. Resume with fresh consent and verify your test passenger again.",
        "Nach 10 Sekunden Inaktivität pausiert. Zum Fortsetzen erneut zustimmen und die Testperson bestätigen."
      ),true);
    }
    if(msg.signal==="interrupt"){
      for(const frame of queued)frame.stop();
      queued.clear();
      next=audio.currentTime; audibleThrough=0;
      callerEnded=null;
      offer=""; voiced=0;
      clearTimeout(clearOffer);
      state.textContent=tr("Listening. Ask again for any interrupted offer.","Ich höre zu. Unterbrochene Angebote bitte erneut anfordern.");
    }
    $("hint").textContent=controller.muted?tr("Muted","Stumm"):tr("Microphone on","Mikrofon an");
    log("Opal",({resume:tr("Resumed","Fortgesetzt"),interrupt:tr("Interrupted","Unterbrochen")})[msg.signal]);
    return;
  }
  if(msg.offer||msg.outcome){
    log(msg.offer?"offer":"receipt",msg.offer||msg.outcome);
    offer=msg.offer||"";
    voiced=0;
    clearTimeout(clearOffer);
    if(offer)clearOffer=setTimeout(()=>{
      offer="";
      state.textContent=tr("Offer expired. Ask for a fresh offer or check Status in chat.","Angebot abgelaufen. Bitte erneut anfragen oder Status im Chat prüfen.");
    },35000);
    state.textContent=msg.outcome||offer;
    return;
  }
  if(!offer||!msg.played||voiced<15)return;
  // Acknowledge only after the buffered offer audio and a visible paint.
  const text=offer, through=next;
  function painted(){
    if(ended||offer!==text||document.hidden||controller.muted||
       !state.getClientRects().length||audio.state!=="running")return;
    if(audio.currentTime<through+(audio.outputLatency||0))return requestAnimationFrame(painted);
    if(socket.readyState!==1||performance.now()>=deadline)return;
    socket.send("played:"+msg.played);
    state.textContent=text+tr(" Say “Yes, please” or “No”."," Sag „Ja, bitte“ oder „Nein“.");
  }
  requestAnimationFrame(()=>requestAnimationFrame(painted));
}
$("backChat").textContent=tr("Back to chat","Zurück zum Chat");
$("backChat").onclick=()=>end("");
$("voiceMute").onclick=controller.mute;
$("terms").textContent=(preview?
  tr("Use fictional details only. The call ends when credit or access runs out. ","Nur fiktive Angaben. Das Gespräch endet, wenn das Guthaben aufgebraucht ist oder der Zugang abläuft. "):
  tr("Up to 10 seconds. Fictional details only. ","Maximal 10 Sekunden. Nur fiktive Angaben. "))+
  (spoken?tr("After 10 seconds of inactivity, the call disconnects. Spoken confirmation changes the test booking or requests a fictional callback. Case preferences survive logout. Live captions appear in Conversation and Developer during this call. ","Nach 10 Sekunden Inaktivität endet die Verbindung. Eine mündliche Bestätigung ändert die Testbuchung oder fordert einen fiktiven Rückruf an. Fallwünsche bleiben nach der Abmeldung gespeichert. Live-Text steht während des Anrufs im Gesprächsverlauf und unter Entwickler. "):tr("No bookings. ","Keine Buchungen. "))+
  (preview?tr("Deepslate records and stores Opal preview sessions for evaluation and training.","Deepslate zeichnet Opal-Vorschaugespräche zur Auswertung und zum Training auf und speichert sie."):
  tr("Simulated Opal audio. No external provider.","Simulierte Opal-Antwort. Kein externer Dienst."));
$("accept").textContent=preview?tr("I agree to microphone use and recording for these purposes.","Ich stimme der Mikrofonnutzung und der Aufzeichnung für diese Zwecke zu."):
  tr("I agree to use the microphone for this test.","Ich stimme der Mikrofonnutzung für diesen Test zu.");
talk.textContent=preview?tr("Call Opal","Opal anrufen"):tr("Test audio","Audio testen");
stop.textContent=tr("End call","Auflegen");
const failed=tr("Voice unavailable.","Sprachtest nicht verfügbar.");
const finished=tr("Call ended.","Gespräch beendet.");
let audio, socket, stream, deadline, timer, tick, capture, ended=false, next=0;
function end(reason,paused=false){
  if(ended)return;
  ended=true;
  clearTimeout(timer);
  clearTimeout(clearOffer);
  clearTimeout(waitForConsent);
  clearInterval(tick);
  stream?.getTracks().forEach(t=>t.stop());
  capture?.port.close();
  socket?.close();
  audio?.close();
  stop.hidden=true;
  finish(reason,paused);
}

const waitForConsent=setTimeout(()=>end(tr("Call invitation expired. Select Call Opal to start again.","Anrufeinladung abgelaufen. Wähle erneut Opal anrufen.")),85000);
stop.onclick=()=>end(finished);
agree.onchange=()=>{talk.disabled=!agree.checked};
talk.onclick=async()=>{
  if(ended||!agree.checked||agree.disabled)return;
  agree.disabled=talk.hidden=true;
  controller.started=true;
  $("introVoice").hidden=$("backChat").hidden=true;
  $("miniMute").hidden=true;
  stop.hidden=false;
  log("Opal",tr("Consent received","Zustimmung erhalten"));
  draw();
  state.textContent=tr("Waiting for microphone permission…","Warte auf Mikrofonfreigabe…");
  try{
    audio=new AudioContext({sampleRate:24000});
    await audio.resume();
    await audio.audioWorklet.addModule("/spreeair/assets/pcm.js");
    if(ended)return;
    stream=await navigator.mediaDevices.getUserMedia({video:false,audio:{channelCount:1,echoCancellation:true}});
    if(ended){stream.getTracks().forEach(t=>t.stop());return}
    const mic=stream.getAudioTracks()[0];
    mic.enabled=false;
    mic.onended=()=>end(finished);
    $("status").textContent=tr("Connecting…","Verbinde…");
    $("hint").textContent=tr("Wait for “Speak now” before talking.","Warte auf „Sprich jetzt“.");
    state.textContent=tr("Microphone muted until connected.","Mikrofon bis zur Verbindung stummgeschaltet.");
    capture=new AudioWorkletNode(audio,"spreeair-capture");
    const source=audio.createMediaStreamSource(stream);
    timer=setTimeout(()=>end(failed),22000);
    clearTimeout(waitForConsent);
    socket=new WebSocket("wss://"+location.host+"/spreeair/voice/audio");
    socket.binaryType="arraybuffer";
    socket.onopen=()=>{if(!ended)socket.send("consent:"+profile+":"+nonce)};
    socket.onerror=()=>end(failed);
    socket.onclose=()=>end(deadline?finished:failed);
    capture.port.onmessage=e=>{
      if(ended)return;
      if(socket.readyState!==1||socket.bufferedAmount>9600||performance.now()>=deadline)return end(finished);
      socket.send(e.data);
      sent++;
    };
    socket.onmessage=({data})=>{
      if(ended)return;
      if(!deadline){
        let ms;
        try{ms=JSON.parse(data).ready_ms}catch{return end(failed)}
        if(!Number.isSafeInteger(ms)||ms<1||(!preview&&ms>10000))return end(failed);
        log("WSS",tr("Audio connected","Audio verbunden"));
        $("voiceMute").hidden=$("miniMute").hidden=$("miniTime").hidden=false;
        $("voiceMute").textContent=$("miniMute").textContent=tr("Mute","Stumm");
        $("hint").textContent=tr("Microphone on","Mikrofon an");
        controller.input=audio.createAnalyser();
        source.connect(controller.input);
        controller.output=audio.createAnalyser();
        controller.output.connect(audio.destination);
        const started=performance.now();
        deadline=started+ms;
        clearTimeout(timer);
        const update=()=>{
          const now=performance.now();
          if(now>=deadline)return end(finished);
          const seconds=Math.floor((now-started)/1000);
          $("metrics").textContent=tr("Audio frames","Audioframes")+" · ↑ "+sent+" · ↓ "+received+
            (preview?tr(" · Estimated €"," · Geschätzt €")+(seconds*0.04/60).toFixed(3)+tr(" at €0.04/min · Bill unknown"," bei 0,04 €/Min. · Abrechnung unbekannt"):"");
          $("miniTime").textContent=$("timer").textContent=Math.floor(seconds/60)+":"+String(seconds%60).padStart(2,"0");
        };
        update();
        tick=setInterval(update,200);
        mic.enabled=true;
        source.connect(capture).connect(audio.destination);
        $("status").textContent=tr("Speak now","Sprich jetzt");
        state.textContent=tr("Audio connected.","Audio verbunden.");
        return;
      }
      if(spoken&&typeof data==="string"){booking(data);return}
      if(!(data instanceof ArrayBuffer)||data.byteLength!==960||performance.now()>=deadline)return end(failed);
      const samples=new Int16Array(data);
      const buffer=audio.createBuffer(1,480,24000);
      const out=buffer.getChannelData(0);
      for(let i=0;i<480;i++)out[i]=samples[i]/32768;
      const frame=audio.createBufferSource();
      frame.buffer=buffer;
      frame.connect(controller.output);
      if(++received===1)log("PCM",tr("First audio frame","Erster Audioframe"));
      next=Math.max(next,audio.currentTime);
      if(next-audio.currentTime>0.5)return end(failed);
      queued.add(frame);
      frame.onended=()=>queued.delete(frame);
      frame.start(next);
      next+=0.02;
      if(samples.some(v=>Math.abs(v)>300)){
        audibleThrough=next+(audio.outputLatency||0);
        // Browser estimate from the received end-of-speech event to planned
        // first audible output. This does not measure comprehension or quality.
        if(callerEnded!==null&&audio.state==="running"){
          const delay=Math.max(0,audibleThrough-0.02-audio.currentTime);
          const elapsed=performance.now()-callerEnded+delay*1000;
          log("reply_audio",tr("Estimated response audio","Geschätzte Audioantwort")+" · "+Math.round(elapsed)+" ms");
          callerEnded=null;
        }
        if(offer)voiced++;
      }
    };
  }catch(e){
    end(e.name==="NotAllowedError"?tr("Microphone blocked. No call started.","Mikrofon gesperrt. Kein Anruf gestartet."):failed);
  }
};
return controller;
}

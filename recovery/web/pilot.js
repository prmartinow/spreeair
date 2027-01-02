const $ = id => document.getElementById(id);
const tr = (en,de) => $("language").value === "en" ? en : de;
const demo=document.documentElement.dataset.demo==="chat";
function copy(selector,en,de){
  const element=document.querySelector(selector);
  element.dataset.en=en;
  element.dataset.enOriginal=de;
  element.textContent=tr(en,de);
}
if(demo){
  $("start").hidden=true;
  copy("#gate .eyebrow span","PRIVATE DEMO","PRIVATE DEMO");
  copy(".demo","Chat · Fictional bookings","Chat · Fiktive Buchungen");
  copy("footer div","Scripted chat · Demo","Skriptbasierter Chat · Demo");
  copy("#welcome","Choose a fictional passenger and ask about your trip in English or German.","Wähle einen fiktiven Passagier und frage auf Deutsch oder Englisch nach deiner Reise.");
  copy("#status","Start a chat","Chat starten");
  copy("#privacy","Use only the fictional details under Passengers. Try “Berlin”, then “Actually Hamburg, and can I bring two bags?” This scripted demo makes no real bookings. Session data is temporary. End the session to clear your chat.","Nutze nur die fiktiven Angaben unter Passagiere. Probiere „Berlin“ und dann „Doch Hamburg, und darf ich zwei Gepäckstücke mitnehmen?“ Die Demo nutzt vorgegebene Antworten und bucht nichts. Die Daten sind temporär. Abmelden löscht den Chat.");
  copy("#setup label span","I agree to temporary processing for this demo.","Ich stimme der vorübergehenden Verarbeitung für diese Demo zu.");
}
let desk=null, competition=false, caseNote="";
function guideBooking(){
  $("advicePrivacy").hidden=false;
  copy("#privacy","Use a test passenger. Try “tomorrow only”, “either day” or “callback in the afternoon”. Use the offered number in “Rebook SPR 23”. Confirm only after the full question. Ask for “Status” or “Callback status” to check the result. Fictional case preferences persist after logout. No real callbacks.","Nutze eine Testrolle. Probiere „nur morgen“, „beide Tage“ oder „Rückruf am Nachmittag“. Nenne die angebotene Nummer wie in „Umbuchen SPR 23“. Bestätige erst nach der vollständigen Frage. Prüfe „Status“ oder „Rückrufstatus“. Fiktive Fallwünsche bleiben nach Abmeldung gespeichert. Keine echten Anrufe.");
  copy("footer div","Competition API · Test bookings","Wettbewerbs-API · Testbuchungen");
}
let page="", generation=0, current=null, directory=[], panel="hotline";
const opened = new Set(), scroll = new Map();
const wave=$("wave"),pen=wave.getContext("2d");
const labels={
  caller_end:["Caller finished","Sprechende"],reply_audio:["First reply audio (estimate)","Erstes Antwortaudio (Schätzung)"],
  booking_confirmed:["Rebooking confirmed","Umbuchung bestätigt"],booking_pending:["Rebooking pending","Umbuchung ausstehend"],
  booking_unknown:["Rebooking needs review","Umbuchung prüfen"],booking_rejected:["Rebooking declined","Umbuchung abgelehnt"],
  callback_requested:["Callback requested · no assigned time","Rückruf angefragt · kein Termin"],
  callback_pending:["Callback pending","Rückruf ausstehend"],callback_unknown:["Callback needs review","Rückruf prüfen"],
  callback_rejected:["Callback declined","Rückruf abgelehnt"],
  audio:["Audio","Audio"],speaking:["Opal speaking","Opal spricht"],listening:["Listening","Hört zu"],speech:["Caller speaking","Anrufer spricht"],
  investigation:["Checking","Prüfung"],case:["Verified case","Geprüfter Fall"],goals:["Current goals","Aktuelle Ziele"],
  latency:["Tool duration","Werkzeugdauer"],suggestion:["Proactive advice","Aktiver Hinweis"],offer:["Awaiting approval","Bestätigung ausstehend"],
  confirmation:["Confirmation","Bestätigung"],desk:["Case desk","Fallbearbeitung"],
  connection:["Connection","Anschluss"], complaint:["Complaint","Beschwerde"],
  advice:["Background advice","Hintergrundhinweis"],caller:["You","Du"],assistant:["Assistant","Assistenz"],lookup:["Lookup","Suche"],
  stale:["Superseded","Veraltet"],result:["Recommendation","Empfehlung"],pause:["Paused","Pausiert"],
  interrupt:["Interrupted","Unterbrochen"],receipt:["Outcome","Ergebnis"],verified:["Verified","Bestätigt"],
  playback:["Playback","Wiedergabe"],started:["Audio queued","Audio bereit"],signal:["Browser audio detected","Audiosignal im Browser"],error:["Unavailable","Nicht verfügbar"],
  confirmed:["Confirmed","Bestätigt"],pending:["Pending","Ausstehend"],unknown:["Unknown","Unbekannt"],
  directory:["View only","Nur Ansicht"],exercise:["Test role","Testrolle"],stranded:["Stranded","Gestrandet"],rejected:["Rejected","Abgelehnt"],bags:["Baggage","Gepäck"],
  flight:["Flight change","Umbuchung"],rail:["Train voucher","Bahngutschein"],callback:["Callback","Rückruf"],
  alternatives:["Alternative flights","Ersatzflüge"],route:["Route","Route"],"direct-rail":["Direct train","Direktzug"],sent:["Sent","Gesendet"],open:["Open","Offen"],ready:["Ready","Bereit"]
};
const label = k => Object.hasOwn(labels,k) ? tr(...labels[k]) : k;
function describe(box){
 const ev=box.event;
 box.querySelector("summary").textContent=ev.ms+" ms · "+label(ev.kind);
 const v=ev.value;
 box.querySelector("p").textContent=["caller","assistant"].includes(ev.kind)?v:
   typeof v==="string"?label(v):
   [label(v.target),tr("Choice","Option")+" "+label(v.choice),
    tr("Conflict","Konflikt")+" "+(v.conflicts.join(", ")||"–"),v.ms+" ms",v.evidence].join(" · ");
}
function node(tag,text){const n=document.createElement(tag); n.textContent=text; return n}
async function request(op, body={}) {
  const snapshot=page,gen=generation;
  const response=await fetch((demo?"/spreeair/api/":"./api/")+op,{method:"POST",headers:{"Content-Type":"application/json","X-Page":page},
    body:JSON.stringify(op==="entry"?body:{...body,generation})});
  if(snapshot!==page||gen!==generation)throw Error("stale");
  if(!response.ok){
    const error=Error(String(response.status));
    error.retryAfter=Number(response.headers.get("Retry-After"));
    throw error;
  }
  return response.json();
}
function failure(e){
  if(e.message==="stale")return;
  if(e.message==="403"){clearPage();return}
  $("fault").textContent=tr("Connection interrupted. Try again.","Verbindung unterbrochen. Versuche es erneut.");
}
function showAdvice(value){
  $("advice").hidden=!value;
  $("advice").textContent=value?tr("Background advice","Hintergrundhinweis")+" · "+value:"";
}
$("login").onsubmit=async e=>{
  e.preventDefault();
  const button=$("login").querySelector("button");
  if(button.disabled)return;
  button.disabled=true;
  $("error").textContent="";
  try{
    const d=await request("entry",{password:$("code").value});
    $("openVoice").hidden=!["mock","preview"].includes(d.voice);
    competition=d.competition===true;
    if(competition){
      copy("#privacy","Use a fictional name, birth year and home city from Passengers. We check the competition API for current alternatives. No bookings. End the session to clear your chat.","Nutze Name, Geburtsjahr und Wohnort aus den fiktiven Testrollen unter Passagiere. Die Wettbewerbs-API liefert aktuelle Alternativen. Keine Buchungen. Abmelden löscht den Chat.");
      copy("footer div","Competition API · Read only","Wettbewerbs-API · Nur Auskunft");
    }
    if(d.rebook)guideBooking();
    page=d.page; generation=d.generation; $("gate").hidden=true; $("workspace").hidden=false;
    $("error").textContent=""; $("code").value=""; show("hotline"); draw();
  }catch(err){
    if(err.message==="429"){
      const seconds=Number.isInteger(err.retryAfter)&&err.retryAfter>0?err.retryAfter:60;
      const until=Date.now()+seconds*1000;
      const tick=()=>{
        const left=Math.ceil((until-Date.now())/1000);
        if(left>0){
          $("error").textContent=tr("Too many attempts. Try again in "+left+" s.","Zu viele Versuche. Bitte warte noch "+left+" s.");
          setTimeout(tick,1000);
        }else{
          button.disabled=false;
          $("error").textContent=tr("You can try again now.","Du kannst es jetzt erneut versuchen.");
        }
      };
      tick();
      return;
    }
    $("error").textContent=err.message==="403"?tr("Check the entry code.","Prüfe den Zugangscode."):
      err.message==="503"?tr("All demo sessions are busy. Please try later.","Alle Demo-Plätze sind belegt. Bitte versuche es später noch einmal."):
      tr("Couldn’t connect. Please try again.","Verbindung fehlgeschlagen. Bitte versuche es erneut.");
  }
  button.disabled=false;
};
async function refresh(){
  const expected=page;
  const result=await request("directory");
  if(!expected||expected!==page)return;
  directory=result;
  renderTable();
}
function renderTable(){
  const q=$("search").value.trim().toLowerCase(),sort=$("sort").value;
  const separate=!!directory.passengers;
  const full=competition&&(separate||directory.some(r=>r.status==="directory"));
  const rolesOnly=full&&$("rolesOnly").checked;
  const passengers=separate?(rolesOnly?directory.exercises:directory.passengers):directory;
  $("roleFilter").hidden=!full;
  if(competition){
    $("directoryHint").textContent=separate
      ? tr("Some birth details are unavailable in this snapshot. Select “Test roles only” to see the five chat and voice profiles and their activity.","In dieser Liste fehlen Geburtsdaten. „Nur Testrollen“ zeigt die fünf Profile für Chat und Anruf mit ihrem Verlauf.")
      : full
      ? tr("AgentDesk snapshot. Use a passenger marked Test role for chat or voice. Browsing never selects a caller.","AgentDesk-Momentaufnahme. Nutze für Chat oder Anruf eine Testrolle. Beim Durchsehen wird niemand ausgewählt.")
      : tr("Showing the available test roles only. Browsing never selects a caller.","Nur die verfügbaren Testrollen werden angezeigt. Beim Durchsehen wird niemand ausgewählt.");
  }
  const list=passengers.filter(r=>(!rolesOnly||r.status==="exercise")&&[r.name,r.year,r.birthplace,r.city,r.flight,r.destination,label(r.status)]
    .join(" ").toLowerCase().includes(q)).sort((a,b)=>a[sort].localeCompare(b[sort]));
  $("count").textContent=tr("Passengers","Passagiere")+" · "+list.length+" / "+passengers.length;
  const rows=document.createDocumentFragment();
  const columns=document.querySelectorAll("#directory th");
  for(const [position,r] of list.entries()){
    const row=node("tr",""),cell=node("td","");
    const key=JSON.stringify([r.name,r.year,r.city,r.flight]);
    const note=competition&&r.status==="exercise"&&caseNote.startsWith(r.flight+" · ")
      &&passengers.filter(other=>other.status==="exercise"&&other.flight===r.flight).length===1?caseNote:"";
    const expandable=r.history.length||r.callback||note;
    const expanded=expandable&&opened.has(key);
    if(expandable){
      const toggle=node("button",r.name);
      toggle.setAttribute("aria-expanded",String(expanded));
      toggle.onclick=()=>{
        if(expanded)opened.delete(key);else opened.add(key);
        renderTable();
        $("rows").querySelectorAll("tr:not(.history)")[position].querySelector("button").focus({preventScroll:true});
      };
      cell.append(toggle);
    }else cell.textContent=r.name;
    if(r.unavailable)cell.append(node("small",tr("History unavailable","Verlauf nicht verfügbar")));
    row.append(cell);
    const missing=tr("Not provided","Keine Angabe");
    for(const value of [r.year||missing,r.birthplace||missing,r.city,
      r.flight+" · BER → "+r.destination,label(r.status)]){
      const td=node("td",value);
      td.dataset.label=columns[row.cells.length].textContent;
      row.append(td);
    }
    rows.append(row);
    if(!expanded)continue;
    const sub=node("tr",""),details=node("td","");
    sub.className="history";
    details.colSpan=columns.length;
    if(r.history.length)details.append(node("strong",tr("Test activity","Testverlauf")));
    for(const h of r.history)details.append(node("p",new Date(h.at*1000).toLocaleString(document.documentElement.lang)+" · "+label(h.change)));
    if(note)details.append(node("p",label("case")+" · "+note));
    if(r.callback){
      const when=r.callback_at?new Intl.DateTimeFormat(document.documentElement.lang,{
        dateStyle:"medium",timeStyle:"short",hourCycle:"h23",timeZone:"Europe/Berlin"
      }).format(new Date(r.callback_at))+" Europe/Berlin":"";
      details.append(node("p",[tr("Callback","Rückruf"),label(r.callback),when].filter(Boolean).join(" · ")));
    }
    sub.append(details);rows.append(sub);
  }
  $("rows").replaceChildren(rows);
}
$("search").oninput=$("sort").onchange=$("rolesOnly").onchange=renderTable;
function show(id){
  scroll.set(panel,window.scrollY);panel=id;
  for(const btn of document.querySelectorAll("[data-panel]")){
    $(btn.dataset.panel).hidden=btn.dataset.panel!==id;
    btn.setAttribute("aria-pressed",btn.dataset.panel===id);
  }
  $("mini").hidden=!(current||desk?.started)||panel==="hotline";
  if(id==="hotline"&&desk)$("transcript").scrollTop=$("transcript").scrollHeight;
  if(id==="directory")refresh().then(()=>window.scrollTo(0,scroll.get(id)||0)).catch(failure);
  window.scrollTo(0,scroll.get(id)||0);
}
for(const btn of document.querySelectorAll("[data-panel]"))btn.onclick=()=>show(btn.dataset.panel);
function renderCall(){
  const x=current;
  document.body.classList.toggle("chatting",!!x?.chat);
  $("hangup").querySelector("span").textContent=$("miniEnd").textContent=x?.chat?
    tr("End chat","Chat beenden"):tr("End call","Auflegen");
  $("openVoice").disabled=!!x;
  $("setup").hidden=!!x;$("active").hidden=!x;$("mini").hidden=!x||panel==="hotline";
  $("miniMute").hidden=$("mute").hidden=$("interrupt").hidden=!x||x.chat;
  $("resume").hidden=!x?.paused;$("mute").disabled=$("miniMute").disabled=!!x?.paused;
  $("chatForm").hidden=!x||x.native;$("chatInput").disabled=$("sendChat").disabled=!x||x.paused;
  $("status").textContent=!x?demo?tr("Start a chat","Chat starten"):tr("Call or start a chat","Anrufen oder schreiben"):x.paused?label("pause"):x.chat?"Chat":tr("In call","Im Gespräch");
  $("hint").textContent=!x||x.chat?tr("Your microphone stays off in chat.","Im Chat bleibt das Mikrofon aus."):x.native?tr("Local simulated provider · audio only","Lokale Simulation · nur Audio"):tr("Type your lines. Listen to the reply.","Tippe deine Beiträge und höre die Antwort.");
  $("mode").textContent=x?.paused?tr("Resume to continue.","Fortsetzen, um weiterzumachen."):"";
  $("miniMute").textContent=x?.muted?tr("Unmute","Ton an"):tr("Mute","Stumm");
  $("mute").querySelector("span").textContent=$("miniMute").textContent;
  $("mute").setAttribute("aria-pressed",String(!!x?.muted));
}
async function media(x,d){
  if(!d.ticket||current!==x)return;
  const lk=window.LivekitClient,room=new lk.Room({audioCaptureDefaults:{echoCancellation:true,noiseSuppression:true}});
  x.room=room;
  room.on(lk.RoomEvent.TrackSubscribed,(track,pub,p)=>{
    if(current!==x||room!==x.room||p.identity!=="assistant")return;
    const a=track.attach();a.autoplay=true;document.body.append(a);
    x.audio=a;
    const ac=x.context;
    x.output=ac.createAnalyser();
    ac.createMediaStreamSource(new MediaStream([track.mediaStreamTrack])).connect(x.output);
  });
  room.on(lk.RoomEvent.TrackUnsubscribed,t=>t.detach().forEach(a=>a.remove()));
  await room.connect(d.url,d.ticket);
  if(current!==x||x.room!==room)return room.disconnect();
  await room.localParticipant.setMicrophoneEnabled(!x.muted);
  await room.startAudio();
  const mic=room.localParticipant.getTrackPublication(lk.Track.Source.Microphone)?.track;
  if(mic){
    x.input=x.context.createAnalyser();
    x.context.createMediaStreamSource(new MediaStream([mic.mediaStreamTrack])).connect(x.input);
  }
  room.on(lk.RoomEvent.Disconnected,()=>{
    if(current!==x||x.room!==room||x.paused||x.retry||x.ending)return;
    x.retry=true;
    request("events").then(d=>{if(d.restore)return;update(x,d);if(!d.paused&&!x.ending)return request("rejoin").then(data=>media(x,data))}).catch(failure);
  });
}
function disconnect(x){
  const room=x.room;x.room=null;x.audio?.remove();x.audio=null;x.output=null;x.speech=null;
  return room?.disconnect();
}
function filter(){
  for(const n of $("events").children)n.hidden=!n.textContent.toLowerCase().includes($("filter").value.toLowerCase());
}
$("filter").oninput=filter;
function renderBooking(info){
  const show=(id,text,tone="")=>{
    const field=$(id);
    field.parentElement.hidden=!text;
    field.textContent=text||"";
    field.dataset.tone=tone;
  };
  $("booking").hidden=!info;
  show("bookIdentity",info&&info.original+" · "+info.destination,"verified");
  show("bookFlights",info?.flight);
  show("bookOffer",info?.offer&&label(info.offer),"pending");
  const result=info?.outcome;
  show("bookResult",result&&label(result.kind)+" · "+label(result.state),
    result?.state==="confirmed"?"verified":result?.state==="pending"?"pending":"failed");
}
function appendTurn(kind,value){
  if(!value.trim())return;
  const stream=$("transcript");
  const follow=stream.hidden||stream.scrollHeight-stream.scrollTop-stream.clientHeight<48;
  const item=node("div","");
  item.className="entry"+(kind==="caller"?" you":"");
  item.dataset.kind=kind;
  item.append(node("small",label(kind)),node("p",value));
  stream.append(item);
  $("empty").hidden=true;
  stream.hidden=false;
  if(follow&&panel==="hotline")stream.scrollTop=stream.scrollHeight;
}
function update(x,d){
  if(x!==current||x.ending)return;
  showAdvice(d.advice);
  x.booking=d.booking;
  renderBooking(d.booking);
  x.speech=d.speech;
  if(x.audio && x.speech && x.speech!==x.cleared)x.audio.muted=false;
  $("models").textContent=tr("Models","Modelle")+" · "+d.models.join(" / ");
  $("metrics").textContent=(d.usage.measured_ms/1000).toFixed(1)+" s "+(d.usage.export==="local"?tr("local","lokal"):d.usage.export==="pending"?tr("pending","ausstehend"):tr("export unknown","Export unbekannt"))+tr(" · Provider cost unavailable · Audio frames "," · Anbieterkosten unbekannt · Audioframes ")+(d.input??"–");
  $("goals").textContent=Object.values(d.goals).map(g=>label(g.target)+" · "+label(g.status)).join(" / ");
  for(const ev of d.events){
    if(ev.id<=x.last)continue;
    x.last=ev.id;
    const box=node("details","");
    box.event=ev;
    box.append(node("summary",""),node("p",""));describe(box);
    $("events").append(box);
    if($("events").children.length>150)$("events").firstChild.remove();
    if(ev.kind==="receipt"&&panel==="directory")refresh().catch(failure);
    if(!["assistant","caller"].includes(ev.kind))continue;
    appendTurn(ev.kind,ev.value);
  }
  x.delivery=d.delivery||null;
  filter();
  if(d.paused&&!x.paused){x.paused=true;disconnect(x);renderCall();draw()}
  const seconds=Math.floor((performance.now()-x.start)/1000);
  $("timer").textContent=[Math.floor(seconds/60),seconds%60].map(n=>String(n).padStart(2,"0")).join(":");
}
async function watch(x){
  if(x!==current||x.ending)return;
  try{const data=await request("events");if(data.restore&&current===x&&!x.ending){
    const d=await request("restore",{lang:$("language").value});
    x.booking=null;renderBooking(null);
    generation=d.generation;x.last=0;x.paused=d.paused;x.retry=false;
    await disconnect(x);if(d.ticket)await media(x,d);
    renderCall();
    if(d.verify)$("mode").textContent=tr("Verify your details again to continue.","Bitte bestätige deine Angaben erneut.");
  }else if(!x.resuming&&!data.restore)update(x,data)}catch(e){failure(e)}
  if(x===current&&!x.ending)x.timer=setTimeout(()=>watch(x),300);
}
$("consent").onchange=()=>{$("chat").disabled=!$("consent").checked;$("start").disabled=demo||$("chat").disabled};
$("setup").onsubmit=async e=>{
  e.preventDefault();
  if(desk||current||!$("consent").checked)return;
  const chat=demo||e.submitter===$("chat");
  const x=current={chat,muted:false,paused:false,last:0,start:performance.now()};
  try{
    if(!chat){x.context=new AudioContext();await x.context.resume()}
    const d=await request("start",{consent:true,mode:chat?"chat":"voice",lang:$("language").value});
    generation=d.generation;x.native=!!d.native;
    renderCall();draw();watch(x);await media(x,d);
  }catch(err){await end();failure(err)}
};
$("chatForm").onsubmit=async e=>{
  e.preventDefault();
  const text=$("chatInput").value.trim();if(!text)return;
  $("chatInput").value="";
  const seen=current.delivery?[current.last,current.delivery]:current.last;
  current.delivery=null;
  try{await request("message",{text,seen,lang:$("language").value})}catch(err){failure(err)}
};
$("interrupt").onclick=()=>{
  if(current?.audio){
    current.audio.muted=true;
    current.cleared=current.speech;
  }
  request("interrupt").catch(failure);
};
$("resume").onclick=async()=>{
  const x=current;x.resuming=true;
  try{const d=await request("resume");x.paused=false;x.retry=false;await media(x,d);renderCall();draw()}
  catch(e){failure(e)}finally{x.resuming=false}
};
$("miniMute").onclick=$("mute").onclick=async()=>{
  if(desk)return desk.mute();
  const x=current;if(!x?.room)return;
  await x.room.localParticipant.setMicrophoneEnabled(x.muted);
  x.muted=!x.muted;renderCall();
};
function reset(){
  showAdvice("");
  caseNote="";
  $("inspection").replaceChildren();
  if(panel==="directory")renderTable();
  else $("rows").replaceChildren();
  renderBooking(null);
  const x=current;current=null;
  if(x){clearTimeout(x.timer);cancelAnimationFrame(x.animation);disconnect(x);x.context?.close()}
  for(const id of ["transcript","goals","models","metrics","events","fault"])$(id).replaceChildren();
  $("timer").textContent="00:00";$("consent").checked=false;$("consent").onchange();
  $("transcript").hidden=true;$("empty").hidden=false;$("chatInput").value=$("filter").value="";
  renderCall();draw();
}
$("openVoice").onclick=()=>{
  if(!demo||!page||current||desk)return;
  $("openVoice").disabled=true;
  const form=document.createElement("form");
  Object.assign(form,{action:"/spreeair/voice/",method:"post"});
  for(const [name,value] of Object.entries({page,generation,lang:$("language").value})){
    const input=document.createElement("input");
    Object.assign(input,{type:"hidden",name,value});
    form.append(input);
  }
  document.body.append(form); form.submit(); form.remove();
};
function clearPage(){
  desk?.stop();
  $("openVoice").hidden=true;
  $("openVoice").textContent=tr("Call Opal","Opal anrufen");
  page="";generation=0;directory=[];opened.clear();scroll.clear();
  $("rows").replaceChildren();$("search").value="";$("sort").value="name";$("rolesOnly").checked=false;
  reset();$("workspace").hidden=true;$("gate").hidden=false;
}
function stopUpdates(){if(current){current.ending=true;clearTimeout(current.timer)}}
async function end(){
  stopUpdates();
  try{const d=await request("end");generation=d.generation;reset()}catch{clearPage()}
}
$("miniEnd").onclick=$("hangup").onclick=()=>desk?desk.stop():end();
$("logout").onclick=async()=>{
  if($("logout").disabled)return;
  $("logout").disabled=true;
  desk?.stop();
  stopUpdates();
  try{await request("logout")}catch(e){failure(e)}
  finally{
    clearPage();
    $("logout").disabled=false;
    if(document.documentElement.dataset.profile)location.replace("/spreeair/");
  }
};
window.addEventListener("pagehide",clearPage);
$("language").addEventListener("change",()=>{
  renderTable();renderCall();renderBooking(current?.booking);
  for(const item of $("transcript").children)item.firstChild.textContent=label(item.dataset.kind);
  for(const box of $("events").children)describe(box);
  filter();
  if(current)request("language",{lang:$("language").value}).catch(failure);
});
function volume(analyser){
  if(!analyser)return 0;
  const b=new Uint8Array(analyser.frequencyBinCount);analyser.getByteFrequencyData(b);return Math.max(...b)/255;
}
function draw(time = 0) {
  const {clientWidth: width, clientHeight: height} = wave;
  const scale = window.devicePixelRatio || 1;
  if (wave.width !== Math.round(width * scale) || wave.height !== Math.round(height * scale)) {
    wave.width = Math.round(width * scale);
    wave.height = Math.round(height * scale);
  }
  pen.setTransform(scale, 0, 0, scale, 0, 0);
  pen.clearRect(0, 0, width, height);
  const call = desk?.started ? desk : current?.paused ? null : current;
  const mic = call?.muted ? 0 : volume(call?.input);
  const agent = volume(call?.output);
  // This is a decoded signal observation, never evidence of hearing a price.
  if(agent>0.04 && call?.speech && call.speech!==call.reported &&
     call.speech!==call.cleared && call.audio && !call.audio.muted &&
     !call.audio.paused && call.context.state==="running"){
    call.reported=call.speech;
    request("playback",{speech:call.speech}).catch(failure);
  }
  const intensity = Math.max(mic, agent);
  const count = Math.floor(width / 7);
  const step = width / count;
  pen.lineWidth = 3.6;
  pen.lineCap = "round";
  for (let i = 0; i < count; i++) {
    const x = step * (i + 0.5);
    const envelope = Math.sin(Math.PI * x / width) ** 2;
    const pulse = Math.abs(Math.sin(i * 0.21 + time * 0.005) * Math.cos(i * 0.73 - time * 0.003));
    const level = call && !call.chat ? 0.05 + intensity * 0.9 : 0.55;
    const bar = height * 0.48 * envelope * level * (0.25 + 0.75 * pulse);
    pen.strokeStyle = agent > mic ? "#80e3ce" : "#ff996b";
    pen.globalAlpha = 0.35 + 0.65 * envelope;
    pen.beginPath();
    pen.moveTo(x, height / 2 - bar);
    pen.lineTo(x, height / 2 + bar);
    pen.stroke();
  }
  if (call && !call.chat) {cancelAnimationFrame(call.animation);call.animation = requestAnimationFrame(draw)}
}

new ResizeObserver(() => { if (!current || current.paused) draw(); }).observe(wave);

async function openDesk(data){
  competition=data.competition==="1";
  if(data.rebook==="1")guideBooking();
  const nonce=data.nonce,lang=data.language;
  page=data.page;
  generation=Number(data.generation);
  delete data.page;
  delete data.nonce;
  history.replaceState(null,"","/spreeair/");
  $("language").value=lang;
  $("language").dispatchEvent(new Event("change"));
  $("gate").hidden=true;
  $("workspace").hidden=false;
  $("setup").hidden=true;
  $("language").disabled=true;
  show("hotline");
  draw();
  const savedPage=page;
  const originals=new Map();
  function replace(id,value){
    const target=$(id);
    originals.set(target,[...target.childNodes]);
    target.replaceChildren(value);
  }
  function finish(reason,paused=false){
    if(desk)cancelAnimationFrame(desk.animation);
    desk=null;
    for(const [target,children] of originals)target.replaceChildren(...children);
    $("voiceDesk").hidden=true;
    $("miniTime").hidden=true;
    $("miniMute").removeAttribute("aria-pressed");
    $("openVoice").hidden=false;
    $("language").disabled=false;
    reset();
    if(paused && savedPage===page){
      show("hotline");
      $("openVoice").textContent=tr("Resume Opal","Opal fortsetzen");
    }
    $("fault").textContent=reason;
  }
  try{
    const {mount}=await import("./voice.js");
    if(page!==savedPage)return;
    const preview=data.profile==="preview";
    $("voiceDesk").hidden=false;
    replace("welcome",tr("Use the fictional passengers for this call. Switch tabs at any time.","Nutze die fiktiven Passagierdaten. Du kannst jederzeit die Ansicht wechseln."));
    replace("status",preview?tr("Opal preview","Opal-Vorschau"):tr("Audio test","Audiotest"));
    replace("hint",tr("Microphone off","Mikrofon aus"));
    replace("heading",tr("Call guide","Gesprächshilfe"));
    replace("badge",tr("Fictional bookings","Fiktive Buchungen"));
    replace("source",preview?"LiveKit · Opal":"LiveKit · Mock");
    const guide=document.createDocumentFragment();
    const choose=node("button",tr("View passengers","Passagiere ansehen"));
    choose.onclick=()=>show("directory");
    const prompt=node("p",data.spoken==="1"?
      tr("“I’m Leon Müller, born in 1945. I live in Berlin.”","„Ich bin Leon Müller, geboren 1945, und wohne in Berlin.“"):competition&&preview?
      tr("“I’m Petra Müller, born in 1971. I live in Leipzig.”","„Ich bin Petra Müller, geboren 1971, und wohne in Leipzig.“"):preview?
      tr("“My flight was cancelled. I’m Alex Winter, born in 1991. I live in Bremen.”","„Mein Flug wurde gestrichen. Ich bin Alex Winter, geboren 1991, und wohne in Bremen.“"):
      tr("“How much luggage can I bring?”","„Wie viel Gepäck darf ich mitnehmen?“"));
    guide.append(node("span",tr("TRY SAYING","SO KANNST DU BEGINNEN")),prompt);
    if(preview){
      const follow=node("p",competition?tr("“Which flights can I take instead?”","„Welche Ersatzflüge kommen für mich infrage?“"):tr("“How can I make my 16:30 connection in Hamburg? What about my luggage?”","„Wie schaffe ich meinen Anschluss um 16:30 Uhr in Hamburg? Was ist mit meinem Gepäck?“"));
      follow.id="prompt";
      guide.append(follow,choose);
      if(data.spoken==="1")guide.append(node("p",tr("Say “Rebook SPR” and the flight number. Listen to the full offer. Wait for the confirmation prompt before answering.","Sag „Umbuchen auf SPR“ und die Flugnummer. Höre das ganze Angebot an und warte auf den Hinweis zur Bestätigung.")));
      else if(data.rebook==="1")guide.append(node("p",tr("For a change, end the call and confirm in chat after verifying your details again.","Für eine Umbuchung beende den Anruf und bestätige im Chat nach erneuter Identifizierung.")));
    }
    replace("empty",guide);
    $("models").textContent=preview?"Opal v3 · LiveKit · PCM 24 kHz":"Mock · LiveKit · PCM 24 kHz";
    const start=performance.now();
    const status=node("strong",tr("Awaiting audio","Warte auf Audio"));
    const timing=node("span","");
    if(data.spoken==="1"){
      $("inspection").append(status,timing);
      $("models").textContent+=" · "+tr("Local flight and case checks","Lokale Flug- und Fallprüfung");
    }
    if(data.adviser)$("models").textContent+=" · "+data.adviser;
    function log(kind,value){
      if(page!==savedPage)return;
      if(kind==="caller"||kind==="assistant")appendTurn(kind,value);
      if(kind==="advice")showAdvice(value);
      if((kind==="audio"&&value==="speech")||kind==="Opal"||kind==="offer")showAdvice("");
      if(kind==="case"){
        caseNote=value;
        if(panel==="directory")renderTable();
      }
      if(kind==="goals")$("goals").textContent=label("goals")+" · "+value;
      if(kind==="latency"||kind==="reply_audio")timing.textContent=label(kind)+" · "+value;
      if(kind==="WSS" || kind==="Opal")status.textContent=value;
      if(kind==="receipt" && caseNote){
        caseNote=caseNote.split(" · ")[0]+" · "+value;
        if(panel==="directory")renderTable();
      }
      if(["result","stale","offer","receipt","suggestion","lookup"].includes(kind))status.textContent=label(kind);
      if(kind==="investigation")status.textContent=label(kind)+" · "+label(value);
      const box=node("details","");
      box.event={kind,value,ms:Math.round(performance.now()-start)};
      box.append(node("summary",""),node("p",""));
      describe(box);
      const events=$("events");
      const follow=events.scrollHeight-events.scrollTop-events.clientHeight<48;
      box.open=["caller","assistant","result","case","receipt"].includes(kind);
      box.dataset.kind=kind;
      events.append(box);
      if(events.children.length>150)events.firstChild.remove();
      filter();
      if(follow)events.scrollTop=events.scrollHeight;
    }
    desk=mount(nonce,finish,log,draw);
  }catch{
    if(page===savedPage)finish(tr("Voice unavailable.","Sprache nicht verfügbar."));
  }
}
if(demo&&document.documentElement.dataset.nonce)openDesk(document.documentElement.dataset);

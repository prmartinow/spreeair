const {chromium}=require('playwright');
const assert=require("node:assert/strict");
const demo=process.env.CHAT_FIXTURE;
const address=demo||'http://127.0.0.1:8797';
(async()=>{
 const browser=await chromium.launch({args:['--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream','--autoplay-policy=no-user-gesture-required']});
 try{
 const p=await browser.newPage({permissions:["microphone"]});
 const errors=[];
 p.on("pageerror",e=>{errors.push(e.message); console.error(e.message)});
 p.on("console",m=>{if(m.type()==="error") errors.push(m.text().split("?")[0].slice(0,120))});
 p.setDefaultTimeout(9000);
 const anonymous=await browser.newPage();
 for(const path of ["directory","events","start","submit"]){
   const response=await anonymous.request.post(address+"/api/"+path,{data:{generation:0}});
   assert.equal(response.status(),403);
 }
 await anonymous.close();
 if(demo){
   const limited=await browser.newPage();
   await limited.route("**/api/entry",route=>route.fulfill({status:429,headers:{"Retry-After":"2"},json:{error:"wait"}}));
   await limited.goto(address+"/");
   await limited.selectOption("#language","de");
   await limited.fill("#code","fixture-only");
   await limited.click("#login button");
   await limited.waitForFunction(()=>document.querySelector("#error").textContent.includes("Zu viele Versuche"));
   assert(await limited.isDisabled("#login button"));
   await limited.waitForSelector("#login button:enabled");
   assert.match(await limited.textContent("#error"),/erneut versuchen/);
   await limited.close();
 }
 await p.addInitScript(()=>localStorage.setItem("spreeair.live.language","de"));
 await p.goto(address+'/');
 assert.equal(await p.inputValue("#language"),"en");
 assert.equal(await p.textContent('[data-panel="directory"]'),"Passengers");
 assert.equal(await p.evaluate(()=>getComputedStyle(document.documentElement).colorScheme),"dark");
 await p.fill("#code",process.env.REHEARSAL_PASSWORD);await p.click("#login button");
 const panel=id=>p.click('[data-panel="'+id+'"]');
 const send=async text=>{await p.fill("#chatInput",text);await p.click("#sendChat")};
 const wait=t=>p.locator("#transcript").getByText(t,{exact:false}).first().waitFor();
 await p.waitForSelector("#workspace");
 assert.equal(await p.locator(".tabs").evaluate(el=>getComputedStyle(el).display),"flex");
 if(demo) assert(await p.isHidden("#start"));
 for(const width of [320,360,1280]){
  await p.setViewportSize({width,height:900});
  for(const lang of ["en","de"]){
   await p.selectOption("#language",lang);
   for(const id of ["directory","developer","hotline"]){
    await panel(id);
    assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),width+" "+lang+" "+id);
   }
   await p.evaluate(async()=>{await document.fonts.ready;await Promise.all(document.getAnimations().map(a=>a.finished))});
   await p.screenshot({path:"../.cache/"+lang+width+".png",fullPage:true});
  }
 }
 console.log("Layouts ok");
 await p.selectOption("#language","en");
 await panel("directory");await p.fill("#search","Winter");await p.waitForSelector("#rows tr");
 assert.equal(await p.locator("#rows tr").count(),2);
 assert.equal(await p.locator("#rows button").count(),0);
 assert.match(await p.textContent("#rows"),/1991Not providedBremen/);
 await panel("hotline");await p.check("#consent");await p.click("#chat");
 await send("Alex Winter 1991");await wait("home city");
 assert(await p.isHidden("#booking"));
 await send("Alex Winter 1991 Kiel");await wait("verified");
 await send("alternatives SP102");await wait("SPR602");
 assert.equal(await p.textContent("#bookIdentity"),"SP102 · Berlin");
 assert.equal(await p.textContent("#bookFlights"),"SPR602");
 await p.setViewportSize({width:320,height:740});
 assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
 assert(await p.isVisible("#bookFlights"));
 assert(await p.isHidden(".stage"));
 assert(await p.locator("#sendChat").evaluate(el=>el.getBoundingClientRect().bottom+scrollY<=innerHeight));
 assert.equal(await p.textContent("#hangup span"),"End chat");
 assert(await p.isHidden("#bookOffer"));
 await p.screenshot({path:"../.cache/verified320.png",fullPage:true});
 await send("Berlin");await send("Actually Hamburg, and can I bring two bags?");
 await wait("23 kg");await wait("16:40");
 assert.equal(await p.textContent("#bookFlights"),"");
 await p.setViewportSize({width:1280,height:900});
 await p.fill("#chatInput","draft");await panel("directory");assert.equal(await p.inputValue("#search"),"Winter");
 await p.waitForSelector("#rows tr");
 await panel("developer");await p.waitForSelector("#events details");
 await panel("hotline");assert.equal(await p.inputValue("#chatInput"),"draft");
 await p.selectOption("#language","de");
 await send("Rückruf");await wait("kein echter Anruf");
 assert.equal(await p.textContent("#bookOffer"),"Rückruf");
 await send("ja");await wait("Rückruf bestätigt");await wait("Europe/Berlin");
 assert.equal(await p.textContent("#bookResult"),"Rückruf · Bestätigt");
 assert.equal(await p.textContent("#bookOffer"),"");
 await p.selectOption("#language","en");await send("status");await wait("callback confirmed");
 await panel("directory");
 await p.locator("#rows tr").filter({hasText:"Kiel"}).locator("button").click();
 await p.locator("td[colspan]").getByText(/Callback.*Confirmed.*10:00 Europe\/Berlin/).waitFor();await panel("hotline");
 if(demo){
   await p.click("#logout");await p.waitForSelector("#gate");
   assert.equal(await p.textContent("#bookIdentity"),"");
   assert.deepEqual(errors,[]);
   console.log("Protected chat, correction, baggage, simulated callback and logout passed");
   return;
 }


 await panel("developer");
 assert(!/Ergebnis|Assistenz/.test((await p.locator("#events summary").allTextContents()).join(" ")));
 assert((await p.textContent("#transcript")).includes("Rückruf bestätigt"));
 await p.locator("summary").filter({hasText:"Recommendation"}).first().click();
 await p.screenshot({path:"../.cache/inspector.png",fullPage:true});
 await panel("directory");await p.waitForSelector("td[colspan]");await p.screenshot({path:"../.cache/passengers.png",fullPage:true});
 await panel("hotline");await p.click("#hangup");await p.waitForSelector("#setup");
 console.log("Chat ok");
 await p.check("#consent");await p.click("#start");
 await p.waitForSelector("#active");
 await p.waitForFunction(()=>!!document.querySelector("audio")?.srcObject);
 await send("Berlin");await send("Actually Hamburg and baggage");
 await wait("23 kg");
 await p.waitForFunction(()=>document.querySelector("audio")?.currentTime>0.1);
 await p.waitForFunction(()=>document.querySelector("#events").textContent.includes("Browser audio detected"));
 const audio=await p.$("audio");
 for(let i=0;i<2;i++){await panel("directory");await panel("developer");await panel("hotline")}
 assert(await audio.evaluate(a=>a.isConnected));
 await p.waitForFunction(()=>/frames [1-9]/.test(document.querySelector("#metrics").textContent));
 assert.match(await p.textContent("#metrics"),/[1-9]\d*(?:\.\d)? s local/);
 await p.click("#mute");await p.waitForSelector('#mute[aria-pressed=true]');
 console.log("LiveKit input, output and tabs ok");
 await wait("16:40");
 await p.waitForFunction(()=>document.querySelector("#events").textContent.includes("Superseded"));
 assert(!/15:10/.test(await p.textContent("#transcript")));
 await p.click("#interrupt");
 assert(await audio.evaluate(a=>a.muted));
 await p.waitForSelector("#resume",{timeout:18000});
 assert(!await p.$("audio"));
 await p.click("#resume");await p.waitForSelector("#chatInput:enabled");
 await send("flight");await wait("departure airport");
 console.log("Correction, idle and resume ok");
 await p.click("#logout");await p.waitForSelector("#gate");
 assert(!(await p.textContent("#events")));assert(!(await p.textContent("#rows")));
 assert.deepEqual(errors,[]);
 }finally{await browser.close()}
})().catch(err=>{console.error(err.message);process.exitCode=1});

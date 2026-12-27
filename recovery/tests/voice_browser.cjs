const {chromium}=require("playwright");
const assert=require("node:assert/strict");
(async()=>{
  const browser=await chromium.launch({args:["--host-resolver-rules=MAP demo.p12w.xyz 127.0.0.1","--no-proxy-server",
    "--use-fake-device-for-media-stream","--use-fake-ui-for-media-stream","--autoplay-policy=no-user-gesture-required"]});
  try{
    const ctx=await browser.newContext({ignoreHTTPSErrors:true,permissions:["microphone"]});
    ctx.setDefaultTimeout(6500);
    const errors=[];
    ctx.on("page",p=>p.on("pageerror",err=>errors.push(err.message)));
    await ctx.addInitScript(()=>{
      if(!navigator.mediaDevices)return;
      window.framesPlayed=window.played=window.captured=window.upgrades=0;
      const start=AudioBufferSourceNode.prototype.start;
      AudioBufferSourceNode.prototype.start=function(...args){
        window.framesPlayed++;
        if(this.buffer.getChannelData(0).some(sample=>Math.abs(sample)>0.01))window.played++;
        return start.apply(this,args);
      };
      const get=navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
      navigator.mediaDevices.getUserMedia=async(...args)=>{
        window.captured++;
        return window.mic=await get(...args);
      };
      window.WebSocket=class extends WebSocket{constructor(...args){super(...args);window.upgrades++}};
    });
    const main=await ctx.newPage();
    await main.goto("https://demo.p12w.xyz/spreeair/");
    assert.equal(await main.evaluate(()=>document.featurePolicy.allowsFeature("microphone")),false);
    await main.fill("#code",process.env.REHEARSAL_PASSWORD);
    await main.click("#login button");
    assert.equal(await main.inputValue("#language"),"en");
    assert.equal(await main.textContent('[data-panel="directory"]'),"Passengers");
    if(process.env.SPREEAIR_VOICE_REBOOK==="1"){
      assert.equal(await main.locator("#adviser").count(),0);
      await main.waitForSelector("#advicePrivacy");
    }
    const voice=main;
    await main.click("#openVoice");
    await voice.waitForSelector("#agree");
    assert.equal(ctx.pages().length,1);
    await voice.waitForLoadState();
    assert.equal(await voice.evaluate(()=>document.featurePolicy.allowsFeature("microphone")),true);
    assert(await voice.isDisabled("#talk"));
    assert.deepEqual(await voice.evaluate(()=>[captured,upgrades]),[0,0]);
    const duration=Number(process.env.TEST_SECONDS);
    assert.match(await voice.textContent("#terms"),/credit or access.*records/);
    assert.doesNotMatch(await voice.textContent("#terms"),/60 seconds/);
    const spoken=process.env.SPREEAIR_VOICE_REBOOK==="1";
    if(spoken){
      assert.match(await voice.textContent("#terms"),/Spoken confirmation/);
      assert.match(await voice.textContent("#prompt"),/flights/);
    }else assert.match(await voice.textContent("#prompt"),/Hamburg.*luggage/);
    await voice.check("#agree");
    await voice.click("#talk");
    await voice.waitForFunction(()=>document.querySelector("#status").textContent==="Connecting…");
    assert.equal(await voice.evaluate(()=>mic.getAudioTracks()[0].enabled),false);
    await voice.waitForFunction(()=>played>3);
    assert.equal(await voice.textContent("#status"),"Speak now");
    assert.equal(await voice.evaluate(()=>mic.getAudioTracks()[0].enabled),true);
    if(spoken){
      await voice.waitForSelector("#transcript .entry[data-kind=assistant]");
      assert.deepEqual(await voice.locator("#transcript .entry").evaluateAll(items=>
        items.map(item=>[item.dataset.kind,item.querySelector("p").textContent])),
        [["caller","<b>fictional caller</b>"],["assistant","I can check your fictional trip."]]);
      assert.equal(await voice.locator("#transcript b").count(),0);
    }
    assert.equal(await voice.locator("#countdown,#remaining").count(),0);
    await voice.waitForFunction(()=>/^0:0[1-5]$/.test(document.querySelector("#timer").textContent));
    if(spoken){
      await voice.waitForFunction(()=>document.querySelector("#events").textContent.includes("baggage allowance"),null,{timeout:duration*1000});
      assert.match(await voice.textContent("#models"),/gpt-6-luna/);
    }
    if(spoken) {
      await voice.waitForFunction(()=>document.querySelector("#state").textContent.includes("Yes, please"),null,{timeout:duration*1000});
      if(duration>90)assert(await voice.evaluate(()=>framesPlayed>4500));
      assert.match(await voice.textContent("#state"),/SPR 23.*11:00/);
    }
    await voice.click('[data-panel="directory"]');
    await voice.waitForSelector("#rows tr");
    if(spoken){
      assert.equal(await voice.locator("#rows tr").count(),240);
      assert.equal(await voice.locator("#rows button").count(),0);
      assert.doesNotMatch(await voice.textContent("#rows"),/Callback|undefined/);
      await voice.fill("#search","Sample 234");
      assert.match(await voice.textContent("#rows"),/Not providedNot providedKiel/);
      assert.equal(await voice.locator("#rows button").count(),0);
      await voice.fill("#search","");
      await voice.check("#rolesOnly");
      assert.equal(await voice.locator("#rows tr").count(),5);
      assert.equal(await voice.locator("#rows button").count(),1);
      await voice.fill("#search","2001");
      assert.equal(await voice.locator("#rows tr").count(),1);
      assert.match(await voice.textContent("#rows"),/2001Not providedHannover/);
    }
    await voice.fill("#search",spoken?"Hoffmann":"Winter");
    if(spoken)await voice.locator("#rows button").first().click();
    if(spoken)assert.match(await voice.textContent("#rows"),/Callback requested/);
    assert.match(await voice.textContent("#rows"),spoken?/Hannover/:/Bremen.*Kiel|Bremen.*SP102/);
    if(spoken)assert.match(await voice.textContent("#rows"),/Callback pending/);
    await voice.click("#miniMute");
    assert.equal(await voice.evaluate(()=>mic.getAudioTracks()[0].enabled),false);
    await voice.setViewportSize({width:360,height:720});
    await voice.click('[data-panel="developer"]');
    await voice.waitForFunction(()=>document.querySelector("#metrics").textContent.includes("↓"));
    assert.match(await voice.textContent("#events"),/PCM/);
    if(spoken){
      assert.match(await voice.textContent("#events"),/<b>fictional caller<\/b>/);
      assert.equal(await voice.locator("#events b").count(),0);
      assert.match(await voice.textContent("#metrics"),/Estimated/);
      assert.match(await voice.textContent("#goals"),/bags/);
    }
    await voice.click("#miniMute");
    assert.equal(await voice.evaluate(()=>mic.getAudioTracks()[0].enabled),true);
    await voice.click('[data-panel="directory"]');
    assert.equal(await voice.inputValue("#search"),spoken?"Hoffmann":"Winter");
    await voice.click('[data-panel="hotline"]');
    assert(await voice.isVisible("#stop"));
    assert(await voice.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await voice.waitForFunction(()=>mic.getTracks().every(t=>t.readyState==="ended"),null,{timeout:duration*1000+2500});
    const counts=await voice.evaluate(()=>({framesPlayed,played}));
    console.log("Total frames and audible frames",counts);
    assert(counts.framesPlayed>=duration*50-50 && counts.played>3);
    assert(await voice.isHidden("#stop"));
    assert.equal(await voice.textContent("#transcript"),"");
    assert.equal(await voice.textContent("#events"),"");
    assert.equal(await voice.textContent("#goals"),"");
    assert.deepEqual(await voice.evaluate(()=>[captured,upgrades]),[1,1]);
    await main.check("#consent");
    await main.click("#chat");
    await main.waitForSelector("#chatInput");
    await main.click("#hangup");
    await main.waitForSelector("#openVoice:enabled");
    await main.click("#logout");
    await main.waitForFunction(()=>document.querySelector("#login")&&!document.featurePolicy.allowsFeature("microphone"));
    assert.deepEqual(errors,[]);
    console.log("TLS Chromium passed. Protected page, consent, single WSS, nonzero return audio, expiry and logout.");
  }finally{await browser.close()}
})().catch(err=>{console.error(err);process.exit(1)});

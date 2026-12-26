const {chromium}=require("playwright");
const assert=require("node:assert/strict");
(async()=>{
  const browser=await chromium.launch({args:["--host-resolver-rules=MAP demo.p12w.xyz 127.0.0.1","--no-proxy-server",
    "--use-fake-device-for-media-stream","--use-fake-ui-for-media-stream","--autoplay-policy=no-user-gesture-required"]});
  try{
    const ctx=await browser.newContext({ignoreHTTPSErrors:true,permissions:["microphone"]});
    ctx.setDefaultTimeout(6500);
    ctx.on("page",p=>p.on("pageerror",err=>console.error(err.message)));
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
    await main.selectOption("#language","en");
    const opened=ctx.waitForEvent("page");
    await main.click("#openVoice");
    const voice=await opened;
    await voice.waitForLoadState();
    assert.equal(await voice.evaluate(()=>document.featurePolicy.allowsFeature("microphone")),true);
    assert(await voice.isDisabled("#talk"));
    assert.deepEqual(await voice.evaluate(()=>[captured,upgrades]),[0,0]);
    assert.match(await voice.textContent("#terms"),/60 seconds.*records/);
    assert.match(await voice.textContent("#prompt"),/Hamburg.*luggage/);
    await voice.check("#agree");
    await voice.click("#talk");
    await voice.waitForFunction(()=>played>3);
    await voice.waitForSelector("#countdown");
    assert(await voice.evaluate(()=>document.querySelector("#remaining").max>10));
    const duration=process.env.FULL_PREVIEW==="1"?60:12;
    await voice.waitForFunction(()=>mic.getTracks().every(t=>t.readyState==="ended"),null,{timeout:duration*1000+2500});
    const counts=await voice.evaluate(()=>({framesPlayed,played}));
    console.log("Total frames and audible frames",counts);
    assert(counts.framesPlayed>=duration*50-50 && counts.played>3);
    assert(await voice.isHidden("#countdown"));
    assert.deepEqual(await voice.evaluate(()=>[captured,upgrades]),[1,1]);
    await main.click("#logout");
    await main.waitForSelector("#login");
    console.log("TLS Chromium passed. Protected page, consent, single WSS, nonzero return audio, expiry and logout.");
  }finally{await browser.close()}
})().catch(err=>{console.error(err);process.exit(1)});
